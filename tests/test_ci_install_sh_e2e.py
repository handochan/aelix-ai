"""#279 — CI executes install.sh, the install line the README leads with.

THE GAP THIS CLOSES. Until #279 nothing executed ``install.sh``. Its only gate
was ``tests/packaging_gate/test_install_ps1_parity.py``, regex over text, while
``install.ps1`` had an end-to-end job since #106 whose first run found two
defects every regex had passed over. #263's interpreter promise (the tool
environment is built on 3.11-3.13) was therefore proven on Windows and on POSIX
by nothing at all.

What CI runs is only worth something while it is the thing users run, so this
file holds the ``install-sh-e2e`` job to the docs and to the arms it claims:

* the install steps are README's one-liner (and the guide's knob form) with the
  one substitution that makes a branch test its own bytes — the URL;
* uv is asserted ABSENT before the first pass, so Step 2's bootstrap arm is the
  one measured, and every arm is its own step with its own assert step, so a
  red run names the arm;
* the post-condition script (``.github/scripts/assert-install-sh.sh``) is
  executed here against a stub tool environment, and each post-condition is
  shown to FIRE — a checker that cannot fail would make the job a green light;
* since #278 the default interpreter range depends on the release installed
  (``>=3.11,<3.15`` from 0.1.0, ``>=3.11,<3.14`` before), so a sixth pass pins
  ``AELIX_VERSION=v0.1.0-beta.2`` with 3.14 on the runner, and the post-condition
  derives the range it expects from the version it resolved itself.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.env_sandbox import child_env

REPO_ROOT = Path(__file__).resolve().parents[1]
CI = REPO_ROOT / ".github" / "workflows" / "ci.yml"
ASSERT_SH = REPO_ROOT / ".github" / "scripts" / "assert-install-sh.sh"
README = REPO_ROOT / "README.md"
GUIDE = REPO_ROOT / "docs" / "guides" / "getting-started.md"

#: The published URL the docs print, and what CI substitutes for it: the
#: checked-out file, so a branch that breaks install.sh goes red on that branch.
RAW_URL = "https://raw.githubusercontent.com/handochan/aelix-ai/main/install.sh"
FILE_URL = '"file://$GITHUB_WORKSPACE/install.sh"'

#: ubuntu-latest's sh is dash; macos-latest's is bash 3.2 in POSIX mode.
RUNNERS = {"ubuntu-latest", "macos-latest"}

_PINNED_ACTION = re.compile(r"^[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}$")


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _job() -> dict[str, Any]:
    return _jobs()["install-sh-e2e"]


def _steps() -> list[dict[str, Any]]:
    return _job()["steps"]


def _install_steps() -> list[dict[str, Any]]:
    return [s for s in _steps() if str(s.get("name", "")).startswith("Install (")]


def _readme_one_liner() -> str:
    lines = [ln.strip() for ln in README.read_text(encoding="utf-8").splitlines()]
    found = [ln for ln in lines if ln.startswith("curl ") and ln.endswith("install.sh | sh")]
    assert len(found) == 1, found
    return found[0]


def _guide_knob_form() -> str:
    """The guide's spelling for passing a variable through the pipe, minus the variables."""

    text = GUIDE.read_text(encoding="utf-8")
    m = re.search(r'^\s*(sh -c "\$\(curl [^)]*install\.sh\)")\s*$', text, re.MULTILINE)
    assert m, "getting-started.md no longer shows the `sh -c \"$(curl ...)\"` knob form"
    return m.group(1)


# === the job is the README's line, run where it matters ======================


def test_the_job_runs_on_both_posix_runners() -> None:
    job = _job()
    assert job["runs-on"] == "${{ matrix.os }}"
    assert set(job["strategy"]["matrix"]["os"]) == RUNNERS
    assert job["strategy"].get("fail-fast") is False, "a red ubuntu leg must not hide the macOS one"
    assert "${{ matrix.os }}" in job["name"], "branch protection requires each leg by name"


def test_the_bootstrap_pass_and_the_rerun_are_the_readme_line() -> None:
    """Byte for byte, but for the URL. A user's ``| sh`` reads the script from a
    PIPE, which is what lets a child that reads stdin eat the rest of it; any
    other spelling (``sh install.sh``) would not measure that."""

    want = _readme_one_liner().replace(RAW_URL, FILE_URL)
    assert want != _readme_one_liner(), "the README URL changed; update RAW_URL"
    pipe_passes = [s for s in _install_steps() if "AELIX_" not in s["run"]]
    assert len(pipe_passes) == 2, [s["name"] for s in pipe_passes]
    for step in pipe_passes:
        assert step["run"].strip() == want, step["name"]


#: The release the pinned pass installs: the newest one that pins openai<2.0.
PINNED_OLD_TAG = "v0.1.0-beta.2"


@pytest.mark.parametrize(
    ("prefix", "arm"),
    [
        ("AELIX_EXTRAS=''", "bare CLI"),
        ("AELIX_PYTHON=''", "empty"),
        ("AELIX_PYTHON=3.11", "set"),
        (f"AELIX_VERSION={PINNED_OLD_TAG}", "pinned"),
    ],
)
def test_the_knob_passes_are_the_guides_form(prefix: str, arm: str) -> None:
    """``VAR=x curl ... | sh`` reaches curl only; the guide teaches
    ``VAR=x sh -c "$(curl ...)"``, so that is what the knob passes run."""

    want = f"{prefix} {_guide_knob_form().replace(RAW_URL, FILE_URL)}"
    matches = [s for s in _install_steps() if s["run"].strip() == want]
    assert len(matches) == 1, (want, [s["run"] for s in _install_steps()])
    assert arm in matches[0]["name"]


