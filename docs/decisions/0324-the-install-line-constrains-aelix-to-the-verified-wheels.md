# 0324. The install line constrains aelix's own distributions to the verified wheels

Status: Accepted (2026-12-02, #932); amended 2026-12-02 (#932's fix round: from uv 0.5.6 on, from the download directory only where uv before 0.13.0 would split the file's path, the four names, the caller's `UV_CONSTRAINT`)
Date: 2026-12-02
Issue: [#932](https://github.com/handochan/aelix-ai/issues/932)
Relates: ADR-0241 and ADR-0265 (the install command's `--python`), ADR-0321 (the
carry, which reads the receipt's requirements), ADR-0322 (Step 5a, where every
install of the line builds).

## Context

uv before 0.12 resolves with the prerelease mode `if-necessary-or-explicit`: it takes a
pre-release only for a requirement that names one, or for a package with no final
release at all. uv 0.12.0 made `if-necessary` the default. The install line asks for
`aelix[tui]==<version>` only; `aelix==0.1.0b2` pins `aelix-agent-core==0.1.0b2`,
`aelix-ai==0.1.0b2` and `aelix-coding-agent==0.1.0b2` in its own metadata, which are
no requirement of the command. Since 0.1.0 was published every aelix name on PyPI has
a final release, so the old default no longer reaches the pre-release siblings.

Measured on `127b5ff1`'s install.sh in a scratch HOME (evidence:
`.omc/specs/installer-batch-2026-12-02/impl/932/`):

| uv | route | result |
| --- | --- | --- |
| 0.11.19 (macOS) | v0.1.1, then `AELIX_VERSION=v0.1.0-beta.2` | exit 1, `No solution found ... pre-releases weren't enabled`; `aelix 0.1.1 is still installed and unchanged` |
| 0.11.19 (macOS) | `AELIX_VERSION=v0.1.0-beta.2` into an empty HOME | exit 1, the same message; `Nothing was installed` |
| 0.11.19 (Linux docker, python:3.12-bookworm) | v0.1.0, then `AELIX_VERSION=v0.1.0-beta.2` | exit 1, the same message |
| 0.13.12 (macOS) | v0.1.1, an extension, beta.2, v0.1.1 | exit 0 each; the extension carried and bound each time |

## Decision

Step 5 writes one `<name>==<version>` line to `constraints.txt` in the download
directory for each of the release's four distributions, `aelix`, `aelix-agent-core`,
`aelix-ai` and `aelix-coding-agent`, when Step 4 verified a wheel of it at the
release's version (the version the line reads from the `aelix-<version>` wheel's
file name; `aelix_agent_core-0.1.0b2-py3-none-any.whl` gives
`aelix-agent-core==0.1.0b2`). Every `uv tool install` the line runs takes it as
`--constraints`: the plain install, the one with the carried extensions, each
add-back and the reinstall without what the carry's check took out (install.sh's
`install_aelix`, install.ps1's `Install-Aelix`, whose first install also makes the
launcher). release.yml's candidate smoke, which runs install.sh's command with the
candidate's wheels, makes the same file with install.sh's own `awk` program, at the
tag's version, and passes it the same way.

The fix round of 2026-12-02 (verify F1, Codex review Y1 to Y4) added four rules, each
the lead's call in the fix brief:

- **Only a uv from 0.5.6 on gets the flag.** `uv tool install --constraints` is in uv
  0.5.6 and later (`--help` of 0.5.5 has none, 0.5.6's has; the verify checked 14
  releases). The line reads `uv --version` once; with an older uv, or one whose
  version it cannot read, it runs the command it ran before #932 and logs one line
  saying a pre-release may not resolve with that uv and that `uv self update` gives
  a newer one. Before the fix round uv 0.5.5 stopped the line with `unexpected
  argument '--constraints' found`, where `127b5ff1`'s line installed v0.1.1, and the
  closing hint then blamed the interpreter.
