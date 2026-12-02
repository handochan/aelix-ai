"""Every install the line runs takes the verified wheels as --constraints (#932).

THE DEFECT. uv before 0.12 resolves with the prerelease mode
``if-necessary-or-explicit``: a pre-release only for a requirement that names one,
or for a package with no final release. ``aelix==0.1.0b2`` pins
``aelix-agent-core==0.1.0b2`` in its own metadata, which is no requirement of the
command, and since 0.1.0 is on PyPI every aelix name has a final release, so the
install line with uv 0.11.19 stopped on ``AELIX_VERSION=v0.1.0-beta.2`` with ``No
solution found ... pre-releases weren't enabled`` and exit 1 (measured on
``127b5ff1``: ``.omc/specs/installer-batch-2026-12-02/impl/932/``).

Now Step 5 writes one ``<name>==<version>`` line per wheel Step 4 verified into
``$tmp/constraints.txt`` and every ``uv tool install`` takes it as
``--constraints``: the plain install, the one with the carried extensions, each
add-back and the reinstall without what the check took out, and install.ps1's first
install that makes the launcher. The stub uv cannot resolve, so these rows pin the
argument and the file's content; the real resolve is the live runs with uv 0.11.19
and 0.13.12 (the evidence directory above) and CI's uv 0.11.19 pass.
On ``127b5ff1`` every row here fails: no call has ``--constraints``.

#932's fix round (verify F1, Codex review Y1-Y4): only a uv from 0.5.6 on gets the
flag; the caller's ``UV_CONSTRAINT`` entries go on as more ``--constraints``; only
the release's four names are constrained; and where uv before 0.13.0, which splits a
``--constraints`` value at spaces, meets a download directory with a space, uv runs
from ``$tmp`` and takes the file by its name there. Everywhere else uv runs from the
line's directory, as before #932, with the file's full path (verify round 2's N1 and
N2: running every install from ``$tmp`` broke a relative ``UV_CONSTRAINT`` under a
directory with a space and a relative ``UV_PYTHON_INSTALL_DIR``). The rows for those
fail on the line before the fix round, or before its second pass, each as its
docstring says.
"""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.packaging_gate.test_install_carry import _A, _B, _CONSTRAINTS, _SHELLS, _Step5

_ROOT = Path(__file__).resolve().parents[2]
_SH = _ROOT / "install.sh"
_PS1 = _ROOT / "install.ps1"


def _flag(box: _Step5) -> str:
    return f"--constraints {box.constraints_arg()} --python"


def _ran_in(box: _Step5, calls: list[str], where: Path) -> None:
    """Each ``uv tool install`` ran from ``where`` (the stub records ``pwd -P``), and
    the stub read the constraints file by the argument it got there."""

    cwds = box.cwds.read_text(encoding="utf-8").splitlines()
    assert cwds == [str(where.resolve())] * len(calls), cwds


def _caller(tmp_path: Path, name: str = "caller") -> Path:
    caller = tmp_path / name
    caller.mkdir()
    return caller


#: The two places uv can run from (#932's fix round): from the line's directory with
#: the file's full path (no space in the download directory), and from the download
#: directory with the file's name (a space in it, and a uv before 0.13.0).
_WHERE = [pytest.param("tmp", False, id="from-the-callers-directory"), pytest.param("t mp", True, id="from-tmp")]


@pytest.mark.parametrize("shell", _SHELLS)
def test_a_first_install_takes_the_verified_wheels_as_constraints(tmp_path: Path, shell: str) -> None:
    """No space in the download directory: uv runs from the caller's directory and
    takes ``$tmp/constraints.txt`` by its full path. Before the second pass of the fix
    round uv ran from ``$tmp`` and got the file's name."""

    box = _Step5(tmp_path, shell, existing=False)
    box.cwd = _caller(tmp_path)
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    # install.ps1 makes the launcher of a first install with a second, plain call (#934).
    assert calls == [box.call()] * (1 if shell == "sh" else 2), calls
    assert all(f"--constraints {box.tmp}/constraints.txt --python" in call for call in calls), calls
    _ran_in(box, calls, box.cwd)
    assert box.constraints_seen.read_text(encoding="utf-8").splitlines() == _CONSTRAINTS


