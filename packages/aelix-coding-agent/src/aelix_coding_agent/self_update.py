"""Update aelix: ``aelix --update``, the TUI's launch dialog, and the restart (#124, ADR-0323).

``update_check`` finds a newer release and names the command that installs it
for this install. This module runs that command.

WHAT RUNS, by install method (``update_check.detect_install_method``):

* ``install.sh`` / ``install.ps1``: the installer, downloaded here over HTTPS
  (the same file ``update_check.upgrade_command`` prints, from ``main``) and run
  from a file with ``AELIX_VERSION`` set to the release's tag in its own
  environment, so the pin reaches the installer (#386). A file rather than
  ``curl … | sh``: with a pipe, a failed download hands ``sh`` an empty script
  and the line exits 0. ``install.ps1`` runs as CI's e2e jobs run it,
  ``Get-Content -Raw <file> | Invoke-Expression``, so its ``exit 1`` ends the
  ``powershell`` process with that status.
* a ``uv tool`` install: ``uv tool upgrade aelix``; ``pipx``: ``pipx upgrade
  aelix``; ``pip``: this interpreter's ``-m pip install -U aelix``.
* a checkout and an unknown install: nothing runs (a refusal naming git, or the
  release's URL).

WHILE A SESSION RUNS. The install line installs beside the running aelix and
switches the launcher only once the new version works (#934, ADR-0322), so the
TUI runs it in the background and the session goes on. ``uv tool upgrade``,
``pipx upgrade`` and ``pip install -U`` replace the files of the environment the
session imports from (ADR-0322's context; not measured for these three), so for
them the TUI ends the session first, runs the update in the terminal and opens
the session again. On Windows those three are refused outright: a running
``aelix.exe`` and its ``python.exe`` cannot be replaced (ADR-0322 D2, WinError
32), and pi refuses the same (``package-manager-cli.ts``: "self-update on
Windows is only supported for npm and pnpm installs").

AN EXIT STATUS OF 0 IS NOT AN UPDATE. As pi does (``readVersionOnPath``), the
result is the launcher's own ``--version``: the update counts only when the
aelix the next launch starts prints the release's version.

THE RESTART. The TUI records a :class:`RestartRequest` and, once the session
has ended, what it ends on (:func:`settle_restart`: the session file, the cwd,
the model and the thinking level, read from the runtime then); ``cli/entry.py``'s
``main_sync`` acts on it after ``asyncio.run`` returned, so the session's turn,
``session_shutdown`` and the terminal's restore are all behind it. A SIGTERM or
SIGHUP drops it (:func:`note_signal_exit`). POSIX execs the launcher (after the
install line's switch it leads to the new version) once it prints that version
again. Windows cannot exec over a console process (the parent exits and the
shell reads the console with the child), so it starts the new aelix, waits for
it and exits with its status.

CTRL+C. ``aelix --update`` runs on the main thread with Python's own SIGINT
handler, so a Ctrl+C before the installer starts ends it with one line and 130
(#685's rule) and nothing runs; from just before the spawn a Ctrl+C is noted
instead (:class:`_CtrlCNoted`): the installer, in the terminal's process group,
gets it too and ends in its own way, aelix waits for it, then says one line and
exits 130.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, NamedTuple, Self

from aelix_coding_agent import update_check as uc
from aelix_coding_agent.update_check import InstallMethod, Release, UpdateNotice

#: The installer methods: a new version goes in a directory of its own and the
#: launcher switches to it once it works (ADR-0322), so a session keeps running.
SIDE_BY_SIDE = frozenset({InstallMethod.INSTALL_SH, InstallMethod.INSTALL_PS1})

#: The methods that replace the files of the environment aelix runs from.
IN_PLACE = frozenset({InstallMethod.UV_TOOL, InstallMethod.PIPX, InstallMethod.PIP})

#: The installer is about 100 KB; a host that streams more is not serving it.
MAX_INSTALLER_BYTES = 1024 * 1024
INSTALLER_TIMEOUT_S = 30.0

#: How long ``<launcher> --version`` may take before the answer counts as none.
VERSION_TIMEOUT_S = 60.0

#: The background update's output, under the agent dir (overwritten each run).
LOG_NAME = "update.log"

_INSTALLER = "{installer}"

#: What PowerShell reads as a single quote: the ASCII one and U+2018, U+2019,
#: U+201A, U+201B (#124: ``C:\\Users\\O’Neil`` broke the ``-Command`` string).
_PS_SINGLE_QUOTES = ("'", "\u2018", "\u2019", "\u201a", "\u201b")

#: Not handed to the installer (#124, the lead's call): ``AELIX_REPO`` points
#: the install line at another repository, and the pin is the feed's, which
#: names the official release.
_CHILD_ENV_DROPPED = frozenset({"AELIX_REPO"})

Offer = Literal["dialog", "line", "none"]


class Outcome(NamedTuple):
    """How a run of an :class:`UpdatePlan` ended."""

    status: int
    why: str | None
    interrupted: bool = False
    """A Ctrl+C reached aelix while it ran (it reached the installer too)."""
    wrote_log: bool = False
    """This run wrote the background log (:func:`run_plan_background`)."""


def _ps_quoted(text: str) -> str:
    """*text* inside a single-quoted PowerShell string: every quote PowerShell knows, doubled."""

    for quote in _PS_SINGLE_QUOTES:
        text = text.replace(quote, quote * 2)
    return text


@dataclass(frozen=True)
class UpdatePlan:
    """What updating this install runs, or why nothing does (:attr:`refusal`)."""

    method: InstallMethod
    release: Release
    argv: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    installer_url: str | None = None
    refusal: str | None = None
    display: str = ""

    @property
    def in_place(self) -> bool:
        return self.method in IN_PLACE

    def command(self, installer: str | None = None) -> list[str]:
        """The argv to run, with the downloaded installer's path put in."""

        path = installer or ""
        if self.method is InstallMethod.INSTALL_PS1:
            path = _ps_quoted(path)  # inside a single-quoted PowerShell string
        return [arg.replace(_INSTALLER, path) for arg in self.argv]

    def detached_command(self, installer: str, tmp: str) -> list[str]:
        """:meth:`command`, which also removes *tmp* (the download) when the installer ends.

        #124 (F9): the background update outlives a quit (a session of its
        own), and the download stayed in ``$TMPDIR`` for good. The installer's
        exit status is kept: ``sh`` saves it before the removal, and
        PowerShell's ``finally`` runs after an ``exit`` inside the ``try``
        (measured with pwsh 7 on macOS: exit 3 kept, directory gone).
        """

        if self.method is InstallMethod.INSTALL_PS1:
            argv = self.command(installer)
            argv[-1] = (
                f"try {{ {argv[-1]} }} finally {{ Remove-Item -LiteralPath '{_ps_quoted(tmp)}' "
                "-Recurse -Force -ErrorAction SilentlyContinue }"
            )
            return argv
        script = '"$@"; s=$?; rm -rf -- "$0"; exit "$s"'
        return ["sh", "-c", script, tmp, *self.command(installer)]

    def describe(self, installer: str | None = None) -> str:
        """What runs, as one line: the pin, the command and, for an installer, where it came from (F7)."""

        pin = " ".join(f"{name}={value}" for name, value in self.env.items())
        line = shlex.join(self.command(installer) if installer else self.argv)
        if self.installer_url is None:
            return f"{pin} {line}".strip()
        name = "install.ps1" if self.method is InstallMethod.INSTALL_PS1 else "install.sh"
        return f"{pin} {line} ({name} downloaded from {self.installer_url})".strip()