def test_uv_is_asserted_absent_before_the_first_install() -> None:
    """Otherwise Step 2's bootstrap arm can go dead in CI without a sound."""

    names = [s.get("name", "") for s in _steps()]
    absent = next(i for i, n in enumerate(names) if n.startswith("uv must be ABSENT"))
    first_install = names.index(_install_steps()[0]["name"])
    assert absent < first_install
    check = _steps()[absent]["run"]
    assert "command -v uv" in check and "exit 1" in check
    assert "bootstrap" in _install_steps()[0]["name"]


def test_every_install_is_followed_by_its_own_assert() -> None:
    """One assert per pass, naming the same arm, from a SEPARATE step."""

    steps = _steps()
    arms = []
    for i, step in enumerate(steps):
        if step not in _install_steps():
            continue
        nxt = steps[i + 1]
        arm = re.fullmatch(r"Install \((.+)\)", step["name"])
        assert arm, step["name"]
        assert nxt["name"].startswith("Assert what the script promised"), nxt["name"]
        assert nxt["run"].strip() == 'sh "$GITHUB_WORKSPACE/.github/scripts/assert-install-sh.sh"'
        assert nxt["env"]["E2E_ARM"].split(" - ")[0] == arm.group(1).split(" - ")[0], (step["name"], nxt["env"])
        arms.append(nxt["env"])
    assert len(arms) == 6
    assert len({a["E2E_ARM"] for a in arms}) == 6, "two passes share an arm name"
    # The knobs the asserts expect match what the passes set.
    by_arm = {a["E2E_ARM"]: a for a in arms}
    bare = next(a for k, a in by_arm.items() if "AELIX_EXTRAS=" in k)
    assert bare["E2E_EXPECT_EXTRAS"] == ""
    pinned = next(a for k, a in by_arm.items() if "AELIX_PYTHON=3.11" in k)
    assert pinned["E2E_EXPECT_PYTHON"] == "3.11"
    old_release = next(a for k, a in by_arm.items() if "AELIX_VERSION=" in k)
    assert old_release["E2E_EXPECT_TAG"] == PINNED_OLD_TAG
    for k, a in by_arm.items():
        if a is not bare:
            assert "E2E_EXPECT_EXTRAS" not in a, k
        if a is not pinned:
            assert "E2E_EXPECT_PYTHON" not in a, k
        if a is not old_release:
            assert "E2E_EXPECT_TAG" not in a, k


def test_the_empty_python_pass_runs_with_the_trap_armed() -> None:
    """An ignored ``--python ""`` and the default agree on a box whose newest
    interpreter is inside the range; 3.14 must be on the box first. The pinned
    old release (#278) needs the same trap: without 3.14 on the box, a default
    that widened for every release would still land it below 3.14."""

    names = [s.get("name", "") for s in _steps()]
    arm = next(i for i, n in enumerate(names) if n.startswith("Put Python 3.14 on the box"))
    empty = next(i for i, n in enumerate(names) if n.startswith("Install (pass 4 - AELIX_PYTHON="))
    old_release = next(i for i, n in enumerate(names) if n.startswith("Install (pass 6 - AELIX_VERSION="))
    assert arm < empty < old_release
    assert "uv python install 3.14" in _steps()[arm]["run"]
    assert '!= "3.14"' in _steps()[arm]["run"] and "exit 1" in _steps()[arm]["run"]


def test_the_windows_job_pins_the_old_release_with_the_trap_armed() -> None:
    """install.ps1's twin of pass 6 (#278): the same pinned tag, after 3.14 is
    on the runner, asserted from a separate step that knows which tag to
    expect."""

    steps = _jobs()["install-ps1-e2e"]["steps"]
    names = [s.get("name", "") for s in steps]
    arm = next(i for i, n in enumerate(names) if n.startswith("Put Python 3.14 on the box"))
    pinned = next(i for i, n in enumerate(names) if n.startswith("Install (pass 3 - AELIX_VERSION="))
    assert arm < pinned
    assert "uv python install 3.14" in steps[arm]["run"] and "exit 1" in steps[arm]["run"]
    # In the checkout, `uv python find` answers the repo's .python-version
    # (3.12), and the premise check fails on a box that has 3.14 (run
    # 38503137529); the POSIX job's trap step runs in runner.temp too.
    assert steps[arm].get("working-directory") == "${{ runner.temp }}", steps[arm]
    assert steps[pinned]["env"]["AELIX_VERSION"] == PINNED_OLD_TAG
    assert steps[pinned]["run"].strip() == "Get-Content -Raw install.ps1 | Invoke-Expression"
    check = steps[pinned + 1]
    assert check["name"].startswith("Assert what the script promised")
    assert check["env"]["E2E_EXPECT_TAG"] == PINNED_OLD_TAG


