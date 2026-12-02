"""install.ps1 Step 2 finds uv where the Astral installer put it (#462), as install.sh does (#279).

THE DEFECT. After running Astral's installer, install.ps1 looked for uv in
``$env:USERPROFILE\\.local\\bin`` only. Astral's install.ps1 (0.13.12,
``Install-Binary``, lines 396-488) chooses among more places, in this order:
``UV_INSTALL_DIR``, ``CARGO_DIST_FORCE_INSTALL_DIR``, ``UV_UNMANAGED_INSTALL`` (flat,
or ``<dir>\\bin`` for a cargo home), then ``XDG_BIN_HOME``, then
``XDG_DATA_HOME\\..\\bin``, then ``$HOME\\.local\\bin``. So a uv installed anywhere
else stopped the line with ``uv still not found after install``, naming a directory
uv was never put in.

These rows run install.ps1's real Step 2 under pwsh (the default mode, and five
cases in each of the three modes of ``test_install_carry``) with ``Invoke-RestMethod`` answering a stand-in for Astral's
installer that copies an executable stub ``uv`` where the real one would put it for
that environment. Step 2 is followed by one line that prints which ``uv`` the
session now resolves; no stub is ever run (pwsh on macOS opens a file it cannot
execute with its default app). On ``127b5ff1`` all 30 rows fail, 29 with ``uv still
not found after install`` and the order row on the places it names; the
default-directory row fails there only off Windows, where ``'.local\\bin'`` is one
file name with a backslash in it. CI's install.ps1 e2e job runs the real installer
on Windows with ``UV_INSTALL_DIR`` naming another directory and uv off PATH.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.env_sandbox import child_env

_ROOT = Path(__file__).resolve().parents[2]
_PS1 = _ROOT / "install.ps1"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None,
    reason="the stub uv is a shell script; pwsh runs install.ps1's Step 2 where it is installed",
)

_MODES = {
    "ps1": "",
    # Windows PowerShell 5.1's way of passing native arguments (Codex r2 M2 of #926).
    "ps1-legacy": "$PSNativeCommandArgumentPassing = 'Legacy'\n",
    # pwsh 7.3+'s preference that makes a non-zero native exit raise under Stop.
    "ps1-native-stop": "$PSNativeCommandUseErrorActionPreference = $true\n",
}
_ALL_MODES = sorted(_MODES)
_LOST = "uv still not found after install"


def _step2() -> str:
    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    return text[text.index("    # -- Step 2: uv bootstrap") : text.index("    # -- Step 3:")]


def _test_have() -> str:
    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = text.index("function Test-Have {")
    return text[start : text.index("\n}\n", start) + 3]


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _run(
    tmp_path: Path,
    mode: str,
    env_for: dict[str, str],
    uv_lands_in: str,
    *,
    stale_uv_in: str | None = None,
    unset_home: bool = False,
    uv_version: str = "",
    installer: str = "ok",
    uv_dir_in: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """install.ps1's Step 2 with uv absent; the stand-in installer puts uv in
    ``uv_lands_in`` (``{home}`` is the sandbox HOME). ``stale_uv_in`` puts another
    executable uv there first. After Step 2 the run prints ``FOUND=<path>``, the uv
    the session resolves. ``unset_home`` takes HOME out, so pwsh's ``$HOME`` is empty.
    ``uv_version`` is the script's ``$UvVersion`` (UV_VERSION); the URL it downloads
    goes to ``<tmp_path>/astral-urls.txt``. ``installer`` ``exit`` or ``throw`` makes
    the stand-in end as Astral's 0.13.12 does with nowhere to put uv: its own catch
    runs ``exit 1`` (``exit``), or the error reaches the caller (``throw``).
    ``uv_dir_in`` makes a DIRECTORY named ``uv`` there (``uv.exe`` on Windows)."""

    home = tmp_path / "home"
    home.mkdir()
    target = uv_lands_in.format(home=home)
    staged = tmp_path / "staged" / "uv"
    _exe(staged, "echo fresh-uv\n")
    if stale_uv_in is not None:
        _exe(Path(stale_uv_in.format(home=home)) / "uv", "echo stale-uv\n")
    if uv_dir_in is not None:
        (Path(uv_dir_in.format(home=home)) / "uv").mkdir(parents=True)
    fake = tmp_path / "fake-uv-installer.ps1"
    body = {
        "ok": f"& /bin/mkdir -p {_q(target)}\n& /bin/cp -p {_q(str(staged))} {_q(target + '/uv')}\n",
        "exit": "Write-Host 'ERROR: could not find a valid path to install to'\nexit 1\n",
        "throw": "throw 'ERROR: could not find a valid path to install to'\n",
    }[installer]
    fake.write_text(body, encoding="utf-8")
    urls = tmp_path / "astral-urls.txt"
    script = tmp_path / "step2.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + _MODES[mode]
        + 'function Write-Log { param([string]$Message) Write-Host "aelix-install: $Message" }\n'
        + 'function Stop-WithError { param([string]$Message) Write-Host "aelix-install: ERROR: $Message"; exit 1 }\n'
        + _test_have()
        # A function is found before a cmdlet of the same name: the Astral download.
        + "function Invoke-RestMethod { param([string]$Uri, [switch]$UseBasicParsing) "
        + f"Add-Content -LiteralPath {_q(str(urls))} -Value $Uri; Get-Content -Raw -LiteralPath {_q(str(fake))} }}\n"
        + f"$UvVersion = {_q(uv_version)}\n"
        + "try {\n"
        + _step2()
        + "}\nfinally {}\n"
        + 'Write-Output "FOUND=$((Get-Command uv).Source)"\n',
        encoding="utf-8",
    )
    env = child_env(home, PATH=f"/usr/bin{os.pathsep}/bin", **{k: v.format(home=home) for k, v in env_for.items()})
    if unset_home:
        del env["HOME"]
    assert shutil.which("uv", path=env["PATH"]) is None, "uv must be absent for Step 2's bootstrap arm"
    return subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120, check=False,
    )


def _found(result: subprocess.CompletedProcess[str]) -> Path:
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("FOUND=")]
    assert len(lines) == 1, result.stdout + result.stderr
    return Path(lines[0][len("FOUND=") :])


def _same(found: Path, expected: str) -> bool:
    return found.exists() and os.path.samefile(found, Path(expected) / "uv")


_TABLE = [
    pytest.param({}, "{home}/.local/bin", id="default-home-local-bin"),
    pytest.param({"XDG_BIN_HOME": "{home}/xbin"}, "{home}/xbin", id="XDG_BIN_HOME"),
    pytest.param({"XDG_DATA_HOME": "{home}/data"}, "{home}/data/../bin", id="XDG_DATA_HOME"),
    pytest.param({"UV_INSTALL_DIR": "{home}/opt/uv"}, "{home}/opt/uv", id="UV_INSTALL_DIR"),
    pytest.param(
        {"UV_INSTALL_DIR": "{home}/opt/uv", "XDG_BIN_HOME": "{home}/xbin"}, "{home}/opt/uv",
        id="UV_INSTALL_DIR-over-XDG_BIN_HOME",
    ),
    # A cargo home: Astral's installer puts uv in <dir>\bin (its lines 413-426).
    pytest.param({"UV_INSTALL_DIR": "{home}/.cargo"}, "{home}/.cargo/bin", id="UV_INSTALL_DIR-cargo-home"),
    pytest.param({"UV_UNMANAGED_INSTALL": "{home}/ci-uv"}, "{home}/ci-uv", id="UV_UNMANAGED_INSTALL"),
    pytest.param({"CARGO_DIST_FORCE_INSTALL_DIR": "{home}/cd"}, "{home}/cd", id="CARGO_DIST_FORCE_INSTALL_DIR"),
]


@pytest.mark.parametrize(("env_for", "uv_lands_in"), _TABLE)
def test_step2_finds_the_bootstrapped_uv(tmp_path: Path, env_for: dict[str, str], uv_lands_in: str) -> None:
    result = _run(tmp_path, "ps1", env_for, uv_lands_in)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "installing uv (Astral)" in result.stdout
    assert _same(_found(result), uv_lands_in.format(home=tmp_path / "home")), result.stdout


@pytest.mark.parametrize("mode", _ALL_MODES)
@pytest.mark.parametrize(
    ("env_for", "uv_lands_in"),
    [p for p in _TABLE if p.id in ("default-home-local-bin", "XDG_DATA_HOME", "UV_INSTALL_DIR")],
)
def test_step2_finds_the_bootstrapped_uv_in_every_mode(
    tmp_path: Path, mode: str, env_for: dict[str, str], uv_lands_in: str
) -> None:
    result = _run(tmp_path, mode, env_for, uv_lands_in)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), uv_lands_in.format(home=tmp_path / "home")), result.stdout


def test_step2_names_every_place_it_looked_when_uv_is_nowhere(tmp_path: Path) -> None:
    result = _run(tmp_path, "ps1", {"XDG_DATA_HOME": "{home}/data"}, "{home}/somewhere-else")
    assert result.returncode == 1, result.stdout
    assert _LOST in result.stdout, result.stdout
    home = tmp_path / "home"
    assert f"'{home}/data/../bin'" in result.stdout, result.stdout
    assert f"'{home}/.local/bin'" in result.stdout, result.stdout
    assert "FOUND=" not in result.stdout


def test_step2_looks_in_the_astral_installers_order(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "ps1",
        {"UV_INSTALL_DIR": "{home}/opt/uv", "XDG_BIN_HOME": "{home}/xbin", "XDG_DATA_HOME": "{home}/data"},
        "{home}/somewhere-else",
    )
    assert _LOST in result.stdout, result.stdout
    home = tmp_path / "home"
    order = [f"'{home}/opt/uv'", f"'{home}/xbin'", f"'{home}/data/../bin'", f"'{home}/.local/bin'"]
    positions = [result.stdout.find(p) for p in order]
    assert -1 not in positions, (order, result.stdout)
    assert positions == sorted(positions), (order, result.stdout)


@pytest.mark.parametrize(
    ("env_for", "fresh_in", "stale_in"),
    [
        pytest.param({"UV_INSTALL_DIR": "{home}/opt/uv"}, "{home}/opt/uv", "{home}/.local/bin", id="UV_INSTALL_DIR"),
        pytest.param({"XDG_DATA_HOME": "{home}/data"}, "{home}/data/../bin", "{home}/.local/bin", id="XDG_DATA_HOME"),
        pytest.param(
            {"CARGO_DIST_FORCE_INSTALL_DIR": "{home}/cd", "XDG_BIN_HOME": "{home}/xbin"}, "{home}/cd", "{home}/xbin",
            id="CARGO_DIST_FORCE_INSTALL_DIR-over-XDG_BIN_HOME",
        ),
        pytest.param(
            {"UV_INSTALL_DIR": "{home}/opt/uv"}, "{home}/opt/uv", "{home}/opt/uv/bin", id="flat-before-dir-bin"
        ),
    ],
)
def test_step2_first_uv_found_wins_over_a_stale_one(
    tmp_path: Path, env_for: dict[str, str], fresh_in: str, stale_in: str
) -> None:
    result = _run(tmp_path, "ps1", env_for, fresh_in, stale_uv_in=stale_in)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), fresh_in.format(home=tmp_path / "home")), result.stdout


@pytest.mark.parametrize("mode", _ALL_MODES)
def test_step2_does_not_need_home_when_the_install_dir_is_named(tmp_path: Path, mode: str) -> None:
    result = _run(tmp_path, mode, {"UV_INSTALL_DIR": "{home}/opt/uv"}, "{home}/opt/uv", unset_home=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), str(tmp_path / "home" / "opt" / "uv")), result.stdout


@pytest.mark.parametrize("mode", _ALL_MODES)
def test_step2_says_home_is_empty_when_there_was_nowhere_to_look(tmp_path: Path, mode: str) -> None:
    """#464 item 1, install.ps1's half. By code reading, Astral's installer 0.13.12
    itself stops first in this case (``could not find a valid path to install to``,
    its lines 486-488, then its own ``exit 1``), so only a stand-in reaches this
    message; it was not run (that installer does not run on macOS)."""

    result = _run(tmp_path, mode, {}, "{home}/somewhere-else", unset_home=True)
    assert result.returncode == 1, result.stdout
    assert "(looked in:)" not in result.stdout, result.stdout
    assert "$HOME is empty" in result.stdout, result.stdout
    for name in ("UV_INSTALL_DIR", "CARGO_DIST_FORCE_INSTALL_DIR", "UV_UNMANAGED_INSTALL", "XDG_BIN_HOME", "XDG_DATA_HOME"):
        assert name in result.stdout, (name, result.stdout)


def test_step2_says_why_it_did_not_look_in_local_bin_without_home(tmp_path: Path) -> None:
    result = _run(tmp_path, "ps1", {"XDG_BIN_HOME": "{home}/xbin"}, "{home}/somewhere-else", unset_home=True)
    assert result.returncode == 1, result.stdout
    xbin = tmp_path / "home" / "xbin"
    assert f"(looked in: '{xbin}' '{xbin}/bin'; not in $HOME\\.local\\bin, because $HOME is empty)" in result.stdout, (
        result.stdout
    )


def _astral_urls(tmp_path: Path) -> list[str]:
    return (tmp_path / "astral-urls.txt").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize(
    ("uv_version", "url"),
    [("0.11.19", "https://astral.sh/uv/0.11.19/install.ps1"), ("", "https://astral.sh/uv/install.ps1")],
    ids=["UV_VERSION", "newest"],
)
def test_uv_version_takes_astrals_installer_for_that_version(tmp_path: Path, uv_version: str, url: str) -> None:
    """#464's open item (Codex review Y10), install.ps1's half. Before the fix round the
    line downloaded the newest installer and set UV_INSTALL_VERSION, which no Astral
    installer reads, so the UV_VERSION row fails there."""

    result = _run(tmp_path, "ps1", {}, "{home}/.local/bin", uv_version=uv_version)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _astral_urls(tmp_path) == [url]


@pytest.mark.parametrize("mode", _ALL_MODES)
def test_home_is_said_to_be_empty_before_an_installer_that_exits(tmp_path: Path, mode: str) -> None:
    """#464 item 1 (Codex review Y7): Astral's installer, with nowhere to put uv, runs
    its own ``exit 1``, which ends install.ps1 at once, so the line says ``$HOME`` is
    empty before running it. Before the fix round nothing said so."""

    result = _run(tmp_path, mode, {}, "{home}/.local/bin", unset_home=True, installer="exit")
    assert result.returncode == 1, result.stdout
    out = result.stdout
    assert "could not find a valid path" in out, out
    note = out.find("aelix-install: $HOME is empty: the uv installer puts uv in $HOME\\.local\\bin")
    assert -1 < note < out.find("could not find a valid path"), out
    assert "None is set" in out, out


def test_home_is_not_mentioned_when_a_directory_is_named(tmp_path: Path) -> None:
    result = _run(
        tmp_path, "ps1", {"UV_INSTALL_DIR": "{home}/opt/uv"}, "{home}/opt/uv", unset_home=True, installer="exit"
    )
    assert result.returncode == 1, result.stdout
    assert "None is set" not in result.stdout, result.stdout


def test_a_failed_uv_install_says_home_is_empty(tmp_path: Path) -> None:
    """The installer's error reaches the line's catch: its "uv install failed" says
    ``$HOME`` is empty too. Before the fix round it did not."""

    result = _run(tmp_path, "ps1", {}, "{home}/.local/bin", unset_home=True, installer="throw")
    assert result.returncode == 1, result.stdout
    assert (
        "aelix-install: ERROR: uv install failed: ERROR: could not find a valid path to install to "
        "$HOME is empty:" in result.stdout
    ), result.stdout


@pytest.mark.parametrize("mode", _ALL_MODES)
@pytest.mark.parametrize(
    ("env_for", "fresh_in", "stale_in"),
    [
        pytest.param({"UV_INSTALL_DIR": "{home}/.cargo"}, "{home}/.cargo/bin", "{home}/.cargo", id="HOME-cargo"),
        pytest.param(
            {"CARGO_HOME": "{home}/cargo", "UV_INSTALL_DIR": "{home}/cargo"}, "{home}/cargo/bin", "{home}/cargo",
            id="CARGO_HOME",
        ),
    ],
)
def test_step2_a_cargo_home_looks_in_its_bin_first(
    tmp_path: Path, mode: str, env_for: dict[str, str], fresh_in: str, stale_in: str
) -> None:
    """Astral's cargo-home rule (Codex review Y5): uv went to ``<dir>\\bin``, and a
    stale ``<dir>\\uv.exe`` must not win. Before the fix round the flat ``<dir>`` came
    first and these rows found the stale one."""

    result = _run(tmp_path, mode, env_for, fresh_in, stale_uv_in=stale_in)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), fresh_in.format(home=tmp_path / "home")), result.stdout


def test_step2_cargo_dist_force_install_dir_comes_before_uv_unmanaged_install(tmp_path: Path) -> None:
    """Both named (Codex review Y12): swapping the two in the search fails this row."""

    result = _run(
        tmp_path, "ps1", {"CARGO_DIST_FORCE_INSTALL_DIR": "{home}/cd", "UV_UNMANAGED_INSTALL": "{home}/ci-uv"},
        "{home}/cd", stale_uv_in="{home}/ci-uv",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), str(tmp_path / "home" / "cd")), result.stdout


def test_step2_a_directory_named_uv_is_not_uv(tmp_path: Path) -> None:
    """A directory named ``uv`` (``uv.exe`` on Windows) in UV_INSTALL_DIR, and uv in
    ``<dir>/bin`` as an installer before 0.5.0 puts it: ``-PathType Leaf`` skips the
    directory (verify F3, mutant E13). Without it the line stopped with ``uv still not
    found after install; add '<dir>' to PATH``."""

    result = _run(tmp_path, "ps1", {"UV_INSTALL_DIR": "{home}/src"}, "{home}/src/bin", uv_dir_in="{home}/src")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), str(tmp_path / "home" / "src" / "bin")), result.stdout


@pytest.mark.parametrize(
    ("env_for", "uv_lands_in"),
    [
        pytest.param({}, "{home}/.cargo/bin", id="HOME-cargo"),
        pytest.param({"CARGO_HOME": "{home}/cargo"}, "{home}/cargo/bin", id="CARGO_HOME"),
    ],
)
def test_step2_finds_where_an_installer_before_0_5_puts_uv(
    tmp_path: Path, env_for: dict[str, str], uv_lands_in: str
) -> None:
    """With nothing named, an Astral installer before 0.5.0 (UV_VERSION) puts uv in
    the cargo home's bin. Before the fix round: ``uv still not found after install``."""

    result = _run(tmp_path, "ps1", env_for, uv_lands_in, uv_version="0.4.30")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _same(_found(result), uv_lands_in.format(home=tmp_path / "home")), result.stdout
