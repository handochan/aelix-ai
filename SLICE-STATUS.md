# Windows EXPERIMENTAL slice — status and remaining work

> **Superseded in part (2026-09-04).** The `windows-latest` leg this document
> calls "future" and "decision-gated" exists and **gates** since `#103` landed:
> run 33853043685 at `beffc2f` was 0 failed / 9338 passed / 71 skipped on
> py3.11 and py3.12, down from 433 at the first run. The burndown it predicted
> is recorded issue by issue (#205–#219, #203, #109 comments). The "Remaining"
> list below is kept as the record of what was known before the leg ran; items
> that survived it are #107, #108, #46, #201 on the board. #106 and #204
> closed on 2026-09-04: `install.ps1` now runs end to end in CI (the
> `install.ps1 e2e` jobs), and W2's blanket force-ASK is gone, replaced by
> per-dialect classifiers (ADR-0237). #202 closed on 2026-09-05: the three
> teardown sites outside `aelix_agents/` end a process TREE — a Job Object on
> Windows, a process group on POSIX (ADR-0238). The `aelix_agents` half of it
> followed on 2026-09-05 as #220 — the print-channel spawn, the reaper's Windows
> legs, `rpc_channel`'s reaper calls and the `SIGBREAK` handler `print_mode`
> lacked — so items 1 and 2 below are amended in place and marked landed rather
> than struck.

> **Amended again (2026-09-09, the `0.1.0-beta.2` candidate).** The flat verdict
> this document opened with — "Windows is not a supported platform" — is no
> longer the right summary, and neither is its opposite. What is measured now:
> the full suite is green on `windows-latest` under 3.11 and 3.12 on every
> branch, `install.ps1` runs end to end there under pwsh 7 and Windows
> PowerShell 5.1, and on 2026-09-09 the maintainer checked the agent by hand on
> a real Windows host — a `bash` call printing Korean renders as Korean (#239's
> headline; it was mojibake before), the model reports it is on PowerShell and
> writes PowerShell syntax rather than `&&`, and the TUI paints. What is not:
> #241, #240 and #243 are CI-and-source only, nobody has watched them on a
> Windows desk; there is no second machine, no locale beyond Korean and CI's
> en-US, no long-run data, and no upgrade path — the previous beta had no
> Windows story, so "installed, notified, upgraded" cannot be exercised until
> beta.2 is tagged. One person, one machine, one locale, plus a green CI leg.
> The README's *Platform support* section is the canonical statement.

> **Upgrade path (2026-11-30, #934, ADR-0322).** The install line used to stop
> with `os error 5`/`32` when an aelix session was open, with the old aelix half
> deleted. It now installs each release beside the running one and switches a
> junction behind the launcher; the `install.ps1 e2e` jobs (Windows PowerShell 5.1
> and pwsh 7) upgrade from an install of v0.1.0 made by the line before #934 while
> a session of it runs, then under a session of the new layout (probe runs
> 46445947643 and, on the installers after review round 2, 46515923138). Still CI only: no Windows desk has run it, and the first move from
> an older install waits for that install's sessions to close.

> **`aelix --update` and the restart (2026-12-02, #124, ADR-0323).** Not run on
> Windows at all: the `install.ps1` command `aelix --update` runs
> (`Get-Content -Raw <file> | Invoke-Expression` under `powershell`), the restart
> that starts the new `aelix.exe` and waits for it with Ctrl+C ignored, a background
> update outliving the TUI in a new process group, and the lookup of a pending
> version are stand-in tests and code reading. macOS ran it live (a real install
> line in a scratch `HOME`, and the TUI in a pty with the update stubbed). Fix
> round 1 adds, still not run on Windows: the `try … finally` that removes a
> background update's download (pwsh 7 on macOS kept `exit 3` and removed it;
> Windows PowerShell 5.1 not run) and the doubled PowerShell quotes (pwsh 7's
> parser on macOS only). Ctrl+C during `aelix --update`, the restart after a real
> model's turn and SIGTERM after "Restart now" ran live on macOS.

> **Extension CLI (2026-11-20, #806, #807, #814).** The shared installer now
> supplies `--no-index` for offline path and Git installs without a configured
> index, maps nonzero uninstall child statuses to exit `1`, and refuses an
> named update selecting an older wheel for the same distribution. On macOS,
> pip and uv both returned `2` in that case. If a bundle supplied the extension
> and its newer wheel dropped the entry point, the named update could replay
> the bundle's pin. The offline probe on both backends reinstalled 0.1.0 over
> 0.2.0 and exited `0` (ADR-0185). Native Windows installer behavior awaits measurement.

Branch: `feat/windows-experimental-slice` (Scenario C — parallel, tag-optional).

**Delegated interpreter environment (#803, ADR-0197).** The startup handoff
accepts the original `PYTHONPATH` key in any Windows spelling and restores
its value before extension loading. The #803 regression test exercises a
mixed-case input through the Windows builder branch on macOS. Native Windows
inheritance of an empty value and the Windows shell path await a Windows run.

**When this slice was written, Windows was not a supported platform** (see the
amendment above for where that stands now). It lands the parts that are
verifiable on Linux and writes the first Windows-**asserting** tests, so that a
then-future `windows-latest` CI leg would be meaningful instead of
green-over-broken.

Before this slice the repository had **zero** Windows-asserting tests: all 12
`win32` markers were subtractive `skipif`. A Windows leg added then would have
skipped past the interesting cases and — because of W1 below — written the
runner's real user profile.

## Landed

| Item | What | Where |
| --- | --- | --- |
| W1 | `HOME`-only test sandboxing → `sandbox_home` (HOME + USERPROFILE + HOMEDRIVE/HOMEPATH + APPDATA/LOCALAPPDATA), 25 sites across 9 files | `tests/env_sandbox.py`, `tests/test_env_sandbox_windows.py` |
| W2 | `_resolve_shell` win32 arm + `ShellConfig(path, command_flag)`; AUTO mode force-ASK on a shell the bash grammar can't read — the force-ASK half is **superseded by #204 / ADR-0237**, which routes PowerShell and `cmd` to classifiers of their own instead of downgrading them | `tools/bash.py`, `builtin/bash_classifier.py`, `builtin/permission.py`, `builtin/shell_classifiers/` |
| W3 | win32-safe process-tree kill at the two owned spawn sites. The body moved to `aelix_ai/utils/_process_tree.py` in #202 so the `aelix-ai` sites could share it, leaving `tools/_process_tree.py` as a re-export shim; **#222 (2026-09-05) finished it** — both sites now attach a `ProcessTree` after the spawn and kill through it (a Job Object on win32), `bash.py`'s `_kill_group` and the shim are deleted | `packages/aelix-ai/src/aelix_ai/utils/_process_tree.py`, `tools/bash.py`, `tools/_subprocess.py` |
| W4 | RPC stdin thread-pump (`connect_read_pipe` is `NotImplementedError` on Windows); since #123 (ADR-0306 D2) it also carries every delegated child's command inbox — see *W4 since #123* below | `rpc/rpc_mode.py`, `cli/entry.py`, `modes/print_inbox.py` |
| W5 | `install.ps1` at parity with `install.sh`'s checksum gate, now executed end to end by the `install.ps1 e2e (pwsh)` / `install.ps1 e2e (powershell)` CI jobs (#106) | `install.ps1`, `.github/workflows/ci.yml`, `tests/packaging_gate/test_install_ps1_parity.py` |

**Session writer records (#868, ADR-0316).** In 0.1.1, Windows reports the
generic contention text and an unknown holder. The ancestor-directory ACL
check rejected the runner profile in PR #880's Windows CI run `44861771991`.
Attribution proof is disabled pending #881. Windows still uses filelock's
byte-range exclusion and sidecar cleanup. The existing Windows writer-lock
tests passed in that CI run. The Windows-only
`test_windows_marked_writer_keeps_generic_contention` covers the generic
startup and switch text, typed RPC errors without `holderKind`, and preservation
of the held transcript. Native CI results for that test are pending.

**W4 since #123 (recorded 2026-11-18, #829).** A delegated child is launched with
`--command-inbox=1` and a pipe for its stdin, and `cli/entry.py`'s `_command_inbox`
opens that stdin with `rpc_mode._open_stdin_reader`, which on win32 is
`_thread_pumped_stdin_reader(sys.stdin.fileno())`: the same `os.read` daemon thread
W4 added for RPC, now in every delegated child (read in the code at `1c2a4a7c`).
Before #123 a child's stdin was `DEVNULL` (`aelix_agents/print_channel.py`'s spawn at `790b237f^`) and the thread did not exist there. The
thread is never joined, as `CommandInbox.pump_thread`'s docstring in
`modes/print_inbox.py` says: a blocking read on stdin cannot be interrupted. The
known gap: the three tests in `tests/cli/test_command_inbox_123.py` that run a real
child are `posix_only`; the win32 arm is tested in process only
(`test_the_win32_thread_pump_serves_the_inbox_and_its_eof_aborts_the_turn_once`
patches `sys.platform` for the one call and uses an `os.pipe()` as fd 0), which
ADR-0306 records as "Native Windows was not run in fix round 1". That test has no
platform mark, so the `windows-latest` legs collect it; their logs were not read
for it. Nobody has watched a steer, a wrap-up or the inbox's EOF on a Windows desk.
The post-EOF path of a delegated child on Windows is the open #729. Since #612,
`aelix_agents/print_channel.py` selects inbox version 2 when the parent answers
child approvals. Both versions use stdin.

The Windows RPC host uses the shared JSONL writer. In the macOS stdio probe, #844
replies with healthy inventory and the failed import, writing U+FFFD for lone
surrogates in ordinary text. The ACP replay at `16d6555b` and `369df478` forwards
the captured progress events and resolves the following reply. In the native probe
and `test_legacy_subagent_usage_is_strict_json_at_the_wire`, #856 writes JSON null for
non-finite `aelix_subagent` `tokens` and `cost`. Native Windows execution awaits CI.

**W4 since #612 (recorded 2026-11-19).** A delegated child its parent answers is launched with
`--command-inbox=2` (ADR-0308): its `approval_request` lines go out on its stdout and the parent's
`approval` answers come in on the same inbox, through the same win32 `os.read` pump. The tests that
run a real version-2 child (`tests/cli/test_inbox_v2_612.py`, and the real-child cases of
`tests/agents_ext/test_child_approvals_612.py`) are skipped on win32, as their #123 siblings are;
nobody has watched a child's approval on Windows.

Two facts were measured rather than assumed, and both shaped the design:

- **`ntpath.expanduser` never reads `HOME`.** It reads `%USERPROFILE%`, then
  `%HOMEDRIVE%`+`%HOMEPATH%` (CPython `Lib/ntpath.py`). This is why W1 is the
  blocking prerequisite: on Windows the old fixtures sandboxed nothing.
- **Windows has no process group here.** CPython's Windows `_execute_child`
  names the parameter `unused_start_new_session`, so `start_new_session=True`
  is silently ignored and `proc.kill()` would orphan descendants. Hence a Job
  Object, with `taskkill /T /F` as the fallback (#202). W3 shipped the
  `taskkill` half alone, and that half is incomplete for a reason Pi measured
  before we did (#9129): `taskkill /T` follows LIVE parent links, so it cannot
  walk to a descendant whose parent has already exited — it kills the layers it
  can see, exits 0, and the leaves keep running. A job holds them regardless.
  **#222 (2026-09-05) gave these two sites the job**, so the `taskkill` half is
  the belt that can still walk a live parent link and no longer the whole kill.
  At the `bash` tool that mattered more than a leak: the tool reads the
  command's output until the pipe closes, and the leaves `taskkill` could not
  reach were holding it, so the tool call did not return past its own timeout.

A third fact shaped the *tests*: the win32 arms take an injected `platform`
argument rather than a patched `sys.platform`, because that argument picks which
*chain* to build and deliberately not the naming rule the `PATH` probe uses — so
a win32 chain can be asserted from a POSIX box against extensionless fixtures.
The reason originally recorded here was that `shutil.which` branches on
`sys.platform` and then calls `_winapi`, which is `None` off Windows; that was
never true on 3.11 (whose `shutil` does not import `_winapi` at all) and #241
took `shutil.which` off this path entirely. The conclusion stands, its ground
moved. Anyone extending this slice should follow the pattern.

## Remaining — required before a `windows-latest` leg can be trusted

1. **`preexec_fn` spawn-site guard — LANDED (#200, `4043d1c`).** Both
   delegation channels passed `preexec_fn=pdeathsig` to
   `create_subprocess_exec`, and it is not the hook that Windows refuses: CPython
   rejects a non-None `preexec_fn` in `Popen.__init__`, before a child exists.
   Both spawns now go through `reaper.pdeathsig_preexec()`, which hands back the
   hook on Linux and `None` everywhere else. What made the bug invisible is worth
   keeping: both call sites wrap the spawn in `except Exception` and turn a
   failure into an error envelope, which is the right shape for a failed spawn
   and the wrong shape for an impossible one — nothing crashed, every delegation
   simply came back `error`, and 52 of the 238 `windows-latest` failures then
   open were downstream of it. "Owned by another track" above was accurate; the
   track was #200.
2. **The third kill site in `aelix_agents/reaper.py` — LANDED (#220).**
   `kill_tree` named `signal.SIGKILL`, which does not exist on Windows, so the
   escalation raised `AttributeError` inside the handler that exists to do the
   killing. It now takes its signal from `reaper._kill_signal()`: `SIGTERM` on
   win32, which is not a downgrade — Windows `os.kill` is
   `TerminateProcess(handle, sig)` for every value that is not a console control
   event.
   It did **not** adopt W3's `kill_process_tree`, and that was decided rather
   than skipped. `reap`'s *first* leg is `os.kill` too, so on Windows the
   "cooperative" SIGTERM already terminates the tree root uncatchably and
   orphans its descendants before any escalation runs; a `taskkill /T` here
   would arrive after the root it must walk from is gone. Closing that needs
   process-group or job-object isolation at the spawn site, not a different
   signal in the reaper. Windows silently declines `start_new_session`; it does
   **not** decline a job object (#202 built it, #220 adopted it here).

   **Amended (2026-09-05).** The isolation now exists: #202 built
   `aelix_ai.utils._process_tree` — a Job Object on Windows, a process group on
   POSIX — and adopted it at the three sites outside `aelix_agents/`
   (ADR-0238). The reasoning above about `taskkill /T` arriving after a dead
   root still stands; the isolation clause did not, and is corrected in place —
   what Windows declines is `start_new_session`, and a job object is precisely
   what it accepts. This item is now missing only its adopter. Doing it here,
   together with `print_channel.py`'s spawn and the `SIGBREAK` handler
   `print_mode.py` still lacks, is **#220**.

   **Landed (2026-09-05, #220).** `reaper.reap` and `reaper.kill_tree` now take
   the `ProcessTree` the print channel attaches right after its spawn and, on
   Windows, drive both legs through it: the cooperative one is a
   `CTRL_BREAK_EVENT` to the child's own console group, the escalation is
   `taskkill /T /F` followed by `TerminateJobObject`. The objection above is
   answered rather than overruled — the job is what carries the escalation to a
   descendant whose parent is already gone, and `/T` is only the belt that can
   still walk a live parent link. The other two halves landed with it:
   `print_channel.py`'s spawn asks for the containment
   (`containment_spawn_kwargs(new_session=True)` plus a `kill_on_close=True`
   tree) and `print_mode.py` grew the `SIGBREAK` handler that gives the
   cooperative leg something to reach. ADR-0238's "What stays open" is amended
   accordingly, and nothing is left under it: #221's three
   `subprocess.run(timeout=)` sites landed on 2026-09-05 as `run_contained`,
   and #222 landed the last two adopters the same day — `bash.py`'s
   `_LocalBashOperations.exec` and `_subprocess.py`'s `run_cancellable` hold a
   tree, so the bash tool gets a job object on Windows instead of the
   `taskkill /T` this slice's W3 shipped alone — `hard_kill` still runs
   `taskkill /T /F` first and the job is what reaches the leaves `/T` cannot
   walk to — and `tools/_process_tree.py` is deleted.
3. **`#46` cross-process locking.** *Correction to the original brief:* both
   `fcntl` sites are already `None`-guarded
   (`aelix_ai/settings/storage.py:369`, `aelix_ai/oauth/auth_storage.py:306`),
   so they do **not** crash on Windows. They silently `return None` — no lock
   is taken and the cross-process write-safety guarantee is quietly lost. The
   fix is `msvcrt.locking` on the win32 arm; the risk is corruption under
   concurrent writers, not a traceback.
4. **`%APPDATA%` config dir.** `cli/config.py:95` hard-codes
   `Path.home()/".aelix"/"agent"`. Correct-ish on Windows once W1's variables
   are set, but not the platform convention (`%APPDATA%\aelix`). Decide
   deliberately: changing it is a migration, not a bug fix.
5. **`#108` F-3..F-6** — not investigated in this slice.
6. **Image-protocol probe.** ~~`tui/images.py:107` keys off `TERM_PROGRAM` /
   `KITTY_WINDOW_ID` / `LC_TERMINAL`; Windows Terminal sets none of them
   (`WT_SESSION`).~~ **Moot** — `tui/images.py` was removed in #163 (ADR-0223);
   nothing rendered inline images on any platform.
7. **stdout encoding — LANDED (#110 P7, "N-3").** This item used to read
   "Nothing calls `sys.stdout.reconfigure(encoding="utf-8")`". That stopped
   being true when `util/stdio.py` landed: `harden_stdio()` runs first thing in
   `cli/entry.py`, `src/aelix/__main__.py` and `aelix_server/main.py`. Exactly
   one case is re-encoded — a **redirected** output stream, which has no code
   page of its own — while a real console on a legacy page keeps its encoding
   and has only its error handler relaxed to `backslashreplace`, so an
   unrenderable glyph prints as an escape instead of killing the run. A stream
   already on UTF-8 is untouched, which is what keeps the helper inert on every
   platform that was already correct; input streams are never re-encoded at all
   (`read_all_text` picks a decoder from the bytes instead).
8. **Ctrl+G external editor.** `tui/shell.py:4033` falls back to `vi`,
   which does not exist on stock Windows. `notepad` is the fallback there.
   (Until this pass the line was duplicated five times, citing `:2567`,
   `:2583`, `:2588`, `:2607` and `:2791` — one per branch that ran
   `check_citations.py --fix` during the beta.2 batch, all five kept by the
   merge. None of them pointed at the fallback.)
9. **`Operating System :: OS Independent` classifiers** — untouched on purpose;
   that is a tag-time decision owned elsewhere.
10. **`rpc_client.stop()` / `subprocess_hooks`** use `proc.terminate()` /
    `proc.kill()`. These do *not* crash on Windows, but with no process group
    they end only the direct child and orphan its descendants. Lower severity
    than W3; same remedy.

    **Superseded (2026-09-05).** Both adopted `aelix_ai.utils._process_tree` in
    #202, and so did `oauth/_resolve_config.py`, which this item never named.
    "Lower severity than W3" was wrong in one direction: on POSIX, where W3's
    sites were already contained, `rpc_client.stop()` left a grandchild alive
    on the owner's own macOS box (`grandchild alive after stop(): True`). What
    each site does now differs: `subprocess_hooks` soft-kills the group;
    `rpc_client.stop()` soft-kills the child and escalates to the group only if
    the child survives the grace (that is the POSIX shape — on Windows
    `CTRL_BREAK_EVENT` is group-wide by construction); `!command` has no
    cooperative rung at all and goes straight to the hard kill. ADR-0238.

## Then: the CI leg itself

Adding `windows-latest` is a **decision-gated** step and was deliberately not
done here. When it is added, expect it to be red and plan a burndown rather
than treating the first green as a milestone — several items above are
"silently wrong" rather than "loudly broken", and a green leg that skips them
is worse than no leg. Items 3, 6, 7 and 8 in particular fail quietly. Of those
four, only **3 and 8** are still open: 6 went moot with `tui/images.py` (#163)
and 7 landed with `harden_stdio` (#110 P7).

**Superseded (2026-09-04).** `install.ps1` is no longer unexecuted: the
`install.ps1 e2e (pwsh)` / `install.ps1 e2e (powershell)` jobs in
`.github/workflows/ci.yml` run it end to end on `windows-latest`, under both
pwsh and Windows PowerShell 5.1, and gate CI (#106).
`tests/packaging_gate/test_install_ps1_parity.py`
still only proves the script has not *drifted* from `install.sh` — same env
vars, same checksum gate, same `uv` flags — but the e2e job now proves the
script itself runs, which the drift check alone could not.

**And the other side of that comparison (2026-10-14, #279).** Until then
`install.sh` — the script the parity test treats as the reference, and the one
the README leads with — had never been executed by CI, so #263's interpreter
post-condition was proven on Windows and on POSIX by nothing. The
`install.sh e2e (ubuntu-latest)` / `install.sh e2e (macos-latest)` jobs now run
it end to end in five passes (uv bootstrap, uv present, `AELIX_EXTRAS=`,
`AELIX_PYTHON=` empty, `AELIX_PYTHON=3.11`), each checked by
`.github/scripts/assert-install-sh.sh`, the POSIX twin of the Windows
post-condition script. Its first local execution found a Step 2 defect (a
custom `XDG_DATA_HOME` or `UV_INSTALL_DIR` left the bootstrapped uv unfound),
fixed in `install.sh` in the same change. `install.ps1` has the same hard-coded
`~\.local\bin` and is left to a follow-up: the Windows job cannot reach it
without a custom-directory pass, and nothing here measured it.

**Python 3.14 (2026-10-14, #278).** Both installers now choose the default
interpreter range from the release they install (`>=3.11,<3.15` for 0.1.0
and later, `>=3.11,<3.14` before; ADR-0265), and both e2e jobs gained a pass
that pins `AELIX_VERSION=v0.1.0-beta.2` with Python 3.14 on the runner: a sixth
on ubuntu and macOS, a third on each Windows host. The post-condition scripts
derive the range they expect from the version they resolved, by naming the two
releases published before #278. Until 0.1.0 is published those passes install the
same release as the others; after that they are the only ones on the old range.

**CLOSED — the unpinned-version hole.** This slice originally shipped
`install.ps1` reproducing `install.sh`'s lack of a package-version pin, flagged
as a shared risk to be fixed in both files at once. The release-and-honesty
track closed it in `install.sh`; `install.ps1` now carries the same pin. Both
parse the exact version out of the verified `aelix-<VER>-py3-none-any.whl`
entry in SHA256SUMS and install `aelix[extras]==<VER>`, so only the
checksum-verified wheel can satisfy the requirement and a same-named PyPI
release can no longer outrank it. The version comes from the wheel FILENAME,
never the tag — a tag is `v0.1.0-beta.1` while PEP 440 normalizes the same
release to `0.1.0b1`. `tests/packaging_gate/test_install_ps1_parity.py` fails if
EITHER installer drops the pin.

## `v0.1.0-beta.2` — the per-fix record the README used to carry

The README's *Platform support* section used to narrate this release's Windows
work issue by issue; it is now a short claim plus its scope, and the narration
lives here. Nothing below is new work — it is the same prose, moved, so that
cutting the README did not cut a caveat. The evidence summary is in the second
amendment at the top of this file.

**The gate's other half.** The `windows-latest` type gate was still red at
`beffc2f` on 15 POSIX-only names that only pyright's Windows model sees. Those
are suppressed at their sites now and `continue-on-error` came off with them, so
a new `fcntl` import or a hardcoded `/` join fails CI instead of landing green.

**The Windows console is still the child's console.** On POSIX the bash tool's
child now gets `/dev/null` for stdin instead of the terminal, so it can no longer
take a keystroke meant for Aelix or leave the terminal with echo turned off —
measured on macOS, where `!cat` in the TUI used to do exactly that and never
return (#222). **That is a macOS/Linux sentence.** On Windows there is no session
to take away: the child keeps the console Aelix was started from, so a program
that reads `CONIN$` directly (git's credential prompts) or opens the console for
a masked prompt (`Read-Host -AsSecureString`, `Get-Credential`) can still prompt
there and still burn the command's whole timeout. Nobody has watched that at a
Windows console — it is unverified, not fixed, and nothing in this release
touches it. It is the one Windows caveat the README's short section still keeps,
because no test on the leg can reach it.

**What AUTO mode's evidence is, exactly.** #204 gave PowerShell and `cmd`
classifiers of their own (ADR-0237), so a command is read with the switch syntax
of the shell that will run it instead of being demoted to ASK. The evidence is
the suite, and it is narrower than it sounds: every dialect test injects the
resolved shell, so both sides run on every leg and no test lets an unpatched
Windows `_resolve_shell` feed a real `pwsh`/`cmd` path into the gate end to end.
What `windows-latest` uniquely proves is that the PowerShell grammar wheel
installs, loads and parses there. On 2026-09-09 a person did watch the model
write PowerShell syntax on a Windows host; nobody has watched the ASK prompt
fail to appear.

**`!command` on Windows.** A `!command` credential helper that tries to prompt
the terminal itself fails at once with a named reason instead of stalling for ten
seconds (#226) — measured on macOS and Linux; the Windows console half is
unverified. And a `!command` no longer needs an `sh` at all there (#227): Aelix
resolves the shell that box actually has and runs PowerShell `-NonInteractive`,
so a PowerShell prompt is refused at once and cannot leak its text into your key
— reasoned from pwsh 7's own switch, measured on macOS, still unwatched at a
Windows console. The errno allowlist that decides "not a runnable shell" moved
into the same primitive, so a spawn that fails before the command starts is exit
127 rather than an exception out of the tool (#243, ADR-0238).

**How the bash tool drains output, and what that costs.** Windows is why #222
existed: `taskkill /T` follows *live* parent links only, so an MSYS pipeline
whose per-stage subshells have already exited survives it, and because the tool
read the command's output until the pipe closed, those survivors held the tool
call open past its own timeout — and a command that simply *succeeded* after
backgrounding a helper was held the same way, with no ceiling at all. #222
bounded the first: after a kill the output is drained only until it falls idle,
and never more than a second past the kill.
[#232](https://github.com/handochan/aelix-ai/issues/232) ended the second: after
an ordinary exit the output is drained by that same idle rule, under a 2-second
ceiling and — where the call gave one — its own deadline. A job object holds the
survivors regardless. The same containment covers the three places Aelix runs a
bounded command of its own — an extension's `exec`, the catalog `git clone` and
the `fd` tree scan (#221).

The beta.2 record for [#260](https://github.com/handochan/aelix-ai/issues/260)
described a cost of that idle rule: with the reader thread
starved across the process's exit, the success path could drop up to ~64 KiB from
the **tail** of output the command really produced, with `exit_code` 0 and
nothing saying anything was lost — and the tail is the part the tool shows the
model. It did not reproduce in ordinary conditions (~3,300 rounds, 0 failures).
For the current behavior, see the README's *Known limitations*. Since
#260, `tools/bash.py` reports `Output may be incomplete` when the drain cannot
confirm all output. Windows retains a narrow race at the last pipe check.
