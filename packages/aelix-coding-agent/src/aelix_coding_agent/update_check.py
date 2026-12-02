"""Notice a newer release at launch, and name the command that installs it.

A user who installs ``v0.1.0-beta.1`` has no way to learn that ``beta.2`` exists.
Adding the notice later does not reach them — it reaches whoever installs after
it ships. So the notice is the part that has to be in the first tag; performing
the update can follow, because by then everyone will hear about it. It followed
in #124 (ADR-0323): ``aelix --update`` and the TUI's launch dialog run the
command this module names, from ``self_update.py``.

WHY THE COMMAND IS DETECTED AND NOT A CONSTANT. There is no upgrade command that
works for every install, and the wrong one is worse than none. Measured on real
sandboxes built from local wheels:

* ``uv tool upgrade aelix`` cannot upgrade an ``install.sh`` install. Two
  independent reasons: ``install.sh`` builds in a ``mktemp -d`` that its own
  ``trap`` deletes, while uv persists that path into ``uv-receipt.toml`` and
  replays it (``Failed to read --find-links directory``); and the ``==$version``
  pin the checksum gate depends on makes uv answer ``Nothing to upgrade``.
* uv's own suggested remedy, ``uv tool install aelix@latest``, resolves from
  PyPI. Until ``0.1.0b2`` was published there, PyPI's ``aelix`` was a
  reservation placeholder (``0.0.0a0``, "Placeholder, no code yet"); measured
  then, the command installed it, found no entry points, printed "No
  executables ... removing tool" and left ``uv tool list`` empty, so following
  that hint DELETED the user's aelix. PyPI has carried the real releases since
  (``0.1.0b2``, ``0.1.0`` and ``0.1.1``, PyPI's JSON API read on 2026-12-02, #124),
  so it installs aelix now, but outside the installer's ``SHA256SUMS`` gate, and
  over an install-line install it replaces uv's tool-path link with a directory
  of its own (ADR-0322 M15, measured with ``uv tool install --force``).
* ``pip install -U aelix`` resolved the same placeholder then. For a pip install
  it resolves the real release now.

So this module detects how the process was installed and prints the one command
that is right for it — and stays silent for a git checkout, where any advice
would be noise to a contributor.

THE FEED IS FIRST-PARTY ON PURPOSE. The obvious source, GitHub's releases API,
carries three measured traps: ``/releases/latest`` EXCLUDES prereleases and
404s for a repository whose only releases are betas (which aelix is, for the
whole beta); the list endpoint is ordered by publish time and not by version
(21 inversions over one project's 100 releases), so ``[0]`` is not the newest;
and the anonymous rate limit is 60/hour PER IP, with a conditional 304 still
costing one — so behind one corporate NAT the 61st launch in an hour gets a 403
and the person who sees it did nothing wrong. A static JSON file published to
the project's own Pages site has none of those properties, costs nothing, and
is what pi does for the same reason.

NEVER RAISES, NEVER BLOCKS, NEVER NAGS. Every failure — offline, DNS, timeout,
404, malformed JSON, an unparseable version, a clock that went backwards — is
"no information", not a problem to show the user. A startup complaint about a
failed *check* is worse than no check.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from aelix_coding_agent.cli.config import get_agent_dir

# Re-exported: the one offline predicate every self-initiated network path
# reads (#288). It used to be defined here, and ``util/tools_manager`` kept a
# narrower copy that ignored ``AELIX_OFFLINE``. No new environment name —
# ADR-0230: every ``os.environ`` read is a consumer a hostile cwd ``.env`` may
# try to drive, so the user-facing off switch is a settings key.
from aelix_coding_agent.util.offline import is_offline

#: The published feed. A plain static file on the project's own Pages site,
#: written by the release ritual and gated by ``tests/test_latest_version_feed.py``
#: so it cannot silently drift from the version that actually shipped.
FEED_URL = "https://handochan.github.io/aelix-ai/latest-version.json"

#: Bytes we are willing to read from the feed. The real file is a few hundred
#: bytes; the cap is the same posture ``extension_catalog`` takes toward a
#: remote document, so a hostile or broken host cannot stream forever.
MAX_FEED_BYTES = 64 * 1024

#: Seconds before the network is consulted again. Nothing about the feed is
#: urgent, and a day's cadence is what keeps a shared NAT from ever mattering.
CHECK_INTERVAL_S = 24 * 60 * 60

#: How long the launch path will wait for the check before giving up on it for
#: this run. The banner must not be held for a version number.
FETCH_TIMEOUT_S = 4.0

_CACHE_FILENAME = "update_check.json"
_CACHE_VERSION = 1

#: ``cli/config.py`` returns this when the distribution metadata is missing —
#: i.e. someone is running from a source tree. Never notify them.
_DEV_VERSION = "0.0.0-dev"


class InstallMethod(StrEnum):
    """How this process's aelix got onto the machine.

    ``UNKNOWN`` is a first-class answer, not a failure: an install shape nobody
    anticipated gets a release link and no command, which is honest, rather than
    a guess that might uninstall them.
    """

    INSTALL_SH = "install.sh"
    INSTALL_PS1 = "install.ps1"
    UV_TOOL = "uv-tool"
    PIPX = "pipx"
    PIP = "pip"
    CHECKOUT = "checkout"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Release:
    """One entry from the feed."""

    version: str
    tag: str
    prerelease: bool
    url: str


@dataclass(frozen=True)
class UpdateNotice:
    """What the user should be told, once we have decided to tell them."""

    current: str
    release: Release
    method: InstallMethod
    command: str | None


# === version comparison ====================================================


def _parse(raw: str) -> Any:
    """PEP 440 ``Version`` for ``raw``, or ``None`` when it is not one.

    ``packaging`` rather than a string compare, because a string compare is
    wrong in four of the eight orderings that matter here and one of them is
    fatal: the tag ``v0.1.0-beta.1`` and the installed version ``0.1.0b1`` are
    the SAME release spelled differently, so a ``!=`` check announces an update
    to a user who already has it, on every launch, forever. That is pi's own
    fallback bug (``version-check.js`` compares trimmed strings when semver
    cannot parse); it does not bite pi because its tag spelling matches its
    package.json, and it would bite us because ours does not.

    Moving tags (``nightly``, ``tip``, ``stable``) do not parse and must be
    SKIPPED rather than treated as newer.
    """

    try:
        from packaging.version import InvalidVersion, Version
    except Exception:  # noqa: BLE001 — a missing comparator means "no opinion"
        return None
    try:
        return Version(raw.lstrip("vV"))
    except InvalidVersion:
        return None


def tag_names_version(tag: str, version: str) -> bool:
    """Whether *tag* is exactly ``v`` + *version*, compared PEP 440-normalised.

    #124 (ADR-0323): the feed now decides what runs, and both installers fetch
    their assets by the tag, so an entry whose tag names another release
    (``version: 0.1.2`` with ``tag: v0.1.0``, a downgrade) or a moving one
    (``stable``) is not a release to install. ``v0.1.0-beta.1`` names
    ``0.1.0b1``: one release, two spellings (:func:`_parse`).
    """

    if not (tag.startswith("v") and tag[1:2].isdigit() and _TAG_SHAPE.fullmatch(tag)):
        return False
    try:
        from packaging.version import InvalidVersion, Version
    except Exception:  # noqa: BLE001 — no comparator, no opinion
        return False
    try:
        return Version(tag[1:]) == Version(version)
    except InvalidVersion:
        return False


def usable_releases(feed: dict[str, Any]) -> list[Release]:
    """The feed's ``latest`` and ``latestStable`` entries that name a release one can install.

    An entry counts when its version, tag and URL are strings, its version
    parses and its tag names it (:func:`tag_names_version`). Whether it is a
    prerelease is read from the version itself, not from the feed's
    ``prerelease`` flag (#124: ``0.2.0b1`` marked ``prerelease: false`` was
    offered to a stable install).
    """

    found: list[Release] = []
    for key in ("latest", "latestStable"):
        entry = feed.get(key)
        if not isinstance(entry, dict):
            continue
        version = entry.get("version")
        tag = entry.get("tag")
        url = entry.get("url")
        if not (isinstance(version, str) and isinstance(tag, str) and isinstance(url, str)):
            continue
        parsed = _parse(version)
        if parsed is None or not tag_names_version(tag, version):
            continue
        found.append(Release(version=version, tag=tag, prerelease=parsed.is_prerelease, url=url))
    return found


def choose_release(current: str, feed: dict[str, Any]) -> Release | None:
    """The release to offer, or ``None`` to say nothing.

    THE RULE, and why it is asymmetric:

    * On a prerelease, every newer release is eligible — prereleases AND
      stables. Someone who installed a beta chose *newer than stable*, not
      *prerelease forever*, and withholding ``0.1.0`` from a ``0.1.0b2`` user
      strands every beta tester on a dead branch the day 1.0 ships. That is the
      same failure this feature exists to prevent, one release later.
    * On a stable, only newer STABLES are eligible. That user opted out of the
      train; offering them ``0.2.0b1`` would nag every stable user the moment
      any beta is cut. ``AELIX_VERSION`` is how they opt back in.

    Only :func:`usable_releases` take part (#124): an entry whose tag does not
    name its version is skipped, and a prerelease is one by its version.
    """

    cur = _parse(current)
    if cur is None:
        return None

    candidates = [c for c in usable_releases(feed) if _parse(c.version) > cur]
    if not cur.is_prerelease:
        candidates = [c for c in candidates if not c.prerelease]
    if not candidates:
        return None
    # ``max`` on the parsed version, never on the declaration order: the feed is
    # data and its ordering is not a promise we should depend on.
    return max(candidates, key=lambda c: _parse(c.version))


# === install-method detection ==============================================


def _dist_files() -> tuple[Path | None, Path | None]:
    """``(installer_path, direct_url_path)`` for the running distribution."""

    try:
        from importlib.metadata import distribution

        dist = distribution("aelix-coding-agent")
        base = getattr(dist, "_path", None)
        if base is None:
            return (None, None)
        base = Path(base)
        return (base / "INSTALLER", base / "direct_url.json")
    except Exception:  # noqa: BLE001 — introspection must never break a launch
        return (None, None)


def _is_editable(direct_url: Path | None) -> bool:
    """True for a ``pip install -e`` / ``uv sync`` checkout.

    Reads ``dir_info`` defensively: a non-editable local-directory install
    writes ``"dir_info": {}`` with no ``editable`` key at all, so indexing it
    raises ``KeyError`` — measured, and the reason this is not a one-liner.
    """

    if direct_url is None or not direct_url.is_file():
        return False
    try:
        data = json.loads(direct_url.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    # #124: valid JSON that is not an object (``[]``) raised AttributeError here.
    info = data.get("dir_info") if isinstance(data, dict) else None
    return isinstance(info, dict) and bool(info.get("editable", False))


def versions_root(platform: str | None = None) -> Path | None:
    """Where the install line keeps its versions (ADR-0322 D1), or ``None`` when unknown.

    ``%LOCALAPPDATA%\\aelix\\versions`` on Windows and
    ``${XDG_DATA_HOME:-$HOME/.local/share}/aelix/versions`` elsewhere, as the
    installers spell it (an empty ``XDG_DATA_HOME`` counts as unset).
    """

    platform = sys.platform if platform is None else platform
    if platform == "win32":
        base = os.environ.get("LOCALAPPDATA", "")
        return Path(base) / "aelix" / "versions" if base else None
    data = os.environ.get("XDG_DATA_HOME", "")
    if not data:
        home = os.environ.get("HOME", "")
        if not home:
            return None
        data = os.path.join(home, ".local", "share")
    return Path(data) / "aelix" / "versions"


def is_inside(path: str | os.PathLike[str], root: Path | None) -> bool:
    """Whether *path* is *root* or under it, both with their links resolved."""

    if root is None:
        return False
    try:
        real = os.path.realpath(path)
        base = os.path.realpath(root)
        return os.path.commonpath([real, base]) == base
    except (OSError, ValueError):  # another drive on Windows, or no path
        return False


def _pipx_metadata(path: Path) -> bool | None:
    """``True`` for a pipx metadata file, ``False`` for an empty or invalid one, ``None`` for none."""

    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return isinstance(data, dict) and ("main_package" in data or "pipx_metadata_version" in data)


def _receipt_method(receipt: Path, platform: str) -> InstallMethod | None:
    """What a ``uv-receipt.toml`` says, or ``None`` for no receipt or one that does not parse.

    #124 (ADR-0323): read with ``tomllib``, not by substring, since the answer
    now decides what runs. A ``directory`` source on the ``aelix`` requirement
    is a checkout. The install line's install is one that passed
    ``--find-links`` (the receipt's ``[tool.options]``) or that lives under the
    versions directory (ADR-0322); anything else, including a plain
    ``uv tool install aelix==X`` (an ``==`` pin alone), is a ``uv tool`` install.
    """

    if not receipt.is_file():
        return None
    import tomllib

    try:
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return None
    requirements = tool.get("requirements")
    for req in requirements if isinstance(requirements, list) else []:
        if isinstance(req, dict) and req.get("name") == "aelix":
            source = req.get("directory")
            if isinstance(source, str) and source:
                return InstallMethod.CHECKOUT
    options = tool.get("options")
    find_links = options.get("find-links") if isinstance(options, dict) else None
    if find_links or is_inside(receipt.parent, versions_root(platform)):
        return InstallMethod.INSTALL_PS1 if platform == "win32" else InstallMethod.INSTALL_SH
    return InstallMethod.UV_TOOL


def detect_install_method(*, platform: str | None = None) -> InstallMethod:
    """How this process was installed. Never raises.

    The evidence, in the order it is decisive:

    ``direct_url.json`` with ``dir_info.editable``  -> a checkout
    ``sys.prefix/pipx_metadata.json``               -> pipx (an empty or invalid
        one only when no ``uv-receipt.toml`` parses, #124)
    ``sys.prefix/uv-receipt.toml``                  -> a uv tool install, read
        with ``tomllib`` (:func:`_receipt_method`): a ``directory`` source is a
        checkout, ``--find-links`` or a prefix under the versions directory is
        the install line's, anything else (an ``==`` pin alone too) is
        ``uv tool``
    ``INSTALLER`` == ``pip``                        -> pip

    #124 (ADR-0323): this answer now decides what ``aelix --update`` and the
    launch dialog run, so any failure in reading the evidence is ``UNKNOWN``,
    which runs nothing.

    The two installers write the same receipt, so ``platform`` (default
    ``sys.platform``) tells them apart: on Windows the installer to re-run is
    ``install.ps1`` (#386), even for an install.sh run from Git Bash, whose
    Python is a native Windows one. Until then a Windows install was told to
    run ``curl … | sh``.
    """

    if platform is None:
        platform = sys.platform
    try:
        return _detect(platform)
    except Exception:  # noqa: BLE001 — #124: whatever went wrong, the answer is "unknown"
        return InstallMethod.UNKNOWN


def _detect(platform: str) -> InstallMethod:
    installer, direct_url = _dist_files()
    if _is_editable(direct_url):
        return InstallMethod.CHECKOUT

    prefix = Path(sys.prefix)
    pipx = _pipx_metadata(prefix / "pipx_metadata.json")
    if pipx:
        return InstallMethod.PIPX
    # An empty or invalid pipx file does not outrank a uv receipt that parses
    # (#124); with no receipt it is still pipx, as before.
    by_receipt = _receipt_method(prefix / "uv-receipt.toml", platform)
    if by_receipt is not None:
        return by_receipt
    if pipx is not None:
        return InstallMethod.PIPX
    if (prefix / "uv-receipt.toml").is_file():
        return InstallMethod.UNKNOWN  # a receipt that does not parse

    if (
        installer is not None
        and installer.is_file()
        and installer.read_text(encoding="utf-8").strip() == "pip"
    ):
        return InstallMethod.PIP
    return InstallMethod.UNKNOWN


#: Where the installers live, for the two methods whose upgrade is "run the
#: installer again". Kept beside the command that uses them so the two cannot
#: drift apart.
_INSTALL_SH_URL = (
    "https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh"
)
_INSTALL_PS1_URL = (
    "https://raw.githubusercontent.com/handochan/aelix-ai/main/install.ps1"
)

#: A tag that can sit inside either installer command unquoted. The feed is
#: ours, but a tag outside this shape (a space, a quote, a ``;``) would print a
#: command that does something other than install it.
_TAG_SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")


def upgrade_command(method: InstallMethod, tag: str) -> str | None:
    """The command that upgrades THIS install, or ``None`` to advise nothing.

    ``None`` for a checkout (a contributor upgrades with ``git pull``, and being
    told otherwise is noise) and for ``UNKNOWN`` (a guess here can uninstall
    someone — see the module docstring). Both still get the release link.

    THE PIN HAS TO REACH THE INSTALLER, not the download (#386). Until then this
    printed ``AELIX_VERSION=<tag> curl … | sh``, where the assignment is
    ``curl``'s alone; measured, asked for ``v0.1.0-beta.1`` the installer
    resolved the newest release, installed ``0.1.0b2`` and exited 0. So the
    variable goes on the ``sh`` side of the pipe, through ``env`` rather than
    as a prefix assignment, which csh, tcsh and fish before 3.1 do not parse.

    The PowerShell line runs from ``cmd.exe`` and from PowerShell alike, as the
    documented install line does, and it carries no ``$``: from PowerShell,
    ``$env:AELIX_VERSION`` inside the double-quoted ``-c`` string is expanded
    by the outer session before the child sees it, and the child installs
    unpinned. ``Set-Item env:`` names the variable without one. The pin lives
    in the child ``powershell`` process, so the user's own session is left
    as it was.

    Both lines are longer than a terminal is wide. The notice commits them
    soft-wrapped (``tui/chrome.py`` ``SoftWrapped``), so the terminal wraps
    them and a copy gives back one command.
    """

    if method in (InstallMethod.INSTALL_SH, InstallMethod.INSTALL_PS1):
        if not _TAG_SHAPE.fullmatch(tag):
            return None
        if method is InstallMethod.INSTALL_SH:
            return f"curl -fsSL {_INSTALL_SH_URL} | env AELIX_VERSION={tag} sh"
        return (
            'powershell -ExecutionPolicy Bypass -c "'
            f"Set-Item env:AELIX_VERSION '{tag}'; irm {_INSTALL_PS1_URL} | iex\""
        )
    if method is InstallMethod.UV_TOOL:
        return "uv tool upgrade aelix"
    if method is InstallMethod.PIPX:
        return "pipx upgrade aelix"
    if method is InstallMethod.PIP:
        return "pip install -U aelix"
    return None


# === the transport =========================================================


class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves HTTPS.

    Same guard ``cli/extension_catalog`` already applies to the catalog fetch.
    Worth stating why it is not optional here: ``install.sh``'s own downloader
    is ``curl -fSL`` with no ``--proto-redir``, and a local probe confirmed it
    follows an HTTPS->HTTP redirect and returns the plaintext body. The Python
    side of this repo refuses that on the same server; the update path is new
    code and has no reason to inherit the weaker policy.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def, override]
        if not newurl.lower().startswith("https://"):
            raise ValueError(f"update check refused an insecure redirect to {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_fetch(url: str = FEED_URL, timeout: float = FETCH_TIMEOUT_S) -> dict[str, Any]:
    """Read the feed over HTTPS, bounded. Raises on anything unusual.

    In-process ``urllib`` inherits whatever trust store the CLI installed, so
    this lands in the same TLS posture ``aelix status`` reports rather than a
    second, invisible one.
    """

    opener = urllib.request.build_opener(_HttpsOnlyRedirect)
    req = urllib.request.Request(  # noqa: S310 — https asserted below and in the handler
        url, headers={"Accept": "application/json", "User-Agent": "aelix-update-check"}
    )
    with opener.open(req, timeout=timeout) as resp:  # noqa: S310
        final = str(getattr(resp, "url", None) or url)
        if not final.lower().startswith("https://"):
            raise ValueError(f"update check ended on a non-HTTPS URL: {final!r}")
        raw = resp.read(MAX_FEED_BYTES + 1)
    if len(raw) > MAX_FEED_BYTES:
        raise ValueError("update feed is larger than the cap")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("update feed is not an object")
    return data


# === the cache =============================================================


def _cache_path(agent_dir: str | os.PathLike[str] | None = None) -> Path:
    base = Path(agent_dir) if agent_dir is not None else Path(get_agent_dir())
    return base / _CACHE_FILENAME


def read_cache(agent_dir: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """The persisted check state. A missing or corrupt file reads as empty.

    Same posture as ``tui/statusline_store``: a store that cannot be read is a
    store with nothing in it, never an exception on the launch path.
    """

    try:
        data = json.loads(_cache_path(agent_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def write_cache(
    data: dict[str, Any], agent_dir: str | os.PathLike[str] | None = None
) -> None:
    """Persist atomically. Never raises."""

    path = _cache_path(agent_dir)
    payload = {"version": _CACHE_VERSION, **data}
    tmp: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # A temporary file of its own in the same directory (#124): two aelix
        # processes writing at once never share one, and os.replace stays a
        # rename on one file system.
        fd, tmp = tempfile.mkstemp(prefix=".update_check.", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(json.dumps(payload, indent=2))
        os.replace(tmp, path)
        tmp = None
    except Exception:  # noqa: BLE001
        return
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def update_cache(
    changes: dict[str, Any], agent_dir: str | os.PathLike[str] | None = None
) -> None:
    """Write *changes* over what the cache holds, keeping every other key. Never raises.

    #124 (ADR-0323): the cache also holds the launch dialog's answers
    (``skipped_version``, ``deferred``), and :func:`write_cache` replaces the
    whole file, so a check that wrote only its own keys forgot them.
    """

    merged = {key: value for key, value in read_cache(agent_dir).items() if key != "version"}
    merged.update(changes)
    write_cache(merged, agent_dir)


def is_due(cache: dict[str, Any], now: float) -> bool:
    """True when the network may be consulted again.

    A clock that moved backwards (a VM resuming from a snapshot, a corrected
    NTP step) would otherwise pin ``last_checked_at`` in the future and disable
    the check forever, so a future timestamp is treated as due rather than
    trusted.
    """

    last = cache.get("last_checked_at")
    if not isinstance(last, (int, float)):
        return True
    if last > now:
        return True
    return (now - last) >= CHECK_INTERVAL_S


# === the check =============================================================


def check_for_update(
    *,
    current_version: str,
    fetch: Any,
    now: float,
    agent_dir: str | os.PathLike[str] | None = None,
) -> UpdateNotice | None:
    """Decide what to say, if anything. Never raises.

    ``fetch`` is injected so the network is a test seam and so the caller owns
    the transport (and therefore the TLS posture ``aelix status`` reports). It
    is called with no arguments and must return the decoded feed ``dict``.

    The cache timestamp is written whether or not an update was found, so a
    failed check does not retry on every launch — and the RESULT is cached too,
    so the notice survives the interval without touching the network again.
    """

    if current_version == _DEV_VERSION:
        return None

    cache = read_cache(agent_dir)
    feed: dict[str, Any] | None = None

    if is_due(cache, now):
        try:
            fetched = fetch()
        except Exception:  # noqa: BLE001 — offline is not an error to report
            fetched = None
        if isinstance(fetched, dict):
            feed = fetched
        # Merged into what the file holds, so a version the user skipped or put
        # off in the launch dialog survives the check (#124, ADR-0323).
        update_cache(
            {"last_checked_at": now, "feed": feed if feed is not None else cache.get("feed")},
            agent_dir,
        )
    if feed is None:
        cached = cache.get("feed")
        feed = cached if isinstance(cached, dict) else None
    if feed is None:
        return None

    release = choose_release(current_version, feed)
    if release is None:
        return None

    method = detect_install_method()
    return UpdateNotice(
        current=current_version,
        release=release,
        method=method,
        command=upgrade_command(method, release.tag),
    )


__all__ = [
    "CHECK_INTERVAL_S",
    "default_fetch",
    "is_offline",
    "FEED_URL",
    "FETCH_TIMEOUT_S",
    "InstallMethod",
    "MAX_FEED_BYTES",
    "Release",
    "UpdateNotice",
    "check_for_update",
    "choose_release",
    "detect_install_method",
    "is_due",
    "is_inside",
    "read_cache",
    "tag_names_version",
    "update_cache",
    "upgrade_command",
    "usable_releases",
    "versions_root",
    "write_cache",
]