- **uv runs from the download directory, with the file by its name, only where it
  cannot read the file's full path.** uv before 0.13.0 splits a `--constraints` value
  at spaces, as it splits `UV_CONSTRAINT`: uv 0.11.19 read `<dir with
  spaces>/constraints.txt` as three files and 0.12.23 split it, while 0.13.0 and
  0.13.12 read it whole (the verify's `p932/uv-split-direct.txt`), and a temp
  directory has a space wherever the profile does (`C:\Users\Jane Doe`). A
  `--with-requirements` or `--find-links` path with a space was read whole. So where
  the uv version the line read for the 0.5.6 gate is below 0.13.0 and the file's full
  path has a space, uv runs from the download directory and takes `constraints.txt`
  by its name; everywhere else it runs from the directory the line runs in, as before
  #932, and takes the file's full path. The fix round's first pass ran every install
  from the download directory; the verify's second round found two installs that
  broke (below), and narrowing it was the lead's call in the finish brief. From the
  download directory uv reads no project configuration: `uv tool` takes the user's
  and the system's only (uv's `crates/uv/src/lib.rs`, "For commands that operate at
  the user-level, ignore local configuration", 0.11.19 line 287, 0.13.12 line 326), and
  with a `uv.toml` and a `pyproject.toml` `[tool.uv]` planted in and above the working
  directory, `uv tool install --show-settings` named neither on 0.5.5, 0.5.6, 0.11.19
  and 0.13.12 while `uv pip compile` there read both. So nothing in the download
  directory or above it changes the install. install.sh runs uv in a subshell that
  keeps the `cd`, `IFS` and `set -f` to itself; install.ps1 uses `Push-Location`,
  since a native program starts in PowerShell's location (pwsh 7.6.5: `/bin/pwd`
  printed the pushed directory).
- **The caller's `UV_CONSTRAINT` goes on.** uv reads `UV_CONSTRAINT` only when no
  `--constraints` is given (0.5.6, 0.11.19 and 0.13.12, `--show-settings`), so the
  line's flag dropped the caller's. Each entry, split at spaces as uv splits it (uv
  0.11.19 and 0.13.12 both split a `UV_CONSTRAINT` path at its space, measured), now
  goes on as one more `--constraints`, as given, so uv reads a relative one against
  the line's directory as it reads `UV_CONSTRAINT`. Where uv runs from the download
  directory a relative one is made absolute against the line's directory first; a URL
  stays as it is.
- **The four names only.** A fifth wheel named like an extension constrained a carried
  extension of that name, and two versions of one name made the solve unsatisfiable;
  now neither adds a line, and a name with no wheel at the release's version is left
  to resolve as before #932.

Where uv runs from the download directory, the relative paths uv would read against
the line's directory are made full first, for that install only (the fix round's
call): an `AELIX_PYTHON` that names an interpreter by a relative path, a relative
`UV_PYTHON_INSTALL_DIR`, and, for install.ps1's first install that makes the launcher
(`-Legacy`), uv's tool directories, set to what `uv tool dir` and `uv tool dir --bin`
named from the line's directory (`uv tool dir --bin` prints a relative
`UV_TOOL_BIN_DIR` as it is; uv 0.11.19 and 0.13.12). Everywhere else none of them is
touched, as before #932.

What the first pass, which ran every install from the download directory, broke
(the verify's second round, uv 0.11.19, macOS, scratch HOME;
`.omc/specs/installer-batch-2026-12-02/verify-installer-r2/p932/`):

- `UV_CONSTRAINT=rel/team.txt` (`rich<99`) from a caller's directory with a space:
  the first pass made it `<caller dir>/rel/team.txt`, which uv split, `File not
  found`, exit 1 and nothing installed; the line before #932, which left
  `UV_CONSTRAINT` to uv in the caller's directory, installed with `rich<99` in the
  receipt (N1).
- `UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_INSTALL_DIR=pyd`: the first pass's uv
  put the interpreter in the download directory, the cleanup removed it, and the line
  said `done` and exited 0 with an `aelix` that then failed with `bad interpreter`;
  the line before #932 kept it in `<caller>/pyd`, where it ran (N2).

