"""#934 (ADR-0322): the install line installs beside the aelix that runs.

Until #934 both installers ran ``uv tool install --force`` on the one tool
environment, and uv deletes that environment entry by entry before it builds the
new one, with no rollback: on Windows a running aelix held its files and the
install stopped half-way with os error 5 or 32, with neither version left working
(#934's table). Now each install builds a version directory of its own, switches
only once that environment's own ``aelix --version`` prints its version, deletes a
version only when nothing runs from it, and takes a lock.

These rows EXECUTE each installer's real Step 5 (install.sh under sh; install.ps1
under pwsh where it is installed, in Windows PowerShell 5.1's argument passing and
in pwsh 7.3+'s native-error mode too) with the stub uv of
``test_install_carry.py``, whose ``tool install`` puts a stub environment where it
was told to build. On pwsh outside Windows the junction is a symlink (install.ps1's
``New-DirLink``) and process discovery is ``Get-Process``; the Windows e2e jobs in
.github/workflows/ci.yml run the real thing (junction, Win32_Process, the waiter).
Each row fails on the commit before #934, which had no version directories.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.env_sandbox import child_env
from tests.packaging_gate.test_install_carry import _SHELLS, _exe, _Step5

_ROOT = Path(__file__).resolve().parents[2]
_SH = _ROOT / "install.sh"
_PS1 = _ROOT / "install.ps1"


def _target(path: Path) -> Path:
    return Path(os.readlink(path))


def _launcher(box: _Step5) -> Path:
    return box.bin / ("aelix" if box.shell == "sh" else "aelix.exe")


def _hold(box: _Step5, *dirs: Path) -> None:
    """Make ``dirs`` look like directories a running aelix runs from: a stub ``ps``
    whose listing names a python under each (install.sh), or a ``Get-Holders`` that
    reports one for each (install.ps1, whose real one asks Win32_Process)."""

    if box.shell == "sh":
        lines = ["    1 /sbin/launchd"] + [f" 4242 {d}/bin/python {box.bin}/aelix --mode rpc" for d in dirs]
        _exe(box.root / "stubs" / "ps", "".join(f"echo '{ln}'\n" for ln in lines))
    else:
        listed = ", ".join("'" + str(d).replace("'", "''") + "'" for d in dirs)
        box.ps1_prelude = (
            "function Get-Holders { param([string]$Dir)\n"
            f"    foreach ($h in @({listed})) {{ if ($h -eq $Dir -or $h.StartsWith($Dir.TrimEnd('/') + '/')) {{ '4242 ' + $h + '/Scripts/python.exe' }} }}\n"
            "}\n"
            "function Start-SwitchWaiter { param([string]$Script, [string]$VRoot, [string]$ToolLink, [string]$ParkRoot)\n"
            f"    Set-Content -LiteralPath '{box.root / 'waiter-started'}' -Value ($VRoot + '|' + $ToolLink + '|' + $ParkRoot)\n"
            "}\n"
        )


def _release(box: _Step5) -> None:
    if box.shell == "sh":
        (box.root / "stubs" / "ps").unlink(missing_ok=True)
    else:
        box.ps1_prelude = ""


def _versions(box: _Step5) -> list[str]:
    return sorted(p.name for p in box.vroot.iterdir() if not p.name.startswith(".")) if box.vroot.exists() else []


def _parked(box: _Step5) -> list[Path]:
    return sorted(box.root.glob(".aelix-legacy-*"))


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_first_install_builds_a_version_and_points_aelix_at_it(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    env = box.vroot / "0.1.1" / "aelix"
    assert _versions(box) == ["0.1.1"]
    assert _target(box.tools / "aelix") == env
    if shell == "sh":
        # The launcher is a symlink straight to the version's own script, whose
        # shebang names that version's python: a session runs from the real path.
        assert _target(box.bin / "aelix") == env / "bin" / "aelix"
    else:
        # The trampoline uv made once, with its default directories, starts
        # <uv tool dir>\aelix\Scripts\python.exe: the junction.
        assert (box.bin / "aelix.exe").is_file()
    assert _parked(box) == [], "the directory uv made for the launcher is deleted"
    assert not (box.vroot / ".lock").exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_install_before_934_is_replaced_by_a_link_when_nothing_runs_from_it(
    tmp_path: Path, shell: str
) -> None:
    box = _Step5(tmp_path, shell)
    box.with_lines = []
    if shell != "sh":
        box.bin.mkdir(parents=True)
        _exe(box.bin / "aelix.exe", "echo the launcher made before #934\n")
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 1, calls  # no second install for a launcher: one exists
    env = box.vroot / "0.1.1" / "aelix"
    assert (box.tools / "aelix").is_symlink() and _target(box.tools / "aelix") == env
    assert _parked(box) == [], "the pre-#934 directory is moved out and deleted"
    if shell == "sh":
        assert _target(box.bin / "aelix") == env / "bin" / "aelix"
    else:
        # Never written once it exists: a running trampoline cannot be replaced.
        assert (box.bin / "aelix.exe").read_text(encoding="utf-8").endswith("echo the launcher made before #934\n")


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_running_session_of_an_install_before_934_keeps_its_directory(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell)
    box.with_lines = []
    _hold(box, box.env)
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.env.is_dir() and not box.env.is_symlink(), "the directory a session runs from is not touched"
    assert (box.env / "uv-receipt.toml").exists()
    assert _versions(box) == ["0.1.1"]
    if shell == "sh":
        # POSIX: the launcher switches at once; the old directory waits for a later install.
        assert _target(box.bin / "aelix") == box.vroot / "0.1.1" / "aelix" / "bin" / "aelix"
        assert "still runs, so it stays there until an install after its sessions end" in result.stdout
        assert "1 open aelix process(es) keep running" in result.stdout
    else:
        # Windows: the launcher cannot change while it runs; the switch waits.
        assert (box.vroot / ".pending").read_text(encoding="utf-8").strip() == "0.1.1"
        started = (box.root / "waiter-started").read_text(encoding="utf-8").strip().split("|")
        assert started == [str(box.vroot), str(box.tools / "aelix"), str(box.root)]
        assert "takes over when the 1 open aelix process(es)" in result.stdout
    # The session ended: the next install moves the old directory out.
    _release(box)
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (box.tools / "aelix").is_symlink()
    assert _parked(box) == []
    assert not (box.vroot / ".pending").exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_version_a_session_runs_is_kept_until_it_ends(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    assert box.run(0)[0].returncode == 0
    first = box.vroot / "0.1.1"
    (first / "marker").write_text("the first build", encoding="utf-8")
    # A session runs from it while the line runs again: the new build takes the
    # next free name and the session's version stays.
    _hold(box, first / "aelix")
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _versions(box) == ["0.1.1", "0.1.1.1"]
    assert (first / "marker").exists()
    assert _target(box.tools / "aelix") == box.vroot / "0.1.1.1" / "aelix"
    assert "1 open aelix process(es) keep running" in result.stdout
    # It ended: the next install deletes it.
    _release(box)
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (first / "marker").exists()
    assert len(_versions(box)) == 1


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_failed_build_leaves_the_installed_version_as_it_was(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    launcher = _launcher(box)
    before = (os.readlink(launcher) if launcher.is_symlink() else launcher.read_bytes(), _target(box.tools / "aelix"))
    (box.vroot / "0.1.1" / "aelix" / "lib" / "python3.12" / "site-packages" / "aelix-0.1.1.dist-info").mkdir(parents=True)
    (box.vroot / "0.1.1" / "aelix" / "Lib" / "site-packages" / "aelix-0.1.1.dist-info").mkdir(parents=True)
    result, _ = box.run(1)
    assert result.returncode == 1
    assert "ERROR: uv tool install failed for 'aelix[tui]==0.1.1'" in result.stdout
    assert "aelix 0.1.1 is still installed and unchanged." in result.stdout
    after = (os.readlink(launcher) if launcher.is_symlink() else launcher.read_bytes(), _target(box.tools / "aelix"))
    assert after == before
    assert _versions(box) == ["0.1.1"], "the failed build's directory is removed"
    assert not (box.vroot / ".lock").exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_failed_first_install_says_nothing_was_installed(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    result, _ = box.run(1)
    assert result.returncode == 1
    assert "Nothing was installed." in result.stdout
    assert _versions(box) == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_build_that_reports_another_version_is_not_switched_to(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell)
    box.dist_infos = {"aelix-0.1.0": False}
    box.new_version = "9.9.9"
    result, _ = box.run(0)
    assert result.returncode == 1
    assert "printed '9.9.9' for --version, not 0.1.1, so aelix was not switched to it" in result.stdout
    assert "aelix 0.1.0 is still installed and unchanged." in result.stdout
    assert box.env.is_dir() and not box.env.is_symlink()
    assert _versions(box) == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_live_install_lock_stops_the_line(tmp_path: Path, shell: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    result, calls = box.run(0)
    assert result.returncode == 1
    assert f"another aelix install is running (pid {os.getpid()})" in result.stdout
    assert calls == []
    assert (lock / "pid").read_text(encoding="utf-8").strip() == str(os.getpid()), "not this run's to remove"
    assert _versions(box) == []
    assert not box.tmp.exists(), "the download directory goes, by the script's own state lines"


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_lock_whose_owner_is_gone_is_taken_over(tmp_path: Path, shell: str) -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{gone.pid}\n", encoding="utf-8")
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _versions(box) == ["0.1.1"]
    assert not lock.exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_the_interpreter_hint_only_when_no_interpreter_is_installed(tmp_path: Path, shell: str) -> None:
    """The old message named the interpreter range and UV_PYTHON_DOWNLOADS after
    every failure, os error 5 included (#934): now only when ``uv python find``
    finds nothing inside the request."""

    for found, hint in ((0, False), (2, True)):
        box = _Step5(tmp_path / str(found), shell, existing=False)
        stub = box.root / "stubs" / "uv"
        stub.rename(box.root / "stubs" / "uv-real")
        _exe(stub, f'if [ "$1 $2" = "python find" ]; then exit {found}; fi\nexec "{box.root / "stubs" / "uv-real"}" "$@"\n')
        result, _ = box.run(1)
        assert result.returncode == 1
        assert ("No Python inside that request is installed here" in result.stdout) is hint, result.stdout


def test_both_installers_share_the_layout_and_say_why_windows_waits() -> None:
    """The shared steps carry the same names in both scripts; what only Windows
    has (the junction, the waiter, ``.pending``) is named as Windows-only, with
    its reason, rather than silently missing from install.sh."""

    sh = _SH.read_text(encoding="utf-8")
    ps1 = _PS1.read_text(encoding="utf-8")
    assert '"$XDG_DATA_HOME/aelix/versions"' in sh and '"$HOME/.local/share/aelix/versions"' in sh
    assert "Join-Path $localData 'aelix\\versions'" in ps1
    for name in (".lock", ".aelix-legacy-"):
        assert name in sh and name in ps1, name
    assert 'new_name="$version.$_k"' in sh and '$newName = "$version.$k"' in ps1
    # Windows-only, by design (ADR-0322): a running uv trampoline cannot be
    # replaced (WinError 32), so the launcher stays and a junction moves; POSIX
    # replaces its launcher symlink with rename(2) and has nothing to wait for.
    assert "mklink /J" in ps1 and "mklink" not in sh
    assert ".pending" in ps1 and ".pending" not in sh
    # ... and install.sh says, in its Step 5a comment, what it does instead.
    assert "launcher still switches, and the old directory stays where it is" in sh.replace("\n# ", " ")


@pytest.mark.parametrize("shell", _SHELLS)
def test_the_new_version_checks_and_verifies_what_was_carried(tmp_path: Path, shell: str) -> None:
    """ADR-0321's check and `extension verify` run on the NEW environment, which is
    not the one aelix runs until the switch (ADR-0322 D6)."""

    box = _Step5(tmp_path, shell)
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    new = box.vroot / "0.1.1" / "aelix"
    for log in ("ran-check", "ran-verify"):
        ran = (box.root / log).read_text(encoding="utf-8").split()
        assert ran and all(Path(r).parent.parent == new for r in ran), (log, ran)


@pytest.mark.parametrize("shell", [p for p in _SHELLS if p.values[0] == "sh"])
@pytest.mark.parametrize("slash", [False, True])
def test_the_current_version_is_the_one_the_launcher_runs(tmp_path: Path, shell: str, slash: bool) -> None:
    """POSIX: while a session of a pre-#934 install still runs, uv's tool path stays
    that install's directory, and the launcher already runs the version after it.
    The next install reads that version (the launcher's), not the old directory,
    and keeps it; also with a trailing slash on XDG_DATA_HOME, which made the
    launcher's path look like another directory (review C9)."""

    box = _Step5(tmp_path, shell)
    box.with_lines = []
    _hold(box, box.env)
    assert box.run(0)[0].returncode == 0
    if slash:
        box.extra_env = {"XDG_DATA_HOME": str(box.root / ".local" / "share") + "/"}
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    first = box.vroot / "0.1.1" / "aelix"
    assert f"reading what the current aelix environment holds ({first})" in result.stdout
    assert _versions(box) == ["0.1.1.1"], "the version the launcher ran is replaced, not kept beside"
    assert box.env.is_dir() and not box.env.is_symlink()
    # The session runs the old directory, not the version replaced: it is not counted
    # as one of that version's (review round 2, the F3 count matches uv's tool path
    # only where it leads to the version replaced).
    assert "open aelix process(es)" not in result.stdout


# === #934 review round 1 (ADR-0322) ==========================================

_ROOT_USER = hasattr(os, "geteuid") and os.geteuid() == 0
_NOT_ROOT = pytest.mark.skipif(_ROOT_USER, reason="root writes into a read-only directory anyway")
_SH_ONLY = [p for p in _SHELLS if p.values[0] == "sh"]


def _built_elsewhere(box: _Step5, name: str, version: str) -> str:
    """sh lines doing what another install's switch does: the version ``name`` built
    beside the current one, then the launcher (POSIX) and uv's tool path pointed at it."""

    env = box.vroot / name / "aelix"
    lines = (
        f'mkdir -p "{box.vroot / name}"\n'
        f'cp -R "{box.vroot / "0.1.1" / "aelix"}" "{env}"\n'
        f'mkdir -p "{env}/lib/python3.12/site-packages/aelix-{version}.dist-info" '
        f'"{env}/Lib/site-packages/aelix-{version}.dist-info"\n'
        f'ln -sfn "{env}" "{box.tools}/aelix"\n'
    )
    if box.shell == "sh":
        lines += f'ln -sfn "{env}/bin/aelix" "{box.bin}/aelix"\n'
    return lines


def _wrap_uv(box: _Step5, after_install: str) -> None:
    """The stub uv, with sh lines run after each `tool install` it makes."""

    stub = box.root / "stubs" / "uv"
    real = box.root / "stubs" / "uv-real"
    stub.rename(real)
    _exe(stub, f'"{real}" "$@"; rc=$?\nif [ "$1 $2" = "tool install" ]; then\n{after_install}fi\nexit $rc\n')


@pytest.mark.parametrize("shell", _SHELLS)
def test_the_current_version_is_read_under_the_lock(tmp_path: Path, shell: str) -> None:
    """Review X1: the layout used to be read before the lock, so an install that
    switched while this one waited for the lock looked old to it: its version was
    deleted before the build and, when the build then failed, the launcher led
    nowhere while the last line named the version before. The other install here
    switches to 0.1.2 and lets the lock go while this one waits (``sleep`` /
    ``Start-Sleep`` in the lock loop, for a lock whose pid is not written yet)."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    lock = box.vroot / ".lock"
    lock.mkdir()
    once = box.root / "switched"
    other = f'if [ ! -e "{once}" ]; then\n{_built_elsewhere(box, "0.1.2", "0.1.2")}rm -rf "{lock}"\n: > "{once}"\nfi\n'
    if shell == "sh":
        _exe(box.root / "stubs" / "sleep", other)
    else:
        _exe(box.root / "other-install", other)
        box.ps1_prelude = (
            "function Start-Sleep { param([int]$Seconds, [int]$Milliseconds) "
            f"& '{box.root / 'other-install'}' }}\n"
        )
    result, _ = box.run(1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert once.exists(), "the other install ran while this one waited"
    new = box.vroot / "0.1.2" / "aelix"
    assert f"reading what the current aelix environment holds ({new})" in result.stdout
    assert "aelix 0.1.2 is still installed and unchanged." in result.stdout
    assert (new / "uv-receipt.toml").exists()
    assert _target(box.tools / "aelix") == new
    if shell == "sh":
        assert _target(box.bin / "aelix") == new / "bin" / "aelix"


@pytest.mark.parametrize("spelling", ["trailing-slash", "no-receipt", "other-tool-dirs"])
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_failed_install_keeps_the_version_the_links_lead_to(tmp_path: Path, shell: str, spelling: str) -> None:
    """Review C5: the current version was recognised by the text of its path and by
    its receipt, and the pass before the build deleted what it did not recognise:
    with a trailing slash on XDG_DATA_HOME (LOCALAPPDATA), with no uv-receipt.toml,
    or with uv's tool and bin directories moved and the versions shared. A build
    that then failed left the launcher leading nowhere. Nothing outside the new
    directory changes before the switch now, and after it nothing the launcher or
    uv's tool path leads into (compared as physical paths) is deleted."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    first = box.vroot / "0.1.1" / "aelix"
    if spelling == "trailing-slash":
        if shell == "sh":
            box.extra_env = {"XDG_DATA_HOME": str(box.root / ".local" / "share") + "/"}
        else:
            box.extra_env = {"LOCALAPPDATA": str(box.root / "AppData" / "Local") + "/"}
    elif spelling == "no-receipt":
        (first / "uv-receipt.toml").unlink()
    else:
        stub = box.root / "stubs" / "uv"
        stub.rename(box.root / "stubs" / "uv-real")
        _exe(
            stub,
            f'case "$1 $2 ${{3-}}" in\n'
            f'  "tool dir --bin") echo "{box.root / "bin2"}" ;;\n'
            f'  "tool dir ") echo "{box.root / "tools2"}" ;;\n'
            f'  *) exec "{box.root / "stubs" / "uv-real"}" "$@" ;;\n'
            f"esac\n",
        )
    result, _ = box.run(1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (first / "bin").is_dir(), "the version aelix runs is not deleted"
    assert _versions(box) == ["0.1.1"]
    assert (box.tools / "aelix").resolve() == first
    if shell == "sh":
        assert (box.bin / "aelix").resolve() == (first / "bin" / "aelix")
    if spelling == "no-receipt":
        assert "The aelix installed before is still installed and unchanged." in result.stdout
    if spelling == "trailing-slash":
        # ... and a run that works reads, and replaces, the same version.
        result, _ = box.run(0)
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"reading what the current aelix environment holds ({first})" in result.stdout
        assert _versions(box) == ["0.1.1.1"]
        # The versions directory is used in its physical form: no "//" in what is written.
        if shell == "sh":
            assert os.readlink(box.bin / "aelix") == str(box.vroot / "0.1.1.1" / "aelix" / "bin" / "aelix")
        assert os.readlink(box.tools / "aelix") == str(box.vroot / "0.1.1.1" / "aelix")


@pytest.mark.parametrize("shell", _SHELLS)
def test_nothing_outside_the_new_directory_changes_before_the_switch(tmp_path: Path, shell: str) -> None:
    """Review C1/F5 (lead's call): the old versions and a parked pre-#934 directory
    used to be deleted before the build. They go after a switch only, so a failed
    install changes nothing outside the directory it built and removed."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    old = box.vroot / "0.0.9" / "aelix"
    old.mkdir(parents=True)
    parked = box.root / ".aelix-legacy-1-1"
    parked.mkdir()
    assert box.run(1)[0].returncode == 1
    assert old.is_dir() and parked.is_dir()
    assert _versions(box) == ["0.0.9", "0.1.1"]
    # After a switch they go.
    assert box.run(0)[0].returncode == 0
    assert _versions(box) == ["0.1.1.1"]
    assert _parked(box) == []


@pytest.mark.parametrize("how", ["holders", "listing"])
@pytest.mark.parametrize("shell", _SHELLS)
def test_old_versions_stay_when_the_processes_cannot_be_listed(tmp_path: Path, shell: str, how: str) -> None:
    """Review F5 (mutant S2): a process listing that fails counts every directory as
    in use; it is not "nobody runs from it". ``holders``/``Get-Holders`` failing, or
    the listing under them: install.sh's ``ps`` failing where there is no /proc to
    fall back to (a stub ``uname`` says Darwin, which has none), install.ps1's
    Win32_Process and ``Get-Process`` both listing nothing."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    parked = box.root / ".aelix-legacy-1-1"
    parked.mkdir()
    if how == "holders" and shell == "sh":
        box.sh_override = "holders() { return 2; }\n"
    elif how == "holders":
        box.ps1_prelude = "function Get-Holders { param([string]$Dir) throw 'cannot list the processes' }\n"
    elif shell == "sh":
        _exe(box.root / "stubs" / "uname", "echo Darwin\n")
        _exe(box.root / "stubs" / "ps", "exit 1\n")
    else:
        box.ps1_prelude = (
            "function Get-CimInstance { throw 'no CIM here' }\n"
            "function Get-Process { param([int]$Id, $ErrorAction) }\n"
        )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _versions(box) == ["0.1.1", "0.1.1.1"]
    assert parked.is_dir()


@pytest.mark.parametrize("how", ["exit-7", "stderr"])
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_build_whose_version_check_fails_is_not_switched_to(tmp_path: Path, shell: str, how: str) -> None:
    """Review C7: the version check took a build whose ``aelix --version`` printed
    the version and exited 7, or printed it on stderr alone. Exit 0 and the version
    on stdout, both."""

    box = _Step5(tmp_path, shell)
    box.dist_infos = {"aelix-0.1.0": False}
    if how == "exit-7":
        box.version_code = 7
    else:
        box.version_to_stderr = True
    result, _ = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "for --version, not 0.1.1, so aelix was not switched to it" in result.stdout
    assert ("exited 7" in result.stdout) is (how == "exit-7")
    assert "aelix 0.1.0 is still installed and unchanged." in result.stdout
    assert box.env.is_dir() and not box.env.is_symlink()
    assert _versions(box) == []


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_versions_directory_that_takes_no_lock_stops_the_line(tmp_path: Path, shell: str) -> None:
    """Review C11: a read-only versions directory with no lock in it made the lock
    loop take over a lock that was not there, forever."""

    box = _Step5(tmp_path, shell, existing=False)
    box.vroot.mkdir(parents=True)
    box.vroot.chmod(0o555)
    box.timeout = 30
    try:
        result, calls = box.run(0)
    finally:
        box.vroot.chmod(0o755)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "cannot create the install lock" in result.stdout
    assert "taking over" not in result.stdout
    assert calls == []


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_tool_path_that_cannot_follow_keeps_the_version_it_leads_to(tmp_path: Path, shell: str) -> None:
    """Review C4: uv's tool directory read-only, the launcher's writable. The launcher
    switches; uv's tool path cannot, and it is said. It still leads to the version
    before, which is kept rather than deleted under it."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    box.tools.chmod(0o555)
    try:
        result, _ = box.run(0)
    finally:
        box.tools.chmod(0o755)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"could not point {box.tools / 'aelix'} at" in result.stdout
    assert _target(box.bin / "aelix") == box.vroot / "0.1.1.1" / "aelix" / "bin" / "aelix"
    assert (box.tools / "aelix").resolve() == box.vroot / "0.1.1" / "aelix"
    assert _versions(box) == ["0.1.1", "0.1.1.1"]


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_tool_directory_that_is_a_file_does_not_stop_the_line_after_the_switch(tmp_path: Path, shell: str) -> None:
    """Review C7 (second half): with uv's tool directory a regular file, the launcher
    switched and then ``mkdir -p`` of that directory failed under ``set -e``, so the
    last line was mkdir's error after a working switch. It is said instead."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    box.tools.parent.mkdir(parents=True, exist_ok=True)
    box.tools.write_text("not a directory\n", encoding="utf-8")
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"could not create {box.tools}" in result.stdout
    assert _target(box.bin / "aelix") == box.vroot / "0.1.1" / "aelix" / "bin" / "aelix"


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_signal_just_after_the_switch_keeps_the_version_switched_to(tmp_path: Path, shell: str) -> None:
    """Review C6/N3: a TERM after the launcher's rename and before the script noted
    the switch made the cleanup delete the version the launcher had just been
    pointed at. A stub ``mv`` sends it at exactly that point."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    _exe(
        box.root / "stubs" / "mv",
        '/bin/mv "$@"; rc=$?\ncase "$*" in *"/.aelix-switch-"*) kill -TERM "$PPID" ;; esac\nexit $rc\n',
    )
    result, _ = box.run(0)
    assert result.returncode == 143, result.stdout + result.stderr
    new = box.vroot / "0.1.1.1" / "aelix"
    assert _target(box.bin / "aelix") == new / "bin" / "aelix"
    assert (new / "bin" / "aelix").is_file(), "the version the launcher leads to is kept"
    assert not (box.vroot / ".lock").exists()


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_stale_lock_another_install_took_first_is_given_back(tmp_path: Path, shell: str) -> None:
    """Review C12: two installs that found one stale lock could both take it, the
    second moving the first's live lock aside. The take-over now checks what it
    moved; here another install takes the lock between this one's check and its
    move (a stub ``mv``), and this one gives it back and stops."""

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{gone.pid}\n", encoding="utf-8")
    _exe(
        box.root / "stubs" / "mv",
        f'if [ "$1" = "{lock}" ]; then echo {os.getpid()} > "{lock}/pid"; fi\nexec /bin/mv "$@"\n',
    )
    result, calls = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"another aelix install is running (pid {os.getpid()})" in result.stdout
    assert (lock / "pid").read_text(encoding="utf-8").strip() == str(os.getpid())
    assert calls == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_install_whose_lock_was_taken_over_does_not_switch(tmp_path: Path, shell: str) -> None:
    """Review C12: an install whose lock another one took over (it judged this one
    gone) stops before the switch, deletes nothing, and leaves the lock to it."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    first = box.vroot / "0.1.1" / "aelix"
    lock = box.vroot / ".lock"
    _wrap_uv(box, f'  echo {os.getpid()} > "{lock}/pid"\n')
    result, _ = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"another aelix install took over the install lock (pid {os.getpid()})" in result.stdout
    assert _target(box.tools / "aelix") == first
    if shell == "sh":
        assert _target(box.bin / "aelix") == first / "bin" / "aelix"
    assert (lock / "pid").read_text(encoding="utf-8").strip() == str(os.getpid())
    assert _versions(box) == ["0.1.1"], "only its own build is removed"


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_install_whose_lock_was_taken_over_after_its_switch_deletes_nothing(tmp_path: Path, shell: str) -> None:
    """Review C12: the deletions after the switch check the lock too. Here it is taken
    over right after this install's last check before the switch (the holder scan of
    the current version, which runs next, rewrites it)."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    lock = box.vroot / ".lock"
    if shell == "sh":
        box.sh_override = f'holders() {{ echo {os.getpid()} > "{lock}/pid"; }}\n'
    else:
        box.ps1_prelude = (
            "function Get-Holders { param([string]$Dir) "
            f"[IO.File]::WriteAllText('{lock / 'pid'}', '{os.getpid()}') }}\n"
        )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _target(box.tools / "aelix") == box.vroot / "0.1.1.1" / "aelix"
    assert _versions(box) == ["0.1.1", "0.1.1.1"], "nothing deleted under another install's lock"
    assert (lock / "pid").read_text(encoding="utf-8").strip() == str(os.getpid())


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_framework_python_session_holds_its_version(tmp_path: Path, shell: str) -> None:
    """Review F1: on macOS a framework-build Python (Homebrew's, python.org's) re-spawns
    itself as Python.app, so a session's argv names no path under its version; the
    interpreter it was started as is in its initial environment
    (``__PYVENV_LAUNCHER__``), which ``ps -E`` shows. A stub ``ps`` lists the session
    that way: its environment only when asked with ``-E``."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    first = box.vroot / "0.1.1" / "aelix"
    app = "/opt/homebrew/Cellar/python@3.12/3.12.12/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python"
    _exe(box.root / "stubs" / "uname", "echo Darwin\n")
    _exe(
        box.root / "stubs" / "ps",
        f'env=""\ncase " $* " in *" -E "*) env=" TERM=xterm __PYVENV_LAUNCHER__={first}/bin/python HOME=/x" ;; esac\n'
        f'echo "    1 /sbin/launchd"\necho " 4242 {app} {box.bin}/aelix --mode rpc$env"\n',
    )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _versions(box) == ["0.1.1", "0.1.1.1"], "the session's version is kept"
    assert "1 open aelix process(es) keep running" in result.stdout


def _framework_python() -> str | None:
    """A framework-build Python 3 on this Mac (Apple's Command Line Tools one,
    python.org's, Homebrew's), or None."""

    import glob

    found = [
        "/Library/Developer/CommandLineTools/usr/bin/python3",
        *sorted(glob.glob("/Library/Frameworks/Python.framework/Versions/3.*/bin/python3")),
        *sorted(glob.glob("/opt/homebrew/opt/python@3.*/bin/python3.*")),
        *sorted(glob.glob("/usr/local/opt/python@3.*/bin/python3.*")),
    ]
    for exe in found:
        if not os.access(exe, os.X_OK):
            continue
        out = subprocess.run(
            [exe, "-I", "-c", "import sysconfig; print(sysconfig.get_config_var('PYTHONFRAMEWORK') or '')"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
        )
        if out.returncode == 0 and out.stdout.strip():
            return exe
    return None


def _sh_functions(*names: str) -> str:
    text = _SH.read_text(encoding="utf-8")
    out = []
    for name in names:
        one = re.search(rf"^{name}\(\) \{{ .* \}}$", text, re.MULTILINE)
        block = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", text, re.MULTILINE | re.DOTALL)
        found = one or block
        assert found, name
        out.append(found.group(0))
    return "\n".join(out) + "\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="framework-build Pythons are macOS's")
def test_holders_sees_a_real_framework_python_session(tmp_path: Path) -> None:
    """F1, measured: a venv on a real framework-build Python, a script in it run
    through a symlink as the launcher is; argv names Python.app and the launcher,
    and install.sh's ``holders`` still finds it under the version."""

    exe = _framework_python()
    if exe is None:
        pytest.skip("no framework-build Python on this Mac")
    version = tmp_path / "versions" / "0.1.1"
    env = version / "aelix"
    subprocess.run([exe, "-I", "-m", "venv", "--without-pip", str(env)], check=True, timeout=120)
    script = env / "bin" / "aelix"
    script.write_text(f"#!{env}/bin/python3\nimport time\nprint('ready', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    script.chmod(0o755)
    launcher = tmp_path / "bin" / "aelix"
    launcher.parent.mkdir()
    launcher.symlink_to(script)
    session = subprocess.Popen([str(launcher)], stdout=subprocess.PIPE)
    try:
        assert session.stdout is not None
        assert session.stdout.readline().strip() == b"ready"
        argv = subprocess.run(
            ["ps", "-ww", "-o", "args=", "-p", str(session.pid)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
        ).stdout.strip()
        assert "Python.app" in argv and str(version) not in argv, argv  # the premise
        found = subprocess.run(
            ["sh", "-c", _sh_functions("physical", "holders") + 'holders "$1"', "sh", str(version)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        assert found.returncode == 0, found.stderr
        assert [ln.split()[0] for ln in found.stdout.splitlines()] == [str(session.pid)], found.stdout
    finally:
        session.kill()
        session.wait()


@pytest.mark.skipif(not os.path.exists("/proc/self/cmdline"), reason="/proc is Linux's")
def test_holders_reads_proc_where_there_is_no_ps(tmp_path: Path) -> None:
    """Review F4: a Linux with no ``ps`` (a slim container image) lists the processes
    from /proc; nothing ran that path before. A stub ``ps`` fails here."""

    version = tmp_path / "versions" / "0.1.1"
    script = version / "aelix" / "bin" / "held.py"
    script.parent.mkdir(parents=True)
    script.write_text("import time\nprint('ready', flush=True)\ntime.sleep(60)\n", encoding="utf-8")
    _exe(tmp_path / "stubs" / "ps", "exit 1\n")
    session = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE)
    try:
        assert session.stdout is not None
        assert session.stdout.readline().strip() == b"ready"
        found = subprocess.run(
            ["sh", "-c", _sh_functions("physical", "holders") + 'holders "$1"', "sh", str(version)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            env={"PATH": f"{tmp_path / 'stubs'}:/usr/bin:/bin"},
        )
        assert found.returncode == 0, found.stderr
        assert [ln.split()[0] for ln in found.stdout.splitlines()] == [str(session.pid)], found.stdout
    finally:
        session.kill()
        session.wait()


def _ps1_here_string(name: str) -> str:
    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = text.index(f"    ${name} = @'\n") + len(f"    ${name} = @'\n")
    return text[start : text.index("\n'@\n", start)] + "\n"


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None, reason="runs the waiter under pwsh where it is installed"
)
def test_the_waiter_backs_off_when_the_old_directory_cannot_be_moved(tmp_path: Path) -> None:
    """Review N4: the Windows waiter retried a move of the old directory that failed
    (a shell's working directory in it holds it without running from it) every ~5 s
    forever, taking the lock each time. It now waits 2, 4, ... up to 60 s between
    tries, with the lock let go, and logs once per step of that wait."""

    vroot = tmp_path / "versions"
    vroot.mkdir()
    (vroot / ".pending").write_text("0.1.1", encoding="utf-8")
    (vroot / "0.1.1" / "aelix").mkdir(parents=True)
    (vroot / "0.1.1" / "aelix" / "uv-receipt.toml").write_text("[tool]\n", encoding="utf-8")
    tool = tmp_path / "tools" / "aelix"
    tool.mkdir(parents=True)
    sleeps = tmp_path / "sleeps"
    script = tmp_path / "waiter.ps1"
    script.write_text(
        _ps1_here_string("layoutSource")
        + "function Get-Holders { param([string]$Dir) }\n"
        "$script:moves = 0\n"
        "function Move-LegacyAside { param([string]$ToolLink, [string]$ParkRoot)\n"
        "    $script:moves += 1; if ($script:moves -ge 8) { exit 7 }; return '' }\n"
        "function Start-Sleep { param([int]$Seconds, [int]$Milliseconds)\n"
        f"    Add-Content -LiteralPath '{sleeps}' -Value $Seconds }}\n"
        + _ps1_here_string("waiterMain"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script), str(vroot), str(tool), str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
        env=child_env(tmp_path),
    )
    assert result.returncode == 7, result.stdout + result.stderr
    waits = [int(x) for x in sleeps.read_text(encoding="utf-8").split()] if sleeps.exists() else []
    assert waits == [2, 4, 8, 16, 32, 60, 60], waits
    logged = [ln for ln in (vroot / ".waiter.log").read_text(encoding="utf-8").splitlines() if "could not move" in ln]
    assert len(logged) == 6, logged
    assert "(failure 6); the next try in 60 s" in logged[-1]
    assert not (vroot / ".lock").exists(), "the lock is let go between tries"


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_session_named_by_the_physical_path_holds_the_directory(tmp_path: Path, shell: str) -> None:
    """D3: a holder is matched under the directory as given and under its physical
    path. uv's tool directory is reached here through a symlink, and the session of
    the install before #934 names the physical path (as a framework-build Python's
    __PYVENV_LAUNCHER__ does, M14): its directory stays."""

    box = _Step5(tmp_path, shell)
    box.with_lines = []
    alias = box.root / "tools-alias"
    alias.symlink_to(box.tools)
    stub = box.root / "stubs" / "uv"
    stub.rename(box.root / "stubs" / "uv-real")
    _exe(
        stub,
        f'if [ "$1 $2 ${{3-}}" = "tool dir " ]; then echo "{alias}"; exit 0; fi\n'
        f'exec "{box.root / "stubs" / "uv-real"}" "$@"\n',
    )
    _exe(box.root / "stubs" / "ps", f"echo '    1 /sbin/launchd'\necho ' 4242 {box.env}/bin/python {box.bin}/aelix'\n")
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.env.is_dir() and not box.env.is_symlink(), "the directory a session runs from is not moved"
    assert "still runs, so it stays there" in result.stdout


@pytest.mark.parametrize("shell", [p for p in _SHELLS if p.values[0] != "sh"])
def test_a_stop_after_the_junction_moved_keeps_the_version_it_leads_to(tmp_path: Path, shell: str) -> None:
    """install.ps1's finally removes a version it built and did not switch to, but never
    one the junction already leads into: here the switch is made and an error follows
    before the script notes it."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    box.ps1_prelude = (
        "function Set-ToolLink { param([string]$ToolLink, [string]$Target)\n"
        "    [IO.Directory]::Delete($ToolLink); New-DirLink $ToolLink $Target; throw 'after the switch' }\n"
    )
    result, _ = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    new = box.vroot / "0.1.1.1" / "aelix"
    assert _target(box.tools / "aelix") == new
    assert (new / "uv-receipt.toml").exists(), "the version the junction leads to is kept"


@pytest.mark.parametrize("shell", [p for p in _SHELLS if p.values[0] != "sh"])
def test_a_stale_lock_another_install_took_first_is_given_back_on_windows(tmp_path: Path, shell: str) -> None:
    """Review C12, install.ps1: the lock moved aside names a live install (another one
    took it between this one's check and its move), so it is put back and this one
    stops. ``Read-LockOwner`` stands in for the race: the lock reads as a gone
    owner's, what was moved as a live one's."""

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{gone.pid}\n", encoding="utf-8")
    box.ps1_prelude = (
        "function Read-LockOwner { param([string]$Lock)\n"
        f"    if ($Lock -like '*.lock-stale-*') {{ return '{os.getpid()}' }}; return '{gone.pid}' }}\n"
    )
    result, calls = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"another aelix install is running (pid {os.getpid()})" in result.stdout
    assert lock.is_dir() and not list(box.vroot.glob(".lock-stale-*")), "put back"
    assert calls == []


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_version_directory_that_cannot_be_resolved_is_kept(tmp_path: Path, shell: str) -> None:
    """D4: a directory whose physical path cannot be read (here one this user cannot
    enter) might be what the launcher leads to under another spelling, so it counts
    as led into and stays."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    closed = box.vroot / "0.0.9"
    closed.mkdir()
    closed.chmod(0o000)
    try:
        result, _ = box.run(0)
    finally:
        closed.chmod(0o755)
    assert result.returncode == 0, result.stdout + result.stderr
    assert closed.is_dir()
    assert _versions(box) == ["0.0.9", "0.1.1.1"]
    assert "could not delete" not in result.stdout, "kept on purpose, not by a failed delete"


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_lock_whose_owner_changed_while_it_was_read_is_not_moved(tmp_path: Path, shell: str) -> None:
    """D5: the take-over reads the lock's pid once more just before it moves the lock,
    and a pid that changed in between is not moved at all. A stub ``cat`` makes
    another install take the lock right after the first read; a stub ``mv`` records
    what is moved."""

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{gone.pid}\n", encoding="utf-8")
    once = box.root / "taken"
    _exe(
        box.root / "stubs" / "cat",
        f'/bin/cat "$@"; rc=$?\n'
        f'if [ "$1" = "{lock}/pid" ] && [ ! -e "{once}" ]; then : > "{once}"; echo {os.getpid()} > "{lock}/pid"; fi\n'
        f"exit $rc\n",
    )
    moved = box.root / "moved"
    _exe(box.root / "stubs" / "mv", f'echo "$*" >> "{moved}"\nexec /bin/mv "$@"\n')
    result, calls = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"another aelix install is running (pid {os.getpid()})" in result.stdout
    assert not moved.exists() or str(lock) not in moved.read_text(encoding="utf-8"), "a live lock is never moved"
    assert calls == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_command_for_one_left_out_names_uv_s_tool_path(tmp_path: Path, shell: str) -> None:
    """D6: ``collect`` is handed uv's tool path, not the version directory, when the
    tool path leads to the current environment: a command it prints for an extension
    left out stays right after the switch (that directory then goes). Compared as
    physical paths since review round 1."""

    box = _Step5(tmp_path, shell, existing=False)
    assert box.run(0)[0].returncode == 0
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (box.root / "collect-shown").read_text(encoding="utf-8").strip() == str(box.tools / "aelix")


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_pre_934_directory_whose_processes_cannot_be_listed_is_not_moved(tmp_path: Path, shell: str) -> None:
    """D3: processes that cannot be listed count as running, for the first move too:
    the pre-#934 directory stays where it is (Windows: the switch waits; POSIX: the
    launcher switches and the directory stays)."""

    box = _Step5(tmp_path, shell)
    box.with_lines = []
    if shell == "sh":
        box.sh_override = "holders() { return 2; }\n"
    else:
        box.bin.mkdir(parents=True)
        _exe(box.bin / "aelix.exe", "echo the launcher made before #934\n")
        box.ps1_prelude = (
            "function Get-Holders { param([string]$Dir) throw 'cannot list the processes' }\n"
            "function Start-SwitchWaiter { param([string]$Script, [string]$VRoot, [string]$ToolLink, [string]$ParkRoot)\n"
            f"    Set-Content -LiteralPath '{box.root / 'waiter-started'}' -Value 'started' }}\n"
        )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.env.is_dir() and not box.env.is_symlink(), "not moved"
    assert _parked(box) == []
    if shell != "sh":
        assert (box.vroot / ".pending").read_text(encoding="utf-8").strip() == "0.1.1"
        assert (box.root / "waiter-started").exists()
        assert "this installer could not list them" in result.stdout


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None, reason="runs install.ps1's functions under pwsh where it is installed"
)
def test_install_ps1_deletes_no_directory_its_tool_path_may_lead_into(tmp_path: Path) -> None:
    """D4, install.ps1's functions alone: ``Remove-OldVersions`` keeps a version the
    junction leads into although it is not named to keep, and keeps everything when
    the junction's target cannot be read; ``Test-LinkLeadsInto`` matches a target
    spelled with a trailing separator or another case."""

    vroot = tmp_path / "versions"
    for name in ("0.0.8", "0.0.9", "0.1.1"):
        (vroot / name / "aelix").mkdir(parents=True)
    tools = tmp_path / "tools"
    tools.mkdir()
    link = tools / "aelix"
    link.symlink_to(vroot / "0.0.9" / "aelix")
    (vroot / ".lock").mkdir()
    script = tmp_path / "check.ps1"
    script.write_text(
        _ps1_here_string("layoutSource")
        + "function Get-Holders { param([string]$Dir) }\n"
        + f"[IO.File]::WriteAllText('{vroot / '.lock' / 'pid'}', [string]$PID)\n"
        + f"'leads-slash ' + (Test-LinkLeadsInto '{link}' '{vroot / '0.0.9' / 'aelix'}/')\n"
        + f"'leads-case ' + (Test-LinkLeadsInto '{link}' '{str(vroot / '0.0.9').upper()}')\n"
        + f"Remove-OldVersions '{vroot}' '{tmp_path}' @('0.1.1') -ToolLink '{link}'\n"
        + "'after-1 ' + ((Get-ChildItem -LiteralPath '" + str(vroot) + "' -Directory | ForEach-Object Name | Sort-Object) -join ',')\n"
        + "function Get-LinkTarget { param([string]$Path) '' }\n"
        + f"New-Item -ItemType Directory -Path '{vroot / '0.0.7' / 'aelix'}' -Force | Out-Null\n"
        + f"Remove-OldVersions '{vroot}' '{tmp_path}' @('0.1.1') -ToolLink '{link}'\n"
        + "'after-2 ' + ((Get-ChildItem -LiteralPath '" + str(vroot) + "' -Directory | ForEach-Object Name | Sort-Object) -join ',')\n",
        encoding="utf-8",
    )
    out = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
        env=child_env(tmp_path),
    )
    assert out.returncode == 0, out.stdout + out.stderr
    lines = out.stdout.splitlines()
    assert "leads-slash True" in lines and "leads-case True" in lines, lines
    assert "after-1 0.0.9,0.1.1" in lines, lines  # 0.0.8 deleted; 0.0.9 is where the junction leads
    assert "after-2 0.0.7,0.0.9,0.1.1" in lines, lines  # a target that cannot be read: nothing deleted


@pytest.mark.parametrize("shell", [p for p in _SHELLS if p.values[0] != "sh"])
def test_a_lock_whose_owner_changed_while_it_was_read_is_not_moved_on_windows(tmp_path: Path, shell: str) -> None:
    """D5, install.ps1: a pid that changed between the take-over's two reads of the
    lock is not moved. ``Read-LockOwner`` reads the gone owner once, then a live
    install's pid; it is never asked about a moved-aside lock."""

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    reads = box.root / "reads"
    box.ps1_prelude = (
        "$script:lockReads = 0\n"
        "function Read-LockOwner { param([string]$Lock)\n"
        f"    Add-Content -LiteralPath '{reads}' -Value $Lock\n"
        "    if ($Lock -like '*.lock-stale-*') { return '" + str(os.getpid()) + "' }\n"
        f"    $script:lockReads += 1; if ($script:lockReads -eq 1) {{ return '{gone.pid}' }}; return '{os.getpid()}' }}\n"
    )
    result, calls = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"another aelix install is running (pid {os.getpid()})" in result.stdout
    assert ".lock-stale-" not in reads.read_text(encoding="utf-8"), "the live lock was moved"
    assert calls == []


# === #934 review round 2 (ADR-0322) ==========================================


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_build_rejected_behind_dangling_links_is_removed(tmp_path: Path, shell: str) -> None:
    """Review round 2, F2: the launcher (POSIX) and uv's tool path left dangling into
    a version directory that no longer exists, then an install of that version. The
    build goes into the directory the links name, so they lead into it before its
    version check; one that fails the check was kept, and ``aelix`` ran it. The
    cleanup keeps what the links lead into only once this run has begun its own
    switch, so the rejected build goes and the links dangle as before."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    box.new_version = "9.9.9"
    named = box.vroot / "0.1.1" / "aelix"
    box.tools.mkdir(parents=True)
    (box.tools / "aelix").symlink_to(named)
    box.bin.mkdir(parents=True)
    if shell == "sh":
        (box.bin / "aelix").symlink_to(named / "bin" / "aelix")
    else:
        _exe(box.bin / "aelix.exe", "echo the launcher\n")
    result, calls = box.run(0)
    assert result.returncode == 1, result.stdout + result.stderr
    assert len(calls) >= 1, "the build ran"
    assert "printed '9.9.9' for --version, not 0.1.1, so aelix was not switched to it" in result.stdout
    assert not (box.vroot / "0.1.1").exists(), "the build the version check rejected is removed"
    assert _target(box.tools / "aelix") == named
    if shell == "sh":
        assert _target(box.bin / "aelix") == named / "bin" / "aelix"
    assert not (box.vroot / ".lock").exists()


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_the_sessions_of_an_install_before_934_are_counted_under_either_spelling(
    tmp_path: Path, shell: str
) -> None:
    """Review round 2, F3: the version before is read as a physical path, and a
    session of an install before #934 names it as uv wrote it. With a symlink in uv's
    tool path (macOS's /tmp, a symlinked HOME) the "N open aelix process(es)" line was
    lost. Both spellings are counted, each pid once: 4242's line names both (its argv
    and, as ``ps -E`` shows on macOS, its initial environment), 4343's only uv's."""

    box = _Step5(tmp_path, shell)
    box.with_lines = []
    box.dist_infos = {"aelix-0.1.0": False}
    alias = box.root / "tools-alias"
    alias.symlink_to(box.tools)
    stub = box.root / "stubs" / "uv"
    stub.rename(box.root / "stubs" / "uv-real")
    _exe(
        stub,
        f'if [ "$1 $2 ${{3-}}" = "tool dir " ]; then echo "{alias}"; exit 0; fi\n'
        f'exec "{box.root / "stubs" / "uv-real"}" "$@"\n',
    )
    _exe(
        box.root / "stubs" / "ps",
        "echo '    1 /sbin/launchd'\n"
        f"echo ' 4242 {alias}/aelix/bin/python {box.bin}/aelix --mode rpc __PYVENV_LAUNCHER__={box.env}/bin/python'\n"
        f"echo ' 4343 {alias}/aelix/bin/python {box.bin}/aelix'\n",
    )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert box.env.is_dir() and not box.env.is_symlink(), "the directory the sessions run from stays"
    assert "aelix 0.1.1 is installed. 2 open aelix process(es) keep running 0.1.0" in result.stdout


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_versions_directory_this_user_cannot_enter_stops_with_a_message(tmp_path: Path, shell: str) -> None:
    """Review round 2, F4 (mutant S4): ``physical`` exits 0 when ``cd -P`` fails, so a
    versions directory this user cannot enter gives its message; without that, the
    assignment of its output stopped the script under ``set -e`` with no line."""

    box = _Step5(tmp_path, shell, existing=False)
    box.vroot.mkdir(parents=True)
    box.vroot.chmod(0o000)
    try:
        result, calls = box.run(0)
    finally:
        box.vroot.chmod(0o755)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "cannot enter the directory for aelix's versions. Nothing was installed." in result.stdout
    assert calls == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_environment_without_a_receipt_is_not_read_as_the_install(tmp_path: Path, shell: str) -> None:
    """Review round 2, F4 (mutants S14, P24): uv's tool path leads to an environment
    with no ``uv-receipt.toml`` (#934's failure left some half deleted). It is not
    read as the current install: nothing is collected from it, no version is named
    for it, and a failed build leaves it where it is."""

    box = _Step5(tmp_path, shell)
    box.dist_infos = {"aelix-0.1.0": False}
    receipt = box.env / "uv-receipt.toml"
    if shell == "sh":
        box.sh_prelude = f'rm -f "{receipt}"\n'
    else:
        box.ps1_prelude = f"Remove-Item -LiteralPath '{receipt}' -Force\n"
    result, _ = box.run(1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "reading what the current aelix environment holds" not in result.stdout
    assert "The aelix installed before is still installed and unchanged." in result.stdout
    assert "aelix 0.1.0 is still installed" not in result.stdout
    assert box.env.is_dir() and not box.env.is_symlink()
    assert _versions(box) == []


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_stale_lock_that_cannot_be_moved_stops_the_line(tmp_path: Path, shell: str) -> None:
    """Review round 2, F4 (mutants S22, P12): a lock whose owner is gone, in a versions
    directory where it cannot be moved aside (read-only here). The take-over gives up
    after three failed moves instead of trying forever."""

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    box = _Step5(tmp_path, shell, existing=False)
    lock = box.vroot / ".lock"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{gone.pid}\n", encoding="utf-8")
    box.vroot.chmod(0o555)
    box.timeout = 30
    try:
        result, calls = box.run(0)
    finally:
        box.vroot.chmod(0o755)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "cannot take over the install lock" in result.stdout
    assert lock.is_dir() and (lock / "pid").read_text(encoding="utf-8").strip() == str(gone.pid)
    assert calls == []


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None, reason="runs the waiter under pwsh where it is installed"
)
def test_the_waiter_takes_the_lock_only_once_nothing_runs_from_the_old_directory(tmp_path: Path) -> None:
    """Review round 2, F4 (mutant P19): the waiter checks for open processes before it
    takes the lock, and waits 2 s between checks. Without that check it took and let
    go of the lock on every turn, with no pause. Here the old directory is in use for
    three checks; the move after that ends the run."""

    vroot = tmp_path / "versions"
    vroot.mkdir()
    (vroot / ".pending").write_text("0.1.1", encoding="utf-8")
    (vroot / "0.1.1" / "aelix").mkdir(parents=True)
    (vroot / "0.1.1" / "aelix" / "uv-receipt.toml").write_text("[tool]\n", encoding="utf-8")
    tool = tmp_path / "tools" / "aelix"
    tool.mkdir(parents=True)
    sleeps = tmp_path / "sleeps"
    takes = tmp_path / "takes"
    script = tmp_path / "waiter.ps1"
    script.write_text(
        _ps1_here_string("layoutSource")
        + "$script:checks = 0\n"
        "function Get-Holders { param([string]$Dir)\n"
        "    $script:checks += 1; if ($script:checks -le 3) { '4242 ' + $Dir + '/Scripts/python.exe' } }\n"
        "$script:enter = ${function:Enter-InstallLock}\n"
        "function Enter-InstallLock { param([string]$VRoot)\n"
        f"    Add-Content -LiteralPath '{takes}' -Value $script:checks; & $script:enter $VRoot }}\n"
        "function Move-LegacyAside { param([string]$ToolLink, [string]$ParkRoot) exit 7 }\n"
        "function Start-Sleep { param([int]$Seconds, [int]$Milliseconds)\n"
        f"    Add-Content -LiteralPath '{sleeps}' -Value $Seconds }}\n"
        + _ps1_here_string("waiterMain"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script), str(vroot), str(tool), str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
        env=child_env(tmp_path),
    )
    assert result.returncode == 7, result.stdout + result.stderr
    waits = [int(x) for x in sleeps.read_text(encoding="utf-8").split()] if sleeps.exists() else []
    assert waits == [2, 2, 2], waits
    taken = takes.read_text(encoding="utf-8").split() if takes.exists() else []
    assert taken == ["4"], "the lock is taken once, after the check that found nothing running"


@_NOT_ROOT
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_switch_that_fails_removes_what_it_built(tmp_path: Path, shell: str) -> None:
    """Review round 2, F2's other half: once this run has begun its switch, its cleanup
    keeps only what the links lead into. A switch that fails leaves them on the
    version before, so the build goes: install.sh's launcher directory read-only
    (``ln -s`` fails), install.ps1's junction move failing."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    first = box.vroot / "0.1.1" / "aelix"
    if shell == "sh":
        box.bin.chmod(0o555)
    else:
        box.ps1_prelude = "function Set-ToolLink { param([string]$ToolLink, [string]$Target) throw 'the rename failed' }\n"
    try:
        result, _ = box.run(0)
    finally:
        box.bin.chmod(0o755)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not point" in result.stdout
    assert _versions(box) == ["0.1.1"], "the build it did not switch to is removed"
    assert _target(box.tools / "aelix") == first
    if shell == "sh":
        assert _target(box.bin / "aelix") == first / "bin" / "aelix"


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_session_started_through_the_tool_link_is_not_counted_as_keeping_its_version(
    tmp_path: Path, shell: str
) -> None:
    """Review round 3, S1: the count matches uv's tool path as written only where it
    is the real directory of an install before #934. A session started through the
    symlink of this layout is not one gc keeps (ADR-0322's known limits), so the line
    does not say it keeps its version."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    assert (box.tools / "aelix").is_symlink()
    _exe(
        box.root / "stubs" / "ps",
        f"echo '    1 /sbin/launchd'\necho ' 4242 {box.tools}/aelix/bin/python {box.bin}/aelix --mode rpc'\n",
    )
    result, _ = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _target(box.tools / "aelix") == box.vroot / "0.1.1.1" / "aelix"
    assert "open aelix process(es)" not in result.stdout


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None, reason="runs install.ps1's functions under pwsh where it is installed"
)
def test_a_session_under_a_linked_local_app_data_holds_its_version(tmp_path: Path) -> None:
    """Review round 3, S3: uv's trampoline starts python by its canonical path (M4), so
    when %LOCALAPPDATA% is reached through a junction a session names its version with
    the junction resolved, and ``Get-Holders`` matched only the path as written: gc
    deleted the version that session ran. Here LOCALAPPDATA is a link, and the aelix
    folder under its target a relative one; the session is found under the resolved
    path, its version stays, and a version nothing runs is still deleted."""

    real = tmp_path / "D" / "Local"
    store = tmp_path / "E" / "aelix-data"
    for name in ("0.0.9", "0.1.0", "0.1.1"):
        (store / "versions" / name / "aelix" / "Scripts").mkdir(parents=True)
    real.mkdir(parents=True)
    (real / "aelix").symlink_to(Path("..") / ".." / "E" / "aelix-data")
    local = tmp_path / "C-Users-x-AppData-Local"
    local.symlink_to(real)
    vroot = local / "aelix" / "versions"
    (vroot / ".lock").mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "aelix").symlink_to(vroot / "0.1.1" / "aelix")
    exe = store / "versions" / "0.1.0" / "aelix" / "Scripts" / "python.exe"
    script = tmp_path / "check.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + _ps1_here_string("layoutSource")
        + f"[IO.File]::WriteAllText('{vroot / '.lock' / 'pid'}', [string]$PID)\n"
        + "function Get-CimInstance { param([string]$ClassName, $ErrorAction)\n"
        + f"    [pscustomobject]@{{ ProcessId = 4242; ExecutablePath = '{exe}' }} }}\n"
        + f"'resolved ' + (Get-ResolvedDir '{vroot / '0.1.0'}')\n"
        + f"'holders ' + (@(Get-Holders '{vroot / '0.1.0'}') -join ';')\n"
        + f"Remove-OldVersions '{vroot}' '{tmp_path / 'park'}' @('0.1.1') -ToolLink '{tools / 'aelix'}'\n"
        + "'after ' + ((Get-ChildItem -LiteralPath '" + str(vroot) + "' -Directory | ForEach-Object Name | Sort-Object) -join ',')\n",
        encoding="utf-8",
    )
    out = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
        env=child_env(tmp_path),
    )
    assert out.returncode == 0, out.stdout + out.stderr
    lines = out.stdout.splitlines()
    assert f"resolved {store / 'versions' / '0.1.0'}" in lines, lines
    assert f"holders 4242 {exe}" in lines, lines
    assert "after 0.1.0,0.1.1" in lines, lines  # 0.0.9 deleted; 0.1.0 runs; 0.1.1 is current


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None, reason="runs install.ps1's functions under pwsh where it is installed"
)
@pytest.mark.parametrize("case", ["cim", "cim-other-case", "get-process", "not-a-link"])
def test_get_holders_finds_a_session_and_never_throws_on_a_reparse_point(tmp_path: Path, case: str) -> None:
    """Review of round 3's fix: a session under a version reached with no link on the
    way, listed by Win32_Process (``cim``, also with the path in another case, as
    NTFS allows) or, where CIM fails, by ``Get-Process``, is a holder (mutants PS12,
    PS13, PS9). A reparse point on the way that is not a link
    (``Get-Item`` gives no ``Target``, as for a cloud-files placeholder) leaves the
    path as written: ``Get-Holders`` threw there, so every version counted as held
    and the waiter never switched (F1)."""

    vroot = tmp_path / "versions"
    for name in ("0.1.0", "0.1.1"):
        (vroot / name / "aelix").mkdir(parents=True)
    exe = vroot / "0.1.0" / "aelix" / "Scripts" / "python.exe"
    listed = str(exe).upper() if case == "cim-other-case" else str(exe)
    stubs = {
        "cim": "function Get-CimInstance { param([string]$ClassName, $ErrorAction)\n"
        f"    [pscustomobject]@{{ ProcessId = 4242; ExecutablePath = '{exe}' }} }}\n",
        "cim-other-case": "function Get-CimInstance { param([string]$ClassName, $ErrorAction)\n"
        f"    [pscustomobject]@{{ ProcessId = 4242; ExecutablePath = '{listed}' }} }}\n",
        "get-process": "function Get-CimInstance { throw 'no CIM here' }\n"
        f"function Get-Process {{ param($ErrorAction) [pscustomobject]@{{ Id = 4242; Path = '{exe}' }} }}\n",
        "not-a-link": "function Get-CimInstance { param([string]$ClassName, $ErrorAction)\n"
        "    [pscustomobject]@{ ProcessId = 9; ExecutablePath = '/bin/sh' } }\n"
        "function Get-PathKind { param([string]$Path) 'link' }\n"
        "function Get-Item { param([string]$LiteralPath, [switch]$Force, $ErrorAction)\n"
        "    [pscustomobject]@{ FullName = $LiteralPath; Target = $null } }\n",
    }
    script = tmp_path / "check.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + _ps1_here_string("layoutSource")
        + stubs[case]
        + f"'holders ' + (@(Get-Holders '{vroot / '0.1.0'}') -join ';')\n"
        + f"'held ' + (Test-Held '{vroot / '0.1.0'}')\n",
        encoding="utf-8",
    )
    out = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120,
        env=child_env(tmp_path),
    )
    assert out.returncode == 0, out.stdout + out.stderr
    lines = out.stdout.splitlines()
    if case == "not-a-link":
        assert lines == ["holders ", "held False"], lines
    else:
        assert lines == [f"holders 4242 {listed}", "held True"], lines


@pytest.mark.parametrize("how", ["directory", "link-to-directory"])
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_directory_in_the_launcher_s_place_stops_the_line_before_the_switch(
    tmp_path: Path, shell: str, how: str
) -> None:
    """#939: install.sh's switch is ``mv -f`` of a link onto the launcher's path, and
    onto a directory, or a link to one, ``mv`` moves the link INTO it and exits 0: the
    line went on, exited 0, and deleted the version before (a scratch install, macOS).
    install.ps1 would take uv's tool path down to make a launcher there. Both now stop
    before anything changes."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    tool_before = _target(box.tools / "aelix")
    launcher = _launcher(box)
    launcher.unlink()
    held = tmp_path / "a-directory-of-the-user-s"
    held.mkdir()
    (held / "keep.txt").write_text("mine\n", encoding="utf-8")
    if how == "directory":
        held.rename(launcher)
        held = launcher
    else:
        launcher.symlink_to(held, target_is_directory=True)
    result, calls = box.run(0)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert f"ERROR: {launcher} is a directory (or a link to one), so the aelix launcher cannot go there" in out, out
    # The stub environment has no aelix-*.dist-info to read a version from.
    assert "The aelix installed before is still installed and unchanged." in out, out
    assert sorted(p.name for p in held.iterdir()) == ["keep.txt"], "nothing is moved into it"
    assert launcher.is_symlink() == (how == "link-to-directory")
    assert _target(box.tools / "aelix") == tool_before, "uv's tool path still leads where it did"
    assert _versions(box) == ["0.1.1"]
    assert not (box.vroot / ".lock").exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_directory_made_in_the_launcher_s_place_after_the_check_stops_the_line(
    tmp_path: Path, shell: str
) -> None:
    """Codex round 1 (#939): a directory made after the check and before the switch.
    install.sh's ``mv`` put the link inside it and the line exited 0; install.ps1
    reached the branch that takes uv's tool path down. The directory is made where
    each one lists the sessions of the version before, between the check and the
    switch as the code stood."""

    box = _Step5(tmp_path, shell, existing=False)
    box.with_lines = []
    assert box.run(0)[0].returncode == 0
    tool_before = _target(box.tools / "aelix")
    launcher = _launcher(box)
    if shell == "sh":
        box.sh_override = f'holders() {{ rm -f "{launcher}"; mkdir -p "{launcher}"; return 0; }}\n'
    else:
        box.ps1_prelude = (
            "function Get-Holders { param([string]$Dir)\n"
            f"    if (-not (Test-Path -LiteralPath '{launcher}' -PathType Container)) {{\n"
            f"        Remove-Item -LiteralPath '{launcher}' -Force\n"
            f"        New-Item -ItemType Directory -Path '{launcher}' | Out-Null\n"
            "    }\n"
            "}\n"
        )
    result, _ = box.run(0)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert f"ERROR: {launcher} is a directory (or a link to one), so the aelix launcher cannot go there" in out, out
    assert launcher.is_dir() and list(launcher.iterdir()) == [], "the link is not left inside it"
    assert _target(box.tools / "aelix") == tool_before, "uv's tool path still leads where it did"
    assert _versions(box) == ["0.1.1"]
    assert not (box.vroot / ".lock").exists()
