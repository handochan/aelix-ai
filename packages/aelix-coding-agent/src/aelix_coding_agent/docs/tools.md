# Turning tools on and off

Status: Accepted

Every tool the model can call — the built-ins (`read`, `bash`, `edit`, `write`,
`grep`, `find`, `ls`), an extension's, an MCP server's (`<server>__<tool>`) —
is on unless something turns it off. Three things can, and they differ in how
long they last and what can undo them:

| | Lasts | Can be turned back on |
| --- | --- | --- |
| `--exclude-tools` | this run | no — the tool is not loaded at all |
| `--no-tools`, `--no-builtin-tools`, `--tools` (or an agent profile's `tools:`) | this run | no — the panel shows it locked, with the flag |
| `defaultTools` in a settings file (the `/tool` panel writes it) | until you change it | yes — from `/tool`, or by editing the file |

When they disagree, the first one in this order wins: `--exclude-tools`,
`--no-tools`, `--no-builtin-tools`, `--tools`, then `defaultTools`.

## `--exclude-tools`

```bash
aelix -xt bash                     # everything but bash
aelix -xt 'github__*'              # no tool of the github MCP server
aelix -xt bash -xt 'github__*'     # both: the flag adds up when repeated
aelix --tools read,bash -xt bash   # read only — the exclusion wins
```

`--exclude-tools` (`-xt`) takes names and patterns, comma-separated. `*` is the
only wildcard and matches any run of characters; every other character is
itself (`a.b` is not `aXb`). Quote a pattern, or your shell may expand it
against file names (on Windows' Git Bash too).

An excluded tool is removed for the run: the model is not told about it, a
call to it fails as an unknown tool, and no extension, `/reload`, MCP
connection or agent profile can bring it back. `/tool` lists it as `excluded`.
A name or pattern that matches no tool loaded at launch is a warning at start
(a typo), not an error. Write the names after a space — `-xt bash`; the
`--exclude-tools=bash` form, and a value starting with `-` (`-xt --tools read`
takes `--tools` as the name), exclude nothing and say so at start. Delegated
agents are started with the same `--exclude-tools`.

## When you stop a tool

Press Esc or Ctrl+C while tools run and the model is told what happened, in the next
request and in the session when you reopen it. The same goes for RPC `abort`, a signal and
quitting.

| The tool | What the model reads |
| --- | --- |
| had finished | its result |
| was running | an error saying it was stopped and may have partly run; `bash` adds what it had printed, `agent` what its agents had done |
| had not started | `No result provided` |

A process killed outright (`kill -9`) writes nothing. An extension's tool can say what it
got done: see [Writing a tool that can be stopped](#writing-a-tool-that-can-be-stopped).

For `agent` that result is the report of each agent it ran: what it wrote, its tool calls, the
files it changed and its session, so you can ask the model to go on. It is in the session file,
so a session you reopen and an RPC host's `get_messages` have it too (#800, ADR-0307). If that
result is not written — an extension's `tool_result` hook raises, a second Esc lands while it is
being written, or the write to the session file fails — the model gets a copy with your next prompt
instead, and only in that run of aelix; without the TUI, aelix says so in one line on stderr when the
turn ends. The copy is what `tool_result` and `message_end` handlers left of the report, never more: if
a `tool_result` handler raised, or a second Esc landed in either kind, it says only that an agent ran
and was stopped, and after a second Esc while the turn was ending it can (#839). A raise that is
swallowed takes nothing out: a
`message_end` handler's always is, and a `tool_result` handler's is with `error_mode="continue"`, and the
report then stays whole, in the result and in a copy. An RPC `new_session` or
`switch_session` during a turn, and an RPC host closing aelix's input, stop the turn first and wait
up to 10 seconds for it to end, so what ran is saved in the session it ran in. In the TUI, `/quit`
during an answer stops it the way Esc does, stops it again every 2 seconds up to four times while
it has not ended, and closes once it has; then the same 10-second step finds nothing to wait for.

Stopping `bash` ends the command and the processes it started in its group. One it put in a
session of its own, with `setsid` or a daemon's double fork, keeps running. Past 4 MiB of output
the model reads the end of it and a note that its lines were not counted, and the whole of it
goes to the file that note names, as the raw bytes, finishing a moment later.

### Writing a tool that can be stopped

Esc, Ctrl+C, RPC `abort`, a signal and quitting cancel the turn, and the cancel lands in your
`execute` as `asyncio.CancelledError`. Let it through and the model reads an error result saying
the user stopped the turn and the tool may have partly run. If your tool can say what it got done,
raise `aelix_ai.tools.ToolCancelled` instead, as `bash` does with what it printed:

```python
try:
    for row in rows:
        await write_row(row)
        done += 1
except asyncio.CancelledError as cancel:
    text = f"Wrote {done} of {len(rows)} rows."
    raise ToolCancelled(ToolResult(content=[TextContent(text=text)])) from cancel
```

It is still a cancellation, so the turn ends, and it is always recorded as an error. Build it
without awaiting: a second Esc can land in an await. `tool_result` handlers run on it with
`is_error` true; if one raises, or a second cancel lands in it, the model gets the default text
and none of your output. A handler with `error_mode="continue"` is the exception: its raise is
swallowed and the output stays, so do not register a redactor that way.

Do not catch the cancel and return: the turn stops all the same, and the model reads what you
returned as a call that finished. `uncancel()` takes no stop back. A tool that ignores the cancel
holds the turn until it ends, however many times Esc is pressed; in a parallel batch a second Esc
stops waiting for it.

On a signal the process aborts, waits 2 seconds and aborts again, so async cleanup in your
`finally` gets those 2 seconds.

### What a handler sees of a result

An extension's handlers on a call's result run in this order:

| Handler | What it gets | What it can do |
| --- | --- | --- |
| `tool_result` | the tool's own output | return a `ToolResultPatch`; the next handler gets the patched result |
| `tool_execution_end` | `event.result`, the `ToolResult` the `tool_result` handlers left (#839) | observe: what it returns is ignored |
| `message_end` | the result message | return a replacement message, which is what is stored and what the model reads |

So a `tool_execution_end` handler sees a redaction made in `tool_result` and not one made in
`message_end`. A call that was blocked, or whose tool does not exist, has the refusal as its result,
and no `tool_result` handler ran on it. `event.result` is not a copy: aelix builds the message it stores
from it next, so a change you make to it reaches the session and the model. Read it, and do not change it.

## The tool flags are locks

`--no-tools` turns every tool off, `--no-builtin-tools` the built-ins, and
`--tools a,b` everything but the named tools — for the whole run. Before #510
an extension could switch tools back on under them, and `/reload` did: under
`--no-tools` it turned the extension tools on again, and under `--tools` it
added every extension tool. Now nothing widens them: an extension's
`set_active_tools` can only narrow the set, and `/reload` keeps it.

An agent profile's `tools:` and `builtin_tools: false` (`--agent`, `/agents
use`) are locks in the same way, shown as `profile` until `/agents default`.

The background-job tools `job` and `job_stop` count as built-ins for these flags
(#779; the lead's call, R9): `--no-builtin-tools` and a profile's `builtin_tools:
false` turn them off, and `--tools` keeps them only when it names them, through
`/reload` too (`tests/cli/test_job_tools_builtin_779.py`). `defaultTools` treats
them as extension tools, as it treats `agent` and `aelix_status`. See
[background-jobs.md](background-jobs.md).

## The `/tool` panel

`/tool` (or `/tools`) lists every tool, grouped by where it came from — here
under `-xt bash`, with `grep` saved off:

```
── Tools ───────────────────────────────────── Save to [Global]  This project ──
 Search: █                                  (2/12) · 11 tools · 1 off · 1 locked
 BUILT-IN
   [✓] read          Read the contents of a file
 ▸ ( ) bash          Execute a bash command in the current working d…   excluded
   [✓] edit          Edit a single file using exact text replacement
   [✓] write         Write content to a file
   [ ] grep          Search file contents for a pattern                      off
   [✓] find          Search for files by glob pattern
   [✓] ls            List directory contents

────────────────────────────────────────────────────────────────────────────────
 bash
 Execute a bash command in the current working directory

 Locked off: --exclude-tools bash (this run only)
 ↑↓ move · Space toggle · ←→ save to · Enter save · Esc cancel · type to search
```

The keys are `/skill`'s ([skills-and-prompts](skills-and-prompts.md)): Space
turns a tool on or off, ← → picks the file Enter saves to (**Global**,
`~/.aelix/agent/settings.json`, or **This project**, `<cwd>/.aelix/settings.json`),
typing searches, Enter saves and applies, Esc discards.

Round brackets — `( )` — mark a row Space cannot change, and the right-hand
column says why: `excluded`, `--no-tools`, `--no-builtin-tools`, `--tools`,
`profile`. A server that is off has one row in its group, `server off` (its
`"enabled": false` in `mcp.json`) or `failed` (its connect at launch failed),
and an extension that failed to load has one too, as does one turned off in
`/extension` (`ext off`); none is counted as a tool
or a search match, and the line under the list starts with where to look
(`/mcp`, `/extension`). This panel never turns a server or an extension on.

Other words in that column: `off` (saved off), `* unsaved`, `off · pending` /
`on · pending` (the files say something this session is not using yet — a hand
edit, or another session's save; Enter applies it), `project` (this project's
file decides), and `off now` (on in the files, but an extension turned it off
for this run).

### When a change takes effect

From your **next message**: the model is sent the new tool list, and the
system prompt's list of tools changes with it. A change never lands inside a
turn; if one is running (an extension or a background agent started it), the
change waits for it to end and a line says when it applied — unless nothing
changed, in which case nothing waits. Only the tools you changed move — a tool
an extension turned off stays off. Extensions see the change as a
`resources_update` event with `resources["tools"]`.

A tool turned off in a settings file stays off even if an extension asks for
it; turn it back on here.

The line Enter leaves in the transcript always says what the save did for the
model: `The model gets the new tool list from your next message.`, or
`Nothing changes for the model: this session already had grep off.` (a tool an
extension had already turned off this run, say), or that a tool stays as it was
in this session and why.

## `defaultTools`

The panel writes `defaultTools` in the settings file; you can edit it by hand.
The format is pi's, with one difference: every tool is on to begin with.

```json
{ "defaultTools": ["-bash", "-github__create_issue"] }
```

| Entry | Meaning |
| --- | --- |
| `-name` | this tool off |
| `+name` | this tool on |
| `name` (no sign) | the built-ins are exactly the ones named this way; extension and MCP tools stay on |

The entries apply in order. Names are exact: `*` and `!` are not used here, and
an entry with them is a warning at start and ignored (a list with nothing else
in it counts as absent). A list of only `+`/`-` entries in the project file adds
to the global file's list; one with a plain name replaces it. An absent
`defaultTools` turns nothing off. An empty one, `[]`, on its own turns the
built-ins off (as in pi); in the project file next to a global list it changes
nothing — it adds no entries — and the global list decides. A name no loaded
tool has is a warning at start.

When the panel saves, it changes the one tool you toggled and nothing else:
it removes that tool's `+`/`-` entries and adds one only if the list still
says otherwise, and it never turns a list of plain names into a list of `+`/`-`
entries (that would turn the other built-ins back on). Entries it ignores stay
where they are. A save to the global file also keeps every other tool where it
is in this project, when the project's list is only `+`/`-` entries or `[]`.
A project `[]` means no built-ins only while the global file has no list, so
there turning a tool off on Global would turn the built-ins on here; no change
of the global file can do both, and the panel saves nothing, says to save it
to This project instead and names the tools that would have turned on.

## Delegated agents

A delegated agent gets its parent's `--exclude-tools` patterns, and its
`--tools` is the parent's tools that its profile asks for. It reads
`defaultTools` itself — your global file always, the project's only if it runs
trusted — so every tool `defaultTools` keeps off in the parent is passed to it
as `--exclude-tools` too: a tool turned off only in this project's file stays
off in an untrusted child, extension and MCP tools included. This only ever
removes tools; one you turned back on in the parent is not passed. `/agents
show` shows the `--exclude-tools` a child would get. A child that would need
more than 256 entries, or a name that cannot be passed on (whitespace, a comma
or a control character in it, or a leading `-`) — one of your `--exclude-tools`
entries, or a tool `defaultTools` turns off, such as an MCP tool whose server
or tool name has a space — is not started, and the reason says so: turn the
server off in `mcp.json`, or cover the names with a `*` pattern in
`--exclude-tools`.

## Without the TUI

`-p`, `--mode json` and `--mode rpc` use the same flags and `defaultTools`. In
`--mode rpc`, `tools/set_active` refuses a tool the run removes or locks off,
with the reason, instead of leaving it out. A tool `defaultTools` turns off is
turned on, as the panel can — for this run, until the settings are read again
(`resources/reload`, a new session); nothing is written. To save, RPC
`selections/set` with kind `tool` writes `defaultTools` as the panel does and
applies it to the session (`tests/rpc/test_selections_same_bytes_624.py`).

## Running a command in the background

`bash` can run a command without waiting for it: `run_in_background: true` returns a job id at
once, the command's output goes to a file of its own, and the model gets a notice when it ends —
with the end of its output, the file's path and how to read the rest
(`job(action="result", id=…)`, a page at a time). `job_stop(id=…)` or `/jobs stop` stops it;
`/new`, `/resume`, `/fork`, quitting and `/reload` stop the session's background commands. By
default at most 4 run at once; `backgroundJobs.limits.bash` in your global settings sets 1 to 16. `-p` and `--mode json` wait for them. In those
unattended runs a command without `timeout` is stopped after `AELIX_BASH_DEFAULT_TIMEOUT`
seconds (600; 0 for none); in the TUI there is no default. A command that ends normally leaves
what it started running, as a foreground one does, and the notice says when it left any. Over
`--mode rpc` it is offered too since #612 (owner, 2026-11-18: "전부 열기 (권장)"; ACP:
[background-jobs.md](background-jobs.md#over-rpc-and-acp);
`tests/tools/test_bash_background_611.py::test_rpc_and_acp_advertise_and_accept_it_and_an_unknown_mode_does_not_612`);
it is not available with a remote shell.

This is ADR-0297's text for the switch-on, with the limit given as the default it is
([ADR-0297](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/0297-a-bash-command-can-run-in-the-background-as-a-job-of-its-session.md),
`tests/tools/test_bash_background_611.py`, `tests/cli/test_bash_background_cli_760.py`). What
background jobs share — the footer, `/jobs`, notices, the settings and what is left when aelix is
killed — is in [background-jobs.md](background-jobs.md).

ADR-0309 adds `transcript/list` on a writer-owned CLI-RPC binding whose
coordinates fit the reply bound. When an end reports `status:"stored"`, read
the result or separately admitted user copy by its native entry and sequence
after writer settlement. The receipt qualifies when the reader can return
that row on the entry's own path. The #800 carrier tests cover directed
readback for both carriers.

ADR-0331 adds `inputs/observe` on the same binding. After `{"enabled": true}` the
host gets an `aelix_input` frame when an input is queued, when a turn takes it in,
and when its place in the session file is settled, each with the same `inputId`.
It is off until a host asks, and a session change turns it off. The frames are in
[control-v1](https://github.com/handochan/aelix-ai/blob/main/docs/contracts/control-v1.md).
