# 0329. Saved sessions can be archived, moved to a trash and restored, and only `empty-trash` deletes

Status: Accepted (2026-12-16, #952). Amended 2026-12-27 (#956, #957, #962): one directory's sessions only, one id rule, and when a lock file left with no session in the archive or the trash is removed (the note before *Measured*; ADR-0330).
Date: 2026-12-16
Issue: [#952](https://github.com/handochan/aelix-ai/issues/952)
Relates: ADR-0328 (the same pickers and their list cache), ADR-0244 (the session
writer lock a move takes).

## Context

The owner (2026-12-16): "둘 다 고치세요 그리고 0.1.3에 resume 했을때 세션기록이 많으먼
엄청 느려지는 문제가있습니다. 이 문제를 다른 에이전트들은 어떻게해결했는지, 백업 혹은
삭제 기능 등의 추가도 고려주세요. 이것까지 0.1.3으로 반영하면될것같습니다"

On `45a7753e` aelix had no way to take a session out of `/resume`, `aelix -r` or
`aelix -c` short of deleting its file by hand under `~/.aelix/sessions/`.

What other agents do (`.omc/specs/resume-perf-2026-12-16/research-other-agents.md`,
read at pinned commits; the researcher measured nothing):

| Tool | Delete | Archive | Deleted automatically by default |
| --- | --- | --- | --- |
| pi | Ctrl+D in the picker, an inline "Delete session?"; the `trash` CLI, then `unlink` | not found | not found |
| Claude Code | `claude purge` (a whole project) | not found | yes, after 30 days (`cleanupPeriodDays`) |
| Codex | `codex delete`, with a prompt | `codex archive` / `unarchive` | not found |
| Gemini CLI | `x` in the browser, no question; `--delete-session` | not found | yes, after 30 days (`general.sessionRetention`) |
| opencode | a second key press; `opencode session delete` | yes | not found |

## Decision

### D1. Three places under one sessions root

```
<root>/<encoded cwd>/<file>.jsonl            the sessions every picker reads
<root>/.archive/<encoded cwd>/<file>.jsonl   archived: kept, out of the pickers
<root>/.trash/<encoded cwd>/<file>.jsonl     removed: recoverable until emptied
```

`<root>` is `~/.aelix/sessions` or `--session-dir` (`AELIX_CODING_AGENT_SESSION_DIR`).
Under the same root, a move is one `os.rename` on one filesystem. A dot name never
collides with an encoded working directory, which starts with `--`. The layout
mirrors the sessions' own, so a restore knows the way back. The moves are
`cli/session_archive.py`'s.

### D2. A move takes the file and its delegated agents' folder, or nothing

- The `<file stem>/` folder beside the file (a delegated agent's sessions) moves with
  it; when that folder's rename fails, the file is put back
  (`test_a_refused_folder_move_puts_the_file_back`). When putting it back fails too,
  `SessionSplitError` says where the file is, where the folder is and where the
  folder belongs: `aelix sessions` prints it and exits 1, and `/resume` takes the
  row out (the file has left the folder), says so on the status line and puts the
  whole message in the transcript after the picker closes
  (`test_a_split_move_says_where_each_part_is`,
  `test_a_split_move_exits_1_and_says_where_each_part_is`,
  `test_a_split_move_takes_the_row_and_tells_the_transcript_where_each_part_is`; the
  refusals are simulated `PermissionError`s). On `94906c35` the put-back's own
  `PermissionError` came out of the command.
- The session's writer lock and the target's are taken before the checks and held
  through both renames (`test_both_writer_locks_are_held_through_every_rename`), and
  each lock is let go before `move` returns, not left to the garbage collector
  (`test_every_lock_a_move_takes_is_let_go_before_it_returns`). So an aelix that has
  the session open refuses it ("it is open in another aelix process"), one that opens
  it meanwhile waits and is told it is open elsewhere
  (`test_a_session_open_in_another_aelix_is_not_moved`), and two moves to one name,
  the same session restored from the archive and from the trash, cannot both pass
  the checks: the second is refused, "a session of that name in the sessions is open
  or being moved" (`test_two_restores_to_one_name_move_only_one`, the second started
  from inside the first's rename; on `94906c35` it passed and the first's rename
  replaced it); its full sentence says "open in another aelix process or being moved
  by one". The `<file>.lock` sidecars stay where they are, as every writer
  leaves them (`session_lock.py`). Since the target's lock is taken before the
  checks, a refused move also leaves a `<name>.jsonl.lock` in the archive or the
  trash for a session that never arrived there, and the bucket folder it made
  (measured on POSIX by the round 2 verify: an archive refused because a folder of
  the session's name was there). A later move reads only the `.jsonl` and the
  folder, so the sidecar changes no outcome; on Windows the lock file is removed on
  release (not measured there). Taking the lock after the checks would reopen the
  race above, so the sidecar is a known limit. A lock that cannot be taken says why
  (`test_a_writer_lock_that_cannot_be_taken_says_so`).
- A session one of whose delegated agents' sessions is open elsewhere is refused,
  "one of its delegated agents is open elsewhere"
  (`test_a_session_whose_delegated_agent_is_open_is_not_moved`). Each of those locks
  is taken and let go at once, not held: Windows will not rename a folder with a
  file open in it, and a held lock is an open file.
- Nothing in the target is ever replaced: the move is refused when any part exists
  there, the file, the folder, or a symbolic link of either name, even a dangling one
  (`os.path.lexists`; `test_a_file_already_in_the_target_is_never_overwritten`,
  `test_a_delegated_agents_folder_in_the_target_is_never_overwritten`,
  `test_a_dangling_link_at_the_target_is_never_replaced`,
  `test_a_folder_in_the_target_is_refused_when_the_session_has_none`; the last two
  moved on `94906c35`).
- A rename the OS refuses (on Windows, a file another program holds open) moves
  nothing and says so; tested with a simulated `PermissionError`, not run on Windows
  (`test_a_move_the_os_refuses_moves_nothing`).
- Only a `.jsonl` file in one of the three places of the root is moved
  (`test_only_a_session_under_the_root_is_moved`).

### D3. `/resume` archives with ^X and removes with ^D, after a question

| Key | Does |
| --- | --- |
| ^X (Ctrl+X) | archives the highlighted session |
| ^D (Ctrl+D, pi's delete key) | moves it to the trash |

The help line names them:
`↑/↓ move · type to filter · Enter select · ^X archive · ^D remove · Esc cancel`
(78 cells, the picker's widest rule). The key replaces it with the question
("Archive this session? Enter yes · Esc no"), padded to the same width so the frame
does not narrow while it asks: in the first pty capture, unpadded, its rules went
from 78 cells to 44 and 50 and back; padded, all seven frames read had 78-cell rules. Enter does
it; Esc or Ctrl+C keeps the row and the picker; every other key is ignored until
then, as in pi's selector. A done action takes the row out in place, the cursor on
the row that followed (the row above, for the last one); the picker closes when no
row is left. A refusal leaves the row and puts one short line on the picker's
status line ("Not archived: it is open in another aelix process"); the line is about
that row, and goes when the cursor leaves it or the next question asks
(`test_a_refusal_goes_when_the_cursor_leaves_its_row`,
`test_a_refusal_goes_when_the_next_question_asks`; on `94906c35` it stayed). After
the picker closes, the transcript gets one line per action with the command that
undoes it:
`Archived · aelix sessions restore e86bb89a · now  alpha topic: release notes draft`.
`/resume` opened again does not list what was moved
(`test_resume_opened_again_does_not_list_what_it_moved`). The session this TUI has
open is not in the list (`/resume` excluded it before this change); it is now
judged by the file (`os.path.samestat`, `session_labels.without_file`), so the same
file named through a symbolic link is left out too
(`test_resume_leaves_out_the_open_session_reached_through_a_link`; listed on
`94906c35`). The keys are an `own`-only `actions=` of `AelixTUIContext.select`
(`tui/picker_actions.py`), bound after the picker's own keys so that while it asks
they take Enter, Esc and the rest from them.

WHY NOT CTRL+A. It is GNU screen's default prefix and a common tmux one, and a
multiplexer takes its prefix before aelix sees it, so under one the key would do
nothing. Ctrl+X starts nine of prompt_toolkit's default emacs sequences, which could
have held the key for the Application's `timeoutlen` (1 s); measured with the pipe
input of the tests, Ctrl+X, Ctrl+A and Ctrl+D each reached the question 0.006 s after
their byte was sent (`ctrl_x_delay.py`, `ctrl-x-delay.txt`), so they do not.

### D4. The `aelix -r` menu gets no keys

It prints a numbered list on stderr and reads one line with `input()`; there is no
highlighted row to act on, and a grammar of typed commands would be a second
interface for what D5 does from the same shell. (The lane's call.)

### D5. `aelix sessions`

A fifth root command (`ROOT_COMMANDS` in `cli/args.py`), dispatched before the
agent's flag parser as `aelix status` is, its own arguments, `-h`/`--help`, exit 2
for a usage error with the usage on stderr (`cli/sessions_command.py`). It acts on
the sessions of the directory it runs in:

| Command | Does |
| --- | --- |
| `aelix sessions [list] [--archived \| --trash \| --all]` | every session file of this directory, newest used first, a launch quit before its first prompt included as `(no messages)` |
| `aelix sessions archive <id>...` | to the archive |
| `aelix sessions remove <id>...` | a session or an archived one to the trash |
| `aelix sessions restore <id>...` | an archived or trashed one back |
| `aelix sessions prune --older-than DAYS (--archive \| --remove) [--dry-run] [--yes]` | the sessions last used more than DAYS ago; lists them, then asks |
| `aelix sessions empty-trash [--yes]` | deletes this directory's trash, after a question |

`<id>` is an id (taken over a longer id it starts,
`test_an_exact_id_is_taken_over_a_longer_one_it_starts`), a prefix of one (refused
when it names two), or the path of a `.jsonl` file (a file in the working folder
named like the id is not taken for it,
`test_an_id_is_not_read_as_a_path_unless_it_names_a_session_file`). `prune` and
`empty-trash` ask on a terminal; with nobody to ask and no `--yes` they exit 2 and
move or delete nothing (`test_prune_with_nobody_to_ask_and_no_yes_moves_nothing`,
`test_empty_trash_asks_and_only_then_deletes`).

"Last used", for `prune`, is the later of the session's recorded activity (the newest
entry timestamp, then `created_at`, then the file's mtime, as the pickers order by)
and its file's mtime. The recorded activity alone can be too old: a last record torn
by a crash or longer than the tail window hides the newest timestamp, and every
append moves the mtime (`test_prune_keeps_a_session_written_since_its_last_recorded_activity`,
moved on `94906c35`). An epoch of 0 is a time
(`test_prune_takes_a_session_last_used_at_epoch_zero`, kept on `94906c35`), and
a session a day past the cutoff is taken and one a day short of it is kept
(`test_prune_takes_a_session_a_day_past_the_cutoff_and_not_one_a_day_short`; the
round 2 verify measured 60 seconds either side the same way).
Each session is checked again just before its move, and one used while the
question was up is skipped with "Skipped, used since it was listed: <path>"
(`test_prune_skips_a_session_used_while_it_asked`, moved on `94906c35`).

`empty-trash` deletes the files its question counted, not the trash as it is after
the answer (`test_empty_trash_deletes_only_what_it_asked_about`; on `94906c35` a
session trashed while it asked was deleted unseen). It never deletes through a
symbolic link: a file, its delegated agents' folder, the trash folder or `.trash`
itself must resolve to `<root>/.trash/<folder>/<name>`
(`test_empty_trash_never_enters_a_trash_folder_that_is_a_link`,
`test_empty_trash_does_not_follow_a_trash_folder_that_is_a_link`; on `94906c35` the
session behind a linked trash folder was deleted). A session open elsewhere, one with
a delegated agent open elsewhere, and a file or folder the OS will not delete are
left; each is named on stderr and the exit is 1
(`test_empty_trash_says_what_it_could_not_delete`,
`test_empty_trash_leaves_a_session_whose_delegated_agent_is_open`,
`test_empty_trash_exits_1_and_names_a_folder_it_could_not_remove`; on `94906c35` a
folder's removal errors were ignored and it exited 0).

It runs on an install without the `tui` extra, where a headless `-p` or RPC host
keeps its sessions: the labels it shares with the pickers fall back to Unicode's
East Asian Width when prompt-toolkit is not importable (`_plain_cells`, equal to
`get_cwidth` on the 14 strings of
`test_the_width_without_the_tui_extra_is_prompt_toolkits`); a child interpreter
that cannot import prompt-toolkit, rich or wcwidth lists, prunes and restores
(`test_the_command_runs_on_an_install_without_the_tui_extra`).

### D6. Nothing is deleted automatically

`empty_trash` is the only function in `session_archive.py`, `sessions_command.py`
and `picker_actions.py` that calls a delete (`test_only_empty_trash_deletes`), and
only `aelix sessions empty-trash` calls it, after its question. No listing, launch,
setting or picker removes a file; `remove` keeps the bytes
(`test_remove_moves_to_the_trash_and_keeps_the_bytes`).

### D7. Archived and trashed sessions are out of every "pick a recent session" path

Swept on this change:

| Path | Reads | Sees `.archive/` or `.trash/` |
| --- | --- | --- |
| `/resume`, `aelix -r` | `repo.list(cwd)`: `*.jsonl` directly in `<root>/<encoded cwd>/` | no |
| `aelix -c` | `find_most_recent(cwd)`: the same folder | no |
| `aelix -r <id>`, `--session <id>`, `--fork <id>` | `repo.list(cwd)`, then `repo.list()`: `*.jsonl` directly in each folder directly under the root; `.archive/` and `.trash/` hold only folders | no |
| `aelix --session <path>`, `--fork <path>` | that file | yes, by its path |
| RPC `switch_session` | the path it is given | yes, by its path |
| RPC session list | none exists (#290 is open) | - |
| aelix-server | creates sessions only | - |
| aelix-acp | not in this repository | not checked |

Pinned by `test_a_moved_session_is_out_of_every_recent_session_path` for both places.

## Open question: a retention period

Claude Code and Gemini CLI delete sessions after 30 days by default; pi, Codex and
opencode do not (table above). Whether aelix should, and with which default, is the
maintainer's to decide; this ADR adds none, and `prune` is the manual form of it.

## Rejected

- **The OS trash** (pi's `trash` CLI). Its location and its restore differ by
  platform and need a tool aelix does not ship; `aelix sessions restore` needs a
  place it knows.
- **`unlink` from the picker** (pi's fallback, Gemini's `x`). A key press would be
  the only step between a session and its loss.
- **Moving the lock sidecar.** `session_lock.py` keeps the sidecar on disk on
  purpose: moving or unlinking a path other processes coordinate on is how mutual
  exclusion is lost.
- **Keys in the `aelix -r` menu** (D4).

## Known limits

- `aelix sessions` acts on one directory's sessions; another directory's session is
  reached by its path (`restore <path>`), or by running it there.
- The trash has no size or age limit; it grows until `empty-trash`.
- `aelix sessions list --archived` writes the list cache (ADR-0328) into the archive
  folder it lists, as the pickers do in theirs.
- On Windows a session another program holds open cannot be moved; the refusal is
  tested with a simulated error only.
- A session open in `aelix-server` is not detected, and can be moved while it is
  written: `aelix-server` creates its session with `repo.create` and never calls
  `set_writer_lock` (`aelix_server/rpc_ws.py`, read, not run). The same holds on a
  filesystem without file locks, where the lock degrades and holds nothing
  (`SessionWriterLock.degraded`).
- A delegated agent's session opened between the check and the folder's rename can
  be moved under its writer (D2: those locks are not held).
- Recorded, not fixed (fix round 1): a working-directory folder that is a symbolic
  link into `.archive/` or `.trash/`, and a `.jsonl` placed directly in `.archive/`,
  are seen by the recent-session scans; `/a/b-c` and `/a-b/c` share one encoded
  folder (the repository's encoding, before this change), so `list`, `prune` and
  `empty-trash` act on both projects' sessions; `aelix -r <id>` takes the first
  prefix match over an exact id (the startup resolver, before this change).

## Note (2026-12-27, #956, #957, #962): three of the known limits are gone

[ADR-0330](0330-a-directory-has-only-its-own-sessions-in-a-shared-folder-and-an-id-names-one-session-or-is-refused.md)
changes what this ADR recorded as limits:

- Every command here acts on the sessions of the directory it runs in, not on those of
  another directory whose folder has the same name (`/a/b-c` and `/a-b/c`). `list` and
  `empty-trash` say how many they left out. `prune` and `empty-trash` ask whose a session
  is again just before they move or delete it (#957).
- `aelix -r <id>`, `--session <id>` and `--fork <id>` resolve an id with the function
  `aelix sessions` uses: the exact one first, and several matches refused (#956).
- D2's "The `<file>.lock` sidecars stay where they are" holds for the sessions' own folder.
  In the archive and the trash a refused move and a move out remove the sidecar of a
  session that is not there, with its lock held, and `empty-trash` removes those left over
  (#962). It needs filelock 3.30.0 or later; ADR-0330 D3 has the measurement, and why
  "Moving the lock sidecar" stays rejected. `empty_trash` had unlinked a deleted session's
  sidecar after releasing its lock, which let two processes hold one lock.
- D6's `empty_trash` is still the only function that deletes a session. Two more in
  `session_archive.py` call a delete, for such a sidecar and for a folder with nothing but
  its list cache (`test_only_empty_trash_deletes`).

## Measured

- The real TUI in a pty at 120x40 (`tui_capture.py`, scratch HOME, three seeded
  sessions, one held open by a second process with `SessionWriterLock`), `^X` Enter,
  `^D` Enter, `^X` Enter on the held one, Esc: the first went to `.archive/`, the
  second to `.trash/`, the held one stayed and the status line read "Not archived:
  it is open in another aelix process"; the frames read at each step are in
  `.omc/specs/release-013/951-952/evidence/live/tui-picker/snaps.txt`.
- `aelix sessions list --all`, `restore`, `empty-trash` (exit 2 with no terminal),
  `empty-trash --yes` in the same scratch: `cli.txt` there.
- On `45a7753e`, `test_session_archive_952.py` and `test_sessions_command_952.py`
  are not collected (their modules do not exist), and the 16 tests of
  `test_resume_picker_actions_952.py` fail: the `/resume` ones resume the highlighted
  session when ^X and Enter are pressed (`base-tests-952.txt`).
- String-replacement mutants of the changed lines of `session_archive.py`,
  `sessions_command.py`, `picker_actions.py`, `context.py` and `shell.py`, run against
  the three test files above and `test_root_command_routing.py`: 47 of 49 fail a test.
  The two that pass change a fallback no real session reaches (a session with no
  activity, creation time or mtime is never pruned) and a clamp of a cursor index the
  picker keeps in range (`.agents/skills/aelix-tests-that-bite/scripts/mutants.py`,
  `spec-952.json` in the evidence folder).

Fix round 1 (in `.omc/specs/release-013/951-952/fix-r1/`):

- The real TUI in a pty at 120x40, three seeded sessions, the newest held open by a
  second process (`live/picker/snaps.txt`): `^X` Enter on it put "Not archived: it is
  open in another aelix process" on the status line; Down took it away and Up did
  not bring it back; refused again, `^D` asked "Move this session to the trash?" with
  no refusal under it.
- `aelix sessions` in a scratch home (`live/cli.txt`): with the trash folder replaced
  by a link to another folder holding a session file, `empty-trash --yes` said the
  trash is empty and the file behind the link was still there; with the real folder
  back, it deleted the one trashed session.
- On round 0's head `94906c35`, 26 of the 120 tests then in the three test files
  fail, each one this round added or changed (`bite-952-on-94906c35.txt`). The round's
  new tests that pass there are guards: those written for round 0's surviving
  mutants arch-7, cmd-4, cmd-11, cmd-12 and cmd-19, `/resume` opened again after a
  move, and a linked delegated agents' folder moving as a link
  (`bite-step234-on-94906c35.txt`, where the linked-folder `empty-trash` test fails).
- String-replacement mutants of the lines the round changed in `session_archive.py`,
  `sessions_command.py`, `picker_actions.py`, `context.py` and `session_labels.py`,
  against the three test files (`mutants/spec-952-r1.json`): 29 of 32 fail a test. Two that
  passed (a move leaving a linked delegated agents' folder behind, `empty-trash` not
  stopping at a linked one) fail tests added for them (2 of 2,
  `mutants/spec-952-r1-survivors.json`). The third drops a recorded activity of epoch 0 from
  the later-of-two. While the file's mtime can be read that changes no answer: the
  mtime is the other value, and an activity of 0 is the later one only when the mtime
  is before 1970, when both are before any cutoff. When the mtime cannot be read (the
  file went between the listing and the check), the code counts the session as last
  used at the epoch and the mutant as never; no test sets that up. Round 0's six that passed in the review (a lock error read as
  "open elsewhere", a lock left to the garbage collector, `--archive` accepted by
  `list`, a non-session path taken for an id, a prefix taken over an exact id, a
  cutoff a day late) fail a test now (6 of 6, `mutants/spec-952-v1-survivors.json`).
- The round 2 verify flipped each guard, comparison, early return and except clause
  of the round's product lines (its own spec). Two that passed fail tests added for
  them in the narrowing that followed (no round 3): `empty-trash` keeping the
  session's lock after the delete, and when a delegated agent is open
  (`test_empty_trash_lets_go_of_every_lock_it_took`, 2 of 2). Four still pass, and
  are untested lines: the picker's "Archived" line staying when the cursor moves
  after a move (`picker_actions.py`), a session whose times cannot be read (its file
  went after the listing) tried and refused rather than "Skipped" (`prune`), an
  open session behind a delegated agents' folder that is a link refusing the move,
  and the listing's stat fallback for an open file that is not listed anyway.