@pytest.mark.parametrize("shell", _SHELLS)
def test_every_install_of_a_carry_and_its_add_back_takes_the_constraints(tmp_path: Path, shell: str) -> None:
    """The install with the carried set fails, aelix goes in alone, A goes back in, A
    and B fail together, and A is installed again: five calls, each constrained."""

    box = _Step5(tmp_path, shell)
    box.cwd = _caller(tmp_path)
    box.with_lines = [_A, _B]
    result, calls = box.run(1, 0, 0, 1, 0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [
        box.call(_A, _B),
        box.call(),
        box.call(_A, file="try.txt"),
        box.call(_A, _B, file="try.txt"),
        box.call(_A),
    ], calls
    assert all(_flag(box) in call for call in calls), calls
    _ran_in(box, calls, box.cwd)
    assert box.constraints_seen.read_text(encoding="utf-8").splitlines() == _CONSTRAINTS


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("printed", "said"),
    [
        ("uv 0.5.5 (95cd8b8b3 2024-11-27)", "uv 0.5.5 has no --constraints for 'uv tool install'"),
        ("uv 0.4.30", "uv 0.4.30 has no --constraints for 'uv tool install'"),
        ("uv-custom build", "'uv --version' did not give a version"),
        # Another program's version line: a version, but not uv's.
        ("ruff 0.6.9", "'uv --version' did not give a version"),
    ],
    ids=["0.5.5", "0.4.30", "unread", "not-uv"],
)
def test_a_uv_before_0_5_6_installs_as_before_932(tmp_path: Path, shell: str, printed: str, said: str) -> None:
    """``uv tool install --constraints`` is in uv 0.5.6 and later (verify F1, Codex
    review Y3): with an older uv the line runs the command it ran before #932, and
    says why a pre-release may not resolve. Before the fix round every call passed the flag,
    which uv 0.5.5 refuses ("unexpected argument '--constraints' found", exit 2)."""

    box = _Step5(tmp_path, shell, existing=False)
    box.uv_version = printed
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls and all("--constraints" not in call for call in calls), calls
    assert all(call.startswith(f"--force --find-links {box.tmp} --python ") for call in calls), calls
    assert said in result.stdout, result.stdout
    assert "'uv self update'" in result.stdout, result.stdout


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize("printed", ["uv 0.5.6 (b70c4f30e 2024-12-03)", "uv 0.13.12", "uv 1.0.0"])
def test_a_uv_from_0_5_6_on_takes_the_constraints(tmp_path: Path, shell: str, printed: str) -> None:
    box = _Step5(tmp_path, shell, existing=False)
    box.uv_version = printed
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls and all(_flag(box) in call for call in calls), calls
    assert "has no --constraints" not in result.stdout


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("tmp_name", "printed", "from_tmp"),
    [
        ("tmp", "uv 0.11.19 (stub)", False),
        ("tmp", "uv 0.5.6 (b70c4f30e 2024-12-03)", False),
        ("t mp", "uv 0.11.19 (stub)", True),
        ("t mp", "uv 0.12.23 (46b84fd0b 2026-10-03)", True),
        ("t mp", "uv 0.13.0 (4ecd0eff2 2026-10-09)", False),
        ("t mp", "uv 0.13.12", False),
        ("t mp", "uv 1.0.0", False),
    ],
    ids=["no-space-0.11.19", "no-space-0.5.6", "space-0.11.19", "space-0.12.23", "space-0.13.0", "space-0.13.12", "space-1.0.0"],
)
def test_uv_runs_from_tmp_only_where_it_would_split_the_files_path(
    tmp_path: Path, shell: str, tmp_name: str, printed: str, from_tmp: bool
) -> None:
    """uv 0.12.23 splits a ``--constraints`` path at a space and 0.13.0 does not
    (verify round 2, ``uv-split-direct.txt``). Only that uv with a download directory
    that has a space runs from ``$tmp`` and gets the file's name; every other one runs
    from the caller's directory, as before #932, and gets the full path as one
    argument, a space and all. Before the second pass of the fix round every one ran
    from ``$tmp`` with the name (the no-space and 0.13 rows fail there)."""

    box = _Step5(tmp_path, shell, existing=False, tmp_name=tmp_name)
    box.cwd = _caller(tmp_path)
    box.uv_version = printed
    assert box.runs_from_tmp() is from_tmp
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    want = "constraints.txt" if from_tmp else f"{box.tmp}/constraints.txt"
    argv = (tmp_path / "uv-argv").read_text(encoding="utf-8").splitlines()
    assert argv and all(f"<--constraints><{want}><--python>" in a for a in argv), argv
    _ran_in(box, calls, box.tmp if from_tmp else box.cwd)
    assert box.constraints_seen.read_text(encoding="utf-8").splitlines() == _CONSTRAINTS
    # The caller set no UV_PYTHON_INSTALL_DIR, and none reaches uv from either place.
    seen = (tmp_path / "uv-python-install-dirs").read_text(encoding="utf-8").splitlines()
    assert seen == [""] * len(calls), seen


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(("tmp_name", "from_tmp"), _WHERE)
def test_the_callers_uv_constraint_entries_go_on_as_more_constraints(
    tmp_path: Path, shell: str, tmp_name: str, from_tmp: bool
) -> None:
    """uv reads UV_CONSTRAINT only when no --constraints is given (measured on 0.5.6,
    0.11.19 and 0.13.12), so the line's own flag dropped the caller's (Codex review
    Y2). Each entry, split at spaces as uv splits it, goes on as one more. From the
    caller's directory each goes on as given, so uv reads a relative one there, as it
    reads UV_CONSTRAINT (verify round 2's N1: made absolute under a caller's directory
    with a space, it was split by uv 0.11.19, ``File not found``, where the line before
    #932 installed; before the fix round's second pass it was made absolute, and that
    row fails there). From ``$tmp`` a relative one is made absolute against the
    caller's directory; a URL stays as it is either way. Before the fix round none went
    on."""

    caller = _caller(tmp_path, "caller dir")
    box = _Step5(tmp_path, shell, existing=False, tmp_name=tmp_name)
    box.cwd = caller
    box.extra_env = {"UV_CONSTRAINT": f"{tmp_path}/policy.txt  rel/team.txt https://example.invalid/c.txt"}
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    _ran_in(box, calls, box.tmp if from_tmp else caller)
    # The caller's directory as the shell spells it: through a symlinked /tmp or not.
    rels = [f"{here}/rel/team.txt" for here in (caller, caller.resolve())] if from_tmp else ["rel/team.txt"]
    # The caller's directory has a space in it: a relative entry made absolute reaches
    # uv as ONE argument (install.sh splits $uv_constraints at newlines only).
    argv = (tmp_path / "uv-argv").read_text(encoding="utf-8").splitlines()
    assert argv and all(any(f"<--constraints><{rel}><--constraints>" in a for rel in rels) for a in argv), argv
    wants = {
        f"--constraints {box.constraints_arg()} --constraints {tmp_path}/policy.txt"
        f" --constraints {rel} --constraints https://example.invalid/c.txt --python "
        for rel in rels
    }
    assert calls and all(any(w in call for w in wants) for call in calls), (wants, calls)


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(("tmp_name", "from_tmp"), _WHERE)
def test_a_relative_aelix_python_is_made_absolute_where_uv_runs_from_tmp(
    tmp_path: Path, shell: str, tmp_name: str, from_tmp: bool
) -> None:
    """AELIX_PYTHON may name an interpreter by its path. Where uv runs from ``$tmp`` a
    relative one is made absolute against the caller's directory, and from the
    caller's directory it reaches uv as written, as before #932 (that row fails on
    the fix round's first pass, which made it absolute for every install). A version
    request stays as it is (every other row)."""

    caller = _caller(tmp_path)
    box = _Step5(tmp_path, shell, existing=False, tmp_name=tmp_name)
    box.cwd = caller
    pre = 'AELIX_PYTHON="venv/bin/python"\n'
    if shell == "sh":
        box.sh_prelude = pre
    else:
        box.ps1_prelude = "$AelixPython = 'venv/bin/python'\n"
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    _ran_in(box, calls, box.tmp if from_tmp else caller)
    heres = (caller, caller.resolve()) if from_tmp else ()
    wants = {f" --python {here}/venv/bin/python aelix" for here in heres} or {" --python venv/bin/python aelix"}
    assert calls and all(any(w in call for w in wants) for call in calls), calls