def plan_update(
    method: InstallMethod,
    release: Release,
    *,
    platform: str | None = None,
    executable: str | None = None,
    which: Any = shutil.which,
) -> UpdatePlan:
    """The update for *method* to *release* on *platform* (default ``sys.platform``)."""

    platform = sys.platform if platform is None else platform
    executable = sys.executable if executable is None else executable
    display = uc.upgrade_command(method, release.tag) or ""

    def refuse(why: str) -> UpdatePlan:
        return UpdatePlan(method, release, refusal=why, display=display)

    if method is InstallMethod.CHECKOUT:
        return refuse(
            "this aelix runs from a source checkout; update it with git (git pull, then uv sync)"
        )
    if method is InstallMethod.UNKNOWN:
        return refuse(
            f"aelix cannot tell how it was installed, so it runs no update; the release: {release.url}"
        )
    if not uc.tag_names_version(release.tag, release.version):
        # #124 (X1): the installers fetch by the tag; one that names another
        # release (a downgrade) or a moving one installs what was not offered.
        return refuse(
            f"the release feed's tag {release.tag!r} does not name version {release.version}; "
            f"the release: {release.url}"
        )
    if not display:
        return refuse(
            f"the release tag {release.tag!r} cannot be handed to the installer; the release: {release.url}"
        )
    if method in SIDE_BY_SIDE:
        if (platform == "win32") != (method is InstallMethod.INSTALL_PS1):
            return refuse(
                f"an {method.value} install cannot be updated on {platform}; run: {display}"
            )
        env = {"AELIX_VERSION": release.tag}
        if method is InstallMethod.INSTALL_SH:
            return UpdatePlan(
                method, release, ("sh", _INSTALLER), env, uc._INSTALL_SH_URL, display=display
            )
        script = f"Get-Content -Raw -LiteralPath '{_INSTALLER}' | Invoke-Expression"
        argv = ("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script)
        return UpdatePlan(method, release, argv, env, uc._INSTALL_PS1_URL, display=display)
    if platform == "win32":
        return refuse(
            f"on Windows a running aelix holds its own files, so a {method.value} install "
            f"cannot update from inside it; close every aelix, then run: {display}"
        )
    if method is InstallMethod.PIP:
        return UpdatePlan(
            method, release, (executable, "-m", "pip", "install", "-U", "aelix"), display=display
        )
    tool = "uv" if method is InstallMethod.UV_TOOL else "pipx"
    found = which(tool)
    if not found:
        return refuse(f"{tool} is not on PATH; run: {display}")
    rest = ("tool", "upgrade", "aelix") if tool == "uv" else ("upgrade", "aelix")
    return UpdatePlan(method, release, (str(found), *rest), display=display)


# === the dialog's memory ===================================================


def skip_version(version: str, agent_dir: str | os.PathLike[str] | None = None) -> None:
    """The dialog's "Skip this version": that version never asks again; a newer one does."""

    uc.update_cache({"skipped_version": version}, agent_dir)


def defer_version(
    version: str, now: float, agent_dir: str | os.PathLike[str] | None = None
) -> None:
    """The dialog's "Not now": no dialog for *version* for one check interval (24 h)."""

    uc.update_cache({"deferred": {"version": version, "at": now}}, agent_dir)


def same_release(a: object, b: object) -> bool:
    """Whether *a* and *b* name one release: PEP 440-equal, or the same string (#124, X12)."""

    if not (isinstance(a, str) and isinstance(b, str)):
        return False
    pa, pb = uc._parse(a), uc._parse(b)
    if pa is not None and pb is not None:
        return bool(pa == pb)
    return a == b


def offer_for(
    notice: UpdateNotice,
    cache: dict[str, Any],
    now: float,
    *,
    platform: str | None = None,
    which: Any = shutil.which,
) -> tuple[Offer, UpdatePlan]:
    """What the TUI does with *notice*, and the plan made for it before anything is offered.

    ``none`` for a version the user skipped. ``line`` (the notice as before
    #124) when the plan cannot run here (#124 X8: a checkout, an unknown
    install, a ``uv tool``, ``pipx`` or ``pip`` install on Windows, ``uv`` or
    ``pipx`` not on ``PATH``, a tag that does not name the version), and for one
    check interval after "Not now" or "Update now" on that version: NEVER NAGS,
    so an answered dialog asks at most once a day per version. A dialog closed
    unanswered (the TUI ended with it open) records nothing, so the next launch
    asks again. A clock that went
    backwards asks (the deferral is not trusted), as :func:`update_check.is_due`
    treats a future check time as due. Versions compare PEP 440-normalised.
    """

    version = notice.release.version
    plan = plan_update(notice.method, notice.release, platform=platform, which=which)
    if same_release(cache.get("skipped_version"), version):
        return ("none", plan)
    if plan.refusal is not None:
        return ("line", plan)
    deferred = cache.get("deferred")
    if isinstance(deferred, dict) and same_release(deferred.get("version"), version):
        at = deferred.get("at")
        if isinstance(at, (int, float)) and 0 <= now - at < uc.CHECK_INTERVAL_S:
            return ("line", plan)
    return ("dialog", plan)


def offer_kind(
    notice: UpdateNotice,
    cache: dict[str, Any],
    now: float,
    *,
    platform: str | None = None,
    which: Any = shutil.which,
) -> Offer:
    """:func:`offer_for` without the plan."""

    return offer_for(notice, cache, now, platform=platform, which=which)[0]


# === running it ============================================================


def log_path(agent_dir: str | os.PathLike[str] | None = None) -> Path:
    base = Path(agent_dir) if agent_dir is not None else Path(uc.get_agent_dir())
    return base / LOG_NAME


def fetch_installer(url: str, dest: Path, *, timeout: float = INSTALLER_TIMEOUT_S) -> Path:
    """Download the installer at *url* (HTTPS only, capped) to *dest*. Raises on failure."""

    if not url.lower().startswith("https://"):
        raise ValueError(f"the installer URL is not https: {url!r}")
    opener = urllib.request.build_opener(uc._HttpsOnlyRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "aelix-update"})  # noqa: S310
    with opener.open(request, timeout=timeout) as resp:  # noqa: S310 — https asserted
        final = str(getattr(resp, "url", None) or url)
        if not final.lower().startswith("https://"):
            raise ValueError(f"the installer download ended on a non-HTTPS URL: {final!r}")
        raw = resp.read(MAX_INSTALLER_BYTES + 1)
    if len(raw) > MAX_INSTALLER_BYTES:
        raise ValueError("the installer is larger than 1 MiB")
    if not raw.strip():
        raise ValueError("the installer download was empty")
    dest.write_bytes(raw)
    return dest


