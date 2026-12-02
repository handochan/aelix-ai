"""install.sh exits with the status it stopped with, after its cleanup trap (#461).

THE DEFECT. install.sh runs under ``set -eu`` with ``trap cleanup EXIT``. bash 3.2,
which is macOS's ``/bin/sh`` (and ``/bin/bash``), runs the EXIT trap with ``$?`` at 0
after an error that stops the shell itself (an unset variable under ``set -u``, a
``${x?}`` expansion, a bad substitution), and the trap's last command, the cleanup's
``rm -rf``, then succeeded, so the line exited 0: a failed install looked like a
successful one to ``curl ... | sh && next-step`` and to CI. dash and busybox exit 2
there, bash 5.2 exits 1.

Measured on ``127b5ff1`` with one such error injected right after the traps (the
static sweep of that tree found no unguarded expansion the script itself reaches, so
the abort is injected, as these rows do): macOS ``/bin/sh`` and ``/bin/bash`` 3.2.57
exited 0, ``/bin/dash`` 2, busybox ``sh`` 2 and Debian trixie's bash 5.2.37 1, each
with the download directory removed. Evidence: ``.omc/specs/installer-batch-2026-12-02/impl/461/``.

Now the trap keeps the status it was given, and a 0 only once the script has reached
its last line (``finished=yes``); before that it exits 1, what bash 3.2 exits with for
the same error when no trap is set. The rows that fail on ``127b5ff1`` are the
bash 3.2 ones (``sh`` and ``bash`` on macOS); on Linux the same rows pass on both
trees, and they hold the status there to the shell's own.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.env_sandbox import child_env
from tests.packaging_gate.test_install_carry import _Step5, _step5_sh
from tests.packaging_gate.test_install_step6 import _Step6

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="install.sh is the POSIX installer; Windows users run install.ps1"
)

_ROOT = Path(__file__).resolve().parents[2]
_SH = _ROOT / "install.sh"
#: SIGHUP by its POSIX number where ``signal`` has no such name: a parametrize list is
#: built when the module is collected, which Windows does before the skip above
#: applies (CI: "module 'signal' has no attribute 'SIGHUP'" on all four
#: windows-latest jobs, and no other test ran there).
_SIGHUP = getattr(signal, "SIGHUP", 1)
#: The line after install.sh's traps, before which a row injects its own; the same in
#: every tree since before #461, so a row run against an older install.sh fails on
#: what it checks, not on a missing anchor.
_AFTER_TRAPS = "# Portable download shim (plain, no auth header): curl preferred, wget fallback.\n"

#: Errors that stop the shell itself (not a command that fails under ``set -e``).
_STOPS = {
    "unset-variable": ': "$aelix_test_unset_461"',
    "question-mark-expansion": ': "${aelix_test_unset_461?is not set}"',
}


_SHELLS = [
    pytest.param(name, marks=pytest.mark.skipif(shutil.which(name) is None, reason=f"no {name} here"))
    for name in ("sh", "bash", "dash")
]


def _injected(tmp_path: Path, line: str) -> tuple[Path, Path]:
    """install.sh with ``line`` right after its traps, and the file that names its
    download directory (the line before it writes ``$tmp`` there)."""

    text = _SH.read_text(encoding="utf-8")
    assert text.count(_AFTER_TRAPS) == 1, "install.sh's line after its traps moved"
    mark = tmp_path / "tmp-dir"
    script = tmp_path / "install-injected.sh"
    script.write_text(text.replace(_AFTER_TRAPS, f'printf "%s\\n" "$tmp" > "{mark}"\n{line}\n' + _AFTER_TRAPS))
    return script, mark


def _env(tmp_path: Path, *, failing_rm: bool = False) -> dict[str, str]:
    """A scratch HOME; with ``failing_rm``, an ``rm`` ahead on PATH that removes
    nothing and exits 1, as one refused by a directory it may not write would."""

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    path = f"/usr/bin{os.pathsep}/bin"
    if failing_rm:
        stubs = tmp_path / "stubs"
        stubs.mkdir(exist_ok=True)
        rm = stubs / "rm"
        rm.write_text("#!/bin/sh\necho 'rm: refused (stub)' >&2\nexit 1\n", encoding="utf-8")
        rm.chmod(0o755)
        path = f"{stubs}{os.pathsep}{path}"
    return child_env(home, PATH=path)


def _own_status(shell: str, line: str, tmp_path: Path) -> int:
    """What ``shell`` exits with for ``line`` under ``set -eu`` when no trap is set."""

    probe = tmp_path / "own.sh"
    probe.write_text(f"set -eu\n{line}\n", encoding="utf-8")
    return subprocess.run([shell, str(probe)], env=_env(tmp_path), capture_output=True, timeout=30, check=False).returncode


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize("stop", sorted(_STOPS))
def test_an_error_that_stops_the_shell_exits_with_the_shells_own_status(
    tmp_path: Path, shell: str, stop: str
) -> None:
    """On ``127b5ff1``: exit 0 under macOS ``sh`` and ``bash`` (bash 3.2)."""

    line = _STOPS[stop]
    own = _own_status(shell, line, tmp_path)
    assert own != 0, (shell, stop, own)
    script, mark = _injected(tmp_path, line)
    result = subprocess.run(
        [shell, str(script)], env=_env(tmp_path), capture_output=True, encoding="utf-8",
        errors="replace", timeout=60, check=False,
    )
    assert "aelix_test_unset_461" in result.stderr, result.stderr
    assert result.returncode == own, (result.returncode, own, result.stderr)
    download = Path(mark.read_text(encoding="utf-8").strip())
    assert not download.exists(), f"the cleanup did not run: {download} is still there"


@pytest.mark.parametrize("shell", _SHELLS)
def test_die_still_exits_1(tmp_path: Path, shell: str) -> None:
    script, mark = _injected(tmp_path, 'die "injected for #461"')
    result = subprocess.run(
        [shell, str(script)], env=_env(tmp_path), capture_output=True, encoding="utf-8",
        errors="replace", timeout=60, check=False,
    )
    assert result.returncode == 1, result.stderr
    assert "aelix-install: ERROR: injected for #461" in result.stderr
    assert not Path(mark.read_text(encoding="utf-8").strip()).exists()


def _signalled(tmp_path: Path, shell: str, sig: signal.Signals, *, failing_rm: bool = False) -> tuple[int, Path]:
    """install.sh stopped by ``sig`` once past its traps: its exit status and its
    download directory."""

    ready = tmp_path / "ready"
    # A loop of short sleeps: the trap runs once the one running ends, and none is left
    # running after the shell exits.
    script, mark = _injected(tmp_path, f': > "{ready}"; while :; do sleep 0.1; done')
    # Through an exec that sets SIGINT and SIGHUP back to their defaults: a shell
    # started with one ignored (pytest launched in the background, `cmd &`, or under
    # nohup) cannot trap it.
    reset = (
        "import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); "
        "signal.signal(signal.SIGHUP, signal.SIG_DFL); os.execvp(sys.argv[1], sys.argv[1:])"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", reset, shell, str(script)], env=_env(tmp_path, failing_rm=failing_rm),
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert proc.poll() is None and time.monotonic() < deadline, "the injected script did not start"
            time.sleep(0.05)
        proc.send_signal(sig)
        status = proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    return status, Path(mark.read_text(encoding="utf-8").strip())


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(("sig", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143)], ids=["INT", "TERM"])
def test_int_and_term_still_exit_130_and_143(tmp_path: Path, shell: str, sig: signal.Signals, status: int) -> None:
    """The EXIT trap runs again after the INT or TERM trap's ``exit``; it keeps that status."""

    got, download = _signalled(tmp_path, shell, sig)
    assert got == status
    assert not download.exists()