@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(("tmp_name", "from_tmp"), _WHERE)
@pytest.mark.parametrize("given", ["pyd", "abs"])
def test_a_relative_uv_python_install_dir_is_made_absolute_where_uv_runs_from_tmp(
    tmp_path: Path, shell: str, tmp_name: str, from_tmp: bool, given: str
) -> None:
    """Verify round 2's N2: with every install run from ``$tmp``, a relative
    UV_PYTHON_INSTALL_DIR put the interpreter uv downloaded in ``$tmp``, which the
    cleanup removed, and the line still said done (uv 0.11.19, ``aelix`` then failed
    with ``bad interpreter``). Where uv runs from ``$tmp`` a relative one is made
    absolute against the caller's directory (that row fails on the fix round's first
    pass, where uv got ``pyd``); from the caller's directory, and an absolute one
    from either place, reach uv as given."""

    caller = _caller(tmp_path)
    value = "pyd" if given == "pyd" else str(tmp_path / "abs-pyd")
    box = _Step5(tmp_path, shell, existing=False, tmp_name=tmp_name)
    box.cwd = caller
    box.extra_env = {"UV_PYTHON_INSTALL_DIR": value}
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    _ran_in(box, calls, box.tmp if from_tmp else caller)
    seen = (tmp_path / "uv-python-install-dirs").read_text(encoding="utf-8").splitlines()
    wants = {f"{here}/pyd" for here in (caller, caller.resolve())} if from_tmp and given == "pyd" else {value}
    assert len(seen) == len(calls) and all(s in wants for s in seen), (wants, seen)


