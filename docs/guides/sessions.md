# Sessions

Every conversation in the interactive TUI is saved as a session file, so you can
come back to it. This guide covers where the files are, how to open one again, what
a long session shows when it opens, how the `/resume` list stays fast, and how to
archive, remove and restore sessions.

## Where sessions live

```
~/.aelix/sessions/<the working directory, encoded>/<time>_<id>.jsonl
```

One folder per working directory; one `.jsonl` file per session. A delegated
agent's session sits in a folder named after its parent's file. Two directories
can share a folder, because `/`, `\` and `:` are all written as `-`: `/a/b-c` and
`/a-b/c` do. Each file's first line records the directory it belongs to, and `-c`,
`-r`, `/resume` and `aelix sessions` in one directory leave out the other's
([ADR-0330](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0330-a-directory-has-only-its-own-sessions-in-a-shared-folder-and-an-id-names-one-session-or-is-refused.md)).
A session whose folder you moved or renamed by hand stays listed where it is now.
Beside the sessions you may also see:

- `<session>.jsonl.lock` — the writer lock on macOS and Linux (see
  [Two terminals on one session](getting-started.md#two-terminals-on-one-session)).
- `.aelix-list-cache.json` — the `/resume` list's cache (below). It is safe to
  delete; the next listing writes it again.

Archived sessions are in `~/.aelix/sessions/.archive/` and removed ones in
`~/.aelix/sessions/.trash/`, in the same folder layout
([below](#archive-remove-and-restore)).

## Opening a session again

| How | Opens |
| --- | --- |
| `aelix -c` (`--continue`) | the most recently modified session of this directory that has a conversation |
| `aelix -r` (`--resume`) | a numbered menu of this directory's sessions, newest used first |
| `aelix -r <id>`, `aelix --session <id>` | the session that id names (below) |
| `aelix --session <path>` | that file, wherever it is |
| `/resume` in the TUI | a picker of this directory's sessions; type to filter |

A session with no conversation (a launch you quit without a prompt, an unused
`/new`) is not offered by `-c`, `-r` or `/resume`; `--session <path>` still opens it.

`<id>` is a session's id or its first characters. aelix looks for the exact id in
this directory, then in any other; then for one that starts with it here, then
anywhere. Where several match it opens none, names them and exits 1:

```
Error: '1111' names 2 sessions: 1111bbbb-0000-4000-8000-000000000002, 1111aaaa-0000-4000-8000-000000000001; give more of the id
```

Copies of one session file have the same id, so they are named by path; open the one
you mean with `--session <path>`. `--fork <id>` finds its session the same way. A file
or folder of another directory that cannot be read is passed over; when the id names
nothing, the message counts those aelix found.

## A long session opens on its last 100 messages

When a session opens (`-c`, `-r`, `--session`, `/resume`, `/import`, `/fork`,
`/clone`), the TUI paints the messages since the last compaction on the active
branch, and of those only the newest 100. Messages that show nothing (an
extension's hidden messages, for one) are not counted. A line above them says how
many are left out:

```
⋯ 3,100 earlier messages not shown · /history shows 100 more, /history all shows all
```

and the line under them says so too:
`↻ Resumed session (3,200 messages, the last 100 shown)`.

- `/history` repaints the transcript with 100 more earlier messages.
- `/history all` repaints all of them.
- Both clear the screen first and are refused while the model is answering.
- After `/clear` or `/new`, or when the conversation changed under the screen (a
  compaction, an extension switching to or forking another session, moving in
  `/tree`), `/history` paints the newest 100 of the conversation as it is now, and
  `/history all` all of it.

This changes only what is painted. The model still receives the whole conversation
since the last compaction with your next message, and the session file, `/export`
and compaction are unchanged.

To always paint everything, set **Resumed transcript** to **all** in `/settings`, or
in `~/.aelix/agent/settings.json`:

```json
{ "resumeTranscript": "all" }
```

`"recent"` (the default) paints the newest 100. A change applies to the next
session you open; no restart is needed.

How much faster: on the lane's macOS machine with a synthetic session of 3,200
entries, opening it took 5.1 s at startup and 4.5 s through `/resume` before this
change, and 0.8 s and 0.25 s after it
([ADR-0328](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0328-a-resumed-transcript-paints-its-last-100-messages-and-the-pickers-cache-row-facts.md)
has the measurements).

## The `/resume` list

Each row of `/resume` and of the `aelix -r` menu shows the session's age and its
saved name (`/name`), or its first message when it has no name. To build a row aelix
reads four things from the file: whether it holds a conversation, its name, its first
message and when it was last used. It keeps them in `.aelix-list-cache.json` in the
session folder, under the file's size, modification time and inode, so for a file
that has not changed since the last listing only its first line is read (every
listing reads each file's first line); a file that changed is read again. A file
edited in place without changing its size or modification time keeps the row it had.
If the cache cannot be read or written, the list is built without it.

A session file over 1 MiB is named from its `/name` records alone: aelix reads the
file but decodes only the lines holding one. Where that differs from reopening the
session, the row may show another name than the session opens with:

- a name saved after a damaged line names the row; reopening drops it;
- a name record written with escaped characters in its type (aelix never writes
  one) does not name the row;
- a file with bytes that are not UTF-8 is named by its last readable name record,
  though reopening it fails.

## Archive, remove and restore

In `/resume`, two keys act on the highlighted session:

| Key | Does |
| --- | --- |
| Ctrl+X | archives it: out of `/resume`, `-c` and `-r`, kept in `.archive/` |
| Ctrl+D | removes it: moved to `.trash/`, kept until you empty the trash |

Each asks first on the help line: `Archive this session? Enter yes · Esc no`.
Enter does it and the row leaves the list; Esc or Ctrl+C keeps it. When the
picker closes, a line says what moved and how to bring it back:

```
Archived · aelix sessions restore e86bb89a · now  alpha topic: release notes draft
```

The session open in this TUI is not in the list, however its path is spelled. A
session another aelix has open is not moved: the picker says `Not archived: it is
open in another aelix process`, and the line goes when you move to another row.
A delegated agent's sessions move with their parent's, and a session one of whose
delegated agents is open elsewhere is not moved either. A move never replaces
anything already in the archive or the trash. An archived or removed session is not
offered by `-c`, `-r`, `-r <id>` or `/resume`; `aelix --session <path>` still
opens it.

aelix sees that a session is open through its writer lock, and `aelix-server`
takes none: a session it has open can be moved.

If a delegated agents' folder cannot follow its session and the session cannot be
put back (another program holding it open, on Windows), the transcript (or
`aelix sessions`, which then exits 1) says where the file is, where the folder is
and where the folder belongs.

### `aelix sessions`

The same from the shell, for the sessions of the directory you run it in:

| Command | Does |
| --- | --- |
| `aelix sessions` | lists every session file here, newest used first (also `--archived`, `--trash`, `--all`) |
| `aelix sessions archive <id>...` | archives |
| `aelix sessions remove <id>...` | moves to the trash (an archived one too) |
| `aelix sessions restore <id>...` | brings an archived or removed one back |
| `aelix sessions prune --older-than 30 --archive` | archives the sessions last used more than 30 days ago (`--remove` moves them to the trash) |
| `aelix sessions empty-trash` | deletes this directory's trash for good |

`<id>` is a session id, its first characters (refused when several sessions here
start with them), or a file's path. `prune` lists what
it would move and asks; `--dry-run` only lists, and `--yes` does not ask.
`empty-trash` asks too (`--yes` does not). Without a terminal to ask on, both stop
unless given `--yes`. `--session-dir DIR` points them at another sessions root. The
command works without the `tui` extra installed.

`prune` takes a session as last used at its newest recorded time or its file's
modification time, whichever is later, and checks each one again just before moving
it: one used while it asked is skipped. `empty-trash` deletes the sessions its
question counted and no other, never follows a link out of the trash, and names
whatever it could not delete (exit 1). It also removes this trash folder once nothing
is left in it, and, with the `filelock` package at 3.30.0 or later, the empty
`.jsonl.lock` files there that no session is beside and no other aelix holds. With an
older one, or on a disk that cannot lock files, those files can stay, and the folder with
them.

When another directory shares this one's folder, `list` ends with a line such as
`Not listed: 2 session(s) of /a-b/c that share this folder.`, and `empty-trash`
says how many it did not delete. Run the command in that directory to act on them.

Nothing is deleted on its own: aelix has no retention period, and `empty-trash` is
the only command that deletes a session.