def _child_env(plan: UpdatePlan) -> dict[str, str]:
    env = {k: v for k, v in launch_environment().items() if k not in _CHILD_ENV_DROPPED}
    env.update(plan.env)
    return env


def _download(plan: UpdatePlan) -> tuple[str | None, str | None]:
    """``(temporary directory, installer path)`` for a plan that runs an installer."""

    if plan.installer_url is None:
        return (None, None)
    tmp = tempfile.mkdtemp(prefix="aelix-update-")
    name = "install.ps1" if plan.method is InstallMethod.INSTALL_PS1 else "install.sh"
    try:
        return (tmp, str(fetch_installer(plan.installer_url, Path(tmp) / name)))
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


class _SigintAs:
    """SIGINT handled by *handler* for the block (main thread only; elsewhere nothing changes)."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._previous: Any = None
        self._installed = False

    def __enter__(self) -> Self:
        if threading.current_thread() is threading.main_thread():
            with contextlib.suppress(ValueError, OSError, TypeError):
                self._previous = signal.signal(signal.SIGINT, self._handler)
                self._installed = True
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._installed:
            previous = self._previous if self._previous is not None else signal.default_int_handler
            with contextlib.suppress(ValueError, OSError, TypeError):
                signal.signal(signal.SIGINT, previous)


class _CtrlCNoted(_SigintAs):
    """A Ctrl+C while an installer runs in the foreground: noted, not raised.

    ``subprocess.run`` kills its child on a ``KeyboardInterrupt``, and a SIGKILL
    cannot be trapped: the installer's own cleanup (ADR-0322 D4) would not run.
    The installer is in the terminal's process group and gets the Ctrl+C
    itself; aelix waits for it to end (#124: under ``asyncio.to_thread`` the
    worker went on and could start the installer after the Ctrl+C).
    """

    def __init__(self) -> None:
        self.seen = False
        super().__init__(self._note)

    def _note(self, _signum: int, _frame: object) -> None:
        self.seen = True


def run_plan_foreground(plan: UpdatePlan) -> Outcome:
    """Run *plan* with its output on this terminal.

    A Ctrl+C during the download raises ``KeyboardInterrupt`` as usual (and
    nothing runs). From the moment before the spawn it is noted instead, the
    installer is not started once one was, and one that runs is waited for
    (:class:`_CtrlCNoted`); :attr:`Outcome.interrupted` says so.
    """

    try:
        tmp, installer = _download(plan)
    except Exception as exc:  # noqa: BLE001 — said, with the command to run by hand
        return Outcome(1, f"the installer could not be downloaded: {_safe(exc)}")
    try:
        with _CtrlCNoted() as ctrl_c:
            print(f"running: {_safe(plan.describe(installer))}", flush=True)
            if ctrl_c.seen:
                return Outcome(130, "interrupted before the update started", interrupted=True)
            try:
                proc = subprocess.Popen(  # noqa: S603 — argv built by plan_update
                    plan.command(installer), stdin=subprocess.DEVNULL, env=_child_env(plan)
                )
            except OSError as exc:
                return Outcome(127, f"{plan.command(installer)[0]} could not be started: {_safe(exc)}")
            status = proc.wait()
        return Outcome(status, None if status == 0 else f"the update exited {status}", ctrl_c.seen)
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


def _detached() -> dict[str, Any]:
    """Popen options that keep the update running if aelix ends before it does."""

    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _discard_download(done: asyncio.Future[tuple[str | None, str | None]]) -> None:
    """A download that finished after the update was cancelled: removed, never run."""

    if done.cancelled() or done.exception() is not None:
        return
    tmp, _installer = done.result()
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)


async def run_plan_background(plan: UpdatePlan, log: Path, *, poll: float = 0.2) -> Outcome:
    """Run *plan* with its output in *log*, without holding the event loop.

    Polled rather than awaited through an asyncio transport: a transport kills a
    child still running when the loop closes, and ``asyncio.to_thread(wait)``
    makes ``asyncio.run`` wait for it at exit. So a quit once the installer has
    started leaves it running to its end (its log says how it ended; it removes
    its own download when it ends, :meth:`UpdatePlan.detached_command`), and
    :func:`after_run` says so on stderr once the TUI is gone. A quit during the
    download starts nothing, and leaves the downloaded installer in the
    temporary directory: ``asyncio.run``'s teardown cancels the download's task,
    and :func:`_discard_download` skips a cancelled one (ADR-0323, known
    limits). :attr:`Outcome.wrote_log` says whether this run wrote *log*.
    """

    download = asyncio.ensure_future(asyncio.to_thread(_download, plan))
    try:
        tmp, installer = await asyncio.shield(download)
    except asyncio.CancelledError:
        download.add_done_callback(_discard_download)
        raise
    except Exception as exc:  # noqa: BLE001 — the reason goes on the failure line
        return Outcome(1, f"the installer could not be downloaded: {_safe(exc)}")
    wrote = False
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "wb") as out:
            out.write(f"aelix update to {plan.release.version}: {plan.describe(installer)}\n".encode())
            out.flush()
            wrote = True
            argv = (
                plan.detached_command(installer, tmp)
                if installer is not None and tmp is not None
                else plan.command(installer)
            )
            proc = subprocess.Popen(  # noqa: S603 — argv built by plan_update
                argv,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=_child_env(plan),
                **_detached(),
            )
    except OSError as exc:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        return Outcome(127, f"the update could not be started: {_safe(exc)}", wrote_log=wrote)
    try:
        while (status := proc.poll()) is None:
            await asyncio.sleep(poll)
    except asyncio.CancelledError:
        note_in_flight(plan.release.version, log)
        raise
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)
    why = None if status == 0 else last_line(log) or f"the update exited {status}"
    return Outcome(status, why, wrote_log=True)


def last_line(log: Path, limit: int = 200) -> str | None:
    """The last non-empty line of *log*, shortened and made safe for a terminal."""

    try:
        lines = log.read_bytes().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        text = _safe(line.strip())
        if text:
            return text if len(text) <= limit else text[: limit - 1] + "…"
    return None


def installed_version(launcher: str, *, timeout: float = VERSION_TIMEOUT_S) -> str | None:
    """What ``<launcher> --version`` prints, or ``None`` when it does not answer."""

    try:
        done = subprocess.run(  # noqa: S603 — the launcher this process was started as
            [launcher, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=launch_environment(),
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = done.stdout.decode("utf-8", "replace").strip().splitlines()
    if done.returncode != 0 or not lines:
        return None
    return lines[-1].strip()


def same_version(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    pa, pb = uc._parse(a), uc._parse(b)
    return pa is not None and pa == pb


def find_launcher(
    argv0: str | None = None, *, platform: str | None = None, which: Any = shutil.which
) -> str | None:
    """The ``aelix`` this process was started as, else the first on ``PATH``.

    #124 (X6): an ``argv[0]`` inside the install line's versions directory
    (ADR-0322) is that one version's own entry point, which an update never
    switches, so the shared launcher on ``PATH`` is preferred then.
    """

    platform = sys.platform if platform is None else platform
    argv0 = sys.argv[0] if argv0 is None else argv0
    if argv0 and not uc.is_inside(os.path.dirname(os.path.abspath(argv0)), uc.versions_root(platform)):
        candidates = [argv0, f"{argv0}.exe"] if platform == "win32" else [argv0]
        for path in candidates:
            if os.path.basename(path).lower().startswith("aelix") and os.path.isfile(path):
                return os.path.abspath(path)
    found = which("aelix")
    return os.path.abspath(found) if found else None


def pending_launcher(local_app_data: str | None = None) -> str | None:
    """Windows: the new version's own ``aelix.exe`` while install.ps1's switch waits.

    ADR-0322 D3: when aelix runs from an install made before #934, the new
    version waits in ``%LOCALAPPDATA%\\aelix\\versions\\<.pending>`` until every
    session of the old one has closed, and the launcher starts the old one until
    then.
    """

    base = local_app_data if local_app_data is not None else os.environ.get("LOCALAPPDATA", "")
    if not base:
        return None
    root = Path(base) / "aelix" / "versions"
    try:
        name = (root / ".pending").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    exe = root / name / "aelix" / "Scripts" / "aelix.exe"
    return str(exe) if name and exe.is_file() else None


def launcher_for(
    version: str, *, argv0: str | None = None, platform: str | None = None
) -> str | None:
    """The executable that starts aelix *version* now, or ``None`` when none does."""

    platform = sys.platform if platform is None else platform
    candidates = [find_launcher(argv0, platform=platform)]
    if platform == "win32":
        candidates.append(pending_launcher())
    for candidate in candidates:
        if candidate and same_version(installed_version(candidate), version):
            return candidate
    return None


def is_pending(launcher: str | None, *, platform: str | None = None) -> bool:
    """Whether *launcher* is Windows' waiting version, which ``aelix`` starts only later (ADR-0322 D3)."""

    platform = sys.platform if platform is None else platform
    return platform == "win32" and launcher is not None and launcher == pending_launcher()