@pytest.mark.parametrize("shell", [p for p in _SHELLS if p.values[0] != "sh"])
@pytest.mark.parametrize(("tmp_name", "from_tmp"), _WHERE)
def test_the_launcher_install_takes_the_tool_directories_as_full_paths_from_tmp(
    tmp_path: Path, shell: str, tmp_name: str, from_tmp: bool
) -> None:
    """install.ps1's first install makes the launcher with uv's default directories
    (#934). Where uv runs from ``$tmp``, a relative UV_TOOL_BIN_DIR, which ``uv tool
    dir --bin`` prints as it is (uv 0.11.19 and 0.13.12), would put the launcher there:
    the call gets the full path the line resolved from its own directory (before the
    fix round it got none, the caller's variable, unset here). From the caller's
    directory it gets the caller's own, as before #932 (that row fails on the fix
    round's first pass, which set both for every launcher install)."""

    box = _Step5(tmp_path, shell, existing=False, tmp_name=tmp_name)
    box.cwd = tmp_path
    box.bin = tmp_path / "rel-bin"
    (tmp_path / "uv-bin-printed").write_text("rel-bin\n", encoding="utf-8")
    result, calls = box.run(0)
    assert result.returncode == 0, result.stdout + result.stderr
    _ran_in(box, calls, box.tmp if from_tmp else tmp_path)
    bins = (tmp_path / "uv-bin-dirs").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2 and bins[1] == (str((tmp_path / "rel-bin").resolve()) if from_tmp else ""), bins


def _sh_constraints_line() -> str:
    lines = [ln for ln in _SH.read_text(encoding="utf-8").splitlines() if ln.endswith('> "$tmp/constraints.txt"')]
    assert len(lines) == 1, lines
    return lines[0]


def _ps1_constraints_lines() -> str:
    text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    lines = [
        ln.strip() for ln in text.splitlines()
        if ln.strip().startswith(("Write-Lines $constraintsFile ", "$constraintNames = "))
    ]
    assert len(lines) == 2, lines
    return "\n".join(lines)


