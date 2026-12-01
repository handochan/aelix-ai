"""#937: the install line's last check runs the launcher it switched, and says so
when another aelix comes first on PATH.

Until #937 both installers' Step 6 ran the first ``aelix`` the shell found. With an
activated virtual environment, a pip or pipx install, or an older copy in a
directory ahead of uv's tool bin, an upgrade printed that one's version, then
"done. 'aelix' is on your PATH.", and ``aelix`` in that shell kept starting it,
while the launcher in uv's tool bin started the new release (measured on macOS
with main's install.sh and a repository's activated ``.venv``: the line printed
``0.1.0b2``, the launcher printed ``0.1.1``).

These rows EXECUTE each installer's real Step 6 (install.sh under sh, and dash and
bash where a row says; install.ps1 under pwsh where it is installed, in the three
modes of ``test_install_carry``), with a stub launcher in a stub uv tool bin and the
PATH each row names. Outside Windows a program has no extension, so the PowerShell
rows name the launcher ``aelix``, as ``Get-Command`` finds it; the Windows e2e job
in .github/workflows/ci.yml runs the real ``aelix.exe``. Run against the installers
of the commit before #937 (``e4753e62``) on macOS with pwsh, dash and bash, 108 rows
ran: 84 fail; the 24 that pass are the rows where the launcher, or what starts it,
comes first on PATH, where the old Step 6 said "done" too, and the four where
``uv tool update-shell`` fails, which it said the same way. The rows that need
another spelling of a directory, dash or bash skip where those are missing.

Known limits, left as they are (an installer's last message, in setups this rare):
install.ps1 compares the file it finds by its directory and name, so a link to the
launcher elsewhere, or a PowerShell alias to it, is named as another aelix; a
PowerShell alias whose name is the launcher's full path still stands in for the
smoke; PowerShell's own fallback from ``aelix`` to a ``Get-Aelix`` command is not
seen; a relative VIRTUAL_ENV is read against the process's directory, not the
session's location; install.sh exits 1 when its stdout is closed, as every step
does.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.env_sandbox import child_env
from tests.packaging_gate.test_install_carry import _SHELLS, _exe, _step5_ps1_layout

_ROOT = Path(__file__).resolve().parents[2]
_SH = _ROOT / "install.sh"
_PS1 = _ROOT / "install.ps1"
_SHADOW = "0.0.0-shadow"
_PS1_ONLY = [p for p in _SHELLS if p.values[0] != "sh"]
_SH_ONLY = [p for p in _SHELLS if p.values[0] == "sh"]


def _step6_sh() -> str:
    """install.sh's ``physical`` helper and its Step 6, to the end of the script."""

    text = _SH.read_text(encoding="utf-8")
    start = text.index("physical() {")
    return text[start : text.index("\n", start) + 1] + text[text.index("# ── Step 6") :]


def _step6_ps1() -> str:
    """install.ps1's Step 6, to the end of its ``try`` block."""

    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = text.index("    # -- Step 6")
    return text[start : text.index("\n}\nfinally {\n", start) + 1]