def test_installs_run_outside_the_checkout_under_pipefail() -> None:
    job = _job()
    assert job["defaults"]["run"]["shell"] == "bash", (
        "an explicit `shell: bash` is what adds -o pipefail; without it a failed "
        "curl hands sh an empty script and the step is green"
    )
    for step in _steps():
        if step.get("name", "").startswith(("Install (", "Assert what")):
            assert step.get("working-directory") == "${{ runner.temp }}", step["name"]


def test_no_setup_uv_and_every_action_pinned_by_sha() -> None:
    for job_id, job in _jobs().items():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses is None:
                continue
            assert _PINNED_ACTION.match(uses.split(" ")[0]), (job_id, uses)
    assert not any(
        str(s.get("uses", "")).startswith("astral-sh/setup-uv@") for s in _steps()
    ), "setup-uv would put uv on PATH and kill the bootstrap arm"


# === the post-condition script can fail ======================================

_SHELLS = [s for s in ("sh", "dash") if shutil.which(s)]

_VERSION = "0.1.0b2"
#: The first release whose default interpreter range includes 3.14 (#278). It was planned as
#: 0.1.0b3 and released as 0.1.0; no 0.1.0b3 was published.
_NEW_VERSION = "0.1.0"
_OLD_RANGE = '">=3.11, <3.14"'
_NEW_RANGE = '">=3.11, <3.15"'


def _sums(version: str) -> str:
    return (
        f"{'a' * 64}  aelix-{version}-py3-none-any.whl\n"
        f"{'b' * 64}  aelix_ai-{version}-py3-none-any.whl\n"
    )


def _write_exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class _Box:
    """A stub of what install.sh leaves behind: uv, gh, curl, the tool env.

    Since #934 (ADR-0322) the environment is a version directory under
    ``$HOME/.local/share/aelix/versions`` (``child_env`` makes ``root`` the
    HOME), the launcher in uv's tool bin is a symlink to that environment's own
    script, and uv's tool path is a symlink to the environment."""

    def __init__(self, root: Path, *, release: str = _VERSION) -> None:
        self.root = root
        self.release = release
        self.stub_bin = root / "stubs"
        self.tool_dir = root / "tools"
        self.bin_dir = root / "toolbin"
        self.vroot = root / ".local" / "share" / "aelix" / "versions"
        self.env_dir = self.vroot / release / "aelix"
        self.env_dir.mkdir(parents=True)
        self.bin_dir.mkdir(parents=True)
        (self.bin_dir / "aelix").symlink_to(self.env_dir / "bin" / "aelix")
        self.tool_dir.mkdir(parents=True)
        (self.tool_dir / "aelix").symlink_to(self.env_dir)
        self.state = root / "state"
        self.state.mkdir(parents=True)
        # Post-condition 4 asks `mktemp -d` where install.sh's download dir
        # would be and scans that directory. The real answer is shared by every
        # process of this user (the per-user temp dir on macOS, /tmp on Linux),
        # so a concurrent install.sh - another test, another checkout's suite -
        # would be a "leftover" here. This stand-in answers with a directory of
        # the box's own and, like macOS's mktemp, ignores TMPDIR.
        self.temp_root = root / "mktemp-root"
        self.temp_root.mkdir()
        real_mktemp = shutil.which("mktemp") or "/usr/bin/mktemp"
        _write_exe(self.stub_bin / "mktemp", f'exec "{real_mktemp}" -d "{self.temp_root}/tmp.XXXXXXXX"\n')
        self._tui = True
        self._listed = release
        self._python_line = ""
        _write_exe(
            self.stub_bin / "uv",
            f'case "$*" in\n'
            f'  "tool dir") echo "{self.tool_dir}" ;;\n'
            f'  "tool dir --bin") echo "{self.bin_dir}" ;;\n'
            f'  *) exit 2 ;;\n'
            f'esac\n',
        )
        _write_exe(self.stub_bin / "gh", f'echo "$*" >> "{root}/gh-calls"\necho v0.1.0-beta.2\n')
        (root / "sums").write_text(_sums(release), encoding="utf-8")
        # The URL the post-condition fetched SHA256SUMS from, for the pinned-tag rows.
        _write_exe(self.stub_bin / "curl", f'echo "$*" >> "{root}/curl-calls"\ncat "{root}/sums"\n')
        self.set_version(release)
        self.set_python("3.13.13", _OLD_RANGE if release == _VERSION else _NEW_RANGE)
        self.set_extras(tui=True)

    def set_version(self, version: str, *, listed: str | None = None) -> None:
        """``aelix --version`` prints ``version``; uv's receipt pins ``listed`` (default: the same)."""

        _write_exe(self.env_dir / "bin" / "aelix", f"echo {version}\n")
        self._listed = version if listed is None else listed
        if (self.env_dir / "uv-receipt.toml").exists():
            self._write_receipt()

    def set_python(self, version_info: str, recorded: str) -> None:
        self.env_dir.mkdir(parents=True, exist_ok=True)
        (self.env_dir / "pyvenv.cfg").write_text(
            f"home = /x/bin\nimplementation = CPython\nversion_info = {version_info}\n", encoding="utf-8"
        )
        self._python_line = f"python = {recorded}\n"
        self._write_receipt()

    def set_extras(self, *, tui: bool, importable: bool | None = None) -> None:
        self._tui = tui
        importable = tui if importable is None else importable
        _write_exe(self.env_dir / "bin" / "python", "exit 0\n" if importable else "exit 1\n")
        self._write_receipt()

    def _write_receipt(self) -> None:
        req = (
            f'requirements = [{{ name = "aelix", extras = ["tui"], specifier = "=={self._listed}" }}]\n'
            if self._tui
            else f'requirements = [{{ name = "aelix", specifier = "=={self._listed}" }}]\n'
        )
        (self.env_dir / "uv-receipt.toml").write_text("[tool]\n" + req + self._python_line, encoding="utf-8")

    def run(self, shell: str, *, path_head: list[Path] | None = None, **knobs: str) -> subprocess.CompletedProcess[str]:
        path = os.pathsep.join(str(p) for p in [*(path_head or []), self.stub_bin, self.bin_dir]) + os.pathsep + "/usr/bin:/bin"
        env = child_env(self.root, PATH=path, E2E_STATE_DIR=str(self.state), E2E_ARM="stub arm", **knobs)
        return subprocess.run(
            [shutil.which(shell) or shell, str(ASSERT_SH)], env=env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
        )


