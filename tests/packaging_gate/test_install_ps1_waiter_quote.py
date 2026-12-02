"""install.ps1 hands its switch waiter each path whole when one ends in a backslash.

THE DEFECT (#941, from #934; Codex review of #932's batch). An install
that finds an aelix from before #934 still running leaves the new version in
``.pending`` and starts a hidden waiter (``Start-SwitchWaiter``) with four paths:
its script, the versions directory, uv's tool path and the park root, the parent of
uv's tool directory. Each was wrapped as ``"<path>"``. With ``UV_TOOL_DIR=D:\\tools``
the park root is ``D:\\``, and by the Windows rules for a command line (a backslash
before a quote escapes it) ``"D:\\"`` opens a quote that the next path closes: the
waiter got ``D:" D:\\tools\\aelix D:"`` and two arguments where it reads four, so
after the parent had said the switch was pending, the waiter could not park the old
directory. Now a run of backslashes at a path's end is doubled before the closing
quote, which those rules read back as the path.

These rows run install.ps1's own ``Start-SwitchWaiter`` under pwsh, with
``Start-Process`` launching ``/usr/bin/printf`` in place of Windows PowerShell:
pwsh's Start-Process joins ``-ArgumentList`` into one command line and .NET splits
it by the Windows rules on every platform, so printf prints the arguments the waiter
would get (measured on pwsh 7.6.5, macOS: ``[D:" D:\\tools\\aelix D:"]`` with
the quoting before this change). With that quoting both rows fail.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.env_sandbox import child_env

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("pwsh") is None or not Path("/usr/bin/printf").exists(),
    reason="pwsh starts /usr/bin/printf in the waiter's place where both are installed",
)

_PS1 = Path(__file__).resolve().parents[2] / "install.ps1"


def _start_switch_waiter() -> str:
    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = text.index("function Start-SwitchWaiter {")
    return text[start : text.index("\n}\n", start) + 3]


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _waiter_argv(tmp_path: Path, tool_link: str, park_root: str) -> list[str]:
    vroot = tmp_path / "Jane Doe" / "versions"
    vroot.mkdir(parents=True)
    out = tmp_path / "argv.txt"
    script = tmp_path / "waiter-quote.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + _start_switch_waiter()
        # A function is found before the cmdlet of its name: the real Start-Process,
        # with printf in Windows PowerShell's place and the arguments as given; and
        # Join-Path with a stand-in for an empty folder, since
        # [Environment]::GetFolderPath('System') is empty on Linux (CI on ubuntu:
        # Join-Path refused it) and /System on macOS, and the waiter's shell path is
        # not used here.
        + "function Join-Path { param([string]$Path, [string]$ChildPath) "
        + "if (-not $Path) { $Path = '/' } Microsoft.PowerShell.Management\\Join-Path -Path $Path -ChildPath $ChildPath }\n"
        + "function Start-Process { param([string]$FilePath, [string]$WindowStyle, [string[]]$ArgumentList) "
        + "Microsoft.PowerShell.Management\\Start-Process -FilePath '/usr/bin/printf' "
        + f"-ArgumentList (@('[%s]\\n') + $ArgumentList) -RedirectStandardOutput {_q(str(out))} -Wait -NoNewWindow }}\n"
        + f"Start-SwitchWaiter 'the waiter' {_q(str(vroot))} {_q(tool_link)} {_q(park_root)}\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(script)],
        env=child_env(tmp_path, PATH=f"/usr/bin{os.pathsep}/bin"),
        capture_output=True, encoding="utf-8", errors="replace", timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines[:5] == ["[-NoProfile]", "[-NonInteractive]", "[-ExecutionPolicy]", "[Bypass]", "[-File]"], lines
    assert (vroot / ".waiter.ps1").read_text(encoding="utf-8") == "the waiter"
    return [ln[1:-1] for ln in lines[5:]] + [str(vroot)]


def test_a_drive_root_park_root_reaches_the_waiter_whole(tmp_path: Path) -> None:
    """UV_TOOL_DIR=D:\\tools: the park root is ``D:\\``. Before the fix round the waiter
    got two arguments, ``D:" D:\\tools\\aelix D:"`` among them."""

    got = _waiter_argv(tmp_path, "D:\\tools\\aelix", "D:\\")
    vroot = got.pop()
    assert got == [f"{vroot}/.waiter.ps1", vroot, "D:\\tools\\aelix", "D:\\"], got


def test_every_path_with_trailing_backslashes_and_spaces_reaches_the_waiter_whole(tmp_path: Path) -> None:
    """Two backslashes at the end, and a space in the versions directory (a profile
    such as ``C:\\Users\\Jane Doe``): each comes back as it went in."""

    got = _waiter_argv(tmp_path, "E:\\Tools Dir\\aelix\\", "E:\\\\")
    vroot = got.pop()
    assert got == [f"{vroot}/.waiter.ps1", vroot, "E:\\Tools Dir\\aelix\\", "E:\\\\"], got
