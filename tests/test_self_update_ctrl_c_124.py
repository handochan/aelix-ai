"""#124 fix round 1, R1 (verify F1, Codex X2): Ctrl+C during ``aelix --update``.

A real ``python -m aelix_coding_agent --update`` in a process group of its own,
and SIGINT sent to that group, as a terminal's Ctrl+C is. A ``sitecustomize``
stands in for the install method, the feed and the download (nothing reaches
the network), with a scratch HOME and agent dir.

In the first implementation the update ran under ``asyncio.to_thread``: a Ctrl+C while the
installer ran ended in a 51-line chained traceback and death by SIGINT, and one
during the download let the worker start the installer afterwards. The rule
since #685 for a Ctrl+C at launch is one line and exit 130.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups and SIGINT")

_STUB = '''
import os, time
from pathlib import Path
S = Path(os.environ["STUB_DIR"])
from aelix_coding_agent.cli import config
config.VERSION = "0.1.0"
from aelix_coding_agent import update_check as uc
uc.detect_install_method = lambda **_kw: uc.InstallMethod.INSTALL_SH
uc.default_fetch = lambda *a, **k: {"latest": {"version": "0.1.1", "tag": "v0.1.1", "url": "https://example.invalid/r"}}
from aelix_coding_agent import self_update as su

def fetch_installer(url, dest, *, timeout=30.0):
    (S / "downloading").write_text("")
    time.sleep(float(os.environ.get("STUB_DOWNLOAD_S", "0")))
    dest.write_bytes((S / "installer.sh").read_bytes())
    return dest

su.fetch_installer = fetch_installer
'''

# Traps INT as the installers do (ADR-0322 D4): cleans up for a second, then exits 130.
_INSTALLER = """: > "$STUB_DIR/installer-started"
trap 'sleep 1; : > "$STUB_DIR/installer-cleaned-up"; exit 130' INT
: > "$STUB_DIR/installer-ready"
while :; do sleep 0.05; done
"""


def _start(tmp_path: Path, download_s: float) -> subprocess.Popen[str]:
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "sitecustomize.py").write_text(_STUB, encoding="utf-8")
    (stub / "installer.sh").write_text(_INSTALLER, encoding="utf-8")
    for name in ("home", "agent", "cwd", "tmp"):
        (tmp_path / name).mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not (k.endswith(("_API_KEY", "_TOKEN")) or k.startswith(("AELIX_", "OPENROUTER", "ANTHROPIC", "PI_")))
        and k not in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME")
    }
    env.update(
        HOME=str(tmp_path / "home"),
        TMPDIR=str(tmp_path / "tmp"),  # where the download goes
        AELIX_CODING_AGENT_DIR=str(tmp_path / "agent"),
        PYTHONPATH=str(stub),
        PYTHONIOENCODING="utf-8",
        STUB_DIR=str(stub),
        STUB_DOWNLOAD_S=str(download_s),
    )
    return subprocess.Popen(
        [sys.executable, "-m", "aelix_coding_agent", "--update"],
        cwd=tmp_path / "cwd",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,  # its own process group, which the "terminal" signals
    )


def _ctrl_c_when(proc: subprocess.Popen[str], marker: Path) -> None:
    deadline = time.monotonic() + 60
    while not marker.exists():
        assert proc.poll() is None, f"aelix ended before {marker.name}: {proc.communicate()}"
        assert time.monotonic() < deadline, f"{marker.name} never appeared"
        time.sleep(0.02)
    os.killpg(proc.pid, signal.SIGINT)


def _end(proc: subprocess.Popen[str]) -> tuple[int, str, str]:
    try:
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
    return proc.returncode, out, err


def test_a_ctrl_c_while_the_installer_runs_is_waited_for_then_one_line_and_130(tmp_path: Path) -> None:
    proc = _start(tmp_path, download_s=0)
    stub = tmp_path / "stub"
    try:
        _ctrl_c_when(proc, stub / "installer-ready")
    finally:
        code, out, err = _end(proc)
    # aelix waited for the installer's own cleanup (a second long) before it ended.
    assert (stub / "installer-cleaned-up").exists(), "aelix ended before the installer had cleaned up"
    assert code == 130, (code, err)
    assert "Traceback" not in err
    assert err.splitlines() == [
        "aelix --update: interrupted (Ctrl+C); the installer exited 130, and `aelix --version` says which version runs now."
    ], err
    assert out.startswith("aelix 0.1.0 -> 0.1.1\nrunning: AELIX_VERSION=v0.1.1 sh "), out


def test_a_ctrl_c_during_the_download_starts_no_installer(tmp_path: Path) -> None:
    proc = _start(tmp_path, download_s=3)
    stub = tmp_path / "stub"
    try:
        _ctrl_c_when(proc, stub / "downloading")
    finally:
        code, out, err = _end(proc)
    time.sleep(3.5)  # past the stub download: a worker that went on would start it now
    assert not (stub / "installer-started").exists(), "the installer started after the Ctrl+C"
    assert code == 130, (code, err)
    assert err.splitlines() == ["aelix --update: interrupted (Ctrl+C); nothing was installed."], err
    assert out == "aelix 0.1.0 -> 0.1.1\n"
    assert list((tmp_path / "tmp").glob("aelix-update-*")) == [], "the download was left behind"
