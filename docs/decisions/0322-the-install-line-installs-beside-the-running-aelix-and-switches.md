# 0322. The install line installs beside the running aelix and switches

Status: Accepted (2026-11-30, #934). Amended 2026-12-02 (#939): D2's switch stops, with
the installed aelix as it was, when a directory or a link to one is in the launcher's
place (the note of 2026-12-02, #939). Note 2026-12-02 (#464): what `uv tool upgrade aelix`
does to this layout, measured.
Date: 2026-11-30
Issue: [#934](https://github.com/handochan/aelix-ai/issues/934)
Amends: ADR-0321 (D1: the carried extensions are read from the current environment
and installed, checked and verified in the new one).

## Context

A Windows user on beta.2 re-ran the documented install line and got
`failed to remove directory ...\uv\tools\aelix\Scripts: ... (os error 5)`. The lead
reproduced it on windows-latest with Windows PowerShell 5.1 and uv 0.13.10, beta.2
to the install.ps1 of `b7859fbc` (#934's table): with nothing running the line
installs 0.1.1; with a beta.2 TUI open in another console it stops on `...\aelix\Lib`
with os error 5 (once and twice in a row); with only `Scripts\python.exe` running,
on `Scripts` with os error 5; with another shell's working directory in `Scripts`,
with os error 32 ([run 46423513490](https://github.com/handochan/aelix-ai/actions/runs/46423513490),
[run 46424412861](https://github.com/handochan/aelix-ai/actions/runs/46424412861)).
Every failure had already deleted `Lib\site-packages`, so the old aelix did not
start either (`ModuleNotFoundError: No module named 'aelix_coding_agent'`), and the
installer's last sentence pointed at the interpreter range and
`UV_PYTHON_DOWNLOADS`, which had nothing to do with it.

The cause is uv's own: from 0.11.0, `uv tool install --force` never reuses the tool
environment; it deletes it entry by entry and does not roll back (uv 0.13.10
[`install.rs` L515-531](https://github.com/astral-sh/uv/blob/0.13.10/crates/uv-tool-commands/src/install.rs#L515-L531),
[`lib.rs` L327-344](https://github.com/astral-sh/uv/blob/0.13.10/crates/uv-tool/src/lib.rs#L327-L344),
[`remove_virtualenv`](https://github.com/astral-sh/uv/blob/0.13.10/crates/uv-fs/src/lib.rs#L1057-L1092)).
On POSIX the deletion succeeds and replaces the files a running session imports from
(from the source, not measured).

The maintainer's direction, 2026-11-30, after a first proposal to refuse while aelix
runs:

> 그런데 사용중인 aelix 모두 닫고 실행은 사용자에게 아주 불편함을 제공합니다. 클로드코드 codex, pi 등 다른 에이전트 하네스들은 전혀 그런 사용자경험을 제공하지 않습니다. 실행중이어도 업그레이드가 가능하고 물론 실행중인 세션들은 종료 후 재시작해야 적용되지만. 그래서 우선 제안한 방법은 굉장히 좋지 못합니다. 더 나은 방법을 제시하세요

and, after the side-by-side and junction proposal (2026-11-30): "네 진행하세요."

So the line must succeed while aelix sessions run, and an open session keeps its
version until it is restarted. The design below is the lead's call (a design
contract kept outside the repository), built on the lead's measurements; the
implementation lane changed it where its own measurements disagreed, and review
round 1 (a verifier and a Codex cross-review of the lane's first head) where its
findings did; both are marked.

## Decision

### D1. Every install builds a new version directory

The versions live in `%LOCALAPPDATA%\aelix\versions` (Windows) and
`${XDG_DATA_HOME:-$HOME/.local/share}/aelix/versions` (POSIX); no new environment
variable. Each install creates `<versions>/<version>`, or `<version>.<k>` with the
first `k` that is free, and runs `uv tool install --force` with `UV_TOOL_DIR` and
`UV_TOOL_BIN_DIR` pointing into it (and its `bin` on `PATH` for that call only). The
environment is `<versions>/<name>/aelix`. Nothing outside that directory changes
until D2.

### D2. The switch, only after the new environment works

The new environment's own `aelix --version` must exit 0 and print, on stdout, the
version the verified `SHA256SUMS` named; otherwise the install stops before the
switch. (Review round 1, C7: a build that printed the version and exited 7, or
printed it on stderr only, was taken; `test_a_build_whose_version_check_fails_is_not_switched_to`.)
It also stops there when the install lock no longer names it (D5).

- **Windows.** The launcher `aelix.exe` in uv's tool bin is a uv trampoline and is
  never written once it exists: a running one cannot be deleted or renamed
  (WinError 32 on both,
  [run 46427883479](https://github.com/handochan/aelix-ai/actions/runs/46427883479/job/141879500400)).
  It starts `<uv tool dir>\aelix\Scripts\python.exe`, so that path becomes a
  junction to the version that runs, and the switch is: a junction made beside it
  (`mklink /J`), the old junction removed with a non-recursive directory delete (the
  reparse point only), the new one renamed into place. If the rename fails, the old
  junction (or the moved pre-#934 directory, D3) is put back (code; no failure was
  provoked on Windows). The lead measured the switch at 12 ms
  ([run 46429387318](https://github.com/handochan/aelix-ai/actions/runs/46429387318/job/141884766198)).
  The trampoline canonicalizes its python path at each start (uv 0.13.10
  [`bounce.rs` L119-131](https://github.com/astral-sh/uv/blob/0.13.10/crates/uv-trampoline/src/bounce.rs#L119-L131)),
  so a session's `python.exe` runs from its version's real directory: in the same
  run, sessions of 0.1.1 and 0.1.0 ran at once from one unchanged launcher, and a
  0.1.1 TUI kept handling Esc and `/help` after the switch. A first install (no
  launcher yet) builds the version, then runs uv's own install once with its
  default directories to make the launcher, and moves that directory out at once
  (D3, nothing runs from it; CI pass 1 of both Windows legs, run 46445947643).
- **POSIX.** The launcher in uv's tool bin becomes a symlink straight to
  `<versions>/<name>/aelix/bin/aelix`, replaced with `ln -s` to a temporary name and
  `mv -f` over it (rename(2)). That script's shebang names its own version's python
  (measured on macOS: `#!.../versions/0.1.1/aelix/bin/python`), so a session runs
  from the real path of its version. uv's tool path becomes a symlink to the same
  environment, with `ln -sfn` (the lane's change: `mv` onto a symlink to a
  directory moves into that directory, measured with macOS's mv, M10). Nothing runs
  through it: Python does not resolve a venv path through a symlink, and a session
  started through one imports from whatever it points at later (M7, measured).
- A directory in the launcher's place stops the line before the switch (#939; the
  note of 2026-12-02 below).

### D3. The first move from the layout before #934

uv's tool path is then a real directory. Processes run from a directory when their
executable is under it (Windows: `Win32_Process.ExecutablePath`, `Get-Process` as a
fallback, matched case-insensitively under the path as written and with each
junction or symbolic link on its way resolved, as uv's trampoline resolves them in a
session's path (M4); review round 3, S3, read from the code and modelled with
symlinks under pwsh on macOS, not run on Windows: with `%LOCALAPPDATA%` reached
through a junction, a session was not seen and the GC would delete what it could of
its version; `test_a_session_under_a_linked_local_app_data_holds_its_version`,
`test_get_holders_finds_a_session_and_never_throws_on_a_reparse_point`) or their
command line names a path under it or under its physical path
(`test_a_session_named_by_the_physical_path_holds_the_directory`; POSIX:
`ps -A -ww -o pid= -o args=`; on Linux without `ps`, `/proc/<pid>/cmdline`,
which `test_holders_reads_proc_where_there_is_no_ps` runs with a `ps` that fails, on
Linux only). A Python session's argv holds its interpreter path, except on macOS
with a framework-build Python (Homebrew's and Apple's Command Line Tools', measured
in M14; python.org's is the same build, read from CPython's source, not run): it
re-spawns itself as `.../Python.app/Contents/MacOS/Python`, so its argv
names that and the launcher, and no path under the version (review round 1, F1:
such a session's version was deleted under it). On macOS the listing is therefore
`ps -A -ww -E ...`, which adds the initial environment of each of this user's
processes, where the framework's stub left `__PYVENV_LAUNCHER__=<the version's
bin/python>` (M14). When no listing can be made, every directory counts as in use
(`test_old_versions_stay_when_the_processes_cannot_be_listed`,
`test_a_pre_934_directory_whose_processes_cannot_be_listed_is_not_moved`).

- Nothing runs from it: it is renamed to `<parent of uv's tool dir>/.aelix-legacy-<stamp>`
  (same volume, and outside uv's tool directory, where `uv tool list` warns
  "Ignoring tool directory ... with an invalid package name", lead's run
  46429387318), the junction or symlink is made, and the old directory is deleted.
- Something runs from it, Windows: the new version is built and left beside it;
  `<versions>\.pending` names it, and a hidden `powershell` runs
  `<versions>\.waiter.ps1` (written there; the installer's temporary directory is
  deleted), which checks every 2 s (every 15 s after ten minutes) whether anything
  still runs from the old directory, takes the lock only once nothing does (review
  round 2, mutant P19;
  `test_the_waiter_takes_the_lock_only_once_nothing_runs_from_the_old_directory`),
  and makes the no-holder move. A move that fails (a process holds a file in
  the directory without running from it, such as a shell whose working directory
  is there) is tried again after 2, 4, ... up to 60 s, with the lock let go in
  between and one log line per step (review round 1, N4: it retried about every
  5 s, holding the lock most of the time;
  `test_the_waiter_backs_off_when_the_old_directory_cannot_be_moved`, run under
  pwsh on macOS). Until then `aelix` still starts the old
  version, in new windows too, and the installer says so. A later run of the line
  completes a switch whose waiter is gone (a restart): it builds again and finds the
  directory free (code; no restart was measured).
- Something runs from it, POSIX: the launcher switches at once (it names the new
  version's real path) and the old directory stays until an install after its
  sessions end.

### D4. Deleting old versions

Under the lock, and only after a successful switch (or, on Windows, after the
pending version is written), every version directory other than the one just
installed, and every moved-aside pre-#934 directory, is deleted when nothing runs
from it and neither the launcher nor uv's tool path leads into it. That also takes
away what a stopped install left half built. One in use stays for a later install.
No rollback copy is kept (lead's call).

- Before the build, nothing is deleted any more (review round 1, lead's call): the
  implementation also deleted there, which went against D1 (Codex C1) and, with the
  current version misread, deleted the running one (C5);
  `test_nothing_outside_the_new_directory_changes_before_the_switch`.
- "Leads into" compares physical paths, whatever the receipt says or however the
  path was spelled (lead's call, after C5: a trailing slash on `XDG_DATA_HOME`, an
  environment with no `uv-receipt.toml`, or uv's tool and bin directories moved with
  the versions shared made the running version look old, and a failed build then
  left the launcher leading nowhere;
  `test_a_failed_install_keeps_the_version_the_links_lead_to`). POSIX resolves with
  `cd -P` and `pwd -P` and uses the versions directory in that form; Windows compares
  `GetFullPath` forms with no trailing separator, case-insensitively
  (`test_install_ps1_deletes_no_directory_its_tool_path_may_lead_into`). A directory
  that cannot be resolved counts as led into
  (`test_a_version_directory_that_cannot_be_resolved_is_kept`).
- The install's own cleanup, after it stops before the switch, follows the same
  rule once this run has begun its own switch (a flag set just before the
  launcher's rename or the junction's move): a signal between the launcher's rename
  and the script's note of it no longer deletes the version just switched to (C6;
  `test_a_signal_just_after_the_switch_keeps_the_version_switched_to`, and on
  Windows `test_a_stop_after_the_junction_moved_keeps_the_version_it_leads_to`).
  Before that point it removes what it built even where the links already lead
  (review round 2, F2: links left dangling into the directory a pinned install then
  built kept a build its version check rejected, and `aelix` ran it;
  `test_a_build_rejected_behind_dangling_links_is_removed`).
  When uv's tool path cannot follow the launcher (its directory read-only, or a
  file), the line says so and the version the tool path still leads to is kept (C4;
  `test_a_tool_path_that_cannot_follow_keeps_the_version_it_leads_to`,
  `test_a_tool_directory_that_is_a_file_does_not_stop_the_line_after_the_switch`).

### D5. One install at a time

`mkdir <versions>/.lock` with the installer's pid inside, taken before the installer
reads which version is current (review round 1, X1: read before it, a version that
another install switched to while this one waited looked old;
`test_the_current_version_is_read_under_the_lock`). A lock whose pid is alive stops
the install with a message naming the pid and the lock. A lock whose pid is gone is
taken over: only while it still names that pid
(`test_a_lock_whose_owner_changed_while_it_was_read_is_not_moved` and its
install.ps1 twin), and when what was moved aside names
a live process after all, it is put back and the install stops (C12;
`test_a_stale_lock_another_install_took_first_is_given_back` and its install.ps1
twin). A versions directory where no lock can be made stops the install instead of
looping (C11; `test_a_versions_directory_that_takes_no_lock_stops_the_line`), and so
do one this user cannot enter
(`test_a_versions_directory_this_user_cannot_enter_stops_with_a_message`) and a
stale lock that cannot be moved aside, after three tries
(`test_a_stale_lock_that_cannot_be_moved_stops_the_line`; review round 2, mutants
S4, S22 and P12). The new
version's name is taken with `mkdir` (`New-Item`), so two installs never build in
one directory. The switch and each deletion first check that the lock still names
this install; one whose lock was taken over stops before the switch, or deletes
nothing after it (`test_an_install_whose_lock_was_taken_over_does_not_switch`,
`test_an_install_whose_lock_was_taken_over_after_its_switch_deletes_nothing`). The
Windows waiter takes the same lock. `test_install_versions.py` runs a live and a
dead lock on both installers.

### D6. Extensions (amends ADR-0321 D1)

An environment with no `uv-receipt.toml` (#934's failure left some half deleted)
is not read as the current install: nothing is collected from it and no version is
named for it, and an install that stops leaves it where it is (review round 2,
mutants S14 and P24; `test_an_environment_without_a_receipt_is_not_read_as_the_install`).
An install that switches deletes it as any other old directory, when nothing runs
from it (review round 3, S4: the verifier's run of Codex's probe harness on install.sh). `collect`
still runs on the current environment's own python, unchanged; every
install of the carry (the carried set, aelix alone, the add-back one at a time, the
kept set) goes into the new version directory; `check`, `extension verify` and
`extension restore --help` run on the new environment. A command printed for an
extension left out names uv's tool path when it leads to the current environment
(after the switch it leads to the new one;
`test_a_command_for_one_left_out_names_uv_s_tool_path`). A failure at any point removes the new
directory and stops with "aelix <old> is still installed and unchanged" (or "Nothing
was installed").

### D7. Messages

After a switch with sessions of the old version open, one line says how many keep
running it until restarted. POSIX counts each process once, whether it names the
version under the path as uv wrote it or under its physical path (review round 2,
F3: with a symlink in uv's tool path, such as macOS's `/tmp`, the line was lost for
a session of an install made before #934;
`test_the_sessions_of_an_install_before_934_are_counted_under_either_spelling`). uv's
tool path as written counts only where it is that real directory: a session started
through this layout's symlink is not one the GC keeps (Known limits), so it is not
counted as keeping its version (review round 3, S1;
`test_a_session_started_through_the_tool_link_is_not_counted_as_keeping_its_version`). On
Windows the count is the scan that decides whether the old directory is in use. The interpreter sentence follows a failed `uv tool
install` only when `uv python find <request>` finds no interpreter inside the
request (it used to follow every failure, os error 5 included).

### D8. What stays

Steps 0-4 (knobs, uv bootstrap, release resolution, the `SHA256SUMS` gate, the
version pin, the interpreter request), `--force` (now always on a directory of its
own, and what lets the add-back install into it again) and Step 6's `PATH`
handling.

## Measurements

- M1-M6 and M8-M9 are the lead's (design contract, runs above, uv 0.13.10 source):
  a version built with `UV_TOOL_DIR=<versions>/<v>` works on its own (7,619 files,
  116,112,049 B, 6,657 of them hardlinks into the uv cache on the same volume, run
  46429387318); beta.2, 0.1.0 and 0.1.1 declare one entry point,
  `aelix = "aelix_coding_agent.cli.entry:main_sync"`.
- **M7** (lane, macOS 26.6.2, CPython 3.12.13 venvs made by uv): a session started
  as `L/bin/python` with `L -> A`, `L` retargeted to `B` with `os.replace` one
  second later, then `import probe_mod` two seconds after that: `sys.prefix` was
  `L` and the module came from `B`. Started as `A/bin/python`, it stayed on `A`
  (the lane's probe; the verifier reproduced it in review round 1).
- **M10** (lane, macOS): `mv -f L.tmp L` with `L` a symlink to a directory moved
  `L.tmp` into that directory (same file).
- **M11** (lane): `uv tool list` lists no tool whose directory is a symlink or a
  junction: "No tools installed" with uv 0.11.19 and 0.13.10 on macOS (the lane's
  live runs in a scratch HOME) and with 0.13.10 on Windows (the lead's run
  46429387318, after its junction, and the measurement job of run 46483062132).
  The post-conditions read the receipt of the environment the launcher runs
  instead.
- **M12** (lane; review round 1): `uv tool uninstall aelix` over this layout. uv
  0.13.10 on macOS (local) removed uv's tool path (the link) and
  `<versions>/<v>/bin/aelix`, the entry point the version's receipt names, which
  sits beside its environment; it left the launcher and the environment
  `<versions>/<v>/aelix`, whose `bin/aelix` the launcher leads to. Each e2e job's
  last step runs it on ubuntu-latest, macos-latest and windows-latest and prints
  uv's "Uninstalled 1 executable: aelix", that uv's tool path is gone and the
  launcher is not, and what the launcher does then (runs 46483062132 and
  46515923138): on ubuntu and
  macOS, still a symlink into the version's environment, it printed the version
  (exit 0); on Windows `aelix.exe --version` exited 1 with "uv trampoline failed to
  canonicalize script path", the junction it starts through being gone. uv 0.11.19 on macOS emptied the version's
  environment through the symlink and left the launcher pointing at it. So `uv tool uninstall aelix` does not uninstall an install-line aelix; the guide
  gives the commands that do.
- **M13** (lane): `uv tool upgrade aelix` finds aelix through the link: it exits 1 on
  the installer's deleted `--find-links` directory as before (uv 0.11.19 and 0.13.10,
  macOS), and with that directory made again it says "Nothing to upgrade" and keeps
  the carried extension (CI pass 2 on all four legs, runs 46437557341 and
  46445947643).
- **M14** (review round 1, F1; macOS 26.6.2, Apple's Command Line Tools Python 3.9,
  a framework build): a venv's script started through a symlink, as the launcher
  starts aelix, ran as `.../Python.app/Contents/MacOS/Python ./bin/aelix`; its
  `os.environ` had no `__PYVENV_LAUNCHER__`, and `ps -E` showed
  `__PYVENV_LAUNCHER__=<venv>/bin/python3` with `/tmp` resolved to `/private/tmp`
  (hence the match under the physical path, D3). On that machine, re-measured in
  review round 2 (1,018 processes; five runs each, three of `lsof`),
  `ps -A -ww -o pid= -o args=` took 0.03 s, with `-E` 0.05-0.06 s for 928,894 bytes,
  and `lsof -n -F pn` over every process 0.36-0.48 s; `lsof -p` of that session
  listed no file under the venv: a session that maps no compiled module from its
  version is invisible to `lsof`. So `ps -E`. `test_holders_sees_a_real_framework_python_session` repeats this on a
  Mac that has a framework build, `test_a_framework_python_session_holds_its_version`
  holds a version with a stub `ps` on every POSIX leg, and CI's macOS leg holds an
  aelix RPC session on Homebrew's Python 3.14 through an install: its argv was
  `/opt/homebrew/Cellar/python@3.14/3.14.10/.../Python.app/Contents/MacOS/Python
  /Users/runner/.local/bin/aelix --mode rpc`,
  the install said "1 open aelix process(es) keep running 0.1.1", the session
  answered three more requests, its version stayed, and the install after it closed
  deleted it ([run 46515923138](https://github.com/handochan/aelix-ai/actions/runs/46515923138/job/142191352397), on the installers after review round 2;
  the same in runs 46483062132 and 46473868670).
- **M15** (review round 1, F2; uv 0.13.10): a hand-typed `uv tool install --force
  --with pip aelix`, the command aelix's extension hints print, over this layout.
  macOS (the verifier, local): uv replaced the tool-path symlink with a new real
  directory and pointed the launcher at it; the version directory kept everything
  but its own `bin/aelix`. Windows (pwsh, the measurement job of
  [run 46483062132](https://github.com/handochan/aelix-ai/actions/runs/46483062132/job/142075259849),
  the same in run 46473868670): with no session open it exited 0, the junction became a real directory,
  `aelix.exe` kept its bytes (uv rewrote it, same SHA-256) and `aelix --version`
  printed 0.1.1; with an RPC session open it exited 2 ("Failed to install
  entrypoint": the running `aelix.exe`), left a real directory `uv tool list` calls
  malformed, kept the session's version intact, and `aelix --version` still printed
  0.1.1 while the session kept answering. In each case the next run of the install
  line read it as an install made before #934, moved it out and switched back to a
  version directory (exit 0). So the hint does not break an install; the product
  hints are unchanged.
- **The e2e jobs**, on a probe branch holding this change's installers, scripts and
  jobs: [run 46515923138](https://github.com/handochan/aelix-ai/actions/runs/46515923138) on the installers after review round 2 (its
  four jobs green; review round 3 then changed install.sh's count and install.ps1's
  `Get-Holders`, which this change's own CI runs through the same jobs), and before it, all green, run 46483062132 on the installers
  after review round 1 (with the measurement job of M15) and run 46473868670 on that
  round's first fix, run 46445947643 on the lane's first final installers and run
  46437557341 before its last two installer fixes (the Windows switch's put-back,
  the `/proc` fallback); uv 0.13.10 bootstrapped by each job. An install made by the
  `b7859fbc` line (v0.1.0) with an RPC session of it open, then the line (the numbers
  are run 46515923138's):
  - Windows ([powershell](https://github.com/handochan/aelix-ai/actions/runs/46515923138/job/142191352221),
    [pwsh](https://github.com/handochan/aelix-ai/actions/runs/46515923138/job/142191352157)):
    exit 0, `aelix --version` still 0.1.0 and `.pending` names 0.1.1; the session
    answered three more requests; closed, the waiter moved the old directory out
    and switched 0.74-2.36 s after the session was closed under Windows PowerShell
    5.1 and 0.28-1.62 s under pwsh (bounds from the closing step's own timestamps,
    the waiter log's one-second stamps and the millisecond stamp in the moved
    directory's name); its log says `done`, the old directory deleted, 3 and 4 s
    after its `switched` line (one-second stamps). A session of 0.1.1 then kept answering
    while the line switched the junction to 0.1.0; its `python.exe` was
    `...\aelix\versions\0.1.1\aelix\Scripts\python.exe` (T5) and that directory was
    kept, and deleted by the install after it closed. A failed install
    (`AELIX_PYTHON='>=3.9,<3.11'`, exit 1) left `aelix --version` and one version
    directory as they were.
  - ubuntu-latest and macos-latest
    ([ubuntu](https://github.com/handochan/aelix-ai/actions/runs/46515923138/job/142191352008),
    [macOS](https://github.com/handochan/aelix-ai/actions/runs/46515923138/job/142191352397)):
    exit 0, `aelix --version` 0.1.1 at once, the v0.1.0 session answered from the
    old directory, which the next install deleted; the same steady-state, deletion
    and failure checks as on Windows.
  - Since review round 1 the guide's uninstall commands run on the layout the
    passes left, links included, before the install made before #934: on Windows
    `cmd /c rmdir` on the junction left the 7,532 entries of the versions
    directory as they were (both shells), and afterwards no `aelix` was found on
    `PATH` (all four jobs, runs 46473868670, 46483062132 and 46515923138).
  - The first probe run, [46436661083](https://github.com/handochan/aelix-ai/actions/runs/46436661083),
    failed only the Windows check that ran while the waiter was still deleting the
    old directory; the waiter now logs `done` and the step waits for it.
- Locally (macOS, scratch HOME, uv 0.11.19 and 0.13.10): the same sequence against
  the published releases (the lane's live runs; the verifier repeated it with uv
  0.13.10 and managed CPython 3.14 in review round 1).

## Known limits

- The Windows half depends on uv's trampoline canonicalizing its python path (M4);
  uv's source carries a TODO that may revert it for scripts. The e2e job's session
  check (T5) fails the day it does.
- The Windows launcher is made once. A later release that adds an entry point gets
  no launcher for it until an install with no launcher; every release so far has
  one (M9), so `aelix_coding_agent.cli.entry:main_sync` is now a compatibility
  contract.
- A uv tool directory that cannot hold a junction (a network share, a roaming
  redirection) was not measured: `mklink /J` would fail, the install stops before
  anything changes (or puts the moved directory back) and says so.
- The Windows first move waits for the sessions of the old layout; a restart before
  they close leaves the switch to the next run of the line.
- `uv tool uninstall aelix` does not remove an install-line aelix (M12), and uv
  0.11.19's empties the running version. `uv tool upgrade aelix` exits 1 (M13). A
  hand-typed `uv tool install --force aelix` puts back the layout before #934, a
  real directory at uv's tool path, and on Windows with a session open fails half
  way with the launcher in use; aelix still starts, and the next run of the install
  line moves it back (M15).
- Disk: one more version per old version a session still runs (M6's numbers).
- Sessions of two versions share `~/.aelix` (settings, sessions), as sessions of one
  version already did.
- POSIX: a session started through uv's tool path (`$(uv tool dir)/aelix/bin/aelix`)
  rather than the launcher imports through the symlink (M7) and is not seen as
  running from its version, which a later install may delete, nor counted (D7). A process whose argv
  no longer names its interpreter is not seen either, unless it is a macOS
  framework-build Python (D3, M14).
- Not seen as running either (review round 1, C8; read, not run): a session that
  names its version through a symlinked alias of the versions directory other than
  its physical path and the one this install uses; a process started between the
  scan and the deletion; another user's session of a shared install, on Linux with
  `/proc` mounted `hidepid=2`, and on macOS, where `ps -E` shows only this user's
  environments.
- Windows resolves the junctions and symbolic links on a version's path to match a
  session (D3) with `Get-Item`'s `Target`, run with symlinks under pwsh 7 on macOS;
  Windows PowerShell 5.1's, which the waiter uses, and a junction in `%LOCALAPPDATA%`
  or in uv's tool directory's path were not run on Windows. A reparse point on the
  way that is neither (no target, such as a cloud-files placeholder) leaves only the
  path as written (the review of round 3's fix, F1: `Get-Holders` threw there, so
  every version counted as held and the waiter never switched;
  `test_get_holders_finds_a_session_and_never_throws_on_a_reparse_point`, stubbed).
  The trampoline's canonical path (D2) would also turn a `subst` or mapped drive
  letter or an 8.3 short name into the final path, which `Get-ResolvedDir` does not:
  a `%LOCALAPPDATA%` spelled that way would still hide a session from the GC (the
  review of round 3's fix, read from the code, not run).
- A launcher or uv's tool path left dangling into a version directory that no longer
  exists, then an install pinned to that version: the name is free again, so the
  new build goes into the directory the dangling links name, and they lead to it
  while it is built and checked (review round 1, C2, Codex's probe). One that fails
  the check is removed and the links dangle as before, while the last line says the
  aelix installed before is unchanged (review round 2, F2; that probe run again on
  the final install.sh).
- A launcher path that is a directory (or a symlink to one) takes the new launcher
  symlink inside it, and `UV_TOOL_BIN_DIR` equal to `UV_TOOL_DIR` makes uv's
  tool-path link replace the launcher's: both end with exit 0 and no working `aelix`
  (C3; macOS's `mv` run, GNU's rules read).
- Two installs that take over one stale lock at once: the take-over checks what it
  moved and puts a live lock back, and the switch and each deletion check the lock,
  but a window remains between such a check and the step after it (C12).
- `aelix extension install` from a session of an older version installs into that
  version, which is deleted after it ends; the next install carries what the current
  version holds.
- A stale lock whose pid was reused by another live process stops the install; the
  message names the lock to remove.

## pi

pi updates with the package manager in place (`packages/coding-agent/src/config.ts`
`getSelfUpdateCommandForMethod`, pi origin/main 013df1715): Node keeps no file of
its package open, so that works for it. A running Python maps its `.pyd` files on
Windows, so aelix diverges: versions side by side, like Claude Code's
`~/.local/share/claude/versions/<v>` and `~/.local/bin/claude` symlink (seen on the
lead's machine).

## Tests

- `tests/packaging_gate/test_install_versions.py`: each installer's real Step 5
  (install.sh under sh; install.ps1 under pwsh, also with Windows PowerShell 5.1's
  argument passing and pwsh 7.3+'s native-error mode) with a stub uv that builds
  where it is told: a first install, the first move with and without a session
  (POSIX switches at once; Windows writes `.pending` and starts the waiter), a
  version kept while a session runs and deleted after, a failed build, a build that
  reports another version, a live lock, a dead lock, the interpreter hint; and,
  since review rounds 1 and 2, each guard named in D2-D7 above. Run with the
  installers of `b7859fbc`, the commit before #934, put over this change's
  (`git checkout b7859fbc -- install.sh install.ps1`; macOS, sh and pwsh 7.6), the
  file's 149 rows give 144 failed, 4 passed and 1 skipped. 109 fail on an
  assertion, 23 on reading a link or a file the base did not make, and 12 at a cut
  that needs this change's code (the here-strings of install.ps1's layout functions
  and waiter, the point an `sh_override` goes in, `physical` for the real
  framework-Python row); the harness runs an installer from before #934 behind its
  own trap and without the layout functions and Step 5 state lines it does not have. The 4 that pass are
  `test_a_command_for_one_left_out_names_uv_s_tool_path`, which the code before #934
  already met: it handed `collect` uv's tool path, then the environment itself. The
  skipped row reads `/proc`, Linux only. Mutants (macOS, against the rows that
  exercise each line): the 9 on review round 2's lines, the 6 that review found
  on behaviour no row checked, and review round 3's and the review of its fix
  (install.ps1's `$switching` and `$lockHeld` state lines, which the ps1 rows typed
  in themselves until they took them from the script; the count line; in
  `Get-Holders` the path as written, its resolved form, a relative link, the
  case-insensitive match, the `Get-Process` fallback and a reparse point with no
  target) are each killed. Two there change nothing a call reaches: `Get-ResolvedDir`
  walking on past a link it cannot read rather than stopping (either way only the
  path as written is matched), and its `Get-FullDir` of a path every caller already
  gives in full. Its other mutants left without a row change
  nothing these installers can reach: a relative launcher link (neither uv nor the
  installer writes one), the stop when a version directory's `mkdir` fails right
  after the lock's `mkdir` in the same directory succeeded (both installers), uv's
  tool path compared as written rather than resolved (it is always written
  physical), `Remove-OldVersions` without the tool path after a switch (the
  waiter's and the installer's; the junction then leads to the version kept), and
  the versions path without `Get-FullDir` (`Join-Path` already drops a trailing
  separator).
- `tests/packaging_gate/test_install_versions.py`,
  `test_a_directory_in_the_launcher_s_place_stops_the_line_before_the_switch` and
  `test_a_directory_made_in_the_launcher_s_place_after_the_check_stops_the_line`
  (#939): a directory, a link to one, and one made where the sessions are listed,
  under sh and the three pwsh modes. The line exits 1 with the message of the note
  of 2026-12-02, nothing is left inside the directory, uv's tool path and the version
  directories are as before, and the lock is gone. With the installers of `f13aa78f`
  (the commit before #939) all 12 fail.
- `tests/packaging_gate/test_install_carry.py`: the carry rows now build in the new
  directory; a first install on Windows makes the launcher once.
- `tests/test_ci_install_sh_e2e.py`: the post-condition script on the new layout
  (each part of it made false alone) and the upgrade steps of both e2e jobs.
- `tests/packaging_gate/test_install_ps1_parity.py`: `UV_TOOL_DIR` and
  `UV_TOOL_BIN_DIR` are set for the build and restored, never read.
- `.github/workflows/ci.yml` `install-ps1-e2e` and `install-sh-e2e`: the sequence
  above, with `.github/scripts/e2e-session.py` as the open session.

## Note (2026-12-02, #939): a directory in the launcher's place

D2's `mv` behaviour also hit the launcher. With a directory at `<tool bin>/aelix`,
or a link to one, `mv -f` moved the temporary link into it and exited 0 (macOS's mv
and Debian trixie's, for a directory and for a link to one), and the line went on.
In a scratch install of 0.1.0 then 0.1.1 with the installer of `f13aa78f` (macOS, uv
0.11.19, both shapes), it:
- exited 0;
- left uv's tool path leading to 0.1.1, while `gc` deleted 0.1.0;
- left the launcher's place holding the directory, with the link inside it, so no
  `aelix` in uv's tool bin started either version;
- ended with lines that took aelix for not on PATH.

install.sh now checks after the version and lock checks and before the switch. It
stops with `<tool bin>/aelix is a directory (or a link to one), so the aelix launcher
cannot go there; move it out of the way and run this line again.` and the unchanged
line, and the build is removed, as for any stop before the switch. The installed
aelix is as it was. On a first install the versions directory, made with the lock,
stays, empty. A directory made there after that check and before the `mv` (Codex
round 1) is caught right after it: the link comes out of the directory, and the line
stops the same way.

install.ps1 stops the same way when `aelix.exe` is a directory or a link to one,
right before the branch that would take uv's tool path link down to make a launcher
there, after the sessions of the version before are listed. One read of the path's
kind decides both the stop and that branch, so a directory made between them (the
round 2 verify's probe, which then copied `aelix.exe` into it and deleted the version
before) is not missed. One made after that read, while uv makes the launcher, is not
looked for again; install.sh's check after its `mv` has no counterpart here. This was
not run on Windows; the rows run it under pwsh on macOS. On Windows,
`[IO.Directory]::Exists`, which the check uses for a link, may also be true for a
dangling directory symlink (inferred from .NET's source by Codex round 1). The line
then stops and asks for it to be moved, which the message covers.

## Note (2026-12-02, #464): `uv tool upgrade aelix` over this layout

#464's second item asked what `uv tool upgrade aelix` does to an install the line
made, and whether "run the install line again" is enough. #383 measured it on the
layout before this ADR (exit 1, nothing changed). On this layout, in a scratch HOME
with an install of v0.1.1 and `aelix-starter-ext` from a local git commit, made by
`127b5ff1`'s line and by the line of #932 (whose receipt also names its constraints,
ADR-0324), with uv 0.11.19 and with 0.13.12 (macOS; evidence
`.omc/specs/installer-batch-2026-12-02/impl/464/item2/`):

- `uv tool list` prints `No tools installed` (M11).
- `uv tool upgrade aelix` exits 1 with `Failed to read --find-links directory: <the
  line's download directory>` (the receipt's `find-links`, which the line deleted);
  with `--reinstall` too (run on the boxes of #932's line). Nothing changes: `aelix --version`, the launcher's
  target, uv's tool path, the versions directory, the extension, and a sha256 over
  every file of the environment (`.pyc` left out) read the same before and after.
- `uv tool upgrade --all` prints `Nothing to upgrade` and exits 0, with nothing
  changed: it does not see a tool whose directory is a link.

So in the state the line leaves, `uv tool upgrade` only fails, and running the line
again is what upgrades. It is not a guard the line sets on purpose: with that
directory made again, empty (`assert-install-sh.sh` does so for its upgrade check;
run on the boxes of `127b5ff1`'s line), uv 0.11.19's `uv tool upgrade aelix` modified the running version's environment in
place and removed the extension from it, and `--reinstall` reinstalled packages into
it in place with both uv versions; 0.13.12 without `--reinstall` printed `Nothing to
upgrade`. The guide says not to make that directory again. Nothing here was run on
Windows or with a session open.

Two more things hold for that state (#932's fix round, Codex review): by reading uv
0.11.19's `crates/uv/src/commands/tool/upgrade.rs`, `uv tool upgrade` replays the
receipt's saved constraints (ADR-0324), and both CI upgrade assertions
(`assert-install-sh.sh`, `assert-install-ps1.ps1`) make that directory again before
they run it, so they check the state where the directory exists, not the one the
guide describes. Neither is guarded: a user reaches it only by making a random
`mktemp` name again.