@pytest.mark.parametrize("shell", _SHELLS)
def test_hup_removes_the_download_directory_and_exits_129(tmp_path: Path, shell: str) -> None:
    """A closed terminal or ssh session (Codex review Y9). Before the fix round the shell
    died of the signal (-1 here) under sh, bash and dash, and dash, which runs no EXIT
    trap for a signal, left the download directory."""

    got, download = _signalled(tmp_path, shell, signal.SIGHUP)
    assert got == 129
    assert not download.exists(), f"the HUP trap did not clean up: {download} is still there"


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("sig", "status"), [(signal.SIGINT, 130), (signal.SIGTERM, 143), (_SIGHUP, 129)], ids=["INT", "TERM", "HUP"]
)
def test_a_removal_that_fails_keeps_the_signal_status(
    tmp_path: Path, shell: str, sig: signal.Signals, status: int
) -> None:
    """The cleanup's ``rm`` fails (Codex review Y8). Before the fix round under ``set -e``
    the trap stopped at it and the line exited 1, under sh, bash and dash (HUP had no
    trap there: the shell died of the signal)."""

    got, _ = _signalled(tmp_path, shell, sig, failing_rm=True)
    assert got == status


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(("line", "status"), [("(exit 37)", 37), ("finished=yes; exit 0", 0)], ids=["37", "finished"])
def test_a_removal_that_fails_keeps_the_exit_status(tmp_path: Path, shell: str, line: str, status: int) -> None:
    """As above, for a run that stopped with its own status and for one that reached its
    last line: before the fix round both exited 1 under sh, bash and dash."""

    script, _ = _injected(tmp_path, line)
    result = subprocess.run(
        [shell, str(script)], env=_env(tmp_path, failing_rm=True), capture_output=True, encoding="utf-8",
        errors="replace", timeout=60, check=False,
    )
    assert "rm: refused (stub)" in result.stderr, result.stderr
    assert result.returncode == status, result.stderr