class _Step6:
    """Step 6 with a stub launcher in a stub uv tool bin."""

    def __init__(self, root: Path, shell: str) -> None:
        self.root = root
        self.shell = shell
        self.bin = root / "uv-bin"
        self.stubs = root / "stubs"
        self.calls = root / "uv-calls"
        # On Windows the launcher is aelix.exe; outside Windows a program has no
        # extension, so the PowerShell rows name it aelix, as Get-Command finds it.
        self.launcher = self.bin / "aelix"
        _exe(self.launcher, 'if [ "$1" = "--version" ]; then echo 0.1.1; exit 0; fi\nexit 9\n')
        self.write_uv(0)
        self.sh_prelude = ""  # shell lines before Step 6
        self.ps1_prelude = ""  # PowerShell lines before Step 6
        self.cwd: Path | None = None  # where the shell runs (the root by default)
        self.with_uv = True
        self.sh = "sh"  # the POSIX shell install.sh's lines run under

    def write_uv(self, code: int) -> None:
        """A stub uv that records its arguments and exits with ``code``."""

        _exe(self.stubs / "uv", f'echo "$*" >> "{self.calls}"\nexit {code}\n')

    def shadow(self, directory: Path) -> Path:
        """Another aelix in ``directory``, which prints a version of its own."""

        _exe(directory / "aelix", f"echo {_SHADOW}\n")
        return directory / "aelix"

    def run(self, *path: Path | str, **extra: str) -> str:
        dirs = [str(p) for p in path] + ([str(self.stubs)] if self.with_uv else []) + ["/usr/bin", "/bin"]
        env = child_env(self.root, PATH=os.pathsep.join(dirs), **extra)
        if self.shell == "sh":
            script = (
                "set -eu\n"
                'log() { printf "%s\\n" "aelix-install: $*"; }\n'
                'have() { command -v "$1" >/dev/null 2>&1; }\n'
                f'bin_dir="{self.bin}"; version=0.1.1\n' + self.sh_prelude + _step6_sh()
            )
            argv = [self.sh, "-c", script]
        else:
            mode = {
                "ps1": "",
                "ps1-legacy": "$PSNativeCommandArgumentPassing = 'Legacy'\n",
                "ps1-native-stop": "$PSNativeCommandUseErrorActionPreference = $true\n",
            }[self.shell]
            path_ps1 = self.root / "step6.ps1"
            path_ps1.write_text(
                "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
                + mode
                # The installer's earlier native calls have set it; StrictMode
                # refuses to read it unset (verify r1 F4).
                + "$global:LASTEXITCODE = 0\n"
                + 'function Write-Log { param([string]$Message) Write-Host "aelix-install: $Message" }\n'
                "function Test-Have { param([string]$Name) $null -ne (Get-Command $Name -ErrorAction SilentlyContinue) }\n"
                "function Invoke-Native { param([scriptblock]$Command) $PSNativeCommandUseErrorActionPreference = $false; & $Command }\n"
                f"$binDir = '{self.bin}'; $launcher = '{self.launcher}'; $version = '0.1.1'\n"
                + _step5_ps1_layout()
                + self.ps1_prelude
                + "try {\n"
                + _step6_ps1()
                + "}\nfinally {}\n",
                encoding="utf-8",
            )
            argv = [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-File", str(path_ps1)]
        result = subprocess.run(
            argv,
            env=env,
            cwd=self.cwd or self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout
        return result.stdout

    def update_shell_calls(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []


def _done(out: str) -> bool:
    return "aelix-install: done. 'aelix' is on your PATH." in out


@pytest.mark.parametrize("shell", _SHELLS)
def test_the_launcher_first_on_path_is_done(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    out = box.run(box.bin)
    assert out.splitlines()[0] == "0.1.1", out
    assert _done(out), out
    assert "another aelix" not in out, out
    assert box.update_shell_calls() == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_another_aelix_first_on_path_is_named_and_not_run(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    other = tmp_path / "other-bin"
    shadow = box.shadow(other)
    out = box.run(other, box.bin)
    assert _SHADOW not in out, out
    assert out.splitlines()[0] == "0.1.1", out
    assert not _done(out), out
    assert f"another aelix first on its PATH: {shadow}." in out or f"another aelix first: {shadow}." in out, out
    assert f"not the launcher in {box.bin}." in out, out
    assert f"remove it, or put {box.bin} ahead of {other} in PATH; until then, start {box.launcher}." in out, out
    assert "deactivate" not in out, out
    assert box.update_shell_calls() == []


@pytest.mark.parametrize("shell", _SHELLS)
def test_one_in_the_active_virtual_environment_says_deactivate(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    venv = tmp_path / "venv"
    shadow = box.shadow(venv / "bin")
    out = box.run(venv / "bin", box.bin, VIRTUAL_ENV=str(venv))
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert str(shadow) in out, out
    assert f"it is in the active virtual environment ({venv}): run 'deactivate', or start {box.launcher}." in out, out
    assert "remove it" not in out, out


@pytest.mark.parametrize("through", ["VIRTUAL_ENV", "PATH"])
@pytest.mark.parametrize("shell", _SHELLS)
def test_an_active_environment_reached_through_a_link_says_deactivate(
    tmp_path: Path, shell: str, through: str
) -> None:
    """VIRTUAL_ENV or the PATH entry spelled through a symlink, the other one not."""

    box = _Step6(tmp_path, shell)
    venv = tmp_path / "venv"
    box.shadow(venv / "bin")
    link = tmp_path / "venv-link"
    link.symlink_to(venv, target_is_directory=True)
    named, found = (link, venv) if through == "VIRTUAL_ENV" else (venv, link)
    out = box.run(found / "bin", box.bin, VIRTUAL_ENV=str(named))
    assert not _done(out), out
    assert f"another aelix first: {found / 'bin' / 'aelix'}." in out or (
        f"another aelix first on its PATH: {found / 'bin' / 'aelix'}." in out
    ), out
    assert f"it is in the active virtual environment ({named}): run 'deactivate'" in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_virtual_environment_where_it_is_not_found_is_not_blamed(tmp_path: Path, shell: str) -> None:
    """An active environment whose name the other aelix's directory only starts with."""

    box = _Step6(tmp_path, shell)
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    other = tmp_path / "venv2" / "bin"
    box.shadow(other)
    out = box.run(other, box.bin, VIRTUAL_ENV=str(tmp_path / "venv"))
    assert not _done(out), out
    assert f"remove it, or put {box.bin} ahead of {other} in PATH" in out, out
    assert "deactivate" not in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_path_entry_that_spells_the_tool_bin_in_another_case_is_the_tool_bin(
    tmp_path: Path, shell: str
) -> None:
    """Windows' PATH and uv's answer often differ in case (``C:\\Users\\X`` against
    ``C:\\users\\x``); NTFS, like macOS's default APFS, is case-insensitive, so this
    row runs where the filesystem is."""

    box = _Step6(tmp_path, shell)
    other_case = tmp_path / "UV-BIN"
    if not other_case.is_dir():
        pytest.skip("a case-sensitive filesystem has no other spelling of the directory")
    out = box.run(other_case)
    assert _done(out), out
    assert "another aelix" not in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_path_entry_that_reaches_the_tool_bin_through_a_link_is_the_tool_bin(
    tmp_path: Path, shell: str
) -> None:
    box = _Step6(tmp_path, shell)
    link = tmp_path / "linked-bin"
    link.symlink_to(box.bin, target_is_directory=True)
    out = box.run(link)
    assert _done(out), out
    assert "another aelix" not in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_aelix_not_on_path_still_shows_the_launchers_version_and_updates_the_shell(
    tmp_path: Path, shell: str
) -> None:
    box = _Step6(tmp_path, shell)
    out = box.run()
    assert out.splitlines()[0] == "0.1.1", out
    assert "which is not on this shell's PATH." in out or "which is not on this session's PATH." in out, out
    assert not _done(out), out
    assert "another aelix" not in out, out
    assert box.update_shell_calls() == ["tool update-shell"]


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_a_powershell_function_named_aelix_is_named_as_one(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.ps1_prelude = f"function aelix {{ Write-Output '{_SHADOW}' }}\n"
    out = box.run(box.bin)
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert "another aelix first: the Function 'aelix'." in out, out
    assert f"a PowerShell Function comes before any program on PATH: remove it (your profile may define it), or start {box.launcher}." in out, out


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_a_script_named_aelix_first_on_path_is_named_by_its_path(tmp_path: Path, shell: str) -> None:
    """A PowerShell script on PATH is a file there, as a program is."""

    box = _Step6(tmp_path, shell)
    other = tmp_path / "other-bin"
    other.mkdir()
    (other / "aelix.ps1").write_text(f"Write-Output '{_SHADOW}'\n", encoding="utf-8")
    out = box.run(other, box.bin)
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert f"another aelix first: {other / 'aelix.ps1'}." in out, out
    assert f"remove it, or put {box.bin} ahead of {other} in PATH; until then, start {box.launcher}." in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_another_aelix_through_a_linked_path_entry_is_named_as_written(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.shadow(tmp_path / "other-bin")
    link = tmp_path / "other-link"
    link.symlink_to(tmp_path / "other-bin", target_is_directory=True)
    out = box.run(link, box.bin)
    assert not _done(out), out
    assert f"remove it, or put {box.bin} ahead of {link} in PATH; until then, start {box.launcher}." in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_aelix_in_a_directory_below_the_tool_bin_is_another_aelix(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    below = box.bin / "below"
    shadow = box.shadow(below)
    out = box.run(below, box.bin)
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert str(shadow) in out, out


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_another_link_to_the_launcher_first_on_path_is_done(tmp_path: Path, shell: str) -> None:
    """It starts what the launcher starts (verify r1 F5). install.ps1 compares the
    directory and the file name, so it warns here: a known limit."""

    box = _Step6(tmp_path, shell)
    other = tmp_path / "other-bin"
    other.mkdir()
    (other / "aelix").symlink_to(box.launcher)
    out = box.run(other, box.bin)
    assert _done(out), out
    assert "another aelix" not in out, out


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_the_shells_own_function_named_aelix_is_named_as_one(tmp_path: Path, shell: str) -> None:
    """``command -v`` answers with no slash; run from uv's tool bin with it off PATH,
    so a directory comparison of ``.`` would have matched (Codex r1 b, verify r1 F6)."""

    box = _Step6(tmp_path, shell)
    box.sh_prelude = f"aelix() {{ echo {_SHADOW}; }}\n"
    box.cwd = box.bin
    out = box.run()
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert (
        f"installed, but 'aelix' in this shell is the shell's own 'aelix' (a function or an alias), "
        f"not the launcher in {box.bin}: remove it, or start {box.launcher}." in out
    ), out
    assert box.update_shell_calls() == []


@pytest.mark.parametrize("posix_sh", ["sh", "dash", "bash"])
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_relative_path_entry_that_starts_with_a_dash_is_read_as_a_path(
    tmp_path: Path, shell: str, posix_sh: str
) -> None:
    """``dirname`` took ``-other-bin/aelix`` for an option under dash and bash, which
    answer ``command -v`` with the relative path; macOS's /bin/sh answers with an
    absolute one (Codex r1 b)."""

    if shutil.which(posix_sh) is None:
        pytest.skip(f"no {posix_sh} here")
    box = _Step6(tmp_path, shell)
    box.sh = posix_sh
    box.shadow(tmp_path / "-other-bin")
    out = box.run("-other-bin", box.bin)
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert "-other-bin/aelix. 'aelix' here starts that one" in out, out
    assert "-other-bin in PATH; until then" in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_active_environment_spelled_in_another_case_says_deactivate(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.shadow(tmp_path / "Venv" / "bin")
    if not (tmp_path / "VENV").is_dir():
        pytest.skip("a case-sensitive filesystem has no other spelling of the directory")
    out = box.run(tmp_path / "VENV" / "bin", box.bin, VIRTUAL_ENV=str(tmp_path / "Venv"))
    assert not _done(out), out
    assert f"it is in the active virtual environment ({tmp_path / 'Venv'}): run 'deactivate'" in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_launcher_that_does_not_start_does_not_stop_the_install(tmp_path: Path, shell: str) -> None:
    """Codex r1 e: a launch failure was a terminating error in install.ps1."""

    box = _Step6(tmp_path, shell)
    box.launcher.unlink()
    out = box.run()
    lines = out.splitlines()
    said = [i for i, line in enumerate(lines) if line.startswith(f"aelix-install: installed, but '{box.launcher} --version' ")]
    assert said, out
    # One line: not PowerShell's position text after it (verify r2 F5).
    assert lines[said[0] + 1].startswith("aelix-install: "), out
    assert box.update_shell_calls() == ["tool update-shell"]


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_uv_that_does_not_start_does_not_stop_the_install(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.with_uv = False
    out = box.run()
    assert out.splitlines()[0] == "0.1.1", out
    assert "'uv tool update-shell' failed; add uv's tool bin to PATH by hand" in out, out


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_another_file_named_aelix_in_the_tool_bin_is_not_the_launcher(tmp_path: Path, shell: str) -> None:
    """PowerShell takes aelix.ps1 before the program in the same directory, as it
    takes aelix.cmd before aelix.exe when PATHEXT lists .CMD first (Codex r1 b)."""

    box = _Step6(tmp_path, shell)
    # The launcher as Windows names it, which Get-Command outside Windows does not
    # take for 'aelix', so the script beside it is what it finds, as on Windows.
    box.launcher = box.launcher.rename(box.bin / "aelix.exe")
    (box.bin / "aelix.ps1").write_text(f"Write-Output '{_SHADOW}'\n", encoding="utf-8")
    out = box.run(box.bin)
    assert out.splitlines()[0] == "0.1.1", out
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert f"another aelix first: {box.bin / 'aelix.ps1'}." in out, out
    # Not "put <bin> ahead of <bin>" (verify r2 F4).
    assert f"aelix-install: remove it; until then, start {box.launcher}." in out, out
    assert "ahead of" not in out, out


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_a_link_that_cannot_be_read_still_compares_as_written(tmp_path: Path, shell: str) -> None:
    """Get-ResolvedDir gives '' for a path with a link it cannot read (#934 F1)."""

    box = _Step6(tmp_path, shell)
    box.ps1_prelude = "function Get-ResolvedDir { param([string]$Dir) return '' }\n"
    out = box.run(box.bin)
    assert _done(out), out


@pytest.mark.skipif(shutil.which("bash") is None, reason="a function named with a slash is bash's")
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_bash_function_named_as_the_launchers_path_does_not_stand_in(tmp_path: Path, shell: str) -> None:
    """``BASH_ENV`` can define one in the installer's own bash (Codex r1 a)."""

    box = _Step6(tmp_path, shell)
    box.sh = "bash"
    box.sh_prelude = f"{box.launcher}() {{ echo {_SHADOW}; }}\n"
    out = box.run(box.bin)
    assert out.splitlines()[0] == "0.1.1", out
    assert _done(out), out



@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_links_that_cannot_be_read_on_both_sides_are_not_one_directory(tmp_path: Path, shell: str) -> None:
    """Two empty answers from Get-ResolvedDir are no answer, not a match."""

    box = _Step6(tmp_path, shell)
    box.ps1_prelude = "function Get-ResolvedDir { param([string]$Dir) return '' }\n"
    shadow = box.shadow(tmp_path / "other-bin")
    out = box.run(tmp_path / "other-bin", box.bin)
    assert not _done(out), out
    assert str(shadow) in out, out


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_no_active_environment_is_not_the_current_directory(tmp_path: Path, shell: str) -> None:
    """With VIRTUAL_ENV unset, a Scripts under the current directory is no venv's."""

    box = _Step6(tmp_path, shell)
    box.shadow(tmp_path / "Scripts")
    out = box.run(tmp_path / "Scripts", box.bin)
    assert not _done(out), out
    assert f"remove it, or put {box.bin} ahead of {tmp_path / 'Scripts'} in PATH" in out, out
    assert "deactivate" not in out, out



@pytest.mark.parametrize("posix_sh", ["sh", "dash", "bash"])
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_file_in_the_current_directory_an_empty_path_entry_reaches_is_a_file(
    tmp_path: Path, shell: str, posix_sh: str
) -> None:
    """dash and busybox answer ``command -v`` with a bare name for it (verify r2 F1)."""

    if shutil.which(posix_sh) is None:
        pytest.skip(f"no {posix_sh} here")
    box = _Step6(tmp_path, shell)
    box.sh = posix_sh
    box.cwd = tmp_path / "work"
    box.shadow(box.cwd)
    out = box.run("", box.bin)
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert "'aelix' here starts that one, not the launcher in" in out, out
    assert "a function or an alias" not in out, out


@pytest.mark.parametrize("posix_sh", ["sh", "dash", "bash"])
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_the_launcher_an_empty_path_entry_reaches_from_the_tool_bin_is_done(
    tmp_path: Path, shell: str, posix_sh: str
) -> None:
    """Run from uv's tool bin with only an empty entry reaching it: typing 'aelix'
    starts the launcher, and the old Step 6 said done too (verify r2 F1)."""

    if shutil.which(posix_sh) is None:
        pytest.skip(f"no {posix_sh} here")
    box = _Step6(tmp_path, shell)
    box.sh = posix_sh
    box.cwd = box.bin
    out = box.run("")
    assert _done(out), out


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_active_environment_with_a_scripts_directory_says_deactivate(tmp_path: Path, shell: str) -> None:
    """A Windows venv, or one made by Git Bash's Python, has Scripts, not bin."""

    box = _Step6(tmp_path, shell)
    venv = tmp_path / "venv"
    box.shadow(venv / "Scripts")
    out = box.run(venv / "Scripts", box.bin, VIRTUAL_ENV=str(venv))
    assert not _done(out), out
    assert f"it is in the active virtual environment ({venv}): run 'deactivate'" in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_launcher_that_exits_non_zero_is_said(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    _exe(box.launcher, "exit 3\n")
    out = box.run(box.bin)
    assert f"aelix-install: installed, but '{box.launcher} --version' returned non-zero." in out, out


@pytest.mark.parametrize("shell", _SHELLS)
def test_an_update_shell_that_fails_is_said(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.write_uv(1)
    out = box.run()
    assert box.update_shell_calls() == ["tool update-shell"]
    assert "'uv tool update-shell' failed; add uv's tool bin to PATH by hand" in out, out
    assert "PATH updated for future" not in out, out


@pytest.mark.parametrize("shell", _PS1_ONLY)
def test_a_lookup_that_throws_does_not_stop_the_install(tmp_path: Path, shell: str) -> None:
    box = _Step6(tmp_path, shell)
    box.ps1_prelude = "function Get-Command { throw 'the lookup failed' }\n"
    out = box.run(box.bin)
    assert out.splitlines()[0] == "0.1.1", out
    assert not _done(out), out
    assert box.update_shell_calls() == ["tool update-shell"]


@pytest.mark.parametrize("posix_sh", ["sh", "dash", "bash"])
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_function_with_an_empty_path_entry_and_no_file_is_still_a_function(
    tmp_path: Path, shell: str, posix_sh: str
) -> None:
    if shutil.which(posix_sh) is None:
        pytest.skip(f"no {posix_sh} here")
    box = _Step6(tmp_path, shell)
    box.sh = posix_sh
    box.sh_prelude = f"aelix() {{ echo {_SHADOW}; }}\n"
    box.cwd = tmp_path / "work"
    box.cwd.mkdir()
    out = box.run("", box.bin)
    assert not _done(out), out
    assert "is the shell's own 'aelix' (a function or an alias)" in out, out


@pytest.mark.parametrize("posix_sh", ["sh", "dash", "bash"])
@pytest.mark.parametrize("shell", _SH_ONLY)
def test_a_function_with_an_empty_path_entry_beside_the_launcher_is_still_a_function(
    tmp_path: Path, shell: str, posix_sh: str
) -> None:
    """Run from uv's tool bin with an empty PATH entry: the file the entry reaches
    is the launcher, but 'aelix' starts the function (verify narrow F1)."""

    if shutil.which(posix_sh) is None:
        pytest.skip(f"no {posix_sh} here")
    box = _Step6(tmp_path, shell)
    box.sh = posix_sh
    box.sh_prelude = f"aelix() {{ echo {_SHADOW}; }}\n"
    box.cwd = box.bin
    out = box.run("")
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert "is the shell's own 'aelix' (a function or an alias)" in out, out


@pytest.mark.parametrize("shell", _SH_ONLY)
def test_an_exported_bash_function_with_a_dot_path_entry_is_still_a_function(tmp_path: Path, shell: str) -> None:
    """bash imports a function exported into the install line's shell, and answers
    ``command -v`` with its bare name; a '.' entry and the launcher in the current
    directory made that read as the launcher (verify narrow F1)."""

    if shutil.which("bash") is None:
        pytest.skip("no bash here")
    box = _Step6(tmp_path, shell)
    box.sh = "bash"
    box.cwd = box.bin
    out = box.run(".", **{"BASH_FUNC_aelix%%": f"() {{  echo {_SHADOW}\n}}"})
    assert _SHADOW not in out, out
    assert not _done(out), out
    assert "is the shell's own 'aelix' (a function or an alias)" in out, out