# === aelix --update ========================================================


_UPDATE_ALONE = frozenset({"--update", "--offline"})


def run_cli(argv: list[str], *, fetch: Any = None, now: float | None = None) -> int:
    """``aelix --update``: fetch the feed now, then install the newer release, if any.

    Exit 0 when aelix is up to date or the update installed the release (its
    launcher prints that version); 1 when offline, when the feed cannot be read
    or names no release (#124 X1), when nothing can run for this install, or
    when the installer exited 0 and the launcher does not print the release's
    version; the installer's own exit status when it failed; 130 after a Ctrl+C;
    2 when ``--update`` came with anything but ``--offline``.

    Runs on the thread that calls it, and on the main thread with Python's own
    SIGINT handler for its length (``cli/entry.py`` calls it inside the event
    loop, whose SIGINT handler only cancels): a Ctrl+C is one line and 130.
    """

    stage = {"ran": False}
    with _SigintAs(signal.default_int_handler):
        try:
            return _update(argv, fetch, now, stage)
        except KeyboardInterrupt:
            said = (
                "after the installer ran; `aelix --version` says which version runs now"
                if stage["ran"]
                else "nothing was installed"
            )
            print(f"aelix --update: interrupted (Ctrl+C); {said}.", file=sys.stderr)
            return 130