#: Wheel names as SHA256SUMS could list them, a pre-release among them: three of the
#: four names at the release's version (aelix_coding_agent's wheel is absent), a second
#: version of one, and two named like extensions, one at the release's version.
_NAMES = [
    "aelix-0.1.0b2-py3-none-any.whl",
    "aelix_agent_core-0.1.0b2-py3-none-any.whl",
    "aelix_ai-0.1.0b2-py3-none-any.whl",
    "aelix_ai-0.0.9-py3-none-any.whl",
    "aelix_example_ext-0.1.0b2-py3-none-any.whl",
    "aelix_server-1.2.3rc1-py3-none-any.whl",
]
_WANT = ["aelix==0.1.0b2", "aelix-agent-core==0.1.0b2", "aelix-ai==0.1.0b2"]


def test_install_sh_constrains_only_the_four_names_at_the_release_version(tmp_path: Path) -> None:
    """Codex review Y4: before the fix round every listed wheel became a line, so an
    extension-named wheel constrained a carried extension and two versions of
    ``aelix-ai`` made the solve unsatisfiable; a missing name is left to resolve as
    before #932."""

    (tmp_path / ".wheels").write_text("".join(n + "\n" for n in _NAMES), encoding="utf-8")
    subprocess.run(["sh", "-c", f'tmp="{tmp_path}"; version=0.1.0b2\n{_sh_constraints_line()}'], check=True, timeout=30)
    assert (tmp_path / "constraints.txt").read_text(encoding="utf-8").splitlines() == _WANT


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh runs install.ps1's line where it is installed")
def test_install_ps1_makes_the_same_constraints(tmp_path: Path) -> None:
    out = tmp_path / "constraints.txt"
    names = ", ".join("'" + n + "'" for n in _NAMES)
    command = "\n".join(
        [
            "Set-StrictMode -Version Latest",
            "$ErrorActionPreference = 'Stop'",
            "function Write-Lines { param([string]$Path, [string[]]$Lines = @())"
            " [System.IO.File]::WriteAllText($Path, ((@($Lines) | ForEach-Object { \"$_`n\" }) -join '')) }",
            f"$wheels = @({names}, 'aelix.whl')",
            "$version = '0.1.0b2'",
            f"$constraintsFile = '{out}'",
            _ps1_constraints_lines(),
        ]
    )
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    subprocess.run(
        [str(shutil.which("pwsh")), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        check=True, timeout=120, capture_output=True,
    )
    assert out.read_text(encoding="utf-8").splitlines() == _WANT


def test_both_installers_constrain_every_install_line() -> None:
    """The one ``uv tool install`` line each installer has carries the constraints
    arguments, which start with the file by its full path, or by its name where uv runs
    from ``$tmp``; the Write-Lines in the test above is install.ps1's own (its body is
    held equal)."""

    sh_text = _SH.read_text(encoding="utf-8")
    sh = [ln.strip() for ln in sh_text.splitlines() if ln.strip().startswith("uv tool install ")]
    ps1_text = _PS1.read_text(encoding="utf-8").replace("\r\n", "\n")
    ps1 = [ln.strip() for ln in ps1_text.splitlines() if ln.strip().startswith("& uv tool install ")]
    assert len(sh) == 1 and '--find-links "$tmp" $uv_constraints --python ' in sh[0], sh
    assert 'uv_constraints="--constraints\n$tmp/constraints.txt"\n' in sh_text
    assert 'uv_constraints="--constraints\nconstraints.txt"\n' in sh_text
    assert len(ps1) == 1 and "--find-links $tmp @uvConstraints --python " in ps1[0], ps1
    assert "$uvConstraints = @('--constraints', $(if ($uvCd) { 'constraints.txt' } else { $constraintsFile }))" in ps1_text
    assert "$constraintsFile = Join-Path $tmp 'constraints.txt'" in ps1_text
    body = re.search(r"    function Write-Lines \{\n.*?\n    \}\n", ps1_text, re.DOTALL)
    assert body and "[System.IO.File]::WriteAllText($Path, ((@($Lines) | ForEach-Object { \"$_`n\" }) -join ''))" in (
        body.group(0)
    )