Choosing constraints over the other flags was the lead's call in the batch brief
(2026-12-02); the maintainer's word for the batch was "네 한묶음으로 모두 처리하세요"
(2026-12-02). Rejected:

- `--prerelease=allow`: it lets every third-party dependency take a pre-release too.
- `--prerelease-package`: uv 0.11.19 has no such option (`uv tool install --help`).
- `--with aelix-agent-core==V ...`: those are requirements in the receipt, which the
  carry (ADR-0321) reads and hands to the next install.

## Measured with the constraints

install.sh as #932 first wrote it, which ran every install from the line's
directory with the file's full path, as the final line does wherever uv does not run
from the download directory; scratch HOME,
`.omc/specs/installer-batch-2026-12-02/impl/932/live/`:

| uv | route | result |
| --- | --- | --- |
| 0.11.19 (macOS) | v0.1.1, `aelix-starter-ext` from a local git commit, beta.2, v0.1.1 | exit 0 each; `aelix --version` 0.1.0b2, then 0.1.1; the extension carried both ways and `every carried extension binds` on each |
| 0.13.12 (macOS) | the same | the same |
| 0.11.19 (macOS) | beta.2 into an empty HOME | exit 0, 0.1.0b2 |
| 0.11.19 (Linux docker) | v0.1.0, then beta.2 | exit 0, 0.1.0b2, the downgrade in 3 s after a 3 s uv bootstrap |

uv writes the constraints into `uv-receipt.toml` as requirements (`constraints = [{
name = "aelix-agent-core", specifier = "==0.1.0b2" }, ...]`), not as the file's path
(0.11.19 and 0.13.12), so the file goes with the download directory. The carry reads
only the receipt's `requirements`. Over such a receipt, `uv tool upgrade aelix` fails
as before (the deleted `--find-links` directory; ADR-0322's note on `uv tool upgrade`,
#464), and a
hand-typed `uv tool install --force 'aelix[tui]'` without `--constraints` installed
0.1.1 (uv 0.11.19): uv does not carry the constraints into a later install.

### Measured in the fix round

install.sh of the fix round's first pass, which ran every install from the download
directory with the file's name, scratch HOME and cwd, macOS unless named (evidence
`.omc/specs/installer-batch-2026-12-02/fix-installer-r1/932/`):

| uv | route | result |
| --- | --- | --- |
| 0.5.5 (release tarball) | v0.1.1, `AELIX_VERSION=v0.1.0-beta.2`, v0.1.1 | exit 0, 1, 0; each run says `uv 0.5.5 has no --constraints`; beta.2 stops with `No solution found`, as `127b5ff1`'s line did there (verify `B55`), with `aelix 0.1.1 is still installed and unchanged` and no interpreter hint |
| 0.5.6 | the same | exit 0 each; beta.2 installs as 0.1.0b2 |
| 0.11.19 | the same | exit 0 each; 0.1.0b2 |
| 0.13.12 | the same | exit 0 each; 0.1.0b2 |
| 0.11.19 (Linux docker, python:3.12-bookworm, `TMPDIR=/work/<tree> tmp dir`) | the same | the line before the fix round: exit 1 on the first, `File not found: /work/<tree>`; this tree: exit 0 each |
| 0.11.19, `UV_CONSTRAINT=pol/pin.txt` (relative, `pygments==2.18.0`) | v0.1.1 | exit 0; the environment has pygments 2.18.0, where the same install without it has 2.21.0 |
| none on PATH, `UV_VERSION=0.5.6` | v0.1.1 | exit 0; Astral's 0.5.6 installer put uv 0.5.6 in `~/.local/bin` |
| none on PATH, `UV_VERSION=0.4.30` | v0.1.1 | exit 0; Astral's 0.4.30 installer put uv 0.4.30 in `~/.cargo/bin`, where Step 2 now looks last (ADR-0241's note), and the run said it has no `--constraints` |

### Measured on the finished line