def _update(argv: list[str], fetch: Any, now: float | None, stage: dict[str, bool]) -> int:
    if any(arg not in _UPDATE_ALONE for arg in argv):
        print(
            "Error: aelix --update runs on its own: no mode, prompt, session or other "
            "option goes with it (only --offline).",
            file=sys.stderr,
        )
        return 2
    if uc.is_offline():
        print(
            "aelix --update: offline (--offline, AELIX_OFFLINE or PI_OFFLINE), so the "
            "release feed was not read.",
            file=sys.stderr,
        )
        return 1
    from aelix_coding_agent.cli import config

    current = config.VERSION
    checked_at = time.time() if now is None else now
    try:
        feed = (fetch or uc.default_fetch)()
        if not isinstance(feed, dict):
            raise ValueError("the feed is not an object")
    except Exception as exc:  # noqa: BLE001 — said with its reason
        print(
            f"aelix --update: could not read the release feed ({uc.FEED_URL}): {_safe(exc)}",
            file=sys.stderr,
        )
        return 1
    uc.update_cache({"last_checked_at": checked_at, "feed": feed})
    usable = uc.usable_releases(feed)
    if not usable:
        # #124 (X1): ``{}`` or a feed with no version and tag that match is not
        # "up to date"; it is a feed this aelix could not read.
        print(
            f"aelix --update: could not read the release feed ({uc.FEED_URL}): it names no "
            "release with a version and a tag that match.",
            file=sys.stderr,
        )
        return 1
    release = uc.choose_release(current, feed)
    if release is None:
        print(f"aelix {current} is up to date (the newest release is {_newest(current, usable)}).")
        return 0
    print(f"aelix {current} -> {release.version}", flush=True)
    try:
        method = uc.detect_install_method()
    except Exception:  # noqa: BLE001 — detection that fails runs nothing
        method = InstallMethod.UNKNOWN
    plan = plan_update(method, release)
    if plan.refusal is not None:
        print(f"aelix --update: {plan.refusal}", file=sys.stderr)
        return 1
    ran = run_plan_foreground(plan)  # a Ctrl+C in its download raises: nothing ran
    stage["ran"] = True
    if ran.interrupted:
        print(
            f"aelix --update: interrupted (Ctrl+C); the installer exited {ran.status}, and "
            "`aelix --version` says which version runs now.",
            file=sys.stderr,
        )
        return 130
    if ran.status != 0:
        seen = installed_version(find_launcher() or "aelix")
        print(
            f"aelix --update: {ran.why}; `aelix --version` reports {seen or 'nothing'}.",
            file=sys.stderr,
        )
        return ran.status
    return _verified(plan, current)


