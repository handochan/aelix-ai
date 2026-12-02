# 0323. `aelix --update` and the launch dialog run the install command, and a restart reopens the session

Status: Accepted (2026-12-02, #124)
Date: 2026-12-02
Issue: [#124](https://github.com/handochan/aelix-ai/issues/124)
Builds on: ADR-0230 (the feed, the install-method detection and the command it
prints), ADR-0322 (the install line installs beside a running aelix).

## Context

ADR-0230 made aelix notice a newer release at launch and print the one command
that upgrades the install it runs from; it did not run it. The maintainer, in the
issue (2026-08-06):

> aelix --update 기능
> 그리고 aelix 실행할 때, 신규 버전 나오면 감지해서 업데이트 할껀지 물어보고 업데이트

The lead offered three shapes: (1, recommended) after startup the TUI shows a
dialog "update now / not now / skip this version", "now" installs in the background
while the session keeps running, the new version is used from the next launch, and
`-p` and RPC never ask; (2) a notice only, pi's way; (3) a y/N prompt in the
terminal before the TUI starts. The maintainer's answer (2026-12-02):

> 권장안인데 지금 업데이트하면 재시작해야 적용된다고 재시작할까요? 예하면 재시작하게하면어떨까요

pi only says "New version X is available. Run `pi update`"
(`interactive-mode.ts` `showNewVersionNotification`); `pi update --self` runs the
update and refuses on Windows for anything but npm and pnpm installs
(`package-manager-cli.ts`). aelix asks and restarts, on the maintainer's decision;
ADR-0235 allows the divergence.

## Decision

Everything below that is not one of the two quotes above is the lead's call or
this lane's; each is labelled. Fix round 1 (2026-12-02, on round 1's independent
verify and Codex's cross-review of the first implementation) changed the parts marked
**(fix round 1)**; each names the test that pins it.

### D1. `aelix --update`

A flag, as the issue names it (lead's call). It runs alone: with anything but
`--offline` it exits 2 (`test_update_goes_alone`); `aelix -- --update` is a
message (`test_the_cli_routes_update_and_leaves_a_message_alone`). `--update
--help` and `--version --update` print the help or the version, and `--update
--mode BAD` exits 1 on the parse error, as any flag does before them (lead's call,
kept from round 1). It reads the feed at once, not on the 24-hour cadence, and
writes the check's cache as the launch check does
(`test_up_to_date_names_both_versions_and_writes_the_cache`). Offline, or with a
feed it cannot read, it says so and exits 1. Up to date, it prints both versions
and exits 0. Otherwise it prints `aelix <current> -> <new>` and runs, with its
output on the terminal:

| install method (`detect_install_method`) | what runs |
|---|---|
| `install.sh` | `main`'s install.sh, downloaded over HTTPS (redirects to http refused, 1 MiB cap) to a temporary file and run as `sh <file>` with `AELIX_VERSION=<feed tag>` in its environment |
| `install.ps1` | the same for install.ps1, run as CI's e2e jobs run it: `powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-Content -Raw -LiteralPath '<file>' \| Invoke-Expression"` |
| `uv tool` | `uv tool upgrade aelix` |
| `pipx` | `pipx upgrade aelix` |
| `pip` | this interpreter's `-m pip install -U aelix` |
| checkout | nothing: "update it with git", exit 1 |
| unknown | nothing: the release's URL, exit 1 |

A file and not `curl … | sh` (this lane's call): through a pipe a failed download
hands `sh` an empty script and the line exits 0. The pin reaches the installer
(#386; `test_the_pin_reaches_the_installer_that_runs`). The installer is `main`'s,
as the printed command's is (ADR-0230). The `running:` line and `update.log`'s
first line name what runs: the pin, `sh <downloaded file>` and the URL it came
from **(fix round 1, verify F7;** `test_update_installs_the_release_and_checks_the_launcher`**)**.

**The feed decides what runs (fix round 1, Codex X1).** An entry counts only when
its tag is exactly `v` + its version, compared PEP 440-normalised
(`update_check.tag_names_version`: `v0.1.0-beta.1` names `0.1.0b1`; `stable`, or
`v0.1.0` for `0.1.2`, names nothing), and whether it is a prerelease is read from
its version, not from the feed's `prerelease` flag. `choose_release` skips any
other entry, so the launch notice skips it too, and `plan_update` refuses a
release whose tag does not name it for every method
(`test_a_tag_that_does_not_name_the_version_runs_nothing`,
`test_an_entry_whose_tag_names_another_release_is_skipped`,
`test_a_prerelease_is_one_by_its_version_not_by_the_flag`). A feed with no such
entry (`{}`, `version: "future"`) is a feed `aelix --update` could not read: it
says so and exits 1, never "up to date"
(`test_a_feed_with_no_usable_release_is_not_up_to_date`). In the first implementation, `{}`
printed "up to date" and `v0.1.0` for `0.1.2` reached the installer.

**Detection decides what runs (fix round 1, Codex X9).** `uv-receipt.toml` is read
with `tomllib`. A `directory` source on the `aelix` requirement is a checkout (the
word in a path, or an extension installed from a directory, is not). The install
line's install is one whose receipt has `find-links`, or whose `sys.prefix` is
under the versions directory (ADR-0322 D1); any other receipt, an `==` pin alone
included, is a `uv tool` install (until round 1 an `==` pin made it the install
line's). An empty or invalid `pipx_metadata.json` does not outrank a receipt that
parses; alone it is still pipx. `direct_url.json` holding `[]` no longer raises,
and any failure while detecting is `unknown`, which runs nothing
(`test_the_uv_receipt_separates_install_sh_from_a_plain_uv_tool_install`,
`test_a_receipt_under_the_versions_directory_is_the_install_lines`,
`test_an_empty_pipx_file_does_not_outrank_a_uv_receipt`,
`test_a_detection_that_fails_runs_nothing`).

**An exit status of 0 is not an update** (pi's `readVersionOnPath`). The update
counts only when the launcher prints the release's version
(`test_an_exit_status_of_0_is_not_an_update`). The launcher is `sys.argv[0]`, else
the first `aelix` on `PATH`; an `argv[0]` inside the versions directory, one
version's own entry point, which an update never switches, gives way to the one on
`PATH` **(fix round 1, X6;**
`test_a_version_s_own_entry_point_gives_way_to_the_shared_launcher`**)**. Exit
statuses: 0 when up to date or installed; 1 offline, for a feed it cannot read,
when nothing can run here, or when the installer exited 0 and the launcher does
not print the release's version; the installer's own status when it failed (and
the line says what `aelix --version` reports then, not what was assumed:
`test_a_failed_installer_passes_its_status_through_and_says_what_runs`); 130
after a Ctrl+C.

**Ctrl+C (fix round 1, verify F1, Codex X2).** In round 1 the update ran in a
worker thread: a Ctrl+C reached only the event loop, which cancelled the main task
while the worker went on, so the run ended in a 51-line chained traceback (live,
`pty_ctrlc.py`) and a Ctrl+C during the download could still start the installer
afterwards. Now `run_cli` runs on the main thread, holding the loop (nothing else
runs that early), with Python's own SIGINT handler in place of the loop's for its
length (this lane's call). A Ctrl+C before the installer starts raises there: one
line, "nothing was installed", exit 130, and the download is removed. From just
before the spawn a Ctrl+C is noted instead of raised, and a noted one stops the
spawn; the installer, in the terminal's process group, gets the Ctrl+C itself and
ends in its own way (ADR-0322 D4's cleanup), aelix waits for it, then says one
line and exits 130 (`tests/test_self_update_ctrl_c_124.py`: SIGINT to the process
group of a real `python -m aelix_coding_agent --update` while a stub installer that
traps INT runs, and while a stub download is held; in the first implementation the former ended
with a traceback, the latter started the installer after the Ctrl+C). The check
and the spawn are separate statements, so a Ctrl+C that lands between them is
noted after the installer started; that window is a few instructions wide and is
not closed.

**The installer's environment.** The environment aelix was started with (taken
before `.env` is loaded), without `AELIX_REPO` **(fix round 1, X11; the lead's
call:** the feed names the official release, and `AELIX_REPO` sent its tag to
another repository**)**, with the feed's `AELIX_VERSION` over any exported one
(`test_the_installer_gets_the_environment_aelix_started_with`,
`test_the_windows_installer_is_spawned_with_the_pin`). In the `install.ps1`
command every character PowerShell reads as a single quote is doubled: U+0027,
U+2018, U+2019, U+201A and U+201B **(fix round 1, X10;**
`test_powershell_parses_the_command_and_reads_the_path_back`, pwsh 7's parser on
macOS, nothing run: in the first implementation a path with `O’Neil` was
`TerminatorExpectedAtEndOfString`**)**.

The update runs from product core (`self_update.py`), so that file joins the
product-core spawn allowlist and `MAX_INSTALLER_BYTES` the cap allowlist in
`tests/agents/test_p2_band_boundaries.py`, both amended deliberately (this lane's
call): it starts the installer for aelix itself, builds no agent's argv and bounds
no delegation (ADR-0197's band rule is about delegation).

On Windows the `uv tool`, `pipx` and `pip` methods are refused with the command to
run after closing every aelix (this lane's call, pi's precedent above): a running
`aelix.exe` and its `python.exe` cannot be replaced (ADR-0322 D2, WinError 32).
`install.sh` on Windows and `install.ps1` elsewhere are refused too
(`test_what_cannot_run_here_is_refused_with_what_to_do`). When the version
installed is Windows' pending one (ADR-0322 D3: an install from before #934), exit
0 means it is installed and `aelix` starts it once every aelix of the old version
has ended, and the line says that (`launcher_for` takes the pending `aelix.exe`
when the shared launcher still prints the old version:
`test_launcher_for_starts_the_pending_version_on_windows`).

The module docstring of `update_check.py` said PyPI's `aelix` was a placeholder.
PyPI's JSON API on 2026-12-02 lists `0.0.0a0`, `0.1.0b2`, `0.1.0` and `0.1.1`, with
`0.1.1`'s `Requires-Dist` naming the three other packages at `==0.1.1`; the
docstring now says when it was a placeholder.

### D2. The launch dialog

In the TUI, when the launch check's answer is a newer release (ADR-0230's rules;
the `checkForUpdates` setting off and `--offline` still fetch nothing and ask
nothing, `test_the_setting_turns_it_off_and_no_fetch_happens`), and the update's
plan, made before anything is offered, can run here **(fix round 1, X8)**: D1's
table, not checkout or unknown, on Windows only `install.ps1`, `uv` or `pipx` on
`PATH` for those installs, a tag that names the version
(`test_the_plan_is_made_before_anything_is_offered`). Otherwise the launch notice
is as before #124, with the command for this install
(`test_the_line_names_the_command_to_run`: `uv tool upgrade aelix` with no `uv` on
`PATH`; in the first implementation that install was asked, and "Update now" then refused).

- After the banner, the transcript replay and the first-run onboarding, and behind
  any dialog already open, a dialog asks "Update now" / "Not now" / "Skip this
  version" (lead's call on the order and the words). It is
  `approval_dialog.run_choice_dialog`: the approval dialog's modal slot, body
  viewport and the half-second hold of a delegated child's approval (#612), not a
  second dialog system. **What the hold holds (fix round 1, X13):** Enter, a digit
  or a row's letter answers only once the dialog has been on screen for 0.5 s since
  its first paint, and again since it was last back on top, and only once every
  line of its body has been drawn; one typed earlier is dropped, not queued
  (`test_the_dialog_takes_no_answer_in_its_first_half_second_on_screen`,
  `test_no_answer_while_part_of_the_body_was_never_drawn`,
  `test_keys_typed_as_it_opens_are_dropped_and_not_now_is_remembered`, which
  types `u`, Enter, `1`, Enter through the real chrome as it opens). The arrow keys
  and PgUp/PgDn move at once: Codex measured Down at 0.1 s then Enter at 0.6 s
  choosing "Not now". Esc and Ctrl+C answer "Not now" at once
  (`test_esc_answers_not_now_at_once`,
  `test_ctrl_c_answers_not_now_at_once_while_held`). A dialog the TUI's exit closes
  unanswered (a SIGTERM or SIGHUP) records nothing
  (`test_no_answer_keeps_nothing_and_says_nothing`,
  `test_a_dialog_the_tuis_exit_dismissed_is_no_answer`).
- "Skip this version" writes `skipped_version` into `update_check.json`; that
  version is never asked about or announced again, and a newer one asks
  (`test_a_skipped_version_never_asks_and_a_newer_one_does`,
  `test_skip_this_version_is_never_asked_again`). The cache rather than a setting
  (this lane's call): it is per-machine state about the feed that this module
  already owns, and a setting would put it in `/settings` and `settings.json`. The
  check now merges into that file instead of replacing it
  (`test_a_check_keeps_what_the_dialog_remembered`; it fails on `127b5ff1` with a
  `KeyError`). Each write goes through a temporary file of its own in the same
  directory, and versions compare PEP 440-normalised (`0.2.0-beta.1` is
  `0.2.0b1`) **(fix round 1, X12;** `test_two_writers_never_share_a_temporary_file`,
  `test_skip_and_not_now_compare_versions_as_releases`**)**.
- "Not now" writes `deferred` (version and time). The dialog does not ask again in
  this session (it asks once per launch) and, by NEVER NAGS, not about that version
  for one check interval (24 h; the lead's suggestion): those launches show the
  notice line, which names `aelix --update`. A clock that went backwards asks
  (`test_not_now_asks_again_after_one_check_interval_and_never_sooner`). **"Update
  now" writes the same record (fix round 1, verify T12 and F6c):** in round 1 a
  failed update asked again at the next launch, so "at most once a day per
  version" was not true; now a failure, a quit before the update ended or a "Not
  now" at D3's second question is followed by the line for a day
  (`test_a_failed_update_is_one_line_with_the_log_and_asks_nothing`).

### D3. "Update now"

- `install.sh` and `install.ps1`: D1's update runs in the background (lead's call):
  a process polled from the event loop, its output in `<agent dir>/update.log`
  (overwritten each run), a status line `⟳ Updating aelix to <v>… (log: <path>)`
  while it runs, and the session usable meanwhile (a turn ran during it in
  `test_update_now_installs_in_the_background_then_restart_reopens_the_session`
  and a `!` command in the live capture below). Safe while the session runs
  because the install line installs beside it and switches only once the new
  version works (ADR-0322). A quit while it runs leaves it running to its end
  (POSIX: a session of its own; Windows: a new process group), and aelix says so
  on stderr with the log's path once the TUI is gone (round 1's verify provoked it
  live, T7). **The download (fix round 1, verify F9):** the background run is
  `sh -c '"$@"; s=$?; rm -rf -- "$0"; exit "$s"' <dir> sh <file>` (PowerShell:
  `try { … } finally { Remove-Item … }`, which keeps `exit 3`'s status: measured
  with pwsh 7 on macOS), so once the installer has started, a quit leaves it
  running and the download is removed when it ends
  (`test_a_background_update_outlives_a_quit_in_its_own_session_and_removes_its_download`,
  which also pins the session of its own and the note for `after_run`; round 2's
  independent verify, live on macOS: gone about 5 s after the quit). A quit
  during the download starts nothing, and leaves the downloaded installer in
  `$TMPDIR/aelix-update-*` (Notes, known limits).
- On success (the launcher prints the release's version, D1): a second dialog says
  the new version takes effect after a restart and asks "Restart now" / "Later"
  (the maintainer's decision), behind any dialog open then
  (`test_the_restart_question_waits_behind_a_dialog_already_open`). "Later" says
  the next aelix started runs the new version; on Windows with the version
  pending (D1) it says `aelix` starts it once every aelix of the old version has
  ended **(fix round 1, X13)**. On failure: one line with the reason (the log's last
  line, or the download's error), the log's path only when this run wrote it
  **(fix round 1, X13;** `test_a_failed_download_names_no_log_it_did_not_write`**)**,
  and no dialog (`test_a_failed_update_is_one_line_with_the_log_and_asks_nothing`).
- `uv tool`, `pipx` and `pip` (POSIX): these replace the files of the environment
  the session imports from (ADR-0322's context, read from uv's source; not measured
  for these three), so "Update now" does not run them under the running session
  (this lane's call in round 1). **Fix round 1 (verify F4, Codex X7), the lead's
  call, answering the maintainer's "재시작할까요?" ("restart?"):** "Update now" on
  such an install first asks one more question in the same dialog system, "Close
  aelix to update it?": this install updates the files this aelix runs from, so
  aelix closes, runs the command in this terminal and opens this session again;
  "Update and restart" / "Not now". Only "Update and restart" closes the session.
  Why: in round 1 "Update now" closed the session at once, which nobody asked
  about, and a background run would rewrite the environment the session runs from,
  the failure #934 was about. Stdin and stdout are checked before anything closes:
  when either is not a terminal, nothing closes and the line names the command to
  run after quitting; `restart` checks again before it runs the update, and runs
  nothing without a terminal
  (`test_an_in_place_update_asks_once_more_before_it_closes`,
  `test_an_in_place_update_does_not_close_without_a_terminal`,
  `test_no_terminal_runs_no_in_place_update`; in the first implementation the update ran first
  and the terminal was checked after it). After the update, the session opens in
  the new version when the launcher reports it, else in what the launcher starts,
  and a line says the update did not install it
  (`test_an_in_place_install_updates_in_the_terminal_then_restarts_into_it`).

### D4. "Restart now"

- The TUI records the restart and ends as Ctrl+D ends it: at once when idle, and
  otherwise once no turn runs. **Fix round 1 (Codex X4):** "no turn" is the
  input loop's and any the harness runs (`AgentHarness.is_idle`), so an extension's
  `send_message(trigger_turn=True)` turn, which runs in a task of its own, is
  waited for too; idle is seen on two looks 50 ms apart, since such a task starts
  its turn on the loop's next pass (`test_restart_waits_for_the_answer_in_progress`,
  `test_restart_waits_for_a_turn_an_extension_started`; in the first implementation the EOF went
  in at once and the teardown aborted that turn). The answer is not stopped (Esc
  stops it as always). This lane's call: the quit path's `/quit` stops the answer,
  and a restart the user did not ask to cut short should not. A `/quit` or Ctrl+D
  typed while it waits ends aelix, and the restart still runs.
- **The editor's text (fix round 1, X3):** when the editor holds text once the
  session is idle, aelix does not restart and the text stays; the line says the new
  version starts the next time aelix starts, the "Later" line
  (`test_text_in_the_editor_holds_the_restart_back_and_is_kept`). Ctrl+D does not
  quit with text either; in the first implementation the restart did and the text was lost. For
  an in-place update the line says it was not installed and that `aelix --update`
  installs it after you quit.
- **A signal (fix round 1, verify F2):** a SIGTERM or SIGHUP drops a recorded
  restart and refuses later ones (`self_update.note_signal_exit`, called before
  the TUI's handler by the wrapper `run_tui` installs it in), so the signal ends aelix
  (`test_a_sigterm_after_restart_now_ends_aelix_and_restarts_nothing`,
  `test_a_signal_drops_the_restart_and_refuses_a_later_one`). In the first implementation the
  handler aborted the turn, the TUI exited 0 and `after_run` started the new aelix
  (live T8).
- `cli/entry.py`'s `main_sync` acts on it after `asyncio.run` returned, so the
  turn has settled, `session_shutdown` and the rest of the teardown have run and
  the terminal is restored (`test_main_sync_acts_on_the_restart_after_the_run_returned`).
  With no terminal left (stdin or stdout not a tty) it does not restart.
- **What the new aelix opens (fix round 1, X3, X5, verify F3).** Read from the
  runtime once the input loop has ended, not when "Restart now" was chosen
  (`self_update.settle_restart`): the session file then (a `/new` or `/resume`
  after the answer reopens that session), its cwd, and the model, provider and
  thinking level the session runs then (`--provider`, `--model`, `--thinking`).
  Round 1 dropped the three flags for the session's own record to restore, which a
  `--no-session` launch and a new session with no message yet do not have (live
  T9: `model: unknown` after the restart). A request that was never filled in (the
  input loop raised) is not acted on
  (`test_the_restart_reopens_the_session_and_model_the_tui_ended_on`,
  `test_the_restart_runs_the_model_and_thinking_the_session_has_now`,
  `test_an_unsettled_restart_never_runs`). With `--api-key` typed (before `--`) the
  launch's own `--model`, `--provider` and `--thinking` stay instead, since the key
  belongs to the model it was typed for (this lane's call). The rest of the
  launch's options are kept, except those that pick a session (`-c`, `-r`,
  `--session`, `--fork`, `--no-session`) or send a prompt (messages, `@file`s,
  everything after `--`) (`test_a_restart_keeps_the_options_that_configure_the_run`).
  A relative path in `--session-dir`, `--system-prompt-file`,
  `--append-system-prompt-file`, `--agent-file` or `--trust-extension-path`, and in
  `-e`, `--skill`, `--prompt-template` or `--theme` when that path exists from the
  launch's cwd, is made absolute against the launch's cwd, since the restart runs
  in the session's cwd (`test_a_relative_path_option_is_made_absolute_against_the_launch_cwd`).
  Then `--session <file>` when the session has a file on disk; an unsaved session
  (`--no-session`, or nothing written yet) starts a new one, and the dialog says
  which. `--no-session` is kept unless there is a file to open (a `/resume` from
  such a launch), so a restart does not start saving what the user chose not to
  (`test_with_no_saved_session_the_restart_opens_a_new_one`). It starts with the
  environment aelix was started with: taken before `load_dotenv`, so a cwd
  `.env`'s keys are loaded by the new aelix under its own admission rules
  (ADR-0203), never handed on as exported
  (`test_posix_execs_the_launcher_with_the_environment_aelix_started_with`).
- **Which launcher (fix round 1, X6).** D1's launcher, asked for its version again
  when the restart runs: one that no longer prints the release's version (switched
  back while the dialog was open) is not started, and the line names the command
  to run (`test_the_launcher_is_asked_its_version_again_when_the_restart_runs`).
  A printed command line is quoted and never shows an `--api-key` value
  (`test_a_printed_argv_is_quoted_and_never_shows_an_api_key`,
  `test_the_restart_line_when_the_launcher_is_gone_hides_the_key`).
- POSIX: `os.execve` of the launcher; after ADR-0322's switch it leads to the new
  version.
- Windows: `os.exec*` does not replace a console process (the parent exits and the
  shell reads the console alongside the child), so aelix starts the launcher, ignores
  Ctrl+C while it waits (the console's Ctrl+C reaches both), and exits with its
  status (`test_windows_starts_the_new_aelix_waits_and_ends_with_its_status`, with
  a stand-in `subprocess.call`). With ADR-0322's layout the launcher's junction
  switches at once, so the launcher starts the new version. When the switch is
  pending (D1), aelix starts the new version's own
  `%LOCALAPPDATA%\aelix\versions\<.pending>\aelix\Scripts\aelix.exe`, if its
  `--version` is the release's (`test_the_windows_pending_version_is_found`,
  `test_launcher_for_starts_the_pending_version_on_windows`). The old process
  waits as the child's parent, so the waiter switches after both end.

## Measurements

- Live, macOS 26.6.2 (this lane, 2026-12-02): `aelix --update` with the install
  method forced to `install.sh` in a scratch `HOME`, from an install of `v0.1.0`
  made there by `main`'s install line: it read the real feed, ran `main`'s
  install.sh with `AELIX_VERSION=v0.1.1`, and the scratch launcher's
  `aelix --version` went from `0.1.0` to `0.1.1` (evidence in the lane's
  `impl-124` directory). Not repeated in fix round 1.
- Live TUI captures at 120x40 in a pty (the live-check skill's capture script)
  with the install method, the feed and the installer stubbed in-process (a run
  from the worktree is a checkout): the dialog, keys typed as it opened dropped,
  "Not now" and the next launch's line, "Skip this version" and a silent next
  launch, the status line while a `!` command ran, the restart dialog, and the
  restart landing in the same session (`↻ Resumed session (1 messages)`, banner
  version from the stub's new version).
- Fix round 1, live on macOS with round 1's verify drivers (evidence in
  `.omc/specs/installer-batch-2026-12-02/fix-124-r1/`): Ctrl+C during
  `aelix --update` in a pty (`pty_ctrlc.py`), the stub installer's cleanup, then
  one line and exit 130; SIGTERM after "Restart now" during a real
  `openai/gpt-4.1-mini` turn (`t8.sh`); `--no-session` with a real model through
  the restart (`t9.sh`); the full flow (T1) and the `uv tool` flow with its second
  question (T6), each at 120x40.

## Notes

Known limits (the lead's triage of Codex's review, fix round 1):

- `uv tool`, `pipx` and `pip` updates are unpinned: the package manager picks the
  version, and the version is checked after the write. `UV_TOOL_DIR` in the
  environment decides which tool directory `uv tool upgrade` writes. Another live
  session sharing an in-place environment is not protected; only this session is
  closed.
- A background update that hangs runs until it ends: no time limit, as the
  install line itself has none, and none for a foreground installer.
- A quit while the background update is still downloading leaves the downloaded
  installer in `$TMPDIR/aelix-update-*`; nothing runs it (the lead's call after
  round 2's independent verify: narrowed, not fixed). `asyncio.run`'s teardown
  cancels the download's task before the download thread ends, and the clean-up
  callback (`self_update._discard_download`) skips a cancelled task. That verify
  measured it live on macOS (the file still there 6 s after the quit) and with a
  probe on Python 3.11, 3.12 and 3.14, where the first implementation left it
  too. The download is removed only when it arrives while the event loop still
  runs (`test_a_quit_during_the_background_download_runs_nothing_and_removes_it`).
- One skip record and one defer record, the newest answer only: a feed that rolls
  back to a version skipped before an answer to another one asks again.
- A terminal under 10 rows shows "Window too small", or the options with no body,
  and then no answer but Esc or Ctrl+C ("Not now") is taken.
- An extension that calls `self_update` or `update_check.check_for_update` itself
  bypasses the setting and offline gates, which are at the callers.
- `--update --help` and `--version --update` print the help or the version, and
  `--update --mode BAD` exits 1 on the parse error (D1).

## Not covered

- Windows is not run: the `install.ps1` command shape (pwsh 7 on macOS parsed it,
  nothing ran), the wait for the restarted aelix, Ctrl+C while it waits,
  `CREATE_NEW_PROCESS_GROUP` keeping a background update alive after aelix ends,
  the `finally` that removes its download under Windows PowerShell 5.1, and the
  pending-version lookup are code and stand-in tests only.
- `uv tool upgrade`, `pipx upgrade` and `pip install -U` were not run live; their
  restart path ran with a stand-in upgrade command.
- `-p`, `--mode json`, `--mode rpc`, ACP and a delegated child never fetch or ask:
  only the TUI starts the check (`tui/shell.py` `_start_update_check`, unchanged).
- SIGHUP from a real terminal close during a turn with a restart pending was not
  provoked; the handler is the SIGTERM one.