def test_an_error_inside_step5_removes_what_it_built_and_exits_non_zero(tmp_path: Path) -> None:
    """Under the lock, with the new version directory made: the cleanup removes both
    and the status survives it. On ``127b5ff1`` under macOS ``sh``: exit 0."""

    box = _Step5(tmp_path, "sh")
    # After Step 5's functions, before it takes the lock: the install itself stops the
    # shell, after the lock is taken and the version directory is made.
    box.sh_override = 'install_aelix() { : "$aelix_test_unset_461"; }\n'
    result, calls = box.run(0)
    assert "aelix_test_unset_461" in result.stderr, result.stdout + result.stderr
    assert result.returncode != 0, result.stdout + result.stderr
    assert calls == []
    assert sorted(p.name for p in box.vroot.iterdir()) == [], "the version directory or the lock is left"


def test_a_build_that_cannot_be_removed_still_frees_the_lock_and_the_download(tmp_path: Path) -> None:
    """The install fails and the cleanup cannot remove the version directory it built
    (an ``rm`` that refuses that one path): the lock and the download directory go
    anyway, and the line exits with die's 1 (Codex review Y8). Before the fix round the
    trap stopped at that ``rm``, and both were left."""

    box = _Step5(tmp_path, "sh", existing=False)
    stubs = box.root / "stubs"
    stubs.mkdir(parents=True, exist_ok=True)
    rm = stubs / "rm"
    rm.write_text(
        '#!/bin/sh\nfor a in "$@"; do case "$a" in */versions/0.1.1) echo "rm: refused $a (stub)" >&2; exit 1 ;; esac; done\n'
        'exec /bin/rm "$@"\n',
        encoding="utf-8",
    )
    rm.chmod(0o755)
    result, calls = box.run(1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "rm: refused" in result.stderr and "uv tool install failed" in result.stdout + result.stderr, result.stderr
    assert len(calls) == 1, calls
    assert (box.vroot / "0.1.1").is_dir(), "the stub rm refused this one, so it stays"
    assert not (box.vroot / ".lock").exists(), "the lock was left behind the build's failed removal"
    assert not box.tmp.exists(), "the download directory was left behind the build's failed removal"


def test_a_run_that_reaches_the_last_line_exits_0(tmp_path: Path) -> None:
    """The trap's other half: install.sh's own last line sets ``finished``, so a clean
    run keeps its 0. Step 6 to the end of the file, behind install.sh's own traps."""

    text = _SH.read_text(encoding="utf-8")
    traps = text[text.index('lock_held=""\n') : text.index(_AFTER_TRAPS)]
    download = tmp_path / "download"
    download.mkdir()
    box = _Step6(tmp_path / "box", "sh")
    box.root.mkdir(exist_ok=True)
    box.sh_prelude = f'tmp="{download}"\n' + traps
    out = box.run(box.bin)  # asserts exit 0
    assert "done. 'aelix' is on your PATH." in out
    assert not download.exists(), "the EXIT trap did not run"
    assert text.rstrip("\n").endswith("\nfinished=yes"), "finished=yes is no longer install.sh's last line"


def test_the_step5_harness_ends_as_a_finished_run() -> None:
    """The Step 5 rows stand for a run that goes on to Step 6 (their harness sets
    ``finished``); without it each clean row would exit 1."""

    assert _step5_sh().endswith("finished=yes\n")