def _verified(plan: UpdatePlan, current: str) -> int:
    version = plan.release.version
    launcher = launcher_for(version)
    if launcher is None:
        seen = installed_version(find_launcher() or "aelix")
        print(
            f"aelix --update: ran {plan.display}, but `aelix --version` reports "
            f"{seen or 'nothing'}, not {version}.",
            file=sys.stderr,
        )
        return 1
    if is_pending(launcher):
        print(
            f"aelix {version} is installed ({launcher}); `aelix` starts it once every "
            f"aelix {current} has ended (ADR-0322 D3)."
        )
        return 0
    print(
        f"aelix {version} is installed ({launcher}); an aelix that is open keeps {current} until it restarts."
    )
    return 0


def _newest(current: str, usable: list[Release]) -> str:
    """The newest release this install would take, else the newest in the feed."""

    cur = uc._parse(current)
    eligible = [r for r in usable if cur is not None and (cur.is_prerelease or not r.prerelease)]
    newest = max(eligible or usable, key=lambda r: uc._parse(r.version))
    return newest.version if eligible else f"{newest.version}, a prerelease"


def _safe(value: object) -> str:
    from aelix_ai.utils.terminal_text import safe_for_terminal

    return safe_for_terminal(str(value))


# === the restart ===========================================================


@dataclass(frozen=True)
class RestartRequest:
    """Start *launcher* with *args* in *cwd* once this aelix has ended.

    With *plan* (an in-place install), run that update in the terminal first.
    *version*: what *launcher* must print when the restart runs (the install
    line's update; #124 X6). *args* is ``None`` until :func:`settle_restart`
    has read the session the TUI ended on; an unsettled request never restarts.
    """

    launcher: str
    args: tuple[str, ...] | None = None
    cwd: str | None = None
    plan: UpdatePlan | None = None
    current: str | None = None
    version: str | None = None


_launch: dict[str, Any] = {"argv": None, "env": None, "cwd": None}
_state: dict[str, Any] = {"restart": None, "in_flight": None, "signalled": False}


def note_launch(argv: list[str], env: dict[str, str] | None = None) -> None:
    """Record the launch's arguments, cwd and environment before ``.env`` is loaded.

    The update and the restarted aelix get the environment the user started
    aelix with: a cwd ``.env`` is loaded by the new aelix itself, under its own
    admission rules (ADR-0203), and is never handed on as if exported.
    """

    _launch["argv"] = list(argv)
    _launch["env"] = dict(os.environ if env is None else env)
    with contextlib.suppress(OSError):
        _launch["cwd"] = os.getcwd()


def launch_environment() -> dict[str, str]:
    env = _launch["env"]
    return dict(env) if env is not None else dict(os.environ)


def launch_argv() -> list[str]:
    argv = _launch["argv"]
    return list(argv) if argv is not None else []


def request_restart(request: RestartRequest) -> bool:
    """Record *request*; ``False`` (nothing recorded) once a signal is ending aelix."""

    if _state["signalled"]:
        return False
    _state["restart"] = request
    return True


def pending_restart() -> RestartRequest | None:
    return _state["restart"]


def take_restart() -> RestartRequest | None:
    request = _state["restart"]
    _state["restart"] = None
    return request


