# 0328. A resumed transcript paints its last 100 messages, and the resume pickers cache each file's row facts

Status: Accepted (2026-12-16, #951)
Date: 2026-12-16
Issue: [#951](https://github.com/handochan/aelix-ai/issues/951)
Relates: ADR-0319 (completed thinking on replay), ADR-0329 (archive and remove,
the same pickers).

## Context

The owner (2026-12-16): "둘 다 고치세요 그리고 0.1.3에 resume 했을때 세션기록이 많으먼
엄청 느려지는 문제가있습니다. 이 문제를 다른 에이전트들은 어떻게해결했는지, 백업 혹은
삭제 기능 등의 추가도 고려주세요. 이것까지 0.1.3으로 반영하면될것같습니다"

Measured on `45a7753e` on the lane's macOS machine with the lead's pty driver
(`time_tui.py`, 120x40, a synthetic session from `gen_session.py` of N turns, four
entries a turn, three runs each; raw rows in `results-base.jsonl` in
`.omc/specs/release-013/951-952/`):

| Session | Opened at startup (`--session`) | Opened through `/resume` | Bytes written to the terminal |
| --- | --- | --- | --- |
| 50 turns, 200 entries | 0.74-0.76 s | 0.31-0.32 s | about 213 KB |
| 200 turns, 800 entries | 1.58-1.62 s | 1.13-1.20 s | about 837 KB |
| 800 turns, 3,200 entries | 5.09-5.25 s | 4.46-4.55 s | about 3.33 MB |

Every message since the last compaction was rendered, each rendered block was one
`console.print`, and so one terminal write: a cProfile of the 3,200-entry startup
counted 4,854 `TextIOWrapper.write` calls and 3.29 s of 8.86 s profiled in markdown
rendering (`base-prof-800-startup.txt`; 308 writes for 200 entries).

The `/resume` list read the files too. `time_picker2.py` runs the pickers' whole
pipeline (list, `-c`'s conversation check, order, labels) in a new process: a
folder of 300 sessions of 1,222,317 bytes took 1.67-1.71 s, 1.64 s of it the labels,
because the saved name of a file over 1 MiB was found by decoding the whole file;
a folder of 200 sessions of 249 KB took 0.27 s, 0.22 s of it the conversation check
(`base-picker.log`, `base-picker-small.log`). Both on every listing.

What other agents do (`.omc/specs/resume-perf-2026-12-16/research-other-agents.md`,
read at pinned commits; the researcher measured nothing):

| Tool | Painted on resume | Listing |
| --- | --- | --- |
| pi | the active branch since the last compaction, all of it | every file read, ten at a time |
| Claude Code | since the last compaction, with a notice for unloaded earlier messages | stat first, details filled in |
| Codex | 5 turns or 100 items, a row cap (1,000 rows when the terminal is unknown), older pages on demand | a SQLite state database |
| opencode | 20-message pages, a 40-entry tail | SQLite |
| Gemini | the whole history | every file read |

aelix already painted only the active branch since the last compaction
(`build_display_messages`), as pi does. This ADR adds Codex's and opencode's half: a
bounded tail with the rest on request.

## Decision

### D1. A repaint paints the newest 100 messages

Every repaint of a loaded session paints at most the newest `RECENT_MESSAGES` (100)
of the messages since the last compaction on the active branch that the replay draws
(`tui/transcript_view.py`). A message that draws nothing (a `display: false` custom
message, a user message with no text, an assistant message with no thinking, text
or tool call that did not fail, a tool result with no text whose tool has no
extension view) is neither painted nor counted: `draws` follows
the replay's own gates, checked against a real `EventRenderer` replay of each kind
(`test_draws_follows_the_replay_gates`). The replay draws an extension's
tool-renderer-desc view before it skips an empty result, so `draws` asks the
renderer's lookup: on `582b7031` the filter dropped such a result and its box did not
come back on any repaint, which 0.1.2 drew (round 2 verify, pyte over the real
`run_tui`; `test_draws_counts_an_extension_view_of_an_empty_result` and
`test_an_extension_view_of_an_empty_result_is_repainted`). And a session of one prompt and 100 hidden
custom messages opens on "Resumed session (1 messages)" with no "not shown" line
(`test_messages_that_never_draw_are_not_counted_or_shown`, pyte over the real
`run_tui`). The paths, swept on `45a7753e`:

| Path | Before | Now |
| --- | --- | --- |
| `/resume` (`_resume_session`) | every message | the newest 100 (`test_resume_paints_the_newest_100`) |
| The startup paint of `-c`, `-r`, `--session` and `--fork` | every message | the newest 100 |
| `/import`, `/fork`, `/clone` (`_replay_after_swap`) | every message | the newest 100 (`test_import_fork_clone_repaint_paints_the_newest_100`) |
| `/tree` | the parent-session lineage, no transcript | unchanged |
| `/compact`, `/new`, `/clear` | no repaint (`/new` and `/clear` clear) | unchanged; after each, `/history` counts from the branch as it is (D2) |
| An extension's `ctx.switch_session`, `new_session`, `fork`, `navigate_tree` | the runtime only, no repaint | unchanged; after each, `/history` counts from the branch as it is (D2) |
| RPC `switch_session`, `get_messages`; `-p`; `--mode json` | no terminal transcript | unchanged |

WHY MESSAGES. The cut is chosen before anything is rendered, so it costs nothing on
a session of any length; a row budget would have to render to count. A message's
rendered height varies, so the bound is set from a measurement of rows: rendering N
messages of the 3,200-message synthetic session in process at 120 columns
(`bound_measure.py`, `bound-measure.jsonl`):

| N | Render time | Bytes | Rows |
| --- | --- | --- | --- |
| 50 | 0.027 s | about 49 KB | 524 |
| 100 | 0.051 s | about 96 KB | 1,025 |
| 200 | 0.103 s | about 191 KB | 2,050 |
| 3,200 (all) | 1.838 s | about 3.06 MB | 32,800 |

WHY 100. 100 messages filled 1,025 rows, about Codex's 1,000-row scrollback cap for a
terminal it does not know (`resize_reflow_cap.rs` in the research); a 62-message
real session (2.46 MB, mostly tool results) filled 456 rows. The bound is in messages,
so one very long message is not cut: its rows are all painted.

### D2. One line says what is left out, and `/history` shows it

Above a cut transcript one dim line says how many earlier messages are not shown and
how to see them, and the marker under it names the cut:

```
⋯ 3,100 earlier messages not shown · /history shows 100 more, /history all shows all
…
↻ Resumed session (3,200 messages, the last 100 shown)
```

`/history` repaints with 100 more earlier messages, `/history all` with all of them;
each clears the screen first and ends with `↺ Transcript repainted (N of M messages
shown)`. With nothing left out it says so; any other argument prints its usage
(`test_bounded_resume_951.py`, pyte over the real `run_tui`). During a turn the input
refuses it like `/clear`, with "it clears the screen the answer is being written to"
under the input (`_MID_TURN_REFUSED`, `test_history_says_why_it_waits_for_the_turn`
in `test_mid_turn_commands_701.py`), and `Transcript.history` refuses it again if it
is reached, as it does with no session
(`test_history_clears_repaints_and_refreshes_and_waits_for_the_turn`).

WHAT IS ON SCREEN. Each paint records the session it painted (its file, or the
object when it has none) and the ids of the display entries of the branch it
painted (`TranscriptView`). `/history` reads the branch again and counts as on
screen only what the record says was painted of it: while the branch is the
recorded one plus newer messages (a turn), the painted ones and the newer ones; when
it is another session or its entries no longer start with the recorded ones, none.
`/clear` and `/new` record that none is. So a bare `/history` paints the newest
(on screen + 100) of the branch as it is, capped at its total, and `/history all`
all of it, with a true count line, after each of these (pyte over the real
`run_tui`, a turn in between to make the change; each fails on `94906c35`):

| What happened since the paint | Test | On `94906c35` |
| --- | --- | --- |
| A compaction (5 messages after it) | `test_history_after_a_compaction_paints_the_branch_since_it` | "0 of 5 messages shown" |
| An extension's `switch_session` to a 300-message session | `test_history_after_an_extension_switch_paints_the_newest_of_that_session` | "250 of 300" |
| `navigate_tree` to a sibling branch of 230 | `test_history_after_navigating_to_a_sibling_paints_the_newest_of_it` | "180 of 230" |
| `/clear`, then `/history all` (4 messages) | `test_clear_then_history_all_repaints_what_was_cleared` | "Every message since the last compaction is on screen already." |
| `/clear`, then `/history` (250 messages) | `test_clear_then_history_paints_the_newest_100` | "200 of 250" |

`/new` records an empty view, so a `/history` after it has nothing to add
(`test_history_after_new_has_nothing_left_out`).

### D3. `resumeTranscript` repaints everything

`resumeTranscript` in the global settings is `"recent"` (the default) or `"all"`;
`/settings` has a **Resumed transcript** row for it. It is read at each repaint, so a
change applies to the next `/resume` without a restart.

### D4. Display only

The cut is applied after `build_display_messages`, on what is painted. The harness
still builds each request from `session.build_context()`; the session file,
`/export`, compaction, `/tree` and `get_messages` are not touched.
`test_the_next_request_after_a_bounded_resume_carries_every_message` resumes a real
JSONL session of 250 messages under a real `AgentHarness`, checks the paint was
bounded to 100, and checks the next request carried all 250 and the new prompt.

### D5. A few writes

`EventRenderer.replay(messages, one_commit=True)` commits a chunk's blocks as one
Rich `Group`, so the pump prints it with one `console.print`, one console write; a
repaint commits the line of D2, then one chunk per 100 messages (`REPAINT_CHUNK`),
yielding to the loop between chunks as #165's chunking did. One console write is one
terminal write on POSIX (the counts under Measured are macOS); on Windows Rich splits
a write of over 8,192 characters at line ends (`Console._write_buffer` in
`rich/console.py`, read, not measured). The bytes are those of the per-block commits
(`test_one_commit_replay_prints_what_the_per_block_replay_printed`, a truecolor
`StringIO` console). The other callers of `replay` keep one commit per block.

### D6. The pickers cache each file's row facts

`/resume` and the `aelix -r` menu build each row from four facts: whether `-c` would
continue the session, its saved name, its first user message and its last activity.
`cli/session_index.py` keeps them in `.aelix-list-cache.json` in the session folder,
by file name, under the file's `(inode, size, mtime_ns)` taken before the facts were
read (`session_labels.with_conversation`):

- An unchanged file's four facts are not read again; a file that changed in any of
  the three is (`test_a_second_listing_reads_no_session_file`,
  `test_a_changed_file_is_read_again`, and one row each that changes only the
  inode, only the `mtime_ns` or only the size,
  `test_each_part_of_the_identity_alone_makes_the_file_read_again`). The file is
  still opened: `JsonlSessionRepo.list`, which both pickers call first, reads every
  file's header line, and `/resume`'s detail panel reads the highlighted row's tail.
  A file edited in place to the same size within the same `mtime_ns` keeps the facts
  cached before the edit.
- The name ends in `.json`, not `.jsonl`; `JsonlSessionRepo.list`, `find_most_recent`
  and `--resume <id>` read `*.jsonl` only.
- It is written to a temporary file in the same folder and moved over the old one
  with `os.replace`. Two processes listing at once each write a whole file and the
  later one wins. A write that fails (a read-only folder; Windows refusing to replace
  a file another process holds open, simulated in
  `test_a_cache_write_that_fails_keeps_the_listing_and_leaves_no_temp_file`) is
  dropped, and the listing is right without it.
- The cache never fails a listing: it is written with every non-ASCII character
  escaped (`json.dumps(ensure_ascii=True)`), so a lone surrogate in a first message or
  a name (what `aelix -p` stores from an argv byte that is not UTF-8 on POSIX) lists,
  is cached and lists again with the same label
  (`test_a_lone_surrogate_in_a_row_lists_and_is_cached`, `UnicodeEncodeError` from
  `save` on `94906c35`), and any error while reading or writing it drops the cache for
  that listing (`test_a_corrupt_or_foreign_cache_is_ignored_and_replaced[too-deep]`,
  a nested array that raised `RecursionError` on `94906c35`;
  `test_a_cache_that_cannot_be_written_for_any_reason_is_dropped`, a `ValueError`).
- A file that is not JSON, of another `version`, or with an entry of the wrong shape
  is ignored, whole or entry by entry, and rewritten.
- An entry is dropped when its file is neither listed nor on disk; the session
  `/resume` leaves out because it is open keeps its entry. A listing that finds no
  session neither reads nor rewrites the cache, so its entries stay until a listing
  with a session in it.
- A name or first message is kept cleaned as the row cleans it and cut to 1,024
  codepoints.

A file over 1 MiB (`_CONVERSATION_SCAN_MAX_BYTES`, which already stopped `-c`'s check
from decoding it) is no longer decoded for its name: `_scan_name` reads the file and
decodes, newest first, only the lines holding `"session_info"` with the storage's own
line decoder, and the first that is a name record answers.

## Rejected

- **A row budget instead of a message count.** It must render to count; the
  3,200-message session renders in 1.84 s before anything is cut.
- **Loading earlier pages into the scrollback on scroll** (Codex's PR #36951).
  aelix writes its transcript into the terminal's own scrollback, which cannot be
  prepended to; `/history` repaints instead.
- **A SQLite index** (Codex, opencode). One JSON file per folder answers the four
  facts, needs no schema, and goes wherever the folder goes (a custom
  `sessions_root`, a test's `tmp_path`).
- **One cache for all folders under `~/.aelix/agent/`.** It would outlive a folder
  that is moved or removed, and a listing reads one folder.

## Known limits

- One message longer than the screen is painted whole (D1).
- `/history all` on 3,200 messages renders all of them, as every repaint did before.
- For a file over 1 MiB, the name differs from the whole decode's in three cases:
  a name record orphaned by a corrupt line before it still names the row (reopening
  drops it, `test_resume_session_names_417.py` tests this on smaller files), a
  record whose type is spelled with JSON escapes does not name it (aelix never
  writes one), and a file with bytes that are not UTF-8 is named by its last valid
  record, though reopening it fails.
- Two processes listing the same folder at once can each write the cache; the
  later write wins and what the other read is read again next time.
- A file edited in place to the same size within the same `mtime_ns` shows the
  facts cached before the edit until it changes again (D6).
- A byte that is not UTF-8 in the first read buffer of a session file makes
  `JsonlSessionRepo.list` raise `UnicodeDecodeError` (its header read decodes up to
  one buffer past the header line, `LocalFileSystem.read_text_lines`), so `/resume`
  and `aelix -r` fail for that folder. Not this change's: `probe_bad_utf8_header.py`,
  a 0xE9 byte in the second line 331 bytes into the file, raised it on `45a7753e`
  and on this branch alike (`fix-r1/` in the evidence folder).

## Measured

Base `45a7753e` against this change, on the lane's macOS machine, the lead's
`time_tui.py` in a pty at 120x40, the same command on both sides, three runs each
(`results-base.jsonl`, `results-head.jsonl` in `.omc/specs/release-013/951-952/`).
"Startup" is `--session <file>` to the `Resumed` line; "`/resume`" is the pick to the
`Resumed` line:

| Session | Startup, base | Startup, now | `/resume`, base | `/resume`, now | Bytes written, base | now |
| --- | --- | --- | --- | --- | --- | --- |
| 200 entries | 0.74-0.76 s | 0.67-0.76 s | 0.31-0.32 s | 0.18-0.21 s | about 213 KB | about 109 KB |
| 800 entries | 1.58-1.62 s | 0.71-0.72 s | 1.13-1.20 s | 0.21-0.22 s | about 837 KB | about 109 KB |
| 3,200 entries | 5.09-5.25 s | 0.78-0.81 s | 4.46-4.55 s | 0.25 s | about 3.33 MB | about 109 KB |
| A real session, 63 entries, 2.46 MB | 0.61 s; 0.62-0.73 s | 0.72-0.75 s; 0.62-0.63 s | not run | not run | about 51 KB | about 51 KB |

The real session has 62 messages, under the bound, so both sides paint all of it. Its
first figure on each side is from the matrix runs, which ran base and head at different
times; the second is from three more runs with base and head interleaved
(`results-base2.jsonl`, `results-head2.jsonl`), which show no difference. Terminal
writes at startup (cProfile,
`TextIOWrapper.write` calls, `head-prof-800-startup.txt`): 4,854 before and 8 after
for 3,200 entries, 308 before and 8 after for 200.

The pickers' pipeline (`time_picker2.py`, a new process each run, three runs;
`picker-matrix.jsonl`). "First" is a listing with no cache file, "again" the next one:

| Folder | Base, every listing | Now, first | Now, again |
| --- | --- | --- | --- |
| 300 sessions of 1,222,317 B | 1.71-1.72 s | 0.17-0.18 s | 0.034 s |
| 200 sessions of 249 KB | 0.27-0.28 s | 0.26-0.28 s | 0.030-0.031 s |

Two processes each listing one 200-session folder 40 times, each changing one file's
mtime before every listing so the cache is rewritten, while a third read the cache
for 25 s: 218,420 reads, none partial or invalid, none missing
(`cache-race-reader.json`, `race_lister.py`, `race_reader.py`).

String-replacement mutants of the changed lines of `transcript_view.py`,
`session_index.py`, `session_labels.py`, `render.py`, `settings_manager.py` and
`shell.py`, run against `test_bounded_resume_951.py`, `test_session_list_cache_951.py`,
`test_session_labels.py`, `test_resume_pickers_skip_empty_754.py`,
`test_settings_rows.py`, `test_startup_replay.py` and `test_sessions_command_952.py`:
41 of 46 fail a test (`mutants.py`, `spec-951.json` in the evidence folder). The five
that pass: the loop yield between two chunks (it keeps the pump painting during a long
`/history all`, which no test times), a `min` whose callers never pass more than the
messages there are, a cache identity holding a boolean (it matches only where the
file's inode, size or mtime is 0 or 1), a check that a JSON object key is text (it always is), and
reading a named session's first message (the row shows the name; it costs a read).

Fix round 1 (in `.omc/specs/release-013/951-952/fix-r1/`):

- The same `time_tui.py` on the fix round's head, three runs (`perf/matrix-fixr1.log`):
  3,200 entries open in 0.65-0.67 s at startup and 0.21-0.23 s through `/resume`,
  about 109 KB written at startup. The 300-session folder (`perf/picker-fixr1.jsonl`,
  `time_picker2.py`, a new process each run) lists in 0.171-0.301 s with no cache
  file (0.301 s the first run after the folder was copied) and 0.034-0.037 s after.
- A pty at 120x40, a scratch home and a 250-message session (`live/history/snaps.txt`):
  `/clear` then `/history` repainted "100 of 250 messages shown" under "150 earlier
  messages not shown", `/clear` then `/history all` "250 of 250", and `/history`
  after that said every message is on screen.
- String-replacement mutants of the lines the round changed in `transcript_view.py`,
  `shell.py`, `commands.py` and `session_index.py`, against
  `test_bounded_resume_951.py` and `test_session_list_cache_951.py`
  (`mutants/spec-951-r1.json`): 22 of 25 fail a test. The three that passed (a session key
  of `None`, `/new` not recording its empty view, the resumed line printed for a
  session with nothing to draw) fail one of three tests added for them (3 of 3,
  `mutants/spec-951-r1-survivors.json`). Round 0's six that passed in the review (the
  `/resume` and `/import`, `/fork`, `/clone` repaints painting everything, `/history`
  with no host action, the settings row's setter, an identity of four numbers, the
  prune looking on disk for entries the listing listed) fail a test now (6 of 6,
  `mutants/spec-951-v1-survivors.json`; the four-number identity in
  `mutants/spec-idx2.json`, after the test row meant for it was made to reach the
  check).
- The round 2 verify's own spec of the round's lines: a failed `/clear` that still
  marked the screen empty passed, and fails
  `test_a_failed_clear_does_not_mark_the_screen_empty` now, added in the narrowing that
  followed (no round 3).
