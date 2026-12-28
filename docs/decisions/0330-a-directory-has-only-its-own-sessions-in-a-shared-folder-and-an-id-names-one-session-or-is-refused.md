# 0330. A directory has only its own sessions in a folder it shares, an id names one session or is refused, and a lock file left with no session in the archive or the trash is removed only while its lock is held

Status: Accepted (2026-12-27, #956, #957, #962)
Date: 2026-12-27
Issues: [#957](https://github.com/handochan/aelix-ai/issues/957),
[#956](https://github.com/handochan/aelix-ai/issues/956),
[#962](https://github.com/handochan/aelix-ai/issues/962)
Relates: ADR-0329 (archive, trash and restore; its Known limits named all three),
ADR-0328 (the pickers' list cache), ADR-0244 (the session writer lock),
ADR-0092 (`find_most_recent`).

## Context

A session is saved in `<root>/<encoded cwd>/`, and the encoding turns `/`, `\` and `:`
into `-` and keeps the `-` a name already had. So `/a/b-c` and `/a-b/c` are saved in one
folder, `--a-b-c--`. Measured on `b0e5f241` (0.1.3), macOS, a scratch home, two such
projects with one session each:

- `aelix -c` in the first project continued the second's, which was newer. With a real
  model (`qwen/qwen3.6-35b-a3b` through OpenRouter), told PELICAN in the first project and
  WALRUS in the second, `-c` in the first answered WALRUS, and its two lines went into the
  second project's file.
- `/resume`, `aelix sessions list` and `prune` showed both projects' sessions, and
  `empty-trash` in one deleted both projects' trash for good.

`aelix -r <id>`, `--session <id>` and `--fork <id>` took the newest session whose id was,
or started with, what was typed: `abc` opened `abcdef`, made a day later, and `1111`
opened one of two without asking. `aelix sessions` already took the exact id first and
refused a prefix of several.

A refused move left `<name>.jsonl.lock`, and the folder it had made, in the archive or
the trash for a session that never arrived; `restore` left one for the session that had
gone; `empty-trash` said "The trash is empty" over them, and no command took them away.

pi (`4697acfe5`, read, not run) has the same encoding and compares the header's `cwd`
(`filterCwd`, `core/session-manager.ts`) only in a session directory the user configured,
not in its default one. Its `resolveSessionPath` (`main.ts`) looks for the exact id here,
the first prefix match here, the exact id anywhere, the first prefix match anywhere. It
has no archive and no trash, and `session-manager.ts` takes no lock.

## Decision

The order in D2, the rule in D1 that errs towards showing a session, and keeping the
encoding are the lead's calls.

### D1. The header says whose a session is

`is_neighbour_session` (`session/jsonl_repo.py`) is the one judgment. A session in a
directory's folder is left out only when its header names a DIFFERENT directory whose
encoded name is the SAME folder. Everything else stays as it was: a session whose header
names no directory, and one whose directory encodes to another folder, because the folder
was moved, renamed or copied by hand. Not finding one's own session is worse than seeing a
neighbour's (`test_no_directory_or_one_saved_in_another_folder_is_not`,
`test_a_session_copied_in_from_another_folder_stays_listed`).

- **The same directory.** `os.path.samefile` answers when both exist, so a link to this
  directory is this directory. When either is gone their spelling does, without regard to
  letter case or Unicode normalization, and for a Windows path (a drive or a
  `\\server\share`) with `/` read as `\`. On POSIX `\` is a character of a name, so
  `/a\b` is not `/a/b`.
- **The same folder.** Equal names, or names that differ only in case or normalization and
  are one entry on this disk (`samefile` again), as NTFS and the default APFS keep them.
  So `c:\A-b\c` is a neighbour of `C:\a\b-c`, and `c:\A\b-c` is the same directory.

Windows was judged by the shape of its paths on macOS and Linux
(`tests/session/test_neighbour_sessions_957.py`), not run on Windows by hand.

The readers of a directory's folder, swept on this change:

| Path | Reads | Sees a neighbour's session |
| --- | --- | --- |
| `aelix -c` | `find_most_recent(cwd)` | no; with none of its own it starts a new one |
| `/resume`, and its Ctrl+X and Ctrl+D | `repo.list(cwd)` | no |
| the `aelix -r` menu | `repo.list(cwd)` | no |
| `-r <id>`, `--session <id>`, `--fork <id>` | `repo.list(cwd)`, then `repo.list()` | as one of "anywhere" (D2) |
| `aelix sessions` list, archive, remove, restore, prune | `repo.list(cwd)` of the sessions, the archive or the trash | no; `list` says how many it left out, and whose |
| `aelix sessions empty-trash` | `trash_contents(root, cwd)` | no; it says how many it left |
| the pickers' list cache (ADR-0328) | the rows `repo.list(cwd)` gave | no; one cache file serves the folder and keeps both projects' facts |
| `--session <path>`, `--fork <path>`, `--export <path>`, `aelix sessions <verb> <path>`, RPC and extension `switch_session` | the file named | yes, by its path, as before |
| `/import` | writes a copy into this directory's folder, header unchanged | see Known limits |
| a launch that starts a session, `--fork`, aelix-server | write a session with the header of the directory they run in | - |
| `new_session`, `/fork`, `/clone` | write a session with the directory of the open session's header: this one, but the neighbour's after `switch_session` to a neighbour's file or an `/import` of one | such a session is the neighbour's and is not listed here (`new_session` after `switch_session` run over RPC, `verify-r1-probes/p_rpc.py`; the others read) |
| a delegated agent's session, on resume | derived from its parent's path | - |
| RPC session list | none exists (#290 is open) | - |

`prune` and `empty-trash` ask again before each session, with its writer lock held: one
that is a neighbour's by then is left, named on stderr, and the exit is 1
(`test_prune_asks_whose_a_session_is_again_before_it_moves_it`,
`test_empty_trash_asks_whose_a_session_is_again_before_it_deletes_it`). `empty-trash`
also leaves a file whose first line cannot be read at all, since nobody can say whose it
is (`test_empty_trash_keeps_a_file_whose_owner_it_cannot_read`), and one whose first line
is longer than the 64 KiB it reads, which `repo.list` reads whole and can give to the
neighbour (`test_empty_trash_keeps_a_neighbours_session_with_a_very_long_first_line`).
`prune` asks the same question, so it leaves such a session of this directory too. aelix
writes no such line. A damaged first line that can be read names nobody, and the file is
deleted as before.

### D2. An id names one session

`cli/session_lookup.py` answers for the launch flags and for `aelix sessions`. In order:
the exact id in this directory, the exact id anywhere, the start of an id in this
directory, the start of an id anywhere. The first list with a match decides. More than one
match there is refused with the candidates and exit 1, before a session is opened or made
(`test_an_ambiguous_launch_exits_1_and_opens_or_makes_nothing`, for `-r`, `--resume`,
`--session` and `--fork`), and the lists after it are not asked:

```
Error: '1111' names 2 sessions: 1111bbbb-…, 1111aaaa-…; give more of the id
```

`aelix sessions` has one list, this directory's. Copies of one session file share its id;
they are refused by path, since more of the id would not tell them apart
(`test_two_copies_of_one_session_are_refused_by_path`). An empty id, which starts every
id, names nothing; on `b0e5f241` `--session ""` opened the newest session. Path arguments
are unchanged.

To look "anywhere", the launch flags read the folders of every other project, which on
`b0e5f241` they did only when nothing here matched. What cannot be read there is passed
over: a folder or a file without permission, a dangling link, a first line that is not
UTF-8, a file gone since its folder was listed (`JsonlSessionRepo.list_readable`,
`test_a_prefix_here_opens_whatever_cannot_be_read_elsewhere`), and a named pipe, whose
opening would wait for a writer (`test_a_pipe_elsewhere_is_passed_over_and_counted`). When
the id then names nothing, the message counts what was passed over:

```
Error: No session matching --resume '2222'; 2 session file(s) or folder(s) could not be read
```

This directory's own folder is read first and as before: what cannot be read there is still an
error, as it is in `repo.list()` without a directory, which nothing in aelix calls any more, and
a named pipe there is still waited on.

### D3. A lock file goes while its lock is held, in the archive and the trash only

A move lets go of its two locks through `_let_go` (`cli/session_archive.py`): in the
archive or the trash, when no session is at the path, the sidecar is unlinked and then the
lock released. A move refused because another process holds the target's lock leaves that
process's file. `empty-trash`, with or without sessions to delete, takes the empty
`*.jsonl.lock` files no session is beside in the same way, those of the sessions it just
deleted among them. It leaves one that another process holds, one beside a session, a
neighbour's included, and one that is not empty. In `<root>/<encoded cwd>/` no sidecar is
removed.

**The folder.** Only `empty-trash` removes one, the trash folder with nothing in it but its
list cache. A move, refused or done, leaves the folder it made or emptied: another process
can have made the same folder and not have its lock file in it yet. While moves removed it
too, two processes that each archived and restored a session of their own refused or broke
off 79 of 2,943 moves in 12 s; without that, none of 1,538 (`p3_race.py`, on `49bf0d4a` and
after). No listing shows an empty folder.

A move to the trash can still meet `empty-trash` in another process between its `mkdir` and
its lock file. It then makes the folder again, a fixed number of times (`_FOLDER_TRIES`), and
is refused after that (`_hold_target`). macOS can answer EINVAL for a lock file in a folder just removed, which
the writer lock takes for a filesystem that cannot lock and goes on without a lock
(ADR-0244). The rename needs both files on one filesystem, so while the source's lock is
held that answer for the target counts as no lock, and it is asked again
(`test_a_lock_that_is_none_is_not_taken_for_one`). A folder that cannot be made, or a lock
file that cannot be opened for any other reason, is refused at once with the reason. 750
`remove` commands, each started beside an `empty-trash`, were all done, where 2 were
refused on `49bf0d4a` (`p7_oneshot.py`); against `empty-trash` in a loop, 8 of 1,575 moves
were still refused, and none failed in another way (`p_empty.py`, 12 s).

ADR-0329 rejected moving sidecars because mutual exclusion is lost when a path other
processes coordinate on changes under them. Measured with `SessionWriterLock` on macOS: H
holds the lock, W has opened the old file and is about to lock it, T asks afterwards
(`lock_probe.py`, three processes, the first and last columns); and W locks between H's
unlink and H's release (`lock_probe2.py`, three locks in one process, the middle column).

| filelock | Unlink, then release | W locks the new file before H's release | Release, then unlink |
| --- | --- | --- | --- |
| 3.12.0, 3.20.3 | two holders | one | two holders |
| 3.20.4, 3.21.0, 3.25.2, 3.29.0 | one | two holders | two holders |
| 3.29.7, 3.30.0, 3.32.7, 4.0.0, 4.0.1, 4.3.0 (the lock), 4.7.0 | one | one | two holders |

- Up to 3.20.3 filelock does not look whether the file it locked is still there.
- 3.20.4 to 3.29.0 unlink the path themselves on release (ADR-0244 had measured that), which
  by then can be the file W has locked. They leave no sidecar of their own.
- `empty-trash` on `b0e5f241` released and then unlinked: two holders with every version.

So a sidecar is unlinked while its lock is held, and only with filelock 3.30.0 or later
(`_sidecars_removable`); the declared range is `>=3.12,<5`. On Windows filelock removes the
file itself on release (read, not measured).

## Rejected

- **An encoding that does not collide.** It strands every session saved so far, or needs a
  second folder read for each directory for good.
- **Leaving out every session whose header names another directory** (pi's `filterCwd`). A
  sessions folder moved or renamed by hand would look empty.
- **Offering a menu for an ambiguous id.** `-p`, `--mode json` and RPC launches have nobody
  to ask, and `aelix -r` alone is that menu.
- **The newest of several matches,** pi's and 0.1.3's answer.
- **Sweeping `.archive/` as `empty-trash` sweeps `.trash/`.** No command is about the archive
  as a whole, and with filelock 3.30.0 or later a move or a restore leaves no lock file of its
  own there.

## Known limits

- A project renamed so that both names encode alike (`b-c` to `b/c`) no longer sees its
  earlier sessions in `/resume`, `-c` and the menu (`import_probe.py`). `-r <id>` finds them
  as any other directory's (`test_a_prefix_is_this_directorys_before_the_neighbours`),
  `--session <path>` opens them, and `aelix sessions list` counts them in its "Not listed"
  line.
- `/import` of a file whose header names the directory that shares this one's folder: the
  copy opens, and afterwards is listed there, not here (the same probe, with the copy made
  by hand). `runtime/agent_session_runtime.py` keeps the header it copies.
- Two directories whose paths differ only in case or normalization, on a volume that tells
  them apart, with their sessions on one that does not, are told apart only while both
  exist.
- An id whose session is in a file or folder that cannot be read can open another one: an
  exact id there is not seen, and a session whose id starts with it is taken.
- A folder whose names can be listed but whose files cannot be looked at (mode 0400) reads as
  an empty one (`LocalFileSystem.list_dir`), so the message does not count it.
- The EINVAL answer (D3) is asked again for the target's lock, not for the source's. With
  filelock 3.30.0 and several movers of one session, 4 of 19,614 renames went on without the
  source's lock; with the pinned 4.3.0 none of 52,974 did (the second verify round's probe).
- An empty folder stays in the archive after a restore or a refused move, and in the trash
  until the next `empty-trash`.
- On macOS a move that lost the folder to `empty-trash` in another process, and then went
  well, can have printed "session writer lock degraded … file locking is unavailable here"
  on stderr: `SessionWriterLock` says so before the move asks again (11 lines in the 1,575
  moves of `p_empty.py`).
- A session whose header line ends in a bare CR (aelix writes none) is the neighbour's for
  `repo.list` and nobody's for `empty-trash`, which deletes it (`p_hdr.py`), as 0.1.3 did.
- An id that is not exact now reads every folder's header lines, as the exact id is looked
  for everywhere first: 148-247 ms against 4-6 ms with 2,000 sessions in 20 folders, after
  a first run of 576 ms against 75 ms, on a busy machine (`global_cost.py`). An exact id in
  this directory reads this directory only.
- With a filelock older than 3.30.0 that leaves its file on release (3.12.0 to 3.20.3 and
  3.29.7, of those measured), or on a filesystem that cannot lock files, the sidecars stay in
  the archive and the trash, the one of a session `empty-trash` deletes included.
- Two aelix installs with different filelock versions on one sessions root: the older can
  keep a lock on a file the newer unlinked, in the first column's case.
- An aelix that was waiting to open an archived or trashed session by its path, while that
  session was moved away, makes a new lock file there (W in the second probe; not run
  through a launch). A process killed in a move, and 0.1.3 before this, leave theirs. In
  the trash the next `empty-trash` takes them; in the archive they stay until a session of
  that name passes through.
- A filelock above 4.7.0 that unlinks on release again, as 3.20.4 to 3.29.0 did, would need
  an upper bound; `test_a_process_that_locks_the_new_sidecar_before_the_release_keeps_it`
  fails on the version the lock file pins if it does.

## Measured

Everything is in `.omc/specs/batch-2026-12-27/957/`.

- The 181 tests of the five new files, run on `b0e5f241`'s code: 110 fail, three of them on a
  missing name (`list_readable` and `_is_no_regular_file`, which they call themselves). Every
  other name that code lacks has a stand-in that does what 0.1.3 did
  (`fix-r1/vshim_r1.py`: nobody is a neighbour, no lock file is unlinked), so a test that asks
  one of the new functions directly fails on the stand-in's answer. Those that pass there keep
  behaviour that must not change.
- The same tests and five test files beside them (`test_session_archive_952.py`,
  `test_sessions_command_952.py`, `test_session_flags.py`, `test_find_most_recent.py`,
  `test_resume_picker_actions_952.py`) on Python 3.11, 3.12 and 3.14 (macOS) and in a Linux
  container (3.12, a case-sensitive disk, filelock 4.0.1): 345 passed on each, but for three
  that the container skips because it runs as root.
- The first CI run of the branch (`bea497e5`) failed two tests of
  `test_find_most_recent_conversation_709.py`, on Python 3.14 only: `-c` read a header once
  to see that the file is a session and again to see whose it is, and there a buffered read
  takes up to 128 KiB. The first look now answers both questions. With one session, its own
  and with a prompt of 300,000 characters, `find_most_recent` takes 312,635 bytes from the
  file on Python 3.12 and 439,611 on 3.14, as on `b0e5f241`; on `bea497e5` 316,731 and
  570,683 (`ci-r1/cost2.txt`: what the product's own `open` had read when it was closed, on a
  disk with 4 KiB blocks). The look asks the disk about every neighbour session in the folder,
  the ones older than the session it opens too.
- Live, before and after (`live-base.txt`, `live-head.txt`): the two projects above with a
  real model (`-c` answered PELICAN after the change, in the first project's own file),
  `/resume` and `-r 1111` in a pty at 120x40, and `aelix sessions` list, prune and
  `empty-trash` in both. With the same model, `aelix -r <8 characters>` of a session here
  answered from it beside a file that is not UTF-8, a dangling link and a folder without
  permission in two other projects' folders (`fix-r1/live.txt`).
- One unreadable entry in another project's folder, through `aelix --offline -r <8
  characters>`: a folder or a file without permission, a first line that is not UTF-8 and a
  dangling link each stopped the launch on `49bf0d4a`, and none does now
  (`verify-r1-probes/p_cli2.py`). While another project's session was archived and restored
  in a loop, 89 of 405 lookups failed on `49bf0d4a` and none of 207 after (`p_vanish.py`).
- String-replacement mutants of the changed product lines: 81 of 84 fail a test
  (`mutants-1.log`, `mutants-2.log`, and `mutants-3.log` for the lines a survivor changed).
  The three that pass change no outcome: the shortcut for two equal directory strings, which
  the comparison after it answers alike; the header's `type` check in `-c`'s first look at a
  file, which the loader repeats; and the sweep's look for a session before it takes the lock,
  which `_let_go` repeats under it. Of the lines fix round 1 changed, 61 of 62 fail a test
  (`fix-r1/mut1b.log`, `mut1c.log`, `mut2.log`, `mut2b.log`); the one that passes drops the
  release of a target lock that says it cannot lock, and such a lock holds nothing.