def note_signal_exit() -> None:
    """A SIGTERM or SIGHUP is ending the TUI: no restart, now or later (#124 F2).

    The TUI's handler aborts the turn and exits with status 0, so without this
    a "Restart now" chosen before the signal brought aelix back.
    """

    _state["signalled"] = True
    _state["restart"] = None


def settle_restart(
    *,
    session_file: str | None,
    cwd: str | None,
    model: tuple[str, str] | None = None,
    thinking: str | None = None,
) -> None:
    """Fill the recorded restart in from the session the TUI ended on (#124 X3, X5).

    Called once the input loop has ended: a ``/new`` or ``/resume`` that ran
    after "Restart now" is the session that opens, and the model, provider and
    thinking level are the ones the session has then.
    """

    request = _state["restart"]
    if request is None or _state["signalled"]:
        return
    args = restart_argv(
        launch_argv(), session_file, model=model, thinking=thinking, launch_cwd=_launch["cwd"]
    )
    _state["restart"] = dataclasses.replace(request, args=tuple(args), cwd=cwd)


def note_in_flight(version: str, log: Path) -> None:
    _state["in_flight"] = (version, str(log))


#: Options that choose the session or send a prompt; the restart picks its own.
_SESSION_FLAGS = frozenset(
    {"--continue", "-c", "--session", "--fork", "--resume", "-r"}
)
#: The model the session runs is put back from the runtime (:func:`settle_restart`),
#: unless the launch typed an API key, which belongs to the model it was typed
#: for (``entry._user_named_a_model``): then the launch's own stay.
_MODEL_FLAGS = frozenset({"--model", "--provider", "--thinking"})
_PROMPT_FLAGS = frozenset({"--print", "-p", "--export", "--list-models", "--update"})
#: Options whose value is a path, made absolute against the launch's cwd: the
#: restart runs in the session's cwd, which ``/resume`` can change (#124 X5).
_PATH_FLAGS = frozenset(
    {
        "--session-dir",
        "--system-prompt-file",
        "--append-system-prompt-file",
        "--agent-file",
        "--trust-extension-path",
    }
)
#: Options whose value is a path or a name: made absolute only when the
#: relative path exists from the launch's cwd.
_PATH_OR_NAME_FLAGS = frozenset({"--extension", "-e", "--skill", "--prompt-template", "--theme"})


def _absolute(name: str, value: str, launch_cwd: str | None) -> str:
    if launch_cwd is None or os.path.isabs(value) or value.startswith("~"):
        return value
    joined = os.path.join(launch_cwd, value)
    if name in _PATH_FLAGS or os.path.exists(joined):
        return os.path.normpath(joined)
    return value


def restart_argv(
    argv: list[str],
    session_file: str | None,
    *,
    model: tuple[str, str] | None = None,
    thinking: str | None = None,
    launch_cwd: str | None = None,
) -> list[str]:
    """The launch's own options for the restarted aelix, opening *session_file*.

    Kept: every option that configures the run (``--approve``, ``-e``,
    ``--offline``, ``--permission-mode``, ``--agent``, an extension's flag …),
    with a relative path made absolute against *launch_cwd*. Dropped: what
    picks a session (``-c``, ``-r``, ``--session``, ``--fork``, and
    ``--no-session`` when there is a session file to open: a ``/resume`` from a
    ``--no-session`` launch), what sends a prompt (messages, ``@file``s,
    everything after ``--``), and ``--model``, ``--provider`` and
    ``--thinking``, for which *model* (provider, id) and *thinking*, the ones
    the session has now, are given instead (#124 F3: a ``--no-session`` launch,
    or a new session with no message yet, has no record to restore them from).
    With ``--api-key`` typed the launch's three stay, and *model* and *thinking*
    are not added: the key belongs to the model it was typed for.
    """

    from aelix_coding_agent.cli.args import VALID_THINKING_LEVELS, _option_takes_value

    options = argv[: argv.index("--")] if "--" in argv else argv
    typed_key = any(arg.split("=", 1)[0] == "--api-key" for arg in options)
    kept: list[str] = []
    index = 0
    while index < len(options):
        arg = options[index]
        width = 2 if _option_takes_value(options, index) else 1
        name = arg.split("=", 1)[0]
        dropped = (
            not arg.startswith("-")
            or arg == "-"
            or name in _SESSION_FLAGS
            or (name == "--no-session" and bool(session_file))
            or name in _PROMPT_FLAGS
            or (name in _MODEL_FLAGS and not typed_key)
        )
        if not dropped:
            taken = options[index : index + width]
            if width == 2 and name in _PATH_FLAGS | _PATH_OR_NAME_FLAGS:
                taken = [arg, _absolute(name, taken[1], launch_cwd)]
            kept.extend(taken)
        index += width
    if not typed_key:
        if model is not None:
            kept += ["--provider", model[0], "--model", model[1]]
        if thinking in VALID_THINKING_LEVELS:
            kept += ["--thinking", str(thinking)]
    if session_file:
        kept += ["--session", session_file]
    return kept