install.sh as this change leaves it, scratch HOME and cwd (evidence
`.omc/specs/installer-batch-2026-12-02/finish-installer/`). On macOS `mktemp -d`
ignores `TMPDIR`, so every macOS row ran with a download directory without a space,
from the caller's directory. The Linux docker rows (python:3.12-bookworm, `/bin/sh`
is dash) ran uv through a wrapper that recorded where it ran and its arguments, which
the third column quotes.

| uv | route | uv ran from, with | result |
| --- | --- | --- | --- |
| 0.5.5 (macOS) | v0.1.1, beta.2, v0.1.1 | (no flag) | exit 0, 1, 0; beta.2 stops with `No solution found`, as before #932 |
| 0.5.6, 0.11.19 and 0.13.12 (macOS) | v0.1.1, beta.2, v0.1.1 | (not recorded) | exit 0 each; beta.2 as 0.1.0b2 |
| 0.11.19 (macOS), `UV_CONSTRAINT=rel/team.txt` (`rich<99`) from a caller's directory with a space (N1) | v0.1.1 | (not recorded) | exit 0, `rich<99` in the receipt, `aelix --version` 0.1.1 after the line |
| 0.11.19 (macOS), `UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_INSTALL_DIR=pyd` (N2) | v0.1.1 | (not recorded) | exit 0, the environment's interpreter in `<cwd>/pyd`, `aelix --version` 0.1.1 after the line |
| 0.11.19 (docker, `TMPDIR='/work/t mp'`; Codex's Y1) | v0.1.1, then beta.2 | (not recorded) | exit 0 each; 0.1.1, then 0.1.0b2 |
| 0.11.19 (docker, the same `TMPDIR`), `UV_PYTHON_INSTALL_DIR=pyd` as in N2 | v0.1.1 | the download directory, `constraints.txt` | exit 0, the interpreter in `<cwd>/pyd`, `aelix --version` 0.1.1 |
| 0.11.19 (docker, the same `TMPDIR`), `UV_CONSTRAINT=rel/team.txt` from `/work/n1c` | v0.1.1 | the download directory, `constraints.txt` and `/work/n1c/rel/team.txt` | exit 0, `rich<99` in the receipt |
| the same from `/work/lim/caller dir` | v0.1.1 | the download directory, `constraints.txt` and `/work/lim/caller dir/rel/team.txt` | exit 1, `File not found: /work/lim/caller`, nothing installed; `127b5ff1`'s line from there: exit 0, `rich<99` in the receipt |
| 0.11.19 (docker, `TMPDIR=/tmp`), the same from `/work/n1/caller dir` | v0.1.1 | the caller's directory, the full path and `rel/team.txt` | exit 0, `rich<99` in the receipt |
| 0.13.12 (docker, `TMPDIR='/work/t mp'`) | v0.1.1, then beta.2 | the caller's directory, the full path with its space | exit 0 each; 0.1.1, then 0.1.0b2 |

## Tests

`tests/packaging_gate/test_install_constraints.py`, under sh and under pwsh's three
modes, with a stub uv that records each argument, where it ran and the
`UV_PYTHON_INSTALL_DIR` it got:

- every install of a first install and of a carry with its add-back takes
  `--constraints <download directory>/constraints.txt` and runs from the caller's
  directory, where the stub uv reads the file;
- a uv that prints 0.5.5, 0.4.30 or no version gets no flag and the line says so, and
  one that prints 0.5.6, 0.13.12 or 1.0.0 gets it;
- with a download directory that has a space, uv 0.11.19 and 0.12.23 run from it
  and get `constraints.txt`, while 0.13.0, 0.13.12 and 1.0.0 run from the caller's
  directory and get the full path, space and all, as one argument; with no space,
  0.11.19 and 0.5.6 run from the caller's directory;
- the caller's `UV_CONSTRAINT` entries go on, from a caller's directory with a space:
  as given where uv runs from there, made absolute and one argument where it runs
  from the download directory;
- a relative `AELIX_PYTHON` and a relative `UV_PYTHON_INSTALL_DIR` are made absolute
  only where uv runs from the download directory, and an absolute
  `UV_PYTHON_INSTALL_DIR` is left as it is;
- install.ps1's launcher install gets uv's bin directory as a full path where uv runs
  from the download directory, and the caller's own elsewhere;
- both installers make the same lines from a manifest with a missing name, a second
  version of one and two wheels named like extensions.

`test_install_carry.py`'s rows expect the flag on every call.
`tests/test_release_candidate_smoke.py` holds the smoke to install.sh's command and
`awk` program. On `127b5ff1` all of them fail (no call has the flag). The fix round's
rows fail on the line before the fix round, and the rows of its second pass (the
caller's-directory rows, 0.13.0 and later with a space, `UV_PYTHON_INSTALL_DIR` made
absolute) fail on its first pass, each as its docstring says; the download-directory
rows pass there, since that pass ran every install from it, and the mutants of the
conditions (the 0.13.0 threshold, the space test, the choice of directory) fail them.
`ci.yml`'s `install.sh e2e` job on ubuntu downgrades from v0.1.0 to v0.1.0-beta.2 with
uv 0.11.19 first on PATH (pass 9), with a `TMPDIR` that has a space, so that pass runs
uv from the download directory with a real uv; every other pass bootstraps the newest
uv. uv 0.11.19 comes from Astral's installer for that version, as `UV_VERSION` now
takes it too, but only when no uv is on PATH, and that job has one.

## Known limits

- **`curl … | sh` cannot report a download that failed before any byte.** `sh` then
  reads an empty script and exits 0, and so does `sh -c "$(curl …)"` (a producer that
  exits 22, piped into macOS `sh`, bash 3.2 and dash: 0 each; under bash's `set -o
  pipefail`: 22). The guide tells anyone who runs the line in a script to download
  it first and then run it, or to use `set -o pipefail` where the shell has it.
- **`uv tool upgrade` after someone makes the deleted `--find-links` directory
  again** rebuilds the running environment in place (ADR-0322's note on `uv tool
  upgrade`), and by reading uv 0.11.19's `upgrade.rs` (Codex review) it replays the
  constraints this ADR puts in the receipt. CI's upgrade assertions make that
  directory again, so they check that state, not the one the guide describes.
- **Where uv runs from the download directory** (a uv before 0.13.0 and a download
  directory with a space):
  - a relative `UV_CONSTRAINT` entry under a caller's directory with a space is made
    absolute, reaches uv as one argument, and uv splits it at the space: in Linux
    docker with uv 0.11.19 and `TMPDIR='/work/t mp'`, `UV_CONSTRAINT=rel/team.txt`
    from `/work/lim/caller dir` stopped with `File not found: /work/lim/caller`,
    exit 1 and nothing installed, where `127b5ff1`'s line installed with `rich<99` in
    the receipt (the table above). A caller's directory, or a `TMPDIR`, without a
    space, or uv 0.13.0 or later, avoids it.
  - other relative `UV_*` paths the line does not make full (`UV_CACHE_DIR`,
    `UV_CONFIG_FILE` and the like) are read by uv against its working directory
    there, the download directory, which the line removes when it ends. Not
    measured: give them as full paths.
- **A uv before 0.5.6 cannot install a pre-release of aelix**, as before #932; the
  line says so and names `uv self update`.

## Not measured

- install.ps1 with a uv before 0.12, or before 0.5.6: Windows is not available
  locally, and the `install.ps1 e2e` job bootstraps the newest uv only. Its rows run
  under pwsh on macOS with a stub uv.
- Windows PowerShell 5.1's `Push-Location` before a native call, and a temp directory
  under a profile with a space on Windows; the Linux docker row stands for the latter.
  install.ps1's choice of where uv runs is held by the pwsh rows on macOS only.
- uv versions between 0.5.6 and 0.11.19, and between 0.11.19 and 0.13.12 other than
  0.12.23 and 0.13.0, which were run for the split alone.
- release.yml's smoke: it runs only on a tag.