def _failed(result: subprocess.CompletedProcess[str], post: str) -> bool:
    return result.returncode == 1 and f"::error::install.sh e2e [stub arm] post-condition {post}:" in result.stdout


pytestmark_posix = pytest.mark.skipif(
    sys.platform == "win32",
    reason="assert-install-sh.sh is POSIX sh and runs only on the ubuntu/macOS legs of install-sh-e2e",
)


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
def test_the_assert_script_passes_a_good_install(tmp_path: Path, shell: str) -> None:
    box = _Box(tmp_path)
    result = box.run(shell)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "all post-conditions hold" in result.stdout
    assert (box.state / "aelix-e2e-asserted").exists()


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
def test_each_post_condition_fires(tmp_path: Path, shell: str) -> None:
    """Every check the job relies on, made false one at a time."""

    # (1) another aelix earlier on PATH than the uv tool launcher.
    box = _Box(tmp_path / "p1")
    _write_exe(tmp_path / "p1" / "other" / "aelix", f"echo {_VERSION}\n")
    assert _failed(box.run(shell, path_head=[tmp_path / "p1" / "other"]), "1")

    # (1) no launcher at all.
    box = _Box(tmp_path / "p1b")
    (box.bin_dir / "aelix").unlink()
    assert _failed(box.run(shell), "1")

    # (2) the installed version is not the one SHA256SUMS named. Each witness
    # is made false ALONE, so dropping either check goes red: first the
    # launcher's `--version` (uv's record agrees with SHA256SUMS) ...
    box = _Box(tmp_path / "p2")
    box.set_version("0.1.0b1", listed=_VERSION)
    assert _failed(box.run(shell), "2")

    # ... then uv's own record (the receipt's pin), with `--version` agreeing.
    box = _Box(tmp_path / "p2b")
    box.set_version(_VERSION, listed="0.1.0b1")
    assert _failed(box.run(shell), "2")

    # (3) the environment landed on 3.14 - the #262 crash.
    box = _Box(tmp_path / "p3")
    box.set_python("3.14.5", '">=3.11, <3.14"')
    assert _failed(box.run(shell), "3")

    # (3) below the default range's floor: 3.10 under the default request.
    box = _Box(tmp_path / "p3f")
    box.set_python("3.10.18", '">=3.11, <3.14"')
    assert _failed(box.run(shell), "3")

    # (3) an empty AELIX_PYTHON reached uv: no request recorded, though the
    # interpreter happened to land inside the range.
    box = _Box(tmp_path / "p3b")
    box.set_python("3.13.13", '""')
    assert _failed(box.run(shell), "3")

    # (3) AELIX_PYTHON=3.11 asked for, 3.13 delivered. Each witness made false
    # ALONE, as for (2): first the interpreter (uv recorded the request '3.11'
    # correctly, the environment is on 3.13) ...
    box = _Box(tmp_path / "p3c")
    box.set_python("3.13.13", '"3.11"')
    assert _failed(box.run(shell, E2E_EXPECT_PYTHON="3.11"), "3")

    # ... then the recorded request (the environment is on 3.11, but uv
    # recorded the default range, not the '3.11' the pass asked for).
    box = _Box(tmp_path / "p3c2")
    box.set_python("3.11.15", '">=3.11, <3.14"')
    assert _failed(box.run(shell, E2E_EXPECT_PYTHON="3.11"), "3")

    # (3b) AELIX_EXTRAS= asked for the bare CLI. Each witness ALONE: first uv
    # recorded [tui] in the receipt, though prompt_toolkit is not importable ...
    box = _Box(tmp_path / "p3d")
    box.set_extras(tui=True, importable=False)
    assert _failed(box.run(shell, E2E_EXPECT_EXTRAS=""), "3")

    # ... then the receipt is bare, but prompt_toolkit is importable.
    box = _Box(tmp_path / "p3d2")
    box.set_extras(tui=False, importable=True)
    assert _failed(box.run(shell, E2E_EXPECT_EXTRAS=""), "3")

    # (3b) the default tui pass, each witness ALONE: first [tui] recorded but
    # its dependency is not importable ...
    box = _Box(tmp_path / "p3e")
    box.set_extras(tui=True, importable=False)
    assert _failed(box.run(shell), "3")

    # ... then prompt_toolkit is importable, but uv recorded no [tui] extra.
    box = _Box(tmp_path / "p3g")
    box.set_extras(tui=False, importable=True)
    assert _failed(box.run(shell), "3")

    # (L) #934's layout, each part made false alone: the launcher is a copy, not
    # a symlink into the versions ...
    box = _Box(tmp_path / "pL1")
    (box.bin_dir / "aelix").unlink()
    _write_exe(box.bin_dir / "aelix", f"echo {_VERSION}\n")
    assert _failed(box.run(shell), "L")

    # ... it points into uv's tool path instead of a version directory ...
    box = _Box(tmp_path / "pL2")
    (box.bin_dir / "aelix").unlink()
    (box.bin_dir / "aelix").symlink_to(box.tool_dir / "aelix" / "bin" / "aelix")
    assert _failed(box.run(shell), "L")

    # ... uv's tool path is a real directory although no session held it ...
    box = _Box(tmp_path / "pL3")
    (box.tool_dir / "aelix").unlink()
    (box.tool_dir / "aelix").mkdir()
    assert _failed(box.run(shell), "L")
    # (the pass that names a held pre-#934 directory accepts exactly that)
    assert box.run(shell, E2E_EXPECT_LEGACY_HELD="1").returncode == 0

    # ... or a symlink to another version than the launcher runs.
    box = _Box(tmp_path / "pL4")
    (box.tool_dir / "aelix").unlink()
    (box.tool_dir / "aelix").symlink_to(box.vroot / "other" / "aelix")
    assert _failed(box.run(shell), "L")
    # and a held pre-#934 pass whose tool path IS a symlink is wrong too
    box = _Box(tmp_path / "pL5")
    assert _failed(box.run(shell, E2E_EXPECT_LEGACY_HELD="1"), "L")

    # (0) the install step before this assert did nothing: the receipt is
    # older than the previous assert's marker.
    box = _Box(tmp_path / "p0")
    assert box.run(shell).returncode == 0
    receipt = box.env_dir / "uv-receipt.toml"
    marker = box.state / "aelix-e2e-asserted"
    old = marker.stat().st_mtime - 60
    os.utime(receipt, (old, old))
    assert _failed(box.run(shell), "0")


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
@pytest.mark.parametrize(
    ("release", "version_info", "recorded"),
    [
        (_VERSION, "3.11.15", _OLD_RANGE),
        (_VERSION, "3.12.12", _OLD_RANGE),
        (_VERSION, "3.13.13", _OLD_RANGE),
        (_NEW_VERSION, "3.11.15", _NEW_RANGE),
        (_NEW_VERSION, "3.13.13", _NEW_RANGE),
        (_NEW_VERSION, "3.14.5", _NEW_RANGE),
    ],
)
def test_every_minor_inside_the_default_range_passes(
    tmp_path: Path, shell: str, release: str, version_info: str, recorded: str
) -> None:
    """Both ends of each default range: ``>=3.11,<3.14`` for 0.1.0b2 and
    ``>=3.11,<3.15`` for 0.1.0 (#278). The floor and the ceiling are each
    compared once; an off-by-one in the floor (``-le`` for ``-lt``) would reject
    3.11, the range's own first minor, and turn a good install red."""

    box = _Box(tmp_path, release=release)
    box.set_python(version_info, recorded)
    result = box.run(shell)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"tool interpreter: Python {version_info.rsplit('.', 1)[0]}" in result.stdout


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
def test_the_range_follows_the_release_installed(tmp_path: Path, shell: str) -> None:
    """#278: the post-condition expects the range the installer owes the
    release it resolved, by naming the two releases before 0.1.0."""

    # 0.1.0 on 3.15: past the new range too.
    box = _Box(tmp_path / "b3-315", release=_NEW_VERSION)
    box.set_python("3.15.0", _NEW_RANGE)
    assert _failed(box.run(shell), "3")

    # 0.1.0 built with the OLD request: an installer that never widened.
    box = _Box(tmp_path / "b3-old", release=_NEW_VERSION)
    box.set_python("3.13.13", _OLD_RANGE)
    assert _failed(box.run(shell), "3")

    # 0.1.0b2 built with the NEW request, landing on 3.13 by luck: the
    # recorded request is what gives an installer that widened for every
    # release away, on a box whose newest interpreter is not 3.14.
    box = _Box(tmp_path / "b2-new", release=_VERSION)
    box.set_python("3.13.13", _NEW_RANGE)
    assert _failed(box.run(shell), "3")

    # 0.1.0b2 on 3.14: the #262 crash, named as such.
    box = _Box(tmp_path / "b2-314", release=_VERSION)
    box.set_python("3.14.5", _OLD_RANGE)
    result = box.run(shell)
    assert _failed(result, "3")
    assert "openai<2.0" in result.stdout and "#262" in result.stdout


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_pinned_pass_resolves_its_own_tag(tmp_path: Path, shell: str) -> None:
    """``E2E_EXPECT_TAG`` (#278): the pinned pass's install skipped the API, so
    its assert must not ask the API either - it fetches that tag's SHA256SUMS."""

    box = _Box(tmp_path)
    result = box.run(shell, E2E_EXPECT_TAG="v0.1.0-beta.2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "gh-calls").exists(), (tmp_path / "gh-calls").read_text(encoding="utf-8")
    calls = (tmp_path / "curl-calls").read_text(encoding="utf-8")
    assert "/releases/download/v0.1.0-beta.2/SHA256SUMS" in calls, calls

    # Without the knob it is the newest release, through gh.
    box = _Box(tmp_path / "unpinned")
    assert box.run(shell).returncode == 0
    assert "releases" in (tmp_path / "unpinned" / "gh-calls").read_text(encoding="utf-8")


@pytestmark_posix
@pytest.mark.parametrize("shell", _SHELLS)
def test_a_leftover_download_dir_fires(tmp_path: Path, shell: str) -> None:
    """(4) install.sh's `trap cleanup` did not run. The leftover is planted
    where `mktemp -d` puts things, exactly as install.sh would have made it,
    and TMPDIR points somewhere else.

    The box's ``mktemp`` ignores TMPDIR, as macOS's does for a bare ``-d``
    (the per-user temp dir wins), so a checker that scanned ``$TMPDIR``
    instead of asking mktemp looks in the wrong place and passes - on every
    host, not only on a Mac, where the real mktemp would have shown it."""

    box = _Box(tmp_path)
    elsewhere = tmp_path / "tmpdir"
    elsewhere.mkdir()
    leftover = box.temp_root / "tmp.aelix279"
    leftover.mkdir()
    (leftover / ".wheels").write_text("aelix-0.1.0b2-py3-none-any.whl\n", encoding="utf-8")
    result = box.run(shell, TMPDIR=str(elsewhere))
    assert _failed(result, "4"), result.stdout + result.stderr
    assert leftover.name in result.stdout
    shutil.rmtree(leftover)
    result = box.run(shell, TMPDIR=str(elsewhere))
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"temp dir cleaned under {box.temp_root}" in result.stdout


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed on this host")
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a Windows checkout may carry CRLF, which shellcheck rejects; sh only ever reads the POSIX runners' copy",
)
def test_the_assert_script_is_shellcheck_clean() -> None:
    result = subprocess.run(
        ["shellcheck", "-s", "sh", str(ASSERT_SH)], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_assert_script_is_posix_sh() -> None:
    """A fallback for hosts without shellcheck, which flags these itself under ``-s sh``."""

    text = ASSERT_SH.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "#!/bin/sh"  # splitlines: a Windows checkout may carry CRLF
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    for bashism in (r"\[\[ ", r"(?m)^\s*local ", r"\bfunction\s+\w+", r"\$'", r"<<<", r"\bpipefail\b"):
        assert not re.search(bashism, code), bashism


# === #934: the upgrade runs while a session does (ADR-0322) =================

#: The last commit whose installers rebuilt the tool environment in place: the
#: upgrade passes start from an install it made, the layout every user has.
PRE_934 = "b7859fbc435aab71405cb98ac46942fa57cf469b"
SESSION = "e2e-session.py"


def _upgrade_steps(steps: list[dict[str, Any]]) -> list[int]:
    return [i for i, s in enumerate(steps) if str(s.get("name", "")).startswith("Upgrade (pass ")]


def _before_and_after(steps: list[dict[str, Any]], i: int) -> tuple[str, str]:
    """The run text of the steps before an upgrade pass (back to the previous
    pass) and after its assert (up to the next pass)."""

    passes = _upgrade_steps(steps)
    prev = max([p for p in passes if p < i], default=0)
    nxt = min([p for p in passes if p > i], default=len(steps))
    before = "\n".join(str(s.get("run", "")) for s in steps[prev + 1 : i])
    after = "\n".join(str(s.get("run", "")) for s in steps[i + 2 : nxt])
    return before, after


@pytest.mark.parametrize("job", ["install-sh-e2e", "install-ps1-e2e"])
def test_each_upgrade_pass_runs_under_an_open_session_that_answers_after_it(job: str) -> None:
    """The issue's first criterion: the line exits 0 while a session runs, and
    that session handles new requests after it. Each pass is its own step with
    its own assert, a session is started before it and asked after it."""

    steps = _jobs()[job]["steps"]
    passes = _upgrade_steps(steps)
    assert len(passes) == 2, [steps[i]["name"] for i in passes]
    for i in passes:
        assert steps[i + 1]["name"].startswith("Assert what the script promised"), steps[i + 1]["name"]
        before, after = _before_and_after(steps, i)
        assert f"{SESSION}\" start" in before or f"{SESSION}\" start" in before.replace("'", '"'), (job, steps[i]["name"])
        assert f'{SESSION}" ask' in after, (job, steps[i]["name"])
    if job == "install-sh-e2e":
        first, second = (steps[i] for i in passes)
        readme = _readme_one_liner().replace(RAW_URL, FILE_URL)
        assert first["run"].strip() == readme
        assert second["run"].strip() == f"AELIX_VERSION=v0.1.0 {_guide_knob_form().replace(RAW_URL, FILE_URL)}"
        for i in passes:
            assert steps[i + 1]["run"].strip() == 'sh "$GITHUB_WORKSPACE/.github/scripts/assert-install-sh.sh"'
            assert steps[i + 1]["env"]["E2E_ARM"] == steps[i]["name"][len("Upgrade (") : -1]
            assert steps[i]["working-directory"] == steps[i + 1]["working-directory"] == "${{ runner.temp }}"
        # The session of the install before #934 still ran during pass 7.
        assert steps[passes[0] + 1]["env"].get("E2E_EXPECT_LEGACY_HELD") == "1"
        assert steps[passes[1] + 1]["env"].get("E2E_EXPECT_TAG") == "v0.1.0"
    else:
        for i in passes:
            assert steps[i]["run"].strip() == "Get-Content -Raw install.ps1 | Invoke-Expression"
        # Windows: the switch waits for the session of the install before #934.
        assert steps[passes[0] + 1]["env"].get("E2E_EXPECT_PENDING") == "1"
        assert steps[passes[1]]["env"].get("AELIX_VERSION") == "v0.1.0"


@pytest.mark.parametrize("job", ["install-sh-e2e", "install-ps1-e2e"])
def test_the_upgrades_start_from_an_install_made_before_934(job: str) -> None:
    steps = _jobs()[job]["steps"]
    first = _upgrade_steps(steps)[0]
    legacy = [s for s in steps[:first] if "before #934" in str(s.get("name", ""))]
    assert len(legacy) == 1, [s.get("name") for s in steps[:first]]
    assert legacy[0]["env"]["PRE_934"] == PRE_934
    script = "install.sh" if job == "install-sh-e2e" else "install.ps1"
    assert f"https://raw.githubusercontent.com/handochan/aelix-ai/$PRE_934/{script}" in legacy[0]["run"].replace(
        "$env:PRE_934", "$PRE_934"
    )


@pytest.mark.parametrize("job", ["install-sh-e2e", "install-ps1-e2e"])
def test_a_closed_session_s_version_is_deleted_and_a_failure_keeps_the_installed_one(job: str) -> None:
    """The first criterion's second half (the version a session ran goes once it
    ends) and the second criterion (a failure at any step leaves the installed
    version running): both are steps of their own after the upgrade passes."""

    steps = _jobs()[job]["steps"]
    names = [str(s.get("name", "")) for s in steps]
    last = _upgrade_steps(steps)[-1]
    deleted = next(i for i, n in enumerate(names) if n.startswith("Upgrade while running: close it; the next install deletes"))
    failed = next(i for i, n in enumerate(names) if n.startswith("Upgrade: a failed install keeps"))
    assert last < deleted < failed
    assert f"{SESSION}\" stop" in steps[deleted]["run"]
    assert "AELIX_PYTHON" in steps[failed]["run"] and ">=3.9,<3.11" in steps[failed]["run"]


def test_the_windows_job_checks_the_session_runs_from_its_version_and_waits_for_the_waiter() -> None:
    """T5: a session started through the junction runs python.exe under its own
    version directory (uv's trampoline resolves the junction), so a switch does
    not move it. And the deferred switch is waited for, bounded, until the
    waiter says it is done."""

    steps = _jobs()["install-ps1-e2e"]["steps"]
    runs = "\n".join(str(s.get("run", "")) for s in steps)
    assert "$_.StartsWith($vroot + '\\', [StringComparison]::OrdinalIgnoreCase)" in runs
    assert "$_.StartsWith($toolLink + '\\', [StringComparison]::OrdinalIgnoreCase)" in runs
    waiter = next(s for s in steps if str(s.get("name", "")).startswith("Upgrade while running: close it; the waiter"))
    assert "' done$'" in waiter["run"] and "for ($i = 0; $i -lt 60; $i++)" in waiter["run"]


def test_the_macos_leg_holds_a_framework_python_session_through_an_upgrade() -> None:
    """Review F1: on macOS a framework-build Python re-spawns itself as Python.app, so
    a session's argv names no path under its version, and the version was deleted
    under it. The macOS leg holds such a session (Homebrew's Python, which uv takes
    before any managed interpreter is installed) through an install, asks it after,
    and checks its version stays until it has closed. The step fails when the
    session is not on a framework build, rather than passing without measuring."""

    steps = _steps()
    names = [str(s.get("name", "")) for s in steps]
    i = names.index("Upgrade while running on a framework-build Python (macOS)")
    step = steps[i]
    assert step["if"] == "runner.os == 'macOS'"
    assert not any("uv python install" in str(s.get("run", "")) for s in steps[:i]), "a managed interpreter first"
    run = step["run"]
    for verb in ("start", "ask", "stop"):
        assert f'{SESSION}" {verb}' in run, verb
    assert "*Python.app/Contents/MacOS/Python*) ;;" in run
    assert run.count(f"curl -fsSL {FILE_URL} | sh") == 2
    assert run.index(f'{SESSION}" ask') < run.index(f'{SESSION}" stop')
    assert 'test -d "$version_dir/aelix/lib"' in run and 'if [ -e "$version_dir" ]' in run


def _guide_block_after(marker: str) -> list[str]:
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index("```", text.index(marker))
    body = text[text.index("\n", start) + 1 : text.index("```", start + 3)]
    return [ln.strip() for ln in body.splitlines() if ln.strip()]


@pytest.mark.parametrize("job", ["install-sh-e2e", "install-ps1-e2e"])
def test_the_guides_uninstall_runs_on_the_links_and_uv_tool_uninstall_comes_last(job: str) -> None:
    """Review F7: the guide said CI ran its uninstall commands, but CI ran
    `uv tool uninstall aelix` first, which had already removed the link they were
    for. Now they run on the layout the passes left (asserted to be links first),
    and what `uv tool uninstall` does is printed by the job's last step."""

    steps = _jobs()[job]["steps"]
    legacy = next(s for s in steps if "before #934" in str(s.get("name", "")))
    run = legacy["run"]
    assert "uv tool uninstall" not in "\n".join(ln for ln in run.splitlines() if not ln.strip().startswith("#"))
    assert "uv tool uninstall aelix" in steps[-1]["run"]
    if job == "install-sh-e2e":
        lines = [ln.strip() for ln in run.splitlines()]
        guide = _guide_block_after("To remove it again")
        assert guide and all(ln in lines for ln in guide), guide
        assert run.index('test -L "$launcher" && test -L "$tool_link"') < run.index(guide[0])
        assert "command -v aelix" in run
    else:
        assert "[IO.FileAttributes]::ReparsePoint)) { Write-Host" in run
        assert run.index("ReparsePoint") < run.index('& cmd /c rmdir "$toolLink"')
        assert "if ($after -ne $before)" in run and "Get-Command aelix" in run


def test_an_ubuntu_pass_downgrades_to_the_old_release_with_uv_0_11_19() -> None:
    """#932: uv before 0.12 takes a pre-release only for a requirement that names one,
    and every other pass bootstraps the newest uv, where the old release resolves, so
    none of them could see the line stop on ``AELIX_VERSION=v0.1.0-beta.2`` with uv
    0.11.19. This pass installs uv 0.11.19 from Astral's installer for that version
    (install.sh's ``UV_VERSION`` takes the same installer since #464's fix round, but
    only when no uv is on PATH, and this job has one), with GITHUB_PATH unset so no
    later step runs it, and runs the guide's knob form with it first on PATH, after
    the passes left v0.1.0. Its TMPDIR has a space in it (verify round 2's N5), so
    with uv 0.11.19, which splits a ``--constraints`` path at a space, install.sh runs
    uv from the download directory with the file's name there (#932's fix round): the
    one pass that runs that path with a real uv."""

    steps = _steps()
    names = [str(s.get("name", "")) for s in steps]
    i = next(k for k, n in enumerate(names) if n.startswith("Downgrade with uv 0.11.19 (pass 9 - "))
    step, check = steps[i], steps[i + 1]
    failed = next(k for k, n in enumerate(names) if n.startswith("Upgrade: a failed install keeps"))
    assert failed < i < len(steps) - 1, "after the passes that leave v0.1.0, before the uninstall"
    for s in (step, check):
        assert s["if"] == "matrix.os == 'ubuntu-latest'", s["name"]
        assert s["working-directory"] == "${{ runner.temp }}", s["name"]
    lines = [ln.strip() for ln in step["run"].strip().splitlines()]
    assert lines == [
        'uv011="$RUNNER_TEMP/uv-0.11.19"',
        'curl -LsSf https://astral.sh/uv/0.11.19/install.sh | env -u GITHUB_PATH UV_INSTALL_DIR="$uv011" '
        "INSTALLER_NO_MODIFY_PATH=1 sh",
        "test \"$(\"$uv011/uv\" --version | cut -d ' ' -f 2)\" = 0.11.19",
        'mkdir -p "$RUNNER_TEMP/t mp"',
        f'PATH="$uv011:$PATH" TMPDIR="$RUNNER_TEMP/t mp" AELIX_VERSION={PINNED_OLD_TAG} '
        f"{_guide_knob_form().replace(RAW_URL, FILE_URL)}",
    ], lines
    assert check["name"].startswith("Assert what the script promised (pass 9 - ")
    assert check["run"].strip() == 'sh "$GITHUB_WORKSPACE/.github/scripts/assert-install-sh.sh"'
    assert check["env"]["E2E_EXPECT_TAG"] == PINNED_OLD_TAG
    assert check["env"]["E2E_ARM"] == "pass 9 - v0.1.0-beta.2 with uv 0.11.19"
    assert check["name"] == f"Assert what the script promised ({check['env']['E2E_ARM']})"


def test_the_ps1_custom_directory_pass_fails_with_the_lookup_before_462() -> None:
    """#462's Windows pass (Codex review Y6). The lookup before #462 prepended
    ``USERPROFILE\\.local\\bin`` and asked for uv on PATH, and pass 1's bootstrap left
    a uv.exe there, so the pass went green with that lookup restored. The step moves
    that file aside for the install and puts it back after, so the old lookup finds no
    uv (every other PATH entry holding uv.exe is off) and the step fails. Before
    the fix round the file stayed."""

    steps = _jobs()["install-ps1-e2e"]["steps"]
    step = next(s for s in steps if str(s.get("name", "")).startswith("Install with uv off PATH and UV_INSTALL_DIR"))
    lines = [ln.strip() for ln in step["run"].strip().splitlines()]
    assert "$defaultUv = Join-Path $env:USERPROFILE '.local\\bin\\uv.exe'" in lines, lines
    strip = next(k for k, ln in enumerate(lines) if ln.startswith("$env:Path = (@($env:Path -split ';'"))
    aside = lines.index("if ($moved) { Move-Item -LiteralPath $defaultUv -Destination $aside }")
    install = lines.index('& $shell -NoProfile -Command "Get-Content -Raw install.ps1 | Invoke-Expression"')
    back = lines.index("if ($moved) { Move-Item -LiteralPath $aside -Destination $defaultUv }")
    assert strip < aside < install < back, (strip, aside, install, back)
    assert lines[install + 1] == "$code = $LASTEXITCODE" and lines[install + 2] == lines[back], lines