def shown_argv(argv: list[str] | tuple[str, ...]) -> str:
    """*argv* quoted for a shell, with any ``--api-key`` value shown as ``REDACTED`` (#124 X5).

    A bare word, which the quoting leaves as it is (``<redacted>`` came out quoted).
    """

    shown: list[str] = []
    hide_next = False
    for arg in argv:
        if hide_next:
            shown.append("REDACTED")
            hide_next = False
        elif arg == "--api-key":
            shown.append(arg)
            hide_next = True
        elif arg.startswith("--api-key="):
            shown.append("--api-key=REDACTED")
        else:
            shown.append(arg)
    return _safe(shlex.join(shown))


def after_run(exit_code: int) -> int:
    """``main_sync``'s last step: say an update still runs, then restart if asked.

    Returns the exit status to end with: *exit_code*, or the restarted aelix's
    on Windows (POSIX replaces this process and never returns). No restart after
    a failed run, after a SIGTERM or SIGHUP (:func:`note_signal_exit`), or for a
    request :func:`settle_restart` never filled in.
    """

    try:
        in_flight = _state["in_flight"]
        _state["in_flight"] = None
        if in_flight is not None:
            version, log = in_flight
            print(f"aelix: the update to {version} is still running; its log: {log}", file=sys.stderr)
        request = take_restart()
        if request is None or exit_code != 0 or _state["signalled"] or request.args is None:
            return exit_code
        return restart(request)
    except KeyboardInterrupt:
        print("aelix: interrupted (Ctrl+C); not restarted.", file=sys.stderr)
        return 130


def restart(
    request: RestartRequest,
    *,
    platform: str | None = None,
    execve: Any = None,
    call: Any = None,
) -> int:
    """Start the aelix *request* names; on POSIX in place of this process.

    No terminal (stdin or stdout not a tty): nothing runs, an in-place update
    included (#124 X7), and the command to run is said. Otherwise an in-place
    update runs first, in the terminal; a launcher that must print the new
    version is asked again now (#124 X6: one switched back while the dialog
    was open is not started).
    """

    platform = sys.platform if platform is None else platform
    args = list(request.args or ())
    if not is_terminal():
        if request.plan is not None:
            print(
                "aelix: not updated, because this is no longer a terminal aelix can reopen in; "
                f"run: {request.plan.display}",
                file=sys.stderr,
            )
        else:
            print("aelix: not restarted, because this is no longer a terminal.", file=sys.stderr)
        return 0
    launcher = request.launcher
    if request.plan is not None:
        ran = run_plan_foreground(request.plan)
        if ran.interrupted:
            print(
                f"aelix: the update was interrupted (Ctrl+C) and exited {ran.status}; not restarted.",
                file=sys.stderr,
            )
            return 130
        version = request.plan.release.version
        new = launcher_for(version, platform=platform) if ran.status == 0 else None
        if new is None:
            print(
                f"aelix: the update to {version} did not install it ({ran.why or 'its launcher reports another version'}).",
                file=sys.stderr,
            )
        launcher = new or launcher
    elif request.version is not None:
        checked = launcher_for(request.version, platform=platform)
        if checked is None:
            seen = installed_version(launcher)
            print(
                f"aelix: not restarted: {launcher} reports {seen or 'no version'} now, not "
                f"{request.version}; run: {shown_argv(['aelix', *args])}",
                file=sys.stderr,
            )
            return 0
        launcher = checked
    if request.cwd:
        with contextlib.suppress(OSError):
            os.chdir(request.cwd)
    argv = [launcher, *args]
    env = launch_environment()
    with contextlib.suppress(Exception):
        sys.stdout.flush()
        sys.stderr.flush()
    try:
        if platform != "win32":
            (execve or os.execve)(launcher, argv, env)
            return 0  # only a stand-in execve returns
        # The console belongs to the child until it ends: a Ctrl+C there reaches
        # this process too, and ending here would hand the console to the shell.
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        return int((call or subprocess.call)(argv, env=env))
    except OSError as exc:
        print(
            f"aelix: could not start {launcher}: {_safe(exc)}; run: {shown_argv(['aelix', *args])}",
            file=sys.stderr,
        )
        return 1


def _is_tty(fd: int) -> bool:
    try:
        return os.isatty(fd)
    except OSError:
        return False


def is_terminal() -> bool:
    """Whether stdin and stdout are both a terminal, where a restart can reopen the TUI."""

    return _is_tty(0) and _is_tty(1)


__all__ = [
    "IN_PLACE",
    "LOG_NAME",
    "SIDE_BY_SIDE",
    "Outcome",
    "RestartRequest",
    "UpdatePlan",
    "after_run",
    "defer_version",
    "fetch_installer",
    "find_launcher",
    "installed_version",
    "is_pending",
    "is_terminal",
    "launch_argv",
    "launch_environment",
    "launcher_for",
    "log_path",
    "note_launch",
    "note_signal_exit",
    "offer_for",
    "offer_kind",
    "pending_restart",
    "plan_update",
    "request_restart",
    "restart",
    "restart_argv",
    "run_cli",
    "run_plan_background",
    "run_plan_foreground",
    "same_release",
    "settle_restart",
    "shown_argv",
    "skip_version",
    "take_restart",
]
