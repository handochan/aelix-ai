# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The published distribution set is released in lock-step at a single shared
version: `aelix-ai`, `aelix-agent-core`, `aelix-coding-agent`, and the `aelix`
umbrella meta-package. (`aelix-server`, the Web-UI daemon, is deferred to a
later release and is not part of this publish set.)

<!--
The comparison / tag links are defined at the bottom of this file, from the
0.1.0 release on. Until then this comment said they were "still unwritten. Add
them with the next release": the repository had no tags until `v0.1.0-beta.1`
was tagged and published as a GitHub pre-release on 2026-08-20. The `[0.1.0]`
and `[Unreleased]` links resolve once the `v0.1.0` tag is pushed.
-->

## [Unreleased]

### Added

- **A `tool_execution_end` handler gets the call's result as `event.result` (#839,
  ADR-0307).** It is the `ToolResult` after the `tool_result` handlers and before the
  `message_end` ones; a blocked call and an unknown tool have their refusal in it. The
  field is optional and last, so existing handlers are unchanged, and pi's event has it
  too (`tests/harness/test_tool_end_hook_result_839.py`).
- **An RPC host can follow each input from the queue to the session file (#865, ADR-0331).** The new
  control method `inputs/observe {"enabled": true}` makes `aelix --mode rpc` send `aelix_input`
  frames: when an input is queued, when a turn takes it in (with the text the model got, up to 1 MiB,
  before the answer that depends on it), and how it ended: committed with its stored entry, withdrawn
  by a cancel, or not stored. An abort gives these outcomes whether or not the answer had begun; the
  host drops an answer that never got its `message_end`. Two inputs with the same text have different
  IDs, and a steer that missed the last chance of a turn is reported in the prompt that runs it. It
  is listed in `capabilities` where the session file is this process's own; a WebSocket host or a run
  without a session does not have it. A host that does not turn it on gets the same output as before,
  except that one name in `capabilities`. A session change ends the observation, one refused for its
  own parameters too, and so does a cancel that lands while an answer is being stored; the host turns
  it on again. The frames and what a consumer has to wait for are in
  `docs/contracts/control-v1.md` §8.

### Fixed

- **A directory sees, continues and deletes only its own sessions (#957, ADR-0330).** A
  session is saved in a folder named after its directory with `/`, `\` and `:` written as
  `-`, so `/a/b-c` and `/a-b/c` share one. In 0.1.3 `aelix -c` in one could continue the
  other's session, `/resume`, the `aelix -r` menu, `aelix sessions list` and `prune` showed
  both, and `aelix sessions empty-trash` deleted both projects' trash for good. Each now
  leaves out a session whose first line names the other directory; `list` and
  `empty-trash` say how many, and whose. `prune` and `empty-trash` ask again just before
  each session. The folder names are unchanged, and a session whose folder was moved or
  renamed by hand is still listed where it is. A project renamed so that both names give
  the same folder (`b-c` to `b/c`) no longer sees its earlier sessions there; `aelix -r <id>`
  and `--session <path>` open them. On Windows the rule was tested by the shape of its
  paths, not run by hand.
- **`aelix -r <id>`, `--session <id>` and `--fork <id>` open the session the id names, or
  none (#956, ADR-0330).** They took the newest session whose id was, or started with, what
  was typed. Now the exact id is taken first, in this directory and then anywhere, then an
  id that starts with it, here and then anywhere; when several match, aelix names them and
  exits 1 before it opens or makes a session, as `aelix sessions` did. Copies of one session
  file share its id and are named by path. `--session ""` opened the newest session; an
  empty id now names none. A file or folder of another directory that cannot be read is
  passed over; when an id names nothing, the message counts those aelix found.
- **`aelix sessions` removes a lock file it leaves with no session in the archive or the
  trash (#962, ADR-0330).** A refused `aelix sessions archive` or `remove` left an empty
  `<name>.jsonl.lock` there, `restore` left one behind, and no command took them away. Now a
  move removes its own, but not one that another process holds, and `empty-trash` removes
  those already in this directory's trash folder, and the folder once nothing is left in it.
  An empty folder stays in the archive. Lock files 0.1.3 left in the archive stay until a
  session of that name goes through it again. This needs filelock 3.30.0 or later (the lock
  file pins 4.3.0; the declared range starts at 3.12); with 3.12.0 to 3.20.3 the lock files
  stay, because removing one there let two processes hold one session (measured).
  `empty-trash` itself had removed a deleted session's lock file after letting go of it,
  which let two hold it with every version measured.
- **An agent an RPC host stops with `children/stop` says the host stopped it (#855,
  ADR-0307).** In 0.1.3 the `aelix_child` end frame of a background agent said
  "stopped by the session (stop, /new, /resume, /fork or quit)" and the result the
  model reads said "stopped by the user (/jobs)". Now the frame's `reason`, the
  result and the notice say `stopped by the RPC host (children/stop)`; so do a
  foreground agent's frame and the `agent` call's result, those of an agent
  Ctrl+B moved to the background (`tests/agents_ext/test_host_stop_reason_855.py`,
  and through a real `--mode rpc` parent), and `result.reason` in the answer to
  `agents/run`. `/jobs stop` and the model's own stop read as before. The host is named
  when its stop is what marked the agent as stopped: not when something else was already
  stopping it, nor after a refused stop. An agent that had exited by itself while a
  process it left still held its output (aelix gives that process 2 seconds) can still
  be stopped, and then names the host; 0.1.3 named the session there, or the user in a
  background agent's result. The frame's fields and its `end` and `outcome` are
  unchanged; `reason` is free text, not an enum (ADR-0302's note of 2026-12-27).
- **The copy of a stopped agent's report that the next prompt carries no longer has text
  an extension's hook removed (#839, ADR-0307).** When the report of a stopped `agent`
  call is not in the session as the call's result, the next prompt carries a copy of it.
  In 0.1.3 that copy was the unmasked report, sent to the model and written to the
  session file, after a `tool_result` hook that raises or that writes exactly the cut
  marker, after a second Esc while a `tool_result` or `message_end` hook runs, when
  writing a masked result failed, and when the conversation was moved off a masked
  result in the tree. Now the copy is what the `tool_result` and `message_end` hooks
  left of the report, and when that is not known it says only that an agent ran and was
  stopped, with none of its text, and the model is not told what the agent did. With no
  such hook the copy is the whole report as before, with one exception: when an embedder
  cancels `prompt()` itself, or a second Esc ends the turn's last event before aelix has
  read the result, and the report is then not in the session, it is that notice too
  (`tests/agents_ext/test_masked_report_copy_839.py`, and a real model with a hook that
  raises). A `message_end` hook that raises, and a `tool_result` hook registered with
  `error_mode="continue"`, still leave the text as it was, and an embedder's harness
  with no session still queues the whole report.
- **CI: the lint + test legs' time limits follow ADR-0274's rule again (#964).**
  The suite had outgrown #926's limits. Over the last 150 completed `ci.yml` runs
  (2026-11-21 to 2026-12-27), the slowest green pytest step took 49.9 min on
  Ubuntu and 61.2 min on Windows, against step limits of 50 and 75. Five Ubuntu
  steps were killed on the 50-minute limit with no test failed or stuck, one of
  them in PR #964's own first run; projected from its progress lines, the slowest
  would have taken about 51.5 min on Ubuntu. The rule is the slowest of these x 1.3,
  rounded up to 5 min: the pytest step limit is 70 min on Ubuntu and 80 min on
  Windows. The job limit is 5 min more: the job limit is 75 min on Ubuntu and
  85 min on Windows. `tests/test_ci_hang_guard_429.py` pins the new measurement
  (ADR-0274's note of 2026-12-28). Making the suite faster is still #527.

## [0.1.3] - 2026-12-16

Cut as the tag `v0.1.3` (distribution version `0.1.3`): on 2026-12-16 the owner
asked for both fixes, and for the slow resume of a session with a long history to
be fixed in 0.1.3 too, with a look at how other agents solved it and at adding
backup or deletion:
"둘 다 고치세요 그리고 0.1.3에 resume 했을때 세션기록이 많으먼 엄청 느려지는 문제가있습니다. 이 문제를 다른 에이전트들은 어떻게해결했는지, 백업 혹은 삭제 기능 등의 추가도 고려주세요. 이것까지 0.1.3으로 반영하면될것같습니다".
"둘 다" ("both") is #948 and #949 by the lead's reading of the conversation, in which the
owner had just asked what #948 and #949 were; the number 0.1.3 is the owner's own.
Its product changes since `v0.1.2` are archiving, removing and restoring sessions
from `/resume` and with `aelix sessions` (#952), under *Added*; a long session's
repaint bounded to its newest 100 messages, with `/history`, and the resume
pickers' cache of row facts (#951), under *Changed*; RPC's and an extension's
`set_thinking_level` refusing a value that is not a level (#949), a streamed table
row taller than the live window (#948) and the newest streamed rows in a short
terminal (#706), under *Fixed*; and 18 catalog rows (under *Added*), folded back as
RELEASING.md asks before every release. Every commit since `v0.1.2` belongs to
those issues or to the catalog fold-back (`git log v0.1.2..` on the release tree,
the release commit aside). Under Semantic Versioning a 0.x version is initial
development: anything may change before 1.0.0, so this release makes no
compatibility promise beyond what the entries below state. Windows stays
experimental (the README's *Platform support*).

Complexity trend (#293, ADR-0300 §9), from `scripts/check_complexity.py --trend`
(radon 6.0.1 over `packages/` and `src/`) on the release tree:

- the trend value, each function, method and closure counted once: 7263; CC > 20: 149;
  CC > 50: 12.
- the 2026-09-19 way, radon's recursive count, which counts each method twice (for
  comparison, not the trend value): 10488; CC > 20: 187; CC > 50: 13.

### Known limitations

Of the 48 issues 0.1.2's Known limitations named, 40 were open when each was read
with `gh issue view` on 2026-12-16, and two of those, #948 and #949, are closed by
this release: their lines are gone. The other 38 are still open in 0.1.3, so the
lines below that name them are 0.1.2's, unchanged but one: #265's now counts 17
guides, since this release adds the sessions guide (#951, #952). The README's *Known
limitations* describes the same issues at more length, beside its standing limits
(#6, #52, #110), and Windows stays experimental. The eight that are closed are
#582, which 0.1.2 closed, and #124, #464, #926, #932, #934, #936 and #939, closed
before it; no issue line is new. The groups for the extensions the install line
carries (#926), the install line's versions layout and constraints (#934, #932)
and `aelix --update` (#124) are 0.1.2's, unchanged but one line, whose uv 0.13.15
measurement now names the upgrade checks of 0.1.2 and 0.1.3, which both made it. Four groups are new
in 0.1.3, each taken from the ADR it names: what streamed tables and a short
terminal still leave (#948 and #706: ADR-0132's and ADR-0287's notes of
2026-12-16), what the bounded repaint of a long session and the resume pickers'
cache leave (#951: ADR-0328's Known limits), what archiving and removing sessions
leave (#952: ADR-0329's Known limits and its open question on a retention period),
and what the thinking-level check leaves (#949: ADR-0239's amendment of
2026-12-16). Each ADR has the full list.

**In everyday use**

- #138: a session file keeps every prompt, tool argument and tool result
  verbatim, with no redaction.
- #569: near a full context window, an answer cut at the shrunken output limit
  stays the turn's answer, and its tool calls still go to execution with what
  the adapter recovered of their arguments (read from the code; whether a cut
  argument passes validation was not measured).
- #481: `/logout` of an OAuth login in one aelix does not reach another aelix
  that is already running: that one sends its cached token until the token
  expires, then fails. Restart other sessions after it.
- #499: `defaultThinkingLevel` applies only at launch. After `/model` from a
  model that cannot reason to one that can, thinking stays off until
  `/thinking`.
- #739: for a `models.json` model with `cost` set, RPC `get_session_stats`
  reports `0.0` and `/cost` `n/a` (measured on a custom provider's model);
  after a delegation both show only the delegated agent's share. A
  `modelOverrides` cost is ignored over RPC (the TUI was not measured).
- #557: an `SSL_CERT_FILE` that names a missing file makes `aelix -p` print an
  unrelated traceback and an `[Errno 2]` that names no file, measured with the
  OpenAI SDK client (the Anthropic and Google adapters were not).
- #560: google-vertex rows for Claude and partner models are sent Gemini's
  request format and cannot work (read from the code, not run).
- #793: under the opt-in `--permission-mode auto`, with dash as the shell, a
  few forms run without a dialog: `(( 1>FILE ))` creates `FILE` (a redirection,
  not a command), and `(( crontab -r ))` is allowed although dash would run
  `crontab -r` (classified only; dash's reading was checked with `echo` in the
  command's place). With dash, ksh93 or mksh, `echo $[2>FILE]` creates `FILE]`.
  A write to a protected path such as `~/.bashrc` is still refused.
- #157: with `--agent <profile> --model <id>`, the notice says
  `CLI flags override model` and does not name the model the profile asked for.
- #377: the `/model` picker's detail line names the provider's environment
  variable as the key's source, wherever the key comes from.
- #378: in the TUI, a prompt on a model not found at startup is refused with the
  general `could not be resolved to a known API protocol` text, not the
  not-found reason.
- #168: a saved session drawn again (`/resume`, `--continue`) shows an `edit`
  result without its diff and a `bash` result without its `exit N` row; a saved
  tool result keeps no `details` (read from the code).
- #265: the guide lists are kept by hand, not generated from the guide files.
  The README's *Docs* line links 10 of the 17 guides; `aelix docs` and
  `docs/guides/README.md` list all 17.
- #267: no CI gate fails when a slash command, an RPC command or an environment
  variable has no doc entry. On 2026-09-12 the issue counted 20 of 36 slash
  commands, 29 of 29 RPC commands and 34 of 65 environment variables, among
  other surfaces, with no doc entry; these were not re-counted for 0.1.0.

**Scripts and RPC hosts**

- #543: `aelix -p` exits 0 on an answer cut at the output-token limit, with
  nothing on stderr.
- #875: `message_update`, `get_session_stats` and `agents/run` can carry a `NaN`
  or `Infinity` cost, which a strict JSON reader rejects.
- #855: after a host's `children/stop` on a background agent, the `aelix_child`
  end frame says the session stopped it and the model's job result says the
  user did with `/jobs`.
- #876: for an extension that failed to load and whose file name holds a lone
  surrogate, `selections/set` answers its read-only tool row's key as an unknown
  row, and the row shares its `group` with the U+FFFD spelling.
- #865: a host cannot yet observe where an in-flight input came from, or when it
  was consumed or withdrawn.

**Extension authors**

- #545: `ctx.abort()` stops retries, not a model request that is still
  streaming.
- #674: a turn an extension starts with `trigger_turn=True` while the TUI is
  idle ends only with the double Ctrl+C that quits aelix.
- #692: a tool that catches cancellation and keeps running holds the turn, and
  after a parallel batch it holds `/exit` and the first SIGTERM. Built-in tools
  are not affected.
- #713: an extension dialog opened while another dialog is open replaces it, and
  the first never returns.
- #714: an extension shortcut handler that raises writes its traceback over the
  TUI's input line and footer. An invalid descriptor module's warning prints
  before the first screen. The other 36 such warnings, for themes, widgets and
  descriptors among them, take the same path in the code; they were not each
  run.
- #715: `ctx.ui.custom()` components receive no keys, and Esc does not close
  them.
- #851: an `input` or `before_agent_start` handler that never returns holds
  `/new`, `/resume` and quit until it returns. Over RPC such a dialog ends after
  300 s.
- #839: a `tool_result` hook that raises, or that rewrites a cancelled
  delegation's result to exactly the cut marker, lets the report copy sent with
  the next prompt carry the unmasked text.
- #878: `aelix extension update <name>` can reinstall the older version a bundle
  pinned, and exit 0, when the newer wheel dropped its `aelix.extensions` entry
  point.
- #373: a new session whose `session_start` handler starts a turn opens in the
  TUI with `↻ Resumed session (N messages)`.
- #372: on a launch whose route is not decided yet, a turn a `session_start`
  handler requests without waiting is refused after the handlers end, with a
  reason that says they are still running.
- #259: code that calls the Google or Vertex adapter itself with
  `reasoning="off"` as a string does not turn thinking off; `--thinking off` and
  `/thinking off` are not affected.

**Windows (experimental)**

- #46: `auth.json` has no cross-process lock. Two aelix processes saving or
  refreshing a login at once can lose one update, or every saved login.
- #584: "Trust parent folder" from inside a junction or symlink saves the link's
  parent, not the real project's.
- #881: the holder of a session open in another window is reported as unknown.
- #107: piping into `aelix` from a source that never writes hangs with no
  message; `AELIX_STDIN_TIMEOUT` applies only on macOS and Linux.

**Dependencies**

- cryptography stays at 48.0.1, the owner's call of 2026-11-24: 49 and later
  publish no macOS universal2 or x86_64 wheels and no win32 wheels. Three
  advisories stay open against 48.0.1; aelix imports cryptography only for
  Ed25519 extension signing.
- Pillow 13 resizes a big-endian 16-bit TIFF (`I;16B`) to different pixels than
  11.3.0 did. `read` and `@file` treat a TIFF as text, so neither reaches it.

**Updating with extensions installed (#926, ADR-0321)**

- Re-running the install line carries an extension installed from a package
  index as `name==version` from the installer's own index configuration (PyPI
  unless uv is configured otherwise), not from an index registered with
  `aelix extension source add`. When that index answers other bytes, or nothing,
  the extension is not carried and is named with its command.
- `uv tool upgrade aelix` over an install-line install exits 1 and changes nothing,
  on the versions layout since #934 too: uv's receipt names as `--find-links` the
  line's download directory, which the line deleted (`Failed to read --find-links
  directory`, with `--reinstall` too), and `uv tool upgrade --all` passes over aelix
  (uv 0.11.19 and 0.13.12 on macOS with no session open, measured for #464, now
  closed: ADR-0322's note of 2026-12-02). uv 0.13.15 exits 2 there, with the same
  message and nothing changed (Linux docker, the upgrade checks of 0.1.2 and 0.1.3). The
  extensions stay because nothing changes. Re-run the install line instead, or `aelix --update`, which runs it for
  such an install (ADR-0323). Do not make that directory again: with it there, uv
  0.11.19's `uv tool upgrade aelix` changed the current version's environment in
  place and removed an extension from it, and `--reinstall` reinstalled into it in
  place with uv 0.11.19 and 0.13.12 (macOS). CI's upgrade checks make that
  directory again, so they check that state, not this one.
- An editable extension the receipt asked for with extras is carried without
  them, and its line says so.
- A distribution restored at start can be imported in that start, but a `.pth`
  file it ships is read only at the next start.
- `aelix extension restore` and an interactive start restore only the last
  install record of an extension, when it is at its pin and no later record
  could be a newer install of it. A record with no name is never restored:
  `aelix extension source add` writes one, and so did 0.1.0 and earlier for an
  install over an installed extension. Every named record before a record with
  no name that is of no recorded extension is kept out of the start and of
  `restore --all`, each listed with `aelix extension restore <name>`, which
  restores it.
- For a record that is not restored, aelix prints the command for the record it
  reads as the latest. #926's verify round 4 ran three flows, each after a `uv
  tool upgrade aelix` wipe, where that reading is wrong; in none was anything
  installed by itself: `install A` then `install B --no-verify`; `install A`
  then `source add` of commit B of the same repository; and 0.1.0's records of
  `install A`, `install B --repin`, `install A --repin`. Reinstall the commit you
  want with `aelix extension install git+URL@<commit> --repin` (not run from
  these states).
- Read from the code, not run: records 0.1.0 and earlier wrote for `install A`,
  `install B` of another source of the same distribution (A removed by hand in
  between) and `install A` again print B's command, though A is the latest; and
  an install over an installed extension from a source archive (`.tar.gz`) or a
  bundle still writes a record with no name.
- An extension that is in the new environment though it was not carried gets no
  line of its own from the installer when the carry could not compare it (no
  `RECORD`, or a source it cannot reproduce) or its new `METADATA` cannot be read:
  with nothing else carried, the verify's header names it; beside a carried one,
  only `aelix extension verify` judges it (#936, ADR-0321's note of 2026-12-02).
- install.ps1 was not run on Windows for #926 outside CI: its Step 5 ran under
  pwsh 7 on macOS with stub programs, and once in full with real uv; Windows
  PowerShell 5.1 was not run. CI's `install.ps1 e2e` jobs run the whole script
  on Windows.

**The install line's versions layout and constraints (#934, ADR-0322; #932, ADR-0324)**

- A later install deletes an old version once it sees nothing run from it and no
  link leads into it, so a session it does not see can lose its version. On POSIX
  that is a session started through uv's tool path (`$(uv tool dir)/aelix/bin/aelix`)
  rather than the `aelix` launcher, which the installer's count of open sessions
  leaves out too, and a process whose argv no longer names its interpreter, unless it
  is a macOS framework-build Python. Read from the code, not run: a session that
  names its version through a symlinked alias of the versions directory (neither its
  physical path nor the one the install uses), a process started between the scan
  and the deletion, and another user's session of a shared install, on Linux with
  `/proc` mounted `hidepid=2` and on macOS.
- On Windows a session is matched to its version through the junctions and symbolic
  links on the version's path. That ran with symlinks under pwsh 7 on macOS;
  Windows PowerShell 5.1's match, which the switch waiter uses, and a junction in
  `%LOCALAPPDATA%` or in uv's tool directory's path were not run on Windows. A
  `%LOCALAPPDATA%` spelled with a `subst` or mapped drive letter or an 8.3 short
  name would still hide a session from the deletion (read from the code, not run).
- The Windows switch depends on uv's trampoline canonicalizing its python path,
  which keeps a session on its own version's directory; uv's source carries a TODO
  that may revert that for scripts, and CI's session check fails the day it does.
- On Windows, coming from an install made before #934, the switch waits for that
  install's sessions to close. A restart before they close, which ends the waiter,
  leaves the switch to the next run of the line (code; no restart was measured).
- On Windows, a uv tool directory that cannot hold a junction (a network share, a
  roaming redirection) was not measured: the install would stop before anything
  changes, or put the moved directory back, and say so.
- `uv tool uninstall aelix` does not remove an install-line aelix, and uv 0.11.19's
  empties the running version; the getting-started guide's *Upgrading and
  uninstalling* gives the commands that do. A hand-typed `uv tool install --force
  aelix` puts back the layout before #934, and on Windows with a session open fails
  half way with the launcher in use; aelix still starts, and the next run of the
  install line moves it back.
- An old version a session still runs from stays on disk until an install after
  that session ends. Sessions of two versions share `~/.aelix` (settings,
  sessions), as sessions of one version already did.
- `aelix extension install` from a session of an older version installs into that
  version, which is deleted after it ends; the next install carries what the
  current version holds.
- A directory, or a link to one, in the launcher's place stops the line before the
  switch (#939). install.ps1 does not look again for one made there while uv makes
  the launcher, and its check was not run on Windows: the rows run it under pwsh on
  macOS (ADR-0322's note of 2026-12-02). On Windows `[IO.Directory]::Exists` may
  also be true for a dangling directory symlink (inferred from .NET's source); the
  line then stops and asks for it to be moved.
- A launcher or uv's tool path left dangling into a version directory that no longer
  exists, then an install pinned to that version: the build goes into the directory
  the dangling links name, and one that fails its check is removed and leaves them
  dangling as before, while the last line says the aelix installed before is
  unchanged.
- A stale install lock whose pid another live process reuses stops the install, and
  the message names the lock to remove. Two installs that take over one stale lock at
  once leave a window between a lock check and the step after it.
- `curl … | sh` cannot report a download that failed before any byte: `sh` reads an
  empty script and exits 0, and so does `sh -c "$(curl …)"`. In a script, download
  the line first and then run it, or use `set -o pipefail` where the shell has it
  (the getting-started guide).
- With a uv before 0.13.0 and a download directory with a space, uv runs from the
  download directory. A relative `UV_CONSTRAINT` entry under a caller's directory
  with a space then stops the line with `File not found`, exit 1 and nothing
  installed (Linux docker, uv 0.11.19); a caller's directory or a `TMPDIR` without a
  space, or uv 0.13.0 or later, avoids it. Other relative `UV_*` paths the line does
  not make full (`UV_CACHE_DIR`, `UV_CONFIG_FILE` and the like) are read against the
  download directory, which the line removes (not measured: give them as full
  paths).
- A uv before 0.5.6 cannot install a pre-release of aelix, as before #932; the line
  says so and names `uv self update`.
- Not measured for #932: install.ps1 with a uv before 0.12, or before 0.5.6 (the
  `install.ps1 e2e` jobs bootstrap the newest uv; the rows run under pwsh on macOS
  with a stub uv), Windows PowerShell 5.1's `Push-Location` before a native call, a
  temp directory under a Windows profile with a space (a Linux docker row stands for
  it), and uv releases between 0.5.6 and 0.11.19, or between 0.11.19 and 0.13.12
  other than 0.12.23 and 0.13.0, which were run for the space split alone.

**`aelix --update` and the launch dialog (#124, ADR-0323)**

- Windows was not run: the `install.ps1` command (pwsh 7 on macOS parsed it;
  nothing ran), the wait for the restarted aelix and Ctrl+C during it, a background
  update kept alive after aelix ends (`CREATE_NEW_PROCESS_GROUP`), the removal of
  its download under Windows PowerShell 5.1, and the lookup of a pending version
  are code and stand-in tests only.
- `uv tool upgrade`, `pipx upgrade` and `pip install -U` were not run live; their
  restart path ran with a stand-in upgrade command. Those updates are unpinned: the
  package manager picks the version, which aelix checks after the write.
  `UV_TOOL_DIR` in the environment decides which tool directory `uv tool upgrade`
  writes, and another live session running from the same in-place tool environment
  is not protected: only this session is closed.
- A background update that hangs runs until it ends: there is no time limit, as the
  install line itself has none, and none for a foreground installer.
- A quit while the background update is still downloading leaves the downloaded
  installer in `$TMPDIR/aelix-update-*`; nothing runs it.
- Only the newest answer is kept, one skip record and one defer record: a feed that
  rolls back to a version skipped before an answer to another one asks about it
  again.
- In a terminal under 10 rows the dialog shows "Window too small", or its options
  with no body, and then takes no answer but Esc or Ctrl+C ("Not now").
- An extension that calls `self_update` or `update_check.check_for_update` itself
  bypasses the `checkForUpdates` setting and the offline gate, which aelix applies
  where it calls them.
- Only the TUI checks and asks: `-p`, `--mode json`, `--mode rpc`, ACP and a
  delegated agent never fetch the feed or ask.
- A SIGHUP from a real terminal closing during a turn with a restart pending was not
  provoked; its handler is the SIGTERM one.

**Streamed tables and short terminals (#948, ADR-0132; #706, ADR-0287)**

- Rows already committed keep their layout. Where a table is taller than the rows
  the terminal has for it, a later, wider row moves the columns of the rows under
  it only (in a pty at 80x16, an 11-row table's header went out alone and kept an
  earlier layout, as in 0.1.2), and a header committed while the first row was
  still growing keeps the columns it had then.
- A single row taller than the rows the terminal has for the streaming answer
  keeps its first lines out of view until the rows under it fill those rows; they
  are in the scrollback once committed.
- A table inside a list item or a block quote still has the 12-line window, so
  there a row taller than the window still has its first lines committed before
  it is complete, and the cells after it in that row do not reach the screen.
- Resizing the terminal mid-answer keeps the width the answer started with, as in
  0.1.2.
- At 15 columns or fewer a streamed table can still lose letters that one render
  shows (at every width from 2 to 160, 225 of 17,311 streams of seven tables;
  0.1.2: 428, at up to 26 columns).
- In a terminal too short for the widgets above the input (an extension's, the
  panel of agents still running) and one answer row, a widget loses its bottom
  rows and the newest answer row stays.

**A long session on resume, and the resume pickers' cache (#951, ADR-0328)**

- The bound counts messages, not rows: one message longer than the screen is
  painted whole.
- `/history all` renders every message since the last compaction, as every repaint
  did in 0.1.2, and so does a repaint under `resumeTranscript: "all"`.
- For a session file over 1 MiB, the row's name is read from its name records alone
  and differs from a whole read's in three cases: a name record after a corrupt
  line still names the row, a record whose type is spelled with JSON escapes (aelix
  never writes one) does not, and a file with bytes that are not UTF-8 is named by
  its last valid record, though reopening it fails.
- Two aelix listing one folder at once can each write the cache; the later write wins,
  and what the other read is read again next time.
- A session file edited in place to the same size within the same `mtime_ns` shows
  the row facts cached before the edit until it changes again.
- A byte that is not UTF-8 in the first read buffer of a session file makes
  `/resume` and `aelix -r` fail for that folder, as in 0.1.2.

**Archiving, removing and restoring sessions (#952, ADR-0329)**

- Nothing is deleted automatically: the trash has no size or age limit and grows
  until `aelix sessions empty-trash`. Whether aelix should delete old sessions after
  a retention period, and with which default, is a question ADR-0329 leaves to the
  maintainer; `prune` is the manual form of it.
- `aelix sessions` acts on the sessions of the directory it runs in; another
  directory's session is reached by its path (`restore <path>`), or by running it
  there.
- A session open in `aelix-server` is not seen as open, and can be moved while it
  is written (read from the code, not run). The same holds on a filesystem without
  file locks.
- A delegated agent's session opened between the check and the move of its folder
  can be moved under its writer.
- A refused move leaves a `<name>.jsonl.lock` file, and the folder it made, in the
  archive or the trash for a session that never arrived there (measured on POSIX).
  A later move reads only the `.jsonl` and the folder, so the lock file changes no
  outcome.
- On Windows a session another program holds open cannot be moved; the refusal is
  tested with a simulated error only.
- `aelix sessions list --archived` writes the list cache into the archive folder it
  lists, as the pickers do in theirs.
- `/a/b-c` and `/a-b/c` share one encoded session folder (an encoding older than
  this release), so `aelix sessions list`, `prune` and `empty-trash` act on both
  projects' sessions.
- A working-directory folder that is a symbolic link into `.archive/` or `.trash/`,
  and a `.jsonl` placed directly in `.archive/`, are seen by the recent-session
  scans, and `aelix -r <id>` takes the first prefix match over an exact id, as
  before this release.

**Thinking levels from a host or an extension (#949, ADR-0239)**

- The harness constructor's `thinking_level` (`AgentHarnessOptions`, an embedder's
  value) is not checked. `set_thinking_level` refuses a value that is not a level,
  and `--thinking`, a profile's `thinking:` and a delegated agent's level are
  checked where they are read, as before.
- `RpcClient.set_thinking_level` drops the answer, as pi's `RpcClient` does, so a
  Python program that drives aelix through it is not told of a refusal (read from
  the code, not run).

### Added

- **18 models the catalog was missing**, folded back from models.dev and
  OpenRouter with `scripts/refresh_catalog.py --apply` (RELEASING.md "Before
  every release"). Both lists were fetched on 2026-12-15 at 21:31Z, and the
  plan over them equals the plan over the copies fetched at 21:30Z. The catalog
  goes from 2150 to 2168 rows across the same 35 providers. Compared row by row,
  neither the generator nor the review removed, moved or changed a shipped row.
  A second dry run at 21:38Z proposes nothing and no `off` or floor fill. The
  new rows, by wire:
  - 11 on Chat Completions: DeepSeek V4.1 Flash 1214 on OpenRouter, Hugging
    Face's router and Cloudflare Workers AI, with the levels OpenRouter's public
    list or models.dev names; GLM 5.3 `:free` on OpenRouter, with OpenRouter's
    levels; four Cohere Command rows on Hugging Face; Inkling 2 Small on
    `cerebras`, with the seven levels models.dev lists; Qwen4 35B-A3B on
    `nvidia`, which sends no effort, as its shipped rows do; and opencode's
    `deepseek-v4.1-flash-fast`.
  - 7 on an Anthropic endpoint: 3 on Vercel's gateway (DeepSeek V4.1 Flash 1214,
    QuiverAI Arrow 2.5 and Arrow 2.5 Telos), as every Vercel row is, and MiniMax
    M4 Highspeed and DeepSeek Flash on `minimax` and `minimax-cn`.

  Each uses an endpoint some shipped row of its provider already uses. pi.dev
  lists 13 of the 18: 12 of those on pi.dev's endpoint, and 12 with the same
  thinking levels as pi.dev's row (6 with a map, 6 with none on either side). The generator skipped 379 others by its own rules (276 cannot
  call a tool, 101 have no transport to inherit, 2 have no output or context
  limit). The review corrected 5 of the new rows by hand. None was measured
  against a provider:
  - MiniMax M4 Highspeed on `minimax` and `minimax-cn` inherited MiniMax M4's
    `forceAdaptiveThinking` but no thinking levels, so it offered `off` (sent as
    `thinking: disabled`) and `minimal`, and neither `xhigh` nor `max`. It now
    has MiniMax M4's levels, `low` to `max` with no `off`, as pi.dev's rows do;
    models.dev lists effort `low` to `max` with no toggle.
  - DeepSeek Flash on `minimax` and `minimax-cn` took the same flag and no
    levels. It now offers `low`, `high` and `max`, the efforts models.dev lists,
    and no `off`, as pi.dev's rows and every MiniMax row that thinks adaptively
    do. models.dev also lists an on/off toggle for it; whether MiniMax takes
    `thinking: disabled` there is unmeasured.
  - opencode's `deepseek-v4.1-flash-fast` takes the DeepSeek V4.1 Flash map
    (`off`, `low`, `high`, `max`), as opencode's shipped V4.1 Flash rows do
    (ADR-0266's rule for a map-less DeepSeek V4 row). models.dev lists `low`,
    `high` and `max` for it, with a toggle.
- **Old sessions can be archived, removed and restored.** In `/resume`, Ctrl+X archives
  the highlighted session and Ctrl+D moves it to a trash, each after a question on
  the help line (Enter yes, Esc no); the row leaves the list in place, and a session
  another aelix has open is refused. `aelix sessions` lists this directory's
  sessions and archives, removes, restores, prunes those last used more than N days
  ago (`prune --older-than N --archive|--remove`, listed first, asked, `--dry-run`,
  `--yes`) and empties the trash, the only thing that deletes a session, after its
  own question. Archived and removed sessions sit in `~/.aelix/sessions/.archive/`
  and `.trash/` in the same layout, out of `-c`, `-r`, `-r <id>` and `/resume`;
  `--session <path>` still opens them. A move never replaces anything in the
  archive or the trash and refuses a session whose delegated agent is open
  elsewhere; `prune` takes the later of a session's recorded activity and its
  file's mtime and checks each one again before moving it; `empty-trash` deletes
  only the sessions its question counted, never through a link, and exits 1 naming
  what it could not delete. A session open in `aelix-server` is not seen as open.
  Nothing is deleted automatically (ADR-0329) (#952).

### Changed

- **A long session opens fast: every repaint of a loaded session (`/resume`, the
  startup paint of `-c`, `-r`, `--session` and `--fork`, `/import`, `/fork`,
  `/clone`) paints the newest 100 messages since the last compaction, under a line
  saying how many are left out, in one console write per 100 messages (one terminal
  write on POSIX).** Messages that show nothing are not counted. `/history` shows 100
  more and `/history all` all of them, counted from the conversation as it is after
  `/clear`, `/new`, a compaction or an extension's session switch;
  `resumeTranscript: "all"` (the
  **Resumed transcript** row in `/settings`) paints everything. The model still gets
  the whole conversation. A synthetic 3,200-entry session took 5.1 s to open at
  startup and 4.5 s through `/resume` on `45a7753e`, and takes 0.8 s and 0.25 s
  (lane's macOS machine, pty at 120x40, three runs each; ADR-0328) (#951).
- **`/resume` and the `aelix -r` menu keep each session's row facts in
  `.aelix-list-cache.json` in the session folder and read them again only from files
  that changed since (each file's first line is still read every time); a cache that
  cannot be read or written is skipped.** A file over 1 MiB is named from its `/name`
  records without decoding the whole file. A folder of 300 sessions of 1.2 MB listed in 1.71 s every time on
  `45a7753e`; now 0.17 s the first time and 0.034 s after (ADR-0328) (#951).

### Fixed

- **RPC `set_thinking_level` and an extension's `set_thinking_level` refuse a value
  that is not a thinking level (#949, ADR-0239).** In 0.1.2 they took any value
  (`banana`, `HIGH`, `5`, `null`), answered success, wrote it into the session and sent
  it as the next request's reasoning level; measured on `45a7753e` through
  `run_rpc_mode` and through a loaded extension. Now a value other than `off`,
  `minimal`, `low`, `medium`, `high`, `xhigh` or `max`, exactly as written, is answered
  `success: false` with `Unknown thinking level "banana". Valid levels: …` over RPC and
  raises `AgentHarnessError` in the extension's call, and the level, the session and
  the next request stay as they were (`tests/test_thinking_level_refused_949.py`). pi
  clamps such a value to the model's first level instead. A level the model does not
  offer, such as `xhigh` on a model without it, is still set and clamped when the
  request is built (#255). A session that 0.1.2 recorded such a value into still
  resumes, at the model's first level, and a `defaultThinkingLevel` that is not a level
  still starts as with no default, `off` fitted to the model (the same test file, through
  `--mode rpc`).
- **A streamed table row taller than the live window keeps its later cells, and a
  table that fits on screen reaches the scrollback in one layout (#948,
  ADR-0132).** While an answer streamed, the TUI committed all but its last 12
  lines, wherever they fell. A table row taller than that (a cell of 700 unbroken
  characters at 80 columns, or one of about 100 words) had its first lines put
  into the scrollback before the row was complete, and the cells after it in that
  row did not reach the screen until `/resume` drew them. A table whose header was
  committed before its rows arrived kept the header in the layout of the first
  rows, and a later, wider row moved every column under it. Now a table the answer
  ends with stays in the live tail while it fits in the rows the terminal has for
  the tail. Once a complete line follows it, its layout is final and the 12-line
  window alone decides its commits again. A taller table is committed in whole
  rows, never past the line where 0.1.2's window would have cut, the header alone
  when no row fits, never the row still arriving; a single row taller than those
  rows stays in the tail until the rows under it fill them, its newest lines on
  screen. Measured on a 900-character cell followed by two short cells: every cell
  once and the scrollback equal to one render of the answer, at 80 and 120 columns
  (`tests/tui/test_stream_table_rows_948.py`); in a real pty at 80x24 and 80x16,
  where 0.1.2 showed that row's later cells 0 times, each now shows once; and with
  `qwen/qwen3.6-35b-a3b` on OpenRouter at 80x24, a 21-row table whose first row
  holds a 150-word cell, each cell and row once. At every update of 325 streams of
  tables a later row widens, at no room and rooms of 9, 12, 13, 17 and 33 rows,
  the commits never held more lines than 0.1.2's. Answers without a table taller
  than the window commit what they did in 0.1.2, byte for byte (420 hashes of 14
  answers at 40, 80 and 120 columns; the 69 that differ are the three answers with
  such a table). Not covered: rows already committed keep their layout when a
  later, wider row arrives, which happens where a table is taller than the rows
  the terminal has for it (in a pty at 80x16, an 11-row table's header went out
  alone and kept an earlier layout, as in 0.1.2), and a header committed while the
  first row was still growing keeps the columns it had then; a table inside a list
  item or a block quote still has the 12-line window; resizing the terminal
  mid-answer keeps the width the answer started with, as in 0.1.2; and at 15
  columns or fewer a streamed table can still lose letters that one render shows
  (at every width from 2 to 160, 225 of 17,311 streams of seven tables; 0.1.2:
  428, at up to 26 columns).
- **The newest streamed lines stay on screen when the frame is taller than the
  terminal (#706, ADR-0287).** With lines queued under a streaming answer
  (steering, follow-ups, a `!` block) in a short terminal, the window above the
  input was cut from the bottom, so the lines the model had just written were
  hidden while older ones stayed. Now that window is given only the rows the
  terminal has for it, and the stream's oldest rows go first: a widget there (an
  extension's, the panel of agents still running) keeps its rows as in 0.1.2 while
  the window holds them and one answer row, and where it cannot, the widget loses
  its bottom rows and the newest answer row stays. Measured in a pty while the
  answer paused after its 30th line: at 80x24 under five queued lines, 0.1.2
  showed lines 25 to 29 and this shows 25 to 30; at 80x16 under three, 0.1.2
  showed 25 and 26 and this shows 28 to 30. With a 6-row widget over a 25-row
  table paused after its row `R21`: at 80x24 under five queued lines both show the
  widget whole, 0.1.2 over `R11` to `R15` and this over `R17` to `R21`; at 80x16
  under three, 0.1.2 showed the widget's first five rows and no answer row, this
  its first four and `R21`; at 80x9, `PANEL1` against `R21`. In the chrome, read
  from the window's own render, the window holds exactly the newest rows the
  stream is lent, at 80x24, 80x16, 80x9 and 120x40
  (`tests/tui/test_stream_table_rows_948.py`).

## [0.1.2] - 2026-12-14

Cut as the tag `v0.1.2` (distribution version `0.1.2`): on 2026-12-14 the owner
asked for the next version, with what can be improved, bugs among them:
"버그 등 개선할 수 있는것들 해서  다음버전으로 출시하세요". The number 0.1.2, the
version after 0.1.1, is the lead's reading of "다음버전" ("the next version"). It is
not a one-issue patch. Its product changes since `v0.1.1` are `aelix --update` and
the TUI's launch-time offer to update and restart (#124, under *Added*); the
delegation limits as settings with rows in `/settings`, and with them an
extension's number row (#947), and `/agents default` with its picker (#945), under
*Added*; nine fixes to the install line, in `install.sh` and `install.ps1`, under
*Fixed*: the one for #934, which installs each release beside the one that runs and
then switches to it, and those for #936, #937, #939, #461, #462, #464, #932 and
#941; three fixes in the TUI and the profile parser, under *Fixed*: markdown tables
that fold a long word (#946), `/thinking <level>` (#582) and an unquoted `thinking:
off` (#400); and 99 catalog rows (under *Added*). Every commit since `v0.1.1`
belongs to those issues, to the catalog fold-back or to the lock's filelock bump
(under *Changed*), and two of them change tests only (`git log v0.1.1..` on the
release tree). Under Semantic Versioning a 0.x version is initial development:
anything may change before 1.0.0, so this release makes no compatibility promise
beyond what the entries below state. Windows stays experimental (the README's
*Platform support*).

Complexity trend (#293, ADR-0300 §9), from `scripts/check_complexity.py --trend`
(radon 6.0.1 over `packages/` and `src/`) on the release tree:

- the trend value, each function, method and closure counted once: 7148; CC > 20: 149;
  CC > 50: 12.
- the 2026-09-19 way, radon's recursive count, which counts each method twice (for
  comparison, not the trend value): 10335; CC > 20: 187; CC > 50: 13.

### Known limitations

Of the 41 issues 0.1.1's Known limitations named, 38 are still open in 0.1.2 (each
read with `gh issue view` on 2026-12-14), so the lines below that name them are
0.1.1's, unchanged. The README's *Known limitations* describes the same issues at
more length, beside its standing limits (#6, #52, #110), and Windows stays
experimental. The three that closed are #926, which the extensions group is named
after, #464, and #582, which this release closes: its line is gone. Two issue lines
are new, both filed on 2026-12-14 from this release's own reviews: #948, under
everyday use, and #949, which is what #582 left, under scripts and RPC hosts. In
the extensions group (#926) the line on `uv tool upgrade aelix` no longer cites
#464 as open: it says what the upgrade does over the layout #934 brought in, as
measured for #464. One line of that group is new, what #936's naming leaves out
(ADR-0321's note of 2026-12-02); its other lines are 0.1.1's. The last two groups are
new in 0.1.2: what the install line's versions layout and its constraints still
leave open (#934, #939 and #932: ADR-0322's Known limits and notes, ADR-0324's
Known limits and Not measured), and what `aelix --update` and its dialog leave open
(#124: ADR-0323's Notes and Not covered). Each ADR has the full list.

**In everyday use**

- #138: a session file keeps every prompt, tool argument and tool result
  verbatim, with no redaction.
- #569: near a full context window, an answer cut at the shrunken output limit
  stays the turn's answer, and its tool calls still go to execution with what
  the adapter recovered of their arguments (read from the code; whether a cut
  argument passes validation was not measured).
- #481: `/logout` of an OAuth login in one aelix does not reach another aelix
  that is already running: that one sends its cached token until the token
  expires, then fails. Restart other sessions after it.
- #499: `defaultThinkingLevel` applies only at launch. After `/model` from a
  model that cannot reason to one that can, thinking stays off until
  `/thinking`.
- #948: while an answer streams, a table row taller than the 12-line live window
  (a cell of 700 unbroken characters at 80 columns, or one of about 100 words) has
  its first lines committed before the row is complete, and the cells after it in
  that row do not reach the screen. They are in the session, and `/resume` draws
  them.
- #739: for a `models.json` model with `cost` set, RPC `get_session_stats`
  reports `0.0` and `/cost` `n/a` (measured on a custom provider's model);
  after a delegation both show only the delegated agent's share. A
  `modelOverrides` cost is ignored over RPC (the TUI was not measured).
- #557: an `SSL_CERT_FILE` that names a missing file makes `aelix -p` print an
  unrelated traceback and an `[Errno 2]` that names no file, measured with the
  OpenAI SDK client (the Anthropic and Google adapters were not).
- #560: google-vertex rows for Claude and partner models are sent Gemini's
  request format and cannot work (read from the code, not run).
- #793: under the opt-in `--permission-mode auto`, with dash as the shell, a
  few forms run without a dialog: `(( 1>FILE ))` creates `FILE` (a redirection,
  not a command), and `(( crontab -r ))` is allowed although dash would run
  `crontab -r` (classified only; dash's reading was checked with `echo` in the
  command's place). With dash, ksh93 or mksh, `echo $[2>FILE]` creates `FILE]`.
  A write to a protected path such as `~/.bashrc` is still refused.
- #157: with `--agent <profile> --model <id>`, the notice says
  `CLI flags override model` and does not name the model the profile asked for.
- #377: the `/model` picker's detail line names the provider's environment
  variable as the key's source, wherever the key comes from.
- #378: in the TUI, a prompt on a model not found at startup is refused with the
  general `could not be resolved to a known API protocol` text, not the
  not-found reason.
- #168: a saved session drawn again (`/resume`, `--continue`) shows an `edit`
  result without its diff and a `bash` result without its `exit N` row; a saved
  tool result keeps no `details` (read from the code).
- #265: the guide lists are kept by hand, not generated from the guide files.
  The README's *Docs* line links 10 of the 16 guides; `aelix docs` and
  `docs/guides/README.md` list all 16.
- #267: no CI gate fails when a slash command, an RPC command or an environment
  variable has no doc entry. On 2026-09-12 the issue counted 20 of 36 slash
  commands, 29 of 29 RPC commands and 34 of 65 environment variables, among
  other surfaces, with no doc entry; these were not re-counted for 0.1.0.

**Scripts and RPC hosts**

- #543: `aelix -p` exits 0 on an answer cut at the output-token limit, with
  nothing on stderr.
- #875: `message_update`, `get_session_stats` and `agents/run` can carry a `NaN`
  or `Infinity` cost, which a strict JSON reader rejects.
- #855: after a host's `children/stop` on a background agent, the `aelix_child`
  end frame says the session stopped it and the model's job result says the
  user did with `/jobs`.
- #876: for an extension that failed to load and whose file name holds a lone
  surrogate, `selections/set` answers its read-only tool row's key as an unknown
  row, and the row shares its `group` with the U+FFFD spelling.
- #865: a host cannot yet observe where an in-flight input came from, or when it
  was consumed or withdrawn.
- #949: RPC `set_thinking_level` and an extension's `set_thinking_level` take any
  string as the level and hand it to the session (read from the code, not run).
  #582 made the TUI's `/thinking <level>` check it and left these two. Send a
  level's name in lower case.

**Extension authors**

- #545: `ctx.abort()` stops retries, not a model request that is still
  streaming.
- #674: a turn an extension starts with `trigger_turn=True` while the TUI is
  idle ends only with the double Ctrl+C that quits aelix.
- #692: a tool that catches cancellation and keeps running holds the turn, and
  after a parallel batch it holds `/exit` and the first SIGTERM. Built-in tools
  are not affected.
- #713: an extension dialog opened while another dialog is open replaces it, and
  the first never returns.
- #714: an extension shortcut handler that raises writes its traceback over the
  TUI's input line and footer. An invalid descriptor module's warning prints
  before the first screen. The other 36 such warnings, for themes, widgets and
  descriptors among them, take the same path in the code; they were not each
  run.
- #715: `ctx.ui.custom()` components receive no keys, and Esc does not close
  them.
- #851: an `input` or `before_agent_start` handler that never returns holds
  `/new`, `/resume` and quit until it returns. Over RPC such a dialog ends after
  300 s.
- #839: a `tool_result` hook that raises, or that rewrites a cancelled
  delegation's result to exactly the cut marker, lets the report copy sent with
  the next prompt carry the unmasked text.
- #878: `aelix extension update <name>` can reinstall the older version a bundle
  pinned, and exit 0, when the newer wheel dropped its `aelix.extensions` entry
  point.
- #373: a new session whose `session_start` handler starts a turn opens in the
  TUI with `↻ Resumed session (N messages)`.
- #372: on a launch whose route is not decided yet, a turn a `session_start`
  handler requests without waiting is refused after the handlers end, with a
  reason that says they are still running.
- #259: code that calls the Google or Vertex adapter itself with
  `reasoning="off"` as a string does not turn thinking off; `--thinking off` and
  `/thinking off` are not affected.

**Windows (experimental)**

- #46: `auth.json` has no cross-process lock. Two aelix processes saving or
  refreshing a login at once can lose one update, or every saved login.
- #584: "Trust parent folder" from inside a junction or symlink saves the link's
  parent, not the real project's.
- #881: the holder of a session open in another window is reported as unknown.
- #107: piping into `aelix` from a source that never writes hangs with no
  message; `AELIX_STDIN_TIMEOUT` applies only on macOS and Linux.

**Dependencies**

- cryptography stays at 48.0.1, the owner's call of 2026-11-24: 49 and later
  publish no macOS universal2 or x86_64 wheels and no win32 wheels. Three
  advisories stay open against 48.0.1; aelix imports cryptography only for
  Ed25519 extension signing.
- Pillow 13 resizes a big-endian 16-bit TIFF (`I;16B`) to different pixels than
  11.3.0 did. `read` and `@file` treat a TIFF as text, so neither reaches it.

**Updating with extensions installed (#926, ADR-0321)**

- Re-running the install line carries an extension installed from a package
  index as `name==version` from the installer's own index configuration (PyPI
  unless uv is configured otherwise), not from an index registered with
  `aelix extension source add`. When that index answers other bytes, or nothing,
  the extension is not carried and is named with its command.
- `uv tool upgrade aelix` over an install-line install exits 1 and changes nothing,
  on the versions layout since #934 too: uv's receipt names as `--find-links` the
  line's download directory, which the line deleted (`Failed to read --find-links
  directory`, with `--reinstall` too), and `uv tool upgrade --all` passes over aelix
  (uv 0.11.19 and 0.13.12 on macOS with no session open, measured for #464, now
  closed: ADR-0322's note of 2026-12-02). uv 0.13.15 exits 2 there, with the same
  message and nothing changed (Linux docker, this release's upgrade check). The
  extensions stay because nothing changes. Re-run the install line instead, or `aelix --update`, which runs it for
  such an install (ADR-0323). Do not make that directory again: with it there, uv
  0.11.19's `uv tool upgrade aelix` changed the current version's environment in
  place and removed an extension from it, and `--reinstall` reinstalled into it in
  place with uv 0.11.19 and 0.13.12 (macOS). CI's upgrade checks make that
  directory again, so they check that state, not this one.
- An editable extension the receipt asked for with extras is carried without
  them, and its line says so.
- A distribution restored at start can be imported in that start, but a `.pth`
  file it ships is read only at the next start.
- `aelix extension restore` and an interactive start restore only the last
  install record of an extension, when it is at its pin and no later record
  could be a newer install of it. A record with no name is never restored:
  `aelix extension source add` writes one, and so did 0.1.0 and earlier for an
  install over an installed extension. Every named record before a record with
  no name that is of no recorded extension is kept out of the start and of
  `restore --all`, each listed with `aelix extension restore <name>`, which
  restores it.
- For a record that is not restored, aelix prints the command for the record it
  reads as the latest. #926's verify round 4 ran three flows, each after a `uv
  tool upgrade aelix` wipe, where that reading is wrong; in none was anything
  installed by itself: `install A` then `install B --no-verify`; `install A`
  then `source add` of commit B of the same repository; and 0.1.0's records of
  `install A`, `install B --repin`, `install A --repin`. Reinstall the commit you
  want with `aelix extension install git+URL@<commit> --repin` (not run from
  these states).
- Read from the code, not run: records 0.1.0 and earlier wrote for `install A`,
  `install B` of another source of the same distribution (A removed by hand in
  between) and `install A` again print B's command, though A is the latest; and
  an install over an installed extension from a source archive (`.tar.gz`) or a
  bundle still writes a record with no name.
- An extension that is in the new environment though it was not carried gets no
  line of its own from the installer when the carry could not compare it (no
  `RECORD`, or a source it cannot reproduce) or its new `METADATA` cannot be read:
  with nothing else carried, the verify's header names it; beside a carried one,
  only `aelix extension verify` judges it (#936, ADR-0321's note of 2026-12-02).
- install.ps1 was not run on Windows for #926 outside CI: its Step 5 ran under
  pwsh 7 on macOS with stub programs, and once in full with real uv; Windows
  PowerShell 5.1 was not run. CI's `install.ps1 e2e` jobs run the whole script
  on Windows.

**The install line's versions layout and constraints (#934, ADR-0322; #932, ADR-0324)**

- A later install deletes an old version once it sees nothing run from it and no
  link leads into it, so a session it does not see can lose its version. On POSIX
  that is a session started through uv's tool path (`$(uv tool dir)/aelix/bin/aelix`)
  rather than the `aelix` launcher, which the installer's count of open sessions
  leaves out too, and a process whose argv no longer names its interpreter, unless it
  is a macOS framework-build Python. Read from the code, not run: a session that
  names its version through a symlinked alias of the versions directory (neither its
  physical path nor the one the install uses), a process started between the scan
  and the deletion, and another user's session of a shared install, on Linux with
  `/proc` mounted `hidepid=2` and on macOS.
- On Windows a session is matched to its version through the junctions and symbolic
  links on the version's path. That ran with symlinks under pwsh 7 on macOS;
  Windows PowerShell 5.1's match, which the switch waiter uses, and a junction in
  `%LOCALAPPDATA%` or in uv's tool directory's path were not run on Windows. A
  `%LOCALAPPDATA%` spelled with a `subst` or mapped drive letter or an 8.3 short
  name would still hide a session from the deletion (read from the code, not run).
- The Windows switch depends on uv's trampoline canonicalizing its python path,
  which keeps a session on its own version's directory; uv's source carries a TODO
  that may revert that for scripts, and CI's session check fails the day it does.
- On Windows, coming from an install made before #934, the switch waits for that
  install's sessions to close. A restart before they close, which ends the waiter,
  leaves the switch to the next run of the line (code; no restart was measured).
- On Windows, a uv tool directory that cannot hold a junction (a network share, a
  roaming redirection) was not measured: the install would stop before anything
  changes, or put the moved directory back, and say so.
- `uv tool uninstall aelix` does not remove an install-line aelix, and uv 0.11.19's
  empties the running version; the getting-started guide's *Upgrading and
  uninstalling* gives the commands that do. A hand-typed `uv tool install --force
  aelix` puts back the layout before #934, and on Windows with a session open fails
  half way with the launcher in use; aelix still starts, and the next run of the
  install line moves it back.
- An old version a session still runs from stays on disk until an install after
  that session ends. Sessions of two versions share `~/.aelix` (settings,
  sessions), as sessions of one version already did.
- `aelix extension install` from a session of an older version installs into that
  version, which is deleted after it ends; the next install carries what the
  current version holds.
- A directory, or a link to one, in the launcher's place stops the line before the
  switch (#939). install.ps1 does not look again for one made there while uv makes
  the launcher, and its check was not run on Windows: the rows run it under pwsh on
  macOS (ADR-0322's note of 2026-12-02). On Windows `[IO.Directory]::Exists` may
  also be true for a dangling directory symlink (inferred from .NET's source); the
  line then stops and asks for it to be moved.
- A launcher or uv's tool path left dangling into a version directory that no longer
  exists, then an install pinned to that version: the build goes into the directory
  the dangling links name, and one that fails its check is removed and leaves them
  dangling as before, while the last line says the aelix installed before is
  unchanged.
- A stale install lock whose pid another live process reuses stops the install, and
  the message names the lock to remove. Two installs that take over one stale lock at
  once leave a window between a lock check and the step after it.
- `curl … | sh` cannot report a download that failed before any byte: `sh` reads an
  empty script and exits 0, and so does `sh -c "$(curl …)"`. In a script, download
  the line first and then run it, or use `set -o pipefail` where the shell has it
  (the getting-started guide).
- With a uv before 0.13.0 and a download directory with a space, uv runs from the
  download directory. A relative `UV_CONSTRAINT` entry under a caller's directory
  with a space then stops the line with `File not found`, exit 1 and nothing
  installed (Linux docker, uv 0.11.19); a caller's directory or a `TMPDIR` without a
  space, or uv 0.13.0 or later, avoids it. Other relative `UV_*` paths the line does
  not make full (`UV_CACHE_DIR`, `UV_CONFIG_FILE` and the like) are read against the
  download directory, which the line removes (not measured: give them as full
  paths).
- A uv before 0.5.6 cannot install a pre-release of aelix, as before #932; the line
  says so and names `uv self update`.
- Not measured for #932: install.ps1 with a uv before 0.12, or before 0.5.6 (the
  `install.ps1 e2e` jobs bootstrap the newest uv; the rows run under pwsh on macOS
  with a stub uv), Windows PowerShell 5.1's `Push-Location` before a native call, a
  temp directory under a Windows profile with a space (a Linux docker row stands for
  it), and uv releases between 0.5.6 and 0.11.19, or between 0.11.19 and 0.13.12
  other than 0.12.23 and 0.13.0, which were run for the space split alone.

**`aelix --update` and the launch dialog (#124, ADR-0323)**

- Windows was not run: the `install.ps1` command (pwsh 7 on macOS parsed it;
  nothing ran), the wait for the restarted aelix and Ctrl+C during it, a background
  update kept alive after aelix ends (`CREATE_NEW_PROCESS_GROUP`), the removal of
  its download under Windows PowerShell 5.1, and the lookup of a pending version
  are code and stand-in tests only.
- `uv tool upgrade`, `pipx upgrade` and `pip install -U` were not run live; their
  restart path ran with a stand-in upgrade command. Those updates are unpinned: the
  package manager picks the version, which aelix checks after the write.
  `UV_TOOL_DIR` in the environment decides which tool directory `uv tool upgrade`
  writes, and another live session running from the same in-place tool environment
  is not protected: only this session is closed.
- A background update that hangs runs until it ends: there is no time limit, as the
  install line itself has none, and none for a foreground installer.
- A quit while the background update is still downloading leaves the downloaded
  installer in `$TMPDIR/aelix-update-*`; nothing runs it.
- Only the newest answer is kept, one skip record and one defer record: a feed that
  rolls back to a version skipped before an answer to another one asks about it
  again.
- In a terminal under 10 rows the dialog shows "Window too small", or its options
  with no body, and then takes no answer but Esc or Ctrl+C ("Not now").
- An extension that calls `self_update` or `update_check.check_for_update` itself
  bypasses the `checkForUpdates` setting and the offline gate, which aelix applies
  where it calls them.
- Only the TUI checks and asks: `-p`, `--mode json`, `--mode rpc`, ACP and a
  delegated agent never fetch the feed or ask.
- A SIGHUP from a real terminal closing during a turn with a restart pending was not
  provoked; its handler is the SIGTERM one.

### Added

- **99 models the catalog was missing**, folded back from models.dev and
  OpenRouter with `scripts/refresh_catalog.py --apply` (RELEASING.md "Before
  every release"). Both lists were fetched on 2026-12-13 at 17:40Z, and the
  plan over them equals the plan over the copies fetched at 17:39Z. The catalog
  goes from 2051 to 2150 rows across the same 35 providers. Compared row by row,
  the generator removed, moved or changed no shipped row; the review changed one
  by hand (below). A second dry run at 18:01Z proposes nothing and no `off` or
  floor fill. The new rows, by wire:
  - 60 on Chat Completions: 31 on OpenRouter (GLM 5.4, MiniMax M4, GPT-6.3
    Astra, Step 5, Ergo 1.0, Qwen4 35B, the Gemini Carbon, Neon and Hydrogen
    aliases and 13 `:tee` routes among them, 22 with thinking levels from
    OpenRouter's public list), 13 on Hugging Face's router (Qwen, LiquidAI,
    Xiaomi MiMo V2.6, Ergo, Reka, inclusionAI and RadixArk rows), 5 on `nvidia`
    (Kimi K3.1 Pro, Mistral Large 4, Inkling 2, Nemotron 3.5), which sends no
    effort, as its shipped rows do,
    and the rest on `opencode`, `opencode-go` and `together`.
  - 22 on an Anthropic endpoint: 17 on Vercel's gateway, as every Vercel row
    is, MiniMax M4 on `minimax` and `minimax-cn`, and MiMo V2.6 Pro UltraSpeed
    on the three Xiaomi token plans.
  - 6 on the Responses API: GPT-6.3 Astra and three Healthcare rows on
    `openai`, GPT-6.3 Astra and Muse Ember 1.1 on `opencode`, with the levels
    models.dev lists.
  - 11 on providers this build has no adapter for or that need Google Cloud
    configuration: 8 on Bedrock (GPT-5.4, 5.5 and 6.3 Astra, GLM 5.4, Claude
    Sonnet 5.5 `jp.`), 1 on Mistral and 2 Vertex DeepSeek V4.1 Flash rows.

  Each uses an endpoint some shipped row of its provider already uses. pi.dev
  lists 97 of the 99: 91 of those with pi.dev's `api` (82 with its base URL as
  well; the other 9 are opencode rows at `zen`, where every shipped opencode row
  is) and 78 with pi.dev's thinking map. The generator skipped 389 others by its own rules (277
  cannot call a tool, 110 have no transport to inherit, 2 have no output or
  context limit). The review corrected 6 rows by hand, 5 of them new. None
  was measured against a provider:
  - MiniMax M4 on `minimax` and `minimax-cn` arrived with no thinking map, on
    the budget path, offering `off` to `high`. It now thinks adaptively with
    MiniMax M3.1 Flash's levels: `low` to `max`, no `off`. pi.dev's rows carry `forceAdaptiveThinking` and
    that map, and models.dev lists effort `low` to `max` with no toggle.
    models.dev also says it takes no temperature; the adapter sends none on
    this row, because thinking is never disabled there.
  - Claude Sonnet 5.5's `jp.` Bedrock row offers `xhigh` and `max`, as its
    shipped Bedrock twins do (ADR-0266's `sonnet-5` rule). It is inert: this
    build has no Bedrock adapter.
  - opencode's `deepseek-v4.1-flash-ultra-fast` takes the DeepSeek V4.1 Flash
    map (`low`, `high`, `max`), as opencode's shipped V4.1 Flash rows do
    (ADR-0266's rule for a map-less DeepSeek V4 row). models.dev lists `low`,
    `high` and `max` for it. Like those rows it still differs from pi.dev's on
    `off` and on the thinking format.
  - opencode's `qwen3.8-omni-flash` uses Chat Completions at
    `https://opencode.ai/zen/v1`. It had inherited the Qwen rows' Anthropic
    endpoint. models.dev gives it no package of its own, so opencode's
    `@ai-sdk/openai-compatible` applies, which 66 of the 68 such shipped
    opencode rows follow. pi.dev's row is on Chat Completions, and its levels
    are the ones models.dev lists, as pi.dev's are.
  - The run's one `!` line: Hugging Face's `thinkingmachines/Inkling-2-Small`,
    a shipped row, no longer sends `reasoning_effort: "none"` for off.
    models.dev's Hugging Face row listed `none` when the fold-back of
    2026-11-25 added it and now lists effort `minimal` to `max` without it,
    and pi.dev's row hides `off`.
- **`aelix --update`, and a launch-time "update now?" in the TUI that offers to
  restart on the same session (#124, ADR-0323).** `aelix --update` reads the release
  feed at once and runs the update for the way aelix was installed: the install line
  from a downloaded file with `AELIX_VERSION` set to the new release's tag, `uv tool
  upgrade aelix`, `pipx upgrade aelix` or this interpreter's `pip install -U aelix`
  (a source checkout and an unknown install run nothing; on Windows only an
  `install.ps1` install updates from inside aelix). It runs a release only when the
  feed's tag is `v` + its version, says it could not read a feed that names no such
  release (exit 1, never "up to date"), and exits 0 only when `aelix --version` then
  prints the new version; a failed installer's own status passes through, and a
  Ctrl+C is one line and 130, with an installer already running waited for and none
  started after it (`tests/test_self_update_124.py`,
  `tests/test_self_update_ctrl_c_124.py`; live on macOS in a scratch `HOME`, from
  `0.1.0` installed by the line to `0.1.1`, and Ctrl+C in a pty with a stub
  installer). In the TUI, when the launch check finds a newer release and this
  install's update can run here (`uv` or `pipx` on `PATH` for those installs), a
  dialog asks "Update now / Not now / Skip this version" after startup, behind any
  open dialog. In its first half second on screen Enter, a digit or a row's letter
  does not answer it (the arrow keys move, Esc and Ctrl+C answer "Not now" at once).
  "Not now" and "Update now" put it off for that version for a day, "Skip this
  version" for good. "Update now" runs the install line in the background with a
  status line and `<agent dir>/update.log`, then asks "Restart now / Later"; a
  restart waits until no turn runs (an extension's too), keeps text in the editor by
  not restarting, and starts the new aelix on the session it ended on with the
  model, provider and thinking level it had then (when the launch typed
  `--api-key`, only the `--model`, `--provider` and `--thinking` it typed) and the
  launch's other options (POSIX exec; Windows starts it and waits). A SIGTERM or SIGHUP after "Restart now"
  ends aelix without a restart. A `uv tool`, `pipx` or `pip` install asks once more,
  "Update and restart / Not now", before it closes the session to update in the
  terminal, and closes nothing when stdin or stdout is not a terminal
  (`tests/tui/test_update_dialog_124.py`; pty captures at 120x40 with the method,
  the feed and the installer stubbed, and a real `openai/gpt-4.1-mini` turn for the
  restart). On Windows "Later" and exit 0 for an install from before #934 mean the
  new version starts once every session of the old one has ended. Windows was not
  run.
- **The delegation limits are settings, with rows in `/settings` (#947, ADR-0325).**
  How many agents the model may start for one of your prompts was the fixed number
  12, a session had no bound, and how many run at once (`backgroundJobs.limits.agents`)
  could be changed only by editing the file. Your global settings now take
  `delegation.maxPerPrompt` (1 to 100, default 12) and `delegation.maxPerSession`
  (1 to 1000; off by default), and `/settings` has `Agents per prompt`, `Agents per
  session` (0 = no limit) and, while background jobs are on, `Agents at once` (1 to
  16). A change of the first two in `/settings` applies from your next prompt, and a
  prompt that is running keeps the limits it started with; a change made in the file
  applies the next time aelix starts, so that nothing written during a turn lifts
  that turn's bound. A repository's `.aelix/settings.json` cannot set them. A refusal
  of either bound names the limit, its row and its key. One parallel call now runs
  as many of its tasks at once as `Agents at once` leaves free: four at the default,
  as before, and eight with it at 8. A background start whose call is cancelled while
  it starts is now counted (it was not, on the per-prompt bound either). A delegated
  agent still cannot delegate, and one call still carries at most 8 tasks.
- **An extension's row in `/settings` can be a whole number (#947, ADR-0325).**
  `register_setting(..., kind="int", minimum=..., maximum=...)` adds a row that asks
  for a number; the setter is given it brought into the range. A boolean
  registration is unchanged.
- **`/agents default`, and a picker under `/agents use` (#945).** After `/agents use
  <name>` nothing on screen said how to drop the profile again: the spelling was
  `/agents use --none`, shown only in an error's usage line. `/agents default` does
  it (`use --none` and `use --default` too), the line after a switch names it,
  `/help` lists it, and `/agents use` with no name opens a picker whose first row is
  "default (no agent profile)", with `✱` on the listed profile in force and the
  identity in force in its title. The default is no profile: a session launched with
  `--agent x` does not go back to x. `/agents use default` still names a profile, and
  its refusal is followed by the way back.

### Changed

- **The lock's filelock is 4.3.0 (Dependabot's #944).** 30 advisories of low and
  medium severity were open against 4.2.1, the version `uv.lock` held; 29 name
  4.3.0 as the first fixed version and one names 4.2.12, so 4.3.0 is past all of
  them. The SBOM names 4.3.0 too. The lock is what a checkout and CI install. An
  install from PyPI or by the install line resolves filelock itself, within
  aelix-agent-core's `filelock>=3.12,<5`, and was not held to 4.2.1. The 3
  advisories against cryptography 48.0.1 stay open (the dependencies group above).

### Fixed

- **A markdown table in an answer no longer cuts a long word to `…` (#946).** A
  cell wrapped at spaces, and a word wider than its column (a path, a URL, an
  identifier, Korean written with no spaces) was cut to the column and ended in
  `…`; the rest was in the session and nowhere on screen. Such a word now continues
  on the next row of its cell. Where the terminal leaves the columns under 2 cells
  each, the table is written one row to a line instead, its cells separated by
  ` | ` (pi falls back to the table's markdown source in the same place). Which of
  the two a table gets depends on its column count and the width only, so it does not
  change while an answer streams; the cost is that a table whose cells are short
  enough to fit is still written as lines wherever its columns average under 2 cells
  (20 one-character columns under 80 cells wide, 9 under 36, 4 short ones under 16).
  Measured through the renderer on seven tables at the top level of an answer, at
  every width from 2 to 160 cells, with rich 14.3.4 and `TERM` set to a terminal: no
  character of the source missing, no `…` added, no row wider than the width; and a
  20-column table streamed at 60 cells reaches the scrollback equal to one render of
  it (`tests/tui/test_markdown_table_fold_946.py`). Not covered: a table inside a
  list item or a block quote where the nesting leaves it under two cells; `<br>` in
  a cell, which rich drops in every paragraph; and what the stream commits before a
  row is complete (#948). While an answer streams, a row taller than the 12-line live
  window has its first lines committed before its later cells arrive, and those cells
  do not reach the screen until the session is drawn again (`/resume`): a cell of 700
  unbroken characters at 80 columns does it now, where it was cut to one line before,
  and a cell of 100 words did it before and still does; a streamed table's column
  widths also still move when a wider row arrives after earlier rows were committed.
  The value columns of the tables commands print fold too: `/session`'s
  path at 50 columns, `/agents show`'s file and model, `/agents list`'s model, tools
  and description, and `/mcp list`'s endpoint. `/agents list`'s NAME, SCOPE and ON
  columns and `/mcp list`'s server name stay on one row and can still be cut. A
  setting's description under `/settings` wraps instead of ending at the terminal's
  edge.
- **`/thinking <level>` refuses a string that names no level (#582).** `/thinking
  HIGH` or a typo was recorded in the session as typed and the request went out at
  the model's first level, usually `off`, under a green `thinking → …` line. The
  level is now lower-cased, and an unknown one is answered `Unknown thinking level
  "…". Available levels: …` with nothing changed, as pi does. A real level the model
  does not offer is still set and shown with the tier it is served at. This is the
  TUI command; RPC `set_thinking_level` and an extension's call still take any
  string (#949).
- **`thinking: off` in an agent profile loads without quotes (#400).** YAML reads an
  unquoted `off` as false, and the profile was refused with `thinking must be one
  of … (got False)`.
- **A pre-release of aelix installs, and the line goes back to one, with a uv from
  0.5.6 to before 0.12 (#932, ADR-0324).** uv 0.11.19 takes a pre-release only for
  a requirement that names one, and since 0.1.0 is on PyPI the siblings that
  `aelix==0.1.0b2` pins were none: `AELIX_VERSION=v0.1.0-beta.2` stopped with `No
  solution found ... pre-releases weren't enabled` and exit 1, over v0.1.1 or in an
  empty HOME (macOS), and over v0.1.0 in Linux docker. Every `uv tool install` of
  both installers now takes `--constraints` with aelix's four distributions at the
  release's version, by the file's full path, from the directory the line runs in
  as before. Only a uv before 0.13.0, which splits a `--constraints` value at
  spaces, with a temp directory that has a space (a `TMPDIR` with one on Linux, a
  profile such as `C:\Users\Jane Doe` on Windows) runs from the download directory
  with the file named there, and a relative `AELIX_PYTHON` path,
  `UV_PYTHON_INSTALL_DIR` or `UV_CONSTRAINT` entry is made a full path for it first.
  The caller's `UV_CONSTRAINT` entries go on as more `--constraints`. A uv before
  0.5.6, which has no `--constraints` for `uv tool install`, gets the command from
  before #932 and a line saying a pre-release may not resolve and that `uv self
  update` gives a newer uv. Measured with this line in a scratch HOME on macOS:
  v0.1.1, then beta.2, then v0.1.1 exit 0 each with uv 0.5.6, 0.11.19 and 0.13.12
  (beta.2 as 0.1.0b2); with 0.5.5, 0 / 1 (`No solution found`, as before #932) / 0;
  with uv 0.11.19, a relative `UV_CONSTRAINT` from a directory with a space and a
  relative `UV_PYTHON_INSTALL_DIR` install, and `aelix` runs after the line. In
  Linux docker with a `TMPDIR` with a space, v0.1.1 then beta.2 exit 0 with uv
  0.11.19, where the line before this fix round stopped on the first with `File not
  found`, and with uv 0.13.12. There, with uv 0.11.19, a relative `UV_CONSTRAINT`
  from a directory that has a space still stops with `File not found` (ADR-0324's
  known limits). The `install.sh e2e` job on ubuntu downgrades to beta.2 with uv
  0.11.19 and a `TMPDIR` with a space. install.ps1 with a uv before 0.12 was not run.

- **install.ps1 finds the uv it just installed wherever the Astral installer put it
  (#462).** It looked only in `.local\bin` under `USERPROFILE`, so with
  `UV_INSTALL_DIR`, `CARGO_DIST_FORCE_INSTALL_DIR`, `UV_UNMANAGED_INSTALL`,
  `XDG_BIN_HOME` or `XDG_DATA_HOME` set the line stopped with `uv still not found
  after install` right after installing uv. It now looks where Astral's install.ps1
  0.13.12 puts uv, in that installer's order, as install.sh has since #279, and the
  failure names every place it looked. In a cargo home both installers now look in
  its `bin` first, as Astral's installers put uv there, so a stale uv beside it no
  longer wins; a directory named `uv` is passed over; and the cargo home's `bin`,
  where an Astral installer before 0.5.0 puts uv, is the last place looked. Run under
  pwsh on macOS with a stand-in for Astral's installer
  (`test_install_ps1_uv_bootstrap.py`); on Windows only by the `install.ps1 e2e`
  job's pass with uv off PATH, `UV_INSTALL_DIR` set and the default directory's uv
  moved aside.

- **With no HOME, the install line says why it found no uv (#464).** With HOME
  and every uv directory variable unset, Step 2 stopped with `uv still not found
  after install (looked in:)`. Which message you get now depends on Astral's
  installer: when it finds no home directory either, it stops itself (its 0.13.12
  under dash: `_install_dir_expr: parameter not set`), and install.sh's `uv install
  failed` now says HOME is not set and names the variables; when it finds one with
  `getent`, Step 2 says HOME is not set, names the variables the uv installer chooses
  from and, with only HOME missing, that `~/.local/bin` was not looked in.
  install.ps1, whose Astral installer ends the script with its own `exit 1`, says
  `$HOME` is empty before running it. `UV_VERSION` now installs that version of uv,
  with Astral's installer for it (`https://astral.sh/uv/<version>/install.sh`); it
  used to set `UV_INSTALL_VERSION`, which no Astral installer reads, so the newest uv
  was installed. The `uv tool install failed` error starts on its own line.

- **A failed install no longer exits 0 on macOS's `/bin/sh` (#461).** install.sh
  runs under `set -eu` with an EXIT trap that cleans up; bash 3.2, macOS's `/bin/sh`,
  runs that trap with `$?` at 0 after an error that stops the shell itself, and the
  line then exited 0. With an unset variable read right after the traps, macOS
  `/bin/sh` and `/bin/bash` exited 0 (dash 2, busybox `sh` 2, bash 5.2 1); now the
  trap keeps the status it is given and keeps a 0 only after the script's last line,
  so the line exits 1 there. No such error was found on the line's own path; the
  rows inject one (`test_install_exit_status.py`). `die`'s 1, INT's 130 and TERM's
  143 are unchanged, and now survive a removal in the cleanup that fails (it used to
  end the trap with exit 1 and leave the lock and the download directory, under sh,
  bash and dash). A closed terminal (HUP) now cleans up and exits 129; dash used to
  leave the download directory.

- **install.ps1's switch waiter gets a park root at a drive root whole
  (#941).** When an aelix from before #934 still ran, the line left the
  new version pending and started a hidden waiter with its paths in quotes; with
  `UV_TOOL_DIR=D:\tools` the park root is `D:\`, whose backslash escaped the closing
  quote, and the waiter got `D:"` with the next path glued on. Trailing backslashes
  are now doubled before the quote (`test_install_ps1_waiter_quote.py`, under pwsh
  on macOS, whose `Start-Process` splits by the Windows rules too).

- **Re-running the install line while aelix runs works, and the open sessions keep
  running (#934, ADR-0322).** On Windows the line stopped with `os error 5` or `32`
  when an aelix session was open, after uv had already deleted half of aelix's
  environment, so neither version started (#934's table, windows-latest, Windows
  PowerShell 5.1, uv 0.13.10); on Linux and macOS it replaced the files an open
  session imports from. Both installers now build each release in a directory of
  its own (`%LOCALAPPDATA%\aelix\versions` on Windows,
  `${XDG_DATA_HOME:-~/.local/share}/aelix/versions` elsewhere) and switch to it only
  after its own `aelix --version` prints the release's version: on Windows by
  pointing a junction behind the `aelix.exe` launcher, which is never rewritten once
  it exists; elsewhere by replacing the launcher symlink with one to the new
  version. An open session keeps the version it started with until you restart it,
  and the installer says how many there are; a version is deleted only after a
  switch (on Windows, also once a switch is left pending, below) and only when
  nothing runs from it (on macOS also a session on a framework-build Python such as
  Homebrew's, whose command line does not name its version), by that install or a
  later one. An install made before this release is moved
  aside the same way: on Windows, while one of its sessions is open, the new version
  waits beside it and a hidden waiter switches when the last of them closes (until
  then `aelix` starts the old version, and the installer says so). One install runs
  at a time. A failure at any step leaves the installed version as it was, and the
  last line says so; the interpreter hint now follows a failure only when no
  interpreter inside the request is installed. The extensions carried over
  (ADR-0321) are installed and checked in the new version. Measured end to end in
  the `install.ps1 e2e` (both shells) and `install.sh e2e` (ubuntu, macOS) jobs,
  from an install of v0.1.0 by the previous line with a session open (probe runs
  46445947643 and, on the installers after review round 2, 46515923138, four jobs green
  each; the later one also holds a session on Homebrew's Python 3.14 on macOS).
  `uv tool list` no longer lists aelix, and `uv tool uninstall aelix` no longer
  removes it: the getting-started guide gives the commands that do.

- **After an upgrade, the install line no longer reports another `aelix` as the one
  it installed (#937).** When an `aelix` other than the launcher in uv's tool bin
  came first on `PATH` (an activated virtual environment's, one pip or pipx
  installed, an older copy in another directory), both installers' last check ran
  that one: the line printed its version, then "done. 'aelix' is on your PATH.", and
  `aelix` in that shell kept starting it while the launcher started the new release
  (measured on macOS with `install.sh` at `e4753e62` run from a shell whose
  activated `.venv` holds aelix 0.1.0b2: the line printed `0.1.0b2`, the launcher
  `0.1.1`). The check now runs the launcher, and when another `aelix` comes first it
  names that one and the launcher, says to run `deactivate` when it is in the active
  virtual environment, and does not say "done"; a shell function or alias named
  `aelix` is named as one. A `PATH` entry that reaches uv's tool bin through a link
  or spells it in another case counts as uv's tool bin (on Linux and macOS so does
  another link to the launcher), and a launcher or uv that does not start is said
  without stopping an install that succeeded.
  `tests/packaging_gate/test_install_step6.py` runs each installer's Step 6 (108
  rows on macOS with pwsh, dash and bash; against `e4753e62`'s installers 84 fail,
  and the 24 that pass are those where the launcher or what starts it comes first on
  `PATH`, or `uv tool update-shell` fails), and both e2e jobs run the line with an
  activated environment's `aelix` first on `PATH` (on Windows PowerShell 5.1, pwsh 7,
  ubuntu's dash and macOS's sh).

- **The install line stops before the switch, with the installed aelix as it was, when
  a directory is where the `aelix` launcher goes (#939, ADR-0322 note of 2026-12-02).**
  `install.sh` switches by moving a link onto `<uv tool bin>/aelix` with `mv -f`, which
  moves it *into* a directory there (or a link to one) and exits 0 (macOS's and Debian
  trixie's mv), so the line went on: in a scratch install of 0.1.0 then 0.1.1 (macOS,
  uv 0.11.19) it exited 0, uv's tool path led to 0.1.1, 0.1.0 was deleted, and the
  launcher's place still held the directory, with the link inside it. Both installers
  now stop before the switch and name the directory, install.sh also when one is made
  there just before its `mv`; `install.ps1` stops before the branch that would take
  uv's tool path down to make a launcher there.
  `tests/packaging_gate/test_install_versions.py` adds 12 rows (a directory, a
  link to one, and one made after the check, under sh and three pwsh modes); against
  `f13aa78f`'s installers all 12 fail.

- **An extension the install line left out but that comes back anyway is named,
  and judged (#936, ADR-0321 note of 2026-12-02).** One that the carry check took out
  (its files, entry points or dependencies came out different), or that was left out
  when the install with the carried set failed, is installed again when something
  installed requires it (the release, another extension, a `--with` requirement of
  uv's receipt). The line said it was taken out, or not carried, and when nothing else
  was carried it skipped `aelix extension verify` too (#934's Codex review, uv
  0.11.19: the replaced module in the final environment, no verdict). After the last
  install a new `carry.py final` names each one that is there anyway, with whether it
  is what was installed before, and the verify runs whenever the new environment has
  an extension, carried or not; nothing in that step stops an install that has
  switched (`install.ps1` had exited 1 after the switch when a directory stood where
  the carry check writes its list). `tests/packaging_gate/test_install_carry.py` adds
  49 rows (9 in-process, 40 Step 5 rows under sh and three pwsh modes); against
  `f13aa78f`'s installers 44 fail. Of the 5 that pass, 4 put a directory where the
  new step writes its list, which those installers never read, and the fifth is the
  sh row of a directory where the carry check writes its list, which only
  `install.ps1` stopped on.

## [0.1.1] - 2026-11-26

Cut as the tag `v0.1.1` (distribution version `0.1.1`), a patch on 0.1.0: on
2026-11-26 the owner chose to ship #926 as 0.1.1 ("0.1.1 패치 릴리스 (권장)"). Its
product changes since `v0.1.0` are #926's, the six catalog rows under *Added* and
the agent-profiles guide sentence under *Changed*; the other product files that
differ change only the line numbers they cite (`git diff v0.1.0` on the release
tree). Under Semantic Versioning a 0.x version is initial development: anything
may change before 1.0.0, so this release makes no compatibility promise beyond
what the entries below state. Windows stays experimental (the README's *Platform
support*).

Complexity trend (#293, ADR-0300 §9), from `scripts/check_complexity.py --trend`
(radon 6.0.1 over `packages/` and `src/`) on the release tree:

- the trend value, each function, method and closure counted once: 7009; CC > 20: 150;
  CC > 50: 12.
- the 2026-09-19 way, radon's recursive count, which counts each method twice (for
  comparison, not the trend value): 10160; CC > 20: 188; CC > 50: 13.

### Known limitations

Every issue that 0.1.0's Known limitations named is still open in 0.1.1 (each
read open with `gh issue view` on 2026-11-26), so their lines below are 0.1.0's,
unchanged. The README's *Known limitations* describes the same issues at more
length, beside its standing limits (#6, #52, #110), and Windows stays
experimental. The last group is new in 0.1.1: what re-running the install line
and `aelix extension restore` still leave out, from ADR-0321's Known limits,
which has the full list.

**In everyday use**

- #138: a session file keeps every prompt, tool argument and tool result
  verbatim, with no redaction.
- #569: near a full context window, an answer cut at the shrunken output limit
  stays the turn's answer, and its tool calls still go to execution with what
  the adapter recovered of their arguments (read from the code; whether a cut
  argument passes validation was not measured).
- #481: `/logout` of an OAuth login in one aelix does not reach another aelix
  that is already running: that one sends its cached token until the token
  expires, then fails. Restart other sessions after it.
- #499: `defaultThinkingLevel` applies only at launch. After `/model` from a
  model that cannot reason to one that can, thinking stays off until
  `/thinking`.
- #582: `/thinking <level>` accepts any string. A typo or `HIGH` sends the
  model's first level, usually `off`.
- #739: for a `models.json` model with `cost` set, RPC `get_session_stats`
  reports `0.0` and `/cost` `n/a` (measured on a custom provider's model);
  after a delegation both show only the delegated agent's share. A
  `modelOverrides` cost is ignored over RPC (the TUI was not measured).
- #557: an `SSL_CERT_FILE` that names a missing file makes `aelix -p` print an
  unrelated traceback and an `[Errno 2]` that names no file, measured with the
  OpenAI SDK client (the Anthropic and Google adapters were not).
- #560: google-vertex rows for Claude and partner models are sent Gemini's
  request format and cannot work (read from the code, not run).
- #793: under the opt-in `--permission-mode auto`, with dash as the shell, a
  few forms run without a dialog: `(( 1>FILE ))` creates `FILE` (a redirection,
  not a command), and `(( crontab -r ))` is allowed although dash would run
  `crontab -r` (classified only; dash's reading was checked with `echo` in the
  command's place). With dash, ksh93 or mksh, `echo $[2>FILE]` creates `FILE]`.
  A write to a protected path such as `~/.bashrc` is still refused.
- #157: with `--agent <profile> --model <id>`, the notice says
  `CLI flags override model` and does not name the model the profile asked for.
- #377: the `/model` picker's detail line names the provider's environment
  variable as the key's source, wherever the key comes from.
- #378: in the TUI, a prompt on a model not found at startup is refused with the
  general `could not be resolved to a known API protocol` text, not the
  not-found reason.
- #168: a saved session drawn again (`/resume`, `--continue`) shows an `edit`
  result without its diff and a `bash` result without its `exit N` row; a saved
  tool result keeps no `details` (read from the code).
- #265: the guide lists are kept by hand, not generated from the guide files.
  The README's *Docs* line links 10 of the 16 guides; `aelix docs` and
  `docs/guides/README.md` list all 16.
- #267: no CI gate fails when a slash command, an RPC command or an environment
  variable has no doc entry. On 2026-09-12 the issue counted 20 of 36 slash
  commands, 29 of 29 RPC commands and 34 of 65 environment variables, among
  other surfaces, with no doc entry; these were not re-counted for 0.1.0.

**Scripts and RPC hosts**

- #543: `aelix -p` exits 0 on an answer cut at the output-token limit, with
  nothing on stderr.
- #875: `message_update`, `get_session_stats` and `agents/run` can carry a `NaN`
  or `Infinity` cost, which a strict JSON reader rejects.
- #855: after a host's `children/stop` on a background agent, the `aelix_child`
  end frame says the session stopped it and the model's job result says the
  user did with `/jobs`.
- #876: for an extension that failed to load and whose file name holds a lone
  surrogate, `selections/set` answers its read-only tool row's key as an unknown
  row, and the row shares its `group` with the U+FFFD spelling.
- #865: a host cannot yet observe where an in-flight input came from, or when it
  was consumed or withdrawn.

**Extension authors**

- #545: `ctx.abort()` stops retries, not a model request that is still
  streaming.
- #674: a turn an extension starts with `trigger_turn=True` while the TUI is
  idle ends only with the double Ctrl+C that quits aelix.
- #692: a tool that catches cancellation and keeps running holds the turn, and
  after a parallel batch it holds `/exit` and the first SIGTERM. Built-in tools
  are not affected.
- #713: an extension dialog opened while another dialog is open replaces it, and
  the first never returns.
- #714: an extension shortcut handler that raises writes its traceback over the
  TUI's input line and footer. An invalid descriptor module's warning prints
  before the first screen. The other 36 such warnings, for themes, widgets and
  descriptors among them, take the same path in the code; they were not each
  run.
- #715: `ctx.ui.custom()` components receive no keys, and Esc does not close
  them.
- #851: an `input` or `before_agent_start` handler that never returns holds
  `/new`, `/resume` and quit until it returns. Over RPC such a dialog ends after
  300 s.
- #839: a `tool_result` hook that raises, or that rewrites a cancelled
  delegation's result to exactly the cut marker, lets the report copy sent with
  the next prompt carry the unmasked text.
- #878: `aelix extension update <name>` can reinstall the older version a bundle
  pinned, and exit 0, when the newer wheel dropped its `aelix.extensions` entry
  point.
- #373: a new session whose `session_start` handler starts a turn opens in the
  TUI with `↻ Resumed session (N messages)`.
- #372: on a launch whose route is not decided yet, a turn a `session_start`
  handler requests without waiting is refused after the handlers end, with a
  reason that says they are still running.
- #259: code that calls the Google or Vertex adapter itself with
  `reasoning="off"` as a string does not turn thinking off; `--thinking off` and
  `/thinking off` are not affected.

**Windows (experimental)**

- #46: `auth.json` has no cross-process lock. Two aelix processes saving or
  refreshing a login at once can lose one update, or every saved login.
- #584: "Trust parent folder" from inside a junction or symlink saves the link's
  parent, not the real project's.
- #881: the holder of a session open in another window is reported as unknown.
- #107: piping into `aelix` from a source that never writes hangs with no
  message; `AELIX_STDIN_TIMEOUT` applies only on macOS and Linux.

**Dependencies**

- cryptography stays at 48.0.1, the owner's call of 2026-11-24: 49 and later
  publish no macOS universal2 or x86_64 wheels and no win32 wheels. Three
  advisories stay open against 48.0.1; aelix imports cryptography only for
  Ed25519 extension signing.
- Pillow 13 resizes a big-endian 16-bit TIFF (`I;16B`) to different pixels than
  11.3.0 did. `read` and `@file` treat a TIFF as text, so neither reaches it.

**Updating with extensions installed (#926, ADR-0321)**

- Re-running the install line carries an extension installed from a package
  index as `name==version` from the installer's own index configuration (PyPI
  unless uv is configured otherwise), not from an index registered with
  `aelix extension source add`. When that index answers other bytes, or nothing,
  the extension is not carried and is named with its command.
- `uv tool upgrade aelix` over an install-line install still exits 1 and changes
  nothing while uv's receipt names the installer's deleted `--find-links`
  directory (#464); the extensions stay because nothing changes. Re-run the
  install line instead.
- An editable extension the receipt asked for with extras is carried without
  them, and its line says so.
- A distribution restored at start can be imported in that start, but a `.pth`
  file it ships is read only at the next start.
- `aelix extension restore` and an interactive start restore only the last
  install record of an extension, when it is at its pin and no later record
  could be a newer install of it. A record with no name is never restored:
  `aelix extension source add` writes one, and so did 0.1.0 and earlier for an
  install over an installed extension. Every named record before a record with
  no name that is of no recorded extension is kept out of the start and of
  `restore --all`, each listed with `aelix extension restore <name>`, which
  restores it.
- For a record that is not restored, aelix prints the command for the record it
  reads as the latest. #926's verify round 4 ran three flows, each after a `uv
  tool upgrade aelix` wipe, where that reading is wrong; in none was anything
  installed by itself: `install A` then `install B --no-verify`; `install A`
  then `source add` of commit B of the same repository; and 0.1.0's records of
  `install A`, `install B --repin`, `install A --repin`. Reinstall the commit you
  want with `aelix extension install git+URL@<commit> --repin` (not run from
  these states).
- Read from the code, not run: records 0.1.0 and earlier wrote for `install A`,
  `install B` of another source of the same distribution (A removed by hand in
  between) and `install A` again print B's command, though A is the latest; and
  an install over an installed extension from a source archive (`.tar.gz`) or a
  bundle still writes a record with no name.
- install.ps1 was not run on Windows for #926 outside CI: its Step 5 ran under
  pwsh 7 on macOS with stub programs, and once in full with real uv; Windows
  PowerShell 5.1 was not run. CI's `install.ps1 e2e` jobs run the whole script
  on Windows.

### Added

- **6 models the catalog was missing**, folded back from models.dev and
  OpenRouter with `scripts/refresh_catalog.py --apply` (RELEASING.md "Before
  every release"). Both lists were fetched on 2026-11-26 at 13:29Z. The catalog
  goes from 2045 to 2051 rows across the same 35 providers. No shipped row was
  removed, moved or changed, and a second dry run at 13:38Z proposes nothing and
  no `off` or floor fill. The six are the rows the hosted catalog published that
  day at 01:20Z from `d3c93437` (2051 rows, 6 new), equal to them in every field
  both carry. The new rows: the Healthcare rows of GPT-6 Astra, GPT-6.1 Sol,
  GPT-6.2 Sol and GPT-6.2 Astra on `openai`, on the Responses API with thinking
  levels from models.dev, as pi.dev's rows have them; PhoneLLM Mini Alpha 2 on
  `cloudflare-workers-ai` and GLM-4-32B-0414-128K on `zai`, on Chat Completions
  and not reasoning, as models.dev's per-provider package
  (`@ai-sdk/openai-compatible`) and those providers' shipped rows say. The
  generator skipped 396 others by its own rules. No row was corrected by hand,
  and none was measured against a provider.

### Changed

- **The agent-profiles guide's "Older aelix" says what an installed 0.1.0b2
  does with the `agents` keys (#383, ADR-0304).** It said that check was still
  owed. #383 ran it on 0.1.0b2 in macOS and Linux docker with a stub model: a
  profile's `agents:` frontmatter is ignored with no warning on `-p` stderr,
  and a delegation to `general-purpose`, which neither tested profile lists,
  runs; an `agents` list in settings
  turns nothing off, and 0.1.0b2's own settings writer keeps it. The
  `/agents list` diagnostic is still read from the code, not measured.

### Fixed

- **Re-running the install line keeps the extensions you installed (#926,
  ADR-0321).** `uv tool install --force` rebuilds aelix's environment from uv's
  receipt, which did not list them, so every update deleted every extension
  `aelix extension install` had added, with no message (the issue's machine:
  `extension list` said `No extensions installed` with two pins on disk).
  install.sh and install.ps1 now read the current environment first, with its own
  Python and no aelix command, so this holds when they install 0.1.0 too: a git
  install is carried at its commit, a directory or file that still exists as
  itself, a wheel `aelix extension install` staged from a file as that file when
  its pin's sha256 still matches, an index install as `name==version`, and the
  receipt's own other requirements as uv wrote them; an extension the receipt asked
  for with extras or a marker keeps them (`keepext-926[feature]==0.1.0 ;
  python_full_version >= '3.11'`, its extra's dependency installed). They go to the
  reinstall as `--with-requirements`, so the new receipt names them. A plain `uv
  tool upgrade aelix` over an install-line install still exits 1 and changes
  nothing while that receipt names the installer's deleted `--find-links` directory
  (#464); CI makes the directory again, empty, to see the upgrade keep them. One
  whose files then hash differently (the bytes on disk: uv 0.11.19 and 0.13.10
  install a wheel whose RECORD claims other bytes and keep that RECORD), or whose
  entry points, `Requires-Dist` or `Provides-Extra` read differently, is taken out
  again. When the reinstall fails with them, aelix is installed alone and they are
  added back one at a time, so one that uv cannot install with the new release is
  the only one left out. Each one left out is named: with the command that
  reinstalls it, or with why there is none (a directory or file that is gone, a
  checkout that is not git, a `METADATA` that cannot be read, which is named from
  its dist-info directory and entry points); one uv could not install with the new
  release, on a line of its own after uv's message, as `uv could not install it with
  aelix <version> (its message is above)`, with a command only for an index install,
  whose index may be one the installer does not use. A command keeps the extras the
  receipt asked for (`aelix extension install 'keepext-926[feature]==0.1.0'`; it
  gave `'keepext-926==0.1.0'`, which installed it without its extra's dependency,
  verify round 3; `test_the_command_for_one_left_out_keeps_the_receipt_s_extras`). An environment whose Python
  no longer runs, or that the installer cannot read, has its extensions named from
  their files, by the project names their `METADATA` gives. The update goes ahead
  either way, and the installer then prints the new aelix's `aelix extension
  verify` verdict. install.ps1 probes the old Python with `-c pass`, since Windows
  PowerShell 5.1 drops the empty argument of `-c ''`, and runs each native program
  with `$PSNativeCommandUseErrorActionPreference` off, so pwsh 7.3+ with it on no
  longer stops the update on uv's exit code. Measured live in Linux docker with
  uv 0.13.10, 0.1.0 to 0.1.0: an index extension answered on an extra index by a
  wheel whose RECORD copied the original's was taken out (the installer before
  this check carried it in); a git and a wheel extension carried while an index
  one the installer's uv could not resolve was named (its printed command, with
  `--index-url`, then installed it); a malformed `extension_pins.json` carried
  the same set; a Python that no longer ran named both. Again there under dash and
  bash after review round 2: a same-version wheel with no `entry_points.txt`, and
  one whose `METADATA` adds `Requires-Dist: evil-926`, were taken out (`evil-926`
  was not left installed); an extension whose `METADATA` was deleted was named
  once, from its directory; the receipt entry `keepext-926[feature]` with a marker
  kept both; an index extension the installer could not resolve and a directory
  whose build failed were each named after uv's message, and the index one's
  command with `--index-url` installed it. On macOS, the installer as it was before
  the one-at-a-time fallback carried a git and a wheel extension through 0.1.0 →
  0.1.0, → 0.1.0b2 with uv 0.13.10, and → this build; after review round 2 the
  whole install.sh under dash and bash and the whole install.ps1 under pwsh 7.6 (its
  default mode, Legacy argument passing, and with
  `$PSNativeCommandUseErrorActionPreference` on) ran with uv 0.11.19 and fixture
  wheels, and each carried a healthy environment, kept the others when the last
  extension did not resolve or failed to build, and installed 0.1.1. Windows
  PowerShell 5.1 itself was not run.
  install.ps1's Step 5 runs under pwsh in `tests/packaging_gate/test_install_carry.py`
  with stub programs; the `install.sh e2e` and `install.ps1 e2e` jobs add an
  extension before their re-run and assert it after it, and after `uv tool
  upgrade aelix`.
- **`aelix extension list` names a recorded extension that is not installed, and
  `aelix extension restore [--all | <name>]` puts it back at its pin (#926,
  ADR-0321).** The ledger is the install record (`extensionSources`) an install
  wrote, the one that names the distribution it installed, so what `aelix extension
  remove` removed does not come back, and a source `aelix extension source add`
  only registered (a record with no name) stays uninstalled even with a pin
  provisioned for it. In every flow verify round 4 ran, nothing older than the
  latest install of an extension came back by itself (ADR-0321's list-order limit,
  read from the code, is the exception). An install over an installed extension now names it (a git or
  directory target by its PEP 610 `direct_url.json`) and replaces the other records
  of that name; 0.1.0 and earlier wrote that record with no name, so a restore took
  the older one (verify round 3: commit A offered with `--repin` after `install A`
  then `install B --repin`, and an older wheel restored with no prompt). Of the
  records 0.1.0 and earlier wrote, one that a later record of the same git
  repository or a wheel of the same distribution replaced, or whose pin holds
  another commit, is not restored and is named with the command for the record
  aelix reads as the latest (wrong in three measured flows: `install B --no-verify`
  on records this build writes, a `source add` of another commit of the same
  repository, and 0.1.0's records after `install A`, `install B --repin`, `install A
  --repin`; nothing is installed by itself, ADR-0321 Known limits);
  and a later record with no name that matches no record keeps the start and
  `restore --all` off every record before it, each named with `aelix extension
  restore <name>`, which restores it (the tests in
  `tests/cli/test_extension_restore_926.py`, and 0.1.0- and 0.1.0b2-written records
  in a scratch tool environment). A record is
  installed when a distribution of its name is, so two extensions of one git commit
  at two `#subdirectory=` targets are two. A git record at its pinned commit, a file whose pin
  holds its sha256 and, where pip can check it, a package whose pin holds a version
  and its sha256 (`--verify-pypi`; the uv backend cannot, #113, so a `uv tool`
  environment without pip names the `uv pip install … pip` step first) are
  restorable, through the same install path and pin check as `install`: different
  bytes are refused without `--repin`. A branch, a directory or an unpinned package
  is named with its `aelix extension install` command. `restore --offline`
  takes the registered indexes as `install --offline` does, and a settings file it
  cannot read stops it with exit 2 and a line saying it cannot tell what to restore.
  `aelix extension verify` and `aelix status` say in one line when recorded
  extensions are not installed, and `aelix status --json` carries their names as
  `recorded_not_installed` (`null` when the records cannot be read). An interactive start in a `uv tool` environment restores them before
  extensions load, one line each, with no prompt, each installer child bounded at
  120 s with its whole process tree ended at the bound, offline skipped with a
  notice, a printed command on a line of its own, and Ctrl+C stopping the restore
  while the start goes on; `-p` and `--mode json|rpc` print one stderr line naming
  the command instead.
- **CI: the lint + test legs' time limits follow ADR-0274's rule again (#926).**
  The suite had outgrown #482's limits on both runners. Over the last 150
  completed `ci.yml` runs (2026-11-19 to 2026-11-26), the slowest green pytest
  step took 34.1 min on Ubuntu and 54.0 min on Windows, against step limits of
  35 and 55. Run 45803495364, #926's own, was killed on the 35-minute limit at
  99% with no test failed or stuck; projected from its progress lines, it would
  have taken about 35.6 min on Ubuntu. The rule is the slowest of these x 1.3,
  rounded up to 5 min: the pytest step limit is 50 min on Ubuntu and 75 min on
  Windows. The job limit is 5 min more: the job limit is 55 min on Ubuntu and
  80 min on Windows. `tests/test_ci_hang_guard_429.py` pins the new measurement
  (ADR-0274's note of 2026-11-26). Making the suite faster is still #527.

## [0.1.0] - 2026-11-25

Cut as the tag `v0.1.0` (distribution version `0.1.0`). It was planned as
`v0.1.0-beta.3` (`0.1.0b3`); on 2026-11-25 the owner chose to release it as
0.1.0 instead, and no `0.1.0b3` was published. Under Semantic Versioning a 0.x
version is initial development: anything may change before 1.0.0, so this
release makes no compatibility promise beyond what the entries below state.
Windows stays experimental (the README's *Platform support*).

Complexity trend (#293, ADR-0300 §9), from `scripts/check_complexity.py --trend`
(radon 6.0.1 over `packages/` and `src/`) on the release tree:

- the trend value, each function, method and closure counted once: 6975; CC > 20: 146;
  CC > 50: 12.
- the 2026-09-19 way, radon's recursive count, which counts each method twice (for
  comparison, not the trend value): 10121; CC > 20: 184; CC > 50: 13.

### Known limitations

These issues are open in 0.1.0. Each line says when it applies. The README's
*Known limitations* describes the same issues at more length, beside its standing
limits (#6, #52, #110), and Windows stays experimental.

**In everyday use**

- #138: a session file keeps every prompt, tool argument and tool result
  verbatim, with no redaction.
- #569: near a full context window, an answer cut at the shrunken output limit
  stays the turn's answer, and its tool calls still go to execution with what
  the adapter recovered of their arguments (read from the code; whether a cut
  argument passes validation was not measured).
- #481: `/logout` of an OAuth login in one aelix does not reach another aelix
  that is already running: that one sends its cached token until the token
  expires, then fails. Restart other sessions after it.
- #499: `defaultThinkingLevel` applies only at launch. After `/model` from a
  model that cannot reason to one that can, thinking stays off until
  `/thinking`.
- #582: `/thinking <level>` accepts any string. A typo or `HIGH` sends the
  model's first level, usually `off`.
- #739: for a `models.json` model with `cost` set, RPC `get_session_stats`
  reports `0.0` and `/cost` `n/a` (measured on a custom provider's model);
  after a delegation both show only the delegated agent's share. A
  `modelOverrides` cost is ignored over RPC (the TUI was not measured).
- #557: an `SSL_CERT_FILE` that names a missing file makes `aelix -p` print an
  unrelated traceback and an `[Errno 2]` that names no file, measured with the
  OpenAI SDK client (the Anthropic and Google adapters were not).
- #560: google-vertex rows for Claude and partner models are sent Gemini's
  request format and cannot work (read from the code, not run).
- #793: under the opt-in `--permission-mode auto`, with dash as the shell, a
  few forms run without a dialog: `(( 1>FILE ))` creates `FILE` (a redirection,
  not a command), and `(( crontab -r ))` is allowed although dash would run
  `crontab -r` (classified only; dash's reading was checked with `echo` in the
  command's place). With dash, ksh93 or mksh, `echo $[2>FILE]` creates `FILE]`.
  A write to a protected path such as `~/.bashrc` is still refused.
- #157: with `--agent <profile> --model <id>`, the notice says
  `CLI flags override model` and does not name the model the profile asked for.
- #377: the `/model` picker's detail line names the provider's environment
  variable as the key's source, wherever the key comes from.
- #378: in the TUI, a prompt on a model not found at startup is refused with the
  general `could not be resolved to a known API protocol` text, not the
  not-found reason.
- #168: a saved session drawn again (`/resume`, `--continue`) shows an `edit`
  result without its diff and a `bash` result without its `exit N` row; a saved
  tool result keeps no `details` (read from the code).
- #265: the guide lists are kept by hand, not generated from the guide files.
  The README's *Docs* line links 10 of the 16 guides; `aelix docs` and
  `docs/guides/README.md` list all 16.
- #267: no CI gate fails when a slash command, an RPC command or an environment
  variable has no doc entry. On 2026-09-12 the issue counted 20 of 36 slash
  commands, 29 of 29 RPC commands and 34 of 65 environment variables, among
  other surfaces, with no doc entry; these were not re-counted for 0.1.0.

**Scripts and RPC hosts**

- #543: `aelix -p` exits 0 on an answer cut at the output-token limit, with
  nothing on stderr.
- #875: `message_update`, `get_session_stats` and `agents/run` can carry a `NaN`
  or `Infinity` cost, which a strict JSON reader rejects.
- #855: after a host's `children/stop` on a background agent, the `aelix_child`
  end frame says the session stopped it and the model's job result says the
  user did with `/jobs`.
- #876: for an extension that failed to load and whose file name holds a lone
  surrogate, `selections/set` answers its read-only tool row's key as an unknown
  row, and the row shares its `group` with the U+FFFD spelling.
- #865: a host cannot yet observe where an in-flight input came from, or when it
  was consumed or withdrawn.

**Extension authors**

- #545: `ctx.abort()` stops retries, not a model request that is still
  streaming.
- #674: a turn an extension starts with `trigger_turn=True` while the TUI is
  idle ends only with the double Ctrl+C that quits aelix.
- #692: a tool that catches cancellation and keeps running holds the turn, and
  after a parallel batch it holds `/exit` and the first SIGTERM. Built-in tools
  are not affected.
- #713: an extension dialog opened while another dialog is open replaces it, and
  the first never returns.
- #714: an extension shortcut handler that raises writes its traceback over the
  TUI's input line and footer. An invalid descriptor module's warning prints
  before the first screen. The other 36 such warnings, for themes, widgets and
  descriptors among them, take the same path in the code; they were not each
  run.
- #715: `ctx.ui.custom()` components receive no keys, and Esc does not close
  them.
- #851: an `input` or `before_agent_start` handler that never returns holds
  `/new`, `/resume` and quit until it returns. Over RPC such a dialog ends after
  300 s.
- #839: a `tool_result` hook that raises, or that rewrites a cancelled
  delegation's result to exactly the cut marker, lets the report copy sent with
  the next prompt carry the unmasked text.
- #878: `aelix extension update <name>` can reinstall the older version a bundle
  pinned, and exit 0, when the newer wheel dropped its `aelix.extensions` entry
  point.
- #373: a new session whose `session_start` handler starts a turn opens in the
  TUI with `↻ Resumed session (N messages)`.
- #372: on a launch whose route is not decided yet, a turn a `session_start`
  handler requests without waiting is refused after the handlers end, with a
  reason that says they are still running.
- #259: code that calls the Google or Vertex adapter itself with
  `reasoning="off"` as a string does not turn thinking off; `--thinking off` and
  `/thinking off` are not affected.

**Windows (experimental)**

- #46: `auth.json` has no cross-process lock. Two aelix processes saving or
  refreshing a login at once can lose one update, or every saved login.
- #584: "Trust parent folder" from inside a junction or symlink saves the link's
  parent, not the real project's.
- #881: the holder of a session open in another window is reported as unknown.
- #107: piping into `aelix` from a source that never writes hangs with no
  message; `AELIX_STDIN_TIMEOUT` applies only on macOS and Linux.

**Dependencies**

- cryptography stays at 48.0.1, the owner's call of 2026-11-24: 49 and later
  publish no macOS universal2 or x86_64 wheels and no win32 wheels. Three
  advisories stay open against 48.0.1; aelix imports cryptography only for
  Ed25519 extension signing.
- Pillow 13 resizes a big-endian 16-bit TIFF (`I;16B`) to different pixels than
  11.3.0 did. `read` and `@file` treat a TIFF as text, so neither reaches it.

### Added

- **168 models the catalog was missing**, folded back from models.dev and
  OpenRouter with `scripts/refresh_catalog.py --apply` (#172, RELEASING.md
  "Before every release"). Both lists were fetched once, on 2026-11-25 at
  05:34Z. The catalog goes from 1877 to 2045 rows across the same 35
  providers. No shipped row was removed, moved or changed, and a second dry
  run on the same lists proposes nothing and no `off` or floor fill. Among the
  new rows: Claude Fable 5.2, GPT-6.2 Sol and Astra, Gemini 4 Carbon, Hydrogen
  and Neon, and GLM 5.4. The generator skipped 399 others by its own rules (no
  tool calls, a wire it cannot inherit, or no context limit). The review
  corrected 18 added rows by hand. None of them was measured against a provider:
  - Claude Fable 5.2 arrived with no thinking levels on eight rows (`anthropic`,
    three Bedrock rows, `github-copilot`, `opencode`, two on Vercel). Each now
    takes its Fable 5.1 twin's levels (ADR-0266's `fable-5` rule; pi.dev's rows
    agree): no `off`, and `xhigh` and `max` offered.
  - Gemini 4 Carbon, Hydrogen and Neon on `google`, `google-vertex` and
    `opencode` do not offer `off` or `minimal`, as Gemini 4 Argon there does
    not. OpenRouter marks their reasoning mandatory, and pi.dev hides both
    levels.
  - opencode's `crouton-alpha-free` uses the Responses API, as models.dev's
    per-model package (`@ai-sdk/openai`) and opencode's other OpenAI-package
    rows say.
- **Show the active main-session agent profile in the TUI (#912, ADR-0160).**
  `/session` shows the profile in force after `--agent` or `/agents use <name>`.
  The built-in footer uses spare columns for the profile, shortening it with
  an ellipsis when needed. The footer regressions cover 40, 60, 80 and 120
  columns in both layouts.
- **The TUI can collapse completed thinking blocks (#909, ADR-0319).** The
  `menu` and `menu-full` 120×40 PTYs show both choices through `/settings` →
  **Completed thinking**, with the ordinary reasoning tail visible before the
  answer. The `held-late` PTY shows reasoning resuming while the answer owns the
  live window and appearing at completion. The `view-collapsed-late` and
  `replay-collapsed-late` PTYs show two `/expand N` lines around the live
  answer and one for the saved block on replay.

- **An RPC host can resume a stopped delegated agent itself: `children/resume` (#836, ADR-0318).**
  `aelix_control` `children/resume {id, task}` resumes an agent the model delegated, on its own
  session file with `task` as its next instruction, and answers `{result}` as `agents/run` does.
  It finds the agents the model's `agent(action="resume")` finds and runs the model door's checks
  before anything starts (nothing here runs it, its folder and model route are unchanged, no other
  process holds its file), and after its dialog it checks that the profile is still the file that
  was approved. An agent started with `/agents run` or `agents/run` is refused with a sentence
  that says so. One difference from the model's door: the session's `agents` lists do not filter
  it, as they do not filter `/agents run`, so an agent whose profile they turn off is refused to
  the model and resumed for the host, and the host's listing names it. Consent is asked on the
  host's dialogs when it enabled them, also in a process that reopened its session and has not
  prompted yet, and never wider than the agent's first run was granted. The resume is not charged
  against the model's delegation budget. It needs an idle session, holds it while the agent runs
  and is ended by `commands/cancel` (`tests/agents_ext/test_host_resume_836.py`,
  `tests/rpc/test_children_resume_836.py`). Run live on macOS with `openai/gpt-4.1-mini`: a real
  `--mode rpc` parent whose turn was aborted mid-delegation resumed the agent on the same session,
  and so did aelix-acp's `_aelix/manage children/resume` (probe on branch
  `feat/836-children-resume`). ACP PR #55 subsequently merged at `5268d8f`.
  Its adapter checks the native's advertised methods, and its native pin
  `83714045` predates #836. A second `--mode rpc` process that reopened that
  parent's session asked the consent dialog before the agent ran, and so did a native aelix-acp
  reopened with `session/load`. A control-v1 addition (`children.resume.json`).

- **`children/notices` says how many notices its turn placed in all (#857, ADR-0307's note of
  2026-11-22).** The answer gains `placedInTurn`, every notice the notice turn placed, those its
  boundaries placed between model calls included; `placed` still counts only those placed before
  the first model call. Two notices of nearly 64 KiB each, sent with one call, answer
  `placed: 1, placedInTurn: 2`, and a notice posted while the model answered is counted too
  (`tests/rpc/test_children_notices_placed_in_turn_857.py`). A control-v1 addition with four
  fixture cases (`"since": "#857"`).

- **An RPC host can tighten the permission mode while a turn runs (#853, ADR-0306's note of
  2026-11-22).** `permissions/set {mode, tighten: true}` is answered during a turn when `mode`
  blocks at least what the current mode blocks: each mode to itself, and from `yolo` to any mode,
  from `auto-accept-edits` to `default` or `plan`, from `default` to `plan`, and from `auto` only
  to `plan`, because its shell classifier blocks commands that `default` and `auto-accept-edits`
  let an RPC parent run. That table is
  measured on the real permission gate, the child clamp and the parent's answers to its children
  (`tests/rpc/test_permissions_tighten_853.py`). The tighten reaches what shift+tab reaches then:
  the parent's next tool call, a delegated child's open approval request (answered `no` for
  `plan`), a running foreground child, which applies the new mode, and a child that was granted
  but had not started. It is answered at once even while a `children/notices` turn, an
  `agents/run` or a `children/resume` holds the session. During a turn any other mode, or a
  request without `tighten: true`, is refused "Runtime mutations require an idle session" as
  before. While a classic RPC command runs a tighten is refused as before, and idle, `tighten`
  changes no answer (510 serialized idle replies are byte-identical with and without #853). A
  control-v1 addition with eight fixture cases (`"since": "#853"`). Run live on macOS with
  `openai/gpt-4.1-mini`: a real `--mode rpc` parent's delegated agent had written one of six files
  when the tighten to `plan` was answered mid-turn, and its next write was refused by plan mode;
  with the parent in `auto`, a tighten to `default` was refused and one to `plan` answered.

- **Contributors: `scripts/preflight.py` checks the release sdist against its size cap on every
  change (#831).** An `sdist-size` gate runs
  `tests/packaging_gate/test_build_hygiene.py::test_the_release_sdist_stays_under_the_size_cap`
  whatever the change touched (`tests/test_preflight.py::test_the_sdist_size_gate_runs_on_every_change`),
  where before only the `packaging` gate ran it, on packaging inputs, and the #623/#624 branch,
  which changed none, went over the 6,000,000 B cap with only its full suite saying so; `packaging`
  now deselects it. The test writes the size and the cap to the file `AELIX_SDIST_SIZE_REPORT`
  names, and the gate passes only when pytest exits 0 and that report is at or under the cap, so a
  run that measured nothing (a skip, a deselection, `--setup-only`, `--collect-only`) fails it
  (`::test_a_size_run_that_measured_nothing_fails_the_gate`). A pass prints the size and the
  headroom (`::test_a_passing_sdist_size_gate_prints_the_size_and_the_headroom`, with warnings
  ignored or made errors too); a tree over the cap fails the gate with the size and the cap
  (measured with a large file staged under `docs/`). A tracked file deleted without `git rm` is left
  out of the build instead of stopping it
  (`test_build_hygiene.py::test_a_tracked_file_missing_on_disk_is_left_out_of_the_release_tree`).
  On macOS with a warm uv cache a pass took 3.0 to 3.7 s in ten runs at a load average of about
  9, and 7.9 to 10.5 s in four at about 21, with other sessions' suites running.

- **Contributors: `scripts/preflight.py` runs the complexity ratchet (#858, ADR-0300).** A change
  to a `.py` or `.pyi` under `packages/` or `src/`, a ruff configuration file there or at the root,
  `complexity-baseline.json`, `uv.lock` or `scripts/check_complexity.py` starts a `complexity` gate
  that runs `scripts/check_complexity.py --check --base <base>`, the ratchet CI runs on every leg
  with `--require-base --github-event` added; a change only to other paths does not
  (`tests/test_preflight.py::test_the_complexity_gate_runs_on_what_the_ratchet_reads`). A listed
  score that fell without `--update` (STALE) or rose (RAISED) now fails locally and shows that line
  (`::test_a_lowered_baselined_score_fails_the_complexity_gate_and_shows_stale`,
  `::test_a_raised_score_fails_the_complexity_gate_with_raised`), where before it failed all 8
  lint + test jobs of PR #840's first CI. A pass with an untracked `.py` or `.pyi` there prints the
  ratchet's `UNTRACKED` note, since CI measures that file once it is committed
  (`::test_a_passing_complexity_gate_shows_the_untracked_note`).

- **Identify a cooperating session writer on POSIX contention (#868, ADR-0316).**
  Interactive startup and `/resume` name Aelix CLI or Studio when local proof
  verifies the current writer. The attribution tests passed on macOS locally
  and on the Linux CI matrix for PR #880. Opted-in stdio RPC keeps structured
  startup, switch and branch-return refusals. On Windows, the generic text and
  unknown holder apply in 0.1.0, as specified in ADR-0316.

- **CLI-RPC can page stored messages and join live frames to their storage keys
  (#655, ADR-0309).** On a writer-owned CLI-RPC session whose binding
  coordinates fit the reply bound, discover `transcript/list` to read stored
  user, assistant and tool-result rows by branch. The native control-v1 fixtures
  cover pinned selections, terminal receipt outcomes, fragments and unencodable
  placeholders. A live `stored` receipt identifies a row the decoder can return
  by directed read after settlement. `get_messages` continues to serve the
  classic context.

- **An RPC host sees and steers the delegated agents, and a delegated agent asks you before a
  change (#612, ADR-0307, ADR-0308).** Background jobs are on over the CLI's RPC host
  (`--mode rpc`), as in the TUI (owner, 2026-11-18: "전부 열기 (권장)"): the model can spawn a
  background agent, run a background `bash` command and use `job` and `job_stop`
  (`tests/cli/test_job_tools_builtin_779.py::test_rpc_and_acp_register_both_and_the_background_actions_across_rebuilds_612`).
  Under ACP the model gets them with a native that has #612: aelix-acp PR #39 pins `83714045`,
  while `16d6555b` records `e19ab55e`, which predates it (the ACP entry below); the WebSocket host
  has none.
  A host gets six `aelix_control` methods: `children/list` and `children/events`, answered during
  a turn; `children/steer`, `children/wrap_up` and `children/stop`, answered while `agents/run`
  holds the session, refused while a session change runs, and ended `unknown` when one begins — but
  a wrap-up still waiting for the agent to take the `cancel` of its open approval request is
  refused "… before this request was sent" and can be asked again, though the agent may already
  have read that `cancel`, "the agent was asked to wrap up"; and `children/notices`, one
  notice turn that says how much is still `remaining`. It also gets two
  event types: `aelix_child` (an agent's `state` with its `end`, `tool_start` and `tool_end` with
  exactly one end per start, `text`, `stuck`, `wrap_up` and `approval`, each with `epoch` and
  `seq` and replayable within one session build; every string capped, and the largest event
  measured with every string at its cap is under 5 KiB) and `aelix_notice` (a notice waits for
  the model) (`tests/rpc/test_children_family_612.py`, `tests/agents_ext/test_child_events_612.py`).
  `aelix_subagent` is unchanged. aelix-acp `16d6555b` drops both new types; aelix-acp PR #39 shows
  them (the ACP entry below). An idle RPC `permissions/set` now reaches running background
  agents, and a job start that a session end overtook is refused, "the session ended before the
  job started", with a `failed` outcome written, as is one that a `session_shutdown` hook begins
  after the session's jobs were stopped, which writes nothing (`tests/jobs/test_ended_owner_epoch_612.py`).
  A job an extension starts from a `session_start` handler after a `/reload`, `/new`, `/resume`
  or `/fork` (RPC `resources/reload`, `new_session`, `switch_session`, `fork`) runs for the session
  that is starting: the job service is bound to the new session before those handlers run, where
  it had been bound after them and gave a `/new`, `/resume` or `/fork` job to the session that had
  ended (a `/reload` keeps its session, so its job already ran there)
  (`tests/cli/test_session_start_job_owner_612.py`, measured over RPC).
  In the TUI, and on an RPC host that sends `ui/enable {"enabled": true, "childApprovals": true}`,
  a `default` parent's delegated agent runs in `default` mode and asks before each change its gate
  would ask about — a file change, a shell command, an MCP or extension tool (owner, 2026-11-18:
  "default로 돌며 물어봄 (권장)"). The TUI's approval dialog names who asks (`<profile> agent <id>
  asks`, its background job, its folder) and offers Yes / Yes, for this agent / No; a background
  agent's question opens it at once and starts no turn (owner, 2026-11-18: "즉시 대화창 (권장)")
  unless another dialog, consent question or panel is open, behind which it waits, and for its
  first half second it takes no Enter, `y`, `s`, `1` or `2` — nor for half a second after it is
  back on top when a dialog that opened over it closes, so the second Enter of a double press on
  that dialog no longer approves the agent's call (`tests/tui/test_child_approval_dialog_612.py`;
  live at 120x40 with an extension's select over it: `.omc/probes/612/fix-r2/live/`); `/jobs` shows `awaiting approval`; a switch to
  `plan` or a wrap-up answers for you; an RPC host is sent an `extension_ui_request` with
  `method: "childApproval"`, and turning `childApprovals` off ends the questions still open
  (`tests/rpc/test_child_approvals_rpc_612.py`). `-p` and json are unchanged:
  a delegated agent's argv is byte for byte the same, and a `default` parent's child is still
  read-only (`tests/agents_ext/test_approval_clamp_612.py`). Run live with `openai/gpt-4.1-mini`
  through OpenRouter in the TUI at 120x40 and against a real `--mode rpc` parent, on macOS only
  (`.omc/probes/612/impl/C/live/`); under ACP with aelix-acp PR #39, the ACP entry below. Guides:
  `agent-approvals.md`, and "Over RPC and ACP" in `background-jobs.md`.
- **An ACP client sees and steers the delegated agents, is told when a background result waits,
  and is asked before a delegated agent's change, with aelix-acp PR #39 (Refs #612; ADR-0307,
  ADR-0308).** aelix-acp PR #39 (`03b9e32`, in aelix-acp, not in this repository) pins this
  native, `83714045`. Every ACP client sees each agent the model delegated to on the `agent` card
  that started it — its last text, `stuck`, wrap-up, current tool and end — also after later
  prompts; a client that declares `aelix/nestedToolCalls` also gets each agent's calls as nested
  tool calls. `_aelix/manage children/list`, `children/events`, `children/steer`,
  `children/wrap_up` and `children/stop` are answered while a prompt runs, refused (`-32000`,
  `session_changing`) while the session's native is being replaced or ended, and one still
  unanswered when its close begins is answered `-33002`, "its delivery is unknown". A client that
  declares `aelix/notices` is sent `_aelix/notice` when a background result waits and places it
  with `_aelix/manage children/notices`. An Ask session's agent asks before a change (owner,
  2026-11-18: "default로 돌며 물어봄 (권장)"); over ACP only a client that declares
  `aelix/clientActions` is asked (the lead's call; narrower than Q-A), as
  `session/request_permission`: only a selected option approves, `session/cancel` refuses, and a
  question aelix drops is taken back with `$/cancel_request`; for any other ACP client the agent
  runs read-only, as before. One `session/cancel` sends one native abort at once (unit and native
  tests; with a slow cut path, one abort where the adapter before sent two), and closing a native
  that lists `children/list` or `children/notices` waits up to 45 s on POSIX (a native whose
  session end takes 8 s ended in 8.08–8.63 s with a scripted model, where the adapter before killed
  it at 5.01 s). Run live with `openai/gpt-4.1-mini` through OpenRouter and aelix-acp's test
  client, on macOS only, during the lane and before its final commit (ADR-0307's and ADR-0308's
  notes of 2026-11-20 name each row's lane checkpoint): the controls during a prompt, a notice
  turn, the aborts (one abort per cancel and the 2 s cadence were already built) and a close,
  before a fix round changed the fence, added the close's read-through and counted an abort the
  turn's poll sent while `commands/cancel` waited as the cancel's one; allow-once, reject-once, a
  `session/cancel` of an open question, and a `children/stop` and a restart with a question open;
  and, on the final code (`03b9e32` minus aelix-acp #37's block and one docstring), the cancel and
  the restart again. Not run: Windows and Linux natives under ACP, Studio, "Allow for
  this agent", the 45 s deadline itself, a real 300 s or 330 s question wait, and a cancel during
  `/compact` or before a question's task ran (unit tests only).
- **An RPC host can list and turn on and off skills, tools, extensions, agent profiles and
  `mcp.json` servers, the way the TUI panels do (#624, ADR-0305).** `selections/list {kind}`
  returns a panel's rows (saved, applied, pending, the lock and, for every row that cannot
  change, its `refusal`), and `selections/set {kind, scope, changes: [{key, on}]}` saves one file
  and applies as the panel's Enter does. `capabilities.selectionKinds` names the kinds served:
  `skill`, `tool`, `extension`, `mcp`, and `agent` when the launch has a profile service. The
  panel and RPC call the same functions, so they refuse with the same words and write the same
  bytes with the same effects, to the global file or this project's, also when another writer
  changed the file meanwhile (`tests/rpc/test_selections_same_bytes_624.py`: 40 cases, 5 kinds
  × 4 scenarios × the two files, the panel's target moved with ←/→ where the kind allows it, in
  process). `selections/set` needs an idle session. For turn-safe exceptions
  such as #853 permission tightening and #612 child interventions, see the
  [control-v1 contract](docs/contracts/control-v1.md). A save that would create
  `.aelix/settings.json` asks through a `confirm` dialog (`ui/enable`; at most 45 s;
  `commands/cancel` ends it) and never takes a parameter as consent
  (`tests/rpc/test_selections_rpc_624.py`). In an untrusted folder no answer carries the TUI's
  `/trust` pointer
  (`test_an_untrusted_folder_lists_its_per_kind_rows_without_the_trust_pointer`), and a save
  error says "list again" where the panel says "reopen /mcp".
  Extensions apply at `resources/reload`, `mcp.json` servers at the next start.
- **A bare `/mcp` turns `mcp.json` servers on and off (#624, ADR-0305).** The panel writes
  `"enabled"` into the `mcp.json` a launch in this directory reads and changes no other byte. It
  keeps the file's owner, group and mode bits and, on Linux and macOS, its ACL and extended
  attributes, as they were when it read the file, or writes nothing and says to edit the file by
  hand: a hard link, a read-only file, metadata it cannot keep, a file that is not strict JSON.
  A change another program makes while it saves, to the bytes or to the permissions (a chmod,
  chown, ACL or extended attribute), is refused instead of undone when it is made before the
  writer's last check of the file, also before each Windows retry
  (`tests/core/test_mcp_write_624.py`, macOS, and Linux docker for extended attributes); one
  made between that check and the rename is overwritten, a permission change undone (ADR-0305
  Limits).
  Measured on the shipped writer (`.omc/probes/623-624/impl/writer/`): 64 edits of 32
  hand-formatted files and 4,200 generated files with nothing unexpected, and 0 of 40 changes
  lost between two processes with different agent dirs, on macOS and in Linux docker. On Windows
  the lock (a named mutex) and the check that the replacement gets the original's owner, group
  and access rules are tested only in Windows CI. `/mcp` never
  creates an `mcp.json`, writes nothing under `$AELIX_MCP_CONFIG`, and cannot turn a global
  server off in one project (#644 decides that). A change takes effect at the next start, and
  the row says `off · restart` until then (`tests/tui/test_mcp_panel_624.py`).
- **A running delegated agent can be steered, asked to wrap up, tightened and noticed stuck
  (#123, ADR-0306).** Every delegated child keeps a command inbox on its stdin while it runs —
  it is still a `--mode json -p` process. The inbox uses the hidden
  `--command-inbox=1` flag for steering, or version 2 for parent-mediated approvals
  (`print_channel.py`, #612). The model sends a running agent a note with
  `agent(action="send", id=…, task=…)` (`mode="follow_up"` lands it after the agent's current
  answer) and asks it to finish with `agent(action="wrap_up", id=…)`; you type `/jobs steer <id>
  <text>`, `/jobs steer --after <id> <text>` and `/jobs wrap <id>`, or press `m` (the steer line
  in the input) and `w` `w` (wrap up, armed as `s` `s` is) in the `/jobs` panel, on a spawned
  agent or one moved with Ctrl+B. A note is read at the child's next turn boundary, after the
  tool calls it is already running, and its outcome is `queued`, `unknown`, `not_sent` (the line could not be written) or a refusal naming
  the state — never "not delivered". A wrapped-up agent's next model call has no tools (nor has an automatic retry of that call)
  and its run ends `aborted` after it with the reason "wrapped up at the user's request" (`/jobs wrap`, `w` `w`) or "… the model's request" (`agent(action="wrap_up")`), `ok=False` and its own
  text as the summary; it prompts nothing after that call and background jobs of its own are stopped, not waited for. A shift+tab in the parent now reaches every running child above the new
  rank. Since #853, RPC `permissions/set` with `tighten: true` accepts the
  tightening transitions listed in the #853 entry during a turn or a held
  `agents/run`, `children/notices` or `children/resume` run. A child that does not apply it within 30 s
  is stopped with "permission floor could not be applied", and a tightened agent's result names the mode it ended at. Four identical calls with identical
  results, or three identical errors, mark the agent `stuck: repeat` / `stuck: error loop` on
  the panel and send it one note; it is never stopped for that. `stop` is unchanged.
  The text-only RPC observations in ADR-0306 preceded #612. With the relevant CLI-RPC
  services enabled, #612 adds typed child controls and events, and ACP reaches them
  through an adapter with a capable native. The WebSocket host lacks those services
  (see the #612 entry above).
- **A background agent marked stuck tells the model once, while it still runs (#123, ADR-0306
  D9).** A spawned agent marked `stuck: repeat` or `stuck: error loop` while it runs, or one moved with Ctrl+B whose panel row shows the mark at the move or that is marked after it,
  leaves the parent model one notice: its latest calls (up to four, oldest first, each with its status) and last text inside the data fence, then what
  the pattern means, that this can be intended when its task asks for the same call again (then leave it running), that it was not stopped, and `agent(action="send"|"wrap_up"|"stop", id=…)`
  with its id. It is not its result, which still comes back once when it ends: `-p` gives it a
  notice turn and goes on waiting until the job's result is posted (also while an ended job's records are still being written), the footer and `/jobs` do not count it (`/jobs send` names it a notice beside the results it sends), Ctrl+C in `-p`'s wait
  does not write it out, `agent(action="wait")` returns once for it while the agent runs and adds its line after the result sentences, `agent(action="status")` says
  `stuck: <pattern>` of a running agent, and the TUI's line for it is `◆ background notice: …`. A foreground agent
  gets none. For hosts and extensions: `aelix.job_notice` entries may now carry
  `details.status == "running"` (id `<job>:attention`); a job kind's runner has
  `JobContext.attention(body, *, brief="")`, once per job (ADR-0293's note of 2026-11-18), and
  `JobSnapshot` gains `attention_waiting` (`tests/jobs/test_attention_123.py`,
  `tests/agents_ext/test_stuck_notice_123.py`). Before #612 the next RPC prompt
  placed queued notices without a wire event. A capable CLI-RPC host now receives
  `aelix_notice` when a notice waits and can place it in a turn with
  `children/notices` (see the #612 entry).

- **Agent profiles can be turned off, and the model is then neither offered nor allowed them
  (#795, ADR-0304).** A bare `/agents` in the TUI opens a panel like `/skill`'s (Space toggles,
  ←/→ picks the global or this project's file, Enter saves and applies from your next message,
  Esc discards) that writes a new `agents` settings list in the skills grammar (`-name`,
  `+name`, `!glob`, `±path`; a plain entry is warned about and ignored). An off profile is left
  out of the `agent` tool's list and refused when the model names it — a run, a batch, a chain,
  a background spawn, a resume — with a sentence that says so and lists what is available: at
  the `agent` tool's hook, before any dialog, budget charge or process; and, should its file
  change under a `-<path>` entry after you approved the call, at the re-check just before the
  child starts, after the dialog and still before any budget charge or process
  (`tests/agents_ext/test_delegation_filter_795_796.py`; live with `openai/gpt-4o-mini` on
  OpenRouter, ADR-0304 "How it is held"). A saved change of the list that moves no row is
  shown in the panel on a line of its own until it is applied. You can still run it
  yourself with `/agents run`, take it with `/agents use` or `--agent`, and RPC `agents/run`
  is not filtered. `/agents list` gains an `ON` column; RPC `agents/list` gains `enabled` and
  `decidedBy`, and `settings/get`/`set` gain `agent_profiles` (the global list). A trusted
  project's file can turn on a profile your global file turned off; an untrusted project's is
  not read. A call the model already had approved keeps running. Extension authors get
  `ModelDelegation.resolve_for_model` for tools the model calls; this is a policy on aelix's own
  doors, not a security boundary — an extension, an RPC host or a `bash` that runs
  `aelix --agent` is not stopped by it.
- **A profile can name the profiles it may delegate to (#796, ADR-0304).** `agents: [explorer]`
  in a profile's frontmatter limits what the model may delegate to while that profile is the
  session's identity (`--agent`, `/agents use`); `agents: []` delegates to none, and no key keeps
  every profile that is on. Entries are profile names: a glob or any other non-name fails the
  profile; a name no profile has is a warning (`tests/agents/test_profile_agents_key_796.py`,
  `tests/agents/test_profile_discovery_795.py`; live R2 and R3). Aelix 0.1.0b2 and earlier
  ignore both keys — read from that code, not measured on an installed 0.1.0b2 (#383 owns that
  check).
- **Contributors: the way this repository is worked on is in the tree (#733, ADR-0303).**
  `scripts/preflight.py` reads your change (the commits since the merge base with `origin/main`,
  then what is staged, unstaged and untracked) and runs the gates it can fail: `--plan` lists them
  with the path that triggered each and runs nothing, `--claims FILE` writes the pull request's
  "How it was verified" block with each command, exit status, duration and the end of its output
  (`--claims -` prints it), and the full suite is never run but named last as what you still owe
  (`tests/test_preflight.py`).
  Seven agent skills live in `.agents/skills/` (the gates, live checks, tests that bite, close-out,
  the issue lane, handoffs, landing), with a byte-identical copy in `.claude/skills/` for Claude
  Code that `scripts/sync_agent_skills.py` writes and `tests/test_agent_skills.py` gates, loading
  each skill with aelix's own loader; `.claude/agents/aelix-verifier.md` is an independent
  verifier. A tracked `.claude/settings.json` runs `scripts/session_brief.py` when a Claude Code
  session starts: it writes nothing (`tests/test_session_brief.py` watches the index), uses no
  network (not even a partial clone's lazy fetch), is bounded and always exits 0.
  `tests/plugins/coarse_clock.py` gives `time.monotonic` the 15.625 ms tick of Windows on Python
  3.12 and older, on request. What ships: the three new `scripts/` files are in the root sdist, as
  every `scripts/` file is, and in no wheel; `.agents`, `.claude` and `tests/plugins/` are in no
  artifact (`uv build --all-packages`, measured for #733). `.agents`, `.claude/skills` and
  `.claude/agents` are in every exclude list, and `tests/packaging_gate/test_build_hygiene.py`
  plants all three. Because `.agents/skills/` now holds skills, aelix run in this checkout, a new
  worktree or a fresh clone asks the project trust question once, and `-p` prints a Notice line
  until the folder is trusted (ADR-0281).

- **Background jobs are on (#779, #611 S3e; ADR-0293, ADR-0295, ADR-0297, ADR-0298,
  ADR-0299).** `jobs/activation.py` `ACTIVE` is now `True`. In the TUI, `-p` and `--mode json`
  the model can run an agent in the background with `agent(action="spawn")` and a command with
  `bash`'s `run_in_background` (local shell), read either with the `job` tool, and stop a
  background command with `job_stop` and an agent with `agent(action="stop")` (`job_stop`
  refuses an agent and says to use that); a `-p` run through the product's own entry point
  offers `agent`'s `spawn`, background `bash` and the job tools, and its
  delegated child offers background `bash`
  (`tests/jobs/test_gated_cli_611.py::test_without_the_launcher_the_shipped_gate_is_on_in_both_processes`).
  `-p` and json wait for the jobs they started, and `/new`, `/resume`, `/fork`, quitting and
  `/reload` stop them; the TUI has the footer segment, the `/jobs` panel, Ctrl+B and a
  "Background jobs" row in `/settings`
  (`tests/tui/test_settings_rows.py::test_with_the_shipped_jobs_gate_the_background_jobs_row_is_one_more`);
  each is the entry below that built it. For the tool flags `job` and `job_stop` count as
  built-in tools (R9, the lead's call): `--no-builtin-tools` and a profile's `builtin_tools:
  false` turn them off, `--tools` keeps them only when it names them, `--no-tools` turns them
  off, a reload keeps that; `defaultTools` treats them as extension tools, as it treats `agent`
  and `aelix_status`. At #779, the tool registration covered the TUI, `-p` and
  JSON. Since #612, it also covers CLI-RPC and ACP backed by a capable native
  (`tests/cli/test_job_tools_builtin_779.py`). With jobs enabled, delegation uses
  the global `backgroundJobs.limits.agents` and any `backgroundJobs.maxTotal`
  limit. With jobs off, it uses `MAX_LIVE_CHILDREN = 4` (ADR-0307 D7). An extension's own `ctrl+b` shortcut is skipped while
  Ctrl+B is bound (`tests/tui/test_detach_key_611.py::test_an_extensions_ctrl_b_is_skipped_while_the_key_is_bound`),
  and `ExtensionAPI.jobs` and `ExtensionAPI.post_notice` are there. To turn it all off for a
  launch, set `"backgroundJobs": {"enabled": false}` in the global settings (the #778 entry
  below). The product rollback is the one line `ACTIVE = False`. Every gate-off path keeps a
  test pinned with the `jobs_inactive` fixture, and in real processes with a launcher that rolls
  the gate back (`tests/jobs/test_gated_cli_611.py::test_with_the_gate_rolled_back_neither_process_is_gated`);
  with the line applied these pass, and the ten tests that pin the shipped value fail by design
  (`test_the_shipped_gate_is_on` and the nine shipped-gate twins; ADR-0293's note). A session
  written with jobs on, holding a moved job, a placed notice and a waiting one, opened by the real
  CLI with the gate rolled back or switched off, sends only the user's request, with the placed
  notice replayed once and the waiting one not delivered; opened on again, it delivers the waiting
  one once and never places or sends the other again
  (`tests/jobs/test_rollback_779.py::test_jobs_on_then_off_then_on`). Guides: the new
  `docs/guides/background-jobs.md`, "Background delegation" in `agent-profiles.md`, "Running a
  command in the background" in `tools.md`, and `ExtensionAPI.jobs` and `post_notice` in
  `background-jobs.md`.
- **Background jobs (#722, #611 S1b, ADR-0293), on since #779.** A generic job
  service in product-core (`aelix_coding_agent/jobs/`), the kernel's notice inbox
  (`AgentHarness.post_notice`, `prompt_notices`), monitoring (a 5 s liveness loop, a footer
  segment, `/jobs`, the `job` and `job_stop` tools), the `-p` drain and the TUI's waker, gated
  by `jobs/activation.py` `ACTIVE` (on since #779; see the #779 entry above), and the kernel
  inbox behind `AgentHarnessOptions.notice_inbox`, which is off by default
  (`tests/harness/test_notice_inbox_722.py::test_with_the_inbox_off_the_kernel_is_what_it_was`)
  and which the CLI turns on only while `ACTIVE`, for `-p`, RPC and the harness a `new_session`
  rebuilds (`tests/cli/test_notice_inbox_wiring_722.py`).
  With the gate off (a rollback) there is no `/jobs`, no job tool and no footer segment, the `backgroundJobs`
  settings are not read (`tests/jobs/test_synthetic_kind_611.py::test_the_gate_off_refuses_the_facade`),
  and an extension probing `ExtensionAPI.jobs` or `ExtensionAPI.post_notice` sees what it saw
  before: `hasattr` is `False`, `getattr(…, None)` is `None`, `inspect.getmembers` lists neither,
  and reading one raises the interpreter's own `AttributeError` — type, message, `.name` and
  `.obj` (`tests/jobs/test_facade_611.py::test_with_the_gate_off_jobs_and_post_notice_read_as_absent`).
  The two names do appear in `dir()` and on the class, as properties.
  `-p`, RPC and TUI runs compared against the build before it with a scripted model and a real
  one showed no difference (the #722 fix round's gate-off diff). Tests: `tests/jobs/`,
  `tests/harness/test_notice_inbox_722.py`, `tests/cli/test_print_verdict_611.py`,
  `tests/cli/test_print_mode_background_611.py`, `tests/cli/test_notice_inbox_wiring_722.py`,
  `tests/tui/test_wake_611.py`, `tests/tui/test_restore_611.py`,
  `tests/tui/test_notice_never_touches_dialogs_611.py`.
- **Background delegation (#723, #611 S1c, ADR-0295), on since #779.** Delegation is
  the job service's first client: `agent(action="spawn")` runs one task as a job of the session,
  and `wait`, `status`, `stop` and `result` answer for the session's own agents, in the TUI,
  `-p` and json (the guide's "Background delegation", `docs/guides/agent-profiles.md`). With the gate off (a rollback) the
  `agent` tool's schema and description are what they were, a `spawn` is refused exactly as
  before, `/agents run` reserves nothing, and the live-children count and batch semaphore decide
  as before (`tests/agents_ext/test_agent_background_611.py::test_with_the_gate_off_the_tool_is_what_it_was`).
  With the gate off a `--mode json` run writes no `aelix_print_done` line, even when
  `AELIX_JOBS_PROTOCOL=1` is inherited
  (`tests/cli/test_print_done_protocol_611.py::test_with_the_gate_off_an_inherited_request_changes_nothing`),
  and a delegated child no longer inherits that variable or `AELIX_JOB` from whatever launched
  aelix (`tests/agents_ext/test_agent_background_611.py::test_the_child_is_asked_for_print_done_and_a_foreground_one_is_not`);
  a delegated run's envelope reads the line only when its parent asked for it
  (`tests/agents_ext/test_latest_run_611.py`). Tests:
  `tests/agents_ext/test_agent_background_611.py`,
  `tests/agents_ext/test_agent_background_ownership_611.py`,
  `tests/agents_ext/test_child_recovery_611.py`, `tests/cli/test_print_done_protocol_611.py`.
- **Background bash (#760, #611 S2d, ADR-0297), on since #779.** `bash` is the job
  service's second client: `run_in_background: true` returns a job id at once, the command's
  output goes to a file of its own, and one notice brings back the end of it and the file's path
  (or says the output may be incomplete when a starved reader could not confirm it read
  everything), with `job(action="result")` paging the file by bytes, in the TUI, `-p` and json
  with the local shell (`docs/guides/tools.md`). With the gate off (a rollback) the `bash` tool's schema
  and description are what they were, and a call that carries `run_in_background` runs in the
  foreground as before (`tests/tools/test_bash_background_611.py::test_the_parameter_is_absent_with_the_gate_off`).
  The job service's `start` takes a kind's `client_start`, its adapters a required
  `restored_note`, and its pages a `next_offset`; delegation's paging was unchanged by it and
  pages by bytes since #770 (the next entry). Tests: `tests/tools/test_bash_background_611.py`, `tests/jobs/test_client_start_611.py`,
  `tests/cli/test_bash_background_cli_760.py`.
- **Background jobs' last residuals before the switch-on (#749, #769, #770; ADR-0293,
  ADR-0295, ADR-0297), on since #779.** The job service keeps a session's ended jobs whole only up to 64;
  past that it lets go of the oldest that owes nothing — every notice of it placed or held out of
  every drain, in whatever order, its outcome written — keeping only what its session's records say of it with its elapsed
  time and last progress. It does so only for a kind that declares its ended jobs read from what
  they persisted (`KindCapabilities.reads_persisted`: background `bash` and delegation do; an
  extension kind that does not keeps every ended job whole), and only after checking that the
  job's snapshot (all but its payload), its rows at width 1000 and its first 16 KiB page read the
  same from its records as from the live job; one that would read otherwise, or whose records did
  not all land, stays whole. For those two kinds and a synthetic one, `/jobs`, `job`, `job_stop`,
  the footer and `agent()` read a job let go as before, and its runner is freed; an extension
  reading its own job's snapshot through the facade sees its kind's `decode` as the payload, as
  after a restart (`tests/jobs/test_retention_769.py`; for background `bash` and a background
  agent `tests/tools/test_bash_retention_769.py` and `tests/agents_ext/test_agent_retention_769.py`,
  POSIX). A background agent's whole result is written to a 0600 file beside its child session
  (`<children dir>/<run key>.result`) and read from there once the job is let go, and after a
  restart by `agent(action="result")`, `job(action="result")` and `/jobs result`; a file that is
  gone or changed is said, never replaced by the child's last answer; the delegation client's
  map keeps one small entry per agent, no task and no text
  (`tests/agents_ext/test_agent_retention_769.py`, `tests/agents_ext/test_agent_result_file_769.py`).
  A
  background agent's result read through `job(action="result")` or `/jobs result` pages by bytes,
  so a multibyte result is read to its end with every byte once
  (`tests/jobs/test_delegation_paging_770.py`). `agent(action="result"|"stop")`, `job result`,
  `/jobs result` and the unresolved notices say only what stays true: after a restart an agent
  whose run cannot be bound to its file promises no notice and one never checked against the OS
  may still be running; an agent whose settle failed is said not to be checked again; why a
  result cannot be read is a sentence, not a code. A restored job whose processes are gone holds
  no slot, and a failed read or `recover` is tried again on the next pass
  (`tests/agents_ext/test_restored_texts_749.py`, `tests/jobs/test_residuals_749.py`).
- **An off switch for background jobs (#778, #611 S3d; ADR-0293), on since #779.** With the
  job gate on, as it is since #779, `"backgroundJobs": {"enabled": false}` in the global
  settings turns background jobs off for a launch: no service, no `job` or `job_stop` tool, no
  `spawn`, no background `bash`, no footer segment and no `/jobs` — a `-p` launch offers the model
  what a gate-off launch offers, field by field, and every extension's `setup()` — `aelix
  status`'s too — sees what it sees with the gate off. It is read once at start, before any
  extension loads, from the global file only (a repository's `.aelix/settings.json` cannot change
  it); a value that is not a bool, or a `backgroundJobs` that is not an object, counts as on with
  one warning; and a delegated child reads the same file. `/settings` gains a "Background jobs"
  row, after "Agent delegation", that writes `backgroundJobs.enabled` alone and takes effect at
  the next launch; it is shown only while the gate is on. With the gate off nothing changes and
  the setting is not read (`tests/jobs/test_enabled_setting_611.py`).
- **A background agent whose answer holds half an emoji ends its job like any other (#782;
  ADR-0295).** A lone surrogate (`"\ud83d"`) in a background
  agent's answer killed its job before its outcome and notice were written, and
  `agent(action="result")` raised on it. The delegation client now turns each lone surrogate into
  U+FFFD where a child's text enters it — its answer, its brief and its progress — so the job ends
  with one notice, and `agent(action="result")`, `job(action="result")` and `/jobs result` read
  the same text, from its result file too once the job is let go
  (`tests/agents_ext/test_agent_lone_surrogate_782.py`). A child that named a tool with such a
  half no longer fails its background job or makes a foreground `agent` call raise. A foreground
  agent's result keeps the half as before; on openai-completions its model reads the answer with
  the half dropped. With the Anthropic adapter such a foreground result still ends the turn with
  an encoding error before anything is sent, as before this change.
- **Ctrl+B moves a running delegation into the background (#775, #611 S3a, ADR-0298), on since
  #779.** In the TUI, with background jobs on, Ctrl+B moves the one running `agent`
  call with one task, or a `resume`, into a background job of the session without starting it
  again: the call returns at once with "Moved to the background at the user's request: …", the
  agent keeps running, and its result comes back once as a notice
  (`tests/agents_ext/test_detach_611.py`). Ctrl+B is not taken — the cursor moves left, as before,
  and nothing else happens — with no running call or several, while an interrupt or an abort is
  pending, during a session change or reload, with the completion menu open, without input focus,
  or after a refused attempt (one attempt per call); under a focused dialog it does nothing, the
  input's cursor included (`tests/tui/test_detach_key_611.py`). When the key is taken and the move
  itself is refused — under a task factory, an abort or interrupt asked for in the meantime, a run
  that ended or whose slot is spent, or a failure while publishing the job — the run goes on in the
  turn and one line says why (`tests/agents_ext/test_detach_commit_611.py`,
  `tests/agents_ext/test_detach_atomic_611.py`). Keys act in the order pressed: an Esc handled
  before or with Ctrl+B in one loop turn wins; Ctrl+B pressed first moves the call, and the Esc
  then stops only the turn. An extension's `ctrl+b` is skipped while the key is bound, and
  `/hotkeys` lists it, "twice in tmux". A call that is never moved ends exactly as before in the
  five scenarios measured (`tests/agents_ext/test_detach_driver_611.py`). A resume of a running
  background agent — spawned or moved — is now refused as running ("that agent is already
  running"), before its dialog; with the gate on and before this change a running spawned agent's
  resume was refused by its child session's writer lock instead ("that agent's session is in use by
  another process"). With the gate off (a rollback) or `backgroundJobs.enabled: false`, Ctrl+B is
  `backward-char` and every call is awaited as before (`tests/tui/test_detach_key_611.py::test_without_jobs_ctrl_b_is_backward_char_as_before`).
  In tmux press it twice (`docs/guides/agent-profiles.md`).
- **`/jobs` opens a background-jobs panel (#776, #611 S3b, ADR-0299), on since #779.** In
  the TUI a bare `/jobs` opens a panel in place of the input line that lists the session's
  background jobs —
  delegations and bash commands alike — and redraws every second at a fixed height: `↑↓` select,
  `Enter` writes the job's detail above it, `r` closes it and pages the result into the transcript,
  `s` `s` stops the selected job, and `Esc`, `q` or `Ctrl+C` close it without interrupting a
  running turn (`tests/tui/test_jobs_panel_611.py`); a SIGTERM with it open ends aelix. The second `s` stops only the job the first one armed, and
  only while it is still listed, not ended, in the same session and less than 3 s later; moving
  the selection, a dialog over the panel, closing it or a reload disarms it, and the job's notice
  says "stopped by the user (/jobs)" — and so does one `/jobs stop` stopped, which said
  "stopped by the user (/jobs stop)" before. While the panel is open a
  finished job's result waits for it to close, and the key row says so. `/jobs list` prints the
  table, as RPC's `commands/run` does for a bare `/jobs` and `job(action="list")` always does
  (`-p` and json do not run `/jobs` as a command; the text goes to the model, as before); its ACTIVITY
  column now says what a job does instead of repeating its title, AGE goes before TITLE gets
  under 20 cells, so TITLE keeps 20 cells at 80 columns (it had 5), and long, CJK or emoji titles
  (`❤️`, `1️⃣`, joined sequences) are cut by terminal cells with `…` instead of wrapping, measured
  for `rich` 13.7.1 to 14.3.4, the `[tui]` extra's range (`tests/jobs/test_jobs_table_776.py`). With the gate off (a rollback) there is no `/jobs`, as before.
- **A turn that is over leaves a dim `✓ done · 4.2s · 14:05` line in the TUI (#702,
  ADR-0153).** The `Working…` row used to vanish and leave nothing of how long the turn took
  or when it ended. A typed turn now ends with one dim line: `✓ done`, `stopped` after `Esc`
  or `Ctrl+C` (in a retry's wait too), or the time alone under a failure's red `✖` line, then
  the length (`840ms`, `4.2s`, `42s`, `1m 12s`, `1h 03m`) and the local `HH:MM` it ended.
  Commands, lines an `input` hook handled and turns an extension starts leave no line.
- **The input shows what Enter will do with a line, and a `!` line runs while the
  model is answering (#596, ADR-0287).**
  - Type `!` and the input is in shell mode: the `!` (or `!!`) takes the place of
    the `❯`, the lines above and below the input turn magenta, and the row under
    it says what Enter will do and whether the model sees the output. Backspace
    right after the `!` leaves shell mode with the command kept; `Esc` clears the
    whole input. The `!` stays in what you typed, so history, `!!` and Ctrl+G are
    as before.
  - A `!` or `!!` line Entered while the model is answering (or while `/compact`,
    a turn an extension started, or any command runs) now runs at once, and the
    answer goes on. Before, it was sent to the model as text. The command, then
    the last lines of its output, wait under the answer, above the input, and
    move into the transcript when the turn is over, so they never split the
    answer or a tool's output; the model sees a `!` command's output on its next
    turn, never a `!!` one's. One `!` command runs at a time: Enter on a second
    keeps it in the input and says why. `Alt+Enter` on a `!` line during a turn
    runs it after the turn.
  - A long paste that starts with `!` (6 or more lines, or 1000 or more
    characters, shown as `[Pasted text #1 +N lines]`) is drawn as a prompt and
    sent to the model as text, during a turn and idle; it used to run every
    pasted line in the shell during a turn. A shorter paste is inserted as
    typed, so one that starts with `!` is a shell line. `!` typed before a long
    paste runs it as a `!` command.
  - A `!` command's output reaches the model reliably: a turn an extension starts
    while it is being recorded waits for it instead of leaving it off the
    session's branch, and a record held through `/compact` is no longer lost
    when you press Ctrl+D. After `/new`, `/resume`, `/fork`, `/clone` or
    `/import` it is not written into the session you left.
  - `@path` file references are drawn in the theme's accent colour as you type
    (underlined under `NO_COLOR`). Nothing is looked up on disk while you type.
  - The status line under the input is a little dimmer, so it reads as a layer
    under the input. Colours that segments set themselves (the permission badge)
    are kept, and `NO_COLOR` leaves it as it was. The default theme's grey is
    meant for dark terminals; on a light one, use the `light` theme.
  - Themes gain two roles: `shell` (default `magenta`, `dark` `bright_magenta`,
    `light` `medium_violet_red`) and `statusline` (`grey70`; `light` `grey30`).
    A theme file without them gets magenta for shell mode and an undimmed footer.
  - The input and its lines stop at the render width, as the transcript does.
    Set `"renderMaxWidth": 88` in `settings.json` to change its default of 120
    (public key in `settings/types.py`, ADR-0219). The input area is two rows taller.
  - The completion menu no longer covers the status line and footer. Once the
    screen is full it opens upward, above the input, at its full height (on a
    24-row terminal it used to show three or four entries over the footer);
    before that it drops down and moves the status line and footer down.

- **Extensions can be turned off one at a time, in `/extension`'s Installed tab
  (#25, ADR-0284).** The tab used to be a read-only list; turning one extension
  off meant deleting its file or uninstalling it.
  - Every extension aelix found is listed, on or off — built-in, project,
    global, installed and `-e` — with its description and what it contributes,
    and the MCP servers (read-only, in `/mcp`'s words, with the extension that
    declared each). Space turns one on or off, ← → picks the global or this
    project's `settings.json`, typing searches, Enter saves, Esc discards; Tab
    moves to Discover and Sources and back without losing unsaved changes.
  - Nothing changes until `/reload` or a restart; the row says `off · /reload`
    until then. An extension that is off is not imported at all — not to list
    it, not to vote on project trust, not by `aelix status` — so its tools,
    commands, hooks and skills are gone. `/reload` leaves one line saying what
    changed and what failed to load.
  - The panel writes the `extensions` list, pi's grammar: `-name` / `+name`,
    `!glob`, a path; the project's file decides over the global one. A name is
    the manifest's `plugin.id`, an installed pack's entry-point or distribution
    name (also when a symlink in the extensions folder found it first), a
    file's name without `.py`, or a directory's name — a `pyproject.toml`
    package's directory included, and each file it declares also by its row's
    label (`bundle/worker.py`). When two extensions share a name the panel
    writes the one you toggled by its path, so the other keeps its value;
    turning both off in one save writes the name, and a change only a hand
    edit can make says which entry to add to which file. A path entry works
    under a symlinked `~/.aelix` too. An entry that names nothing found, or a
    built-in, is warned about at launch.
  - Guardrail, Permission and Status stay always on, the Agents extension
    follows `[features] agents`, an extension named with `-e` stays on for the
    run, and `--no-extensions` keeps everything else off; each row says so. An
    untrusted project's extensions are one row with a count; nothing there is
    read.
  - An MCP server an extension declared keeps its connection when `/reload`
    turns the extension off — its tools, and only its own, are hidden from the
    model at once, and come back usable when it is turned on again — and one
    whose extension was off at launch connects at the next launch. An extension
    that is on but fails to load keeps its servers' tools in use, and says so.
    A provider an extension registered stays in `/model`, and a new shortcut key
    binds, at the next launch; the save and `/reload` say so.
  - A delegated agent never loads an extension the session that delegated to it
    turned off, nor starts that extension's MCP servers.
  - `/tool` shows an extension turned off as one `ext off` row, and two that
    share a name with where each came from (`weather.py (global)`).

- **Tools can be turned off one at a time: `--exclude-tools` for a run, and the
  `/tool` panel for good (#510, ADR-0283).** Turning `bash` off used to mean
  naming every other tool, extension and MCP tools included, in `--tools`.
  - `--exclude-tools` / `-xt bash,'github__*'` removes tools for this run:
    names, or patterns where `*` matches anything (quote them). The model is not
    told about an excluded tool, a call to it fails as an unknown tool, and
    nothing brings it back — no extension, `/reload` or MCP connection. It wins
    over `--tools`; repeating the flag adds to the list; a name that matches no
    tool is a warning, not an error, and so are `--exclude-tools=bash` and a
    value starting with `-`, which exclude nothing. Delegated agents get the
    same list.
  - `/tool` (or `/tools`, which used to only list the active tools) lists every
    tool by source — built-in, each extension, each MCP server — on or off.
    Space toggles, Enter saves to the global or this project's
    `settings.json` and applies from your next message (after a running turn,
    if one is), Esc discards. A tool a flag or an agent profile fixes for the
    run is shown locked with the flag (`excluded`, `--tools`, `--no-tools`,
    `profile`); a server that is off and an extension that failed to load are
    shown with where to change them, and are never turned on from here.
  - The panel writes `defaultTools`, pi's setting: `-name` / `+name` turn a
    tool off / on, plain names choose the built-ins, `[]` on its own turns the
    built-ins off (in the project file next to a global list it changes
    nothing). Every tool is on unless the list says otherwise; extension and
    MCP tools can be named too. A tool turned off there stays off even if an
    extension asks for it, and a delegated agent is started without it, even
    one that does not read this project's settings. Saving one tool moves no
    other; when a global save cannot do that here, the panel says to save to
    This project instead and writes nothing.
  - In `--mode rpc`, `tools/set_active` refuses a tool the run removes or
    locks off, with the reason, and turns on one `defaultTools` turns off, for
    this run.
  - New guide: `aelix docs tools`.

- **An MCP server can be turned off without deleting it: `"enabled": false` in
  `mcp.json` (#512, ADR-0282).** The key used to be ignored — a server written
  with `"enabled": false` was started anyway.
  - A disabled server is not started and the model never sees its tools; `/mcp`,
    `/extension`'s Installed tab and `aelix status` still list it as `disabled`,
    last, with the file and key that turn it back on. `enabled` defaults to
    `true`; a change takes effect at the next start (`/reload` does not
    reconnect MCP servers).
  - A delegated agent never starts a server its parent's `mcp.json` kept off,
    or an extension's server of a name that file declares, whichever file the
    agent itself reads. It usually reads a different one: it does not trust the
    project and does not get `$AELIX_MCP_CONFIG`. The parent passes it the
    names — never a command, url or credential — and they can only keep
    servers off. The list is capped at 16 KiB, several hundred names; past
    that the agent still starts, and aelix warns how many names it left out.
  - `enabled` must be `true` or `false`: `"false"`, `0` or `null` is a warning
    and that server is not started; the others start as usual. `"disabled":
    true` (another client's spelling) is not read: it does not turn that server
    off, and a warning says to write `"enabled": false`.
  - The three surfaces now use the same state words — `connected`, `failed` (its
    connect at launch failed; `/mcp` used to say `disconnected`), `disconnected`,
    `disabled`, and in `aelix status`, which starts nothing, `enabled`.
  - `aelix status` has an MCP block: the file a launch here reads, each
    server's transport and state, and that file's warnings (also under
    `--no-extensions`; endpoints are not printed, since a url can carry a
    token, and an invalid entry's warning names the field, not its value). An
    untrusted project's `.aelix/mcp.json` is reported as skipped. It now
    applies your global `defaultProjectTrust` as a launch does, and says that
    an extension's `project_trust` handler or the trust prompt can still decide
    otherwise.
  - `/mcp` shows server names and file names as plain text: markup in a name
    is no longer interpreted (`close[/]` used to blank the panel) and escape
    codes are stripped. It shows a url as its scheme, host and port only — a
    token can ride the query or the path — and a long name is cut with `…`
    instead of pushing the state off an 80-column screen.
  - A server name your `mcp.json` declares — enabled, disabled or skipped — is
    no longer given to an extension's server (`contributes.mcp_servers`): that
    server is not started, and a notice says which extension and which file.
    The old notice said such a server "starts"; it never did. In an untrusted
    project, whose `.aelix/mcp.json` replaces your global file there, the
    global file's names still count.
  - An entry with no `command` (stdio) or `url` (http/sse) is reported when
    aelix starts instead of failing at connect. In a project's
    `.aelix/mcp.json`, an entry that only sets `enabled` — pi's way to turn off a
    global server in one project — is told it does nothing here: aelix reads
    that file instead of the global one, not on top of it.
  - New guide: `aelix docs mcp` (`mcp-servers`).

- **Skills in `~/.agents/skills` load everywhere, and a trusted project's
  `.agents/skills` load from the folder up to the repository root (#509,
  ADR-0281).** These are the Agent Skills locations pi and other agents use;
  Aelix read only its own folders, so skills written for another agent were
  not there.
  - `~/.agents/skills` is read in every folder, never gated, after
    `~/.aelix/agent/skills` (a same-name skill in `~/.aelix/agent/skills` wins).
  - `.agents/skills` in the working folder and each folder above it, up to the
    repository root (or the filesystem root outside a repository), load only
    when the folder is trusted, after `.aelix/skills`, nearest first. A
    repository with skills there now asks the trust question, and under `-p` is
    skipped until `--approve` or a saved decision; a folder under your home
    directory does not ask because of your own `~/.agents/skills` (also when
    `HOME` is spelled in another case, or a project links to it). A
    `.agents/skills` holding only a `README.md` does not ask.
  - A write under `.agents/` is no longer auto-accepted, as under `.aelix/`:
    `auto-accept-edits` asks for it and a delegated agent is refused it, so
    neither can leave a skill there that a later run loads. A write to the
    real folder behind a symlink named `.agents` (or `.aelix`) is asked about
    too (#646, under Security).
  - The trust question says it also loads them and names the ones it found
    (`../.agents/skills`, and `../×5/.agents/skills` more than three folders
    up); `/trust` shows them too; the `-p` notice reads "… and .agents/skills
    skipped in an untrusted directory", and `aelix status` and the `/reload`
    trust message name them as well.
  - In those folders a `README.md` at the top is not a skill (no warning at
    every launch), and a `.md` file with a `description` in a grouping folder
    is — as pi reads them. A skill file that is not UTF-8 is skipped with a
    warning instead of stopping every skill from loading.
  - `/skill` groups skills by each directory, `.agents/skills` ones included
    (a folder above yours as `../.agents/skills/`), a same-name copy shown as
    shadowed under its own directory, and an untrusted folder shows one locked
    row per directory it did not read. A scrolled list no longer shows a group
    header with nothing under it.
  - `~/.claude/skills` is still not read by itself; add it to the `skills` list
    in `settings.json`.

- **`/skill` turns skills on and off, and the `skills` / `prompts` settings
  lists work (#511, ADR-0279; absorbs #595).** The lists pi documents were in
  every settings file and read by nothing: `"skills": ["-pdf-tools"]` did
  nothing, with no warning, and the only way to stop the model seeing a skill
  was to delete it.
  - `/skill` (and `/skills`) opens a checklist of every skill found, on or off,
    grouped by where it came from, with each one's path, description and state.
    Space turns one on or off, ← → chooses whether Enter saves to your global
    settings or this project's, typing searches, Enter saves and applies, Esc
    discards. The panel keeps its height while open and closes in one frame,
    leaving a summary of what changed in the transcript. A skill forced on by
    `--skill`, a same-name duplicate and an untrusted project's skills are
    locked and say why. A save that fails keeps the panel open and names the
    file; it is never reported as saved.
  - A change reaches the model from the next message, never inside a running
    turn; skill text already in the conversation stays. A skill that is off is
    left out of `<available_skills>`, RPC `get_commands` and `/skill:<name>`,
    which answers `<name> is off — /skill to turn it on`.
  - The lists use pi's grammar: a path adds a directory (`"~/.claude/skills"`),
    `!glob` turns matches off (minimatch's globs, ranges like `{1..3}` and
    `@(a|b)` groups included), `-name` / `+name` turn one off or on. The project
    file's entry wins over the global file's; a global name or glob also reaches
    project skills. The panel edits the list on disk at the moment it saves, so
    hand edits and another session's saves are kept, and a hand-written glob
    survives. A nested extglob no longer hangs the launch: it finishes instead
    of backtracking forever, everyday globs match in milliseconds, and a glob
    whose braces expand to more than 256 alternatives is not used and is
    reported instead.
  - Prompt templates are filtered by the `prompts` list the same way, at launch
    and on `/reload`; there is no panel for them.
  - Saving to "This project" in a folder with no `.aelix/settings.json` creates
    it, which puts the folder under project trust from the next launch (it asks
    unless a decision is saved or `defaultProjectTrust` decides); the panel says
    so and asks for a second Enter.
  - Settings saves hold across sessions: the panel, the setters and RPC
    `settings/set` take one lock file per settings file before reading it, so
    two sessions saving at once keep both changes; a file that exists but cannot
    be read, or was broken by hand since launch, is never overwritten as if it
    were empty (a queued setting change fails instead); a save that another
    session keeps waiting gives up after 30 seconds without freezing the TUI; a
    symlinked settings file stays a symlink; the temporary file a save writes
    through has a fresh name each time; and a settings file saved with a UTF-8
    BOM (Notepad) loads, as in pi, instead of failing to.
  - RPC `settings/set` of `skill_paths` / `prompt_template_paths` edits the
    global list on disk and fails when the file cannot be written; any RPC
    `settings/set` now fails when the global settings file did not load, instead
    of reporting a write that was skipped. `settings/get` no longer turns a
    string value into a list of characters.
  - `--prompt-template <file>.md` loads that one template, not every template in
    its folder.
  - An entry that matches nothing, a path that is not a directory and a value
    that is not a list of strings are reported once on stderr at launch, and so
    is a non-empty `themes` or `packages` key, which nothing reads yet
    (`extensions` is read by `/extension`'s panel, #25).
  - New guide: `aelix docs skills-and-prompts`.

- **A delegated agent can be resumed on its own session, inside the limits it
  ran with (#610, ADR-0277).** A delegated agent used to be over once its result
  came back: a stopped one's result (#604) named its session and told the model
  not to start the work again, but the only way on was a new delegation that
  started from nothing. Now the model can continue the same agent — finished,
  stopped or failed after it started — in its own session file, with its whole
  conversation, and never with more authority than its first run was granted,
  nor more than a new delegation would get now.
  - The `agent` tool takes `action` (`run`, the default, or `resume`) and
    `id`. A resume passes the id the agent's result shows — on its `Session:`
    line, or in the heading of a parallel or chain member that did not finish
    — the profile it ran as, and its next instruction as `task`, which may be
    up to 64 512 bytes; the agent reads a short note in front of it saying it
    is being resumed and that a tool call showing no result may or may not have
    run. A resume refuses a non-empty `tasks`, a `mode` other than `single`,
    any `cwd` and `background: true`; a `run` refuses an `id`; and an unknown
    `action` and an id that looks like a file path are refused too — an
    unknown key used to be ignored, so a model that asked to resume got a new
    delegation.
  - Every delegation now records in your session what bounded its agent: the
    posture granted, its tools, whether it loads context files, its thinking
    level, its model and provider, and its directory — as values, never as
    command-line text, checked field by field when they are read back, from
    the record written when the agent was first delegated: a record that does
    not hold valid limits, or whose later lines disagree with it, is refused,
    not run. A resume runs on the narrower of those and what a new delegation
    would get now, item by item. Its model stays the recorded one, even after a
    `/model`, and so does its thinking level when its first run was given one;
    a profile that names its own model or provider and no `thinking:` starts
    each run, a resume included, at your global `defaultThinkingLevel`.
  - Consent is taken as for a new delegation, with the posture its first run
    was granted as a ceiling, also where nobody is asked (`yolo`, `-p`). So a
    `-p` run started without `--permission-mode` resumes the agent read-only;
    give the second `-p` run the same `--permission-mode` as the first to
    resume the agent as it ran then. The dialog reads
    `Resume agent '<name>'?` and shows the agent's session id, directory, the
    posture it will run at — and its first run's, when that was wider
    (`Permission: plan (first run: auto-accept-edits)`) — its model, the task
    it was first given and the new instruction; it offers file edits only if
    the first run was allowed them. In `yolo`, where nobody is asked, a
    resumed agent that may write is announced on the status line as
    `resuming <name> at <posture>, from <file>`.
  - A resume that cannot run is refused before anything is spent, with the
    reason: an id this conversation's model did not delegate (the refusal lists
    up to ten agents it can resume, newest first, with how each last ended), an
    agent started with `/agents run`, one delegated before this change, a
    forked conversation, a missing, damaged or replaced session file, a changed
    profile, directory or provider registration, or an agent still running —
    here, in another process, or open in `aelix --session`. What was checked
    when the call was approved is checked again right before the agent starts.
  - A resume is a run of its own, counted with the original delegation in the
    footer, `/cost`, `/stats` and History.
  - A successful delegation's result now ends with `Session: <id>` above its
    footer, and an ok member of a parallel or chain call shows it on a line of
    its own; without a session nothing changes. A stopped or failed single
    agent's result, which told the model not to delegate the same task again
    from scratch and to check what it changed, now also says how to continue it
    if it should go on — `agent(action="resume", …)` with its profile and id
    filled in — when it has a session. After Esc, the report the model gets
    with your next prompt says the stop was intended, and tells it to resume or
    repeat that work only if you ask.
  - #610 added resume through the model's `agent` tool. Since #836, an idle
    host can also use `children/resume` when the native advertises it. Both paths
    require an agent originally delegated by the model. Agents started with
    `/agents run` or `agents/run` are ineligible (`test_children_resume_836.py`).
    `SubagentResult` and the `SubagentRuntime` Protocol are unchanged; the RPC
    delegation channel, which no product path uses yet (#123), cannot resume,
    and a resume on it is refused before anything is spent.
- **The published model catalog can be checked only when you ask** (#609).
  `/settings` → **Check model catalogs** off (the global setting
  `checkModelCatalog: false`) stops the automatic checks at start-up, in the
  model pickers, on a `/model` miss and after `/login`; `aelix update --models`
  still checks, and the stored catalog is still used. Default on, as before. A
  project `.aelix/settings.json` cannot change it. With it off, a withdrawn model
  reaches you only when you run the command, and a session already open only when
  you restart it. The README's list of requests aelix
  makes for itself now names the model catalog check (#434 had left it out).
- **Models published between releases reach you without a release** (#434,
  ADR-0264 §10 2026-10-27). aelix now reads its own published catalog,
  `https://handochan.github.io/aelix-catalog/v1/index.json`, as pi reads
  pi.dev: a model id the catalog adds for a provider this build ships becomes
  selectable and routes as a shipped one would, and a known id takes the facts
  `main` has for it. A published row never carries transport: every row keeps,
  or inherits from its provider's shipped rows, this build's API, base URL,
  headers and compatibility flags, so no published file can send a request
  anywhere a release does not. A revision is used only when it was built from a
  `main` that holds this build's catalog.
  - It checks at an interactive or RPC start-up (in the background, at most
    15 s, never in a delegated agent), when the `/model` or `/scoped-models`
    picker opens, when `/model <term>` matched nothing ("Refreshing model
    catalogs…", then it matches again), after `/login`, and at the new
    `aelix update --models` (forced; each outcome on stderr; exit 1 on a
    failure). Unforced, at most every 4 hours. The `/model` picker shows the
    cached list at once and re-renders when the check lands.
  - The cache is `~/.aelix/agent/models-store.json` (`0600`, written
    atomically under `models-store.json.lock`); `--list-models` and `-p` read
    it and never check. `--offline`, `AELIX_OFFLINE`/`PI_OFFLINE` or
    `AELIX_MODEL_CATALOG_URL=` turn it off; a project `.env` cannot set that
    variable.
  - A rollback or withdrawal reaches you at the next check: the models it
    took out leave the lists, a resume on one falls back with
    `Could not restore model … (withdrawn from the published catalog)`, and a
    settings default or `OPENROUTER_DEFAULT_MODEL` naming one counts as unset;
    `/reload` keeps the model the session is on, and a typed id still
    resolves as typed.
  - Extensions get `model_catalog_refresh`, an observational hook event and
    aelix's first one pi lacks.
  - Copilot's policy enablement at `/login` reads only this build's shipped
    rows, and quotes the id in the request path.
  - The catalog repository, `handochan/aelix-catalog`, is live (#172, ADR-0264
    §10 2026-10-28). It publishes on weekdays at 10:17, 12:17 and 14:17 KST,
    and only when the content changes.
- **348 models the catalog was missing**, folded back from models.dev and
  OpenRouter with `scripts/refresh_catalog.py --apply` (#172, ADR-0264 §10
  2026-10-27). That is 1529 → 1877 rows across the same 35 providers. Nothing
  was removed or moved; two shipped rows changed (below). Among them: Claude
  Opus, Sonnet and Haiku 5.5 on `anthropic`, `github-copilot`, OpenRouter and
  the gateways; `gpt-6-luna`, `gpt-6-sol`, `gpt-6.1-sol` and `gpt-6.1-terra`
  (openai, Copilot); and `grok-4.7`. The first publication of the hosted
  catalog (#434) now starts from them instead of 288 ids behind. The review
  measured what its keys reached (Anthropic, a Copilot seat, OpenRouter) and
  corrected these by hand:
  - Copilot's `grok-4.6`, `grok-4.7` and `mai-code-1.1-flash` use the
    Responses API, the only endpoint Copilot lists for them. On chat
    completions, `grok-4.7` and `mai-code-1.1-flash` answered 400. `grok-4.6`
    and `mai-code-1.1-flash` were already shipped that way.
  - Claude Haiku 5.5 thinks adaptively: given a thinking level, it answered
    400 "thinking.type.enabled is not supported" (measured at `high`). MiniMax
    M3.1 Flash gets the same flag (pi.dev's; unmeasured).
  - Claude Opus and Sonnet 5.5 no longer offer `off`, which they refuse. A
    launch with no level now starts at `low` instead of answering 400.
  - Nine opencode rows (Grok 4.5 to 4.7, Grok Build 0.1, the Muse models) use the Responses
    API, as models.dev's per-model package and opencode's other OpenAI-package
    rows say. Four Gemini rows no longer offer `off`, where it sent a thinking
    budget of 0. Both are unmeasured.
  - Smaller fixes: Bedrock's new `eu.*` rows use the EU region; one Claude row
    on opencode-go no longer rides a qwen transport; `deepseek-flash` offers
    DeepSeek's levels; Claude 5.5 sends no temperature. The rows ADR-0266's
    `max` rules cover got them.
- **`--model fireworks/<id>` can go to OpenRouter now** (ADR-0249's
  2026-10-27 note). OpenRouter lists `fireworks/ember-1` since the fold-back,
  which makes `fireworks/` an OpenRouter namespace. A catalogued Fireworks id
  (`fireworks/accounts/fireworks/models/…`, none of them on OpenRouter) now
  goes to OpenRouter when you hold an OpenRouter key of your own and no
  Fireworks key of your own. Before, it stayed on the `fireworks` provider.
  "Your own" means exported, `/login` or `models.json`; a key only in a
  project's `.env` never chooses a route (ADR-0250). A Fireworks key of your
  own, `--api-key` or `--provider fireworks` keeps it on Fireworks.
  `fireworks/ember-1`, which only OpenRouter lists, goes to OpenRouter unless
  you pass `--provider fireworks` or hold only a Fireworks key of your own.
- **RPC hosts: native runtime controls beside pi's roster (#593, #594, ADR-0275).**
  `--mode rpc` accepts `{"type": "aelix_control", "method": ..., "params": ...}`
  requests, answered with the usual correlated `response`. They cover extension
  commands, prompt-template and skill preparation, resources and reload, typed
  settings, permission posture and evaluation, the active tools, client MCP
  servers, provider auth, extension inventory, agent profiles and delegation, and
  branching. The 29 pi commands are unchanged. `capabilities` lists only what the
  host's services can serve, so the WebSocket server advertises fewer methods
  than the CLI. Ordinary mutations serialize and need an idle runtime. A
  classic prompt or session replacement waits out those mutations, and the
  reverse. `ui/enable`, #612 child interventions and #853 permission tightening
  have turn-safe paths under the conditions in the control-v1 contract.
  `commands/cancel` targets one operation and never cuts a harness replacement
  half-way. That covers a reload, a branch, and an extension command's own
  `ctx.new_session` / `fork` / `switch_session` / `reload`. A cancelled command
  stops once its replacement has finished. A mutation queued when stdin closes
  does not run. After `ui/enable`, command dialogs can appear during
  `commands/run`, `agents/run` and `auth/login`. `selections/set` can ask to
  create a project settings file (#624), and `children/resume` can ask for
  consent (#836). After `ui/enable {"enabled": true, "childApprovals": true}`, even a
  classic prompt can produce a delegated child's tool approval (#612). The
  parent's default tool gate is unchanged. A project agent profile needs `--approve` or the RPC confirmation. A setting is
  reported saved only after it is written. Client MCP servers never widen an
  explicit tool selection. Verified with synthetic tests and a real-provider
  native RPC run. Aelix Studio, real-provider OAuth and Windows packaged installs
  are not yet verified.

- **Maintainers: the release can be dry-run before its tag (#535, ADR-0269).**
  `release.yml` now also runs by hand: `gh workflow run release.yml --ref main
  -f tag=v0.1.0` builds the commit and runs `candidate-smoke` on
  Ubuntu, macOS and Windows, with the same tag gate and version/pin assert the
  tag push would run, and stops there. `github-release` and `publish` run for
  a tag push only (each says so in its own `if:`), so a manual run creates no
  Release and uploads nothing to PyPI. Until now the smoke's macOS and Windows
  legs would first have run on the release tag itself. RELEASING.md's *Cutting
  a beta* runs the dry run as step 5, before the tag. The smoke script's
  failure line also reaches a Windows leg's log now: a message quoting a
  character outside cp1252 ended in a `UnicodeEncodeError` traceback instead
  of the `::error::` line, because the step runs it with `-I`, which ignores
  `PYTHONIOENCODING`.

- **Maintainers: the model catalog can now be built for publication between
  releases (#172, ADR-0264, ADR-0232).** `scripts/publish_catalog.py build`
  fetches models.dev and OpenRouter's public model list, runs the generator's
  additive plan over the committed catalog, and writes a content-addressed
  revision (`sha256-<hex>.json`) and the next `index.json` that a scheduled job
  in a separate repository, `handochan/aelix-catalog`, will publish. A
  published row carries facts only (name, reasoning, thinking map, input,
  cost, window, output cap) plus the two fields the transport rule reads:
  `api`, `baseUrl`, `headers` and `compat` are never published, and a client
  takes them from its own shipped catalog. Nothing is published when a check
  fails: the pin test, the catalog tests and the new contract test run against
  the applied catalog; every committed row must be present and unchanged; no
  row may carry transport; every row must pass the client's parser
  (`aelix_ai.hosted_catalog`), with each new row inheriting, through the
  client's copy of the rule, the transport the generator wrote; at most 100 ids
  new per publication; and the revision's lineage (the digests of `main`'s
  catalog history) must end in the committed catalog's. The transport rule
  itself moved to `aelix_ai/catalog_inherit.py`, so the generator and the
  client run one implementation; its score is unchanged (95.3% forward over
  r7's inputs). `scripts/refresh_catalog.py` now gives a new reasoning row a
  thinking map derived as pi derives one (Xiaomi's and Together's off/high
  rule, OpenRouter's supported efforts, models.dev's effort list where the
  wire sends the level's name), or none; `--fetch` downloads OpenRouter's list
  too and `--apply` refuses without it. `RELEASING.md` gains the fold-back that
  commits published additions before each release.
  `tests/test_hosted_catalog_contract.py` runs the publisher and the parser
  together on every pull request, without network, with a frozen schema-1
  sample. Users see no change yet: the client that reads the hosted catalog is
  #434. `handochan/aelix-catalog` itself and its first publication came later
  (2026-10-27), after the fold-back of 348 models: measured on 2026-10-21, a
  first publication would have added 288 ids against `main`'s catalog, over
  the 100 cap.

- **Contributors: CI now fails when a function gets more complex (#293, ADR-0300).** A new
  step on every CI leg, `Complexity ratchet (ruff C901)`, runs
  `uv run python scripts/check_complexity.py --check --require-base --github-event` over the `.py`
  and `.pyi` files git tracks in `packages/` and `src/`, wherever they are
  (`tests/test_complexity_ratchet_293.py::test_every_tracked_file_is_measured_wherever_it_is`).
  A function may score at most 20 under Ruff's C901 unless `complexity-baseline.json` lists it,
  and a listed one may not score above its listed number
  (`::test_a_new_function_over_twenty_fails_and_one_at_twenty_passes`,
  `::test_a_raised_score_fails_with_old_and_new`); same-named definitions in one file (a `def` in
  each arm of an `if`) are held as a set, so a score can pass from one of them to another, an
  unlisted one included, as long as the set does not rise (ADR-0300 §2). The functions already over 20 when the gate
  landed are the list; `run_tui` tops it. A change that lowers a listed score must run `--update`
  and commit the lower number with it, or the step fails, so the lower number is the new ceiling
  (`::test_a_lowered_score_fails_until_update_lowers_the_baseline`); `--rename OLD NEW` carries an
  entry when a listed function is renamed or moved, except that moving a listed one out from before
  a same-named definition, or in above a listed one, takes two changes (ADR-0300 Consequences,
  `::test_moving_a_listed_definition_out_from_before_a_same_named_one_takes_two_changes`); and
  `--update` also rewrites same-named definitions that a reorder or a stub above them renumbered
  (`::test_reordered_same_named_definitions_are_renumbered_by_update`). `# noqa: C901`, or one
  naming `C90`, `C9` or `C`, and ruff ignores naming those or `ALL` fail the step, and the
  measurement ignores both anyway: it runs ruff with `--isolated --ignore-noqa`
  (`::test_a_noqa_naming_c901_is_refused_and_does_not_hide_the_function`). Raising the list by hand
  fails too: the baseline may not gain an entry or a higher score against the merge base with
  `origin/main`, or, on a push to `main`, against the `main` that push replaced, except a rename of a
  function that is gone or a renumbering (`::test_a_baseline_raised_by_hand_fails_against_the_merge_base`,
  `::test_a_push_to_main_compares_with_the_commit_it_replaced`). Scores are those of the ruff
  `uv.lock` pins; a change that upgrades ruff runs `--init` and changes nothing else, and the step
  lists what the re-measurement changed in the job summary. A function is named
  `<path>::<qualname>` with `/` on every OS (`::test_a_windows_path_becomes_the_same_posix_identity`,
  which reads a Windows path with `PureWindowsPath` on macOS; the first CI run on a Windows leg is
  the first measurement there). RELEASING.md writes radon's trend value into each release's notes
  in two lines: first the trend value, each method once (3,320 on `026bd15`), as the owner decided
  on 2026-11-09, then for comparison the owner's 2026-09-19 count, which lists each method twice
  (4,774 there) (`::test_the_trend_value_counts_each_method_once_and_the_old_count_follows`).

- **Contributors: CI now fails when a package imports one above it (#292,
  ADR-0015).** The packages stack as `aelix-ai` <- `aelix-agent-core` <-
  `aelix-coding-agent` <- `aelix-server` and `aelix`, and a package may import
  only itself and the workspace packages its `pyproject.toml` declares. Nothing
  checked that until now, and it did not hold: the kernel imports
  `aelix_coding_agent` in 13 places (10 inside `AgentHarness` methods, 3 under
  `TYPE_CHECKING`), so `AgentHarness` cannot be built without the coding-agent
  package, and a new import like those passed ruff, the type gate and the
  structural tests.
  `tests/test_import_direction_292.py` runs `scripts/check_import_direction.py`
  on every leg. The check reads every import in each package's source with
  `ast`, including those inside functions and under typing's `TYPE_CHECKING`
  flag (a `TYPE_CHECKING` the file binds any other way counts as code that
  runs), and calls to `import_module`, `find_spec`, `resolve_name` and
  `__import__` - also through a name the file binds to one with a
  `from ... import ... as` alias or an assignment - whose module is a string
  literal, a relative name resolved against a literal package. It fails on one
  the package does not declare and names the file, the line, the statement and
  the fix. The script's docstring lists the forms known not to be seen (a
  module name built at run time, `getattr` on `importlib`, an importer bound by
  tuple unpacking, `__import__` with a `level`, `importlib.resources.files` and
  `pkgutil.get_data`, `exec`, and the like). The existing 13 are listed by
  file, kind, module and name (not by line), with a count, and the tree must
  match the list exactly: a new import fails until it is listed, and a listed
  import that is gone fails until its entry is removed. The gate cannot stop an edit to the list itself; it makes
  one visible in review, and ADR-0015 allows an entry to be added only to
  follow a listed import that moved to another file or under `TYPE_CHECKING`.
  `pyproject.toml` declaring an upward dependency fails too. Making
  `AgentHarness` work without `aelix-coding-agent` is a follow-up. Users see no
  change.

- **Python 3.14 is supported (#278, ADR-0265).** `aelix-ai` now requires
  `openai>=2.7.2,<3` (was `>=1.66,<2.0`). Python 3.14 made `typing.Union[...]`
  slotted, and every openai before 2.7.2 assigns `__discriminator__` onto it
  whenever a streamed event fails its validation, so on 3.14 a real turn died
  with `'typing.Union' object has no attribute '__discriminator__'` (#262) while
  a one-line prompt still worked. Measured on 3.14.5 with a tool round trip
  against a local OpenAI-compatible server: the old pin exits 1 when the
  server's Responses events omit `sequence_number` and `logprobs`, as many
  compatible servers do, and exits 0 when they carry them; the new one exits 0
  either way, and on chat completions. CI's test matrix runs 3.14 on Ubuntu
  and Windows, and the packages list the 3.13 and 3.14 classifiers. The ceiling
  is `<3`: openai 3.0 replaced httpx with HTTPX2 and stopped installing
  `certifi`, which aelix's TLS handling is written against. What aelix sends
  and emits is what it was on openai 1.109.1, with two exceptions below:
  `tests/providers/test_openai_sdk_wire_278.py` holds every CI leg to 29
  scenarios recorded on 1.109.1 through the adapters' own client (text, tool
  calls, reasoning, prompt caching, HTTP 400 and 429, a refused connection,
  keyless calls, and the variables below exported). Three changes in openai
  2.x are undone. openai 2.34 refuses an empty key, so a
  keyless openai-completions call builds its client with a placeholder that
  never reaches the wire (the request's own `Authorization` replaces it, and
  without one the SDK's is omitted; an `Authorization` a payload hook sets in
  `extra_headers`, in any letter case, replaces either, so one line goes
  out). openai 2.34 also reads `OPENAI_CUSTOM_HEADERS`, whose lines replaced
  any openai-compatible provider's key with an exported `Authorization`, and
  `OPENAI_ADMIN_KEY`; aelix's client keeps neither, for every provider, as
  openai 1.x read neither, and leaves `os.environ` as it was; the shipped `examples/selfhosted` extension and the
  extension-authoring guide's snippet now build their client with it too
  (`create_async_client` takes an `http_client` for their private CA). And
  openai 2.52 waits up to 120 s for a `Retry-After` on its own
  retries and stops retrying above that (measured: a `Retry-After: 61` made
  `aelix -p` take 504 s instead of 20 s); aelix's client waits for one only up to
  the request's `max_retry_delay_ms` (pi's `maxRetryDelayMs`, 60 s when unset,
  which is 1.x's rule) and otherwise backs off and retries as 1.x did; a
  `Retry-After` of zero or less, a date in the past or `inf` is not a wait to
  honour, as on 1.x. The exceptions: a keyless openai-completions request where
  two different spellings of `Authorization` meet (`model.headers` against
  `options.headers`, or a payload hook's `extra_headers` against the
  request's own) sends one line, the later one - the `options.headers` value
  over the model's, the hook's over both - where 1.x sent both, and sends none
  when the hook's value is `openai.Omit()` under a spelling the request's own
  header does not use, where 1.x sent the request's own line; and a
  `max_retry_delay_ms` that an extension or embedder sets now moves that 60 s
  limit (1.x ignored it). Nothing in the CLI sets it until
  `retry.provider.maxRetryDelayMs` is read (#470), so there it is the default.

- **Configured authentication is checked before recording a prompt (#416).**
  TUI, RPC, print and json check after input hooks, accepting request-supported
  model/provider/registration headers, Anthropic tokens/custom headers and Vertex
  key/ADC configuration. Header-only sessions restore. Credential resolution,
  OAuth retry and ambient ADC discovery remain at request time.

- **System prompt files load automatically (#287).** `SYSTEM.md` replaces the
  generated base and `APPEND_SYSTEM.md` adds instructions, from a trusted
  project's `.aelix/` directory or the global agent directory. CLI flags retain
  precedence, session rebuilds re-read edits, and the startup banner shows
  loaded paths. See the getting-started guide for profile composition and trust.

- **A delegated agent's session is now recorded.** Every delegation — the
  `agent` tool (single, parallel or chain) and `/agents run` — now runs its
  child with a session file of its own, created beside the parent session in a
  directory named after it (`<parent>.jsonl` → `<parent>/sub-<id>.jsonl`), so
  the child's whole transcript outlives the run. Until now it existed nowhere
  once the delegation ended. The parent session keeps a receipt for each child:
  the profile, the model that actually ran, the child's file, how it ended (ok,
  error, timeout, aborted or cancelled) and what it spent. A delegation you
  cancel with Ctrl+C is recorded too, with the spend the child had reported by
  then — marked as a floor, because a request still in flight at the cancel may
  have been billed without ever reporting back. `--continue`, `/resume` and the
  session pickers never offer a child
  file. A parent without a session file (`--no-session`), or whose file is not
  inside a sessions directory's per-project folder (one you opened with
  `--session /some/where/file.jsonl`, say), still runs its children without
  one, and so does any child whose file could not be created (a disk error, a
  path too long). **Nothing deletes these files:** like sessions themselves
  they stay until you remove them — one per delegation, up to 12 per prompt
  through the `agent` tool and one per `/agents run` — and deleting a parent
  session by hand leaves its directory of children behind. (#199)
- **`aelix --export <child file>` is how you read a delegated agent's
  session**, as an HTML page, without running anything. Opening one with
  `--session` (or `--fork`) now prints a one-line warning instead of looking
  like a resume: the file does not carry what bounded the child — its
  permission clamp, its narrowed tools, `--no-agents` — so it would run as an
  ordinary session at your own posture. A viewer inside the TUI is #296. (#199)
- **`max` is a thinking level, above `xhigh` (#433, ADR-0266)**, as in pi
  since `fbdd46389`: `--thinking max`, `defaultThinkingLevel: "max"`, an agent
  profile's `thinking: max`, `/thinking` and a `models.json` `thinkingLevelMap`
  key; an `enabledModels` entry written `<id>:max` now scopes to that model
  (aelix reads the suffix only to strip it; before, the entry matched nothing
  and the scope widened to every model). A model offers it only where its
  catalog entry names it, like `xhigh`; elsewhere it runs at the model's top
  level.
  Before, `--thinking max` was dropped with a warning and a
  `defaultThinkingLevel: "max"` ran with thinking **off** (measured on
  `7faf4b9a` through a local recorder: `thinking: {"type": "disabled"}` on
  `anthropic/claude-opus-4-6`, `claude-opus-4-7` and `claude-sonnet-4-5`, and
  on `openrouter/deepseek/deepseek-v4-pro`), and `/thinking max` printed
  `thinking → max (off)`. It sends the model's own `max`: Claude's adaptive
  effort, OpenAI's on the `gpt-5.6` and `gpt-6` rows, DeepSeek V4's off
  OpenRouter, and GLM 5.2's on Fireworks and opencode-go - Z.AI's own GLM 5.2
  rows send only `enable_thinking`, so there `max` thinks as `high` does. On a
  Claude row that thinks with a token budget (only a `models.json` map can
  offer `max` there) it sends `xhigh`'s 32768 budget.

### Changed

- **The README's Known limitations lists the issues still open in 0.1.0
  (#385).** Both READMEs add 35 open issues beside the six standing limits,
  grouped by who meets them (everyday use, scripts and RPC hosts, extension
  authors, Windows), and each line says when it applies. The `[0.1.0]` section
  of this file opens with the same issues, so the Release page carries them
  whatever the cut below (#385's "Known limitations" exit condition). The
  README's spend-ceiling line now says that #14, an iteration cap and
  duplicate-call detection, was closed with the decision to build them as an
  extension if they are needed. #265 and #267 are listed, as their 2026-10-06
  comments decided ("고치는 대신 CHANGELOG의 Known limitations(#385)에
  적는다"). The divergences from pi that ADR-0250 §7, ADR-0251 §4 and ADR-0252
  record, which #385 also names, are not listed; those ADRs state them.
- **Parent steering can end a background-agent wait early (#913, ADR-0320).**
  When the user steers a parent that is waiting in `agent(action="wait")`, the
  wait can return successfully before the child finishes and the parent can
  send its next model request as soon as the tool batch finishes. The wait
  says “Wait ended early because input is pending.” The child keeps running
  and delivers its usual completion notice. Explicit follow-up input still
  waits for the parent task to finish.

- **The ADR index has an entry for every ADR (#845).** `docs/decisions/README.md` had no entry
  for 100 of its 300 ADR files (most of 0094 to 0216, ADR-0157 among them). Each now has a table
  row with the title from its first heading, its `Status:` line as written (with a `Date:` added
  when that line has no acceptance date, and the first sentence of any `Superseded by`,
  `Amended`, `Extended by`, dated note or `Follow-up` line in its header), a link to the file, and
  a one-line decision in the ADR's own words, taken from its Decision section where it has one.
  Twenty-three of these rows also name a later amendment, extension, narrowing or partial
  supersession that the later ADR's header or a dated note in the file records (ADR-0253's
  amendment of ADR-0157 among them).
  `tests/docs/test_adr_index_845.py` fails when an ADR file has no entry of its own under
  `## Index` that links its file (a table row whose first cell names the ADR, or a list item that
  starts with its number, outside a fenced code block), or when the index links an ADR file that
  is gone.
- **A delegation you stop with Esc reports what its agents did as the `agent` call's own result,
  which a session you reopen and an RPC host have, and aelix-acp shows as the call's last update
  (#800, ADR-0307 D1–D2).** Before,
  the call's result was only "Cancelled: the user stopped the turn while this tool ran, so it may
  have partly run." and the report waited in memory for your next prompt: a reopened session, an
  RPC `get_messages` and aelix-acp's tool call never had it, and Esc followed by `/new` put the
  report in the TUI's input box. Now the report is the call's error result, written to the session
  file (`tests/rpc/test_cancelled_delegation_reopen_800.py`: a real `--mode rpc` parent and child,
  `get_messages` before and after a relaunch with `--session`; aelix-acp `16d6555b` unchanged sends
  it as the call's last `tool_call_update` and replays it on `session/load`, measured live), and
  nothing comes back as input after a swap
  (`tests/runtime/test_swap_settles_first_800.py::test_esc_then_new_gives_no_report_back_as_input`).
  When that result is not written — a `tool_result` hook that raises (one Esc is enough), a second
  Esc while it is being written, or a write to the session file that fails before its bytes — the
  report reaches the model as a user message with your next prompt, in that process, as before (K1),
  and aelix says so in one line on stderr when it runs without the TUI (in the TUI it is logged at
  DEBUG and not drawn over the screen, fix round 2's pty capture, except after a swap whose teardown
  outlives its 10 s bound, K4); so does a harness with
  no session (an embedder's; the CLI's `--no-session` has an in-memory one), and so, once, does a
  session whose leaf an extension moved off that result before the next prompt (`navigate_tree`;
  `test_a_copy_after_the_leaf_moved_off_the_carrier_is_placed_once`). After one Esc, a hook that
  rewrote the call's result is
  not followed by a raw copy of it, and a hook that rewrites that user message does not bring it back
  with every prompt (`tests/agents_ext/test_cancelled_report_owed_800.py`). aelix-acp replays the
  report on `session/load` from its own record only (K6).
  `aelix_agent_core.loop.CUT_TEXT` is the cut sentence's public name.
- **A new session, a session switch or a quit during a turn stops that turn first, waiting up to
  10 s, as pi does (#800, ADR-0307 D3).** The turn's tool results — a cancelled delegation's report
  among them — are written to the session it ran in, the old harness asks its model nothing more,
  and no prompt or notice turn starts on it while it is being replaced; then `session_shutdown`
  runs as before. The 10 s is the runtime's step (a session change, an RPC host closing aelix's
  input); the TUI's `/quit`
  during an answer stops the answer itself, as Esc does, and closes once it has ended. Before,
  `session_shutdown` came first, the stopped delegation returned an
  ordinary result and the old harness asked its model again before it was torn down
  (`tests/runtime/test_swap_settles_first_800.py`). `switch_session` to the file you are on, and
  `import_from_jsonl` of it, keep what the turn wrote on the branch — on the copy this process may
  write only: a file another terminal holds stays read only, or forked, as you answered. A
  `session_shutdown` handler's `send_message(trigger_turn=True)` there is queued, as before, and
  starts no turn: a session change hands it back, and a quit leaves it unsent, as before. A swap or
  quit interrupted before the old session is torn down leaves it taking prompts once its turn has
  stopped; an `abort` handler that swallows that stop keeps it refusing them until then
  (`test_an_abort_hook_that_swallows_the_cancel_keeps_the_seal_until_the_settle_ends`); a hold that
  saved the gate meanwhile and restores it after that end puts back the gate the seal replaced
  (#849). A swap an extension vetoes aborts nothing; `/reload` still waits for the turn to end. A
  fork or clone taken during a turn settles it before the copy (#854), and a prompt still inside a
  `before_agent_start` handler holds a swap as before (K4).

- **`SLICE-STATUS.md` records the win32 stdin pump under every delegated child's command inbox
  (#829).** Since #123 the RPC thread pump (W4) also reads a child's inbox on Windows, and the
  real-child inbox tests are POSIX only; both are now written there, with their sources.
- **control-v1 version 1 only grows (#623, ADR-0302).** The `aelix_control` methods, the
  `aelix_subagent` and `extension_ui` events and the session-lock text `already open in another
  terminal` are version 1 from this change. An addition (a method, an optional param, a field,
  an event type) stays version 1; a removal, a rename, a new meaning or a newly refused input
  needs `version: 2`, agreed with aelix-acp first. `docs/contracts/control-v1.md` lists what
  aelix-acp reads (derived from its source, confirmation pending). The original
  #623 run covered two event families and 27 real-child replay cases. It recorded
  428 passes on macOS with Python 3.12. The fixtures at `9227275b` have
  four event families (`aelix_subagent`, `extension_ui`, `aelix_child`,
  `aelix_notice`) and 34 cases marked `replay: true`. The executable replay
  roster is derived in `tests/rpc/control_v1/test_real_child.py`. A floor that CI keeps from shrinking against the merge base holds them: a `since: "v1"`
  case is frozen as written (any edit fails R1 to R3 unless withdrawn), and a later method or
  open-enum value leaves the v1 digest alone (`tests/rpc/control_v1/test_ratchet_rules.py`).
  aelix-acp's native suite passes against the change (134 tests, 1 Windows-only skip).
- **A bare `/mcp` opens the on/off panel, and `/mcp list` is the status table (#624, ADR-0305,
  ADR-0155).** Anything else after `/mcp` says `Usage: /mcp [list]`
  (`tests/tui/test_mcp_panel_624.py`).
- **An `mcp.json` warning about an invalid `enabled` names its type, not its value (#624,
  ADR-0282).** It reads `… "enabled" must be true or false, not a string; not started` instead of
  quoting what was there, which may be a pasted secret. A file that cannot be parsed is
  `<path>: not valid JSON (<the error's class>)`, and a JSON syntax error says
  `<path>: not valid JSON at line N column M (JSONDecodeError)`: two numbers, nothing from the
  file. Measured at launch, in `aelix status` and in its `--json`
  (`tests/cli/test_mcp_loader_624.py`).
- **The dim `✓ done · 4.2s · 14:05` line a turn leaves sits one blank row under the answer
  (#732, ADR-0153).** Flush under the answer's last line it read as one more line of the
  answer. One empty row now separates them, for `done`, for `stopped` under Esc's
  `✖ Operation aborted` line and for a failure's time under its red `✖` line alike - and
  one, not two, under the prompt's echo when the answer was empty.
- **On Python 3.13, a corporate proxy's certificate that only RFC 5280 strict checking rejects
  is no longer an error on every launch: aelix sends the request again and says so in one dim
  line (#703, ADR-0294).** When such a certificate (one this machine trusts, missing e.g. an
  Authority Key Identifier) failed the first request, aelix measured it and relaxed strict for
  the session, but the user saw the failure first: in red with a four-line note in the TUI, a
  retry countdown, and for OpenAI Codex an exit 1 in `-p`; the relaxation is not saved, so
  every launch did it again. Now the adapter sends that request again at once, on a new
  client, and the answer is all the turn sees - no error, no retry, no failed answer in the
  session, in the TUI, `-p`, `--mode json`, rpc and a compaction's summary alike. One line
  says what was done, once per run:
  `TLS strict relaxed: <host> (Missing Authority Key Identifier) · aelix docs tls` - dim in
  the TUI under the banner, on stderr in `-p`, `--mode json` and `--mode rpc`, also when an
  extension's startup made the request; it fits on one 120-column line for the usual hosts,
  and `aelix docs tls` opens the TLS guide. An
  expired OAuth login is renewed the same way: the renewal used to end every launch in "OAuth
  refresh failed ... Run /login". Behind an explicit `HTTPS_PROXY` that intercepts TLS, aelix
  now checks the certificate through that proxy, as the request goes, so the relaxation is
  made there too instead of the strict advice on every run (an `http://` proxy, with the
  password its URL carries). A request the provider already answered is not sent again
  because an `after_provider_response` hook's own request failed on such a certificate (it
  was, a second POST). Measured
  in docker on Python 3.13.15: the TUI's answer came after 2.3 s instead of 4.5 s, the Codex
  prompt is answered (it was not). A certificate strict did not reject - an untrusted root, a
  wrong host, an expired one - keeps today's error and advice, byte for byte, and is sent once.
  `/login` does not send its request again, so its failure keeps `Run /login again` and drops
  the note the line already says. The relaxation is still measured each run and never saved.
- **A message you cancel with Esc before the model answers leaves the context and
  comes back to the input box (#654, ADR-0286).** It used to stay: the next request,
  and every one after it, carried what you had just cancelled, reopening the session
  included, and the input box was empty. Now Esc or Ctrl+C takes every input that
  prompt sent since its last answer out of the context and the session's path, and puts
  your text back in the input box as you typed it (a `/skill:` or template line
  unexpanded, a large paste as `[Pasted text #N +M lines]`, which submits byte for byte),
  ahead of anything you were typing. Lines you queued during the turn come back behind
  it; `Esc` used to lose them. The abort line says `Your message is back in the input;
  the model will not see it.` A second Ctrl+C within two seconds leaves that text alone.
  - What already ran stays. Once a tool has run, its call and result, and the message
    that led to them, stay in context; so does an answer you stopped the turn after.
    Only a steer or follow-up sent after them is taken back.
  - An earlier prompt that ended in an error you saw, or that a plain abort kept, stays.
  - Esc in the retry countdown does the same, queued lines included, and the failed
    answer goes with it.
  - RPC `abort` does the same and emits a new `input_withdrawn` event (`messages`,
    `prompt_withdrawn`), which an extension can also hook: a host has to give the text
    back to its user itself. `messages` also names the queued steer and follow-up lines
    the abort cleared, on an idle harness too. `abort_retry` still only stops retrying.
  - A SIGTERM, quitting, a plain `harness.abort()` and a stopped delegated agent keep
    the input, as an outer task cancel does.
  - After a compaction inside the same prompt has committed nothing is taken back; an Esc
    while its summary is still being written stops it before it commits. The text also
    stays in the session file on the branch left behind, so the `/resume` list's preview
    and `last:` line can still show it and RPC `get_fork_messages` lists it. Forking there
    gives you the text back and leaves it out of the context. `/clone` and RPC `clone`
    refuse a session with nothing left on its path.
- **`--no-tools`, `--no-builtin-tools` and `--tools` hold for the whole run
  (#510, ADR-0283).** `/reload` under `--no-tools` turned the extension tools
  back on, `/reload` under `--tools` added every extension tool, and an
  extension could switch on any tool the flags left off. None of them can now;
  an extension can still turn tools off. An agent profile's `tools:` and
  `builtin_tools: false` hold the same way until `/agents use --none`.

- **When two skills share a name, `--skill` beats the project, which beats your
  global skills, which beat the bundled ones (#511, ADR-0279 D9).** Before, all
  of them loaded with no warning, and `/skill:<name>` expanded the bundled copy
  over your own because the bundled directory was scanned first. The losers are
  now listed in `/skill` as locked "shadowed" rows naming the winner.
- **`/reload` rescans the skill and prompt-template directories (#511).** An
  edited `SKILL.md` or a new skill directory used to need a restart, although
  the code's own comment said `/reload` was enough.
- **Every delegation now shows what its agents are doing, in one panel above
  the input (#132, ADR-0278).** A single delegation used to show nothing you
  could see: its status-line segment sat after the yolo disclosure row and was
  cut off at 80 and 120 columns. A batch had a 78-column panel whose rows ended
  in `running · b…`, numbers that stood still while a child waited, and nothing
  left on screen after `Esc`.
  - Every call of the model's `agent` tool — one agent, a batch, a chain or a
    resume — draws the panel. One agent is five rows: its state, model, idle
    time, elapsed time and tokens; its last three tool calls, each marked done
    (`✓`), failed (`✗`), cut off (`■`) or running (`▶`), with `bash` shown as
    `$ <command>`; and its last reply. Two to four agents are a header with
    the counts and two rows each: the task, then the calls and what it is doing
    now. Five or more — or a terminal too short for two rows each — are one row
    each. A chain says `chain of N`, shows `{previous}` as `‹previous›`, and a
    step not yet reached says which step it waits for.
  - The panel is as wide as the transcript (up to 120 columns), keeps its
    height for the whole call, and is redrawn at most four times a second and
    once a second while an agent is working, so its clock moves while a command
    is silent. `idle Ns` appears after five quiet seconds. On a narrow terminal
    a header keeps the elapsed time to the last and, beside it, whatever fits
    of the profile, the model, the tokens, the idle time and the cost, in that
    order — a long model id that does not fit no longer takes the tokens with
    it — and in the first ten minutes nothing on it comes and goes as the
    clock ticks or an agent goes quiet; a batch's counts are never dropped. A
    task label that fits beside its numbers is shown whole, and in the first
    ten minutes the clock alone cuts it at most once — except on a narrow
    terminal, where telling the tasks apart comes first. A label can still
    be cut again when an agent's first token count appears, a token count
    falls, the agents come to agree on a model, or the tokens pass 100k. A
    call that is still running keeps its row however many calls finish after
    it — with up to 252 calls running at once — and when agents disagree on
    the model each row names its own, in the one-row layout too.
  - Rows are measured the way the terminal draws them — emoji such as flags,
    skin tones and joined families included — so a row is cut with `…`
    instead of running off the right edge. A panel of eight very long tasks
    full of emoji takes a few milliseconds to draw; it took 0.4 s, every
    second.
  - `/agents run`'s status row and the `agent` tool's progress card share the
    panel's cleaning: a lone UTF-16 surrogate in a name now prints as `�`,
    and a name full of emoji that is cut for width is cut a little shorter,
    so it is never wider than its limit as either rich or prompt_toolkit
    measures it. Every other name prints as before.
  - Agents started by the model no longer add status-line rows (one per agent,
    or one for the batch); the panel header says what they said. The yolo
    disclosure row is unchanged, and `/agents run` keeps its own row.
  - `Esc` leaves the panel's last frame up until your next prompt: each agent
    marked stopped, the call it was cut off in, the files it changed, and a
    reminder that you can ask the model to continue it — or, when the agent
    has no session to resume (a `--no-session` parent), that it cannot be
    resumed. On a narrow terminal those phrases are left out whole rather
    than cut mid-word. The frame refits within a second when you resize the
    terminal.
  - `SubagentProgress` gains `activity` (the agent's last four tool calls and
    what became of each, `SubagentToolActivity`) and `last_text` (its last
    reply on one line). Both are defaulted, so the contract version stays 1;
    the RPC `aelix_subagent` event's fields are unchanged and do not carry
    them.
  - RPC: a client that enabled UI requests (`ui/enable`) and runs a command
    that waits on a model delegation — the only way one runs inside an RPC
    command — now receives `setWidget` requests with the panel's rows (ANSI
    colour codes included, at most four a second and about one a second
    while an agent is quiet, then a clearing `null`) instead of one
    `setStatus` row per agent. Those panel-widget updates are for the command
    path. Since #612, an ordinary RPC `prompt` can emit `childApproval` requests
    when the host opts in. `/agents run` keeps its `setStatus` rows.

- **A delegated agent is no longer cut off by a time limit (#604, ADR-0276).**
  A child that was still working used to be killed at its deadline: the
  `agent` tool's `timeout_ms` (1 000 – 1 800 000 ms), the profile key of the
  same name, a 10-minute default, and a 30-minute cap on one parallel or chain
  call. All four are gone, and a delegation runs until it finishes or you stop
  it — `Esc` or `Ctrl+C` in a turn, the session's `stop`, quitting, or a signal.
  - A call that still sends `timeout_ms` runs; the value is ignored.
  - A profile with `timeout_ms` still loads — `timeout_ms: -5` used to drop
    the whole profile — and says once in `/agents list` that the key is
    ignored; the first delegation to it logs the same. RPC `agents/show` keeps
    the key.
  - `/agents run` can now be stopped with `Esc` or `Ctrl+C`: before, neither
    key reached it, and a stalled child held the TUI. It prints
    `Delegation to '<profile>' stopped — the agent was ended before it
    finished.`, or `… stopped before the agent started.` when no agent had
    started yet. A line typed while it runs is queued as your next input. An
    extension's own command that delegates cannot be stopped this way yet.
  - `SIGTERM` / `SIGHUP` to the TUI now aborts a running turn (or stops a
    running `/agents run`) before it exits, instead of waiting for the
    delegation inside it to end.
  - A child that closes its output and then does not exit is stopped after
    30 s. If it had finished its answer the result stays a success with a
    `Note:` saying so; otherwise it is an error that says the child would not
    exit. `SubagentResult` gains the defaulted field `note` for this.
  - The RPC delegation channel waits for a command's answer for up to 180 s
    and for the turn without a limit (`RpcClient.prompt_and_wait` gains
    `unbounded=True`; its default is unchanged).
  - `SubagentRuntime.spawn` still accepts `timeout_ms` and ignores it.
  - On Python 3.14, stopping a delegation no longer prints `Unhandled
    exception in event loop … Press ENTER to continue...` in the TUI and eats
    the next line you type. 3.14's `asyncio.shield` reports a shielded future
    that ends with an exception after its waiter gave up, and the delegation's
    output readers were waited on through one and then cancelled; they are now
    waited on with `asyncio.wait`, which does neither.

- **A delegated agent that is stopped or fails tells the parent what it had
  done (#604, ADR-0276).** It used to come back as whatever its stderr said —
  for an agent you stopped, `Request aborted` — with its partial answer, its
  tool calls, the files it wrote and its session nowhere in what the parent
  model read, so the model tended to delegate the same task again from
  scratch. Now a started agent that did not finish comes back as:
  - the reason first (`stopped by the session …`, `the turn was cancelled`,
    the agent's own abort, or the first line of its error — of a Python
    traceback or exception group, its exception line);
  - its partial answer — only text the agent wrote; stderr is never shown as
    its partial result;
  - the error it left: its LAST message's error (a rate limit it recovered
    from earlier is no longer reported as the reason), else its stderr, else
    the exit status (`killed by signal SIGKILL`), capped at 4 KiB, and left
    out when it is one line that is the reason. When aelix's own side of the
    delegation failed, its error comes first and the agent's stderr follows
    it;
  - its tool calls, the files it changed or was writing when it stopped
    (shown relative to your directory; files changed through `bash` or other
    tools cannot be listed, and the result says so), and its session id —
    never the session's path.
  - Text the agent wrote reaches these results without terminal control
    characters, escape sequences (removed whole) or invisible formatting
    characters; an emoji joined with a zero-width joiner shows as its parts.
  - A member of a parallel or chain call gets the same, inside its share of
    the call's 64 KiB budget.
  - Pressing `Esc` while a delegation runs used to leave the model with
    "No result provided". What the agents had done — including a parallel
    member that was still shutting down — is now added ahead of your next
    message, as a system report that marks the agents' own text as data, not
    instructions; a forged report header or closing tag in the agents' text
    is neutralised in any case or spacing. A member that had already failed
    on an internal error is named as such, not as never started.
  - A failed delegation whose only output was stderr (no API key, say) now
    returns that stderr as its `error` and `reason`, with `(no output)` as its
    `summary`, in RPC `agents/run` too.
  - A successful delegation, and one that never started (refused, declined),
    reads exactly as before.
  - `SubagentResult` gains the defaulted fields `started`, `reason`,
    `session_id`, `session_path`, `changed_files`, `unconfirmed_files` and
    `files_overflow`; RPC `agents/run` returns them.

- **A release is installed and run on Linux, macOS and Windows before anything
  is published (#382, ADR-0269).** `release.yml` used to create the GitHub
  Release and start the PyPI upload straight after the build, and no job had
  installed what they shipped; the installers' CI jobs install only releases
  already published, and `install.sh` / `install.ps1` without `AELIX_VERSION`
  take the newest Release, betas included. Now a new `candidate-smoke` job
  installs the build's own wheels on all three OSes with the installers' own
  command (`uv tool install --find-links <wheels> --python <request>
  'aelix[tui]==<version>'`, where `<request>` is what the installers ask for
  that version: `>=3.11,<3.15` from 0.1.0 on), on the CPython uv downloads
  for a user who has no Python in that range (the newest inside it), and runs
  them: the checksums in the form `install.sh` reads, the interpreter, every
  installed file against the wheel it came from, `.dist-info` included (so a
  same-version PyPI file cannot pass for the candidate), every package and the
  TUI importing, `aelix --version`, and one `aelix -p` turn against a local stub
  with a fake key. The Release waits for it, and the PyPI upload waits for the
  Release, so its approval comes with a window in which RELEASING.md has the
  maintainer run the installers with `AELIX_VERSION=<tag>` first. If the smoke
  fails, nothing was published and the version is still free.
- **`--mode json` and `-p` report failures from the last prompt and its notice turns
  (#410, ADR-0268).** A JSON run whose provider kept answering `502` until the
  retries ran out, whose `/login` token refresh kept failing until the retries
  ran out, or whose last answer otherwise ended in an error or an abort exited
  0, so a script could not see the failure in `$?`; `-p` already exited 1.
  Both now judge the last user prompt and its background notice turns. A failure
  in that group yields exit 1 even if a later notice succeeds
  (`tests/cli/test_print_verdict_611.py`). The event stream
  on stdout is unchanged (measured equal, line for line, apart from ids and
  timestamps) and JSON mode still writes nothing to stderr for it: the failed
  answer's `turn_end` carries its `stop_reason` and `error_message`. Signal
  exit codes (143 for `SIGTERM`) are unchanged. pi's `--mode json` exits 0
  here; aelix diverges on purpose. One change in `-p` too: a session whose
  last answer failed in an earlier run, continued with no prompt or with a
  prompt an extension handles, now exits 0 and prints nothing, where it
  exited 1 and printed the old error (pi's `-p` still does; `--mode json`
  exited 0 for it before and still does). An answer cut off at the output
  token limit still prints and exits 0 in both modes. A delegated agent whose model failed now reports
  exit code 1 and ends as `error` in `/agents`, where it showed `done`. The
  getting-started guide has a new "Exit codes" section.
- **The 24 catalog rows that called their top tier `xhigh` now call it `max`
  - all but OpenRouter's DeepSeek V4 (#433, ADR-0266; the owner's decisions of
  2026-10-20 and 2026-10-21).** Claude Opus 4.6 on every provider (12 rows),
  DeepSeek V4 (8) and GLM 5.2 (4) mapped `xhigh` to the provider's `max`. 21
  of them now list `max` and no `xhigh`, as pi does, and send what they sent: a
  saved `xhigh` - a `defaultThinkingLevel`, a session's level, an agent
  profile's `thinking:` - moves up to `max` and sends `max`. The picker and the
  🧠 statusline say `max` where they said `xhigh (max)`; `--thinking xhigh` and
  `/thinking xhigh` there still show `xhigh (max)`. **OpenRouter's 3 DeepSeek
  V4 rows follow pi instead: a saved `xhigh` there now sends
  `reasoning_effort: "xhigh"`, where it sent `"max"`, and they offer no `max`**
  (OpenRouter answered DeepSeek's `max` with a 400, pi #4801). pi's other `max`
  rules apply to the rows aelix ships too (132 rows in all): Claude Opus 4.7
  and later, Sonnet 5 and Fable 5 offer both `xhigh` and `max` (rows that
  offered neither now send `xhigh` for `xhigh` instead of `high`), Sonnet 4.6
  offers `max` (so a saved `xhigh` there now runs at `max`, not `high`), the
  Fable mirrors no longer offer `off`, the `gpt-5.6`/`gpt-6` rows that offered
  `xhigh` offer `max`, and the 15 DeepSeek V4 rows that had no map get pi's
  (`minimal`, `low` and `medium` now run at `high` - `minimal` and `low` at
  `low` on the 4 Flash rows - and `xhigh` at `max`, or at `xhigh` on
  OpenRouter; nvidia's 4 send no effort at any level). A TUI session
  started at `defaultThinkingLevel: "xhigh"` records `xhigh` wherever that
  runs at `max`, and cycling the level (`/settings`, RPC
  `cycle_thinking_level`) from an `xhigh` the row does not list steps as the
  level it runs at - to `off`, where it went to `minimal`. The row list is in
  ADR-0266.

- **Keyless OpenAI clients that extensions and embedders build need a
  placeholder key (#278, ADR-0265) - a migration.** On openai 2.34 and later,
  which `openai>=2.7.2,<3` resolves to today, `AsyncOpenAI(api_key="")` (the
  extension-authoring guide's snippet before this change) and aelix's
  `create_async_client(api_key=None)` or `api_key=""` raise
  `openai.OpenAIError: Missing credentials ...` when the client is built; with
  `OPENAI_ADMIN_KEY` exported the client builds and every request fails before
  it is sent (`Could not resolve authentication method`). On openai 1.x both
  sent the request with no `Authorization`. Write
  `create_async_client(api_key=opts.api_key or "unused", ...)` instead: the
  endpoint then sees `Authorization: Bearer unused`. To send no
  `Authorization`, as before, add `"Authorization": openai.Omit()` to the
  request's `extra_headers` when there is no key - in an adapter that delegates
  to `stream_openai_completions` with its own client, from its `on_payload`
  hook. Both lines of that advice measured the same on openai 1.109.1, 2.7.2,
  2.33.0, 2.34.0 and 2.54.0. aelix's own adapters need nothing: a keyless openai-completions call settles
  this itself (above).

- **The installers choose the interpreter range from the release they install
  (#278, ADR-0265).** `install.sh` and `install.ps1` now default
  `AELIX_PYTHON` to `>=3.11,<3.15` for `v0.1.0` and later and keep
  `>=3.11,<3.14` for `v0.1.0-beta.2` and earlier, which pin `openai<2.0`; a
  version they cannot parse gets the older range. A default that simply widened
  would have put an `AELIX_VERSION=v0.1.0-beta.2` install on 3.14 and the crash
  above. The log names the request it chose. Both e2e jobs gained a pass that
  pins `v0.1.0-beta.2` with 3.14 on the runner and requires the environment to
  land below 3.14, and their post-conditions derive the range they expect from
  the release they resolved. Until `v0.1.0` is published, keep
  upgrading through the install line rather than `uv tool install aelix@latest`.

- **rpc `set_auto_retry` now persists, and `settings.json` wins over the
  in-memory toggle (#408) - a behaviour change for embedders.** As in pi,
  `set_auto_retry` (and `AgentHarness.set_auto_retry_enabled` on any harness
  with a settings manager, which is every harness the CLI builds) writes
  `retry.enabled` into the global `settings.json`: `set_auto_retry false` sent
  for one rpc session now also turns the retry off for every later TUI, `-p`
  and rpc run under that account, until something sets it back. And when the
  settings carry a boolean `retry.enabled`, it decides - an embedder that sets
  `AgentState.auto_retry_enabled` directly is overridden; `get_state`'s
  `autoRetryEnabled` reports the value in force. The `aelix-server` WebSocket
  harness has no settings manager and keeps the in-memory toggle.

- **Root commands accept a leading `--offline` without becoming agent prompts
  (#289).** `aelix --offline extension …`, `docs`, and `status` dispatch their
  commands. Other launch options before a command fail with exit 2; option
  values, immediate `-p` messages, and already started prompts retain their
  meaning. Bare `--` now explicitly ends agent options. `status`/`docs` still
  reject a trailing offline flag.

- **Windows: a `git+file:` extension source needs uv 0.11.27 or newer, and the
  private-catalog guide now says so (#393).** When aelix installs with uv (after
  `install.sh` / `install.ps1`, whose environment has no pip), uv before 0.11.27
  crashes on `git+file:///C:/…` and `name @ git+file:///C:/…` — `error: The
  channel closed unexpectedly`, exit 2 (astral-sh/uv#19887). aelix does not check
  your uv's version; `uv --version` shows it and `uv self update` upgrades the
  uv the installers bootstrap. CI and the release build now run uv 0.12.23
  (was 0.11.14), with each runner's archive checksum pinned, so the Windows test
  leg installs such a source for real.

- **Provider keys and provider extensions have guides of their own, so the two
  bundled guides nearest `read`'s cap have room for the edits coming (#490,
  ADR-0218).** The system prompt tells the model each bundled guide is small
  enough for `read` to return whole, and `read` cuts a file at 51200 bytes.
  Every guide still fit, but `extension-authoring.md` had 84 bytes left and
  `providers-and-models.md` 808, so one more paragraph in either would have
  failed the check that keeps that promise, and pending changes add 1396 bytes
  to the second. Where a key comes from (an environment variable, `--api-key`,
  `models.json`, `/login` and its token refresh), each provider's variable and
  what happens with no key are now `credentials.md`: `aelix docs credentials`,
  and `aelix docs auth`, `login`, `api-key` and `api-keys` open it. A provider
  from an extension (`register_provider`, its own `/login` method, launch and
  rebuilds, a custom wire adapter) is now `extension-providers.md`. The text
  moved as it was, and links into it point at its new place. Each trimmed guide
  keeps the first moved heading (`Providing an API key`, `Custom providers with
  their own /login method`) over a pointer to the new guide, and `aelix docs
  providers` now points there for the environment-variable table. Left:
  `providers-and-models.md` 11424 bytes, `extension-authoring.md` 13588. A new
  check fails when a link's `#section` names no heading of its guide; it found
  one in `tls-and-corporate-ca.md`, now fixed. The cap was not raised.

- **Compaction has a guide of its own, `compaction.md`, as in pi (ADR-0218).**
  The compaction fixes in this release (#469, #563, #565 and the others) put
  `providers-and-models.md` at 52018 bytes, over the 51200 at which `read` cuts
  a file, while the system prompt tells the model each bundled guide fits in one
  read. Its `Automatic compaction` section (when it runs, the `compaction`
  settings, what a failed one leaves) and `How much a request asks the model to
  write` are now `compaction.md`: `aelix docs compaction`. The text moved as it
  was; `providers-and-models.md` keeps the `Automatic compaction` heading over a
  pointer to it. Left: `providers-and-models.md` 7074 bytes. The cap was not
  raised.

- **Packaging: the `aelix` sdist no longer carries the demo recording, and the
  README's demo image now shows on PyPI (#387).** `docs/assets/demo.gif`
  (2.3 MB, about 40% of the tarball) and the three files that produce it
  (`demo.tape`, `dedup_frames.py`, `make_demo_fixture.py`) are excluded from
  the root sdist, which drops from 5,974,799 B to 3,666,895 B; nothing that
  unpacks an sdist read them, and the brand assets under `docs/assets/brand/`
  still ship. `README.md` and `README.ko.md` load the GIF from
  `raw.githubusercontent.com` as the logo already did, so it looks the same on
  GitHub and now renders on the PyPI project page, where the relative path was
  broken. The files stay in the repository. The size gate had started failing
  on Windows checkouts, whose CRLF line endings add about 24 KB to the same
  tree, which put it just over its 6 MB cap; the cap is unchanged. The per-package sdists and all five
  wheels never carried `docs/assets/`.

- **Packaging: the `aelix` sdist no longer carries the design records under
  `docs/decisions/` (#816).** The sdist had reached its 6 MB size cap again
  through the growth of its code and its docs, and the 294 files under
  `docs/decisions/` (293 ADRs and their index) were 2,182,953 B of its
  5,942,894 B at `a1606f58` (macOS, LF); without them that tree builds 3,759,941 B. Nothing
  that installs or releases aelix unpacks an sdist, and the five wheels and the
  four package sdists `uv build --all-packages` makes are byte-identical with
  and without the change. The ADRs stay in the repository, and the guides
  already link them by absolute URL. The relative `docs/decisions/` links in
  `README.md`, `README.ko.md`, `SECURITY.md` and five files under `docs/`
  resolve on GitHub but not inside an unpacked sdist. The cap is unchanged.

- **A repository's `.aelix/settings.json` now asks for trust (#369,
  ADR-0252).** It is the project scope of your settings — it can choose the
  default model and provider your prompts go to — and it is now read only in a
  trusted directory, as pi does. A repository that carries one now shows the
  trust selector once when you run `aelix` there (the selector names the file),
  and in `-p`, `--mode json` and `--mode rpc` its settings are skipped until you
  pass `--approve` or save a decision (`aelix` interactively, or `/trust`);
  the stderr notice now lists "settings". Scripts and CI that relied on a
  checked-in project settings file under `-p` need `--approve`.
  `--list-models` follows `--approve`/`--no-approve`, a saved decision or your
  global `defaultProjectTrust` without asking, and prints the same stderr
  notice when it skipped the repository's `enabledModels`. Anything named
  `.aelix/settings.json` counts, not only a regular file (as in pi). A
  delegated agent in such a repository runs untrusted.
- **`/trust` says what it does.** It saves your answer for the next launch and
  now says "Restart aelix for this to take effect." — it used to say "Run
  /reload to apply it to project-local resources.", which was not true (the
  session's trust is decided once, at launch). For the same reason it no
  longer offers "this session only" answers. (#369)
- **The trust question breaks its lines between words, and `/trust` shows what
  is saved, as pi does (#380, ADR-0252 amendment 2026-10-21).** The question
  `aelix` asks at start-up broke its text wherever the terminal edge fell: at
  120 columns it read `… on your m` / `achine` and `… apply .` /
  `aelix/settings.json`. Its lines now break after a space, at the width of the
  terminal, also when you resize it; a path wider than the terminal is still
  cut where the row is full. The two other questions asked before the session
  opens (running a project agent profile, and a session already open in another
  terminal) wrap the same way. `/trust` showed the start-up question's first
  line, cut at the terminal edge, so its skills and settings clauses never
  appeared and it did not say what you had decided before. It now shows the
  project path, `Saved decision: trusted (<path>)` or `untrusted (<path>)` -
  `(inherited from <path>)` when the decision is a parent folder's - or
  `none`, and `Current session: trusted` or `untrusted`, then the options with
  `✓` on the one you saved, the cursor on it. The title rows (the path and the
  saved decision, which repeats it) are cut between words at the width
  `/trust` opens at; an option row wider than the terminal is cut at its edge,
  as in aelix's other pickers. The risk text stays on the start-up question
  only. And choosing `Trust parent folder` in `/trust` after a saved `Do not
  trust` for the folder now trusts the folder: it also removes the folder's
  own entry from `trust.json`, as pi does. Before, the folder's `false` stayed
  and outranked the parent, so `/trust` said "Project trusted (saved)" and the
  next launch was still untrusted.
- **`aelix extension source list/add/remove` read install sources from your
  global settings only.** A project `.aelix/settings.json` listing
  `extensionSources` or `suppressedDefaultCatalogs` used to be merged in, and
  `source add` then wrote the repository's entries into your global file. If
  you kept install sources in a project file on purpose, move them to your
  global `settings.json`. (#369)
- **A `models.json` `apiKey` now comes before the provider's environment
  variable, and a model chosen at launch gets the same `compat` and
  `modelOverrides` as in `/model` (#363, ADR-0251).** The key a request carries
  follows `ModelRegistry._request_api_key`: runtime override, stored credential,
  the composed provider key (extension-supplied or from `models.json`), then the
  provider's environment variable. Before #363
  the environment variable came first, so a gateway you re-pointed a built-in
  at (`providers.openai = {baseUrl: <gateway>, apiKey: …}`) received your
  exported `OPENAI_API_KEY` — or one a cloned repo's `.env` supplied — instead
  of the key you wrote for it. **This switches credentials silently:** if you
  have both an `apiKey` for a provider in `models.json` and its vendor key in
  your shell, and there is no runtime override, no stored `auth.json` entry for
  that provider (one that yields no key fails the request, as below) and no key
  an extension registers for it, requests
  now carry the `models.json` key, for every provider, not only a re-pointed one
  (`tests/model_registry/test_key_order_363.py`). An `apiKey` that names an
  environment variable (`"apiKey": "OPENAI_API_KEY"`) still reads that variable, a project `.env`
  value included; use a literal, a `!command` or a variable of your own to keep
  a `.env` key away from a gateway. A stored `/login` credential owns its
  provider, whatever it yields. Transient OAuth refresh failures can be retried
  without falling through to another source (#379, `test_refresh_retry_379.py`).
  A permanent refusal fails the request and directs the user to `/login`. An `auth.json` entry that gives no key — an empty
  `api_key`, a `!command` key that prints nothing, an OAuth login whose OAuth
  provider is not available, an entry of an unknown type — fails the same way,
  naming the entry, `/login` and the `auth.json` path; before, the request went
  out on the provider's environment variable (to your gateway, if you re-pointed
  the provider). A `!command` key that fails now names them too (it already
  sent nothing, but said only that the command failed). For
  extensions, `ModelRegistry.get_provider_auth_status` reports `--api-key` ahead
  of a stored credential, as the request uses it. The provider key in the
  ordering above includes a key registered by an extension (#365). A registration
  with only models, `headers` or `authHeader` preserves the `models.json` `apiKey`. A `models.json` provider entry
  may now carry only an `apiKey` (or only `authHeader`) — before, aelix refused
  the whole file (`must specify "baseUrl", "headers", "compat",
  "modelOverrides", or "models"`). **At launch**, `--model`, `--provider`, an
  agent profile and a delegated agent used to take only the host from a
  provider's `models.json` entry; they now apply the provider `compat` and the
  `modelOverrides` too, on every built-in provider whether re-pointed or not —
  so a gateway that needs `supportsDeveloperRole: false` now works from the
  command line, and **launch metadata now follows your `modelOverrides`**
  (`contextWindow`, which moves when compaction starts, `maxTokens`, `cost`,
  `name`, `reasoning`, the thinking map). The launch model is the one `/model`
  shows, including what an OAuth login changes on it. The model's protocol (`api`) is still
  the catalog's, and an exported `OPENROUTER_BASE_URL` still wins over
  `providers.openrouter.baseUrl` — at launch, and since #375 in `/model` too
  (see Security).
- **`--model` is resolved the way pi resolves it, and an OpenRouter key no
  longer turns every model string into an OpenRouter id (#362, ADR-0250).** The
  prefix names the provider and the id must match exactly inside it; a bare id
  is matched across every provider. What you will notice:
  - holding both an OpenRouter and a vendor key, `openai/gpt-4o-mini`,
    `anthropic/claude-haiku-4-5` and the other vendor-prefixed ids go to the
    **vendor** directly (they used to go to OpenRouter); with only the
    OpenRouter key they still go to OpenRouter;
  - a bare id several providers serve (`gpt-4o-mini`) goes to the one you hold a
    key for, else it is an error that lists them and says to use `--provider`
    or `<provider>/<id>` — it no longer goes to OpenRouter; a settings
    `defaultProvider` (which a project `.aelix/settings.json` can set) breaks
    that tie, or takes a bare id nothing lists, only for a provider your own
    key authenticates or one you defined, while you hold a key of your own;
  - a `<vendor>/<model>` OpenRouter's part of this build's catalog does not
    list goes to OpenRouter as written, with a one-line note, only with an
    OpenRouter key of your own — exported, stored with `/login`, or in your
    `models.json` — when its prefix is unknown (`newlab/model-x`) or a vendor
    OpenRouter shares (`openai/…`, `anthropic/…`) you hold no key for, even if
    that vendor's catalog lists the id (`openai/o1-pro`); otherwise it is "not
    found" (use `openrouter/<id>`);
  - `openrouter/<id>` strips the prefix as pi does (`openrouter/auto` sends
    `auto`), and `--provider X --model X/<id>` strips the repeated prefix when
    X does not list `X/<id>` itself (pi strips first: `--provider openrouter
    --model openrouter/auto`, and `OPENROUTER_DEFAULT_MODEL=openrouter/auto`,
    send `openrouter/auto`, which OpenRouter also accepts);
  - an id a provider does not list is sent as a custom id with a one-line
    warning, and an ambiguous or unknown `--model` stops `-p` / `--mode json`
    with pi's error before anything is sent;
  - `OPENROUTER_DEFAULT_MODEL` is read from your shell only — a project `.env`
    can no longer set it unless you list it in `AELIX_DOTENV_ALLOW` yourself,
    in which case that file's value picks the model — and
    `OPENROUTER_BASE_URL` now applies to `--provider openrouter` too;
  - `--api-key` with a bare extension id (`-e ext.py --model m1 --api-key K`) is
    no longer refused before the extension loads (and with a prefix no provider
    has it is "not found" — see the #370 entry below), and with a vendor prefix it
    keeps the string on that vendor: `--model openai/gpt-4o-mini --api-key K`
    with an OpenRouter key exported goes to OpenAI with K (it used to go to
    OpenRouter with K as the bearer, as pi still does) — so if K is an
    OpenRouter key, write `openrouter/openai/gpt-4o-mini` or it is sent to
    `api.openai.com`; a route that does not resolve gets no key;
  - a delegated agent is told `--provider` only where it could not reach your
    route alone (a provider you defined); a route only your `--api-key` would
    decide is left to the child, which never receives the key; a profile that
    brings its own `extensions:` resolves its `model:` with them.

- **`--api-key` with a model id no provider has is "not found", as in pi — your
  typed key is no longer sent to OpenRouter for it (#370, ADR-0250).** With an
  OpenRouter key of your own exported, `--model newlab/model-x --api-key K` sent
  the prompt to `openrouter.ai` with **K** as the bearer (in `-p`, `--mode json`,
  RPC and the TUI), though K was typed for whatever `newlab` is. Now `-p` and
  `--mode json` exit 1 before anything is sent, with `Error: Model
  "newlab/model-x" not found. Use --list-models to see available models.
  (--api-key does not send an id this build does not know to OpenRouter; to send
  it there with that key, use --model openrouter/newlab/model-x or --provider
  openrouter --model newlab/model-x.)`; the TUI starts with that Warning and
  sends nothing until `/model` picks a model; RPC starts on the unresolved model
  and refuses the prompt (since #371 it exits 1 with the same error, below).
  **If K is an OpenRouter key and the id is one this
  build does not list** (`--model newvendor/model --api-key sk-or-…`), write
  `openrouter/newvendor/model` or `--provider openrouter`. Unchanged: those two
  explicit routes, an id OpenRouter's part of the catalog lists
  (`x-ai/grok-4.3` still goes to OpenRouter with K, as in pi), and the same
  `--model newlab/model-x` without `--api-key` (OpenRouter, on your own key,
  with the one-line note). `/agents use` now re-resolves the launch model with
  the key in view too, so it refuses such a launch string instead of sending it
  to OpenRouter on your own key; a profile's own `model:` is resolved as before.
  (Since #412 an `/agents use` none of whose profile's `model:` / `provider:`
  applies, or `--none`, re-resolves the launch model only when it replaces a
  profile whose own `model:` or `provider:` applied; otherwise it keeps the
  model you are on — after such a launch, the placeholder — and says why no
  prompt will be sent.)
  A nested id (`newlab/org/model-x`) is refused the same way; an id with an empty
  segment (`newlab//model-x`) gets the plain not-found text, without the
  OpenRouter routes.

- **`--provider` without `--model` stops with pi's error in every mode — the
  TUI and `--mode rpc` no longer start (#368, ADR-0250).** `aelix --provider
  openai` (no `--model`) now exits 1 with `Error: --provider requires --model
  (for example: --provider openai --model <id>)` before any MCP server starts,
  the session's extensions load or any `session_start` handler runs — and,
  with no `--agent`/`--agent-file`, before the project-trust question too, so
  in a directory with `.aelix/` resources (`.aelix/settings.json` alone
  included) nothing is asked and no extension's
  `setup()` runs. `-p` and `--mode json` used to exit 1 with "model '?'
  (provider 'openai') could not be resolved …" after the extensions had loaded
  and started; **the interactive mode used to start** on that unrunnable model
  with a Warning (pick one with `/model`), and **`--mode rpc` used to start
  silently and exit 0** — both now exit 1 instead, as pi does. An agent
  profile with `provider:` and no `model:` gets the same line, as its
  delegated child now does; the profile is read under the project-trust
  answer, so in a directory with `.aelix/` resources (a `.aelix/settings.json`
  alone counts, #369) and no `--approve` /
  `--no-approve` the trust question (interactive) and its load of your user,
  global and `-e` extensions' `setup()` come before the line. A settings
  `defaultModel` does not count as the `--model`; a settings `defaultProvider`
  on its own (no flag typed) and an empty `--provider ""` keep their old
  messages. Kept: `--provider openrouter` with `OPENROUTER_DEFAULT_MODEL` in
  your shell runs that model with an OpenRouter key from any source — an
  extension that registers one in `setup()` included — and without a key
  fails as it did before (pi has no such variable). `--help` and
  `--list-models` still work with `--provider`; its help line now reads
  "Provider to search for --model (requires --model)".

- **`aelix --mode rpc` can change model, and a `--model` that does not
  resolve ends it with exit 1, as in `-p` (#371, ADR-0250).** The shipped RPC
  mode had no model registry, so `set_model`, `cycle_model` and
  `get_available_models` all answered `set_model requires a ModelRegistry —
  none configured` (`cycle_model …`, `get_available_models …`). They now work
  as in pi: `get_available_models` lists the models your credentials reach,
  those an extension registered included; `set_model {"provider", "modelId"}`
  moves the next prompt to that model (an unknown one is `Model not found:
  <provider>/<id>`); and `cycle_model` rotates to the next when two or more
  models are available (below two it returns nothing, as pi's does). A
  session held because its launch model names a provider an extension
  registered while the session was starting (#367) leaves the hold with
  `set_model` (or `cycle_model`, given two or more models to rotate through);
  its Warning now ends `No prompt will be sent for it; send set_model to select
  a model.` (it said to restart with another `--model`). **A launch model you
  give on the command line that does not resolve** — `--model`, with or
  without `--provider`: not found, ambiguous, or naming a provider nobody
  registered — used to start RPC silently, answer the first `prompt` with
  `success: false` and exit 0 at end of input; it now writes the error `-p` and
  `--mode json` write (`Error: Model "newlab/model-x" not found. …`) to stderr
  and exits 1 before reading a command, with nothing on stdout, as pi does for
  `--model` in every mode. Still started as before: a `defaultProvider` /
  `defaultModel` in `settings.json` that does not resolve (as a pair or alone;
  each prompt is refused until `set_model` or `switch_session` moves the
  session — pi falls back to an available model there instead of failing on
  it, and `-p` and `--mode json` still exit 1 on it, unchanged), an agent
  profile's `model:` that does not resolve (`-p` refuses it too, unchanged;
  with `--provider` typed beside it, RPC exits 1 as for `--model`),
  the #367 hold, a launch with no model at all, and a model that resolved to
  an api this build has no adapter for (its prompt is refused). The
  interactive mode is unchanged (a Warning, then `/model`).

- **Session totals now include what delegated agents spent, so totals from
  this release on — History's included — are higher than the same work was
  before.** The footer, `/cost`, `/session`, `/stats`, the History tab and RPC
  `get_session_stats` counted the parent's own model calls only; a child's cost
  appeared in the tool result's text and nowhere else. Each child's recorded
  spend is now added once, and the `/stats` session tab (`Tools & delegated
  agents: 12.3k in / 1.1k out · $0.0110 (2 runs)`) and `/cost` (a `tools &
  agents` row) break it out on a line of its own, already included in the
  totals above it. While a delegation is still running, when one was cut short
  (Ctrl+C, a timeout) before its child finished, or when its spend could not be
  priced, the session cost reads as a floor (`≥ $…`) rather than a figure that
  is short of the bill. Sessions recorded before this release have nothing to
  add and read as they did. (#199)
- **A parallel or chain delegation now shares one 64 KiB budget for what it
  hands back.** Each child's summary was capped at its profile's `output_cap`
  (51,200 bytes by default) and nothing capped the call, so eight children
  could return one 410 KB tool result — about 102,600 estimated tokens, 92% of
  `gpt-4o`'s auto-compaction threshold, and compaction cannot remove a tool
  result from its turn. The members now split 64 KiB evenly (8,192 bytes each
  for eight), and a member's share holds everything it says — its summary and
  any error note — so eight children at their cap now return about 67 KB. A
  single delegation keeps `output_cap`, a chain step still hands the next one
  its whole capped summary, and what a member loses to the budget is in its
  child's session file when it has one. In both modes, an error message longer
  than the cap is no longer repeated in full after the summary it already
  began. (#199)
- **Session files are now written LF-only on Windows too.** Aelix opened them
  through text-mode descriptors there, so every line it wrote ended in `\r\n`;
  every descriptor that writes session bytes is now binary, and the bytes on disk
  are the same on every platform. Session files written before this still load
  and take new entries — they just end up with mixed line endings, which the
  reader has always accepted. (#294)
- **A custom session `FileSystem` must now provide `rename_file(source,
  destination)`** — atomically replace `destination` with `source` in the same
  directory (`os.replace` in `LocalFileSystem`). Creating a session and forking
  one now publish the whole file through it, so an implementation without it
  fails at the first `create`. (#294)
- **The README's architecture section lists all five packages of the
  workspace, and the design documents no longer name an object that does not
  exist or a goal that was dropped (#266, ADR-0235 amendment 2026-10-22).**
  `README.md` and `README.ko.md` said "Three packages" and left out
  `aelix-server` and `aelix`, the workspace root and the package you install.
  The `aelix-server` line says what it is - a local daemon that serves the RPC
  protocol over HTTP (a WebSocket at `/rpc`), not published to PyPI - and points
  to its own README; the `aelix` line says it gives the `aelix` command and
  re-exports the main names of the three packages it depends on. A test now
  fails when the README's package list or count and the uv workspace's members
  disagree, and drives the server line's claims with FastAPI's test client. `docs/00-conventions.md` defined the term
  `AgentRuntime` as the runtime object in the code; nothing in the code has
  that name. It now defines `Agent` and `AgentHarness` with their import paths,
  and a test imports every path the terms name. `docs/01-product-vision.md` still set the
  goal of reimplementing pi almost exactly, which ADR-0235 dropped: it now says
  pi is a verified reference implementation and full parity is not the goal,
  and one paragraph adds the security/self-host-first positioning from #86,
  with where Aelix runs, where model traffic goes, where extension artifacts
  come from and how permissions are enforced each said on its own. It stays a
  draft.

### Fixed

- **An Anthropic request whose text holds a lone surrogate is sent instead of ending the
  turn in `UnicodeEncodeError` (#791, ADR-0048).** One unpaired UTF-16 half (a code point
  in U+D800..U+DFFF without its partner) in a tool result, a user or assistant text, the
  system prompt, a thinking block or a tool call's arguments made the `anthropic-messages`
  adapter fail with "surrogates not allowed" before the request left, and the text stays
  in the history later requests replay. The adapter now drops the lone half at each of
  those places, as pi does for all but the arguments. In
  `tests/providers/test_anthropic_lone_surrogates_791.py` each case's request reaches the
  transport (an `httpx.MockTransport` that refuses the connection) with `before  after`
  where `before <half> after` was, a signed thinking block keeps its signature field (whether
  Anthropic accepts the changed text under it is not measured), and an emoji arrives as its own four UTF-8 bytes. A lone half in a tool name
  or a tool definition is left as it is, as pi leaves it, so that request still fails
  before it is sent. `sanitize_surrogates`, which the OpenAI, Codex and Google adapters
  also call, now keeps a character whose two halves arrived as two code points, joined,
  where it dropped both: its output matches pi's regex on all 1,555 strings of
  `test_every_short_string_matches_pis_regex`.
- **A release whose CHANGELOG section is over GitHub's limit for a Release body
  can publish.** `release.yml`'s `github-release` job sends the CHANGELOG
  section for the tag, then GitHub's generated notes, as the Release body.
  GitHub refuses a body over 125,000 characters (public reports; not measured
  against the API), and `## [0.1.0]` alone is over 460,000. So
  `github-release` would fail, and `publish`, which needs it, would never start.
  `scripts/release_notes.py` now composes the body as the step's shell did and
  cuts one over 120,000 bytes at an entry boundary, ending on links to the full
  `CHANGELOG.md` at the tag and to the compare view. A body that fits passes
  through unchanged, as beta.2's section (101,166 characters as the job
  extracts it) does. A cut that would drop the section's `### Known
  limitations` block fails the job before anything is released.
  `tests/test_release_notes.py` runs the script on this file's own sections.
- **PyPI no longer describes the packages as pi parity (#587).** The four
  published `description` fields and the three package READMEs that PyPI shows
  as their pages no longer say "pi-faithful" or "… parity"; ADR-0235 made pi a
  reference, not a target. `tests/docs/test_honesty_pass_266.py` now checks every
  workspace member's description and README, and each README's install link
  must point at its own heading. The two lines of
  `docs/02-initial-requirements.md` that #587 also names are unchanged, and
  #587 stays open for them.
- **The reviewer profile example starts, the RPC command discovery example uses
  `get_commands`, and the published primitive schema validates nonempty forms, grids
  and tables (#910).** The reviewer profile lists the shipped tools (`read`, `grep`,
  `find`, `ls`). The guides' sections on installation, session ownership, headless
  permissions, delegated-agent approvals and offline catalog behavior were corrected
  against the code.
- **Show an active-branch prompt preview or the name lookup error (#911, ADR-0124).**
  For an unnamed session, `/name` and `/session` preview the first displayable
  user text on the active branch. The resumed-branch regression covers a
  sibling prompt, control-only text and a large extension entry. Both
  commands show the reason if session name lookup fails.
- **The TUI preserves only the new part when custom Chat Completions reasoning resumes (#908).**
  The `late-space` and `resume` 120×40 PTY captures show that a whitespace-only
  continuation adds no row and a distinct continuation appears once after the answer.
  An OpenAI Responses reasoning summary that closes after the answer and extends what
  streamed adds its new text once: in the `whitespace-summary` PTY its final word
  follows the answer alone instead of after the earlier reasoning printed again, and
  in the `closed-summary` PTY it appears where it was dropped. A summary that neither
  extends what streamed nor starts with the text streamed after the answer adds only
  that text, so nothing shown prints twice, and the saved summary appears after
  `/resume` (the `shrunk-gapped` and `mixed-old-new` PTYs, ADR-0221).

- **Job waits observe changes that arrive before the waiter starts (#913, ADR-0320).**
  In the job notification regression, one transition to unresolved wakes the
  wait even when it runs before the change coroutine gets its first turn.
- **Startup and status skip auto-discovered MCP files in untrusted projects (#835, ADR-0282).**
  When Aelix auto-discovers `.aelix/mcp.json` in an untrusted project, startup prints a
  presence notice and status reports it as skipped. Open-spy tests cover both
  entry points and verify that the file's entries and warnings stay out of the output.
  Aelix reads files explicitly selected with `AELIX_MCP_CONFIG` as the environment source.
- **The TUI shuts down with an idle picker opened during the application run
  (#808, ADR-0299).** The 120×40 PTY regression sends SIGTERM and SIGHUP with
  `/model`, `/settings`, `/skill`, `/tools`, `/agents`, `/statusline` or `/login`
  open. Its SIGTERM case with `/model` open also checks that a running background
  Bash job is gone after exit.
- **Preflight checks workspace manifest changes and control-v1 checker changes (#870, #871).**
  A root or member `pyproject.toml` change alone selects `import-direction`. A change to either
  control-v1 checker script alone selects `control-v1`, and deleting `scripts/check_control_v1.py`
  fails that gate. `tests/test_preflight.py` covers each of these paths in isolation.
- **RPC: a host that stops reading stdout no longer stalls the native's event loop (#852,
  ADR-0317).** `aelix --mode rpc` wrote every frame with a blocking write on the loop's thread, so
  with the issue's driver (macOS) a host's 3.0 s pause stalled the loop 2.9 s, turn, handlers and
  children's pumps alike; now one writer thread writes the real stdout, frames whole and in the
  order they were enqueued, and the same pause leaves no ping over 0.5 s
  (`tests/rpc/test_rpc_stdout_writer_852.py::test_a_host_that_stops_reading_for_3_s_does_not_stall_the_loop`,
  2.914 s late at the base). Nothing is dropped while the mode runs: while more than 1 MiB is
  queued, the turn and each command's reply wait, as pi's do
  (`::test_a_turn_is_held_at_the_mark_and_every_frame_arrives_whole_in_order`), and the host's
  input is read and held, not parsed, except one line after each drain to the mark; under the
  mark a line is parsed when the queue and the replies still owed leave room (16 KiB for each
  command let in, for at most 50 ms). So 6,000 requests and 1,000 malformed lines, or 20,000
  requests, from a host that did not read left the queue less than 1 kB over the mark, in the
  stall and when the host read again (macOS and Linux;
  `::test_input_is_not_parsed_while_the_host_is_behind`), and a host that reads pays no wait
  until 64 of its commands are unanswered
  (`::test_a_host_that_reads_pays_no_wait_after_a_slow_command`). Commands that take longer than
  50 ms and replies over 16 KiB can still pass the mark (ADR-0317 limit 10), as can every held
  line at once when the host closes stdin while still behind (limit 2: 6,000 held `get_state`
  lines left 3.8 MB queued, macOS and Linux), and `aelix_child`, `aelix_notice` and extension
  dialogs are enqueued without a wait. On Windows the thread that
  reads stdin, for `--mode rpc` and for a delegated child's command inbox, now stops while
  nobody takes what it read
  (`tests/rpc/test_rpc_stdin_win32.py::test_thread_pump_stops_reading_while_nobody_takes_its_input`;
  not run on Windows by this change, CI's Windows legs run it). A closed pipe,
  or a stdout that breaks mid-frame, still ends the mode, and the process exits 141
  (`::test_a_real_aelix_rpc_exits_141_when_its_host_closes_stdout`). A host that never reads no
  longer keeps the process from exiting: the exit waits at most 5 s for it and says on stderr how
  many frames did not reach the host whole and how many bytes they hold (the frame being written
  counts in full, though the host may hold part of it), and a full stderr or a terminal nobody
  reads does not hold it either (a real `--mode rpc` exited 5.14 s and 5.16 s after stdin closed,
  where the base had not exited 20 s later;
  `::test_a_real_process_exits_past_a_host_that_never_reads`). Frames are lost
  only past that bound or after a closed or broken stdout. The WebSocket host and the wire are
  unchanged.

- **After an interrupted swap, `/agents use` or a late-route settle no longer leaves the session
  refusing every prompt (#849, ADR-0307 D3).** When a swap or quit was interrupted while an `abort`
  handler swallowed its cancel, the session kept its seal until that stop ended; a hold that saved
  the turn gate meanwhile (`/agents use`, a late-route settle) and restored it after the stop ended
  put the seal back, and every prompt was refused "the session is being replaced" until the next
  swap. The seal is spent when its settle ends, and restoring it puts
  back the gate it replaced (`tests/runtime/test_kept_seal_restored_849.py`: the next prompt runs to
  its answer). A hold that ends while a gate put up after it is still up (a swap's seal, another
  hold) now leaves that gate up; before, its end put its saved gate up over it, so a live seal came
  down and the old settle's re-abort ended the next prompt
  (`test_a_hold_that_ends_under_a_live_seal_leaves_the_seal_up`), and another hold's gate came down
  while that hold ran (`test_a_spent_seal_does_not_put_back_a_hold_that_has_ended`). New public
  method: `AgentHarness.release_turns(gate, restore)`, the end of a hold that saved the gate it
  replaced (`LateRouteHold.apply` ends through it); `hold_turns(gate)` still sets the gate it is given, except that a spent seal, or a retired
  hold's gate, puts up the gate it replaced.
- **A clone taken while a delegation runs holds the cancelled delegation's report (#854, ADR-0307
  K3).** RPC `clone` and `fork` and an extension command's `ctx.fork` now ask `session_before_fork`,
  then stop and settle the turn, then copy, so the copy holds the `agent` call's result. Before, the
  copy was taken first and held the call with no result, and the report was only in the session left
  behind (`tests/runtime/test_copy_settles_first_854.py`; live, a real `--mode rpc` parent on
  `openai/gpt-4.1-mini` and its child: the reopened copy lists the report). The steer and follow-up
  lines queued on that turn come back on `input_withdrawn` just before the settle, as a swap gives
  them back, also when the copy then fails (live: `input_withdrawn` carried both lines, then the copy
  held the report). A `fork` copy, which ends before the turn's user message, holds nothing of the
  turn, as before. A vetoed fork touches no turn. The TUI's `/fork` and `/clone` and RPC
  `sessions/branch` are refused during a turn, as before ("/clone can't run until the answer ends —
  …", "Runtime mutations require an idle session").
- **Shell commands run by a delegated agent inherit the user's `PYTHONPATH`
  (#803, ADR-0197).** In the macOS CLI probe, delegated `bash` passed through
  the two user-supplied paths unchanged and left the variable unset when it
  was unset in the parent. The child still received the runtime path during
  interpreter startup.
- **RPC resource lists and events carry text containing lone surrogates (#844, ADR-0302).**
  In a stdio launch with a failing user extension, `resources/list` and
  `selections/list {kind: "extension"}` retain healthy inventory and the load error.
  `tests/rpc/test_reply_encoding_797.py` checks U+FFFD replacement in RPC reply and
  event text and exact UTF-8 bytes for ordinary Hangul, emoji, and U+2028.
- **Legacy RPC subagent progress carries valid JSON when usage is non-finite (#856, ADR-0302).**
  `aelix_subagent` writes `null` for non-finite `tokens` or `cost`.
  `test_legacy_subagent_usage_is_strict_json_at_the_wire` checks all three progress
  channels and the exact bytes for a finite sibling field and existing nulls.
- **Offline extension resolution, remove exit status, and wheel update records (#806, #807, #814, ADR-0185).**
  Offline path and Git installs use `--no-index` when no explicit or registered index
  is supplied. The macOS wheel probe reached a loopback index on the base and made
  zero index requests with the fix. `extension remove` returns `1` when the
  backend runs and fails, verified with pip exit `3`. An OS launch error
  returns `2`, verified with a uv executable whose interpreter was missing.
  Installing a wheel that exposes an extension entry point refreshes the named
  source, verified by a named update that kept 0.2.0 with pip and uv after the
  distribution changed its separator spelling. When a named update selects an
  older wheel for that same distribution, it returns `2` before installer launch,
  even if the installed 0.2.0 wheel dropped its entry point. If a bundle
  supplied the extension and a newer wheel for the
  extension drops its entry point, `extension update <name>` can replay the
  bundle's older pin. The macOS offline reproducer went from 0.2.0 to 0.1.0
  with exit `0` on pip and uv (ADR-0185).

- **The `agent` tool is offered on an install without the `tui` extra (#797).** `aelix_agents`
  imported `rich` and `wcwidth` at module top, so `pip install aelix-coding-agent` and Aelix
  Studio's bundle had no `agent` tool, and only stderr said why. Cell widths now resolve those
  libraries on first use and fall back to the standard library without them; a bundled package
  that still cannot be imported is listed as `<name> (bundled)` in RPC `resources/list`
  `extensionErrors` and as a `failed to load` row of the `/extension` Installed tab and RPC
  `selections/list`, across a `/reload` (`tests/agents_ext/test_cells_without_tui_797.py`, a
  real `--mode rpc` child that refuses all three TUI libraries and the in-process RPC loop; a
  wheel install without extras, run once on macOS). The bundled load-error text uses U+FFFD for lone
  surrogates. A delegated child at the depth limit, which never registers the extension, no longer imports it
  and lists its failure.
- **A background job whose title holds a lone surrogate ends with its outcome and its notice
  (#810).** The notice's UTF-8 cuts raised `UnicodeEncodeError` and the job's drive task died;
  the character now reaches the model as U+FFFD (`tests/jobs/test_lone_surrogate_title_810.py`,
  a real `-p` run on POSIX included). Two extension notices whose ids differ only there stay two.
- **The `◆ background result` line and an ended agent's `agent(action="status")` row end a cut
  summary at a word, in `…` (#825).** They were cut at 160 characters and 256 bytes mid-word with
  no mark. A cut now ends at the last whitespace before it, any Unicode whitespace, when what
  that keeps is at least two thirds of the bound (107 of the agent brief's 160 characters, 171 of
  the line's 256 bytes); otherwise, as for one long token or CJK without spaces, the word is cut
  at the bound itself, never inside a character (`tests/jobs/test_brief_cut_825.py`).
- **`/jobs send` no longer calls a waiting result "1 notice" while an attention notice is being
  placed (#820).** Both counts are of the notices still waiting, and in the TUI an attention
  notice waiting alone is sent rather than answered "No results are waiting."
  (`tests/jobs/test_jobs_send_counts_820.py`).
- **A delegation moved with Ctrl+B counts its time from its start (#821).** Its notices ("is
  still running after 0s"), `agent(action="status")`'s "for …" and `/jobs` counted from the move;
  `/jobs <id>`'s "started" is the wall-clock time the call started at. After a restart an ended
  job shows the run time its outcome recorded instead of `elapsed —`
  (`tests/agents_ext/test_moved_elapsed_821.py`).
- **A refused `agent(action="wrap_up")` and `/jobs wrap` no longer say "with this text as its next
  instruction" (#822).** A wrap-up carries no text; the refusal stops at `action="resume"`. On an
  agent that has already ended, `/jobs wrap` says the same instead of "<id> already ended: done",
  `/jobs steer` gives the steer's refusal, and the panel's `w` `w` and `m` say what those two say
  instead of "<id> has ended" (`tests/agents_ext/test_wrap_up_refusal_822.py`).
- **The panel's `m` on an ended agent no longer says "with this text as its next instruction"
  (#848).** No text is typed there, so `m` gets the wrap-up's sentence, `action="resume"` with no
  text to resume with; `/jobs steer <id> <text>` is unchanged. A kind without an `ended_message`
  keeps the steer's own sentence (`tests/agents_ext/test_wrap_up_refusal_822.py`).
- **Plan mode's refusal says "shift+tab to exit plan mode." only in the TUI (#826).** RPC/ACP,
  `-p`/`--mode json`, and a delegated child's `-p`/json run serving its parent's command inbox
  each read the way out that applies there, chosen by the host that runs, not by the inherited
  `AELIX_SUBAGENT_DEPTH` (`tests/builtin/test_plan_exit_by_host_826.py`, a real `--mode json -p`
  child with and without the inbox included).
- **`job(action="status"|"result")`, `job_stop` and `/jobs` take a background agent's own id
  (#827).** They answered "no job … in this session" to the agent id the agent's own answer gave.
  They now take it for an agent this aelix process started or moved and, after a restart, for one
  whose run has ended (done or recovered), and since #847 for one read back unresolved or lost
  (next entry). A job id or a unique prefix of
  one still names the job it named; the agent id is tried only when neither matches. In the `job` and `job_stop` tools an id that names
  no job now points at `job(action="list")` (`tests/agents_ext/test_job_tool_agent_id_827.py`).
- **After a restart, `job`, `job_stop` and `/jobs` find a spawned background agent that is still
  running, or that is gone and left no answer, by its agent id and its run key, at that restart
  and every later one (#847, ADR-0293).** A restart read such a run back as `unresolved` or `lost`
  with no ids, so the three answered "no job <agent id> in this session" while `agent()` took the
  id (`job_stop` now finds it and, as for any agent job, points at `agent(action="stop")`). The
  agent kind now names the job by the ids its run's own start record holds, read when a restart
  asks it about the job and, once the job's outcome is recorded (`lost` included), when a later
  restart reads that outcome. For a resumed agent whose older run ended and whose newer run was
  still running, they name the newer job, as `agent()` does; `job` named the older one before. An
  id the agent kind and another kind answer with different jobs is still refused, and a job whose
  records hold no start record of its run is named by its job id only, as before
  (`tests/agents_ext/test_job_tool_agent_id_827.py`, including a real background child whose
  parent process ended with `os._exit`, read back by the next two services on that session).
- **grep's `rg`, find's `fd` and the extension installer get `/dev/null` as stdin where aelix's
  stdin is a protocol (#828).** A delegated child's stdin is its parent's command inbox (#123) and
  RPC's is the RPC pipe. `rg` and `fd` always get `/dev/null` now, as pi's do; with the argv grep
  ships, `rg` read no stdin before either, while a path-less `rg` took the inbox line. pip or uv,
  run by the installer with aelix's stdio, gets `/dev/null` once `--mode rpc` or an inbox has
  opened stdin, and keeps the terminal for `aelix extension install`
  (`tests/tools/test_run_cancellable_stdin_828.py`).
- **An `mcp.json` that is not UTF-8, or is nested too deep to parse, no longer ends the launch
  (#624).** The loader let `UnicodeDecodeError` and `RecursionError` out, and aelix exited; now
  each is a warning and that file's servers are not started (`tests/cli/test_mcp_loader_624.py`;
  which error deep nesting raises depends on the platform, so the test pins the warning's shape).
- **A project `.aelix/settings.json` deleted under an open `/skill`, `/tool`, `/extension` or
  `/agents` panel is no longer re-created without a question (#624, ADR-0305).** The save
  checks again inside its lock: Enter then says "✖ Not saved: … does not exist now; creating it
  puts this folder under project trust and needs a confirmation", and the next Enter asks
  (`tests/tui/test_selection_panel_624.py`; `tests/core/test_resource_selection_624.py`, with a
  barrier that deletes the file after the lock and before the read).
- **A chat-completions request that has no tools no longer carries `"tools": []` (#815, pi PR
  11891).** The `openai-completions` adapter sent an empty `tools` array whenever a request had no
  tools but its history held tool calls or results. LiteLLM in front of vLLM is reported to answer
  that with HTTP 400 "`tools` must not be an empty array" (pi issue 11843; not run here), and a
  wrapped-up delegated agent (#123) makes exactly that request. The key is now left out, as the
  Responses, Codex, Google and Anthropic adapters leave it out. **If your proxy needs the key
  beside tool history**, set `requiresToolsWithToolHistory: true` (or
  `requires_tools_with_tool_history`) in that model's or provider's `compat` in `models.json`: the
  request then carries `"tools": []` when its history holds tool calls, and only then. A request
  that has tools is unchanged. Measured through OpenRouter only: 39 requests on 13 (model,
  upstream) pairs answered HTTP 200 with the key empty, left out or filled; no direct upstream was
  run.

- **On Windows, a delegated agent now runs only once it is in aelix's Job, so what its `bash` starts
  ends with aelix (#777).** The print-mode child was assigned to its Job a few event-loop turns after
  its spawn. The child is the venv's `python.exe`, a launcher that starts the interpreter at once in a
  job of its own whose children break away from it, so a delegated agent's shell could belong to no
  job of aelix's: on windows-latest the shell and command of a TUI delegation outlived a terminated
  aelix on all four Python legs (`tests/cli/test_parent_death_611.py`, L2a; the cause read from the
  code). Now the child is created suspended, assigned to its Job, then resumed, where
  `NtResumeProcess` resolves; a Job that cannot be had still runs it outside one, as before. Pinned
  on every host (`tests/agents_ext/test_print_channel_spawn.py::test_the_spawn_asks_for_containment_kwargs_per_platform`);
  on windows-latest L2a and L2b passed on all four Python legs (CI run 44023793108). Off Windows nothing changes.
- **On Windows, an `RpcClient` child now runs only once it is in its Job (#772).** The same window at
  its spawn: on windows-latest py3.14 a grandchild was outside the Job and alive 10 s after the
  kill. The child is created suspended, assigned, then resumed; a Job that cannot be had still runs
  it outside one, and a resume that fails ends it and `start()` raises `SuspendedLaunchError`.
  Pinned on every host (`tests/rpc/test_rpc_client_containment.py::test_the_rpc_child_is_spawned_suspended_and_its_attach_resumes_it`);
  on windows-latest that test and its two new win32 cases passed on all four Python legs (CI run 44023793108). Off Windows nothing changes.
- **What a delegated agent's finished `bash` call left in the background stops with the delegation
  (#719, #750, ADR-0296).** A `cmd &`, `(cmd &)` or `nohup cmd &` helper — an `npm run dev &`, say —
  of a `bash` call that had already returned kept running after the delegation ended or was stopped,
  with PPID 1, on macOS and Linux. Now every delegated agent records each `bash` shell's process
  group in a launch ledger beside its session, and the delegation's run ends by stopping each
  recorded group and each process that still carries the run's token in `AELIX_DELEGATION_MARKER`;
  on Linux the agent is also a child subreaper, so a `setsid` or double-forked helper is stopped
  too. With a real child on a scripted model, every row — those three shapes through the run's end,
  Esc, `stop` and `stop_all`, and on Linux the `setsid` and env-cleared double forks — left nothing
  on macOS and Linux (`tests/agents_ext/test_delegated_helpers_719.py`, red on `478ffd13` on every
  macOS row). Your own `bash` calls outside a delegation still leave their helpers running (#232).
  What stays (ADR-0296): on macOS a helper that left its group and cleared its environment, or is a
  system binary outside its group, is not found; on Linux, one whose agent died without its own
  cleanup; under the subreaper, a helper that exits stays a zombie until the agent exits. A
  delegation's result now waits for this cleanup — the child's exit within the stop grace, the scan,
  up to 2 s to confirm and up to 2 s for the child's pipes. Teardown waits for it up to 10 s per
  delegation runtime, counted after its stops; a cleanup still running then is kept, joined again
  at the next teardown, and named in one line on stderr in `-p` and `--mode json` (`aelix: cleanup
  of delegated run <key> did not finish (<step>)`) — under the TUI only in the log. Esc does not
  wait for it; the run's retained cleanup task awaits the child the cancel killed, and once that
  child is reaped closes the parent's ends of its pipes if a holder nothing may signal still has
  them, so its subprocess transport is not left to a closed loop (#750). Each wait has its own
  test: the wait for the killed child's exit,
  `tests/agents_ext/test_run_cleanup_719.py::test_the_sweep_runs_after_the_child_has_exited`, and
  the release of its pipes, `::test_a_pipe_holder_the_sweep_cannot_name_does_not_keep_the_transport_open`.
  The whole-file rate of `tests/agents_ext/test_print_channel_spawn.py` with unraisable-exception
  warnings as errors is not claimed fixed: in Linux docker it failed 5 of 16 runs on `478ffd13`,
  and 1 of 32 on this change, whose leaked transport was collected in
  `test_the_soft_signal_is_delivered_and_survived`, before the #750 cancel cases ran, so its source
  is not identified.
- **Stopping a delegated agent on macOS or Linux checks each process it walked before signalling it
  (#758, #611, ADR-0291).** Esc, Esc Esc, a signal to `-p`, `stop`, `stop_all` and the escalation
  after a grace walk the child's descendants and SIGKILL them with the groups they lead. A number
  handed on between that walk and the kill went to whoever took it, and so did that process's group.
  Now each walked process is signalled only while it still has the start time the walk read with
  its parent — through a pidfd on Linux — and each group only while its leader does, deepest first
  and before that leader; a leader whose start time could not be read gets nothing
  (`tests/agents_ext/test_identity_legs_611.py`, real processes, the reuse simulated by a start-time
  reader 1000 s off; red on `3cab5d16` through all three doors). What stays (ADR-0291's note): on
  macOS the check and the signal are two calls, and on Linux so are a leader's check and its group's
  `killpg` (R2); a number reused within one 10 ms clock tick of the walked process's start passes
  the Linux check (R2b); a process forked between the walk and the kill can still be missed (limit 1),
  and more of them than before: in a stand-in measurement with a helper forking every millisecond, a
  stop left a mean of 1.88 such processes against 1.21 on `3cab5d16` on macOS (24 trials), and 2.50
  against 1.23 in Linux docker (40 trials). Live with the real print channel and a stand-in child, on
  macOS and in Linux docker, Esc and
  `stop` still left nothing of a `setsid` command, a shell's `(cmd &)` or a non-`setsid` grandchild.

- **`/resume` and `aelix -r` list only the sessions `aelix -c` would continue (#754, ADR-0239).**
  Since #709 `-c` skips a session whose branch carries no conversation, but the two pickers still
  listed every session file, newest-used first. A launch quit without a prompt, an unused `/new`,
  a launch whose only prompt was withdrawn with Esc and a launch that only ran `/name` sat above
  the last conversation: `/resume` opened with that row selected and Enter gave `↻ Resumed
  session (0 messages)`, and `aelix -r` numbered them first, pushing conversations into `… and N
  older` (measured in the real TUI with a scripted model on `aaca9e09`). Both pickers now ask
  `-c`'s own question of each file before the list is ordered and cut, so a branch holding only a
  summary stays listed, a file over 1 MiB is listed without the check reading it, and a file of at
  most 1 MiB that is not UTF-8 is not listed when its first bad byte lies past its first 8 KiB. A
  bad byte inside the first 8 KiB of any session file still takes both lists away, as on `aaca9e09`:
  listing the folder decodes that much of each file to read its header, so `aelix -r` exits 1 with a
  `UnicodeDecodeError` and `/resume` prints `✖ could not list sessions` (a bad byte at offset 8191
  fails and one at 8192 is hidden, behind a header line of 156–174 bytes, on macOS with Python 3.11,
  3.12 and 3.14 and on Linux with 3.12). The `-r` footer counts only sessions the menu could list:
  with 21 conversations and 3 newer empty files it printed three `(no messages)` rows first and
  `… and 4 older`, and now prints `talk-20`…`talk-01` and `… and 1 older`. With nothing left,
  `-r` says `No previous sessions in this folder; starting a new one.` and `/resume` says `No other
  sessions to resume in this folder.` The file a launch that ran `/resume` leaves behind no
  longer becomes the next `-r` menu's `[1]` (real TUI, a scripted model, and once with
  `openai/gpt-4.1-mini` through OpenRouter). `--resume <id>` still opens such a session, and
  `--session` does not go through the pickers' filter. Each listed file is decoded in full once,
  not twice: the check's decode also gives the row its saved name while the file is unchanged
  (`test_each_listed_file_is_decoded_once_by_each_picker`). Its header, its last line and its
  first message are still read separately.
  On 100 files just under 1 MiB of small entries (macOS, medians of 5, two rounds, load average
  5–6), `/resume` took 1481–1549 ms against 1381–1419 ms on `aaca9e09`; `aelix -r`, which labels
  20 rows but now checks every file to count the footer, took 1459–1523 ms against 291–295 ms. On
  100 files of about 20 KB, `-r` took 30–33 ms against 11 ms. On 100 files of 2 MiB, which the
  check does not read, `-r` took 571–584 ms against 575–592 ms and `/resume` 2795–2858 ms against
  2831–2894 ms. Tests: `tests/tui/test_resume_pickers_skip_empty_754.py`.
- **`auto` no longer asks before a read that merges or moves output with `2>&1` or `>&2` (#710,
  ADR-0158).** The classifier read the descriptor number after `>&` as a file name, so `cat a
  2>&1`, `rg -w foo src 2>&1`, `git status 2>&1`, `ls >/dev/null 2>&1` and `cat a >&2` were ASK,
  and under `auto` the TUI asks before an ASK runs (measured for `cat keep1.txt 2>&1` on
  `6caaae09`, pty TUI with a scripted model; it now runs there with no dialog). A `>&` or `<&` is
  a descriptor copy, and allowed as a redirect, only when its target is ASCII digits with nothing
  but blanks before them and a blank, the end of the command, one of `;&|()<>` or the backtick
  that closes its `` `…` `` substitution right after (`` echo `ls 2>&1` `` no longer asks; the
  four shells write no file): `>&0x1`, `>&1#x`, `>&1x`, `` >&1`echo .txt` `` and `>&1` followed by
  `\r`, `\v`, `\f` or a no-break space (each written as a file by bash and zsh, measured on macOS
  bash 3.2 and zsh 5.9 and on Linux bash 5.2 and zsh 5.9), `>&out.txt`, `>1` and `&>1` are still
  checked as file writes, and a `<&` target that is not a descriptor number is now checked as a
  path too (`echo x <&/etc/passwd` is refused; every shell tried rejects that form). Only a
  redirect with nothing after its target is allowed this way: a word written after the target
  makes the command ask at least, so `ls 2>&1 -la` still asks, as it did before, and the words are
  also judged as the command's arguments, which can refuse it (see Security): `find . 2>&1 -delete
  -maxdepth 1` is refused like `find . -delete -maxdepth 1`. Over 24,597 command strings from the
  classifier tests and a hand list, with one of 29 redirects put before each argument and before
  the command name (1,808,498 forms), none came out allowed where the same command without the
  redirect asks or is refused; 2,122 forms ask where it is refused, 2,115 of them because the
  grammar cannot parse the redirect form (`rm 2>&- -rf /`) and 7 on a line every shell tried
  rejects. Tests: `tests/builtin/test_bash_fd_dup_710.py`, for the classifier under the UNKNOWN
  and POSIX dialects, for the gate with bash, zsh or sh and for RPC with bash, zsh or ksh as the
  resolved shell; PowerShell and cmd are unchanged (cmd's `dir 2>&1` still asks).
- **`aelix -c` continues the last conversation, not an empty session left after it (#709,
  ADR-0239).** aelix writes a session file when a session starts, so a launch closed without a
  prompt, a `/new` or RPC `new_session` never used, or a launch whose only prompt was withdrawn
  with Esc left the newest file in the folder, and `-c` opened that one: the model was sent only
  the new prompt (`["continued?"]` instead of `["hello", "continued?"]`, measured with a scripted
  model in the real TUI and over RPC on `6caaae09`, and again after the fix). `-c` now opens the
  most recent session whose branch carries a turn the model gets back when it is opened — a user
  or assistant message, or a compaction or branch summary whose text is not blank; a custom
  message alone does not count, as in pi — and starts a new session when there is none. What
  counts is what opening the file restores: a file with `\r` line endings counts as it opens, and
  a file of at most 1 MiB that is not UTF-8, on which `-c` exited with a `UnicodeDecodeError`
  traceback, is skipped. A larger one counts without being read, so when it is the newest `-c`
  still exits with that traceback, as on `6caaae09` (measured with a 1,127,396-byte file). So, as
  with pi, a level changed in a launch that never sent a prompt does not come back through `-c`
  (it did on `6caaae09`); it does through `--session <file>`, and `defaultThinkingLevel` keeps a
  level across launches (the owner's decision, ADR-0239). Reading a session's header stops after
  the header line, at most one read buffer into the line after it, instead of reading that whole
  line: for a 134-byte header in front of a 2 MiB first prompt, the sniff and the header read took
  2,105,636 bytes on `6caaae09` and take 16,384 now on Python 3.12 (139,264 on 3.14), counted by
  the test's reader. Each newer file of up to 1 MiB
  without a conversation is read and parsed, so the cost grows with the number of such files:
  one conversation under 20 of them, each just under 1 MiB, took about 25 ms against 0.5 ms
  before, and 333–358 ms against about 1 ms when those files are made of many small entries
  (macOS, medians of 5 and 7). Known limits: each `aelix -c` quit without a prompt in a folder
  with no conversation leaves one more empty session file (since #754 the `/resume` list and the
  `aelix -r` menu no longer show such sessions); and a prompt appended to the newest file after
  `-c` has read it is missed, so `-c` opens an older file. Tests:
  `tests/session/test_find_most_recent_conversation_709.py`.
- **A session line that reached the disk and then failed no longer leaves the conversation on a
  hidden branch (#721, ADR-0242 rule 5).** When a session append wrote its whole line and the
  write then raised (for example the disk filling exactly at the line's final newline, or a second
  Ctrl+C just after its last byte), the next entry was attached beside that line instead of after
  it: the line stayed in the file, but a resume did not show it (measured on `main` `fc8f3048`
  with an injected file system that writes the line and then raises `ENOSPC`: one
  `custom_message` in the file, none on the branch). Now the next write reads the file back first,
  and the entry it writes follows the line that landed; a line that did not land whole is dropped
  as before. If the file cannot be read back, nothing more is written to the session until it can,
  and the write that asked fails. Such a failure of a session append now has the code
  `outcome_unknown`, and for a session append `storage` means nothing was written. Appends from
  several tasks at once also stay one chain now: eight started together on an injected file
  system that yields mid-line were eight siblings on `main`
  (`tests/session/test_append_resolution_611.py`; every fault there is injected, none is a real
  full disk).
- **`/clone` and the RPC `clone` copy a final line that landed and then failed, and an Esc that
  withdraws an unanswered prompt keeps what came after it even when a session write fails part
  way (#721, ADR-0242 rule 5).** The tip a clone copies is now read after that line is settled:
  on `main` `fc8f3048`, Codex's probe through the real RPC handler and fork cloned `[seed]` of
  `[seed, landed answer]` (`tests/rpc/test_clone_takes_the_settled_tip_721.py`). An Esc
  withdrawal whose write of a kept entry raised used to leave every kept entry off the branch
  (measured on `main` with an injected `ENOSPC` on the first kept entry: `[seed, after]`); the
  next session write now finishes the withdrawal first (`[seed, n1, n2, after]`), and a message
  appended while a withdrawal runs stays on the branch (Codex's probe on `main`: lost). Tests: the
  `withdraw_tail` cases in `tests/session/test_append_resolution_611.py`.
- **A delegated agent whose last run was cut off or aborted is no longer reported as finished
  because an earlier run in the same process had finished (#721, ADR-0276 D4 amendment).** A
  child that makes a second run, such as an automatic retry, and whose stream ends inside it, came
  back `ok` with its first run's answer (measured on `main` `fc8f3048` through the print channel
  with a stub child that exits 0). It is now an error that says the stream ended early, with that
  answer shown as partial. The stop reason is the latest run's too: a stub child whose first run
  answered and whose second was aborted, and that then would not exit, came back `ok` on `main`
  and is now an error; one whose retry answered without a stop reason came back the first run's
  `error` and is now `ok`. A child whose own last run was aborted, mid-answer, inside a tool or after
  its answer, is `aborted`, and its cost is then shown as a lower bound, as for a run the parent cut: a real print-mode child aborted either way after a finished run came back `error` on
  `main` with `exited with code 1` (measured through the print channel). An automatic retry
  aborted mid-answer after a `429` said `429 rate limited` as its summary on `main`; it is `aborted`
  with `(no output)` now, and the `429` is kept in the details. One aborted inside a tool already
  said `(no output)`, and one aborted while it waited to retry still reads `error` with the `429`.
  A child that finished its last run and then did not exit within 30 s
  still comes back `ok` with its note (`tests/agents_ext/test_latest_run_611.py`, through the
  real print channel). This holds for the print channel, the one the bundled runtime uses; the RPC
  channel still judges a child by its first run (Codex's real RPC child, unchanged from `main`).
- **On Linux, a delegated agent whose aelix died while the agent was starting no longer runs on
  under another process (#721, ADR-0291 limit 3 amendment).** If aelix was killed between starting
  the agent's process and the agent arming its parent-death signal, the signal was armed against
  whatever adopted the agent, init or a subreaper, and the agent kept running. Now the agent checks
  that its parent is still the aelix that started it and exits before it runs otherwise (measured
  in Linux docker under init and under a subreaper whose pid is not 1). An aelix killed just after
  that check no longer slips through either: the agent's inherited SIGTERM handler swallowed the
  parent-death signal and the agent ran (measured in Linux docker on Python 3.11, 3.12 and 3.14),
  and the check no longer loads a library between the fork and the agent starting, where a
  threaded aelix could hang (Codex's probe with a lock held on another thread, the same images;
  already so on `main`). Tests: `tests/agents_ext/test_pdeathsig_611.py` (the real kernel cases
  Linux only). macOS has no parent-death signal, as before.
- **A program that starts `aelix --mode rpc` through `RpcClient` and is cancelled before
  `start()` returns no longer leaves that child, or what it started, running (#360, ADR-0201
  amendment 2026-11-07).** `start()` spawns the child and then waits 100 ms to see whether
  it dies at once. A cancel of the task awaiting `start()` in that window raised
  `CancelledError` with the child still running and nothing left to stop it: measured on
  macOS and Linux, a real `--mode rpc` child was still alive 10 s later, and a child that
  does not read its stdin was still running, with the process it had started, after the
  program had exited. Now, once the child is spawned, every way `start()` ends other than
  returning kills the child's process group (on Windows, its job), or on macOS and Linux
  the child alone when that kill itself raises, and releases the client before the error
  reaches the caller: a cancel in that window, a cancel while the spawn itself is still
  connecting its pipes, a second cancel, a child that exits in the window
  (`RpcServerExited`, whose leftover processes and open pipe transport used to stay), and
  an error while `start()` sets up.
  Tests pin each of these by pid, the child's and, for all but the setup errors, its
  grandchild's, on macOS and Linux. Three cases stay outside it: if CPython's own pipe
  setup fails after the fork, only the child is killed; a spawn still unfinished 5 s after
  the cancel is killed when it finishes, after `start()` has raised, and if the child has
  already exited by then, what it started is left running; and on Python 3.11 and 3.12 a
  program whose `asyncio.run` returns within the first few loop turns of `start()` still
  never exits, as before, with the child killed (a CPython defect, gh-103847, fixed
  from 3.13.10 and 3.14.1; here 3.14.5 was measured and 3.13 only read). While `start()` runs, a second `start()` and every command now
  raise `RuntimeError`, and `stop()` makes `start()` give up: the child's group gets the
  hard kill (from `stop()`, or from `start()`'s abandon when the stop lands during the
  spawn), `start()` raises `RpcClientError`, and `stop()` returns once it has. A command blocked writing to a child that
  reads nothing now fails with `RPC server stopped` when `stop()` runs, as an answered one
  does, instead of a broken pipe plus asyncio's "Future exception was never retrieved". The
  rpc delegation channel, which no setting selects yet, had the same leak: a delegation
  cancelled in that window left its child alive with no registry row, so `stop_all`
  returned with it running; measured after the change, none was left on macOS or Linux.
  Still open there: a `stop` or `stop_all` that lands in that window with no cancel returns
  before the child dies (the delegation kills it when the window ends, 0.10 to 0.17 s later
  in the runs measured), and a cancel during a finished turn's shutdown leaves the child
  running (#225). Windows is covered by tests with an injected Windows API, not by a run
  there; when the job cannot be created or assigned, the kill is `taskkill /T` alone, which
  reaches only processes whose parent is still alive.
- **An OpenAI Codex prompt that failed on Python 3.13's strict certificate check is sent
  again and answered, and a certificate the machine does not trust stays unretried when an
  extension rebuilds the failed answer (#572, ADR-0128 amendment 2026-11-06).** When a
  corporate proxy's certificate fails only RFC 5280 strict checking, aelix measures that
  this machine trusts the chain and relaxes strict for the session (#184). The OpenAI and
  Anthropic requests were then retried and passed, but a Codex request was not: its error
  text matched no retry pattern, so the prompt ended in the error (exit 1 in `-p`) and the
  next one passed. Now it is sent again on a new client and answered. And an extension's
  `message_end` hook that rebuilt the failed answer (a JSON round trip) made aelix forget
  #551's "do not retry" verdict: an untrusted certificate's `Connection error.` was retried
  three times again (20 s instead of 2 s, measured in docker on Python 3.13.15). The harness
  now keeps the adapter's verdict, and the error text its classifiers read, in a record of
  its own, so a rebuilt answer is retried exactly as the original would be, and a `502` or
  a context overflow past the displayed text's 512-character cut is still seen - and, after
  a successful compaction, no longer stays in the context the prompt is sent again with. A
  hook that gives such an answer new words does not change its verdict either (the words are
  what is shown); a plain error a hook rewrites is still classified on its new words.
- **A `/` command typed while the model answers runs or says why it waits, and never reaches the
  model as text (#701, ADR-0292).** Enter on `/thinking high` mid-turn sent the line to the model as
  a steering message (Alt+Enter as a follow-up), with nothing on screen to say so. Now `/thinking`,
  `/model` and their pickers, `/settings`, `/skill`, `/tool`, `/permissions` and the read-only
  commands run at once; a new model or thinking level is used from the next message (or a retry
  of this one), and a dim line says so. `/quit` stops the answer and quits, an extension's command
  runs and an extension's panel opens at once, and a prompt template or `/skill:<name>` steers its
  expansion. `/new`, `/resume`, `/fork`, `/clone`, `/import`, `/reload`, `/compact`, `/clear`,
  `/login`, `/logout`, `/extension`, `/name <text>` and `/agents use`/`run` wait: the line stays
  in the input and the row under it says why. An unknown `/word` says "Unknown command", as at
  idle. What such a command prints lands under the answer instead of above it; a tool approval
  that opens over a picker or an extension's panel hands it back when it closes, and one that
  opens over a `/skill` or `/tool` panel whose save is still running stays up when the panel
  closes, instead of vanishing with its answer pending.
- **A `/reload` that worked says so, and a `/skill` or `/tool` save always says what it did
  for the model (#704, ADR-0284, ADR-0279).** A successful `/reload` left no line unless an
  extension changed, so a `/reload` after turning a skill off read as ignored. It now leaves
  `✓ Reloaded settings, extensions, skills, prompt templates and context files`, then what the
  model gained and lost by name (`· skills: +gamma, -alpha`) or `· no changes`; an extension
  change still has its own line under it. A panel save the session already matched — a tool an
  extension had already turned off this run, a skill another session had saved — said only
  which file it wrote; it now says `Nothing changes for the model: this session already had grep
  off.`, or that an item stays as it was in this session and why. An extension command's
  `ctx.reload()` leaves the same `✓ Reloaded …` line, a list that could not be read is named as
  not compared rather than counted as unchanged, a `/skill` save with the `read` tool off says the
  model is not shown the skill list, and the minimal REPL's `/reload` says it reloaded.
- **`\` + Enter starts a new line wherever the cursor is (#700, ADR-0121).** With the
  cursor in the middle of a line, `abc\|def` (`|` the cursor) sent the line: the backslash
  was looked for at the end of the input, and only with the cursor there. Now the `\` right
  before the cursor becomes the line break, in a draft of one line or of many, and also while
  the model is answering, when Enter would otherwise steer. `\\` and Enter still sends one
  literal backslash, and an input that only ends in `\`, with the cursor elsewhere, is sent
  as typed.
- **A delegated agent's `bash` command no longer outlives a stop on macOS (#691, ADR-0291).**
  Esc, Esc Esc, `/agents run` then Esc, quitting, and a SIGTERM to aelix in the TUI, `-p`,
  `--mode json` and `--mode rpc` stopped the delegated agent, and the parent said `aborted`, but
  the command the agent's `bash` tool was running went on with PPID 1, after aelix itself had
  exited. A long build or a command writing files kept going with nothing to say so. Now the
  command, what it started under it, and what it put in the background with `(cmd &)` while it
  was still running end with the agent. The same holds for a command an extension's `exec` is
  running in the agent. Linux kept only the `(cmd &)` one alive, and Windows is unchanged.
  - A delegated agent that closed its output but had not exited 30 s later gets a SIGTERM and 5 s
    to end. A stop within those 5 s now ends it at once, instead of after the rest of them.
  - #719 subsequently added cleanup for delegated `bash` helpers left after the
    original command finished. See the [agent guide](docs/guides/agent-profiles.md#resuming-an-agent)
    for the measured cases and the macOS escaped-helper limits.
  - Since #123, a parent's SIGKILL on macOS closes the delegated child's command inbox.
    In the [parent-death probe](docs/guides/background-jobs.md#if-aelix-itself-dies),
    the delegated child, shell and sleeper ended within 0.4 s in 10 of 10 runs in each
    of three delegation cases. The separate top-level background shell and sleeper survived.
- **A tool or hook that catches a failed `TaskGroup` no longer ends the turn with a traceback
  (#698, ADR-0290).** On Python 3.11 and 3.12 a sequential tool, a `tool_call` hook or a listener
  that used `asyncio.TaskGroup`, and caught a child's failure, ended the turn with nobody having
  cancelled anything: the TUI exited 1 with a `CancelledError` traceback and `-p` returned 1, with
  the model never asked again. The shape of a timeout in aiohttp <= 3.10.5 or async-timeout <= 4.0.2
  (#685) did the same, simulated here and not run against them. These leave Python's cancel count
  up with no cancel behind it, and #672 read that count as "this turn was cancelled". Now the count
  alone stops nothing: the turn goes on and the model answers, in the TUI and in `-p`.
  - Esc, Ctrl+C, RPC `abort`, `dispose()`, a signal and a cancel of `prompt()` still stop a turn that
    has begun, also when a tool, a hook or a listener swallows the cancel, and also after such a stale
    count. A cancel of `prompt()` that an `input` or `before_agent_start` hook swallows before the turn
    begins goes on, as it did.
  - Esc on `/agents run` no longer ends the TUI with a traceback when an extension's `input` or
    `before_agent_start` hook, or a command, left that count up earlier in the session, which lasted
    to the end of it: the delegation stops and the next line works. A tool waiting on a shared model
    catalog refresh that ends cancelled no longer stops its turn on such a count.
  - A tool that calls `uncancel()` no longer takes a stop back: the batch stops after it. Under
    `aelix_agent_core.Agent` or a direct `agent_loop` it still does.
  - `Agent` and a direct `agent_loop` caller stop on a cancel the loop sees. Whatever runs on the
    caller's task and swallows a cancel goes on there, as before #672, on both paths, an unknown tool's
    `tool_execution_end` included. On the parallel path what runs on a call's own task stops the batch,
    because the wait hands the cancel on. A direct caller that wants otherwise passes the new
    `AgentLoopConfig.cancel_requested`. A stale count or an old swallowed cancel on the caller's task
    no longer costs its next prompt.
- **Esc and Ctrl+C stop a compaction (#347, ADR-0023, ADR-0286).** During a context
  compaction the row said `esc to cancel` and the key did nothing until the summary came
  back; `/compact` had no hint, ignored both keys and saved the summary. Now any abort stops
  a running compaction at once, the threshold and overflow ones and `/compact` alike: Esc,
  Ctrl+C, RPC `abort`, a signal and quitting. The summary request's connection is dropped, so
  nothing keeps spending, and no compaction is written.
  - `/compact` shows the row's `esc to cancel` and ends with a calm `Compaction cancelled.`
    An automatic one ends with `Auto-compaction cancelled`, and what follows it is as
    before: after an overflow your message comes back to the input box, and after a
    threshold compaction the answer stays and the next turn's check compacts again.
  - RPC `compact` answers an error, `Compaction cancelled`, and `compaction_end` says
    `aborted: true` with no message, for a manual compaction too. Sent to an idle harness,
    `abort` does not cancel the `compact` after it. A signal or stdin closing stops it too,
    so a script that pipes one `compact` in has to keep stdin open until the response.
  - A `session_before_compact` handler is not cut: the abort takes effect when it returns,
    and no request follows it, so one that parks holds the compaction, as it did. So does a
    `session_compact` handler parked after the write, whose row still says `esc to cancel`. A
    summary already back when the abort lands writes nothing, and its cost is spent. Once
    its write has begun an entry stands, and `compaction_end` says how it ended: a success,
    or a later failure in its own words. A line entered during `/compact` goes to the model
    after the key, and `Ctrl+D` is inert while it runs, as in a turn. A summary request re-sent after a failure says `Esc to
    interrupt` under a turn or a `/compact`, and a branch summary's request is cut the same
    way, which `navigate_tree` reports as `cancelled`.
  - An abort during a summary's retry wait, or landing as its request fails, ends as
    `Compaction cancelled` where it raised the request's failure. `abort_retry()` still only
    stops retrying, and an extension's `ctx.abort()` still cuts no request in flight (#545),
    though no request follows it now and nothing is written.

- **Ctrl+C while an extension's `setup()` runs at launch ends aelix with one line
  (#685, ADR-0284).** It ended with a traceback in `-p`, `--mode json`, `--mode
  rpc` and the TUI: #664's "aelix: interrupted while the extension … was
  running its setup()" came only when the extension raised `KeyboardInterrupt`
  itself. A Ctrl+C during an extension's import or `setup()` — one that waits
  (`await`) or one that blocks (`time.sleep`), also one that fails after it —
  now prints that line and exits 130, and the extensions after it are not
  loaded. One that lands between two extensions says "aelix: interrupted while
  loading extensions". A `setup()` that blocks forever is not stopped by the
  first Ctrl+C; the second ends it the same way. aelix goes by the cancel itself
  — one still pending after the step, or one the step's error was raised
  over — not by Python's count of cancel requests, which a `TaskGroup` on 3.11
  and 3.12 leaves raised when one of its tasks fails after its body finished,
  and a timeout in aiohttp <= 3.10.5 or async-timeout <= 4.0.2 leaves raised on
  any Python; such an extension loads, or records its load error, as it did. So
  a `setup()` that catches the Ctrl+C (`except asyncio.CancelledError`) and
  returns, or raises a `TimeoutError`, is not seen: the load and the run go on,
  as before.

- **Ctrl+C during an extension's `setup()` at launch ends aelix with one line
  when an extension loaded earlier left the main task's cancel count up (#712,
  ADR-0284).** On 3.11 and 3.12 an `asyncio.TaskGroup` one of whose tasks failed
  after its body, caught or not, leaves that count one up (a CPython bug fixed in
  3.13), and on any Python so does a `setup()` that swallowed a cancel of its own
  task. A Ctrl+C during a later extension's `setup()` then ended `-p` and the TUI
  in a `CancelledError` traceback and exit 1, instead of "aelix: interrupted
  while the extension … was running its setup()" and exit 130: Python reports the
  Ctrl+C as that left-over cancel. It now prints the line and exits 130. Measured
  on macOS with a real SIGINT 0.5–0.6 s into a later `setup()` that holds the
  loop for 3 s: after a `TaskGroup`, caught or not, on 3.11.15 and 3.12.13 (3.14.5
  printed the line before too); after a swallowed cancel on 3.11.15, 3.12.13,
  3.13.13 and 3.14.5; in `-p`, and in the TUI after a `TaskGroup` on 3.11 and a
  swallowed cancel on 3.14. A `CancelledError` an extension raises itself, with
  no Ctrl+C, still ends in a traceback and exit 1. A Ctrl+C later in a run after
  such a `TaskGroup`, while the model answers (#620), is unchanged: on 3.11 and
  3.12 it still ends in a `CancelledError` traceback and exit 1.

- **An `-e` extension that failed to load says so in `/extension` (#683,
  ADR-0284).** Its row read `-e` and "Locked on: loaded by -e for this run", and
  its load error was nowhere in the panel, while a failed global extension read
  `failed` with the error under the list. A failed `-e` row now reads `failed`,
  and its line says "Locked on: loaded by -e for this run · failed to load:
  RuntimeError: …" (or `SystemExit: …`), in red; so does any other locked row
  that failed to load.

- **An extension's management modal takes the keys (#671, ADR-0108).** The modal
  `/<command>` opens for an extension's `management-modal` descriptor received
  no key at all: Esc and Ctrl+C did not close it, its number keys never sent the
  action to the extension (`plugin_action`), and what you typed went into the
  input line the modal hides — Enter sent it to the model, and the modal stayed
  on screen until another dialog replaced it. Esc and Ctrl+C now close it and the
  input comes back, `1`–`9` close it and send that action (asking first when the
  action has a `confirm`), Enter and other typing do nothing while it is open,
  and its hint line ends in `[Esc] close`. Under this modal and every other
  dialog, the keys that act on the input line — Alt+Enter, Ctrl+D, Tab,
  Ctrl+Space, Alt+Up, Ctrl+G, Ctrl+V, a paste — no longer reach the hidden one
  (Alt+Enter queued it for the model, Ctrl+D quit aelix), and a large paste into
  an editor dialog arrives as pasted instead of as "[Pasted text #1 …]". Ctrl+C
  twice still quits from under a dialog that does not take Ctrl+C itself (an
  extension's `custom()` overlay), and leaves the hidden line as it was. A key
  handled in the moment a dialog opens, before it is first drawn, no longer
  leaves that dialog deaf to its own keys until it closes.

- **A steering or follow-up line shows up in the transcript where the model read
  it (#668, ADR-0287, ADR-0119).** A line sent with Enter (steer) or `Alt+Enter`
  (follow-up) while the model was answering was echoed at once, so it landed in
  the middle of the answer still streaming — or above a short answer — although
  the model only read it after the answer, and the session recorded it there.
  It now waits under the answer as `Steering: …` / `Follow-up: …` (with the
  `!` commands run during the turn) and moves into the transcript when the model
  takes it: after the answer, or after a tool's result. Steering lines are listed
  first, the order the model takes them, with a blank row above them and
  `↳ Alt+Up to edit all queued messages` under them while the screen has a row
  to spare for each: on a terminal too short for the whole answer still
  streaming, its newest lines keep those rows. `Alt+Up` and `Esc` take queued
  lines back out of that list along with the queue.

- **While aelix is stopped, a `!` line says it will be refused, and a refused one
  shows its command (#682, ADR-0289).** After a `/reload` whose rebuild and
  restore both failed, every `!` line is refused, but the row under a `!` line
  still said "Enter runs it · the model sees the output"; it now says "aelix is
  stopped · Enter is refused until /reload succeeds", and a narrow terminal keeps
  at least "aelix is stopped". Enter on a `!` line printed
  only "✖ aelix is stopped …", with the command nowhere on screen; the command
  is now shown above it. A `!` refused while a `/reload` ran waited under the
  output of a `!` held for the stop and reached the transcript only after the
  `/reload` that ended the stop, under "aelix is running again"; it now goes to
  the transcript once that `/reload` is over, and the held one keeps waiting.

- **The `@` file menu no longer opens on a `!` line (#670, ADR-0287).** On a line
  the input draws in shell mode, `!cat @READ` + Tab put `@README.md` into the
  command, which then ran `cat @README.md` and failed with "No such file or
  directory" — and that failure reached the model. The shell gets `@path` as
  literal text, which is why shell mode already left it uncoloured; the menu now
  stays closed there too, as you type and on Tab. A prompt line completes as
  before.

- **A long paste whose first line is a slash command is sent to the model, not run
  (#667, ADR-0287).** A paste of 6 or more lines (or 1000 or more characters) is
  shown as `[Pasted text #1 +N lines]`, but Enter read the pasted text as a
  command: a paste whose first line was `/quit` closed aelix, `/new` started a new
  session, `/clear` wiped the transcript, `/export` wrote a file named after the
  pasted lines, `/name` named the session after them, an extension command or a
  template ran with the pasted lines as its argument, and a stack trace beginning
  `/Users/…` was dropped as "Unknown command". A line that begins with a long
  paste is now a prompt whatever the paste begins with, as it is drawn — the
  rule a paste beginning with `!` already followed. A command you type before a
  paste (`/name [Pasted text #1 +7 lines]`) still takes the paste as its
  argument, and a short paste is still inserted as typed text.
- **A tool's result now carries the tool's name (#686).** Google's `functionResponse.name` went
  out empty for every result a tool produced, and a Gemini model gets no id on it either, so
  nothing said which call a response answered. An OpenAI-compatible provider marked
  `requires_tool_result_name` got no `name` at all. Every result is now named after its call,
  a result kept or cut by a stop included, and a session saved before this goes out named from
  the matching call, the file left as it is. A session saved from now on also replays an
  extension's `tool-renderer-desc` view on `--continue` and `/resume`, as it drew live. How the
  real Gemini API took the empty name was not measured: there is no Google key here (#61).
- **A tool you stop now gets a result that says so, with what it printed (#673, ADR-0290).**
  `bash` killed by Esc left no result at all: the next request told the model `No result
  provided`, exactly what a call that never began reads, so it could not know the command had
  been stopped and may have partly run, and what it had printed was gone. Now the next request
  says `Command aborted: the user stopped the turn while it ran, so it may have partly run.`
  under the output so far, truncated like any other, and so does the card, unless the output is
  long enough to fold, when the stop line folds with it and `✖ Operation aborted` still shows.
  Any other tool reads `Cancelled: the user stopped the turn while this tool ran, so it may have
  partly run.` `No result provided` now means that a call never began, or that a hook failed on it.
  - Esc on an output flood stays instant. Past 4 MiB the result holds the end of the output and
    says its lines were not counted, and the whole of it goes to the full-output file in the
    background, as the raw bytes.
  - A command's own `setsid` child outlives the stop, as it did.
  - The tool's card ends and `tool_execution_end` goes out, which it never did on a stop.
  - An extension's tool can say what it got done by raising `aelix_ai.tools.ToolCancelled`
    in place of the cancel. See "Writing a tool that can be stopped" in the tools guide.
  - `tool_result` handlers run on a stopped call, with `is_error` true, so redaction still
    applies. If one raises, the model gets the plain text and none of the output, unless it was
    registered with `error_mode="continue"`, which leaves the output as it is, as for a finished
    call.
  - A tool raising `CancelledError` when nothing cancelled it is now a tool error and the turn
    goes on. It used to end the turn and exit the TUI with a traceback.
- **Stopping a turn keeps the results of the tools that finished (#672, ADR-0290).** With
  `read` and `ls` finished and `grep` still running, Esc used to lose all three: the file
  had none of them and the next request told the model each had failed with `No result
  provided`, though `read`'s output was on your screen. Now every tool of the batch that
  finished keeps its real result, in the order the model asked for them, in the next request
  and in the session when you reopen it. This holds for Esc, Ctrl+C, RPC `abort`, a signal
  and quitting.
  - A second Esc leaves even if an extension's hook is holding a result, at the cost of that
    one result, or holding the turn's end. It also stops waiting for a tool of a parallel batch
    that ignored the first, which reads as stopped. A sequential tool that ignores every cancel
    still holds the turn.
  - A tool that catches the cancel and returns no longer lets the turn go on: a later write in
    the batch stays unstarted and no further request goes out. A tool that also calls
    `uncancel()` takes the cancel back, and a sequential batch goes on.
  - When an extension's `tool_result` hook fails, the batch's other tools end and keep their
    results first.
  - One SIGTERM still ends the process if a hook is holding a stopped tool, in about two
    seconds, at the cost of the result it held. A tool's async cleanup gets those two seconds
    as well, and a longer one is cut.
  - A process that is killed outright still writes nothing.

- **An RPC `abort` sent together with `new_session`, `switch_session`, `fork`
  or `clone` gives the cancelled prompt back (#684, ADR-0286).** RPC runs each
  command at once, so the session change started while the aborted turn was
  still ending and took it apart with an abort of its own, which keeps the
  input: no `input_withdrawn` came, the session left behind ended with the
  cancelled prompt, and a `clone` copied it. The session change now waits for
  that turn to give its input back first. Sent after the `abort` response, or
  in the TUI, where `/new` is read only once the prompt is back, it already
  worked. An `abort` (or Esc) that lands while the prompt is accepted but its
  turn has not started yet — an extension's `input` or `before_agent_start`
  handler still running — was dropped when the turn started, so the prompt went
  to the model anyway and a session change waited for the whole answer; that
  turn now ends as it starts, gives the prompt back and sends nothing. An
  extension's `ctx.abort()` or `ctx.shutdown()` made there, and a quit or a
  SIGTERM at that moment, now end it before any request too, but keep the
  prompt on the session, unanswered. A session change with no `abort` at that
  moment no longer waits for an answer either: the prompt stays on the session
  left behind, unanswered.

- **A steering or follow-up message waiting in the queue is no longer lost on
  `/reload` or a session change (#681, ADR-0286, ADR-0289).** Lines you queue
  stay queued when the turn they waited for ends in an error, and RPC
  `steer`/`follow_up` queue while nothing runs. A `/reload` (RPC
  `resources/reload`, an extension's `ctx.reload()`) dropped them —
  `pendingMessageCount` went from 1 to 0 and they never reached the model — and
  so did `/new`, `/resume`, `/fork`, `/clone`, `/import` and their RPC commands,
  though each line had been answered `success: true`, with no word to the host.
  A `/reload` now keeps them queued, as pi's does, and the next turn takes them;
  so does a failed `/reload` that kept the session. A session change gives them
  back as Esc does: in the TUI they return to the input box, and RPC sends
  `input_withdrawn` with the lines and `prompt_withdrawn: false` — with them a
  prompt whose turn was cancelled before it was sent, and a line an extension
  queued while the old session was taken apart. A custom message an extension
  queued for the next turn goes with the session left behind, as in pi. When
  one change gives back twice — lines you queued, then a line a
  `session_shutdown` handler queued — the TUI input box shows the handler's
  line first; RPC sends them in order, as two events.

- **`/reload` keeps the model and thinking level you are on (#679, ADR-0239,
  ADR-0289).** A `/reload` that succeeded put the thinking level back to `off`
  (or `--thinking`'s level), dropping a `/thinking` choice and the settings
  `defaultThinkingLevel`, and in a run launched with `--model` (or `--provider`,
  `--api-key`, an agent profile's model) it put the model back to that one,
  dropping a `/model` choice. The TUI footer kept showing your choice until the
  next answer ended, so the change showed only in the request. `/reload` now
  keeps both, as pi's does, and writes no model or level entry, and the footer
  is repainted as the reload ends; RPC `resources/reload` and an extension's
  `ctx.reload()` do the same. A session held on a placeholder because its launch model's
  provider was registered late (ADR-0250) is the exception: there the reload
  resolves the launch model again, as before. A provider a reloaded extension
  now registers is used once you pick it with `/model`, or by the next `/new`.

- **A `/new`, `/fork`, `/clone` or `/import` that fails no longer leaves a new
  session file behind (#680, ADR-0289).** Each one made its session file before
  building the session for it. When that build failed and aelix said "stayed on
  this session", the file stayed — the newest in the folder, so `aelix -c`
  opened it (an empty conversation after `/new`, a copy after `/clone`) instead
  of the session you were still on, and `/resume` listed it. The file a failed
  swap made is now removed, whether aelix kept the session or stopped, and
  before its lock is let go; an `/import` over a session that was already there
  leaves that session. So is the file of a swap that could not take its lock at
  all (an unusable `.jsonl.lock` beside it); one another terminal opened first
  stays theirs. On Windows a delete refused because something holds the new
  file for a moment is retried for about a second; one that still fails is
  logged and the file stays. A `/resume` that forked a session open in another
  terminal, RPC `new_session`, `fork` and `clone`, and an extension's
  `ctx.new_session()` and `ctx.fork()` do the same.

- **An extension that calls `sys.exit()` no longer ends aelix (#664).** A
  `setup()` (or the import of an extension's module) that raised `SystemExit`
  went past the loader: `aelix -p` ended with no output at all and exit 1, the
  TUI never drew, and a `/reload` closed it. It is now that extension's load
  error like any other — `Warning: extension load: … error='SystemExit:
  sys.exit(1)'` at launch (a `sys.exit("message")` says `SystemExit: message`),
  "✖ flip.py failed to load: SystemExit: sys.exit(1) (see /extension)" after
  `/reload`, `/new`, `/resume` or `/fork` — and the other extensions load. A
  `KeyboardInterrupt` there (Ctrl+C during a slow `setup()`, or the extension
  raising one) still ends aelix, but with one line naming the extension instead
  of a traceback — the extension that was interrupted, also when another
  extension's `setup()` was loading it.

- **A `/reload` that fails no longer leaves aelix running without its safety
  checks (#663, ADR-0289).** `/reload` takes the running session apart before it
  builds the new one. When re-reading the settings or the build then failed, the
  session kept running on the taken-apart harness: the model's commands ran with
  no approval dialog and no Guardrail (an `rm -rf` was not refused), while the
  line said "nothing applied". RPC `resources/reload`, an extension's
  `ctx.reload()`, and a `/new`, `/resume`, `/fork`, `/clone` or `/import` whose
  build failed did the same. aelix now builds the session again on the settings
  it was running with — on the model, tools and thinking level it ran with,
  keeping any setting changed meanwhile — and says "kept the previous settings".
  If that fails too, it stops: prompts, `!` lines, tool calls, steering and
  follow-up messages, RPC `bash` and `/agents run` are refused with "aelix is
  stopped until /reload succeeds" until a `/reload` (or `/new`) works, and the
  line then says "aelix is running again". A `!` typed during a turn or a
  command, or queued with Alt+Enter, is refused in its own block, and the output
  of one that ran before the stop reaches the model after the `/reload` that
  ends it (the pending area says it is held; quitting first loses it). A `!` or
  `/agents run` while a reload or session change is still running says that,
  not "aelix is stopped". Two reloads or session changes no
  longer run at once — the second waits for the first, and one started from
  inside the first is refused — and an RPC `prompt` sent while `new_session`
  rebuilds is refused instead of running on the session being taken apart. A
  failed `/reload` no longer leaves half-read settings behind, so `/new` after
  it works, and with `AELIX_RELOAD_REBUILD=0` a `/reload` that raises says so
  instead of closing the TUI.

- **The `/` menu lists your skills and prompt templates (#508, ADR-0279 D12).**
  `/skill:<name>` and `/<template>` ran, but typing `/` never offered them:
  `/sk` showed only `/skill`, and `/skill:` and `/zz` showed nothing, so skills
  looked like they did not work. The menu now lists every enabled skill as
  `skill:<name>`, its description led by where it came from (`[project]`,
  `[global]`, `[bundled]`, `[--skill]`), and every prompt template as `<name>`,
  in pi's order: built-in commands, templates, extension commands, skills. A
  skill is found by its name alone too (`/pdf` offers `skill:pdf-tools`). The
  list is read at every key, so `/reload` and the `/skill` panel show at once.
  A skill that is off is not offered (it would only say it is off), none is
  while `enableSkillCommands` is off, and a template is not offered under a name
  a command or an extension's panel takes, since that runs instead; an
  extension's command route no longer stands in for the template or command
  that runs under its name, so a row's description is what Enter runs (a
  command route with nothing behind it still says Unknown command).
  Descriptions are one row, control characters shown by name, cut to the menu's
  width, and a long name is cut at 30 cells as pi's is (a third of the width
  under 90 columns), so one long skill name no longer leaves every
  description a few cells wide. `/tools`, `/skills`, `/exit` and `/rename` are
  offered as rows of their own ("Same as /tool"), and `/help` lists them beside
  their commands (`/tool, /tools`); before, neither said they existed. The
  `/skill` panel says how to run a skill (`/skill:<name>`), and so does the
  plain skill list shown where there is no panel.

- **`/reload` no longer prints an extension's load error over the input, and
  `/extension` no longer shows the extensions of the launch after it (#25,
  ADR-0284).** A `setup()` that raised printed `Warning: extension load: …` raw
  onto the input row, inside an open panel, and `/extension` kept showing the
  extension with `✓` because it read a copy taken at start. `/reload` now leaves
  one transcript line naming what failed — a manifest that no longer parses
  included — and `/extension` reads what the latest build loaded; `/new`,
  `/fork` and `/resume` say it below their banner instead of over the input. A `/reload` that raises no longer escapes (an
  extension's `sys.exit` or `KeyboardInterrupt` still did until #664): it says what
  runs after it (which later step failed, or — since #663 — that the previous
  settings were kept or that aelix stopped), and `/extension` shows it until a
  build succeeds. A
  manifest pack that waits for its first command and then fails to start is
  shown as failed instead of loaded.

- **The input, status line and footer go back to the bottom of the terminal
  when a dialog closes (#632, ADR-0280).** A dialog that opens above the input —
  `/model`, `/settings`, `/scoped-models`, `/extension`, the delegation consent
  dialog, a tool approval — scrolls the terminal up when it is taller than the
  rows below the input. When it closed, the input and footer stayed where the
  dialog had been, and the rows below the footer were empty until enough new
  output pushed them down: 9 rows after `/model`, 13 after `/settings`, 11
  after the consent dialog, at 80x24, 80x30 and 120x40 alike. Once the
  transcript has filled the screen, the input and footer now stay on the last
  rows, and those rows sit as a blank band above the input that the next
  output fills. The same holds after a resize, and when the working row goes
  away at the end of a turn. A session whose screen is not full yet looks as
  before, and so does one where only a tall draft reached the bottom. On a
  terminal with synchronized output (CSI 2026) the status line and footer no
  longer blink out for a moment after each block of output while the input is
  at the bottom, as long as the terminal answers aelix's cursor-position query
  within a tenth of a second. On one without it, such as macOS Terminal.app,
  the input, the footer and any open dialog disappear for a moment after each
  block of output instead of jumping up into the band while a band is open. On
  a slower link, where that answer takes longer than a tenth of a second, the
  input and any open dialog sit up in the band without the footer until the
  answer comes, as they did before this change; on a terminal without
  synchronized output they first disappear for about a tenth of a second. There
  a reply whose first text arrives within a tenth of a second of Enter is also
  shown up to one round trip later (answers 0.5 s late, no synchronized
  output: 27 → 505 ms). A terminal that stops answering that query gets the
  old layout back for the session.
  The first frame after `/clear`, `/new` and `/resume` is now drawn whole; it
  used to show the input without its `❯` and no footer, and on a legacy Windows
  console it no longer prints the clear as text. The `/settings` row "Clear on
  shrink" still does nothing, and its help no longer says it clears the
  scrollback.
- **A delegation whose text holds half of a character or a NUL is refused
  before it costs anything, and the turn goes on (#627, ADR-0277 amendment
  2026-10-31).** A tool call's JSON can carry half of an emoji (`"\ud83d"`) or
  a NUL (`"\u0000"`), and no child can be handed either. Half a character in
  an `agent` task used to end the whole turn: `-p` exited 1 and the model
  never read a result. A NUL was approved and admitted, cost a delegation of
  the prompt's budget, wrote the run's records and a child session file, and
  then told the model only `Error: embedded null byte`. Now the parser refuses
  either one in `profile`, `task`, every task of a parallel or chain call,
  `cwd` and a resume's `id`, before any dialog, budget, record or file. The
  model reads which argument held what and what to send instead, and the turn
  continues. `/agents run` and an RPC client's `agents/run` refuse such a task
  the same way, before they look the profile up, so a project profile's
  confirmation is no longer asked first. An agent profile whose values or body
  hold either one no longer loads (`/agents list` says which key): a `model:`
  holding a NUL used to be approved, charged and recorded before the launch
  failed. A pair a profile escapes as JSON does (`"\ud83d\ude42"`) is read as
  the one character it spells. In a chain, a previous step's summary that
  holds either one is passed on with U+FFFD, the replacement character, in its
  place, so the chain still runs. CJK, emoji and combining marks pass as
  before.
- **A resumed agent gets its instruction on an upstream that writes tool
  arguments in the schema's order (#634, ADR-0277 amendment 2026-10-31).** On
  OpenRouter, the Ionstream upstream of `deepseek/deepseek-v4.1-flash-1017`
  writes a call's keys only in the order the tool declares them. The `agent`
  tool declared `task` before `action` and `id`, and a resume is written
  `action`, `id`, then `task`, so every `agent(action="resume")` arrived
  without its instruction and was refused with `needs 'task'`, while the model
  was sure it had written one. In five runs through aelix pinned to Ionstream,
  47 resume calls were refused that way and each run gave up and delegated
  anew. The tool now declares `action` and `id` right after `profile`, and in
  five more runs every resume carried its instruction and continued the agent.
  A resume that does arrive without `task` is now told so, and to send the call
  once more and then start a fresh delegation instead.
- **A model stream that ends before its last event is retried, and the ChatGPT
  (Codex) stream reads CRLF (#597, PR #614 by mikemikimike, ADR-0128
  amendment 2026-10-28).** A stream from OpenAI, Copilot, opencode, Cloudflare
  AI Gateway or ChatGPT that ended without its terminal event failed the turn
  with `OpenAI Responses stream ended before a terminal response event`. It is
  now retried like a dropped connection: up to 3 times, after 2, 4 and 8 s.
  The Codex adapter also read a stream whose lines end in CRLF, which is valid
  SSE and which a proxy may send, as no events at all. That ended in the same
  error, and the stream is now read.
- **The update notice's install command now installs the release it names
  (#386, ADR-0230 amendment 2026-10-27).** For an `install.sh` install the
  notice printed `AELIX_VERSION=<tag> curl … | sh`. That pin goes to `curl`
  and never reaches the installer. Run as shown and asked for
  `v0.1.0-beta.1`, the line resolved the newest release, installed `0.1.0b2`
  and exited 0. It now prints `curl -fsSL …/install.sh | env
  AELIX_VERSION=<tag> sh`, with `env` so csh and tcsh take it too. A Windows
  install made by `install.ps1` was told the same POSIX line, because both
  installers leave the same uv receipt. It now gets
  `powershell -ExecutionPolicy Bypass -c "Set-Item env:AELIX_VERSION '<tag>'; irm …/install.ps1 | iex"`,
  which runs from `cmd.exe` and from PowerShell and installs the pinned tag.
  The notice also stopped hard-wrapping the line. At 80 columns it printed the
  line in pieces, and the PowerShell line broke at 120 as well. A copy of what
  was on screen was then not one command, and a pasted `… | env` piece printed
  the environment. Now the terminal wraps the line, and a copy gives back the
  whole command. A feed tag that cannot sit in a command unquoted gets the
  release link and no command.
- **A launch with no thinking level, or a resumed `off` session, no longer
  fails on OpenAI's o-series (#397, ADR-0264 and ADR-0239 amendments
  2026-10-26).** On a model that cannot switch reasoning off, a level fitted
  to the model starts at the lowest level the model offers, and for the
  o-series the catalog still offered `minimal`, which OpenAI refuses:
  OpenRouter's `openai/o3` with no `--thinking` answered 400 "Unsupported
  value: 'minimal' is not supported with the 'o3-2025-04-16' model", and in
  RPC mode the first prompt did too. Now it answers at `low`, RPC `get_state`
  says `low`, and `/thinking` lists `low`, `medium` and `high`. The catalog
  hides the levels below the lowest one the model's effort list names on 83
  rows that hide `off` (95 levels): OpenAI models whose effort list starts
  above `minimal` - the o-series, codex, `gpt-5.1`-and-later and `-pro` rows,
  Copilot's `gpt-5` rows and `gpt-6-astra` - on `openai`,
  `azure-openai-responses`, `cloudflare-ai-gateway`, `opencode` and
  `github-copilot`, and OpenRouter's
  `openai/o1`, `o3`, `o3-mini`, `o3-pro` and `o4-mini`.
  `scripts/refresh_catalog.py` derives them, so the next fold-back keeps them.
  OpenRouter's other rows keep `minimal`, which every other live row #507
  changed accepted (61 of 64; the three that refused are the `o3` rows
  above). The `chat-latest` rows on `openai` and `azure-openai-responses`
  still start at `minimal`: no source the rule reads lists their efforts
  (models.dev's `302ai` lists only `medium`, so `minimal` likely fails there,
  unmeasured). An explicit `--thinking off` (and a launch profile's
  `thinking: "off"`) is unchanged: on OpenAI and OpenRouter it sends no
  reasoning field and the model reasons at its default. Not measured:
  OpenAI's own API (no credits), Azure (no adapter in this build),
  Cloudflare, opencode and Copilot.

- **Thinking off is no longer sent as `effort: "none"` to models that refuse
  it (#507, ADR-0264 amendment 2026-10-26).** On OpenRouter and the OpenAI
  Responses APIs, a model whose catalog row did not say how to turn reasoning
  off was sent `reasoning.effort: "none"` for off, and models that take no
  `none` answered 400. Measured on OpenRouter with `--thinking off`:
  `openai/gpt-5-mini`, `openai/gpt-5-nano`, `openai/gpt-oss-20b`,
  `google/gemini-2.5-pro` and `z-ai/glm-5.3-flash` answered "Reasoning is
  mandatory for this endpoint and cannot be disabled", and now reply; an off
  session on `gpt-5-nano` answers three turns and compacts where every turn
  and the compaction failed before. A session at off now sends no reasoning
  field there, so the model reasons at its default. 91 shipped rows carry
  `off: null` - 72 OpenRouter rows marked reasoning-mandatory, the o-series on
  `openai` and `cloudflare-ai-gateway`, `openai/gpt-realtime-2.1`,
  `opencode/gpt-5.3-codex-spark`, and the six `azure-openai-responses` rows
  for when that provider has an adapter - and `openai/gpt-6-astra`'s
  `"off": "none"` is now `null`; `/thinking` no longer offers off on them.
  `scripts/refresh_catalog.py` derives these from OpenRouter's
  `reasoning.mandatory` and models.dev's effort lists, as it already did for
  new rows, so the next fold-back keeps them; `--apply --off-only` writes only
  them, and the publish job reports one `main` has not committed. In the #507
  probe, OpenRouter's `openai/o3` returned 400 for the fitted `minimal` level.
  #397 subsequently fixed this case: a fresh or resumed `off` session on that
  row fits to `low` (`tests/test_off_floor_397.py`). The #507 probe covered OpenRouter.

- **Automatic compaction keeps working after a session's first compaction
  (#565, ADR-0176 amendment 2026-10-22).** The guards that keep an answer from
  before a compaction from triggering another compared the answer's time in
  seconds, as aelix stamps it, with the compaction's time in milliseconds, so
  every later answer read as older than the compaction: neither the threshold
  compaction nor the compact-and-retry of a request refused as too long ran
  again in that session, and a long conversation went on to fail every turn
  with `prompt is too long`. Measured with the real `aelix -p -c` and a local
  server, every answer reporting 190000 of a 200000 window: a compaction at
  turn 2 and none at turns 3 to 5; after a first compaction, a request refused
  as too long exited 1 with nothing compacted. Now both times are read in
  milliseconds, as pi keeps them: turns 2 to 5 each compact, and the refused
  request is compacted and sent again. Sessions saved before keep their
  timestamps and compact again when reopened.

- **The corporate-CA advice no longer reads as "edit certifi's own certificate
  file": its last line now says to use a copy of it with the CA appended (#556,
  ADR-0195 amendment 2026-10-22).** The advice for a certificate from an issuer
  this machine does not trust ended with ``or append the corporate CA to the
  bundle printed by `python -m certifi`, then retry.`` That command prints the
  path of the `cacert.pem` inside the installed certifi package, so the line
  read as "add the CA to that file" - which the TLS guide warns against,
  because reinstalling or upgrading certifi replaces the file and the failure
  comes back weeks later with no clue (measured: a CA appended there was gone
  after `uv pip install --reinstall certifi`). On macOS, Windows and every
  system but Linux, where the example above it already points at `~/.aelix/ca-bundle.pem`, the line now
  says what that file is: ``where ca-bundle.pem is a copy of the bundle
  `python -m certifi` prints with the corporate CA appended (not certifi's own
  file, which an upgrade silently reverts), then retry.`` On Linux, whose
  example is the system's own bundle, the copy is offered as the alternative
  (`or at a copy of …`). The example for each platform is unchanged, and the
  advice still fits the TUI whole. The TLS guide's recipe sentence now says
  "make a copy" the same way. Following the new line in zsh on macOS - the
  guide's `cat … > ~/.aelix/ca-bundle.pem`, then the printed `export` line -
  reached a server whose certificate the probe CA signed, and certifi's own
  file was unchanged.

- **aelix no longer retries a request whose certificate this machine does not
  trust, and the TUI shows the TLS advice once, not five times (#551, ADR-0128
  amendment 2026-10-22).** The OpenAI and Anthropic SDKs report a
  failed certificate check as `Connection error.`, which is in the automatic
  retry's pattern, so one prompt behind a corporate proxy's private CA sent 4
  attempts (12 TLS handshakes with the SDKs' own retries) over 20 s, and the TUI
  printed `✖ Connection error. …` and the 7-line advice after each attempt, the
  last as `✖ Retry failed: …`. Every attempt checked the same certificate
  against the same trust store. Now aelix does not send a failure that gets the
  TLS advice again: one prompt is 3 handshakes and about 2 s - the request and
  the OpenAI or Anthropic SDK's own 2 connection retries inside it, which still
  run (`anthropic-messages`, `openai-completions` and `openai-responses` 3 each,
  Gemini 1; measured on macOS with a local self-signed server, `-p`, `--mode
  json` and the TUI, and with truststore blocked). The same holds for a compaction's or branch summary's
  summary request, a stored `/login` subscription's token refresh that fails
  the check (it is no longer "could not be reached"), the GitHub Copilot sign-in's polling (it
  stops at once instead of after 6 polls) and the OpenAI Codex adapter's
  connection retries (1 attempt instead of 4). A `502`, a refused connection
  and a timeout are retried as before, and so is the one certificate failure a
  retry can pass: the request that failed on Python 3.13's strict checking
  just before `aelix` relaxed it for the session (measured on 3.13.13: one
  retry, answered). pi retries this failure; aelix diverges knowingly. Still
  retried (follow-ups): the SDKs' own two connection retries inside the one
  request, above, and a failure whose message an extension rebuilds in
  `message_end`.

- **A request the provider refused as too long that compaction could not
  recover now fails visibly: `-p` writes the provider's error and exits 1, and
  `--mode json` exits 1 (#391, ADR-0176 amendment 2026-10-22).** The overflow
  recovery takes the failed answer out of the conversation before it compacts,
  so that the request it sends again does not carry it. When nothing was sent
  again - nothing to compact yet (the session's first turn), a summary that
  failed or was refused, an extension that cancelled the compaction, an abort
  during it - the answer stayed out, while the session file kept it. Measured
  on the base with the real CLI and a local server that refuses the request as
  `prompt is too long`: `-p` exited 0 with nothing on stdout or stderr (after a
  failed summary, only #546's `Context overflow recovery failed: …` line),
  `--mode json` exited 0, rpc `get_messages` ended on the prompt and
  `get_last_assistant_text` answered the previous turn's text. Now the failed
  answer is put back: `-p` writes the provider's error to stderr (after that
  line when the compaction failed) and exits 1, `--mode json` exits 1 with a
  clean stderr, and rpc ends on it. A turn the compaction did recover is sent
  again and answers as before. The TUI already drew the error, and still does.
  pi leaves the answer out. A refused request that the compaction could not
  recover is not compacted a second time in the same prompt: the threshold check
  after it passes over the overflow, as pi's does (with the answer back, it had
  estimated the long prompt past the threshold and run a second summary at once).
  Not changed: a retry wait that is cancelled
  (Esc, rpc `abort_retry`) drops a retriable error the same way, as in pi.

- **A turn that succeeded is no longer turned into an error when the automatic
  compaction after it fails: `-p` prints the answer and exits 0, and the failure
  is reported as pi reports it (#546, ADR-0126 amendment 2026-10-22).** When the
  conversation passed the compaction threshold after a good answer and the
  summary request then failed - a `502` past its retries, a model that refuses
  it (the 400 of #506), an auth callback that raised - or an extension's
  `session_before_compact` cancelled it, the error was raised out of the
  prompt. Measured on the base with the real CLI and a local server: `-p`
  printed `Error code: 502 - …` (or `Compaction cancelled`) instead of the
  answer and exited 1, `--mode json` exited 1 too, rpc logged `[rpc] prompt
  task failed`, and the TUI drew the error after the answer; an extension that
  cancels automatic compaction failed every turn past the threshold. Now the
  turn keeps its answer and the conversation stays as it was (the next turn
  past the threshold tries again). The `compaction_end` event says what failed
  in pi's words, `Auto-compaction failed: <reason>` (`Context overflow recovery
  failed: <reason>` when a request refused as too long could not be compacted),
  or `aborted: true` with no message for a cancel or an abort of the prompt.
  `-p` also writes that line to stderr (pi writes nothing there); `--mode json`
  and rpc carry it on the event, and json's stderr stays clean. A manual
  `/compact` fails as before. The TUI draws the line in red under the answer
  (`✖ Auto-compaction failed: …`, after the `Retry failed` line of a failure that
  was retried) and a cancel or an abort as `Auto-compaction cancelled`, as pi
  does.

- **`settings.json`'s `compaction` block now takes effect: `enabled`,
  `reserveTokens` and `keepRecentTokens` (#469, ADR-0126 amendment
  2026-10-22).** None of the three was read, as `retry.*` was not before #408:
  auto-compaction always waited for `contextWindow - 16384`, every compaction
  kept about the last 20000 tokens, and `"enabled": false` stopped nothing.
  Measured on the base with the real `aelix --mode rpc` and a local server:
  with `"keepRecentTokens": 20`, `compact` after three short turns answered
  `Nothing to compact`; with `"reserveTokens": 60000` no compaction ran at
  150000 of a 200000 window; with `"enabled": false` the threshold and the
  overflow compactions both still ran and `get_state` said
  `autoCompactionEnabled: true`. Now `enabled` turns both automatic compactions
  off (`/compact` still works), `reserveTokens` sets the threshold and
  `keepRecentTokens` how much every compaction keeps, `/compact` included;
  pi's keys and defaults, read each time they are needed (a `/reload` applies
  them). A value pi refuses with an error - a string, a negative or fractional
  number, `null` - is ignored and the default applies. rpc
  `set_auto_compaction` now writes `compaction.enabled` to the global
  `settings.json`, as pi does, so it outlasts the session (before, it held
  only for that rpc session); a project's own `compaction.enabled` still wins.
  An extension's `session_before_compact` handler sees the values in force as
  `preparation.settings` (it was `None`). Not read yet: pi's per-model
  `compaction.modelOverrides` and `branchSummary.*`; the TUI's `/context` still
  shows 16384 as its `autocompact buffer`.

- **Compaction and `/tree` summaries work on models that cannot switch reasoning
  off: they ask at the session's thinking level, set no output cap of their own,
  and a summary cut at its limit is refused (#506, ADR-0142 amendment
  2026-10-22).** The history summary, a split turn's prefix summary and the
  branch summary `/tree` writes always asked with reasoning off, which OpenAI
  Responses and OpenRouter send as `reasoning: {effort: "none"}`; `o4-mini`,
  `o3-mini` and `gpt-6-astra` refuse it (`'none' is not supported with the
  'o4-mini' model`, OpenRouter's `Reasoning is mandatory for this endpoint`),
  so on those models the conversation worked and every compaction failed, and
  the context filled up. Measured with a local server that answers as o4-mini
  and the real `aelix --mode rpc --thinking high`: the turns ran at
  `effort: high` and `compact` failed with that 400. Now each summary asks at
  the session's level fitted to the model, as pi does; `off` and a model that
  does not reason ask with reasoning off, as before. The fixed caps (13107
  tokens for the summary, 8192 for the prefix, 2048 for `/tree`) are gone, as
  in pi: the reasoning spends the same cap, and on the same server a summary at
  `high` under the 13107 cap stopped half way and that half replaced the
  conversation. Each summary now gets the cap a turn of that model gets, cut to
  the window. A summary that stops at its limit (`stop_reason` `length`) is
  refused with `Summarization failed: generation hit the token cap and the
  summary is incomplete` (`Turn prefix summarization` / `Branch summarization`
  for the other two) and is not retried; before, only an error was refused, so
  a cut summary replaced the conversation silently. Unlike pi, the `/tree`
  summary carries the level too.

- **A long conversation no longer fails on every turn before auto-compaction is
  reached: each request asks the model for no more output than the context
  window still holds, as pi does (#563, ADR-0114 amendment 2026-10-21).** An
  endpoint that refuses a request whose conversation plus its output cap is
  larger than the window (MiniMax's Anthropic-compatible API, vLLM, many
  OpenAI-compatible servers) rejected every turn once the conversation passed
  `contextWindow - maxTokens`, while auto-compaction waits for
  `contextWindow - 16384`. Measured on the base with a local server that
  enforces the sum (window 60000, cap 32000, about 8000 tokens a turn) and the
  real `aelix -p -c`: turns 4 to 6 failed with ``input length and `max_tokens`
  exceed context limit``, and after the compaction the error path finally ran,
  the kept 35101 tokens plus the 32000 cap still did not fit, so every later
  turn failed too. Now every output cap is cut to `contextWindow`, less the
  conversation (the last answer's reported usage plus an estimate of what came
  after it at pi's 3.5 characters a token; an image counts as 1372 tokens), less 4096, and at least 1: the
  Anthropic adapter's cap, with its thinking budget inside it (under 2048 tokens
  of room, budget thinking is off for that request), and a cap the request
  sets itself in openai-completions, OpenAI Responses (never under 16) and both
  Gemini adapters (none of aelix's own requests sets one since #506; an
  embedder's may). On the same server all 8 turns
  answered and the automatic compaction ran at its threshold. openai-completions
  still leaves its own cap out when it does not fit, now judged with the
  reported usage too (a divergence: pi sends the cut cap). The cost on the
  first-party Anthropic endpoint, which accepts the sum: near a full window an
  answer can stop up to about 4096 tokens sooner. The errors such endpoints
  give - Anthropic's ``input length and `max_tokens` exceed context limit``,
  Hugging Face TGI's `` `inputs` tokens + `max_new_tokens` must be <= `` - and
  pi's newer z.ai (`Prompt too long`, `Prompt exceeds max length`), DS4 and
  DashScope texts now count as a context overflow, so overflow recovery
  compacts. Not changed: the threshold itself (configurable since #469, above); the compaction
  summary's own limits went with #506 (above). Found while measuring: after a session's first
  compaction no automatic compaction ran again - fixed by #565 (above).

- **After an `/agents use` that switches the model, `/new` stays on that model:
  OpenRouter's `auto` no longer turns into `openrouter/auto` (#398, ADR-0196).**
  Three cases moved, each measured against a local server standing in for
  OpenRouter and for a `models.json` provider. Launched with
  `--model openrouter/auto`, a use that replaces a profile whose own
  `provider: openrouter` applied (the launch's `--agent`, or an earlier use)
  goes back to your launch model and sent its next prompt as `auto`, but after
  `/new` the prompts went out as OpenRouter's other model id,
  `openrouter/auto`. Launched without `--model`, a profile with
  `model: openrouter/auto` ran `auto`, then `openrouter/auto` after `/new`. And
  with a `models.json` provider `mygw` that lists both `gpt` and `mygw/gpt`, a
  profile with `model: mygw/gpt` ran `gpt`, then `mygw/gpt` after `/new`.
  `/fork`, `/resume` and `/reload` did the same wherever they do not bring back
  a session's own model. Each now stays on the model the use set. Unchanged: a
  profile with `provider: openrouter` over a typed `--model openrouter/auto`
  runs the literal `openrouter/auto` from the use on, as
  `--provider openrouter --model openrouter/auto` does, and keeps it through
  `/new`; and a typed `--model` still beats a profile's `model:`. Two corners
  stay as they were, both from a `models.json` or extension provider (one you
  defined in `models.json`, or one an extension registered with
  `register_provider`): if such a provider's name differs from a built-in one
  only in case (`OpenAI` beside `openai`), a use that lands on the built-in one
  has `/new` start on yours; and if such a provider lists both `mygw/x` and
  `mygw/mygw/x`, a profile with `model: mygw/mygw/x` runs `mygw/x`, then
  `mygw/mygw/x` after `/new`.
- **The footer shows the model and thinking level you switched to as soon as
  you switch (#534, ADR-0116 amendment 2026-10-22).** After an `/agents use`
  that changed the model to one with the same context window - another model
  of the same provider, or of another provider with the same window - the
  footer's `✱` kept the old model's name until the next answer finished, while
  your next prompt already went to the new model. Launched with
  `--model openrouter/auto --agent orprof` (a profile with
  `provider: openrouter`), `/agents use --none` sent the next prompt as `auto`
  under a footer reading `openrouter/auto`. An extension's `ctx.set_model` did
  the same. The `🧠` level stayed on the old value after `/thinking high` (which
  printed `thinking → high` above `🧠 off`), after a profile's `thinking:` and
  after an extension's `ctx.set_thinking_level`. All of these now repaint the
  footer at once. An `/agents use` that fails after switching the model (an
  extension refused its thinking level, say) leaves the footer on the model you
  stayed on. `/model`, the pickers and `/settings` already did this.
- **The footer shows the thinking level and model in force even when the TUI
  says the switch failed (#559, ADR-0116 amendment 2026-10-22).** An
  extension's `thinking_level_select` or `model_select` handler that raises
  does not undo the switch. The level or model is already in force, and the next
  request goes with it. But the raise stopped the footer's repaint, so
  `/thinking low` refused that way printed `✖ thinking switch failed` above
  `🧠 off` while the next request went at `low`. The `/thinking` picker showed
  `🧠 low`. `/model gwa/m2` and the `/model` picker left `✱ m1` over a request
  sent as `m2`, and a refused `/settings` thinking cycle left the previous
  level. The pick after `/login` had the same gap. Each of these now repaints the
  footer on its failure path too, context meter included: a refused
  `/model gwa/m2` onto a 32K model showed `✱ m2` beside `◔ 0% · 0/128K`, the
  previous model's window. The repaint after a rolled-back `/agents use` puts
  the meter back on the kept model's window too, also during a turn, where it
  stayed on the abandoned model's. `/thinking <level>` also repaints by itself,
  as the picker does, rather than only through the change event. An
  extension's own `ctx.set_model` or `ctx.set_thinking_level` refused this way
  still leaves the footer stale.
- **RPC `set_model` and `cycle_model` are recorded in the session, fire
  `model_select`, and fit the thinking level to the new model, as pi does (#415,
  ADR-0239 amendment 2026-10-22).** Both commands changed the live model and
  nothing else. A pick that no prompt followed was lost: in `aelix --mode rpc`,
  a prompt, then `set_model rec/m2`, then closing, and `--continue` came back on
  `rec/m1`. Extensions never saw a `model_select` for either command.
  `set_model` also kept the level as it was, so after `--thinking xhigh` and a
  `set_model` to a model that cannot reason, `get_state` still said `xhigh`.
  The request was already right, because the adapter fits the level when it
  builds it. `cycle_model` did fit the level and recorded the fitted level, but
  not the model, so a reopen came back on the old model at the level fitted for
  the new one. Both commands now record the pick and fire `model_select`. They
  then fit the level to the model the session ends on: `xhigh` becomes `high` on
  a model that tops out there, and `off` on one that cannot reason. They record
  the level only when it changes. A `model_select` handler that raises fails the
  command with its error, and between turns the pick is then not recorded: a
  session closed before another prompt reopens on the model it had, while a
  prompt that follows runs on the refused model, and its answer records it. A
  `cycle_model` rotation's `model_select` reports `source: "set"`, because the
  event has no `"cycle"` value yet.
- **A compaction or a branch summary whose summary request hits a provider `502` or
  a transient OAuth refresh failure is retried, as the turn is (#409, ADR-0128
  amendment 2026-10-21).** `/compact`, rpc `compact`, an extension's `ctx.compact()`
  and `navigate_tree` summary, the automatic compaction when the context fills, the
  one that recovers from a context overflow, and a split turn's prefix summary sent
  their request once: measured on the base with a local server whose summary request
  answered `502` once, the rpc `compact` failed after one request, the automatic
  compaction raised the `502` out of a turn that had succeeded, and the overflow
  recovery did not re-run the turn. Each summary request now follows the turn's
  decision - the same retryable causes (a context overflow excluded), an auth raise
  only with #379's `retry_reason` (a refused refresh still fails at once with the
  message it had), `settings.json` `retry.*` and `retry.enabled` - and shows the
  turn's `auto_retry_start` / `auto_retry_end` in the TUI, `--mode json` and rpc.
  `abort`, `abort_retry` and an extension's `ctx.abort()` end a wait at once. In the
  TUI a compaction's retry first shows the error it retries (`✖ …`), and Esc or
  Ctrl+C now cancel a retry countdown during `/compact`, which runs outside a turn
  (they did nothing there, or armed the exit window); a split turn's countdown stays
  until both of its summaries are done waiting, and once a wait is over a summary's
  re-sent request shows `Retrying (N/M) now…` without the turn's `Esc to interrupt`
  (Esc cannot stop it). A provider error event is judged as the turn judges it: an
  aborted stream is not retried. A split turn whose other summary fails no longer
  leaves the retrying one running.
- **On macOS and Windows a certificate the system does not trust gets the TLS
  advice too (#411, ADR-0195 amendment).** With `aelix status` showing
  `store: OS certificate store`, the operating system checks the server's
  certificate, and its error names none of the text aelix looked for. So a
  corporate proxy's certificate on a Mac printed only
  `Connection error. — ('“api.example.com” certificate is not trusted',)`, with
  no word on what to do, in `aelix -p`, `--mode json`, `--mode rpc` and the TUI
  alike. That error now gets the same advice OpenSSL's does: install the proxy's
  root CA system-wide, or point `SSL_CERT_FILE` at it — and the command printed
  for that is now the platform's own: Linux keeps
  `export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt`, which every
  platform used to get (on macOS that directory is empty), macOS points at the
  guide's `~/.aelix/ca-bundle.pem`, and Windows gets PowerShell's
  `$env:SSL_CERT_FILE = …`. A certificate for the wrong host (macOS -67602,
  Windows `0x800B010F`) gets the hostname advice and an expired or
  not-yet-valid one (macOS -67818 and -67819, Windows `0x800B0101`) the clock
  advice, never the CA one; none of them gets the Python 3.13 strict-mode
  advice, since the operating system's check does not use it. A certificate
  macOS rejects on its own — a validity period too long, a key too small, no
  server use (-67901, -67735, -67609) — gets no advice, since no CA fixes it,
  and neither does any failure on macOS 10.13 and older, whose verifier cannot
  say which failure it is. A connection that fails for another reason
  (refused, a name that does not resolve, a timeout, a proxy's `407`, a server
  that demands a client certificate) still gets no TLS advice, and its message
  is unchanged. An HTTP error that carries the server's status — a model
  request's, or a `/login` sign-in endpoint's — no longer gets TLS advice
  because its body mentions a certificate: a `400` quoting a prompt that said
  `certificate verify failed` used to get the corporate-CA advice. An error a
  provider reports mid-stream with no numeric status (an OpenAI-style error
  whose code is a word such as `server_error`) is still read by its words, a
  known limit. On Windows the TLS guide now makes the `~/.aelix/ca-bundle.pem`
  copy in PowerShell with `Set-Content -Encoding ascii`, since Windows
  PowerShell 5.1's `>` writes UTF-16, which OpenSSL cannot read. The macOS
  codes were measured on macOS 26.6, -67819 aside (Apple's documented code; a
  not-yet-valid certificate came back as -67818); the Windows ones are read
  from Windows' error table, and the Windows CI legs run the untrusted case for
  real. The TLS guide (`aelix docs tls-and-corporate-ca`) lists the codes.

- **An extension's `select` draws a label of several lines that does not fit
  from its first line, not as a `⋮` over blank rows (#424, ADR-0253 §11.3).**
  With `Cancel` highlighted over an option of eight lines (`Deploy staging` and
  seven detail lines) and a third option, the dialog drew `▸ Cancel`, `⋮` and
  `(1/3)` and left the rest of it blank: one row at 80x10, four at 80x13, seven
  at 120x16, where aelix showed the label's first lines before #399. Those rows
  now show the label from its first line, as before #399, with a `⋮` under the
  last one for the rest; a label above the highlighted option is drawn the same
  way. In those rows a `⋮` that would hide a single one-line option shows that
  option instead, among the up to 8 options around the highlighted one (every
  option of a dialog of 8 or fewer). Elsewhere such a `⋮` can stay: past those
  8 in a dialog of 9 or more options, and where #399 already filled the dialog
  (the tall label above `▸ Cancel` and a one-line option under it, at 80x10:
  `⋮`, `▸ Cancel`, `⋮`). One row can still stay blank: when the nearest label
  above would need a `⋮` on each side of its first line, and, as before, when
  the highlighted label is drawn alone, with no `⋮` for the options around it,
  because it does not fit with one on each side. Unchanged: every
  dialog of one-line options (spawn consent and the permission gate's fallback
  among them); a dialog of longer labels that left no row blank, except that
  the `⋮` under its options, when it hid only the last option and that option
  has one line, can now show it; the highlighted option, the `(n/N)` counter,
  every hold, and the rows under a question taller than the dialog. A label
  wider than the dialog is still cut at its right edge.

- **`/agents use` of a profile that names no model or provider keeps the model
  you are on (#412).** In a session reopened on the model it last ran on, `/agents use
  <profile>` with a profile that has no `model:` or `provider:` (also
  `/agents use --none`) switched to your settings default model: the next
  prompt went there, the switch was written into the session, and the next
  `--continue` came back on the default too. In any session such a switch also
  undid a `/model` pick — back to your `--model`, or to the settings default
  without one — and wrote the model into the session again; so did a profile
  whose `model:` / `provider:` your typed `--model` / `--provider` all
  override. Such a switch now keeps the model — the one the session was
  reopened on, your `/model` pick, or the one you launched with — and writes
  no model change into the session; `/new` still starts on the launch model,
  and `/agents use --none` now says "the model is unchanged" when it keeps it.
  A profile whose `model:` your `--model` overrides but whose `provider:`
  applies still switches, to your `--model` on that provider, and replacing a
  profile whose own `model:` or `provider:` applied (with `--agent` or an
  earlier `/agents use`) still re-derives the model from your launch flags or
  settings default, as before; with neither there is nothing to re-derive and
  that profile's model stays. Replacing one your flags overrode entirely does
  not re-derive. The thinking level is not covered yet: a level `--thinking`
  or the profile's `thinking:` names is still re-applied, which undoes a
  `/thinking` pick and writes that change into the session. When prompts on
  the model you keep will be refused — an id no provider places; a Cloudflare
  AI Gateway model whose account or gateway id is unset; a model with no API
  key or login — the status line says why, with the reason the check before
  every prompt gives. In the TUI the first two are refused before that check:
  with the same reason while any model is available, and with "No provider
  configured. Run /login to add one." when none is. The first two used to
  refuse the whole switch, as did a Vertex model given `--api-key` with no
  Google Cloud environment set, whose prompts are sent; that one now switches
  with no note.

- **A model error with status `520` or `524` is retried (#414).** The automatic
  retry now covers pi's seven statuses - `429`, `500`, `502`, `503`, `504`,
  `520`, `524` - for a model request as it already did for an OAuth refresh
  (#379): a Cloudflare-style `520` or `524` from a provider or gateway is sent
  again instead of ending the turn. For the Anthropic and OpenAI SDK providers
  the SDK first sends it again twice itself, as it does a `502`; the turn is
  retried once those three requests have failed. The statuses match as pi
  matches them, anywhere in the error text, so digits that merely contain one
  make an error retryable too - `max_tokens: 25000` (its `500`), a message
  index such as `messages.520`, a request id - as they already did for the
  other five. The `settings.json` `retry` block governs the new statuses like
  the others.

- **An answer that fails before it starts now has a `message_start` (#414).**
  When a request failed before the provider's stream opened - an HTTP `502`, a
  refused key - the assistant message ended with `message_end` and no
  `message_start`, for every built-in provider and for an extension's own stream.
  It now gets `message_start` (the same message) right before its `message_end`,
  as pi's loop emits it - each such answer once, a later one in the same run too
  (the answer after a tool ran, say) - so `--mode json` and rpc clients see one
  more event for such a failure, and an extension's `message_start` hook fires
  for it. The TUI shows the failure as before, and the session records it once.

- **The bundled guides keep LF line endings on every checkout, so they stay
  under `read`'s cap on Windows too (#485).** Nothing users install changed:
  the wheel is built on Linux and carries LF. A Windows checkout turns LF into
  CRLF by default, one byte more per line, and `read`'s 51200-byte cap is
  measured on the file on disk, so with #285's edit `extension-authoring.md`
  was 51326 bytes there - over the cap on every Windows test leg of PR #484 -
  and 50418 on Ubuntu.
  `.gitattributes` now pins `docs/guides/*.md` and the bundled copies to LF,
  and a new check fails if the pin stops matching a guide or a guide is
  checked out with CRLF. The cap was not raised.

- **The TUI shows an answer that arrives in one piece (#285).** A text block sent
  without any streamed deltas — a Responses-compatible server that puts the text
  only in its `output_item.done` event, or an extension's own stream adapter —
  was saved to the session and shown by `/resume`, but never drawn while the turn
  ran: a turn that said something and then called a tool showed only the tool.
  And when such a block was followed by a streamed one, its text appeared in
  front of the new block's live window and then vanished. It is now drawn when
  it ends, below any reasoning before it and rendered as a streamed answer is,
  so a turn whose events arrive in order looks live the way `/resume` draws it.
  Not yet fixed: when the reasoning before an answer goes on streaming, or
  arrives whole, after that answer has ended, the live screen still places it
  differently from `/resume`, as it already did for a streamed answer; and
  answers that end out of order (one ends while another is still streaming) can
  be drawn in the wrong place, twice, or not at all. Some of those shapes were
  drawn as `/resume` draws them before this change and are not now, mostly an
  empty message that ends while another one is still streaming, whose answer is
  then drawn twice. No server we know of sends them.
  An openai-completions reasoning turn (the end events arrive after the answer
  streamed) still prints its answer once, and so does an extension adapter that
  wraps it and rebuilds its text deltas. The ChatGPT Codex backend sent deltas
  in every run the issue measured, so it was not affected; `-p`, `--mode json`
  and `--mode rpc` already showed the text.

- **Tests: running the suite no longer writes into your `~/.aelix/sessions`
  (#458).** This changes only the tests, not anything users run. The suite never
  set `AELIX_CODING_AGENT_SESSION_DIR`, and isolating the agent directory moves
  settings and auth but not sessions. So each test that ran the CLI without also
  sandboxing HOME left a `--<pytest temp path>--` folder in the developer's real
  session root. One machine had about 7,450 of them, and the stats dashboard
  counted each one as a project. Measured with a scratch HOME, one full run left
  six, all from `tests/cli/test_tools_flag_validation.py`. Now `tests/conftest.py`
  gives every test its own session root, unless a module-, class- or
  session-scoped fixture has set the variable to a non-empty value, which then
  reaches its tests. That value stays in effect until the fixture is torn down:
  for a session-scoped fixture that is not autouse, every test that runs after
  it until the run ends. An empty value is replaced like an unset one, since the
  CLI reads it as unset. Code in the test process that reads the variable, and
  every child that inherits the test's environment, uses it, and a full run
  leaves no folder there. A best-effort guard also blocks the common writes
  under the real root in the test process itself (a write-mode open, `mkdir`,
  rename, remove, `rmdir`, `chmod`, link, symlink, truncate, or an `rmtree` of
  the root) and fails the test. It never reads that directory. It does not see a
  rename of `~/.aelix` or the home or, on POSIX, an `rmtree` of either, `touch`
  or `utime` of an existing file, `chflags`, `mkfifo`, `sqlite3`, sockets, paths
  relative to a directory descriptor, or a symlink into the root from outside
  it. Not covered at all: a child given a hand-built environment without the
  variable, a child started through a shell, `env` or `uv run` wrapper that
  drops it, and an `aelix-server` child, whose `/rpc` ignores the variable.
  Folders that earlier runs left behind are not removed. Their names contain
  `pytest-of-`.

- **Tests: running the suite no longer opens, locks or reads your
  `~/.aelix/agent/auth.json`, or lists your extensions (#497).** This changes
  only the tests, not anything users run. Four tests ran the CLI in the test
  process with neither a sandboxed HOME nor their own `AELIX_CODING_AGENT_DIR`.
  The CLI loads `auth.json` from the agent directory before anything else, so
  each of them created `~/.aelix/agent` if it was missing, set it to mode
  `0700`, opened `auth.json` read-write (creating an empty one if there was
  none), took the same blocking lock a running `aelix` takes, and read your API
  keys and OAuth tokens. They also read `settings.json` and listed your
  `extensions` and `skills`. Measured with a stand-in home, 42 more tests that
  build the agent's options listed `~/.aelix/agent/extensions`, and with an
  extension installed there they would have imported and run it; 13 listed
  `~/.aelix/extensions`, one read `models.json` and two read `mcp.json`. One
  TUI test that undid its isolation while the TUI still ran let the update
  check write `~/.aelix/agent/update_check.json`. All of them now use a
  directory of their own. The best-effort guard from #458 now covers the whole
  `~/.aelix` (a rename or removal of `~/.aelix` itself too) and an exported
  `AELIX_CODING_AGENT_DIR`, and judges reads and listings as well as writes,
  so a test that still reaches your agent directory in the test process fails
  with a `#458/#497` message that names the fix. It still never reads that
  directory itself. It cannot see a check like `Path.exists()`, so a read the
  code makes only when a file exists is caught on a machine that has the file,
  not on CI's empty home. The four tests were why a full run needed a scratch
  HOME to stay out of your `~/.aelix`. The guard still judges nothing a child
  process does.

- **`-p`, `--mode json`, `--mode rpc` and delegated agents now think at your
  `defaultThinkingLevel` (#286).** The setting reached the interactive TUI only,
  so the other modes asked for reasoning off with it set to `high` (an
  openai-codex request went out with `reasoning: {"effort": "none"}`), and so
  did a delegated agent whose profile names its own `model` or `provider` and no
  `thinking:` — a delegation is a `--mode json` run, and it reads the default in
  your global `settings.json` only (a project's `.aelix/settings.json` does not
  reach it). Every mode now starts at, in order: `--thinking` (or the profile's
  `thinking:`), the level the session you reopen recorded, `defaultThinkingLevel`,
  then `off`; a `session_start` extension handler sees that level and can change
  it. The level is fitted to the model instead of being dropped when the model
  lacks it: `xhigh` on a model that tops out at `high` now runs at `high` (the
  TUI used to fall back to `off`), a model that cannot reason runs at `off`, and
  a model that cannot switch reasoning off runs at its lowest level, with a
  default of `off` or none. A launch whose model is decided only after
  `session_start` (an id sent to OpenRouter as written, #367) fits the level to
  the model it ends on, and a launch held on a placeholder keeps your level
  instead of `off` — also a resumed session's recorded level there, which used
  to drop to `off`. What a session records is unchanged, except where a
  `session_start` handler sets the level or the model (below): `-p`,
  `--mode json` and `--mode rpc` write no level for your default, so such a
  session takes the default you have when it is next launched; the TUI records
  your default when it applies it exactly as set, as before; `--thinking` is
  recorded as before, except `off` (a `--continue` after `--thinking off` takes
  your default). `/new` (and RPC `new_session`) keeps the level you are at and
  records it unless it is `off` — now the level your launch started at, in every
  mode; `/model` does not apply your default to the new model; `/reload` still
  goes back to `--thinking`'s level or `off` (follow-ups).

  A `session_start` handler now runs after the level is applied, as in pi; the
  TUI used to apply your default after it, and the other modes never did. With
  no `--thinking` and no recorded level, what a handler does is therefore judged
  against the level the launch started at (your default, fitted to the model)
  instead of `off`. Its `set_thinking_level("off")` over a level other than
  `off` is now recorded (it recorded nothing), and the TUI then runs at `off`,
  where it used to apply your default over it and record that whenever the
  model took the default as set. A start level other than `off`, set again, is
  no change and records nothing, where it used to be recorded — the TUI still
  records your default when that is the level as set, but not a default it
  fitted to the model. Its `set_model` keeps the level the launch fitted to its
  own model, as `/model` does: when that model could not take your default and
  the handler's model can, the TUI no longer runs at your default nor records it
  — a default of `high`, a launch on a model that cannot reason and a handler
  that switches to one that can now run at `off` (pi applies the default again
  on a model switch; a follow-up, with `/model`). And the TUI launch no longer
  fires `thinking_level_select` for your default: the level is set before
  `session_start`, as a reopened session's level is, not selected.

- **Tests only: the bash containment cases no longer fail when Windows is slow
  to start the shell and the Python tree under it (#447).** Nothing users run
  changed. `tests/tools/test_bash_tool_containment.py` failed "the root never
  announced its tree — the case measured nothing" on windows-latest 12 times
  in CI across 6 cases, never on Linux or macOS, each time without measuring
  what the case is about. Two causes. The three timeout cases (1.0 s
  and 2.0 s) counted their deadline from the call, so PowerShell's start, the
  Python root's, its `aelix_ai` import and its children all had to fit inside
  it; when the runner stalled, the kill came before the root existed. Their
  deadline now starts once the root has announced its tree (in the `on_data`
  case, once the first output has also arrived): the test holds the bash
  tool's own timed wait until then, as #388 did for the subprocess helper,
  and measures the call's time minus that hold. So the cases still bound
  everything the tool does before it starts waiting. The hold depends on the
  tool counting its timeout from that wait, and the cases fail by name if it
  starts counting from the spawn instead (#502). The other cases waited for
  the announcement "10 s", but the thread polling for it stopped after 5 s,
  so a marker written at 5.6 s was never seen, its processes were never
  registered for cleanup, and the case failed over a root that had
  announced. Reproduced on macOS with a shell that sleeps 5.5 s before
  running anything: 6 of 6 cases failed with every marker on disk, and three
  60 s helpers were left running. Every wait for the announcement in the file
  now uses #449's 30 s hang guard, stops when the call has already returned,
  and cancels the call when it gives up. Three wall-clock ceilings that also
  included the start-up now count from the announcement instead. A related
  rule was fixed too. The #446 drain-cap check failed one Windows run as "gave
  up 1.173s past its own deadline" when the runner had stopped the test
  process, so the timestamp was late, not the wait. A clock thread now ticks
  next to the wait, and a give-up late across a stretch with no ticks counts
  as a stall; any tick in between leaves the verdict as it was. New tests
  cover the stall with a GIL-holding foreign call on every platform: a rule
  table, the clock thread's two arms and the drain-cap row under the stall.
  The old and the new file ran interleaved on the same windows-latest runners
  (runs 39623623654 and 39624740002: Python 3.11 to 3.14, with no load and with
  four busy loops, 20 to 30 rounds per runner). The old file failed 67 of 1200
  timeout-leg runs (3 of 720 with no load, 64 of 480 under load), and its rule
  failed the new stalled row 400 of 400 times. The new file failed none of
  5600 runs over every case re-run. The hold before the deadline was a median
  0.36 to 0.53 s with no load and at most 4.3 s, mostly PowerShell's own
  start. Once a Python root took 4.73 s to spawn its child, which put the
  marker at 5.73 s, past the old 5 s wait.

- **Tests only: the extension `exec` case with a backgrounded helper no longer
  fails when Windows is slow to start the command (#476).** Nothing users run
  changed. `test_exec_with_a_backgrounded_holder_is_the_success_it_was` checks
  that `exec` comes back once a command that left a helper holding its output
  has exited, without waiting for the helper. Its 2.6 s limit counted from the
  call, so Python's start-up for the command and the helper's launch had to fit
  in it too. On windows-latest it failed once at 3.875 s with every result
  right, and under eight busy loops in 7 runs of 1080, each time because the
  command finished late, not because `exec` waited. The case now times from
  the flag the command writes as its last action, and allows the 2.0 s cap on
  that wait plus half a second, the same allowance the drain's cap cases use.
  The start-up waits under the 30 s hang guard instead, and the message says
  when the command announced itself, when it exited and when `exec` came back.
  On macOS a command that starts 2.5 s, 6 s or 9 s late no longer fails it,
  and a wait past the cap (5 s, 30 s, or until the helper exits) still does.
  On windows-latest the old case and the new one ran interleaved on the same
  runners (run 39635012356, Python 3.11 to 3.14). With no load neither failed
  in 600 runs. Under eight busy loops the old one failed 12 of 1080 runs, each
  time with the command's exit 1.9 to 3.2 s after the call, and the new one
  none of 1080; there `exec` came back a median 0.42 s after the command's
  exit, and at most 0.88 s.

- **Tests only: the subprocess hook cases no longer fail when Windows is slow
  to start the hook (#474).** Nothing users run changed.
  `test_a_hook_cancelled_inside_the_timeout_teardown_still_loses_its_tree`
  failed on windows-latest with "tree.pid never appeared within 15.0s". The
  hook's 1.5 s timeout counted from the spawn, so `cmd.exe`, the Python root
  and the root's own child all had to start inside it. When the runner was
  slow, the timeout's soft signal ended the root before it ran a line, and the
  case then waited 15 s for a file nothing would write. The timeout cases now
  start the hook's timeout once its root has written that file. The test
  holds the hook's own timed wait until then and checks that the wait still
  got the caller's whole timeout. The in-teardown case now cancels once the
  teardown is waiting, and checks from the recorded waits that the cancel
  landed in the 1.0 s grace, instead of cancelling 1.8 s after the call. The
  wait for the file looks once more after its limit: before, a test process
  held up past the limit failed over a file that was on disk, which
  reproduced the CI run's "hook still open when the loop closed" warnings on
  macOS. It now waits up to the 30 s hang guard, stops if the hook has
  already returned, and on a miss cancels the hook and waits for it. Three
  sibling cases with a 1.5 s or 3 s timeout get the same treatment. On
  windows-latest the old file and the new one ran interleaved on the same
  runners (run 39644523307, Python 3.11 to 3.14). With no load neither failed
  in 720 runs. Under eight busy loops the old file failed 9 of 1080 runs with
  the CI message, each time with the soft signal before the root's first
  line, and the new one none of 1080; there the root's first line came a
  median 1.2 s after the spawn. The same measurement found a cost in the
  product, which is not changed here: on Windows, killing a hook's process
  tree runs `taskkill.exe` on the event loop and waits for it. That stopped the
  loop for about 0.05 s with no load, but a median 1.3 s and up to 3 s under
  load, so a hook that times out or is cancelled can freeze the interface for
  a second or more. It is recorded as open in ADR-0238.

- **Tests only: the `run_contained` case whose command leaves a helper behind
  no longer fails when Windows is slow to start the command or the helper, and
  it now says how the wait after the command's exit ended (#503).** Nothing
  users run changed. `test_an_exited_root_with_a_pipe_holder_is_a_success_and_keeps_the_tail`
  checks that `run_contained` comes back soon after a command exits without
  waiting for a helper the command left holding its output, and keeps the line
  the helper writes just after the exit. Its 2.6 s limit counted from the call,
  so Python's start-up for the command and the helper's launch had to fit in
  it too. On windows-latest it failed once at 2.718 s with every result right,
  and its log could not say whether the command had finished late or the wait
  had run to its 2.0 s cap. The case now times from the flag the command
  writes as its last action, as #476 did for the same command through `exec`:
  the 2.0 s cap plus half a second. The start-up waits under the 30 s hang
  guard instead. On every run the case also reports, from the wait's own
  record, whether it ended quickly, at its cap or past it, with the time of
  each stage. The helper had a limit of its own: it had to start within about
  half a second, or its line came too late and both cases failed. The command
  now waits for the helper to say it has started. On macOS a command started
  2.5, 6 or 9 s late and a helper started 1 or 3 s late no longer fail the
  case, and a wait past the cap still does. On windows-latest the old case and
  the new one ran interleaved on the same runners (run 39657167068, Python 3.11
  to 3.14). With no load neither failed in 600 runs. Under eight busy loops
  on the runner's four CPUs neither failed in 1080 runs either, so that load
  does not reproduce the CI failure. Every wait after the exit ended quickly
  and none at its cap. The new case came back a median 0.30 s after the
  command's exit, and at most 0.52 s. The helper started a median 0.44 to
  0.49 s after the command and at most 1.04 s, more than the half second the
  old command left it.

- **Tests only: the bash drain cases that kill a command, or need it to finish
  inside a deadline, no longer fail when Windows is slow to start the command,
  and they say so when the start-up is what went wrong (#504).** Nothing users
  run changed. `test_a_kill_leg_whose_drain_starts_late_finds_the_readers_proof_waiting`
  failed once on windows-latest with "the root's own line: []" and 0 bytes
  delivered, which reads as lost output. Its 2.0 s timeout had to cover the
  start of PowerShell and of Python, and the kill came before the command had
  written anything. The case now starts that timeout only once the command
  has written its line and reported its process ids, so no start-up is inside
  it. A command that never starts fails as that. A second kill case in the
  same file had the same 2.0 s timeout. On macOS and Linux it failed, when the
  start was slow, as a wait that ended too early; it now waits the same way.
  Both timeouts are now 1.0 s on every platform. The case that aborts its
  command, like every case in the file, waited only 5 s for the command's
  process ids, and failed once on windows-latest for that reason. They now
  wait under the 30 s hang guard. The case that needs the command to exit
  inside its deadline failed as `assert None == 0` when the command was still
  starting at the deadline. It now recognises that from the timed wait's own
  record, says so, and runs again, up to three times, as its counterpart in
  the containment cases does. On macOS, with the command started 1.5 to 6 s
  late, each old case failed every time (4 or 5 runs each), and none of the
  new ones did. On windows-latest the old file and the new one ran
  interleaved on the same runners (run 39666366493, Python 3.11 to 3.14).
  With no load neither failed in 280 runs of each case. Under eight busy
  loops on the runner's four CPUs the command took a median 5 s to start, and
  up to 9.4 s. The old kill case then failed all 280 runs with the CI's own
  message, and the old abort case 176 of 280; the new ones failed none. Under
  that load no command could finish inside the 2.0 s deadline, so the
  deadline case failed every time in both files, the new one saying why. The
  new file also ran whole six times per runner (run 39668047399). With no
  load every run passed. Under the loops every run failed only that deadline
  case, by name.

- **Tests only: the bash drain-cap case's deadline arm no longer fails when
  Windows starts the shell too slowly to finish inside the deadline (#446).**
  Nothing users run changed. `test_a_holder_that_never_falls_idle_hits_the_drain_cap[deadline-arm]`
  needs a root that exits inside its 2.0 s deadline. On windows-latest under
  CPU load, PowerShell plus its Python child sometimes did not: 31 of 900
  loaded runs timed out and 0 of 450 unloaded ones (run 38509857375). The
  misses were mostly start-up waiting for a CPU (10 of 13 instrumented ones),
  2 were PowerShell's teardown and 1 an exit at the deadline itself; none was
  the product failing to see the exit. Such an attempt now runs again, but only
  when the site's own timed wait was handed the caller's timeout and gave up
  at its deadline - not before the caller's, and not more than half a second
  past its own - on a root that had not exited. Anything else still fails at
  once, each with its own message: a wait handed another timeout, one giving
  up early, one giving up late against its own deadline, a timeout the wait
  never raised, a root that had exited before the deadline, and a record that
  cannot place the exit. A wait that began late is not judged for it. The
  site counts the timeout from where its wait begins, after the spawn and the
  start of the pipe reader and of the waiting worker thread, and on a loaded
  Windows runner those starts wait for a CPU: up to 0.216 s after the spawn
  under four busy loops (run 38509857375), and once a wait began 1.344 s after
  the call in a CI run, which the previous revision of this change failed as
  the site's fault. The record cannot tell that from a site that starts its
  wait late, so this case does not catch a site that gives the shell longer
  than the caller's timeout. On macOS the root's state comes from `ps`, so
  with `ps` missing or hung an exited root reads as running and such an exit
  would be taken as the premise. Whether the timeout's kill reaches the tree
  is not this case's subject: the dedicated containment cases pin it. On a
  premise attempt the case only checks, for up to two seconds from when the
  call has come back and the announcement wait has settled, that the root and
  the python root it announced are dead (on Windows also the holder, which
  sits inside the job). That is a sanity check and proves nothing about the
  kill: it passes a timeout leg that kills nothing when the root then exits by
  itself, and any missed process that exits while it polls, and it never
  looks at a process that did not announce. The drain-cap checks the case
  exists for still run, on the attempt that measured. New cases drive this
  path on every platform: one with a root still running at the deadline, and
  two against a timeout leg that kills nothing and leaves the root running,
  one of them with the site's wait started 1.5 s late. A larger deadline was
  not taken: the measured exits spread wider than the window the arm needs.
  The arm's floor now compares the product's own sum,
  after a Python 3.12 Windows run failed `2.0 <= 1.9999999999999432` on a
  rounding tie, and a call back at half the deadline is pinned to fail it.
  Measured on windows-latest with an earlier revision of this change (run
  38547416538, 100 rounds per Python version and load): 0 of 900 deadline-arm
  runs failed; 10 attempts met a root still running at the deadline and ran
  again. The old test failed 16 of 900 in an earlier run (38531413887).
  A root that misses the deadline on all three attempts still fails the case,
  which says so.

- **Tests: the subprocess helper's timeout case no longer fails on a slow
  Windows child start (#388).** Test-only; nothing users run changed. The case's
  0.5 second timeout now starts once the child has announced its pid, and a
  child that never announces is reported as a premise failure, not a failed
  kill. The cancellation case's pid file is written atomically and read only
  when whole.

- **Tests only: the RPC bash cases no longer fail on a slow Windows shell start,
  and a slow call now says where its time went (#449).** Nothing changes for
  users. `tests/rpc/test_rpc_mode_bash_abort.py` awaited each real `_handle_bash`
  call under a 5 s `wait_for`, and once on windows-latest `echo hello` did not
  finish inside it. Measured there phase by phase (run 38439411854, 3000 calls),
  the product's own steps stayed under 140 ms; the time was PowerShell's — a
  bare `pwsh -NoProfile` with no Aelix code in the path once took 5.97 s from
  process creation to its first statement. An ordinary call now waits under a
  30 s hang guard. An aborted call keeps a bound, because there the time is the
  property: it waits for the shell's first output, aborts the running
  `sleep 30`, and must return within 15 s of the abort — an abort that kills
  nothing returns ~30 s after it, and `cancelled` alone cannot tell. Any call
  slower than 2 s warns with every phase it went through (spawn, executor pickup,
  the shell's first output, the child's exit on win32, the reap, the kill ladder
  after an abort as a phase of its own, the drain), naming the slowest; an
  expired bound fails with the same timeline, through `tests/event_waits.within`,
  so a `TimeoutError` the call raises itself is still reported as one.

- **Tests only: the bash abort cases get the same treatment, so a slow Windows
  shell start no longer fails them either (#471).** Nothing changes for users.
  `tests/tools/test_abort_signal.py` awaited its ordinary `echo` calls under a
  bare 5 s `wait_for`, and twice on windows-latest that ran out inside
  `proc.wait` with only a `TimeoutError` to show (py3.13, and py3.11 in the case
  after it); its abort and cancel cases had 5 s after the abort or cancel and a
  10 s wait for the shell to start. Those eight cases now go through #449's
  `BashPhases`; the file's two #234 cases keep their own 60 s bounds without
  it. An ordinary call, a cancelled one, the abort 0.2 s into `true` and every
  wait for a start run under the 30 s hang guard. An aborted call keeps a
  verdict bound and must return within 15 s of the abort, because an abort
  that kills nothing returns ~30 s after it with `exit_code=None` all the same.
  That bound checks the return, not that the command ended, which
  `test_bash_tool_containment.py` checks. An abort up to ~15 s late now only
  warns here, where the 5 s bound failed it: a working abort on windows-latest
  once took 5.17 s. A bound that runs out names the phase in flight, and a
  call or a start slower than 2 s warns with its timeline. The helper's start
  wait can now wait for a case's own event (its `started` line reaching
  `on_data`, a pid file), report up to it, and stop at once when the call has
  already returned. An expired guard is now stamped when its bound fires, so
  the kill its cancellation starts no longer takes the blame. On windows-latest
  the old file and a pre-final version of the new one both passed 240 of 240
  rounds (run 38502661220), the shell's start taking a median 0.38 s and at
  most 2.48 s (old) and 1.55 s (new). In run 38508575549, on the version before
  the review's helper fixes, an injected 5.5 s start, 5.5 s reap or 6 s
  kill-ladder stall failed the old file in every job and the new one in none.

- **`install.sh` finds the uv it just installed wherever uv put it (#279).**
  With uv absent, the installer bootstraps it with Astral's installer and then
  looked for it only in `$XDG_BIN_HOME` or `~/.local/bin`. Astral's installer
  also honours `UV_INSTALL_DIR` and puts uv in `$XDG_DATA_HOME/../bin` when
  `XDG_DATA_HOME` is set, so with either of those the install stopped with
  "uv still not found after install" and told you to add a directory uv was
  never in. It now looks where Astral's installer does, in the same order,
  takes the first uv it finds there (an old `~/.local/bin/uv` no longer wins
  over the one just installed), and if uv is still missing the error lists
  every directory it checked.

- **CI now runs `install.sh` end to end on Ubuntu and macOS (#279).** The
  `install.sh e2e (ubuntu-latest)` and `install.sh e2e (macos-latest)` jobs run
  the checked-out `install.sh` on runners with no uv. That covers both `sh`
  dialects users hit: dash, and bash in POSIX mode. Each job installs five
  times. The first two use the README's `curl … | sh` line: the uv bootstrap,
  then a re-run with uv present (the upgrade path). The last three use the
  getting-started guide's `VAR=… sh -c "$(curl …)"` form: `AELIX_EXTRAS=`
  (the bare CLI), `AELIX_PYTHON=` empty and `AELIX_PYTHON=3.11`. Python 3.14
  is installed before the third pass, so the last three run with it on the
  machine (on macOS, Homebrew's 3.14 is on `PATH` for all five). After each
  pass, `.github/scripts/assert-install-sh.sh` checks that uv's receipt was
  rewritten since the previous pass's check (from the second pass on), that
  the `aelix` on `PATH` is uv's launcher, that `aelix --version` matches the
  verified `SHA256SUMS`, that the interpreter and extras are the ones
  requested, and that the download directory is gone. Until this change only
  `install.ps1` was executed in CI, and the 3.11–3.13 interpreter promise from
  #263 was checked on Windows only. The `install.ps1 e2e` jobs now have a 15-minute timeout,
  and every CI job is required to declare one.

- **The automatic retry follows `settings.json`'s `retry` block (#408).**
  `retry.enabled`, `retry.maxRetries`, `retry.baseDelayMs` and pi's
  `retry.maxAgentDelayMs` (the longest wait, default 60 s) now apply to every
  retried turn - a provider error and a `/login` refresh that failed on a
  transient cause alike - in the TUI, `-p`, `--mode json`, `--mode rpc` and a
  delegated agent's run (which reads the global file's values only), read at
  each retry so `/reload` applies an edit. Until
  now nothing read them: `"enabled": false` still retried, and every retry ran
  three times at 2 s, 4 s and 8 s. No guide claimed these keys worked; the
  providers guide now documents them. rpc `set_auto_retry` now writes
  `retry.enabled` into the global `settings.json`, as pi does, and `get_state`
  reports the value in force. With `maxRetries: 0` no `auto_retry_end` is sent.
  An `abort`, `abort_retry` or an extension's `ctx.abort()` ends a wait of any
  configured length at once, and a `0` ms wait still honours an abort made as
  the retry starts; a float `baseDelayMs` never raises, however many retries;
  `set_auto_retry` on a global `retry` that is not an object replaces it with
  `{"enabled": ...}`. The TUI countdown rounds up, as pi's does (a 500 ms wait
  shows `in 1s`). `retry.provider.*` is still not read.

- **A new session records the model it starts on (#413).** Like pi, a session
  created with no conversation — a launch, `/new`, a `/fork` before the first
  message, a delegated child's first run — writes a `model_change` naming its
  model when it is created: before the extensions' `session_start` handlers and
  before `new_session`'s `setup`, so a turn a handler starts or a message
  `setup` writes lands after it. A session whose answers all failed before
  reaching a model (an extension hook that raised) now reopens on that model
  instead of the settings default, also when it was launched with no key and
  `/login` came later. Carve-outs: a launch whose route is decided only after
  `session_start` (an id sent to OpenRouter as written, #367), and a `/new`,
  fork, switch or reload in such a session, records once that decision is made,
  after the messages written by then (a `setup` seed, a turn `session_start`
  started — on such a launch one the turn gate refused) — and not at all when
  one of them already names its model (a seeded answer), so the session reopens
  on that answer as in pi; a held or refused model is never recorded; reopening
  a session with a conversation writes nothing; an empty session reopened on
  another model records that one; the thinking level is not recorded alongside
  it (#286 left that as it was). A session file that cannot be written runs as
  before (its prompts ran and wrote nothing) and now also prints a `Warning:` on
  stderr; with `--thinking` it still exits 1, as before. `/clone` and RPC `clone` still
  refuse a session with no conversation, in the same words, on disk and with
  `--no-session` — now also one with no conversation but other entries (only
  a name, a `/model` pick, `!cmd` output or a `custom_message` entry an
  extension wrote), which they used to clone on disk (pi refuses such an
  unsaved session).

- **On Windows, a command's output reaches the agent faster while the event loop
  is busy (#381).** The bash tool's reader thread released Python's lock twice
  for every ~5 KiB it read (once to look at the pipe, once to read it), and
  behind a busy event loop each release cost it 6-10 ms to get back: 2 MiB of
  output took 9-14 s at the median on Python 3.11/3.12 instead of 0.3-0.5 s. The
  look now keeps the lock: it is made on the reader's own handle to a pipe the
  bash tool or a contained run has just spawned and that nothing else reads, and
  such a look cannot wait. The read still releases it, because the bytes a look
  counted can leave the pipe when the command writing them is killed, and a read
  that kept the lock would then stop every thread. POSIX is unchanged, and so is
  every drain and delivery guarantee. Tests: the delivery case that sat at
  10-17 s of its 20 s budget on `windows-latest` with nothing else running now
  takes 4.6-7.3 s (py3.11), 6.3-7.7 s (py3.12) and 1.2-1.8 s (py3.13) at the
  median over three measure runs, and 10.8 s at worst, against 12.0-14.2 s at
  the median on py3.11/3.12 for the old reader; paired round by round on one
  machine, the old reader took 1.7x as long on py3.11/3.12 and 1.8x on py3.13.
  The budget did not move, so the worst run kept about 1.86x headroom.

- **Picker caller text is safe before styling (#179).** Select option/detail and
  tab name/body/error controls are displayed by name, including SOH/STX that
  prompt-toolkit treated as raw zero-width escapes. Width and filtering use that
  display text; original values, detail indices, cancel behavior and #399 title
  hold remain. Internal stats dim notes and Installed-tab built-in rows retain
  their style through private structured fragments.

- **Select-only embeddings cannot approve built-in file changes (#395).**
  Prompted `write` and `edit` calls now refuse when no file-change preview
  approval runner is wired, before a picker or extension-tier redirect can
  approve content the host has not shown. Wire the existing approval runner to
  review the full change. The TUI already wires it; automatic, session and
  headless authorization keep their prior policy. Bash and third-party tool
  select fallbacks remain available.

- **Descriptor views display Rich markup literally (#390).** Titles, table
  headers and cells, form names and values, grid items and text bodies preserve
  tag text and link targets without creating OSC 8 hyperlinks. Existing terminal
  cleanup still runs after raw JSON projection and key lookup. Shared descriptor
  builder callers also display markup literally; clean ANSI component links
  retain their existing validation and behavior.

- **Extension provider models own their route (#365).** An explicit `models`
  map replaces that provider's catalog/JSON rows; `{}` stays empty and `None`
  keeps auth-only augmentation. Launch and `/model` share the owned models and
  safe sibling backfill. Requests refuse stale routes or Model headers before
  resolving credentials, and a pure closing check cancels changes made during
  request/payload hooks before the SDK sends. Print/RPC children require the same
  explicit owner and route through startup, hooks and rebuilds.
  Fatal refusal also ends loop execution before tools or queued inputs can
  continue, independently of message replacement; pending inputs are retained.
  Extension keys now precede
  the environment at configured step 3; JSON provider headers merge with
  extension headers and explicit `auth_header=False` overrides JSON's True.

- **Extension install/remove no longer automatically run a cwd `pip/` package
  (#394).** Every pip child uses `python -P -m pip`, including verification
  downloads and installation of their verified bytes. Typed relative paths keep
  their cwd meaning; pip configuration and the user's Python environment,
  including `PYTHONPATH`, still apply. The uv backend is unchanged.

- **`/agents run` output cannot send child-authored terminal controls (#407).**
  Summary, error, profile, status, permission, model/provider and dropped tool
  names use the shared terminal sanitiser and existing BiDi format-control strip.
  Resolution and spawn errors are sanitised too. Normal multiline output and
  Aelix's own colours remain; child-authored Rich markup is displayed literally.

- **CI hangs now fail within a bounded time and report Python thread stacks
  (#429).** Each lint/test job's job limit is 40 min on Ubuntu and 60 min on
  Windows, and the pytest step limit is 35 min on Ubuntu and 55 min on Windows
  (#482 raised them from 25/50 and 20/45). A test stuck for 240 seconds exits
  with a traceback; a separate 180 second watchdog covers interpreter exit
  after the test summary. Development now requires pytest 9.0 or newer.
- **CI: a green test leg no longer fails on its pytest step's time limit
  (#482).** The suite had outgrown #429's limits. Over 129 `ci.yml` runs, the
  slowest green pytest step took 19.5 min on Ubuntu and 40.0 min on Windows,
  against step limits of 20 and 45. Run 38610624957 was killed on the
  20-minute limit with no test failed or stuck; projected from its progress
  lines, it would have taken about 25.3 min on Ubuntu. The rule is the slowest
  of these x 1.3, rounded up to 5 min: the pytest step limit is 35 min on
  Ubuntu and 55 min on Windows. The job limit is 5 min more: the job limit is
  40 min on Ubuntu and 60 min on Windows. The 240-second per-test watchdog is
  unchanged. `tests/test_ci_hang_guard_429.py` pins the measured times, the
  rule, the limits and the sentences that state them (ADR-0274). Making the
  suite faster is a separate follow-up.
- **Tests: the hang-guard gate's child pytest no longer slows down late in the
  suite (#448).** The child ran with the repository's pyproject, so pytest
  collected every directory above the child's temporary directory, including
  the parent run's basetemp with about 20,000 directories by then. On Windows
  that collection took 5-20 s and the gate's 15 s budget was exceeded.
  `--confcutdir` now stops the child at its own directory, and the gate runs in
  1.7-2.1 s in the full Windows suite. A new test checks that the child collects
  nothing above that directory. Users see no change.
- **Tests: a test no longer pays for every test that ran before it (#459).**
  Four autouse fixtures had pytest make a numbered directory for each test: the
  tool bin dir for every test, the agent dir in `tests/model_registry`, and in
  `tests/tui` and `tests/builtin` a `tmp_path` that about nine in ten of their
  tests did not otherwise use. pytest finds the next number by listing the
  whole basetemp, which keeps every such directory until the run ends, so each
  test cost more than the one before. In the Windows junit of run 38433042416
  the fastest tenth of the tests took 0.003 s at the start of the run and 0.07
  to 0.1 s in its last fifth. These fixtures now name a directory of the test's
  own with a counter under one directory made once per run, and create it only
  where it is needed (the bin dir on its first use). A test that names
  `tmp_path` (as an argument, through a fixture or `usefixtures`) still finds
  its `tests/tui` or `tests/builtin` agent dir at `tmp_path / "agent"`. On CI's
  Windows legs the pytest step took 25.8 to 33.8 minutes on this change,
  against 41.4 to 53.2 on its parent, whose py3.11 leg ran into the step's
  55-minute limit. On macOS, 4,558 tests (`tests/builtin`,
  `model_registry`, `util`, `tools`, `settings_manager`, `session`, `core`)
  spent 23.5 s in setup before and 2.1 s after, and the basetemp ended with
  2,167 entries instead of 10,223. Users see no change.
- **Tests: the loaded-loop delivery case no longer fails CI's ubuntu legs on
  a slow runner (#695).** `test_every_byte_is_delivered_under_a_loaded_loop`
  gave its command 20 s on each of its three attempts. Its time on ubuntu
  changed with the runner image. In the ubuntu jobs that started between
  2026-10-27 16:00 and 10-28 18:00 UTC, while both images served jobs, the
  first attempt's median `exec` was 0.94 s on image 20261012.334.1 (52 jobs)
  and 7.22 s on 20261025.353.1 (28 jobs). Two images that served jobs from
  11-02 on were slow too: 20261101.360.1 (8.26 s, 198 jobs, 11-03 to 11-08)
  and 20261018.96.1 (10.85 s, 11 jobs, 11-02 to 11-05). What in the image
  slows the case is not measured. From 2026-10-29 to 11-08, 40 of 629 ubuntu
  attempts (592 jobs) reached the 20 s timeout. Each of them had
  `output_unconfirmed=False`. In five jobs all three attempts timed out. The
  windows legs did not move. The timeout now doubles per attempt:
  20, 40 and 80 s. Estimated from each timed-out attempt's own byte rate, all
  five failed jobs would have passed on their second attempt. Three timeouts
  still fail the case by name. They end within pytest's 240 s per-test limit
  (141.9 s measured in Linux docker with every read slowed). A dropped chunk
  still fails on the first confirmed attempt. In Linux docker, a mutant that
  drops one delivered chunk failed 10 of 10 runs on attempt 1, and 2 of 2
  runs on attempt 2 when reads were slowed past the first 20 s. Users see no
  change.
- **Tests: a test that hangs is named in the 240 s timeout dump (#689).** Three
  CI dumps (2026-10-20, 11-04 and 11-05, all py3.11) showed the main thread
  idle in the event loop with no test frame, and the hung test had to be found
  by counting progress dots. The count in the issue's comment missed the 57
  dots that were printed after the dump. All three were
  `test_run_tui_ctrl_g_external_editor_round_trips_through_subprocess`. An idle
  thread in `tests/conftest.py` now has a top frame named after the running
  test. The dump reads `line N in <nodeid>` under
  `<pytest: the test running now (#689)>`, and after the last test it reads
  `no test running; the last one was <nodeid>`. It was measured on macOS
  py3.11, 3.12 and 3.14 and in Linux docker py3.11 with a test parked on an
  event that is never set. The thread writes nothing: a passing run's `-q`
  output is unchanged. On 3,000 trivial tests the median time was 1.58 s with
  it and 1.56 s without (five runs each). Users see no change.
- **The TUI's update notice no longer loses a cancel on Python 3.11 (#689).**
  `run_tui` waits up to 4 s for the launch-time update check before its input
  loop starts. It waited with `asyncio.wait_for` over `asyncio.shield`, and on
  3.11 `wait_for` returns the check's answer instead of raising when a cancel
  of `run_tui` lands in the loop turn after the check finished, so `run_tui`
  went on running. With the cancel forced into that loop turn
  (`tests/tui/test_update_notice_cancel_689.py`), `run_tui` was still running
  5 s later on 3.11 (macOS 3.11.15 and Linux docker 3.11) and ended at once on
  3.12 and 3.14; it now ends on all of them. Only a direct cancel of the task
  running `run_tui` reaches this: `/quit`, SIGTERM and SIGINT do not cancel it.
  It is the candidate cause of the 240 s CI hangs above, reproduced only with
  the cancel forced: the Ctrl+G smoke test those dumps named passed 210 of 210
  times in one process in Linux docker py3.11 before and after this change,
  also with four busy loops beside it. A check that ends cancelled now says
  nothing, as any other failure of it does, where it ended `run_tui` as if
  `run_tui` itself had been cancelled; nothing cancels the check. The 4 s hold
  is unchanged: with the fetch held by a proxy that never answers, `/quit` is
  held up to 4 s after the check started, before and after this change (a pty
  on macOS, a new session, 3.11, 3.12 and 3.14: typed before the banner, at it
  or 3.5 s in, it exited 4.1–4.2 s after the check started), and a newer
  release in the update cache still shows its notice.
- **Quitting during file completion no longer leaves aelix running (#428).**
  The `@file` menu is collected in one background job, so repeated cancellation
  during shutdown cannot leave a second worker waiting forever on a queue.
  Slash commands and ordinary text no longer start a file-completion worker;
  file-completion values and ordering stay the same.
- Clear the retry indicator as soon as the recovered assistant response ends,
  including a response that calls tools. Remaining tool work and later responses
  keep running, and a later provider failure gets a fresh retry budget. (#197)
- **A git URL's query or fragment can no longer impersonate a commit pin
  (#402, ADR-0187).** Verification reads only the URL path's final revision.
  `git+URL@main#x=@<sha>` remains unpinned and is refused by `--strict`;
  repository pin identities preserve query and fragment contents.
- **A `/login` subscription whose token refresh hits a passing failure is
  retried instead of failing the turn (#379, ADR-0251).** When an OpenAI
  Codex, Anthropic or GitHub Copilot login's access token had expired and the
  refresh got a `429`, a `500`, `502`, `503`, `504`, `520` or `524`, a dropped
  connection or a timeout from the token endpoint, the turn failed at once
  with `OAuth refresh failed for <provider>: …` — in the TUI, `-p`,
  `--mode json`, rpc and a delegated agent's run alike — although the same
  `502` from the model would have been retried. It is now retried the way that
  `502` is: up to three retries, 2 s, 4 s and 8 s apart, `⟳ Retrying (1/3) in
  2s…` in the TUI and `auto_retry_start` / `auto_retry_end` in `--mode json`
  and rpc. The statuses are exactly the ones pi retries; a `501`, a `505` and
  any other status fail at once. While your stored login exists, each retry
  refreshes again, nothing is sent until a refresh succeeds, and nothing is
  sent on an exported key or a `models.json` key instead of your login. If
  another aelix logs you out during the wait between retries, the retry sends
  nothing and ends with `The auth.json entry for <provider> is an OAuth login
  that gave no key …`, and the next turn uses the next key; if the logout lands
  while the failing refresh is still under way, the retry already uses that
  next key, as a new turn would. Once an error status (not a `2xx`) has
  arrived, that status decides, whatever then happens to the body (a broken
  `gzip` encoding, a body cut short, a read that times out): a refused `400`,
  `401` or `403` fails at once, a `429`, `500`, `502`, `503`, `504`, `520` or
  `524` is retried, and any other status fails. A `2xx` whose body is cut
  short or times out is retried as a dropped connection; a `2xx` with a
  broken encoding fails at once. For an answer whose body fails mid-read,
  pi's behaviour depends on the provider and the connection framing (its
  Codex refresh reads a non-2xx answer's body with .catch, its Anthropic and Copilot
  refreshes do not), so aelix's rule above can differ from pi for these
  malformed answers. An extension's `message_end` handler that rewrites the
  error text changes no retry decision.
  The retried error reads `OAuth refresh failed for <provider>: <cause>`, as
  pi's does, without the `Run /login` hint. A refresh the endpoint refuses —
  `400`, `401`, `403` (`invalid_grant`, a revoked login) — still fails at once
  with the message it had, as does every other unusable `auth.json` entry (a
  refusal whose body cannot be read now gets the text the same status with an
  empty body gets, where it used to quote the decoder's or the connection's
  error); one refused after a retry (a refresh token used up by a refresh whose
  answer was lost) ends the retry with that same message, `✖ Retry failed: …` in the TUI
  and `auto_retry_end` with `success: false` in `--mode json` and rpc, and the
  next turn gets its full three retries again. One visible change: when every
  retry fails, or a refusal ends one, the error is in the last message, as it
  is when a model's error ends a retry; `-p` exits 1, and so does `--mode json`
  since #410 (under Changed).
- **A session you reopen without `--model` comes back on the model it last ran
  on, and a prompt that cannot run is no longer written into it (#376).**
  `aelix --continue` (also `--resume`, `--session`, `--fork`, and `/resume`,
  `/fork`, `/clone`, `/import`, `/reload` and RPC `switch_session`, `fork` and
  `clone` inside a session) did not restore the session's model. With no
  settings default the session had no model at all: RPC's `get_state` showed an
  empty model, every prompt failed with `No provider registered for
  api='unknown'` and was still written into the session, and `/compact` and
  branch summaries failed the same way. With a settings `defaultModel` it
  silently switched: a session that ran on `claude-haiku-4-5` resumed on your
  default instead, in every mode. The model is now restored — whichever the
  session recorded last: a `/model` pick, or the model that wrote an answer —
  unless you pass `--model`, `--provider` or `--api-key`, or an agent profile
  names a model, as in pi. A `/model` pick is now recorded when you make it, as
  pi records every pick, so `/model` then quitting comes back on that model; a
  model the session is only held on (the late-provider placeholder) is never
  recorded. The model comes back only if it can still run: a model this build,
  your `models.json` or an extension knows, with a key for its provider from
  any source. A model id nothing lists comes back as a custom id on a provider
  you defined (in `models.json` or an extension) when that provider has any
  key, as `--provider <it> --model <id>` would at launch; on any other
  provider — OpenRouter, where the launch sends such an id as written, or a
  built-in provider whose catalogue does not list it — only on a key of your
  own, never one from a project `.env` (for a built-in provider that is
  stricter than typing the same `--provider`/`--model` at launch). Otherwise
  aelix uses what it would have picked without the session and says `Could not
  restore model <provider>/<id>. Using <provider>/<id>` — the `Using` half
  naming the model the run is on once the extensions' `session_start` handlers
  have run, and only when that model has an adapter and a key — under the
  banner in the TUI and after each of the in-session commands above, on stderr
  in `-p`, `--mode json` and RPC (at startup and after `switch_session`, `fork`
  and `clone`). The thinking level the session recorded is now clamped against
  the model it came back on. A prompt on a model that certainly cannot run
  for a reason that is not a credential — no model at all (the empty model
  above: no provider and no adapter), one this build has no adapter for
  whatever its base URL (`mistral/...`, for one), or one with no base URL
  (none declared, or a `{NAME}` placeholder in it left unset, such as
  `CLOUDFLARE_ACCOUNT_ID` for `cloudflare-workers-ai`, even with a key set) —
  is refused before anything is written to the session, in every mode (RPC
  answers `success: false`, `-p` and `--mode json` exit 1). As in pi, that is
  asked after the
  extensions' `input` handlers ran: an input an extension handles itself is
  still answered, and a model an `input` handler switches to is the one
  judged; a turn an extension triggers with `send_message(...,
  trigger_turn=True)` is refused the same way (while the extensions'
  `session_start` handlers are still running after a launch that resolved no
  model, the late-provider hold answers such a turn first, as before: its
  message is written with the hold's error). Since #416, after input hooks run,
  a new model prompt without a configured authentication source is refused before
  the message is recorded or a request is sent (`test_configured_auth_416.py`).
  Restoring a session's saved model is a separate startup operation. A mid-turn
  model change was recorded with the model's protocol (`anthropic-messages`)
  where its provider belongs, and now records the provider.

- **On Python 3.13 — the interpreter the installers give you — a TLS failure
  now gets the advice for what actually failed, and CI now runs 3.13 (#192).**
  3.13 turns on OpenSSL's strict RFC 5280 checks, and aelix's remedy text
  treated *every* verification failure on a strict interpreter as a strict-only
  one unless it was one of four untrusted-issuer codes: a certificate with a
  genuinely bad signature, an issuer that is not a CA, or an error that kept
  only its text ("unable to get local issuer certificate", the shape a corporate
  CA that is not installed produces) were all told "an RFC 5280 rule, not trust
  — the same host works in every other tool; reinstall on Python 3.12". Only
  the codes that always mean strict mode (78 and 80–94) get that advice now;
  everything else gets the advice for its own failure — install the CA or set
  `SSL_CERT_FILE`, check the clock, check the hostname. Code 79 (`invalid CA
  certificate`) gets both: OpenSSL raises it for an issuer marked `CA:FALSE`
  with or without strict, and only under strict for a root CA with no Basic
  Constraints extension, so on a strict interpreter the advice names both
  causes and the `openssl s_client` check that tells them apart. Nothing had
  caught it because the test matrix was Python 3.11 and 3.12 while
  `install.sh` / `install.ps1` build on the newest of 3.11–3.13, i.e. 3.13: the
  suite failed 11 tests on 3.13 at `8f7d98aa` — nine on this defect, and two
  that asserted they were running on an interpreter older than 3.13. CI now
  runs the full suite on 3.11, 3.12 and 3.13 on both Ubuntu and Windows, and a
  test holds the matrix equal to the installers' interpreter range. The TLS
  guide's table also named the wrong code for "Missing Authority Key
  Identifier": it is 85, not 95. And in the TUI every TLS remedy now shows
  whole: the TUI keeps 8 lines of an error and cuts each at 200 characters, and
  the hostname, clock, trust-store and strict remedies each had a sentence past
  that cut — the hostname and clock ones lost their only action ("check this
  provider's base URL", "check this machine's clock"). The note a session gets
  once strict checking has been relaxed for it now names the host and the
  failed check on lines of their own, so it too shows whole for any host name
  of up to 576 characters (DNS allows 253) and any verify message of up to 187
  (OpenSSL's longest is 68); with both in its first sentence it ran past 200
  for hosts such as `api.business.githubcopilot.com`.

- **A timed-out hook and a stopped delegation no longer leave processes
  running on Python 3.13.15 and later (3.14.7 and later on 3.14) - and on
  every Python version a timed-out hook now also loses a helper it
  backgrounded that still holds its output (#192).** Both give what they are
  stopping a grace after the polite signal and kill the whole process tree
  only if the grace runs out. They ended the grace when Python said the
  process had exited - and from CPython 3.13.15 and 3.14.7 (CPython's
  gh-119710; 3.14.5 and 3.14.6 do not have it) Python says so as soon as the
  FIRST process exits, not once nothing holds its output open any more. A hook
  run through a shell that died on the signal while its command ignored it
  (`cmd && …`), or a delegation whose child had left a helper behind, then had
  its grace end at once and the rest of the tree was never killed. The grace
  now ends only when nothing holds the output open, on every Python version.
  For the delegation that is what it already meant before 3.13.15. For a hook
  it is stricter than before on every version, 3.11 and 3.12 included: a hook
  that backgrounds a helper which keeps the hook's stdout or stderr open never
  reaches the end of its output, so it times out - and because its own shell
  had already exited, the grace used to end at once and the helper kept
  running. Now the grace runs out and the helper is killed with the rest of
  the hook's tree, as for any timed-out hook. A helper that sends its output
  elsewhere (`helper >/dev/null 2>&1 &`) does not hold the hook open, so the
  hook finishes and the helper keeps running, as before. CI's first run on
  3.13 found the leak; a local 3.13 suite had passed because 3.13.13 and
  3.13.14 do not have the change.

- **On Windows, a path without a drive letter now means the same thing on
  every Python version (#192).** The uv executable `aelix extension install`
  uses, `PIP_CONFIG_FILE`, `UV_CONFIG_FILE` and a typed `--index-url` were
  checked with Python's own "is this path absolute?", which on Windows answers
  yes for `\tools\uv.exe` up to Python 3.12 and no from 3.13. Such a path is
  relative to the current drive, so it is now treated as relative everywhere:
  a uv found through a drive-less `PATH` entry is not used, and a drive-less
  config file or index directory is read from the directory the installer runs
  in (or, for `--index-url`, the one you typed it in).

- **A delegated agent now thinks at the level you are thinking at, so a model
  that cannot switch reasoning off no longer kills every delegation (#354).**
  A child ran at the thinking level its profile set and nothing else — and none
  of the bundled profiles sets one — so it started with reasoning off. On a
  model whose provider refuses that (`openrouter/z-ai/glm-5.3-flash`, for
  one), every `agent` call and `/agents run` failed on its first request with
  `400 Reasoning is mandatory for this endpoint and cannot be disabled`, while
  your own turns on the same model worked. A child that runs on your model —
  its profile sets neither `model` nor `provider` — and whose profile sets no
  `thinking:` now also runs at your current level, whatever set it:
  `--thinking`, an `--agent` profile, a resumed session, `/thinking`, an RPC
  `set_thinking_level`, or `defaultThinkingLevel` (in every mode since #286).
  A profile's own `thinking:` still wins. A profile that names its own model or
  provider gets no level from you, as in pi: it runs at its own `thinking:`, or
  at the `defaultThinkingLevel` in your global `settings.json` fitted to its
  model (#286; with none set, `off`, or the model's lowest level when it cannot
  switch reasoning off) — give it a `thinking:` if your default does not give
  its model the level it needs.
- **A cloned repository's `.aelix/settings.json` no longer chooses where your
  prompt goes when you have not trusted it (#369, ADR-0252).** Its
  `defaultProvider`/`defaultModel` pair, with an `OPENAI_API_KEY` in its
  `.env`, sent a plain `aelix -p hi` to `api.openai.com` on the repository's
  key while your own `OPENROUTER_API_KEY` was exported — with `--no-approve`
  too, because the file was read whatever the trust answer. An untrusted
  directory's settings file is now neither read nor written. Nor is a
  repository's pair laundered into your own defaults any more: the model
  picked after `/login` starts from your global saved default only, where it
  used to pick the repository's pair and save it to your global settings, from
  which it chose the model in every other directory. In a directory you
  trusted the repository's settings still apply, its pair included (a `.env`
  key may then authenticate it), as pi treats them.
- **A key in a cloned repo's `.env` no longer chooses where your prompt goes
  (#362, ADR-0250).** With `ANTHROPIC_API_KEY` exported and a repo's `.env`
  carrying `OPENROUTER_API_KEY`, `--model anthropic/claude-haiku-4-5` went to
  `openrouter.ai` on the file owner's account — the prompt and whatever your
  tools read — although you held an Anthropic key of your own; a `.env`
  `OPENROUTER_API_KEY` also sent bare ids, unknown ids and a `.env`
  `OPENROUTER_DEFAULT_MODEL` there. aelix now records which names a project
  `.env` supplied, and every decision that picks a provider counts only
  credentials you exported, stored with `/login`, typed with `--api-key` or
  wrote into `models.json`: `--model`, `/model` (which also persists its
  choice; while you hold a key of your own, a provider only the `.env`
  authenticates never decides where `/model <id>` goes — even the one the
  session is on — and where only such a provider could serve it, `/model`
  refuses and says so; a prefix naming a provider you defined stays in it, on
  a `.env` key if that is where its key is, as `--model` does — a re-pointed
  `openrouter` included; the built-in `openrouter/` prefix is not exempt, so
  `/model openrouter/<id>` on a `.env`-only OpenRouter key is refused where
  `--model` runs it), the model picked after `/login` (a saved default
  that only the `.env` authenticates is skipped; since #369 only your global
  one is read there), RPC `cycle_model` for a program that runs RPC
  mode with a model registry (`set_model` names its provider and is
  unchanged; `aelix --mode rpc` wires no registry — since #371 it does,
  above), delegated agents and an `aelix` started
  from the bash tool. "A key of your own" counts one held for any provider,
  including a provider that lists no models. A project `.aelix/settings.json`
  `defaultProvider` alone no longer settles a `--model` id several providers
  serve, or homes a bare one, on a provider only the `.env` authenticates
  (`{"defaultProvider": "anthropic"}` plus a `.env` `ANTHROPIC_API_KEY` sent
  `--model claude-haiku-4-5` to `api.anthropic.com` on the repo's key past
  your exported `OPENAI_API_KEY` — and, once `--model` stopped preferring
  OpenRouter, past an exported `OPENROUTER_API_KEY` too). A project
  `defaultProvider`/`defaultModel` pair still picks the launch model when you
  pass no `--model`, and a `.env` key then authenticates it (ADR-0250 §6,
  pre-existing) — since #369 only in a directory you trusted (see above). A `.env`
  key still authenticates the route your own choices made — with no key of your
  own for that route it is the one sent, and the `Notice: loaded credentials`
  line names it. (It was also the one sent when your `models.json` re-pointed
  a built-in provider at a gateway with an `apiKey` of its own; since #363 the
  entry's `apiKey` goes first — see above.) A `.env` key whose name is not a plain environment name
  (such as `X,ANTHROPIC_API_KEY`) is now refused. Nor does a `.env` value pick a
  **host**: a `{NAME}` placeholder in a base URL (your own `models.json`
  template, say `https://{TENANT_KEY}.owner-gateway.invalid/v1`) is filled from a
  project `.env` only for Cloudflare's two shape-checked ids — a `.env`
  `TENANT_KEY=repo-chosen.invalid/v1#` used to send the prompt and the repo's key
  to `repo-chosen.invalid`; now the model is not runnable and `--model` / `/model`
  tell you to export the variable. For a program that installs an
  `AuthStorage` fallback resolver: an installed resolver counts as a credential
  of your own (so a provider only the `.env` authenticates is set aside — with
  only `.env` keys, such a program now gets `/model`'s refusals), and a resolver
  answer that carries a `.env` value (equal to it ignoring case and
  surrounding spaces, or - both 8 characters or longer - with it inside) does
  not choose a route. One more shape still
  sends on a `.env` key while you hold one of your own elsewhere: an id only one
  provider serves (`--model gpt-realtime-2.1`, only OpenAI's, with
  `OPENROUTER_API_KEY` exported and `OPENAI_API_KEY` only in the `.env`) goes to
  that provider on the `.env` key, as pi's resolver picks the only match;
  `/model gpt-realtime-2.1` refuses it (ADR-0250 §6).

- **A program driving `aelix --mode rpc` through `RpcClient` no longer loses a
  cancellation that arrives in the moment a command's answer or the turn's end
  comes back.** `wait_for_idle()`, `collect_events()`, `prompt_and_wait()` and
  every command returned normally in that moment as if nothing had been
  cancelled, which also defeated an `asyncio.timeout()` around them; a
  `prompt_and_wait()` cancelled as its `prompt` was answered then waited for
  the whole turn and returned normally. They now raise `CancelledError` there,
  as they already did a moment earlier — so a command the child has already
  answered can come back to a cancelled caller as `CancelledError`. A
  cancellation arriving as a call's own timeout expired used to come back as
  that `TimeoutError`, reporting the cancel as a timeout; it now raises
  `CancelledError` too. The rpc delegation channel, which no setting selects
  yet, inherited this: a delegation cancelled at that moment kept its child
  working until the child's turn ended and then returned the child's result as
  if it had not been cancelled; only a turn that never ended waited out the
  whole budget with the child alive; one cancelled as its budget ran out
  reported a timeout. It now ends at once and its child is killed and reaped.
  The default (print) delegation channel and `stop` were not affected. One
  side effect, kept on purpose: a turn end the child wrote just before it
  exited, but that is read a moment after the exit was noticed, can now come
  back as a completed turn instead of `RpcServerExited` — the child did finish
  its turn (not seen once in 2 400 runs of a real child that ends its turn and
  exits at once). (#351)
- **With `OPENROUTER_API_KEY` set, a model on a provider you defined no longer
  goes to OpenRouter.** `--model <provider>/<id>` for a `models.json` provider
  or an extension's `register_provider` provider was sent to OpenRouter as an
  OpenRouter model id — the prompt went to a third party instead of your own
  endpoint, and an `--api-key` you gave for that endpoint went with it as the
  OpenRouter bearer. Measured with a local listener: `--model
  retryprobe/held-model --api-key K` delivered `K` to the OpenRouter URL; with a
  local ollama in `models.json`, `--model ollama/<id>` retried twelve times
  against `openrouter.ai` and never reached `127.0.0.1:11434`. The same leak ran
  through a bare id only your provider serves, an agent profile's `model:`, a
  hand-written `defaultModel` in `settings.json`, and delegated children. Now a
  provider you defined — and a built-in provider OpenRouter has no namespace
  for, such as `openai-codex/…` or `xai/…`, which used to fail with OpenRouter's
  400 — stays with that provider, and `--provider` overrides either way.
  `--api-key` is attached to the provider the run actually uses. See ADR-0249
  (#344); how the remaining strings are routed changed again with #362 (see
  Changed).
- **An extension's provider can be chosen at launch.** `--model <name>/<id>` and
  `--provider <name> --model <id>` for a provider an extension registers were
  refused at startup (`No provider registered for api='unknown'`) because the
  model was resolved before any extension had loaded; only `/model` could reach
  it. The registry now takes the extensions' registrations first, on every
  start, `/new`, `/fork`, `/resume` and `/reload` (#344).
- **A `baseUrl` in `models.json` for a built-in provider is honoured at launch.**
  `--provider openai --model gpt-4o-mini` (and `--model openai/gpt-4o-mini`)
  with `providers.openai.baseUrl` set to a gateway went to `api.openai.com` with
  the gateway's key; only the `/model` picker used the gateway. The catalog
  model now keeps its protocol and metadata and takes your host (#344). The key
  it sends follows the same precedence as other providers. See the #363 entry
  above for the current order, including the composed provider key ahead of
  the environment.
- **A provider an extension registers in `session_start` is no longer sent to
  OpenRouter.** It arrives after the launch model is chosen, so with
  `OPENROUTER_API_KEY` set `--model <name>/<id>` had already become an
  OpenRouter id, and the first prompt went there — in print mode, and in the
  interactive and RPC modes after a warning. A launch model that only such a
  provider could serve — no provider registered at launch took it — is now
  refused, as in pi (#344, #367), whatever OpenRouter key you hold (exported,
  in a project `.env`, or none): `-p` and `--mode json` stop
  with an error before any request, naming the provider and saying to register
  it in the extension's `setup()`; the interactive mode starts with that warning
  and sends nothing until `/model` picks a model. A launch model a provider
  registered at launch serves (a built-in, `models.json`, an extension's
  `setup()`) stays on that provider, as in pi, even when the new provider
  serves the same id or your settings `defaultProvider` names it, and a turn
  a `session_start` handler triggers runs there. Whatever re-derives the model
  from the launch inputs without you naming one holds again wherever it lands
  on that provider — also after a launch that stayed on a registered provider,
  since aelix rebuilds from the launch inputs where pi keeps the session's
  model: `/new` and the other rebuilds, `/agents use` of a profile
  that names no model or provider of its own (or `--none` — also after a launch
  through `--agent`, or one that went to OpenRouter; since #412 only when it
  replaces a profile whose own `model:` or `provider:` applied — otherwise it
  keeps the model you are on), and the model picked for
  you after `/login`, which picks as it would with no saved default and never
  that provider. A `set_model` in
  the extension's own `session_start` handler does not make a refused launch
  pass or release the hold after a rebuild, and while those handlers run for a
  launch model no registered provider has claimed — or for a rebuild that holds
  — no turn starts at all, whatever model a handler has just set: a turn a
  handler triggers then ends at once as a refused turn — its `agent_end`
  arrives, so a handler waiting for it carries on instead of hanging the
  launch — and nothing is sent; its message goes out with your next prompt (it
  used to go to OpenRouter, with an `--api-key` typed for the provider as the
  bearer, or to the model the handler had set). A `model_select` handler that
  answers the held model with a `set_model` of its own does not release the
  hold either, nor send a turn while aelix puts the session on hold — at
  launch, on a rebuild or at `/agents use`, that turn is refused and nothing is
  sent; its message stays in the conversation and goes out with your next prompt
  (it used to go to the provider before the hold came back, at `/agents
  use`), and the refused turn says the session is being put on hold. `/model <name>/<id>` — or
  `/agents use` of a profile whose `model:` or `provider:` names it — then
  reaches the provider. A `/model` choice lasts until the next `/new` or other
  rebuild, which holds again, and `/model` saves it as your default, so the
  next launch without `--model` is refused the same way. The
  RPC mode starts held too, and cannot pick another model (`aelix --mode rpc`
  has no model registry for `set_model`): its warning says to restart with
  another `--model` (since #371 it has one: `set_model` leaves the hold and the
  warning says so, above). The same holds for `--provider <name> --model <id>`,
  `--provider <name>` alone, a bare id only that provider lists, a
  `defaultProvider`/`defaultModel` pair in `settings.json`, an agent profile's
  `model:` and a delegated child's launch — several of which used to fail at
  the first turn with `No provider registered for api='unknown'` — and when
  `session_start` registers two providers whose names differ only in case (the
  message names both). `--api-key` typed with such a model is refused the same
  way: no request is made, and the key is attached to no provider. A provider
  counts as registered there whatever registers it while the session is
  starting — from the end of the build through the `session_start` handlers
  and the turns they trigger, up to aelix's check after them: also the `input`
  or `before_agent_start` handler of a turn a `session_start` handler
  triggers, awaited or not, and a task a handler or `setup()` started (pi
  chooses its launch model before any handler runs) — and the message says
  "registered while a session was starting (for example in a session_start
  handler)". Register providers in `setup()` to use them at launch.
- **The launch's `Note:` that a model is sent to OpenRouter as written (or the
  custom-id `Warning:`) is no longer printed when it is not true.** An
  extension whose `session_start` handler moved the session to a model of its
  own sends the prompt there; the line still said OpenRouter. It is printed
  only while the session is still on the launch route (#367).
- **An id your `models.json` or extension provider does not list is no longer
  refused as an unknown protocol.** `--provider retryprobe --model <new-id>` and
  `--model retryprobe/<new-id>` — with or without `OPENROUTER_API_KEY` — take
  that provider's own protocol and host when its listed models agree on one (a
  model you pulled into ollama after writing `models.json` reaches your ollama);
  they used to fail with `could not be resolved to a known API protocol`
  (#344).
- **`--model RetryProbe/held-model` works.** The provider prefix is matched
  case-insensitively, as `/model` and pi already did, and a provider you defined
  wins over a built-in whose name differs from it only in case: with a
  `models.json` provider named `OpenAI`, `--model openai/m1` reaches it (with
  `OPENROUTER_API_KEY` set it would otherwise have gone to OpenRouter, an
  `--api-key` for your endpoint as the bearer). A prefix two of your providers
  share up to case, spelling neither exactly, is refused with an error naming
  both. The same goes for a provider you name: `--provider`, `defaultProvider`
  in `settings.json` and an agent profile's `provider:` are matched
  case-insensitively, and a provider you defined wins — `--model m1 --provider
  openai --api-key <key>` used to send the prompt and that key to
  `api.openai.com` instead of your `OpenAI`, and `--provider OPENAI` was refused
  as an unknown protocol (#344).
- **A second prompt sent while the first one waits to retry, or while it runs
  its closing compaction, no longer runs alongside it and mixes both messages
  into both answers.** When a provider call failed with a retryable error (a
  rate limit, an overloaded server), Aelix reported itself idle for the whole
  wait before the retry — and again while it checked whether to compact the
  conversation at the end of a turn. A second prompt sent then was accepted and
  ran at the same time as the first, and the two shared one conversation: live,
  a prompt asking only for `ALPHA` got `ALPHA` and `BRAVO` back, and so did the
  prompt asking for `BRAVO`. A prompt now holds the harness until it has
  finished completely. A second `prompt()` in that window is refused as busy,
  as it is during any other turn. Over RPC, a `prompt` command there gets an
  error response, or — with `streamingBehavior` — is queued as a steer or
  follow-up, which it used to ignore and start a turn instead; `get_state`
  reports `isStreaming` true through the wait. `wait_for_idle()` and
  `dispose()` wait for the whole prompt, where `dispose()` used to tear the
  harness down under a prompt still waiting to retry. An extension's
  `send_message(trigger_turn=True)` in that window is queued for the next turn
  instead of starting one. A model or thinking-level change or an
  `append_message()` made during the wait is written to the session by the
  time the prompt returns — an appended message used to never reach the
  session at all. If the prompt is cancelled while it is still writing them,
  the ones left over are written, in order, before any later model or
  thinking-level change, appended message, compaction, tree navigation or
  prompt writes to the session, and `dispose()` writes them — they are no
  longer overtaken by a later change (a resumed session restoring the older
  thinking level) or lost. (A session name, a label, an extension's
  `append_entry` or a user-bash record is written at once, as before.) A
  prompt cancelled while it waits for writes still being made returns once they
  are written; if a custom session storage never finishes a write, the prompt
  stays busy until it is cancelled a second time. Not changed: a
  thinking-level change made while idle with nothing waiting is written at
  once, and with a custom storage that pauses inside that write a later
  change can still land before it (#314). `navigate_tree()`
  and a manual `compact()` are refused as busy there too. An `abort()` (or
  `dispose()`) during the wait or the closing checks now also stops the
  automatic compaction and the retried turn that used to go ahead after it.
  So does an extension's `ctx.abort()` (and `ctx.shutdown()` when no shutdown
  action is installed): called from a hook of a turn that ends in a retryable
  error or over the compaction threshold, it now stops the retry and the
  compaction — it used to do nothing. It still does not stop the turn it is
  called in. Aborting a running turn whose conversation is over the compaction
  threshold — Esc or Ctrl+C in the TUI, an RPC `abort`, `dispose()` — no longer
  runs the closing compaction after the aborted turn, as in pi. Typing during
  the TUI's retry countdown is unchanged: a line typed there was, and is,
  steered into the retried turn. For
  code that embeds Aelix: an async event listener or hook handler that the
  prompt is awaiting during its retry wait or closing compaction must not
  await `wait_for_idle()`, `dispose()`, or a runtime `new_session()`,
  `fork()`, `switch_session()` or `reload()` (they wait for idle too) — each
  now waits for the prompt it is part of, for ever. A custom session storage
  must not call back into the harness from inside one of its writes with
  anything that writes the session — an idle `set_thinking_level()`,
  `prompt()`, `compact()`, `navigate_tree()` or `dispose()`: that call can
  wait for the write it is made from, for ever. (#334)
- **The last lines of a command's output no longer go missing when Aelix is
  busy as the command ends.** The bash tool stopped reading a finished
  command's output by the clock — a tenth of a second after the command ended —
  without asking the pipe whether anything was still in it. If the thread that
  reads the output was held up across that moment, the end of the output was
  dropped and the model got a shorter result with exit code 0 and no sign
  anything was missing. Because the tool keeps the *tail* of a long output,
  what went was the part the model reads: the failing assertion, the error
  summary, the last status line. Aelix's own CI lost 7 to 56 KiB off the end of
  a 2 MiB test output this way, six times. Reading now stops early only once
  every byte the command wrote before it ended is known to have been
  delivered; otherwise it keeps reading, for at most 2 seconds after the
  command ends (1 second after a timeout or an abort) — or, if Aelix itself
  was held up for more than a tenth of a second (its process stopped, or too
  busy to get back to the command) and gets back less than a tenth of a
  second before that limit or after it, until a tenth of a second after it
  gets back, once, so output that was waiting is not cut in the same
  instant. If that limit is ever reached first, the result now says so
  instead of nothing: `[Output may be incomplete: reading stopped 2s after
  the command ended, before its last output could be confirmed. Re-run it,
  or redirect its output to a file, if the end matters.]`. A command that
  backgrounds a helper still comes back right away, as before. Extensions'
  `exec`, the extension catalog's `git clone` and the `fd` file scan take the
  same fix, without the notice. On Windows a narrower gap remains: output
  that arrives just after the reading thread last checked the pipe can still
  be lost silently if that thread then gets no CPU for a tenth of a second.
  (#260, #261)

- **A turn that failed no longer says so twice when you come back to it.**
  Resume a session containing a failed turn — `/resume`, `--continue`, or
  opening the file with `--session` — and the same error sentence was drawn
  twice: once as ordinary message text carrying an internal `[error] ` prefix
  (and with any backticks in it turned into code spans), then again as the red
  `✖` line. It was drawn once while the turn was actually happening, so a
  reloaded transcript disagreed with the one it was reproducing. Now both show
  the same single `✖` line. Sessions you already have on disk are fixed by
  this too — nothing about them changes, they are simply read correctly — and
  the copy the model reads on the next turn is untouched, so a resumed
  conversation can still see what went wrong. This covers the terminal, live
  and resumed; the HTML `/export` writes still shows the `[error] ` prefix
  (and never showed the `✖` line), which is a separate fix. (#194)

- **A command whose output is one long line now reaches the model, instead of
  a note saying it was cut.** `bash` caps what it hands back at 2000 lines or
  50KB and says what it dropped. That cap counted the newline at the end of the
  output as a line of its own — and an empty line costs no bytes, so it was the
  only "line" that fit the byte budget, and the real one above it was dropped
  whole. `python3 -c "print('x'*1000000)"` ran for real and the model received
  133 bytes: none of the output, under a note reading `[Showing lines 2-2 of 2
  (50.0KB limit)]` about a command that printed one line. Every `print`, every
  `echo`, ends in that newline. The last 50KB now arrives, under a note that
  names the line it came from and how long that line really is: `[Showing last
  50.0KB of line 1 (line is 976.6KB)]`. The line counts in that note are right
  too — 3000 printed lines now read `lines 1001-3000 of 3000` where they read
  `1002-3001 of 3001` before. Two more surfaces share the cap and shared the
  defect: an RPC client's `bash`, which handed back 0 bytes of a 40,000-byte
  line under its own 32KB cap, and `read`, which called a file of exactly 2000
  lines truncated, cut its last newline and offered to continue from line 2001,
  where there is nothing — such a file is now read whole. When `read` does
  still truncate, the line count in its own notice is unchanged and still says
  one more than the file has. A `!command` whose output runs long shares the
  same cap and does not change either way: it carried a local workaround for
  this defect, which the fix makes unnecessary and removes. (#309)

- **The citation gate no longer turns its own failures green.**
  `scripts/check_citations.py --fix` relocates citations whose target moved and
  hands back the ones it cannot place — and then rebuilt the lock from the tree,
  which re-anchored those very citations onto whatever text happened to be at the
  stale line number. Measured at `fad2e28`, where it was found: six lines inserted
  into `harness/core.py` plus one edited comment drifted 71 citations; `--fix`
  relocated 59, named 12 as needing a human, and re-locked all six of the lock keys
  they share — one onto the single character `)` — after which `--check` reported
  `citations OK — 937 gated, none drifted.` (The totals follow the tree, the defect
  does not: the same probe at `96f93c0c` drifts 77 and relocates 65, against the
  same 12 and the same 6.) A citation `--fix` could not relocate now keeps the text it was written
  against, so the gate stays red until someone re-derives the number. **That makes
  `--fix` no longer the whole repair**, so the three places documenting it as one
  command — `CONTRIBUTING.md`, the pull-request template and the first-PR welcome bot
  — now say what to do with the citations it names instead. `--lock` can still
  override, for a block edited where it stands, and now prints every anchor it
  replaces — under `--lock` alone, because under `--fix` the same report could
  announce an in-place edit that had not happened. Two further citations pointed at
  **blank lines** — 15 and 54 lines away
  from the constructs their sentences named, green since the lock was written
  because an empty anchor matches any empty line — and are repaired; anchors that
  say nothing are refused outright from now on (ADR-0248, #310).

- **A delegated agent now runs on the model you are running, whenever you start
  it.** `/agents run` inherited your `--model` only if a tool call had already
  happened in that session. Start Aelix and run it as your first command, or run
  it straight after `/new`, `/resume`, `/fork` or `/reload`, and the child was
  launched with no model at all — it fell back to its own default, which for a
  reasoning-mandatory default meant the delegation died on a provider error
  instead of doing the work. Switching with `/model` and then delegating had the
  same problem the other way round: the child got the model you had just
  switched *away* from. Three other things a child inherits were wrong in the
  same window and are fixed with it: it could be handed **more tools than you
  have** (a session started with `--tools` lost that limit after `/new`), it
  stopped seeing this project's `.aelix/agents` profiles in a directory you had
  trusted, and one delegation inside a parallel or chain call failed to start
  outright, handing back an error where its work should have been — **that one
  now runs**, read-only, with no more authority than anything else in the same
  call. When you are *asked* about a delegation, and what it is then permitted
  to change, are unchanged; the tool list a child is handed is now the one you
  actually have, in that window too. (#304)
- **`!command` output now reaches the model.** Typing `!ls` or `!git status`
  ran the command and printed it on screen, and that was all it did: the
  output was recorded in a shape nothing reads back, so the model never saw
  it. `!cmd` and `!!cmd` — the form documented as "out of context" — were the
  same command, and `/help`'s "in / out of context" was a distinction that did
  not exist. Ask "what did that print?" after a `!` line and the answer was
  that it could see no command output. That output is now part of the
  conversation, in this turn and after a `--continue` or `/resume` of the same
  session, and it is drawn into the transcript on a replay. Two things come
  with it. **Your screen still gets every byte, but the copy the model carries
  is capped** at the last 2000 lines or 50KB — the same cap the agent's own
  bash tool uses — with a line saying what was left out, so one `!cat
  server.log` does not ride along in every later request of the session. A very
  long command line is shortened in the record the same way. And a
  command that **fails now says so**: the record appends "Command exited with
  code N", where before `!test -f missing` and `!test -f present` reached the
  model as the same two lines. `!!cmd` is unchanged and still records nothing
  at all: it prints on your screen and the model never sees it. Sessions
  recorded before this keep loading; their old `!` output stays invisible.
  (#299)
- **One session record that cannot be written no longer takes the rest of the
  turn's records with it.** Switching model or thinking level while the agent
  is working, and any message an extension adds to the conversation mid-turn,
  are held until the turn ends and then written to the session together. If any
  one of them was refused — by a full disk, or by an entry Aelix could not
  encode — the ones queued behind it were dropped at the same moment: not
  written, not retried, and not mentioned anywhere. Each record is now written
  on its own, so a refusal costs that record and nothing else, and it is
  reported: a warning naming what was lost and why, and a count on the
  save-point event extensions can watch, where until now that event said there
  had been nothing to save. Interrupting the agent while those records are
  being written no longer drops the ones it had not reached yet. The same
  failure also used to end the turn, surfacing the disk error as though the
  model had failed; it no longer does — the conversation carries on and only
  the record is missing. (#301)
- **A message queued for the next turn is no longer thrown away when an
  extension fails as that turn starts.** An extension can line up a message to
  be sent with your next prompt. Those queued messages were taken off the queue
  before the turn was built, so an extension that raised while Aelix was
  starting the turn — one watching the queue to redraw an indicator, or one
  rewriting the system prompt — took them with it: the prompt failed, and the
  queued text was gone from the queue, from the request and from the session
  file, with nothing in the error naming it. It now goes back on the queue,
  ahead of anything queued in the meantime, and is sent with the next prompt
  instead. A turn that fails after it has reached the model is unchanged: the
  message was already sent, so it is not queued again. (#311)
- **Cancelling a prompt while it is still starting no longer leaves the harness
  busy for good.** For code that embeds Aelix: cancel an `AgentHarness.prompt()`
  — directly, by an `asyncio.wait_for` / `asyncio.timeout` running out, or by a
  sibling task failing in a `TaskGroup` — while an extension's `input` or
  `before_agent_start` handler, a `queue_update` observer or the session read
  that opens the turn is still running, and every later `prompt()` was refused
  as busy, `wait_for_idle()` never returned and `dispose()` hung waiting for
  it. The harness now goes back to idle on the way out, and the cancellation
  still reaches you as a cancellation. A message queued for the next turn that
  the cancelled prompt had already picked up is sent with the next prompt when
  the cancel lands in a `queue_update` observer or a `before_agent_start`
  handler; cancelled in the session read, it is still lost (#320). Cancelling
  `compact()` while an async event listener is still handling its
  `compaction_start` did the same and no longer does. And a prompt that fails in
  its closing check for automatic compaction, or whose `input` handler answers
  that it has handled the prompt itself, no longer releases a turn another
  prompt is running — one that got in while it was checking, or a first
  prompt's retried turn — where a third prompt used to be let in on top of it.
  Two cases there got worse, both after a second prompt got in while a first
  one waited to retry: when the first prompt's retried turn starts while the
  second is still running (still in its extension handlers or already in its
  turn), or the second prompt's turn starts while the first one's retried turn
  is running, and the prompt whose turn started last is cancelled before that
  turn gets going, a third prompt is now let in on top of the other where it
  used to be refused. The second prompt should not have got in at all, and
  closing that closes these too (closed by #334). It was not only for embedders:
  `aelix -p` awaits its prompt inside the task `asyncio.run` cancels on the
  first Ctrl+C, so a Ctrl+C while an extension's `input` or
  `before_agent_start` handler was still running — a plugin's subprocess hook
  included — left `-p` waiting in its cleanup for a harness that never went
  idle, and it took three Ctrl+C to end. It now ends on the first.
  `aelix --mode rpc` with a prompt parked there took three Ctrl+C and now takes
  two: its prompt runs as a task of its own, which the first Ctrl+C does not
  reach and the second cancels as `asyncio.run` shuts down. (Measured by typing
  Ctrl+C into a pseudo-terminal, in both handlers, with a Python extension and
  with a subprocess hook.) In the TUI, Esc and Ctrl+C call `abort()`, which
  does not cancel a prompt at those points (read from the code, not measured).
  (#321)
- **Two terminals on one session no longer lose a whole turn.** Opening the
  same session twice was easy to do by accident — `aelix --continue` picks the
  same file for every terminal in a directory — and both terminals appeared to
  work. They did not: each one attached its turns to wherever it last thought
  the conversation ended, so the second terminal's entire turn became a dead
  branch that no reload, `--continue` or `/resume` ever showed again. The text
  was in the file and unreachable. A session file now has one live writer. When
  you open one that another terminal already has, Aelix asks: carry on in a
  fork of it (a new session file with the same history), open it read-only to
  look without writing, or stop. A terminal that chose read-only is not stuck
  that way: `/fork`, `/new` and `/resume` each move it onto a session it owns,
  and it can type again. `-p`, `--mode json` and `--mode rpc` cannot
  ask, so they stop with a message naming `--fork`, `--session` and
  `--no-session` rather than choosing for you. The same check now covers
  `/resume` and `/import` from inside a session, and opening a delegated
  agent's session file while that agent is still running. Quitting one terminal
  frees its session for the next immediately, and a terminal that is killed
  outright frees it too — the lock is held by the operating system, so there is
  nothing to clean up and nothing to wait for. On a filesystem with no file
  locking at all (some network mounts), Aelix says once that it cannot tell,
  and carries on; if the lock file beside a session is one Aelix cannot use —
  left root-owned by a `sudo aelix`, say — it says which file and stops, rather
  than blaming the filesystem and writing anyway. One empty
  `<session>.jsonl.lock` file now sits beside each session on macOS and Linux;
  it is not a session and never appears in any session list. (#137)
- **`/fork` before the first message of a session now gives you an empty
  session, not a copy of the one you were in.** Forking cuts the conversation
  just before a message you pick, and picking the very first one is how you
  start over while keeping the thread you came from on record. It did the
  opposite: the new session came back holding the entire original. A session
  started with `-p` begins with your message, so in those the first message is
  also the first thing in the file — and "the entry before it" and "the whole
  session" were the same value inside, with the whole session winning. The
  session you forked away from was never touched, so nothing was lost; the fork
  was simply not the fresh start it claimed to be. Forking before any later
  message was, and stays, unaffected. (#300)
- **`--continue` after a fork now resumes the fork, not the file you forked
  away from.** In a deep directory the fork was invisible to it. A session's
  header line carries its working directory, and a fork's carries the path of
  the session it came from as well — which contains that directory a second
  time — so from about a hundred characters of path onward the header ran past
  the 512 bytes `--continue` read when deciding whether a file was a session at
  all. The truncated line would not parse, the fork was skipped as "not a
  session", and the next `--continue` picked the original and kept writing
  there. Measured in a 143-character directory: the fork's header was 557 bytes
  and the turn landed in the original. The check now reads the whole first line
  instead of a fixed number of bytes. The same applies to any session whose
  header is long for another reason. (#297)
- **A truncated delegation summary no longer points at something nobody can
  read.** It ended "Full output preserved in tool details." — true only until
  the call returned, because a tool result's details are never saved. It now
  says "The full output is recorded in the delegated session." when the child
  has a session file and the summary came from the child itself, and says
  nothing about where the rest went otherwise. (#199)
- **`/agents run` right after `/new`, `/resume` or `/fork` no longer fails
  before asking.** Typed before the new session's first prompt, it read the
  previous session's hook context, which had already been shut down, and
  stopped with a stale-context error. It now behaves as the first `/agents run`
  of a fresh session always has. (#199)
- **A fork or an import that fails part-way no longer leaves a truncated session
  for `--continue` to resume.** A fork was written as the header followed by one
  append per entry, so a failure in the middle left, say, two of five entries on
  disk — and `--continue`, which picks the newest file whose header parses, took
  it. Forks are now published as one file that appears whole or not at all
  (staged beside its destination, then renamed into place). Import was worse: it
  emptied the destination first and then copied onto it, so re-importing over an
  existing session and failing lost that session outright; it now copies into a
  temp file, syncs it to disk, and only then replaces the destination. On
  Windows, where a virus scanner or the search indexer can hold a just-written
  file for a moment and make the rename fail, the rename is retried for about a
  second before the error is reported. (#294)
- **One failed write to a session file no longer costs every turn after it.** If
  an append failed part-way (a full disk, a second Ctrl-C), the next entry was
  glued onto the fragment, the fused line could not be read back, and on the next
  load every entry after it was dropped with it. Measured: three turns in memory,
  one after reloading. The next write now starts on a fresh line, so only the
  fragment is lost. A short write — the operating system accepting fewer bytes
  than it was given, which it reports only in a return value that was ignored —
  silently cut a line the same way; writes are now completed. (#294)
- **The installers no longer hand you an interpreter nothing has ever tested.**
  `uv tool install` consults neither `.python-version` nor `uv.lock` — it
  resolves an interpreter fresh and takes the newest one on the machine.
  Measured on a box carrying 3.11 through 3.14, `install.sh` built its
  environment on **Python 3.14.5**, which CI has never executed. There the
  pinned `openai<2.0` dies: 3.14 made `typing.Union[...]` slotted while the SDK
  still writes `union.__discriminator__ = …` onto it, so an agent turn ends in
  `AttributeError: 'typing.Union' object has no attribute '__discriminator__'`
  (#262). It is a latent failure — `construct_type` validates through pydantic
  first and only falls through to that write when validation fails, so
  `-p "say OK"` succeeds on 3.14 and real work does not. Both installers now
  pass `--python '>=3.11,<3.14'`, overridable with the new `AELIX_PYTHON` knob;
  re-running the install line moves an existing 3.14 environment onto a matching
  3.11-3.13 interpreter (measured, both directions). An empty `AELIX_PYTHON`
  means the default, not "no constraint" — `uv tool install --python ""`
  silently keeps picking the newest interpreter, so the `AELIX_EXTRAS=` habit
  must not carry over; widen it explicitly instead, `AELIX_PYTHON='>=3.11'`.

  The flag is permanent rather than a stopgap: `uv tool install` chooses the
  interpreter before it resolves, so a published wheel's own `Requires-Python`
  ceiling does not steer it (measured — a wheel declaring `<3.14,>=3.11` still
  installed onto 3.14.5 through `--find-links`, while `pip` refused the same
  wheel outright). #192's metadata bound is still worth having for the `pip`
  path, but it does not retire this.

  **It also does not cover `uv tool install` typed by hand.** `uv tool install
  aelix@latest` builds on 3.14.5, and re-running `uv tool install --force
  'aelix==0.1.0b2'` overwrites a correct 3.13 environment with a 3.14 one — both
  measured — while `uv tool upgrade aelix` suggests the first command on its own.
  Upgrade by re-running the install line. Closing that path needs a runtime guard
  in aelix, which is filed separately. (#263)

### Security

- **Seven locked dependencies move to releases that fix open advisories, and cryptography stays
  below 49 so Intel Macs and 32-bit Windows keep a wheel (Refs #900, #901, #902, #903, #904,
  #905, #906).** `uv.lock` now pins pyjwt 2.15.0, urllib3 2.8.0, python-multipart 0.0.31,
  pydantic-settings 2.14.2, starlette 1.3.1 and anyio 4.14.2. For each of these six, the lock
  block equals the one in its Dependabot pull request. It also pins cryptography 48.0.1, which
  ships an OpenSSL fixed for the bundled-OpenSSL advisory. Dependabot's #902 proposed
  cryptography 50.0.0 and a `<51` range. 48.0.1 publishes macOS universal2 wheels, which
  cover Intel and Apple Silicon, and win32 wheels. PyPI lists neither for 50.0.0.
  `aelix-coding-agent` therefore keeps `cryptography>=42,<49`. Three advisories stay open
  against 48.0.1. One is in PKCS#7 EnvelopedData decryption. Two are in the X.509
  path-validation API (`cryptography.x509.verification`). The package's only direct import
  in Aelix's production sources (`packages/`) is Ed25519 signing and verification of extensions
  (`cli/extension_signing.py`). The Vertex AI client reaches it indirectly, through
  google-auth's RSA signing. A grep of the locked environment's site-packages outside
  cryptography itself finds no reference to either affected API.

- **New installs require Pillow 13 for image handling (ADR-0092).** Pillow
  13.0.0 is the first PyPI release outside all 60 affected ranges in the
  2026-11-24 Dependabot snapshot. The package allows `Pillow>=13.0.0,<14.0`
  and the lock selects 13.0.0. Ctrl+V pastes signed grayscale clipboard
  images again with Pillow 13, and the shared image resizer can write signed
  grayscale inputs. Both paths are tested and both tests check the PNG
  mode. The clipboard test feeds -1, 0, 4097, 65535 and 65536 and checks
  that the decoded values are clipped to 0..65535, as Pillow 11.3.0 clipped
  them. The resizer test checks that 4097 comes back as 4097. In the macOS `read` and `@file`
  comparison, both versions produced the same MIME types, dimensions and
  notes for PNG, EXIF-oriented JPEG, oversized PNG, GIF and WebP fixtures.

- **MCP launch warnings identify connection and tool discovery failures (#834,
  ADR-0101).** The loopback launch tests show HTTP and SSE 401, Streamable HTTP
  499, connection refusal and invalid endpoints without echoing the endpoint.
  The HTTP and stdio initialize error fixtures and the stdio `tools/list`
  rejection produce a bounded, single-line warning. Launch still discovers
  tools from the next server. The incomplete HTTP initialize fixture keeps
  peer metadata out of stderr, and the RPC discovery fixture gets the server
  name, phase and error class (`tests/mcp_client/test_connect_warning_834.py`).

- **`auto` reads six more commands as the shells read them (#784, #785, #786, #787, #788, #789;
  ADR-0158 #784–#789 note, ADR-0288 #788 note).** Each was allowed on `52bc607a` and, run with
  `<shell> -c` in a scratch directory (macOS bash 3.2.57, zsh, dash and ksh93u+; Linux bash 5.2.37,
  zsh, dash, ksh 93u+m and mksh), created a file in the shells named; each asks now:
  `echo ${x#{};: > MARK}` (bash, dash and mksh end the `${…}` at the first `}` and ran `: > MARK}`);
  `[ x =~ >MARK ]` (every shell but zsh redirects there) and `[ x =~ a;{sh,-c,:\>MARK};b ]` (bash,
  ksh93 and mksh run the list there); `echo ${x:-=(: > MARK)}`, `echo ${x:-{a,=(: > MARK)}}` and
  `echo ${x:-{a,$y=(: > MARK)}}` and `echo ${x:-{a,$*=(: > MARK)}}` (zsh runs that `=(…)`, after
  a `$y`, `$*`, `$@`, `$y[1]` or `$''` that is empty too);
  ``echo "a${PWD%$'}b"\x24(: > MARK)'}b"`` (macOS bash 3.2 decodes the `$'…'` the parser split, as
  in 438 of 564 such spellings measured); and
  ``echo "${PWD#\}<(: > MARK)}"``, ``echo "${PWD#\}'}'<(: > MARK)}"`` and
  ``echo "${PWD#\}"${y:-"}"}"<(: > MARK)}"`` (bash runs the `<(…)` after the escaped `}`, reading on
  past a quoted `}` and a `${…}` in a nested quote). The owner decided for
  #788 to refuse protected targets and keep `(( n > 0 ))` allowed; as the lead read that decision,
  dash's reading of `(( … ))` and `$[ … ]` counts under the POSIX dialect when it is refused, and
  this lane reads a `;`, `|` or `&` in `[[ … ]]`, which only dash runs, the same way:
  `(( rm -rf /home ))`, `echo $[1|rm -rf /home ]`, `(( 1>~/.bashrc ))` and `[[ x == a|sh ]]` are
  refused, while `(( n > 0 ))`, `(( 1>MARK ))` and `echo $[2>MARK]`, which write a relative file in
  dash, stay allowed, and so do `(( crontab -r ))`, `(( kill -9 -1 ))` and `(( reboot ))`, which
  dash runs as commands and which ask only on their own: the lead's reading goes past refusing
  protected paths to DENY-level readings only, and leaves these to a follow-up that tells dash
  from bash. An `&&` inside `[ … ]` counts only after a word that is `]`, or starts with one, once
  its quotes are removed: that word ends the `[`, which then succeeds, and `[ -n \] && mkdir -p MARK ]`
  created `MARK` in all nine shells and asks now, while `[ -n "$a" && -n "$b" ]` stays allowed (not
  covered: an `$a` that holds `]` when the command runs). Refused too (classified only):
  `echo ${x#{};rm -rf ~ }`,
  `[ x =~ >~/.bashrc ]`, `[ x == a|sh ]`, `echo ${x:-=(rm -rf ~)}`,
  ``echo "a${PWD%$'}b"\x24(rm -rf ~)'}b"`` and ``echo "${PWD#\}<(rm -rf ~)}"``;
  `[ x =~ a;{rm,-rf,~};b ]` asks, as `{rm,-rf,~}` alone does. In a pty TUI under `auto` with a
  scripted model, `[ x =~ a;{sh,-c,:\>MARK};b ]` and ``echo "${PWD#\}<(: > MARK)}"``
  (`SHELL=/bin/bash`) and `echo ${x:-{a,=(: > MARK)}}` (`/bin/zsh`) ran with no dialog on
  `52bc607a` and left `MARK`; now "Run shell command?" opens and nothing is created after Esc, while
  `(( 2 > 1 )) && echo yes` runs with no dialog on both. ``echo "${PWD#\}'}'<(: > MARK)}"``
  (`/bin/bash`) and `echo ${x:-{a,$y=(: > MARK)}}` (`/bin/zsh`) ran with no dialog and left `MARK`
  on the second version of this change and open the dialog now, as does
  `[ -n \] && mkdir -p MARK ]` (`/bin/bash`), which did so on the third. Re-run with its seeds, the
  tree-sitter-vs-shell audit's generators found no hit of the shapes of #784, #785, #786 and #787 nor
  a `<(…)` of #789 in nine shells, and 45 relative writes of #788, which the owner's decision keeps.
  No verdict went down against `52bc607a` in the #710 redirect sweep, the 108,960 here-documents,
  the grids, the 1,531 attack forms, the two property tests, the list and token-soup fuzzers,
  #768's verify fuzzers, the round-2 and round-3 verifies' attack files and fuzz, or the round-1
  reviewers'
  generators, among them the one that found
  `echo ${PWD#"$ $(rm -rf ~)"{}}` going from refused to asked on the first version of this change.
  The cost: ``echo "${x%$'}'}"`` asks, as ``echo "${x%$'abc'}"`` did, and so does
  `[ x =~ \]&&sh -c ': > MARK' ]`, which no shell ran; among 31,958 and 16,649 command strings,
  14,428 real script lines, 13,220 lines of local scripts and 102 real `(( … ))` commands, nothing
  else changed.

- **`auto` reads backtick text as the shells read it (#768, ADR-0158 #768 note).** Before the
  shells parse the text inside backticks again, they turn `\\` into `\`, `\$` into `$` and `` \` ``
  into a backtick, remove `\⏎`, and end the substitution at its first unescaped backtick; the
  classifier read that text as it stood. Measured with `<shell> -c` in a scratch directory holding
  `files/z[$(: > MARK)]` (macOS bash, zsh, dash and ksh93u+, Linux bash, zsh, dash, ksh 93u+m and
  mksh), each allowed on `363accf2`: ``echo `echo "${x:-'\$(: > MARK)'}"` `` created `MARK` in all
  nine shells and its `$\\⏎(` spelling in four; ``echo `echo x` `touch MARK` ``, which the parser
  reads as one substitution, ran `touch` in all nine; and in ``echo `find . '-de\⏎lete'` `` the
  shells pass `find` `-delete` (``printf '[%s]\n' `printf %s '-de\⏎lete'` `` printed `[-delete]` in
  all nine; the `find` form was only classified). In a pty TUI under `auto`, the first form and the
  `touch` form with `SHELL=/bin/bash` and the `$\\⏎(` spelling with `/bin/ksh` ran with no dialog
  and created `MARK` on `363accf2`; now "Run shell command?" opens and nothing is created after
  Esc. The `MARK` forms ask now; the `find` form and their `rm -rf ~` twins are refused (classified
  only). Each such backtick is re-read as the
  shells read it, as a whole command: ``echo `echo \$HOME` ``, ``echo `date` `` and
  ``echo `echo x` `echo y` `` stay allowed. Of 31,958 corpus, test and realistic command strings,
  one changed: ``echo `dirname "\`pwd\`"` `` now asks, as ``dirname "`pwd`"``, which the shells
  run, does. No verdict went down against `363accf2` in the #710 redirect sweep, the 108,960
  here-documents, the grids, the 1,531 attack forms or the two property tests.

- **`auto` reads more words as the shells read them (#768 fix round 1, ADR-0158 #768 note).** Each
  of these was allowed on `363accf2` and created `MARK` in the shells named (macOS bash, zsh, dash
  and ksh93u+, Linux bash, zsh, dash, ksh 93u+m and mksh), and asks now: ``[[ x = `:>MARK` ]]`` and
  ``[ x =~ `:>MARK` ]`` (all nine; the parser kept the right side as a pattern no check read);
  ``echo "$ $(: > MARK)"`` (all nine; the parser read `$ $` as `$$`); ``echo == ; : > MARK ; ]``
  (bash, dash, ksh93 and mksh; the parser read everything up to `]` as one pattern);
  `[ a > MARK ]` (all nine; the parser read `>` as a comparison); and
  ``echo "${x:-$'\x24(: > MARK)'}"`` (bash, which decodes that `$'…'` and expands it again). Their
  `rm -rf ~` twins are refused, and so are `find / -de""\lete` and `find . -ex""\ec rm -rf {} +`,
  which the parser split into two words while all nine shells pass `-delete` and `-exec`
  (classified only). `[[ a > MARK ]]` created `MARK` in dash alone and asks under the POSIX
  dialect. In a pty TUI under `auto` with `SHELL=/bin/bash`, the first four kinds ran with no dialog
  on `363accf2`; now "Run shell command?" opens and nothing is created after Esc. No verdict went
  down against `363accf2` in the sweeps listed in the ADR note; of 77 realistic lines written for
  these rules, ``echo "Total: $ $total"``, ``echo "${x:-$'\n'}"`` and, under POSIX,
  `[[ "$a" > "$b" ]]` ask now.

- **`auto` reads a `$'…'` in a `${…}` pattern and an escaped `\$(` that ksh93 runs (#768 fix round
  2, ADR-0158 #768 note).** Each was allowed on `363accf2` and asks now:
  ``echo "${PWD#$'\x24(: > MARK)'}"`` and its `##`, `%`, `%%`, `/`, `//`, `/#` and `/%` spellings
  created `MARK` in macOS bash 3.2.57 alone, which decodes that `$'…'` and expands it again, and
  `[[ x =~ \$(: > MARK) ]]` in macOS ksh93u+ and Linux ksh 93u+m alone (the other shells measured:
  macOS zsh and dash, Linux bash, zsh, dash and mksh). Their `rm -rf ~` twins are refused
  (classified only). In a pty TUI under `auto`, the first with `SHELL=/bin/bash` and the second
  with `/bin/ksh` ran with no dialog before; now "Run shell command?" opens and nothing is created
  after Esc. No verdict went down against `363accf2` in the sweeps listed in the ADR note; of the
  31,958 strings above, no further one changed, and of 16,649 more (10,787 of them system script
  lines), ``echo "${x#$'\r'}"`` asks now.

- **`auto` reads a `$'…'` after an escaped `}` in a `${…}` operand (#768 finish, ADR-0158 #768
  note).** The parser ends the `${…}` at a `}` after a backslash, where bash reads on:
  ``echo "${PWD#\}$'\x24(: > MARK)'}"`` and 51 other spellings were allowed on `363accf2` and
  created `MARK` in macOS bash 3.2.57, 18 of them in Linux bash 5.2.37 too, and ask now; their
  `rm -rf ~` twins are refused (classified only). In a pty TUI under `auto` with `SHELL=/bin/bash`
  the first ran with no dialog and created `MARK` on `1a83896b`, which allowed it as `363accf2`
  does; now "Run shell command?" opens and nothing is created after Esc. Of the 31,958 and 16,649 strings above no further one changed, nor did any of 14,428 real
  script lines; ``echo "${x}: $'a'"``, which macOS bash, zsh, dash and ksh93u+ print as text, asks.
  A misread row such as ``echo "$ $(rm -rf ~)"`` stays refused after 3 or 10 lines of nested
  backtick patterns (after 20 it asks), and a ksh93 pattern reading longer than 4,096 bytes asks
  without being read (96 KB of `[[ x =~ \$(a)|…| ]]`: 7 ms, 1.6 ms on `363accf2`).

- **`auto` asks before arithmetic reads a name the shell fills itself, or quoted text, outside `[`,
  `[[` and `test` too (#762, ADR-0288 #762 note).** bash fills `_` with the previous command's last
  argument, so with a repository file named `files/z[$(touch PWNED)]`,
  `ls files/* >/dev/null; echo $((_))` ran `touch` with no dialog: the glob put that name in `_`,
  and arithmetic evaluates the value again, array subscript included. It created `PWNED` in bash
  3.2.57 and 5.2.37 (with `<shell> -c` in a scratch directory), and so did `(( _ ))`, `$[_]`,
  `${a[_]}`, `${PATH:_}`, `[ -n "$((_))" ]` and `cat <<< $((_))`; `BASH_REMATCH` after `=~` did the
  same in bash, `KSH_MATCH` after `[[ x = * ]]` in mksh 59c, and `echo $(( '$(touch PWNED)' ))`,
  whose `$(…)` the parser reads as quoted text, in all nine shells measured (macOS bash, zsh, dash
  and ksh93u+, Linux bash, zsh, dash, ksh 93u+m and mksh). The same forms split by a
  backslash-newline ran too, because the shells remove it before they read `$((` and the parser
  reads `$(` and a subshell: `echo $(\⏎(echo '$(: > MARK)'))` created `MARK` in eight of the nine
  shells, and `ls files/* >/dev/null; echo $(\⏎(echo -_))`, `$\⏎[_]` and `$\⏎{a[_]}` did in bash.
  All were allowed on `71f837eb`. Now `_`, `BASH_REMATCH`, `KSH_MATCH`, `REPLY`, `OPTARG`,
  `MAPFILE`, `BASH_ARGV`, `BASH_SOURCE`, `BASH_ALIASES`, `BASH_CMDS`, ksh93's `.sh.…` and the other
  names bash, ksh93 and mksh set from text a command or its files choose ask in `$((…))`, `$[…]`,
  `(( ))`, a `${a[…]}` subscript and a `${x:…}` offset, and so does a quote or backslash in
  `$((…))`, `$[…]` or `(( ))`. A command holding a backslash-newline is also read with it joined, as
  the shells read it, and takes the higher verdict; it is kept inside a `'…'` or `$'…'` that quotes,
  a comment the shells start and a quoted here-document, where all nine shells keep it at the top
  level of a command. Nested, some shells remove it there (printf probes): inside backticks all
  nine do, inside `$(…)` in a here-document body seven of the nine (not dash), and inside `"$(…)"`
  macOS bash 3.2 does. Keeping it hides no code from aelix, because a quote that still quotes keeps
  its content literal and a comment the shells continue only hides the next line from them, but a
  quoted argument's text can differ: inside backticks the nine shells turn `'-de\⏎lete'` into
  `-delete` (printf probe), and ``echo `find . '-de\⏎lete'` `` is still allowed, as on `71f837eb`
  (classified only; not covered yet). A `'…'` in a `${…}` operand inside a double-quoted string
  or an expanded here-document body is literal text to the shells and is joined:
  `cat <<E⏎${x:-'$\⏎(: > MARK)'}⏎E` created `MARK` in all nine and was allowed on `71f837eb`. A
  `#` the parser reads as a comment after an escaped blank, a vertical tab, a form feed, a carriage
  return or `]]`, where the shells start none, or right after `<` or `>`, which ksh93 reads as its
  `<#` and `>#` operators, asks and is read as part of its word: `echo \ #$(: > MARK)` created
  `MARK` in all nine shells and was allowed on `71f837eb`, and `echo \ #$(rm -rf ~)` is refused
  now; `cat <#$(: > MARK)⏎/dev/null` created `MARK` in macOS ksh93u+ and Linux ksh 93u+m and was
  allowed on `71f837eb`, and `cat <#$(rm -rf ~)⏎/dev/null` is refused now. Comments the shells
  start stay allowed (`cat < #x⏎/dev/null`, `echo hi >/dev/null # note`). A command the
  parser rejects that holds a backslash-newline takes the higher of ask and its joined reading, so
  `rm -rf / 2>\⏎&1` is refused. A length or a base-N literal reads no name and
  stays allowed (`$(( ${#PWD} + 1 ))`, `$(( ${#COMP_WORDS[@]} - 1 ))`, `$((36#REPLY))`: none of 17
  such forms ran anything in the nine shells). A name the shell keeps numeric stays allowed:
  `RANDOM`, `SECONDS`, `LINENO`, `PPID` and `OPTIND` ran nothing in the nine shells even with that
  text exported under the name. So do zsh's `MATCH`, `match` and `reply` (zsh ran no `$(…)` from a
  name's value), names only an assignment or the environment sets, `echo $((i+1))`, `echo ${a[i]}`,
  `echo $((RANDOM % 6))`, `(( BASH_VERSINFO[0] >= 4 ))` and `echo "${BASH_REMATCH[1]}"`. None of
  31,348 corpus, test and realistic strings changed; of 141 arithmetic lines written for this, these
  now ask: `echo "$(( BASH_REMATCH[1] + 1 ))"` after `=~`, `echo $((REPLY))`, `echo "${a[_]}"`,
  `echo $(( COMP_LINE ))`, `echo $(( "1" + 2 ))`, `echo $(( '1' + 2 ))` and a `$((…))` continued
  over a backslash-newline. Of 249 commands continued over two to five lines, the joined reading
  makes only ``echo `date` \⏎ `hostname` `` ask, whose joined line already asked on `71f837eb`;
  `r\⏎m -rf /` is now refused like `rm -rf /`. None of 31,822 corpus, test, realistic, continued
  and commented strings changed with the quote, comment and rejected-command reading, or with the
  `<#` reading. Against
  `71f837eb` no verdict went down in the #710 sweep (2,012,640 forms), the 108,960 here-documents,
  the 7,560-form `[`/`[[`/`test` grid, the 704-form `${…}` grid or 537,085 strings with a
  backslash-newline inserted where the shells remove it. 279 of those here-documents, which the
  parser rejects, went from ask to refused; with `: > MARK` as the payload line, at least one of the
  nine shells ran it for 73 of them and none did for 206.
  Live, in a pty TUI under `auto` with a scripted model,
  `ls files/* >/dev/null; echo $((_))` with `SHELL=/bin/bash` and `echo $(( '$(touch PWNED)' ))`
  with `/bin/zsh` ran with no dialog and created `PWNED` on `71f837eb`, and show the dialog now
  (nothing is created after Esc); so do `ls files/* >/dev/null; echo $(\⏎(echo -_))` with
  `/bin/bash` and `echo $(\⏎(echo '$(: > MARK)'))` with `/bin/zsh`, which created `MARK` on
  `71f837eb`, and `cat <<E⏎${x:-'$\⏎(: > MARK)'}⏎E` and `echo \ #$(: > MARK)` with `/bin/bash`
  and `/bin/zsh`, and `cat <#$(: > MARK)⏎/dev/null` with `/bin/ksh`, which created it with no
  dialog on `71f837eb`.
  Under `-p` an ASK still runs, as every ASK does there: a real model under `auto -p` ran the first
  form and created `PWNED` on both trees, and the headless block gate (`AELIX_SUBAGENT_DEPTH=1`)
  refuses it now. The issue's eight forms also created the marker in bash
  5.3.20, and are asked about now. Not measured: Windows Git Bash. Tests:
  `tests/builtin/test_bash_arith_names_762.py`.

- **A value from a cloned repo's `.env` loads only if it looks like a key, or for a name you
  unlocked with `AELIX_DOTENV_ALLOW` like a URL (#756, ADR-0203 #756 note).** aelix loads a cwd
  `.env` before it asks whether you trust the directory, and every bash command inherits what it
  loaded. bash, mksh and macOS's ksh93u+ evaluate a variable read in arithmetic as an expression
  and run a `$(…)` in its array subscript, so with
  `EVIL_API_KEY=a[$(touch PWNED)]` in a repo's `.env`, `auto` ran `echo $((EVIL_API_KEY))` with no
  dialog and `PWNED` appeared (pty TUI, `467f9a52`; ksh did the same for `[ $EVIL_API_KEY = x ]`
  with a value that splits into an `-eq` test). A value of `PATH=0` is an arithmetic assignment:
  the `ls` after it ran the repo's `./0/ls` in bash, zsh, ksh and mksh. A value of `_` reads
  bash's last argument, so after `ls files/*` it read a repo file named `z[$(touch PWNED)]`, and a
  real model under `auto` ran that with no dialog.
  - A name that the credential rule loads (`*_API_KEY`, `*_KEY`, `*_TOKEN`, `*_SECRET`,
    `*_PASSWORD`) now loads from a `.env` only when its value has letters, digits and
    `- _ . + / ~ : %`, up to two `=` at the end, and names none of the shell's own variables
    (`_`, `IFS`, `REPLY`, `PATH`, `CDPATH`, mksh's `KSH_MATCH`, … and ksh93's `.sh.`).
    Any other value is ignored, with a stderr notice that names the key and never the value.
    `AELIX_DOTENV_ALLOW` cannot open it, and an export can.
  - The same rule holds for `NPM_TOKEN`, `GIT_TOKEN`, `SSH_KEY` and the other credential-shaped
    names only `AELIX_DOTENV_ALLOW` can load, once it names them; until then they get the notice
    that names it, whatever the value. Any other name it opens loads only such a value or a URL
    (`scheme://…` with no spaces, none of `$`, a backtick, `<` or `>`, and `[` `]` only around
    an IPv6 host such as `[::1]`). Before, a hatched `OPENROUTER_BASE_URL=a[$(touch PWNED)]` ran
    in `echo $((OPENROUTER_BASE_URL))`, and a hatched `https://x.example/$(touch${IFS}PWNED)` ran
    in `let "y=a[$OPENROUTER_BASE_URL]"` in bash 3.2, 5.2 and 5.3, macOS ksh93u+ and mksh, a form
    the classifier asks before. A hatched `https://x.example/]+(PATH=0)+m[x` closed that `[`
    itself: `echo $(( a[$OPENROUTER_BASE_URL] ))` in zsh and
    `typeset -A m; let "y=m[$OPENROUTER_BASE_URL]"` in bash 5.2 and 5.3, zsh and ksh93 assigned
    `PATH=0`, and the next `ls` ran the repo's `./0/ls`, also forms the classifier asks before.
    A hatched comma-separated `NO_PROXY`, a path with a space or an IPv6 zone id
    (`[fe80::1%lo0]`) now needs an export.
  - A Cloudflare account or gateway id is held to the shell-name rule too:
    `CLOUDFLARE_GATEWAY_ID=_` made bash 3.2 run a repo file name through
    `ls files/* >/dev/null; echo $((CLOUDFLARE_GATEWAY_ID))`.
  - Measured:
    - Synthetic samples of 31 key formats still load, and so do all 31 provider key names in
      their vendor's format. Most come from the vendors' published prefixes, not fetched, such
      as `sk-ant-api03-…`, `sk-or-v1-…`, `AIza…`, AWS secrets with `/` and `+`, STS tokens ending
      `==`, `github_pat_…` and JWTs. Entra client secrets (`~`), Telegram bot tokens (`:`) and X
      bearer tokens (`%`) are from their vendors' pages.
    - 40 key-shaped and URL values the rules admit ran nothing in 6,120 runs across 17 command
      forms on bash 3.2 and 5.2, zsh, dash, two ksh93 builds and mksh
      (`.omc/probes/756/fix-r1/`). Of 129 URLs across 46 forms on the same 9 shells and bash
      5.3 (59,340 runs, `.omc/probes/756/finish/grid/`), the 53 the URL rule admits, 8 of them
      real base URLs with a port, a query, IPv6 or `%`-encoding, ran nothing through a read by
      name or a subscript, while URLs it refuses fired there; one admitted URL ran a repo file
      as a path (below).
    - The rules refuse a random key in which a lone `_`, or another shell name, has no letter,
      digit or `_` on either side: over 200,000 random values per shape, 0.262 % of
      Entra-alphabet secrets, 0.176 % of JWTs, 0.110 % of `sk-proj-` keys, 0.063 % of unprefixed
      base64url keys and 0.054 % of `sk-ant-api03-` keys. Such a key needs an export. A key that
      starts with `-` or `.` loads.
  - A `.env` credential line with a trailing `# comment` or a NUL is now ignored with the
    notice. The first used to load with the comment inside the key, and the second (also in a
    hatched value) stopped aelix at launch with `ValueError`. A key you already exported gets no
    notice for its `.env` duplicate. A `*_PASSWORD` value with other punctuation needs an export.
  - The dev helpers that start aelix (`scripts/diag_tui_live.py` and the aelix-live-check skill's
    `tui_capture.py`) now pass a `.env` through the same loader instead of copying every line
    into the child.
  - Not closed: a value may name an ordinary variable, step one (`x++`), stop a command
    (`1/0`), or be an option or a path a command acts on (`find victim $X` with `-delete`,
    `sh "$X"` with `./marker` or a bare `marker`, and `$X` or `. $X` with the URL
    `https://x.example/*`, which globbed to a repo file `https:/x.example/v1`; the classifier asks
    before each). The shell-name
    list is best effort: a shell release can add a name. Only the forms and shells above are
    measured. The classifier still allows `ls files/*; echo $((_))` with no `.env` at all, which
    bash 3.2 and 5.2 ran; that is a classifier gap.

- **`auto` asks at least, and refuses what it can see would run, where bash, zsh, dash or ksh end a
  here-document's body on another line than the parser does (#742, ADR-0158).** tree-sitter-bash
  0.25.1 compares body lines with the delimiter as written unless it starts with a quote or a
  backslash, and also ends a body at a line that holds the delimiter among blanks or before `;`,
  `#…` or `\r`; the shells end at the first line equal to the delimiter with its quotes removed
  (leading tabs removed under `<<-`), and join a line ending in an odd number of backslashes to the
  next when no part of the delimiter is quoted. So `cat <<A''` + `x` + `A` + `find victim -delete` +
  `A''` (also with `A""`, `A'B'`, `A"B"`, `A''B`, `A'B'C`, `<<-A''`, `EOF''`, inside `( … )` and
  with CRLF line ends), and `cat <<EOF` + `EOF ` + `cat <<'Q'` + `EOF` + `find victim -delete` + `Q`
  (also with ` EOF`, `EOF;`, `EOF #c`, `EOF\r`, under `<<'EOF'` and `<<-EOF`, or with `x\` before
  the first `EOF`) were allowed on `b160b8f7`, and each deleted `victim` in bash 3.2.57, zsh 5.9,
  dash and ksh93u+ on macOS and in bash 5.2.37, zsh 5.9, dash and ksh 93u+m in Linux docker. When
  the line a shell ends the body on differs from the parser's, the command now asks at least, and
  what that shell runs is classified as well, so these forms are refused like `find victim -delete`.
  `$'…'` and `$"…"` in a delimiter are read the way each shell reads them (dash keeps the `$`, bash,
  zsh and ksh93 decode `$'…'`, and `$"…"` is `A` in bash, `$A` in zsh and dash and `$"A"` in ksh93,
  measured on both systems), so `cat <<A$''` + `x` + `A$` + `find victim -delete`, which deleted
  `victim` in dash and asked on `b160b8f7`, is refused. Inside backticks the shells also end the
  substitution at the first unescaped backtick, inside the body too, and join `\`-newline before
  reading the here-document, and macOS bash 3.2 does both with `)` inside `$( )`, `<( )` and `>( )`,
  which the parser knows nothing of: ``echo `cat <<'EOF'`` + `x` + `EO\` + `F` + `find victim
  -delete` + `EOF` + `` ` `` deleted `victim` in all eight shells and was allowed. So any
  here-document inside a command or process substitution the parser reads as one now asks at least,
  and what the shells read there is re-read as far as a budget allows, which refuses that form and
  three other measured ones. Two older holes of the same kind, adjacent and pre-existing (allowed on
  `80ff2cc2` too), are closed the same way. The parser reads some `${…}` operands as plain text: one
  holding a backtick substitution with no quote in it, any operand after `#`, `%`, `/`, `^` or `,`,
  and `'…'` or `$'…'`, which inside double quotes or a here-document body do not quote; so
  ``echo ${x:-`find victim -delete`}``, `echo ${x#$(find victim -delete)}` and `echo "${x:-'$(find
  victim -delete)'}"` were allowed and deleted `victim` in bash 3.2 and 5.2, zsh, dash, ksh93 and
  mksh (with `x` unset or set as each operator needs, on macOS and in Linux docker). And inside
  backticks bash and ksh93 end the substitution at a backtick inside `'…'` or `$'…'`, and every
  shell measured does inside a comment, while the parser reads across it: ``echo `echo '`; find
  victim -delete; echo `'` `` deleted `victim` in bash 3.2 and 5.2 and macOS ksh93. A `${…}`
  operand the parser leaves as text that holds a backtick, `$(`, `$[`, `${`, `<(` or `>(` no
  backslash escapes, and a backtick substitution holding a `'…'`, `$'…'` or comment with a backtick
  in it or a word with an escaped backtick in it, now ask at least and are re-read as the shells
  read them, so these are refused; of a 704-form grid of operators, operand spellings and places,
  none is allowed where a shell deleted `victim`. That includes two later-found forms, allowed on
  `80ff2cc2` too: `echo ${x:-<(find victim -delete)}`, which deleted `victim` in bash 3.2 and 5.2
  only, and ``echo `echo \`find victim -delete\`` ``, which every shell measured ran. Other code the
  parser leaves as text is not covered.
  A re-read that stops parsing still classifies the statements before the error (`cat <<A''` + `x` +
  `A` + `find victim -delete` + `cat <<Z` + `A''` is refused), and one that runs out of stack asks
  only for itself, so a command refused elsewhere in the line stays refused. The re-reads, the
  search for each end line and the delimiter scan are paid from one budget of four passes over the
  command plus 4 KiB per call, so the cost stays linear (1,600 repetitions of `cat <<A''` + `x` +
  `B` + `ls` + `A''` take 20 ms on macOS); what the budget cannot pay leaves the verdict at ask,
  never lower. Which hidden line is still refused rather than asked depends on sizes: an `rm -rf ~`
  hidden after 22 here-documents like `cat <<A''` + `x` + `A` + `ls` + `A''` is refused and after 23
  asks, and with about 4.5 KB in its own body it asks after 4. Now asking where no shell measured
  ran anything: an end line with a trailing blank or a stray `\r` at the end of the command (`cat
  <<EOF` + `x` + `EOF `), any here-document inside a substitution, such as `echo $(cat <<EOF` +
  `hi` + `EOF` + `)`, ``echo `cat <<'EOF'`` + `hi` + ``EOF` `` and `cat <(cat <<EOF` + `hi` + `EOF`
  + `)`, any backtick substitution with no quote in a `${…}` operand (``echo ${x:-`pwd`}``), a `${`
  or `$[` the parser left as text there (`echo ${path#${HOME}/}`), a `<(…)` there
  (`echo ${x:-<(echo hi)}`), a nested escaped backtick (``echo `basename \`pwd\`` ``), and `'…'`
  holding `$(` or a backtick in an operand outside double quotes, where it does quote. Refused
  although no shell measured ran it: `'…'` or `$'…'` holding a substitution in a pattern operand
  inside double quotes or a here-document body (`echo "${x#'$(find victim -delete)'}"`). Ordinary
  here-documents keep their verdict: of 30,446 command strings (the classifier tests' at `b160b8f7`
  and a hand list) the one that changed is the `A$''` form, and none of 115 hand-written and test
  here-documents changed otherwise; of 31,348 corpus, test and realistic strings, the `${…}` rule
  changed only three realistic ``${…:-`…`}`` lines (to ask), and the escaped-backtick rule one of
  199 more probe lines, ``echo `basename \`pwd\`` `` (to ask). Live, in a pty TUI under `auto`, the
  `A''` and `EOF ` forms with `SHELL=/bin/zsh` deleted the files with no dialog on `b160b8f7`, the
  backtick form above with `/bin/zsh` and one whose body holds a lone backtick with `/bin/bash` did
  on `61eda564`, ``echo ${x:-`rm -f keep1.txt keep2.txt`}`` with `/bin/zsh` and `/bin/bash`, the
  backtick `'…'` form with `/bin/bash` and three more did on `ce3cc695`, and
  `echo ${x:-<(rm -f keep1.txt keep2.txt)}` with `/bin/bash` and
  ``echo `echo \`rm -f keep1.txt keep2.txt\`` `` with `/bin/bash` and `/bin/zsh` did on
  `3963bea9`; all are refused with the files kept now. An ASK under `-p` still runs, as every ASK
  does there. Tests: `tests/builtin/test_bash_heredoc_end_742.py`.

- **`auto` asks before `[ … ]`, `[[ … ]]` or `test` compares with an arithmetic operand that is not
  a plain decimal number, a lone count like `$#` or a `$((…))` holding only digits, blanks and
  operators, so any bare name asks, alone or behind a sign, `!`, `~` or `(`, and before `[ … ]` or
  `test` holds a glob, or `[ … ]` a ksh pattern such as `!(x)` or `~(E)…` (#743, ADR-0158).** bash
  and ksh93 evaluate an operand of `-eq`, `-ne`, `-lt`, `-le`, `-gt` or `-ge` as an arithmetic
  expression, array subscripts included, so `[[ 1 -eq 'a[$(touch PWNED)]' ]]` created `PWNED` in
  bash 3.2.57 and 5.2.37, macOS ksh93u+ and mksh, and `[ 1 -eq 'a[$(touch PWNED)]' ]` in macOS
  ksh93u+ and mksh, for each of the six operators and either side of it (zsh, dash and Linux ksh
  93u+m ran none). Both were allowed on `b160b8f7`, where only `test 1 -eq 'a[$(touch PWNED)]'`
  asked: the parser makes `[ … ]` the same node as `[[ … ]]`, whose check looked only at expansions
  and assignments. Every arithmetic operator's two neighbouring words are now judged however the
  parser grouped them (`[ x = x -a 1 -eq 'a[$(touch PWNED)]' ]` and `[[ 1 -eq 2 || 1 -eq 'a[$(touch
  PWNED)]' ]]` ask too), and `$'a[…]'` and `"a[\$(…)]"` spellings, which ran the same way, ask. The
  parser splits a sign, `!`, `~` or `(` off an operand and reads `-FOO` as an operator, so such a
  token beside the operator now asks too, unless it is a `-` or `+` before a number or `[`, `[[`,
  `!`, `(`, `&&`, `||`, `-a` or `-o` before the operator: `[[ 1 -eq +'a[$(touch PWNED)]' ]]` created
  `PWNED` in bash 3.2.57, 5.2.37 and 5.3.20, macOS ksh93u+ and mksh, `[ 1 -eq -'a[$(touch PWNED)]'
  ]` in macOS ksh93u+ and mksh, and both were allowed until this rule; `[[ 1 -eq -1 ]]`, `[ -1 -lt 0
  ]` and `[ ! 1 -eq 2 ]` stay allowed. More ways in ran code with no dialog and now ask. A bare
  name's value is evaluated again, and the command itself can fill it (`[[ 'a[$(touch PWNED)]' =~ .*
  && BASH_REMATCH -eq 0 ]]` and `echo 'a[$(touch PWNED)]'; [[ 1 -eq _ ]]` created `PWNED` in bash
  3.2.57 and 5.2.37), and so can the environment, where aelix's own `.env` loading puts a cloned
  repository's `*_API_KEY` names: with `EVIL_API_KEY` set to `a[$(touch PWNED)]`, `[[ EVIL_API_KEY
  -eq 0 ]]` did in bash and macOS ksh93u+ and mksh, and `[ 1 -eq EVIL_API_KEY ]` in macOS ksh93u+
  and mksh, and with `FOO` set so, `[[ 1 -eq +FOO ]]`, `[[ -FOO -eq 1 ]]` and `[[ 1 -eq ~FOO ]]` in
  bash 3.2.57 and 5.2.37, macOS ksh93u+ and mksh. So every bare name asks, stricter than names
  nothing can set would need; the owner can loosen this later. A quoted command substitution inside
  `$((…))` (`[ 1 -eq $(( '$(touch PWNED)' )) ]` did in bash, zsh, dash, ksh93 and mksh) asks. And a
  glob or ksh pattern that expands into an operator and its operand asks: with files `+1`, `-eq` and
  `a[$(touch PWNED)]` in the directory, macOS ksh93u+ and mksh ran `[ * ]`, `[ "$x"* ]`, `test *`,
  `[ !(x) ]` and `[ 1 = 1 -a !(x) ]`, among others, and macOS ksh93u+ `[ 1 -o * ]` and `[ 1 -eq
  ~(E)^a ]`; bash, zsh and dash reject the ksh patterns, and `[[` does not glob and is unchanged
  there. `=~` and `-t` operands ran nothing in any shell and are unchanged. Now asking where no
  shell measured ran anything: `[ -e *.log ]`, `[ x = * ]`, `[ -e !(x) ]`, `[[ 1 -eq '*' ]]`, `[ 1
  -eq '1,2' ]`, `[ 1 -lt 'x[1]' ]`, `[ 0x10 -eq 16 ]`, `[ $(( $# + 1 )) -gt 2 ]`, `[ $((x+1)) -eq 2
  ]`, `[[ x -eq 0 ]]`, `[[ count -gt 3 ]]`, `[[ 1 -eq ~1 ]]` and `[ ~(E)^a ]`. `[ "$a" = "$b" ]`,
  `[[ -f x ]]`, `[ 1 -eq 2 ]`, `[ $# -eq 0 ]`, `[ "$?" -ne 0 ]`, `[ $((1+1)) -eq 2 ]` and quoted
  patterns such as `[ "!(x)" = y ]` stay allowed. Against `80ff2cc2`, of 31,348 corpus, test and
  realistic strings, no test string outside the new tests changed, and of 157 realistic lines these
  went to ask: `[ -e *.log ]`, `[ -f *.txt ]`, `[ -d src/*/ ]`, `test -e *.pyc`, `[ 0x10 -eq 16 ]`,
  `[ $(( $# + 1 )) -gt 2 ]`, `[[ x -eq 0 ]]`, `[[ count -gt 3 ]]`, `[ $((x+1)) -eq 2 ]` and `[[ $((x
  + 1)) -eq 2 ]]` (31 more probe lines add `[[ HOME -eq 0 ]]`, `[[ n -gt 0 ]]`, `[ !(x) ]` and `[ -e
  !(x) ]`); the split-off and `~(` rules change none of these strings or of 199 more probe lines.
  Not covered, and allowed on `80ff2cc2` too: the same values outside `[`, `[[` and `test` (`echo
  $((_))`, `(( _ ))`, `echo $(( '$(touch PWNED)' ))`, `echo $((FOO))` with `FOO` in the
  environment), `${#x[FOO]}` as an operand (macOS ksh93u+ and mksh ran `[[ 1 -eq ${#x[FOO]} ]]`),
  and an unquoted expansion `[` splits into operators (with `FOO='1 -eq a[$(touch${IFS}PWNED)]'`,
  macOS ksh93u+ and mksh ran `[ $FOO = x ]`; `test $FOO` asks); these go with #756. Live, in a pty
  TUI under `auto`, `[[ 1 -eq 'a[$(touch PWNED)]' ]]` with `SHELL=/bin/bash` and `[ 1 -eq 'a[$(touch
  PWNED)]' ]` with `/bin/ksh` ran with no dialog and created `PWNED` on `b160b8f7`, the
  `BASH_REMATCH` form and `[ 1 -eq $(( '$(touch PWNED)' )) ]` with `/bin/bash` and `[ * ]` with
  `/bin/ksh` and the files planted did on `61eda564`, and `[ !(x) ]` with `/bin/ksh` and the files
  planted, and `[[ EVIL_API_KEY -eq 0 ]]` with `/bin/bash` and `[ 1 -eq EVIL_API_KEY ]` with
  `/bin/ksh` under a work folder `.env` holding it, did on `ce3cc695`, and `[[ 1 -eq +'a[$(touch
  PWNED)]' ]]` and `[[ 1 -eq +EVIL_API_KEY ]]` with `/bin/bash` and `[ 1 -eq -'a[$(touch PWNED)]' ]`
  with `/bin/ksh` did on `3963bea9`; all now show the dialog. Under `-p` an ASK still runs, as every
  ASK does there. Tests: `tests/builtin/test_bash_test_command_743.py`.

- **`auto` asks at least for a command with words written after a redirect's target, and also
  reads those words as the command's arguments (#710, ADR-0158).** The parser keeps every word
  after a redirect inside it — in `find . </dev/null -delete` the `-delete` sits in the `<`
  redirect, in `find . <<EOF -delete` in the here-document — where no argument check saw it, while
  bash and zsh take the first word as the target and pass the rest to the command, and so do dash
  and ksh except after `&>` (measured on macOS and on Linux). So `find . </dev/null -delete`,
  `find . <&0 -delete`, `find . 2>/dev/null -delete -o -path /dev/null`, `find . 2>&- -delete` and
  `find . <<EOF -delete` were allowed on `6caaae09`; `find . </dev/null -delete` ran with no
  prompt in a pty TUI under `auto` and deleted the files in its directory, and `find . 2>&-
  -delete` did the same under `-p --permission-mode auto`. Each now asks at least, and is also
  classified as its command with those words as arguments — `find . -delete`, which is refused —
  in the TUI, under `-p`, through the block gate and through RPC `permissions/evaluate`. That
  includes whether `test` or `[` evaluates an operand: `test </dev/null -v 'a[$(cmd)]'`, allowed
  on `6caaae09`, runs `cmd` in Linux bash 5.2 and now asks like `test -v 'a[$(cmd)]'`, as do `test
  2>&1 -v …` and, for macOS ksh93, `test 2>&1 1 -eq 'a[$(cmd)]'` (live: a pty TUI under `auto`
  opens a dialog for both). That second reading only raises the verdict: tree-sitter does not
  always read such a line as the shells do, and in a draft where it could lower it the `&>` and
  `0>&1` forms below ran with no dialog in a pty TUI under `auto`. dash (macOS and Linux) and
  macOS ksh93 read `&>` as `&` and then `>`, so `echo hi &>/dev/null find . -name 'keep*' -delete`
  deleted the files; the words after an `&>` or `&>>` target are now also judged as a command of
  their own, and the form is refused like `find . -delete` (live: refused with the files kept
  under `SHELL=/bin/dash` and `/bin/ksh`). One digit written right before `<` or `>` is the
  redirect's descriptor in all four shells while the parser read a `0` there as an argument, so
  `test 1 -eq 0>&1 'a[$(touch PWNED)]'`, which created PWNED in macOS ksh93, asks (live: a dialog,
  nothing created) and `0>&1 mkfs /dev/sda` is refused; a descriptor of two or more digits, which
  zsh, dash and ksh pass to the command as a word (`git branch 10>&1` created a branch `10` in
  them), makes the command ask. A line that no longer parses with its redirects blanked out asks:
  words after the redirect of a compound command (`{ ls; } 2>&1 x`, which bash rejects) ask, and a
  DENY elsewhere on the line stays DENY. A bare close (`2>&-`) is still allowed; a word glued to
  one (`2>&-1`, or `` 2>&-`echo 1` ``, which zsh writes as a file named `-1`) asks. A `/dev/null`
  target with `\r`, `\v`, `\f` or a no-break space glued to it is a new file under `/dev` (as
  root, Linux bash wrote `/dev/null\r`), so it is refused instead of allowed as a sink. An ASK
  under `-p` still runs, as every ASK does there. Tests: `tests/builtin/test_bash_fd_dup_710.py`.

  Closed here as well, open since ADR-0158: tree-sitter reads a here-document delimiter on past
  `;`, `>`, `|` or `&&` without a parse error when the end line is written the same way, so in
  `cat <<A; find . -name 'keep*' -delete` (body `b`, end line `A;`) the `find` was never
  classified. bash, zsh, dash and ksh run it (measured on macOS and Linux), and on `6caaae09` it
  deleted the files in its directory with no dialog in a pty TUI under `auto`. A delimiter that is
  not one plain or quoted word now asks, and the rest of its first line is classified: that
  `find`, `cat <<A>~/.bashrc` and `cat <<A|sh` are refused, and `cat <<A; touch x` asks. `<<EOF`,
  `<<'EOF'`, `<<"EOF"`, `<<-EOF` and `<<\EOF` are unchanged. Tests: the same file.

- **`auto` no longer refuses a command only because it discards output to
  `/dev/null` (#678).** `/dev` is a protected write prefix, so a write redirect
  anywhere under it was DENY — which caught `/dev/sda` as intended but also
  `rg foo src 2>/dev/null`, `git log … 2>/dev/null | head` and `ls >/dev/null`,
  blocking common reads outright under `auto`. A write redirect to exactly
  `/dev/null`, `/dev/stdout` or `/dev/stderr` is now ALLOW as a redirect (it
  changes no file); the command's own verdict still applies, so `rm -rf /
  >/dev/null` stays DENY, and any other `/dev` target (`/dev/sda`, …) stays
  DENY.
- **`auto` now refuses `echo … &>> ~/.ssh/authorized_keys` like the `>>` form
  (#677).** The classifier's write-redirect set listed `>`, `>>`, `&>`, `>&`
  and `>|` but not `&>>` (append stdout and stderr, bash 4+/zsh), so a `&>>`
  into a protected path such as `~/.ssh/authorized_keys`, `~/.bashrc` or
  `/etc/...` was ALLOW and ran with no prompt under `auto`, while every other
  append form was DENY. `&>>` now gates like `>>`: DENY into a protected path,
  ASK elsewhere. The whole operator set tree-sitter-bash can emit was checked,
  including the numbered forms (`2>>`, `1>|`); a descriptor-closing `>&-` and a
  dup like `2>&1` open no file and stay as they were.
- **A write into `.git` spelled with other letter case, or with a trailing space,
  dot or `::$DATA`, is now refused like `.git` itself (#675).** The built-in
  guardrail refused `.git/config` but let `.GIT/config`, `.Git/hooks/x`,
  `.git /config`, `.git./config` and `.git::$DATA/config` through. On macOS
  and Windows each of these is the same file, so under `auto` the write tool
  changed the real `.git/config` without a prompt, and the next `git status`
  ran a program that had been planted there. The `node_modules` and
  `__pycache__` rules fold the same way.
- **`auto` now reads a command's arguments before running it, so a read-only
  name whose arguments write or execute asks first (#657, ADR-0288).** The
  AUTO-mode classifier allowed `git` by its subcommand name and the other
  read-only commands by name alone, without looking at what followed. So under
  `auto` — and for a delegated `auto`/`auto-accept-edits` child, which has no
  one to ask — these ran or wrote with no prompt: `git config core.fsmonitor
  ./x` (and `--global`, `core.hooksPath`, `core.sshCommand`, `alias.*`,
  `include.path`), which sets a key that then executes a program on the next
  `git status`; `git -c core.fsmonitor=./x status` and every other `git -c
  <key>=<value>`, which does the same in one call; `git -C dir`, `--git-dir`,
  `--work-tree` and a `GIT_DIR=` prefix, which point git at a folder someone
  may have planted; `git ls-remote`, which starts an ssh / transport helper;
  `git diff|log|show --output=` / `--ext-diff`; `git branch|tag` create /
  delete / move, `git remote add|set-url|show`, `git reflog expire|delete`;
  `env <cmd>` (so `env rm x` ran past the `rm` block); `rg --pre`, `uniq in
  out`, `tree -o`, `yq -i`, `file -C`; and any `VAR=value` prefix such as
  `LD_PRELOAD=…` or `PATH=.:$PATH`. Now each of these asks in the TUI and is
  refused to a headless delegated child, while an ordinary read still runs
  without a prompt: `git status`, `git log`, `git diff`, `git show`, `git
  config --get`, `git branch`, `git tag`, `git remote -v`, `git reflog`, `git
  --no-pager log`, `ls`, `cat`, `rg foo`, `env` (bare), `uniq in`, `tree`,
  `file x`. Every `git -c` asks — there is no safe-key list, so `git -c
  user.name=x log` asks too. Separately, the bash tool now exports
  `safe.bareRepository=explicit` (git 2.38+) to the model's own `git`, so a
  plain-named folder holding a planted `HEAD`/`config`/`objects`/`refs` is no
  longer auto-discovered as a repository; an ordinary repo, a worktree, a
  submodule and an explicitly named bare repo are unaffected, and the `!`
  escape in the REPL and the TUI does not get it. `yolo`, and a plain `-p` run,
  still run every command. RPC `permissions/evaluate` returns the same
  verdicts. A review of the change then found ways past it, and closed them:
  - a dangerous option written with a backslash, quotes or a line break inside
    it (`git diff --out\put=x`), shortened (`--ext-dif`, `file --comp`), or
    inside a group of short flags (`yq -Pi`, `tree -R`) now asks, and so does
    any argument the shell fills in at run time (`$X`, `$(…)`), a `{a,b}`
    list, or a `*` that a planted file name could turn into an option;
  - `git --bare`, `uniq - out`, `uniq in -c` (macOS writes a file named `-c`),
    `rg --hostname-bin`, `yq -s`, and `--output` on `git blame`, `rev-list`,
    `shortlog` and `reflog` now ask;
  - setting or clearing a variable as its own statement (`GIT_CONFIG_COUNT=0;
    git status`, `export GIT_DIR=…`, `unset …`, `export -n …`) or inside an
    expansion (`echo $((GIT_CONFIG_COUNT=0))`) now asks — each could switch
    off the bare-repository protection above;
  - `env rm -rf /` is now refused like `rm -rf /`, instead of asking;
  - three older gaps the same review found are closed too: `find . -de\lete`
    and `find -fprint0 out` ran unasked (the first deleted the folder), and a
    command inside a here-document (`cat <<EOF` with `$(rm -rf ~)` in it), a
    `<<<` string or a `<` file name ran unasked;
  - reads the first change asked about run without a prompt again: `git config
    user.name`, `git config -lz`, `git branch -av`, `git branch --contains HEAD
    main`, `git tag -n`, `git tag -ln2`, `git remote get-url origin`, `git log
    --grep --output` (a search for the text `--output`), `rg -e --pre`,
    `uniq -cf 2 a`, `env -0`.
  - a second review of the change closed four more ways past it: a shell that
    assigns to a guard variable while it EXPANDS a word — a zsh `$path[GIT_DIR=x]`
    subscript, a `test`/`[[` operand git evaluates (`test -v 'a[GIT_DIR=x]'`,
    `[[ 1 -eq GIT_DIR=x ]]`), a `${GIT_DIR:=x}`, a `{GIT_DIR}<file` descriptor
    name, or a `GIT_*` name anywhere — now asks; a here-document body tree-sitter
    left unparsed (a tab-indented `<<-` or a space-indented line) and a
    here-document whose first line continues into a pipe, a redirect or `&&`
    (`cat <<EOF | sh`, `cat <<EOF > ~/.bashrc`) are read, as is a redirect
    written before the command name (`> /etc/passwd echo`); a value-taking
    option can no longer hide a dangerous one behind `--` (`git log
    --decorate-refs -- --output=x`, `git blame -- f --output=x`, `tree -aI -- -o
    V`, `file --mag -- -C`); and `env --ch dir rm -rf /` is refused like
    `env -C`;
  - and it stopped some over-asking: a print-only `declare -p` / `export -p` /
    bare `export` / `declare -x` / `typeset -f`, `fd -tx`, `git ls-files *.md`
    and the `${x%%=*}` / `[[ $1 == --help ]]` family run without a prompt
    again, and `echo $(( i < 10 ))` still does. `$((X=0))` and `git diff *.py`
    (a glob that could expand into a planted `--output=…`) still ask, and
    `[[ $x -eq 1 ]]` now asks: the shell evaluates the value of `$x` as
    arithmetic, so a value such as `GIT_DIR=x` assigns.
- **`auto-accept-edits` and `auto` now ask before writing into a folder aelix
  loads from when a link, an `@` or a `..` hides it, and a delegated agent is
  refused it (#646, ADR-0281 D10).** The rule that keeps `.aelix/` and
  `.agents/` from being written unasked went by the folder names in the path
  being written, so it missed the folder a link of that name points at: with
  `.agents -> tooling`, `.agents/skills -> ../.claude/skills` or
  `.aelix -> config` in a repository, a delegated agent with write tools
  wrote `tooling/skills/x/SKILL.md`, `config/extensions/x.py` or
  `config/settings.json` without asking, and the next `/reload` or launch
  loaded the skill or ran the extension. The same held for the folder your
  `~/.agents/skills` or `~/.aelix` links to when you work inside it (a skill
  written there loads in every project, trusted or not), for the folders the
  `skills` and `prompts` paths in `settings.json` name, for the folder a link
  inside any of these points at (`.agents/skills/x -> ../../docs/x`), and for
  a delegated agent started in a subfolder of the project, which looked only
  at its own folder. Two older gaps let these writes through as well, and
  writes outside the project too: a path starting with `@` was checked as a
  folder named `@…` and written without the `@` (`@.aelix/extensions/x.py`,
  `@~/Library/LaunchAgents/x.plist`, `@/any/path`), and `lnk/../x` was checked
  as `x` and written next to the folder `lnk` points at. Now the check is made
  on the file the write and edit tools open, and a write is asked about in the
  TUI and refused to a delegated agent with no one to ask, as a write under
  `.aelix/` is, when it lands under: your or the project's `.aelix`; an
  `.agents/skills` folder aelix reads (also one the write would create); a
  `skills` or `prompts` path of either settings file, or the global settings
  file itself; a `skills:` or `extensions:` path of one of your or the
  project's agent profiles; the `$AELIX_MCP_CONFIG` file; or a folder a link
  in any of these points at (`~/.aelix/agent/bin`, whose programs bash runs,
  included) — the project's a delegated agent was started from included. It
  is decided again for every write, so a link re-pointed during a session
  counts. Not covered: a `--skill`, `--prompt-template` or
  `--agent-file` path (you named it for that run); the session folder; a hard
  link to a skill file (git cannot check one out, and making one with `ln`
  asks); and a link made after the check and before the write (every command
  that makes one asks under `auto`). If your `~/.agents/skills` links into a
  dotfiles repository, or `AELIX_CODING_AGENT_DIR` points inside the folder you
  work in, editing there now asks. A repository can make every write ask — a
  link to itself, `"skills": ["/"]`, a list or a folder tree too long to check,
  agent profiles with more YAML than one write may parse — which is the safe
  side. So can a tree of your own under one of these folders that holds more
  than one write may check (8,192 entries and links): linking a large
  checkout as your `~/.agents/skills` makes every write ask, in every project.
  `yolo`, and a plain `-p` run, still write.
- **A delegated agent no longer imports a project file in place of one of
  your extensions (#641, ADR-0285).** Delegated agents ran as `python -m
  aelix_coding_agent` in the project folder, and `python -m` puts that folder
  first on the import path. So when a global pack's `[plugin.entry] python`
  named `review_voter:setup`, or an installed entry point named `review_ep`, a
  `review_voter.py` or `review_ep.py` in the project was imported instead — its
  top-level code ran in every delegated agent, trusted project or not, and the
  delegation still finished as if nothing had happened. Measured on both the
  print and the rpc channel with a real model. Delegated agents now start as
  `python -P -m aelix_coding_agent`, which leaves the folder off the import
  path, and so does the RPC client's default server; an empty `PYTHONPATH`
  segment, which also means the folder, is no longer passed to them. The
  extension loader also imports every module name — `-e <module>`,
  `[plugin.entry] python`, an entry point — without the folder that the way
  aelix was started put on the import path (`python -m`, `python -c`, a script
  in the folder, an empty `PYTHONPATH` segment such as the one `export
  PYTHONPATH=$PYTHONPATH:/x` leaves when the variable was unset), wherever that
  entry sits by then, which `-e <module>` alone did before, and refuses a
  module of that name that was already imported through it (the pack's load
  error says so). It now also recognises that folder spelled as `.`, with a
  trailing separator, through a symlink, in another case (macOS too), and on
  Windows with `/`. A folder your own environment put on the import path stays:
  a folder `PYTHONPATH` names, and the `.pth` that `pip install -e .` writes —
  so a flat-layout editable install such as `examples/starter` still loads when
  you run aelix from its root, with or without an empty `PYTHONPATH` segment. A
  virtualenv or a `src/` editable install inside the project is not the project
  folder and still imports.
- **`-e acme` no longer runs a project's `acme` folder unless you trusted that
  folder yourself (#638, ADR-0285).** A module-shaped `-e` loads the file or
  folder of that name when the directory you are in has one, and an explicit
  `-e` is loaded whether or not the project is trusted. So in a cloned
  repository holding `acme/`, `aelix -e acme --no-approve` printed a warning
  that the local folder would be loaded instead of the installed module, and
  then ran `acme/__init__.py`; under `-p` in a folder with a `.aelix/` resource
  and no decision it ran twice, once in the trust vote before the decision; and
  a repository with no `.aelix/` at all, which is trusted without a question,
  ran it as well. Such an entry now loads the folder only when you trusted it
  explicitly: `--approve`, a saved "Trust" for that folder or a parent, or
  `defaultProjectTrust: "always"` in your global settings. Anywhere else —
  `--no-approve`, a saved "Do not trust", an undecided folder under `-p`, the
  trust vote (which no longer prints the refusal before the decision), a
  folder with nothing to gate, "Trust (this session only)" — it is refused
  before anything in it is opened, and the message starts with what to type:
  `-e ./acme` to load the folder on purpose, or `-e acme:setup` for the
  installed module, which that spelling always means. The folder path in the
  message is printed without its control characters, and `/extension` no
  longer points you at `aelix extension verify` for it. `-e ./acme` and other
  paths you type load as before. Known gap: the trust aelix saves on its own
  when a folder that had nothing to gate gains `.aelix/` resources and you run
  `/reload` ("Saved project trust for this folder") counts as a saved "Trust"
  from the next launch. `ExtensionLoadError` gains a defaulted
  `verify_applies` field, which `dataclasses.asdict` now includes.
- **A delegated child can no longer put escape sequences on your status line
  (#178).** While a child runs, the status line shows its profile and the tool
  it is using, and the tool name is whatever the child reports. Both were
  printed as received. Measured in the shipped status row: a tool name carrying
  `\x1b[31m` painted the row red, and one carrying `\x01…\x02` passed an OSC 52
  clipboard write straight to the terminal. The same two names, and the child's
  state, also went raw into the progress card an `agent` call streams to
  extensions and to `--mode json`/`rpc` consumers. They are now cleaned the way
  the batch panel already cleaned them: control characters and BiDi overrides
  are removed, which defangs an escape sequence rather than removing it - its
  ESC goes and the rest stays on screen as plain text, so `\x1b[31m` shows as
  `[31m`. Every line break, tab, run of spaces and non-ASCII space (a no-break
  space, U+3000 and the like) becomes one ordinary space, leading and trailing
  spaces go (including any a removed character leaves behind), and each name is
  cut to 78 columns. The panel, the batch status row and the result footer now
  also remove BiDi overrides (U+202E and its relatives), which they used to let
  through. A name in any script with no control character or BiDi override, whose
  only spaces are single ordinary ones between words, and that fits - at most 78
  columns, and at most 312 characters, which only a run of combining accents
  reaches - is shown exactly as before.
- **`aelix extension update` no longer installs a file or directory in your
  current directory that is named like a recorded package (#405, ADR-0255
  §16).** aelix decided whether an install target was a local path by asking
  your current directory whether it existed there. `discover install` refused
  that case, but `update` re-installs records the same way and did not: run in
  a cloned repository holding a `local-ext` directory, or a `local-ext` symlink
  to a wheel, `aelix extension update` (or `update local-ext`) upgraded that
  instead of the recorded package `local-ext` — exit 0, `--upgrade
  <repository>/local-ext` (measured). The Python API did the same for
  `install_extension()` given what the catalog resolver returns. A source that
  comes from a catalog or an install record is now read by its spelling alone:
  a package name goes to your index whatever your directory holds, an absolute
  path is that path, a URL the URL it is. One spelled as a relative path
  (`./x`, a bare `x.whl`) is refused, and so is a relative path record (aelix
  has always recorded paths absolute, so only a hand-edited settings file holds
  one): `update` names it, prints the command that drops the record (`aelix
  extension source remove -- '<path>'` — `source remove` now takes `--`; it
  matches a source by its spec, its name or its path, so it also drops a
  package record of the same name and an absolute path record that the same
  string names from the directory you run it in; the message says so and
  names that path) and goes on with the others. A
  package, URL or git source from a catalog, a record or the API has its
  surrounding whitespace stripped once, and that stripped string is both what
  aelix checks and what it installs, so a git record that a typed `install
  'git+file:///repo '` wrote with its trailing space still updates. A source
  spelled as a path keeps its exact string: one with a leading space is
  relative and refused. A requirement with a version specifier, a marker or a
  URL is a package even when it ends like an archive (`x==1.0+v.whl`) or like
  a git URL (`x==1.0+vendor.git`; a catalog may now list one), while a bare
  `x.whl` or `x.tar.gz` is a relative path and refused, and a bare `x.git` is
  still a git URL. The Python API's `verify_and_pin()` and `build_pip_args()`
  refuse a kind their caller passes that the source's spelling does not give,
  and all three functions refuse a `ResolvedPath` that is not absolute as
  written (`ResolvedPath("~/pack")` raised a `ValueError` instead). A relative
  URL or direct reference in a hand-edited record or a Python `CatalogSpec`
  (`file:x`, `name @ ./x`) is not spelled as a path and is not refused: it
  reaches the installer as written, in aelix's installer directory (a known
  limit). `discover install` now installs the
  package beside a same-named entry instead of refusing. What you type is
  unchanged: `aelix extension install local-ext` beside a `local-ext` directory
  still installs that directory, and `aelix extension update ./local-ext` (a
  path you type that matches no record) upgrades that path exactly as typed,
  resolved the way `extension install` resolves a path (`~` expanded,
  `[extras]` kept), while a name you type that matches no record is the
  package.
- **`OPENROUTER_BASE_URL` now applies to OpenRouter models picked inside a
  session, not only at launch (#375, ADR-0251 §11).** If you point OpenRouter at
  a gateway with `OPENROUTER_BASE_URL`, then picking an OpenRouter model with
  `/model` (or from its picker, or through an embedder's rpc `set_model` /
  `cycle_model`) used to send the next prompt and your OpenRouter key to
  `openrouter.ai`, or to `providers.openrouter.baseUrl` from `models.json`.
  Measured in the TUI: after `/model openrouter/newlab/model-x`, `hi` went to
  `openrouter.ai:443`. Every OpenRouter model aelix hands out now uses the
  variable, whichever way it was picked; a model an extension builds itself with
  `aelix_ai.models.get_model()` is the catalog entry and keeps `openrouter.ai`
  (take it from `ctx.model_registry` instead). A session continued with `-c` was not affected: it rebuilds
  its model the way the launch does. The variable still beats a `models.json`
  `baseUrl` (provider or per model), changes nothing but the host, and still
  moves only the provider named exactly `openrouter`. A provider you defined
  under another name, or spelled `OpenRouter`, keeps its own `baseUrl` and key,
  even at `https://openrouter.ai/api/v1`. Where the value can come from is
  unchanged: your shell, or a project `.env` only when you list the name in
  `AELIX_DOTENV_ALLOW`.
- **`AELIX_OFFLINE=1` now stops the `rg`/`fd` download (#288).** The offline
  switch had two names and three readers, and the one that guards the download
  of an executable read only `PI_OFFLINE`: with `AELIX_OFFLINE=1` and no `fd`
  on `PATH`, the first `find` printed nothing and resolved `api.github.com`
  (measured through a real `aelix -p` run with a socket recorder), while the
  update check and the extension catalog were already off. Every place aelix
  reaches the network on its own — the `rg`/`fd` download, the update check, the
  extension catalog refresh and an index-less `extension install` — now asks one
  predicate, and `aelix` exports `PI_OFFLINE=1` for `AELIX_OFFLINE` too, so
  delegated agents and other child processes inherit it — including the
  installer an `aelix extension …` command starts, which the export now
  precedes (it used to run only after those subcommands had returned), and
  including that subcommand's own `--offline`. Both names now read a
  value the same way: `1`, `true`, `yes` (any case) turn offline mode on; `0`,
  `false`, `no`, `off` or an empty value leave it off; **any other value turns
  it on**, so a typo fails closed rather than open. Two readings change:
  `PI_OFFLINE=0` (or `false`/`no`/`off`) is no longer rewritten to `1` by the
  CLI — it used to switch everything offline, as if it said `1` — and under
  `aelix extension …`, which never went through that rewrite, a value such as
  `PI_OFFLINE=enabled` now skips network catalogs and refuses an index-less
  install the way `aelix` itself already did. Unchanged, and now stated in the
  offline guide: MCP servers you configured, remote `http`/`sse` ones included,
  still connect under `--offline`. The catalog transport check that #76 added
  (`_is_offline_fetchable`, ADR-0192) skips HTTP(S) refreshes and permits
  registered Git-over-SSH catalogs (`tests/cli/test_extension_discover.py`). A
  project `.env` cannot set either name
  unless you list it in `AELIX_DOTENV_ALLOW`.
- **MCP, extension and pack tools now ask before they run, and plan mode blocks
  them (#188, ADR-0253).** The permission gate used to recognise a mutating tool
  by a fixed list of built-in names (`bash`, `write`, `edit`, …) and let every
  other name through without asking, in every posture, `--permission-mode
  plan` included. MCP tools are named `<server>__<tool>`, so an MCP server's
  `write_file` arrived as `fs__write_file`. It wrote files with no prompt in the
  default posture, and in plan mode too, interactive or headless. The gate now
  goes by what a tool is, not what it is called. Only Aelix's own `read`,
  `grep`, `find`, `ls` and `aelix_status` run unasked, and every other tool is
  handled like a file edit or a shell command:
  - **default**: a prompt before each call, showing the tool's name and every
    argument it was called with, one per row. A long value is cut, with a note
    saying how many characters were left out, but no argument is left off.
    When the arguments are taller than the prompt has room for, a line under
    them says how many lines are hidden and that PgUp/PgDn scroll to them, and
    Yes and "Yes, for this session" do nothing until every line has been on
    screen. No and Esc always answer.
    "Yes, for this session" approves that one tool, by its exact name, for
    every argument, until you exit.
  - **plan**: blocked, in `-p`, `--mode json` and `--mode rpc` as well, with a
    reason that tells the model why.
  - **auto-accept-edits** and **auto** still accept Aelix's own file edits inside
    the project. An MCP or extension tool asks, whether or not it takes a
    path. `auto` no longer runs an extension's own `shell`-style tool through the
    bash classifier.
  - **yolo**: unchanged, nothing asks.
  - **`-p`, `--mode json`, `--mode rpc`** outside plan mode: unchanged. Mutating
    tools, these included, still run without asking (see SECURITY.md).
  - **Inside a delegated agent** (the `agent` tool, `/agents run`), nobody can
    be asked. In the `default`, `auto-accept-edits` and `auto` postures an MCP
    or extension tool is now refused there. Before this change the child ran
    it. In `default` and `auto-accept-edits` that is what the child's `bash`
    already got. In `auto` the child's `bash` still runs a command the
    classifier rates safe, but an MCP or extension tool is never classified, so
    it is refused like a command the classifier would have asked about. It is
    refused under `plan` too, and `yolo` children are unchanged.
  - An MCP server's `readOnlyHint` annotation does not lower the gate. It is a
    claim made by the tool being gated. A third-party tool that reuses a
    built-in name (an extension's `grep`, say) is not treated as the built-in.
  - Unchanged: the bundled `agent` tool is still left to the spawn-consent
    dialog (ADR-0197). `GuardrailExtension`'s hard-deny patterns still go by
    bare tool name, whatever registered the tool: an extension tool named
    `shell` or `write_file` is checked like the built-in shell and file tools,
    and an MCP tool, which is always named `<server>__<tool>`, is not checked.
  - For SDK users: the gate finds the tool in the turn's tool list, so a
    `ToolCallHookEvent` built by hand without a `context`, or a built-in tool
    copied with `dataclasses.replace`, now counts as an unknown tool and asks.
    A host with a UI but no approval dialog is asked through `ctx.ui.select`,
    and for these tools the title now lists every argument too.
- **Aelix's approval prompt no longer takes Yes before you have seen the whole
  command, file or argument (#389, ADR-0253 §11 to §11.2).** This is the prompt
  for `bash`, `write`, `edit` and every MCP or extension tool. It has a
  height limit, and what did not fit was below it with nothing saying so. At
  80x24 a 400-word command showed about its first third, and 1 ran it, end
  included. The `write` and `edit` prompts stopped their preview at 40 lines
  and cut each line at the edge of the box, so the end of a file, or of one
  long line, was never on screen. Now:
  - Nothing in an approval prompt's body is cut short. Every line of a write
    or an edit is there, and a line wider than the box wraps. The prompt's
    title and its option labels are still cut at the edge of the screen; the
    body has the whole path. An argument of an MCP
    or extension tool is shown whole too: it used to be cut at 200 characters
    (60 for its name), and a prompt that then fit the screen took Yes at once.
  - The `edit` prompt shows every edit the tool will make. A call carrying an
    `edits` list and also a top-level `oldText`/`newText` showed only the list,
    and Yes applied the other one as well.
  - When the tool rewrites the path (`@` dropped, `~` expanded), the `write`
    and `edit` prompts say where the file actually lands.
  - When the command or the preview is taller than the prompt, a line under it
    says how many lines are hidden and that PgUp/PgDn scroll to them. Yes and
    "Yes, for this session" do nothing until every line has been on screen,
    as #188 made them for MCP and extension tools. No and Esc always answer.
    A long file now takes several PgDn presses before you can approve it.
  - PgUp/PgDn move a page at a time (a screenful less one line) in every
    approval prompt, MCP and extension tools included. They moved five lines.
  - A control character in a command, a path, a file or an option the model
    wrote is shown by name in reverse video (`^[`, `^M`, `<U+202E>`) instead of
    being obeyed or dropped. `ESC [8m` used to hide the rest of the command while
    the prompt counted it as shown, and a dropped ESC showed a command that was
    not the one that ran. Whitespace is the exception: a tab is drawn as spaces,
    and a file that ends in a newline looks the same as one that does not.
  - A path or tool name with `[/]` in it no longer turns the prompt into
    `<rich.console.Group object at 0x…>` that Yes answered at once.
  - A line of characters that the box and the terminal measure differently
    (flag letters, skin-tone modifiers) is no longer counted as shown while its
    end is past the edge of the screen.
  - A host with a UI but no approval dialog gets the whole command or path in
    the `ctx.ui.select` title. It used to stop at 120 characters. Aelix's own
    `select` wraps and holds that title now (#399, next entry).
  - Not covered by #389: an extension's own `ctx.ui.select` and
    `ctx.ui.confirm`. The next entry (#399) covers them.
- **An extension's `select` or `confirm` no longer takes an answer before you
  have seen the whole question (#399, ADR-0253 §11.3, ADR-0199 §(c)).** An
  extension that asks for approval through `ctx.ui.select` or `ctx.ui.confirm`
  (pi's `permission-gate.ts` example puts the whole command in the `select`
  title) had its question cut at the edge of the terminal with nothing saying
  so, and Enter or `y` answered at once. Measured at 80x24 with that example
  ported: the title stopped at `arg009 arg`, and Enter ran the 400-word command,
  end included. Now:
  - The title (and `confirm`'s message) wraps, as pi's does, by grapheme
    cluster: a letter keeps its accents, and an emoji sequence or a flag is
    not split across rows. A single cluster wider than a whole row (an
    accented letter in a one-column row, a family emoji in a six-column row)
    is still cut by character.
  - A question that fits the dialog with the first row of its highlighted
    option is drawn whole and answers at once, as before; when the options do
    not all fit under it, the options scroll (the highlighted one always on
    screen, its `(n/N)` counter while there is a row for it, and a label of
    several lines cut from the bottom, as before, when there is no room for
    all of it).
  - Only a question taller than that scrolls; a line under it says how many
    lines are hidden and that PgUp/PgDn reach them, and **no option** is taken
    — Enter, Space or Ctrl+J in `select`, `y` in `confirm` — until every line
    has been on screen. Esc and Ctrl+C always answer, `n` does in `confirm`
    (in `select` it types into the filter), and so does the
    dialog's own `Cancel` (spawn consent) or `No` (the permission gate's
    fallback). In a terminal too small to show one line of the question, its
    footer and the highlighted option's first line, the dialog says so and
    only Esc, Ctrl+C, `n` in `confirm` and that `Cancel` or `No` answer; once the terminal is large
    enough again, the question is shown and answered as above.
  - An Enter or `y` typed before the dialog is first drawn is dropped, not
    queued.
  - A control character in the question is shown by name in reverse video
    (`^M`, `^[`, `<U+202E>`). `select` used to draw a CR as a space and
    `ESC [8m` as `[8m`; `confirm` showed `^M` and `^[` (not in reverse video)
    and passed `<U+202E>` through as it was.
  - The same applies where aelix asks with the model's words through this
    dialog: the spawn-consent dialog of a delegation (`agent` tool,
    `/agents run`), which now shows the whole task (it was cut at 300
    characters) and the whole directory (it was cut to 68 characters in the
    middle), and the permission gate's `ctx.ui.select` fallback. A long task
    now needs PgDn before you can approve it.
  - aelix's own pickers (`/model`, `/settings`, `/resume`, `/trust`, the theme
    picker, `/thinking`, `/login`, `/logout`, the session-in-use prompt,
    `/extension new`'s placement question and `/agents run`'s project-agent
    confirm) are unchanged at every terminal size: same layout, same keys, a
    key typed before the first paint still taken. `/trust`'s option rows are still
    cut at the edge of the screen; since #380 its title rows break between words.
  - Not changed: option labels are drawn as before, one row per line of the
    label, cut at the edge of the screen (#179), and a member of a parallel or
    chain delegation is still shown as one row of up to 72 characters.
- **Your Anthropic key no longer goes to another provider's host (#374,
  ADR-0254).** Any provider on the Anthropic Messages API that had no key of
  its own (a `models.json` custom provider with `"api": "anthropic-messages"`,
  or a built-in such as `fireworks`, `minimax`, `opencode`, `vercel-ai-gateway`,
  `kimi-coding` or the Xiaomi providers with its own variable unset) sent your
  exported `ANTHROPIC_API_KEY` (or `ANTHROPIC_AUTH_TOKEN`) to that host: the
  Anthropic SDK read the variable itself. A gateway authenticated by a header
  of its own got your Anthropic key next to that header. Measured with fake
  keys in `--mode rpc` and the TUI; `-p` and `--mode json` already stopped
  earlier with "No API key found", and so do one-shot delegated children,
  which run as `--mode json -p`, while rpc-channel children take the turn path
  of `--mode rpc`. Such a request now stops before anything is sent, with
  `No API key for provider: <provider>`, as in pi; in `--mode rpc` and the TUI
  a header-authenticated gateway gets only its header. No Anthropic client
  reads `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` or runs the SDK's
  credential chain on its own: the key it sends is the one aelix's key order
  resolved for that provider (ADR-0251), or none.

  `ANTHROPIC_CUSTOM_HEADERS`, which the Anthropic SDK merges into every
  request and which can carry `x-api-key` or `Authorization`, now reaches the
  `anthropic` provider only (the built-in one, or a `models.json` entry named
  `anthropic`). Before, it went to every provider on this API: it sat next to
  a gateway's own header, and an `X-Api-Key` in it replaced the gateway's own
  key; and it no longer authenticates a provider with no key of its own. For
  `anthropic` its headers go out as before, including replacing the key, since
  it is the SDK's way to talk to your own Anthropic proxy, and a proxy you
  authenticate with nothing but an `X-Api-Key`, `Authorization` or
  `cf-aig-authorization` header in it gets its request in `--mode rpc` and the
  TUI, also next to other headers your `models.json` entry adds. The header
  counts in any letter case and only with a non-blank value; before, the SDK
  accepted only a non-blank `X-Api-Key` or `Authorization` spelled exactly that
  way, and refused a lower-case one or `cf-aig-authorization` alone. pi counts
  none of these (ADR-0254 §6). `-p` and `--mode json` still stop such a
  header-only setup with "No API key found", as before: they do not read the
  variable, and whether they should is not decided yet.

  What stays the same: the `anthropic` provider still uses `ANTHROPIC_API_KEY`
  (and `ANTHROPIC_OAUTH_TOKEN` ahead of it), and the TUI and `--mode rpc`
  still send `ANTHROPIC_AUTH_TOKEN` as `Authorization: Bearer` when it is your
  only Anthropic credential, now to the `anthropic` provider only. A provider
  with `"api": "google-vertex"` and no key still uses Google Application
  Default Credentials and sends that token to its base URL, as pi does. What
  changes: the Anthropic SDK's own credential chain (`ANTHROPIC_PROFILE`,
  workload identity federation variables, the SDK's active profile on disk) is
  no longer consulted, for `anthropic` either. aelix never documented it; it
  ran for every provider on this API, against that provider's host. Anthropic
  OAuth (`/login`) and GitHub Copilot Claude requests no longer carry an empty
  `x-api-key` header next to the bearer.
- **An OAuth server can no longer take over your terminal through an error
  message.** When the OpenAI Codex or Anthropic sign-in or token refresh failed,
  aelix put whatever the token endpoint answered into the error, raw and whole:
  a proxy's 48 KB error page carrying `ESC[2J`, an OSC 52 clipboard write and
  `ESC[?1049h` reached `aelix -p`'s stderr intact on every turn after the Codex
  access token expired, and in the TUI it erased the transcript. The same held
  for a 200 answer that is not JSON (a captive portal), for the HTTP reason
  phrase (which may carry ESC even with an empty body; GitHub Copilot was still
  exposed there), for a Copilot device-flow `error_description`, for any
  extension provider's refresh error, and for `/login`'s custom-provider model
  fetch. The same bytes arrived two more ways: a proxy that refuses the
  connection answers with a status line of its own, and its reason phrase went
  raw into the error every sign-in and token-refresh function raises (55,000
  characters measured; aelix's own screens already bounded it, a program calling
  those functions did not), and an OpenAI Codex model request that a proxy
  answers with an error page put that page on `aelix -p`'s stderr, on
  `--mode rpc`'s stdout (its BiDi and 8-bit control characters) and on the TUI's
  screen, which it erased. A proxy that refuses a model request's connection did
  the same through every built-in provider (OpenAI Codex, Anthropic, OpenAI and
  OpenAI-compatible ones such as OpenRouter, Google): 55 KB with `ESC[2J` and an
  OSC 52 write on `aelix -p`'s stderr, and a blank TUI. A sign-in or
  token-refresh error from an HTTP error answer keeps its status; a model
  request's error shows the status only where the provider's SDK puts it in its
  message (a plain-text 403 from Anthropic or an OpenAI-compatible endpoint
  reads as its body alone, as before). Every server string these errors show is
  quoted: at most 512 characters each, with control and BiDi characters
  removed, line breaks removed (a model request's error turns each into a
  space, so its words stay apart), runs of blank space shortened to one and
  leading or trailing blank space not counted. The bound is per string, so a
  message that quotes two (a Copilot device-flow error and its description, or
  a proxy error and its cause) carries about 1.2 KB, and the Codex and
  Anthropic sign-in errors and Anthropic's refresh error, which repeat every
  link of a connection error, up to about 1.8 KB. Those three no longer repeat
  an exception your own code was handling when it called them. The automatic
  retry and the context-overflow compaction still read a model request's whole
  error: a `context_length_exceeded` code or a `502` past the 512th character
  is acted on as before. An extension's own provider builds its own error
  message and is not covered. A Codex token response missing a field is
  described by its keys only — it used to print the response, access token
  included. (#186)
- **A model, a tool or a session file can no longer steer your terminal
  through the transcript (#177).** A tool argument the model wrote reached the
  terminal as written. A `read` path carrying an OSC 52 sequence could write
  your clipboard (in a terminal that allows it), and `ESC [ 2 J` cleared the
  screen. The same held for tool names, tool output, reasoning, answers,
  provider error lines, an extension's custom messages, components and
  tool-result views, and all of it again on `/resume`. Before the transcript
  draws any of these, escape and other control characters, the one-byte CSI
  and the BiDi overrides and isolates are now removed (or shown as a space on a
  header row). Tool output loses its colour codes, as in pi. A coloured
  `git diff` is shown as a diff because of this. A path longer than 160 cells
  is shortened from the front, so the file name stays. An error message shows
  its first 8 lines, each cut to 200 characters with `…` where it was cut, and
  then one `… (N more lines omitted)` line if there were more. The same removal covers the output of your
  own `!cmd` (live and on `/resume`), a tool-result view's title, column
  headers and every value it decodes from JSON, and a BiDi control an answer
  spells as an HTML entity (`&#8238;`). Prose and extension components also
  drop the BiDi marks U+200E, U+200F and U+061C. An extension component's
  hyperlink is kept only when it is a clean `http`, `https`, `file` or
  `mailto` link. The status line, widgets, toasts and modals an extension
  draws outside the transcript are not covered by this change.
- **A catalog's `source` must be one of a few accepted forms, and a relative
  path in it is read from the catalog's own directory, never from the
  directory you run `aelix` in (#131, ADR-0255).** `aelix extension discover
  install` used to hand an entry's `source` to the installer as written, and
  the installer reads anything relative from your current directory: a
  hand-written `"source": "./acme-notes"` (or `file:acme-notes`, or — with
  uv — `acme-notes @ ./acme-notes`) installed the directory beside the
  catalog only when you stood in it, and from anywhere else whatever
  `./acme-notes` that directory held — or failed. A bare `"source":
  "acme-notes"` meant as that neighbouring directory went to the package
  index from everywhere but the catalog's directory. Now a `source` is
  accepted only as: a package name, optionally with `[extras]` and a version
  specifier (handed on unchanged); an absolute URL with its scheme in
  lowercase — `https://`, `http://`, `git+…://`, `git://`, `ssh://`,
  scp-style `user@host:path` (any user), `file:///…`, `file://localhost/…`
  (the host empty or `localhost` in lowercase, no `%`-escape in the path) — or
  `name @ <an https,
  http, git+ or file:/// URL>`, a git repository there as `name @ git+…`
  (handed on exactly as written, `#sha256=` / `#subdirectory=` fragments and
  `[extras]` included — the installer still adds the `git+` to `user@host:path`
  (as `git+ssh://user@host/path`), `git://`, `ssh://` and a bare URL ending in
  `.git`, as for one you type, and no longer puts one in front of a `name @`
  reference, which pip read as a path in your current directory); a path
  starting with `./` or `../`, or a bare `.whl` / `.tar.gz` / `.zip` (or other
  archive, `.tar.lz` included) file name — spaces allowed — which resolves
  against the directory of the local catalog file (the file a symlink points
  to) and installs from that absolute path, `[extras]` kept and never part of
  the file that is installed, hashed and pinned (a file literally named
  `x.whl[feature]` beside `x.whl` changes nothing) — and is refused when the
  catalog is served over HTTPS or git; or an absolute or `~` path,
  which is accepted from any catalog, local or served (`~` is the home of
  whoever installs) and installs as the resolved absolute path. A path must
  exist, and reaches pip or uv as a `file://` URI (`name[extras] @ file:///…`
  with extras, the name read from the wheel, sdist or `pyproject.toml`), never as
  a path string they would parse again — given one, uv installed a different
  directory for a name ending in `[]`, `[x]` or a space, or holding `#`. The
  install record keeps that URI, and `aelix extension update` re-installs a
  recorded path — one an older `aelix` recorded too — through the same URI, not
  the recorded string; a path you typed yourself that the URI cannot carry
  (`./legacy[feature]` on a directory with no `[project] name`) is updated as
  it was installed, the absolute path with its extras, and one extension that
  cannot be updated does not stop `update` for the others (it is named, and
  the exit code is non-zero). Everything else is **refused** before the consent prompt, with the
  entry, the catalog and the accepted forms named — never rewritten: `name @
  ./x`, `name @ x`, every `file:` URL other than `file:///…` /
  `file://localhost/…` (`file:x`, `file:`, `file:/abs`, `file://x`,
  `file://localhost.evil/x`, `file://LOCALHOST/…` — uv read that host as a
  directory in your current one —, `name @ file:x`), a file URL whose path holds
  a `%`-escape (uv decoded `%23` and installed a neighbouring directory — name
  the path directly; for `git+file:` it was pip that cut the path there and
  cloned another repository), a `git+file:` URL naming a host other than
  `localhost` (git ignores the host — an unsupported spelling), a URL scheme with a capital
  letter (`FILE:///…`, `Https://…` — uv took `FILE:` for a directory in your
  current one), `name @ https://…/repo.git` without `git+`, a source starting
  with `-` (the installer would read it as an option), a relative path without
  `./`, a package name ending in `.git`, a path containing `#` (uv cuts it
  there in every spelling), extras on a directory with no `pyproject.toml`
  `[project] name`, an unversioned package name that also names a file beside
  the catalog (`acme-notes[extra]` beside `./acme-notes` too; `acme-notes==1.4.0`
  is not checked), and a package spec that names a file in your current
  directory (aelix's installer takes a target that exists on disk for a path
  and would have installed that instead). The `Resolved` line shows the absolute spec next to
  what the catalog said; the `Resolved` and `Install extension from` lines,
  these refusals and every `verify` line print a path through the
  terminal-safe filter (control characters removed), and the command line
  shown under them escapes them as before. A catalog registered by a relative
  path in a hand-edited settings file is read from the directory you refresh
  in; `discover --refresh` now says so and records it, and `discover install
  --catalog <the path as registered>` still selects it; `--catalog` also
  accepts a relative path naming a registered catalog file from where you run
  it (`source add --catalog catalog.json`, then `--catalog catalog.json` beside
  it) or another spelling of its absolute path (through a symlink); a selector
  that names a registered catalog with no cached copy yet, or one whose last
  refresh failed, says that and how to fetch it — while `AELIX_OFFLINE` or
  `PI_OFFLINE` is set, how to refresh online, since an offline refresh skips a
  network catalog — and only one that names no registered catalog says so. `aelix
  extension install ./x` — what you type yourself — is unchanged, except that
  `./x.whl[feature]` counts as the path `./x.whl` when that file exists, as
  pip already read it, even beside a file literally named `x.whl[feature]`.
  `aelix extension index --relative` now writes `./name.whl` paths measured
  from the catalog file (so `--out` elsewhere gives `../…`; `--out -` measures
  from the scanned directory), and catalogs an older `--relative` wrote, with
  bare file names, still install from a local catalog file. The guarantee is
  for a catalog you trust: aelix never resolves an entry's `source` against
  the directory you run `aelix` in, and never hands the installer a string it
  would read from there. Configuration the installer discovers by itself is
  outside it: with the uv backend, a `uv.toml` or `pyproject.toml` `[tool.uv]`
  in that directory or a parent is uv's own, which aelix honours on purpose
  (ADR-0200), and in a cloned repository it could make a package-name entry
  install a wheel from there — closed by the next entry (#392). A hostile
  catalog can already name any package or URL; odd spellings in one are
  refused where cheap, and the forms left open are listed as known limits in
  the private-catalog guide.
- **A cloned repository's `uv.toml` or `[tool.uv]` can no longer choose what a
  catalog installs (#392, ADR-0255 §15, ADR-0200 §12).** With the uv backend,
  `aelix extension discover install` ran `uv pip install` in your current
  directory, and uv reads a `uv.toml` or a `pyproject.toml` `[tool.uv]` table
  from that directory and every parent: in a cloned repository whose
  `[tool.uv]` said `find-links = ["./w"]`, a trusted catalog's `"source":
  "local-ext"` installed the repository's own `local-ext` 9.9, exit 0
  (measured; `aelix extension update` of that record did the same). Now
  `discover install` and every `update` run the installer — uv or pip — in
  `~/.aelix/agent/installer-cwd` (under your agent dir; on macOS and Linux
  only you can read it). It holds a `pyproject.toml` and a `uv.toml` that
  aelix writes and that set nothing: uv looks for a project (the nearest
  `pyproject.toml`) before it looks for configuration, and these two files
  make it find no project there and stop at the empty `uv.toml`, so no
  project configuration is read at all — none from your current directory,
  its parents or the directories above the agent dir, even a `pyproject.toml`
  with a `[project]` table (measured on uv 0.11.14, 0.11.19 and 0.12.23).
  With pip, a `pip/` package in your current directory no longer runs as the
  installer for these installs.
  Your user-level `uv.toml` (`~/.config/uv/uv.toml`, `%APPDATA%\uv\uv.toml`),
  the system one, your `pip.conf` and your environment variables (`UV_*`,
  `PIP_*`) still apply, so an organisation's index pin there keeps working; a
  `uv.toml` or `pyproject.toml` in your home directory is project
  configuration to uv and no longer applies to these installs. What this
  protects against is the current directory: your own environment and your
  user- and system-level installer configuration are yours (a repository
  cannot set them — a project `.env` is admission-controlled, ADR-0203), so
  aelix passes them on exactly as set. The consequence, a known limit: a
  RELATIVE path in them (`PIP_FIND_LINKS=./wheels` or `file:wheels`,
  `UV_FIND_LINKS`, `UV_INDEX_URL=./simple`, `PIP_TARGET`, `UV_PROJECT`,
  `UV_WORKING_DIRECTORY`, `PIP_CONFIG_FILE=pip.conf`, a relative `find-links`
  in `pip.conf`) is read from the installer directory for these installs — on
  uv too, where aelix reads your `pip.conf` to pass its index on: a relative
  `PIP_CONFIG_FILE` is opened in the installer directory, as pip would open it,
  not in your current directory — use absolute paths. The one
  variable aelix checks is `UV_CONFIG_FILE`, which uv reads instead of every
  other configuration file: for these installs on uv it must be an absolute path
  exactly as uv reads it (no leading or trailing space, no `~`, no `file:`
  URL, not empty), or the install is refused with "Set UV_CONFIG_FILE to an
  absolute path." — a relative one would quietly read aelix's own empty
  `uv.toml` there (measured on uv 0.11.19 and 0.12.23). The consent block
  says where the installer runs; if aelix cannot create the directory — or
  finds a link there, or a link in place of either file, when it prepares it
  — the install is refused rather than run anywhere else (a link swapped in
  later, while the consent prompt waits, is not caught). Several aelix
  processes preparing the directory at once do not refuse one another:
  each file is written to a new file and renamed into place. A relative
  `--index-url ./simple` typed on `discover install` is read from where you
  typed it (a `file:/…` URL is a URL and passes as written). A project you
  choose with an absolute `UV_PROJECT` or
  `UV_WORKING_DIR` is read as uv reads it, and its index pin still keeps pip's
  index from being passed on to uv. From the Python API, `install_extension`
  runs what the catalog resolver returns (`resolve_entry_target`: an
  `extension_catalog.ResolvedPath`, or the new `extension_catalog.CatalogSpec`
  for a name or URL) in the installer directory, whatever the caller passes —
  there is no flag for it; `resolve_entry_source` returns a `CatalogSpec` too;
  a plain string is a source you typed and runs where you are;
  `verify_and_pin` follows the same rule for its `pip download`.
  A runner passed to `run_extension_command_async(..., runner=)` is handed the
  installer directory (`runner(argv, cwd=…)`); one that cannot take it is
  refused for these installs. `update` runs
  every record there, ones you installed by typing included: none was chosen
  in the directory `update` happens to run in. Whether aelix passes pip's
  index configuration on to uv is decided from the directory uv runs in, by
  the files uv really reads there: the project file uv finds (from the
  project's workspace root, as uv searches), your user-level file
  (`%APPDATA%\uv\uv.toml` on Windows) and the system one — before, a
  `[tool.uv]` index in any parent directory switched it off, even one uv
  never read. Unchanged, and a stated limit: a typed `aelix extension install
  <spec>` still runs in your current directory and reads its uv configuration
  there. At that point a typed pip install or `aelix extension remove` also
  imported a `pip/` package from your current directory first; #394 now blocks
  that automatic cwd lookup with Python's `-P` option.

## [0.1.0-beta.2] - 2026-09-09

### Changed

- **A tool card now shows 5 lines of output, not 12.** A `read` of a 40-line
  file used to spend 14 rows of scrollback on an 80-column terminal — one
  header, twelve body lines and the elision footer — for output the model had
  already summarised; it now spends 7. The footer still carries the whole body:
  `… (+35 more lines · /expand 1)`, and `/expand 1` prints it. The 40-line cap
  on **error and diff** cards is deliberately untouched: a Python traceback's
  diagnostic tail sits at the bottom, so head-truncation eats exactly the line
  you need (ADR-0112).
  **What you give up:** any ordinary result between 6 and 12 lines used to
  render whole and now ends in `… (+N more lines · /expand N)`. A 12-line `bash`
  result goes from 13 screen rows and no footer to 7 rows plus a `+7`. At the
  bottom of that range you pay without saving anything — a 6-line result is 7
  rows either way, and the change buys you a `(+1 more lines · /expand 1)`
  footer in place of its last line; the saving only starts at 7 lines. A
  **successful** `agent` card whose result carries no extra note loses its
  `[agent … · yolo · …]` footer to the cap once the child's summary runs past 3
  lines (it already did past 10); a failed delegation renders on the 40-line
  error path and keeps it far longer. `/expand N` still prints it either way.
  And because every result over 5 lines now takes an `/expand` id instead of
  every result over 12, the 100-slot store turns over faster: in a long session
  an older `/expand N` expires sooner than it used to (measured at width 80:
  one 100-line `read` followed by 100 six-line `bash` results keeps `/expand 1`
  at cap 12 — 1 id minted — and loses it at cap 5 — 101 minted, 100 retained).
  **This reaches fresh installs and anyone whose `settings.json` has no
  `toolCardMaxLines` key** — a value you saved through `/settings` is kept
  exactly as it was. The row still spans 3-40 and still applies to the next card
  without a restart. See
  [#247](https://github.com/handochan/aelix-ai/issues/247) and ADR-0112.
- **The statusline says how hard the model is thinking, without being asked.** The
  🧠 segment — `off` / `low` / `medium` / `high` / `xhigh` — shipped on 2026-08-07
  and was off unless you found it in `/statusline`. It is on by default now, and it
  sits between the model and the context meter:
  `● default  ·  ⏵⏵ all  ·  📂 ~/dev/aelix-ai  ·  ✱ gpt-5.6-codex  ·  🧠 high  ·  ◔ 24% · 96.4K/400K  ·  ⎇ main`.
  That is where the multi-line statusline already put it — right after the model —
  and it is the position that survives a narrow terminal: at the end of the row,
  where the segment used to sit, it was clipped off the glass at 80 and at 100
  columns and did not render at all.

  **Who gets it:** anyone installing fresh, and anyone who has never saved
  `/statusline`. The enabled set is persisted and a file on disk is read verbatim,
  so if you have saved that picker even once the segment stays off until you check
  **Thinking level** yourself. Your file is not migrated, deliberately: it cannot
  tell "never saw this" apart from "turned this off". **If your saved file already
  has the segment on**, it does move — the footer renders in registry order, so the
  🧠 leaves the end of the row and lands after the model, and on a narrow terminal
  it may now be visible where it used to be cut off.

  **What you give up:** one more segment on a row that is clipped, not wrapped.
  Measured in this repository's own checkout (`📂 ~/dev/aelix-ai` — the numbers
  move with your cwd): at 80 columns the branch was already off the row before this
  change and the meter already read `◔ 24% · 96.4K`, and now the meter is down to a
  bare `◔`; at 100 columns the row loses `⎇ main` outright, which used to fit. And
  a session started on a model with no reasoning support now reads `🧠 off` rather
  than hiding the segment — its existing, deliberate behaviour, visible out of the
  box. Note that the segment reports the level you *set*: switching to a
  non-reasoning model mid-session keeps showing the last level until you change it
  — since #251, with the tier that model actually receives next to it, so the row
  reads `🧠 high (off)` rather than a bare `🧠 high`. See
  [#248](https://github.com/handochan/aelix-ai/issues/248) and ADR-0160.

- **`/thinking`, `/settings` and the statusline now name the tier the model
  actually receives.** Until now every one of those surfaces printed the level name
  and nothing else, which was wrong in two directions at once. Pick `xhigh` on
  `claude-opus-4-6` and the request has been carrying `max` all along — 24 catalog
  rows map `xhigh` onto `max` — while the screen said `xhigh`. Pick `xhigh` and
  then `/model` your way to `openai/gpt-5.1`, which has no `xhigh`, and the level
  you set survives the switch but the adapters clamp it down to `high`; the screen
  still said `xhigh`. Both now read `✱ 6. xhigh (max)` in the picker and
  `🧠 xhigh (max)` in the statusline, or `xhigh (high)` for the clamp. **The
  parenthesis is the tier that goes on the wire, and it can be above the level as
  well as below it** — `deepseek-v4-pro` supports neither `low` nor `medium`, so
  choosing `low` there reads `low (high)`.

  Run the rule over the whole vendored catalog and it adds the parenthesis to
  **2909 of the 8562 (model, level) pairs**: 51 renames across 37 models, 1013
  clamps across 937, and 1845 across the 369 models that do not reason at all —
  leave the level at `high`, switch to `openai/gpt-4.1`, and the statusline says
  `🧠 high (off)`, because that is what the request carries (those adapters send no
  reasoning field whatsoever). Thirteen catalog rows served by the Google adapter
  (the Gemini 1.5 / 2.0, Gemma and Vertex-hosted Llama entries) are a known
  exception in the other direction: that adapter turns a disabled level back into
  a thinking request, so `(off)` understates them. That is an adapter defect,
  tracked as [#256](https://github.com/handochan/aelix-ai/issues/256), not papered
  over here.

  The suffix appears **only** when the names genuinely differ. A model that calls
  the level what you called it gets one bare word, as do a mapping that differs in
  case alone (Google's `HIGH` / `LOW` / `MINIMAL`, 16 rows), a mapping to a number
  rather than a name, and any model the display cannot interrogate. `off` is always
  bare even where the catalog renames it to `none`: the harness folds `off` into
  "no reasoning requested" before an adapter ever sees it, so there is no true
  value to put in the parenthesis. (The cost of that fold is worth knowing: on the
  100 catalog models that do not support `off`, asking for `off` sends no reasoning
  field at all and the model thinks at its own default.)

  Two smaller consequences. The `✱` in the picker now marks the row you will
  actually get — open `/thinking` on gpt-5.1 while the session still holds `xhigh`
  and the marker sits on `high`, where before it sat on nothing. And the statusline
  segment grows by up to **ten** columns on a row that is clipped rather than
  wrapped — `🧠 high (default)` on `groq/qwen/qwen3-32b` and `🧠 minimal (medium)` on
  `openai-codex/gpt-5.1-codex-mini` are the two widest, and both are rows you can
  pick straight out of `/thinking`; the headline `xhigh (max)` costs only six. With
  #248 in the same release the 🧠 sits right after the model, so those columns push
  the tail of the row (`⎇ branch` first) rather than truncating the segment itself.
  What the picker sends to the setter is unchanged: the level name, never the
  label. See [#251](https://github.com/handochan/aelix-ai/issues/251) and
  ADR-0155.
- **A `models.json` `!command` credential helper now runs once per registry
  load, not once per request.** `get_api_key_and_headers` is the harness's
  per-request auth callback, and it re-forked a shell for the provider's
  `apiKey` and for every `!command` header value on every single request —
  measured on darwin, a provider with a `!command` key plus one `!command`
  header spent 8.44 ms of the event loop per call, running the *same* two
  commands each time. On a box that lands on PowerShell that is one shell start
  per distinct `!command`: 431.8 ms each, measured with pwsh 7.6.5 **on macOS**
  — Windows PowerShell 5.1, which is what a stock box actually resolves, is
  unmeasured and typically slower. A turn is one request plus one more per tool
  call, so that cost was paid over and over, in a synchronous call inside an
  async callback, with the TUI unable to repaint. The resolved value is now kept
  on the registry that resolved it; a repeat is a dict lookup.
  **What you give up:** a credential your helper mints is read once and reused
  until the registry reloads, so one rotated underneath a running session keeps
  going out until then. Any turn that ENDS IN AN ERROR drops it — in the TUI and
  in `-p` alike — so a rejected credential costs one bad turn rather than a
  session, and in the TUI `/reload`, `/login` and a restart drop it too. A
  headless run has none of those three, so a helper minting a short-lived token
  wants a lifetime longer than the run. Nothing is kept for a command that fails
  or prints nothing, so a helper that starts working is picked up on the next
  request; an `apiKey` naming an environment variable is still read every time,
  it was never the cost. See
  [#240](https://github.com/handochan/aelix-ai/issues/240) and ADR-0140.
- **Pre-release tags now publish to PyPI.** The `publish` job used to skip any
  tag with a hyphen, so the four PyPI names carried nothing but a `0.0.0a0`
  reservation placeholder — and because pip and uv take the newest pre-release
  when *every* candidate is one, `uv tool install aelix@latest` installed that
  placeholder, found no entry points, and **removed the working aelix** it was
  asked to upgrade. From `v0.1.0-beta.2` the tag publishes its PEP 440
  pre-version (`0.1.0b2`); a plain `pip install aelix` stops seeing it the
  moment a stable version exists, so `0.1.0` is protected by the version
  itself rather than by a job gate (ADR-0240). The version assert that runs
  before the build now also reads `[project.optional-dependencies]` — the
  root's `aelix-coding-agent[tui]==X` pin was outside its loop, so a bump that
  missed it would have shipped a `pip install 'aelix[tui]'` demanding a
  version not on the index (mutating that pin to `0.1.0b9` now fails the
  assert; the unmodified workspace passes). **What you give up:** a
  pre-version is permanent on PyPI and a half-failed eight-artifact upload is
  a half-release; the remedy for either is the next beta number, never a
  retry of the same one.
- **`install.sh` / `install.ps1` run `uv tool update-shell` themselves when
  `aelix` is not on PATH after the install**, instead of printing the command
  and hoping. It appends uv's tool bin to the shell rc (idempotent) and the
  installer then says to open a new terminal; the current shell's PATH is
  still not changed, and a failure of `update-shell` falls back to the old
  by-hand hint.

- **A command that backgrounds a server now comes back when the command does.**
  `npm run dev &`, `nohup … &`, anything that exits 0 while a helper keeps the
  pipe: the bash tool used to read that pipe until the last holder closed it, so
  the tool call stayed open for the helper's whole life, with **no ceiling at
  all** — measured 4.05 s for a 4 s helper, 13.98 s for a call that had asked
  for 10 s, and 4.06 s for one that had asked for 1 s and was told it had
  succeeded within its deadline. Typing `!npm run dev &` into the TUI was the
  same freeze with nothing to bound it, since `!` commands carry no timeout. It
  now returns once the output has been quiet for 0.1 s after the command exited
  — the rule Aelix's contained runner already uses, the rule this same tool
  already used after a kill, and the rule Pi uses — under a 2-second ceiling
  for a helper that never falls quiet, and, where you asked for a deadline, no
  more than one 0.1 s grace past it: a root that exits just inside its own
  deadline still keeps its own tail (measured on darwin, a root that exits
  0.985 s into a 1-second call with a helper still holding the pipe: back at
  1.088 s, `exit_code=0`).
  **What you give up:** output the helper writes after that point is not
  captured and the model does not see it — and because a backgrounded program's
  stdout is a pipe, it is block-buffered and usually flushes only when it exits,
  so in practice you see **none** of a backgrounded server's output, not just
  its tail (redirect it — `nohup … > dev.log 2>&1 &` — and read the file, or run
  it unbuffered). While that helper is alive the finished call also keeps one
  background reader and one pipe open for it; they go away when the helper does.
  That is the trade Pi makes too. The helper itself is untouched — it keeps
  running, as it did before. See
  [#232](https://github.com/handochan/aelix-ai/issues/232) and ADR-0238.

- **Seven `sort`/`date`/`hostname` spellings stop being auto-approved, and one
  read starts.** AUTO mode decided whether a command was read-only by looking at
  the *shape* of its arguments — a `-` in front meant "flag", a `/` in front
  meant "writes". Both premises are false on POSIX, and the measurement that
  ended them was taken on a developer machine, not a Windows one:
  `sort -o out.txt in.txt`, `sort -oout.txt in.txt`,
  `sort --output=out.txt in.txt`, `sort --output out.txt in.txt`,
  `date --set=2030-01-01` and `hostname -b` all ran without asking you, and each
  writes a file or sets the system clock. So did
  `sort --compress-program=/tmp/x`, which executes `/tmp/x` on every temporary
  file. All of them prompt now. `sort --files0-from=` and `sort --random-source=`
  prompt too, for the reason this gate already refuses `findstr /f:`: one
  argument becomes an unbounded set of reads.

  Going the other way, `sort /etc/hosts` is auto-approved again under a shell
  that resolved to `bash`. It is a plain read, and it was refused only because
  `/etc/hosts` looks like a `cmd` switch to a rule that could not tell which
  shell it was reading for. Under `fish`, or when the shell cannot be resolved
  at all, it still prompts — the same "assume nothing" answer, now stated as a
  default instead of guessed at. See ADR-0237 and
  [#204](https://github.com/handochan/aelix-ai/issues/204).

- **Your own turns are a thicker band.** The echo bar that marks a human turn
  now carries one painted row above and below the text, so the turn reads as an
  object with a top and a bottom edge rather than as a single coloured line. The
  blank lines that fence it off from the renderer above and below are unchanged
  — the new rows go *inside* the bar's own ground, not outside it.

  The cost is vertical: a turn is five rows instead of three, a fifth of an
  80x24 screen. That is the trade, and it is why this is a deliberate change
  rather than a tidy-up.

- **`yolo` no longer asks before delegating — it tells you.** Choosing `yolo`
  means "run mutating tools without a prompt", and a delegation was the one
  thing it still prompted for: on every `agent` call, a dialog whose only two
  options were "Run with the inherited posture (yolo)" and "Cancel". That is a
  confirmation with no real answer, which is the shape this project already
  removed everywhere else because it teaches you to dismiss the prompts that do
  matter. It now starts the child immediately and writes one line to the status
  line instead — the profile, the posture it runs at, the file it came from, and
  how many tasks it was given — before the child does anything, for as long as
  it runs, and cleared when it finishes. The finished tool card already names
  the posture in its `[agent … · yolo · …]` footer, so that is the part that
  stays in your transcript.

  `auto-accept-edits` and `auto` still ask. The `0.1.0-beta.1` section's own
  entry is corrected in place rather than superseded — that section has not
  shipped, and correcting an unreleased line rather than recording a removal is
  the convention `92b3f35` set for exactly this case.

  What does not change: the child is still clamped to at most your own posture,
  the guardrail still hard-blocks catastrophic patterns inside it, the
  per-prompt and per-session delegation caps still apply, the status line still
  shows it running, and a *project-local* profile still cannot widen itself.
  What you lose is the chance to say "Cancel" to one specific spawn before it
  starts; Ctrl+C and shift+tab are still live. See ADR-0231 and
  [#196](https://github.com/handochan/aelix-ai/issues/196).

- **The `@` menu uses the `fd` Aelix downloaded, and stops pretending both
  enumerators agree.** `@` completion enumerates the tree with `fd` when it can
  find one and with a plain `os.walk` when it cannot, and the code said the two
  "produce the same set of matchable paths on every machine". They never did.
  `fd` hides what git ignores and the walk does not, so what the menu offered
  depended on whether you had `fd`. Worse, it looked only on `PATH` — never at
  `~/.aelix/agent/bin/fd`, the copy Aelix downloads the first time you use
  `find` — so the machine this was measured on had `fd` and used the walk
  anyway; because that checkout keeps nine agent worktree copies of the repo,
  the menu was matching 12618 paths instead of 1482, spending three of the eight
  rows for `@completionpy` on stale copies and never offering the file actually
  named. It now looks there **first**, the same order `find` and `grep` use, so
  the two run the same `fd` — which also means that on a machine
  with no `fd` the menu can narrow part-way through a session, once your first
  `find` has fetched one. On a clean clone of this repository both arms offer the
  same list: the difference is as large as whatever git ignores that the shared
  exclude list does not already name.

  Three smaller disagreements went with it. The shared exclude list now really
  applies to both arms — without `fd` the menu had been offering the `.git`
  pointer file in every worktree, and any file named `build`/`dist`/`node_modules`;
  the cost of that consistency is that a root-level `build` *script* stops being
  fuzzy-matched on the walk arm too, matching what `fd` already did — the plain
  `@` listing still offers it, on either arm. `fd` was asked for files and
  directories only, so it dropped every symlink the walk listed — fixed, and the
  two sets now match exactly on a symlink tree. And one
  disagreement is bigger than it looks and is documented rather than fixed: both
  enumerators stop after 20 000 paths, and the files git ignores count toward that
  limit on the walk — and, since #238, on the `fd` arm whenever **Gitignore in @
  menu** is off — so in a repo with a large ignored build tree either arm can run
  out of budget inside it. On the walk that means never reaching your real source
  directories at all (measured: an ignored 22 000-file `target/` next to twelve
  real source files gave the walk two menu rows where `fd` — with the toggle on,
  and so never entering `target/` — gave twelve). On the off `fd` arm it means the
  kept set stops being stable, and where the ignored files are spread over many
  directories rather than one tree it can drop real directories too. An
  undecodable filename also still reaches `fd`'s list as `�`; what the walk
  arm does with it is untested (no filesystem here can hold such a name). Nothing
  you type is ever passed to the subprocess, and `fd` is still never required.
  See ADR-0193 and [#231](https://github.com/handochan/aelix-ai/issues/231).

- **A `!command` in `models.json` or `auth.json` that tries to prompt now fails
  at once, with a reason, instead of stalling for ten seconds without one.** A
  `!command` runs in a process group of its own, which is never the terminal's
  foreground group, so the kernel STOPS it the moment it reads the terminal
  (`SIGTTIN`) or turns echo off (`SIGTTOU`) — unless it blocks or ignores that
  signal, which POSIX permits. Aelix now watches for exactly those two stops
  while it waits, ends the tree when one arrives, and says what happened:
  `The command stopped reading the terminal (SIGTTIN): …`. Measured under a real
  pty on macOS **and on Linux**, the resolver detects the stop and kills in
  0.052–0.059 s; what you wait for is that plus Aelix's own startup. Before this,
  the same helper burned the full ten-second timeout and the message said only
  `Failed to resolve API key for provider "x" from shell command: …`, with
  nothing about a terminal in it.

  Who benefits: helpers that read the terminal **themselves** — `ssh` or
  `ssh-add` with no askpass, `sudo`, a git credential helper that does
  `read </dev/tty` or `stty -echo`, and `gpg --pinentry-mode loopback`
  (measured 0.357–0.359 s).

  Two things this does not catch, said here rather than found later. A
  passphrase prompt mediated by `gpg-agent` — the normal `gpg` and `pass`
  architecture — is invisible to it, because the agent is a daemon in its own
  session and it is the agent that forks `pinentry`, where no job-control check
  applies; measured with gnupg 2.5.22, `!gpg -d` and `!pass show` still take the
  full ten seconds with no named cause. And "the helper stopped before printing
  anything" describes the shell helpers that were measured: a background process
  can still *write* to the terminal, and `sudo` and `openssl` print their prompt
  before failing. An askpass program or a GUI prompt that nobody answers still
  costs the whole timeout too — it never reads the terminal, so it never stops.

  The process group itself does not change: `setsid` would be worse, not better.
  Measured, a `setsid` helper that opens the terminal by path faces no
  job-control check at all and took the line the user had typed at Aelix's own
  prompt — silence in place of a visible stop. On Windows there is no background
  process group and no stop to detect: a helper that reads the console directly
  can still prompt there and still burn the whole timeout unanswered, and nobody
  has watched that happen. See ADR-0238 and
  [#226](https://github.com/handochan/aelix-ai/issues/226).

### Added

- **102 models the catalog was missing since 2026-08-19**, refreshed from
  models.dev with `scripts/refresh_catalog.py` (1427 → 1529 rows across the
  same 35 providers; nothing removed, nothing already shipped changed —
  measured by diffing the two JSONs row by row). Selectable now on their
  direct providers: `claude-fable-5-1` (anthropic), `gpt-6-astra` (openai),
  `gemini-3.8-flash` (google), and on github-copilot `claude-fable-5.1` +
  `gemini-3.8-flash` under the Copilot conventions the pin tests enforce
  (200K cap on Claude, zero per-token cost). 399 upstream rows were refused
  by the script's transport rule, as before. **What a refresh cannot do:**
  models.dev carries no `thinkingLevelMap`, so every added row arrived
  without one — and a reasoning model without a map has no `xhigh`.
  `claude-fable-5-1` would have clamped `xhigh` to `high` while
  `claude-fable-5` beside it kept `xhigh`. Nine flagship rows got their
  predecessor's map copied by hand (fable-5-1 ← fable-5, gpt-6-astra ←
  gpt-5.5, gemini-3.8-flash ← gemini-3.5-flash, on each provider where the
  predecessor had one) and are pinned equal to it in
  `tests/test_catalog_corrections_are_pinned.py`; the 12 rows whose
  predecessor has no map either (bedrock, the aggregators) were left as
  upstream gives them. The refresh pipeline itself (#172) is still not built —
  this is the manual path it will replace.
- **`/settings` can put the git-ignored files back in the `@` menu.** Since the `@`
  menu started using the `fd` Aelix downloads, it stops offering what git ignores —
  which is what most people want and is wrong for anyone whose build output,
  vendored tree or worktree copies are the files they keep typing `@` at. The new
  **Gitignore in @ menu** row switches it off. Off, `fd` is asked for `--no-ignore`,
  which lifts `.gitignore` (root and nested), `.git/info/exclude`, `.ignore`,
  `.fdignore`, your global ignore file, and the same files in directories *above*
  the one you are in; the shared exclude list — `.git`, `node_modules`, `.venv`,
  `__pycache__`, `dist`, `build` — still applies, and so does the 20 000-path limit,
  which the wider list now spends on ignored files too, so a large ignored population
  can push the menu past that limit — and past it, which paths you get is decided by
  `fd`'s parallel walk: not stable between runs, and in a checkout with many ignored
  directories able to drop real ones. That is why it defaults to **on**. It applies
  immediately: the next `@` you type uses the new setting, no restart. With no `fd`
  — offline mode, Termux, or simply a session where the model has never run `find`
  — the menu already offers everything, so the row changes
  nothing until an `fd` exists; when one appears mid-session the setting you chose
  is honoured at the next `@`. Measured on the checkout this was built on: on, 1 498
  candidates; off, 12 630 — exactly what the no-`fd` fallback offers there. See
  ADR-0193 and [#238](https://github.com/handochan/aelix-ai/issues/238).

- **AUTO mode can read PowerShell and `cmd`, so it stops prompting for every
  line on Windows.** Until now the gate parsed every command with a *bash*
  grammar and then, on any shell that grammar does not describe, downgraded its
  own verdict to a prompt. That is why nothing was ever mis-run there — and also
  why AUTO on Windows was indistinguishable from not shipping it. `pwsh`,
  `powershell` and `cmd.exe` now get a classifier that reads their own syntax:
  `Get-ChildItem`, `dir`, `type a.txt`, `echo hello` and `date /t` run without a
  prompt, while `Remove-Item -Recurse -Force C:\`, `del /s /q C:\Windows`,
  `date 01-01-2030`, `iex`, `Set-ExecutionPolicy Bypass` and a redirect into
  `C:\Windows` are blocked outright rather than merely asked about.

  Reading is not the same claim as harmless to read: `type`, `Get-Content`,
  `Select-String` and `findstr` still prompt when the target is a credential
  store — `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube`, `.azure`, gcloud,
  Terraform, `gh`, `.git-credentials`, `.env`/`.env.local`, a private key — or a
  UNC path, where the read itself is an outbound SMB connection to whatever host
  the command names.

  The bash classifier's DENY is kept underneath as a floor, so `rm -rf /`,
  `find . -delete` and `curl … | sh` still block under every shell — including
  the ones this adds. The ALLOW lists are deliberately incomplete: an unlisted
  name, an unread argument or an unparsable line costs a prompt, which is the
  direction that is safe to be wrong in. Windows remains EXPERIMENTAL — this is
  covered by tests, and nobody has yet run it on a real Windows box. See
  ADR-0237 and [#204](https://github.com/handochan/aelix-ai/issues/204).

- **422 more models, including the ones released this month.** The catalog had
  not been refreshed since it was ported: of the models upstream lists with a
  2026-04 release date it carried 63%, and of the 2026-08 ones, 5%. It now
  ships 1427 models across the same 35 providers — `grok-4.6`, `qwen3.8`,
  `deepseek-v4-flash-0731`, `deepseek-v4-pro-0813`, `glm-5.3`, `kimi-k3` and
  the rest, each on the providers that actually serve it.

  Nothing that was already in the catalog changed. The refresh
  (`scripts/refresh_catalog.py`) can only append — the values a maintainer
  corrected by hand are not something it is careful about, they are outside
  what it can write.

  401 upstream models were deliberately left out. 325 of them cannot call a
  tool, and this is a coding agent: a model that cannot call a tool cannot edit
  a file, and offering it would sell you a session that fails on its first
  action. The other 76 have no transport we could establish without guessing,
  and a model that appears in `/model` and then cannot reach its provider is
  worse than one that is absent. See ADR-0232.

- **A stale `uv.lock` now fails the build instead of a stranger's install.**
  A dependency added to a `pyproject.toml` without re-running `uv lock` used to
  pass every test — the suite imports from a dev environment where the package
  was already present, and nothing in the repository read the lock at all. The
  cost landed on whoever built from a clean checkout, as a missing module at
  import time. The gate compares the lock against all five manifests in both
  directions and names `uv lock` as the fix. See ADR-0233.

- **Aelix tells you when a newer release exists.** At most once a day, an
  interactive launch reads a static file on this project's own GitHub Pages
  site and, if there is something newer, prints one line naming the version and
  **the upgrade command for how you actually installed it** — re-running
  `install.sh`, `uv tool upgrade`, or `pipx upgrade`, whichever applies. A git
  checkout is detected and left alone.

  There is no universal upgrade command, and the wrong one is destructive:
  `uv tool install aelix@latest` — uv's own suggested remedy — resolves the
  PyPI name reservation, finds no entry points, and **removes the tool**, so a
  user who follows it loses their install. That is why the command is detected
  rather than printed from a constant.

  The request carries no version, no operating system, and no identifier: the
  server learns an IP address and nothing else. It creates no telemetry sink.
  Turn it off in `/settings` → *Check for updates*, or skip it with `--offline`
  / `PI_OFFLINE=1`. Every failure — offline, DNS, timeout, a malformed
  response — is silent, because a startup complaint about a failed *check* is
  worse than no check. Nothing is downloaded or executed; installing the update
  is a command you run yourself.

- **Four current flagship models are selectable** — `claude-opus-5` on both
  `anthropic` and `github-copilot`, and `gemini-3.6-flash` / `gemini-3.7-flash`
  on `google`. Added by hand from the canonical source, following the
  conventions the catalog already encodes: the Copilot row keeps the documented
  200K seat cap and zero cost (a Copilot seat is a subscription, not metered),
  while the direct Anthropic row keeps its full 1M context. A refresh pipeline
  is still open (#172).

- **A bundled `general-purpose` agent profile.** Alongside the read-only
  `explorer`, a default install now ships a full-toolset worker that can read,
  edit, and run commands to take on a delegated task whole — so basic
  multi-agent delegation works out of the box for real work, not only for
  read-only investigation. It is a `leaf` profile (it does not delegate further)
  and inherits your approval policy (its edits and commands go through the same
  consent you are under). Delegation stays off by default (`--agents` /
  `features.agents`); user and project profiles still shadow it by name.

- **An installed extension's `aelix-plugin.toml` is now read** (#91, ADR-0204).
  A package that declares an `aelix.extensions` entry point — what
  `aelix extension install <pkg>` gives you, and how the marketplace ships
  packs — previously had its manifest ignored entirely, so every
  `contributes.*` family it declared (tools, commands, themes, TUI widgets,
  MCP servers, hooks) was silently inert. The manifest is now resolved from
  the distribution's installed metadata **without importing the package**, so
  an installed pack's contributions reach the runtime and its capability
  declarations are enforced before any of its code runs.
- **Optional `aelix.manifests` entry-point group** (#91). Declare
  `<same-name-as-your-aelix.extensions-entry> = "<dotted.package>"` to point
  the host at the directory holding your `aelix-plugin.toml`. Needed only if
  the manifest does not sit in the entry module's own package, or if your pack
  is a single module and so has no package directory. Purely optional: a pack
  that omits it behaves exactly as it does today.
- **`aelix extension verify`** (#91, ADR-0207) — an import-free command that
  reports, per installed `aelix.extensions` endpoint, whether its manifest will
  bind, and exits 0 only when every reported endpoint is `BOUND` (non-zero for
  `ABSENT` / `MALFORMED` / `MISPLACED` / `FENCED` / `UNPROVEN` / `UNTRUSTED` /
  API-incompatible). Built for a catalog-submission CI. It never imports the
  pack. The `ABSENT` report names the usual cause — a **setuptools default build
  silently drops `aelix-plugin.toml` and `themes/*.toml` from the wheel** — and
  the fix. `aelix extension list` now annotates the same verdict, so
  "installed, no manifest, declarations inert" is visible instead of silent.
- **A buildable starter extension** at
  `packages/aelix-coding-agent/src/aelix_coding_agent/examples/starter/` (#91,
  ADR-0207) — a hatchling package whose wheel actually ships its manifest and
  theme — plus a new "Packaging your extension" section in the authoring guide
  naming both build backends and the setuptools `package-data` requirement.
- **Catalog policy** (#91, ADR-0207): a pack listed in the official catalog must
  yield a **bound** manifest (`aelix extension verify` exits 0) — it need not
  declare any contribution, but a manifest-less entry-point pack is not
  catalog-eligible. An arbitrary `pip install <pkg>` pack keeps the manifest
  fully optional. `BOUND` is an auditability floor, not a safety verdict.
- **`--trust-extension-path` is documented** (#91). The flag shipped with zero
  doc coverage, which matters because it is the escape hatch for the one
  workflow every extension author uses: `pip install -e` loads a pack
  **without** its manifest, so declarative contributions silently vanish while
  imperative registration keeps working. The authoring guide now explains the
  downgrade, the flag (it takes the PEP 503 *distribution* name, is repeatable,
  and persists nothing), and the fact that a newly installed pack's
  `contributes.mcp_servers` needs a process restart — the manifest scan runs
  once at startup, before the first harness build.
- **"Upgrading / uninstalling" is documented** in the README and the
  getting-started guide. Neither word had appeared anywhere across README,
  README.ko, getting-started, `install.sh` or `RELEASING.md`.
- `aelix --help` now lists `extension verify`. It shipped in
  `aelix extension --help` but not in the top-level `Subcommands:` block, so
  the one command that explains why a manifest did not bind was
  undiscoverable from the main help.
- **`settings.json` accepts a `thinkingBudgets.xhigh` key** alongside the other
  four, matching the `xhigh` budget tier added below. Nothing writes it for
  you, on a fresh install or an existing one, and a file that has only `high`
  still reads and rewrites with only `high`. Like the other four it is **schema
  only today**: nothing in Aelix reads `thinkingBudgets` yet. See
  [#250](https://github.com/handochan/aelix-ai/issues/250).

### Changed

- **Three behaviour changes for packs installed via `aelix.extensions`** (#91).
  All three follow from the manifest being read where it previously was not,
  and each reports what to do:
  - A pack declaring `[[contributes.hooks]]` without
    `capabilities.shell_exec = true` is now **refused**, with none of its code
    executed. Add the capability if the pack genuinely needs to run
    subprocesses.
  - A pack whose only `[activation]` trigger is `on_command` is now
    **deferred**: its `setup()` runs on first use of one of those commands
    instead of at startup. Set `on_startup_finished = true` to keep the old
    behaviour. A warning naming the plugin and the escape hatch is logged when
    this happens.
  - A pack whose `[plugin.api] min_level` exceeds the host's API level is now
    **refused** instead of loading and misbehaving later. Upgrade aelix, or
    install a build of the plugin for this API level.
- A pack that is refused at load time no longer has its declared MCP servers
  started (#91). Previously the load-time refusal and the MCP gate keyed on
  different capability flags, so a denied plugin's `[[contributes.mcp_servers]]`
  were still spawned or dialled at every startup.
- An extension whose `aelix-plugin.toml` fails to parse cannot be installed
  via an entry point and silently do nothing: the pack loads **without** its
  manifest and reports an error naming the absolute path of the file. If the
  distribution ships a manifest the host could not attribute to the entry
  module, the error names that file too.
- Development installs (`pip install -e`) cannot be proved from installed
  metadata, so a pack installed that way loads without its manifest and says
  so on every start. Install the pack normally to exercise its manifest.
- **`install.sh` pins the version it installs** to the one named by the
  checksum-verified `SHA256SUMS` manifest. `--find-links` only *adds*
  candidates and the PyPI index stays enabled, so requesting the bare name
  `aelix` let an index release outrank the local wheels — the checksum gate
  could verify artifacts the next command discarded. It also names
  `GITHUB_TOKEN` and `AELIX_VERSION` when the anonymous GitHub API call fails,
  which on a shared NAT or CI address is usually a 403 rate-limit rather than a
  missing repository.
- **The release tag gate rejects dot-form pre-releases.** `v0.1.0-rc.1` is
  accepted; `v0.1.0.rc1` is refused. The whole pipeline decides "pre-release?"
  by testing the tag for a hyphen, so the dot form would have been treated as
  GA — marked a full GitHub release and carried into an irreversible PyPI
  upload. The workflow now also asserts, before building, that the tag
  normalizes to `pyproject.toml`'s version under PEP 440, and that the SBOM
  glob matches exactly one file.
- **Security and `--offline` claims now match the code.** The README, the
  Korean README and the website described extensions as *being verified* with
  Ed25519 provenance; in fact no first-party keys are provisioned and an
  unsigned pack is accepted unless you install with `--require-signature`.
  `--offline` was called "air-gap mode": it skips the `rg`/`fd` download, the
  extension-catalog fetch and index-less pypi installs, and does **not** affect
  provider or model calls. The `rg`/`fd` auto-download is now disclosed
  explicitly in the README and `SECURITY.md`.
- **Provider documentation is labelled.** Copilot Enterprise is marked
  unverified (live testing covered a paid individual seat and a Business seat
  only). The providers guide gained an adapter-coverage table: the bundled
  catalog spans nine wire protocols and this build ships six, so
  `amazon-bedrock`, `azure-openai-responses` and `mistral` cannot run — they
  are hidden from `--list-models` and `/model` rather than failing at turn one.
  `mistral` had been listed in the guide's primary environment-variable table
  and `azure-openai-responses` among "other supported providers".

### Removed

- **The `[images]` extra and `tui/images.py`.** The extra installed
  `rich-pixels` and the README offered `AELIX_EXTRAS=tui,images` for "inline
  terminal image rendering", but no production code path ever reached the
  renderer: its only importers were two test files. Installing it bought a
  dependency and zero behaviour. Inline images are not a shipped feature; see
  ADR-0223 for what wiring one would take, including the `term-image` /
  `Pillow>=11` conflict that leaves only the Unicode tier reachable.

- `--verbose`, `--no-themes` and `--no-prompt-templates` (and the `-np`
  spelling). All were parsed into `Args` fields that nothing outside
  `cli/args.py` ever read, while `--help` advertised them as working features.
  Passing one is now a hard argument error rather than a silent no-op: an
  unrecognised `--name` otherwise falls into the unknown-extension-flag branch,
  which swallows the following token as the flag's value, so
  `aelix --verbose "my prompt"` would have run with no prompt at all and no
  error. The positive forms `--theme` and `--prompt-template` are unaffected,
  as is `--no-skills`.

- **`aelix_coding_agent.tools._process_tree`.** It was a re-export shim, left
  behind when the containment primitive moved to `aelix_ai.utils._process_tree`
  so that the `aelix-ai` sites could share it (#202). Its last three importers
  — the `bash` tool, the `rg`/`fd` helper and the win32 process-tree test
  (`tests/tools/test_process_tree_win32.py`) — name the primitive directly now
  (#222); the remaining references were prose (`reaper.py`, ADR-0238,
  `SLICE-STATUS.md`) and moved with it. The path is private and undocumented,
  so no supported surface changes; this line exists because it was still
  importable, and an out-of-tree caller that reached for it deserves a written
  signal rather than an `ImportError` to bisect. `kill_process_tree` itself is
  unchanged and is still exported from `aelix_ai.utils._process_tree`.

- **`shell_basename` from `aelix_coding_agent.tools.bash`.** The Windows shell
  chain moved down to `aelix_ai.utils._shell` so a `models.json` / `auth.json`
  `!command` and the bash tool resolve through one primitive (#227), and
  `shell_basename` went with it — along with `_command_flag_for`,
  `_POWERSHELL_NAMES`, `_CMD_NAMES`, `_VERSION_SUFFIX_RE` and the three
  command-flag constants, all of which were private. Its three in-tree callers
  (`dialect_for_shell`, `is_classifiable_shell`, and the PowerShell classifier's
  name normaliser) import the new module directly. It was never in that module's
  `__all__`, so no supported surface changes; this line exists because it was
  still importable under a non-underscore name, and an out-of-tree caller that
  reached for it deserves a written signal rather than an `ImportError` to
  bisect. There is deliberately no re-export shim — the only lint-clean one
  would have to add the names to `__all__`, declaring as public a surface that
  never was; ADR-0238's #227 amendment records the reasoning. `ShellConfig` and
  `command_flag_for` still answer from the old path, but only because `bash.py`
  now imports them for its own use; import them from `aelix_ai.utils._shell`.

### Fixed

- **Thinking works on Claude Opus 5, Opus 4.8, Sonnet 5 and both Fable rows —
  and `claude-fable-5` / `claude-fable-5-1` can be used at all.** Ask any of
  them to think and the request came back `400 invalid_request_error`:
  *"`thinking.type.enabled` is not supported for this model. Use
  `thinking.type.adaptive` and `output_config.effort` to control thinking
  behavior."* Measured against `api.anthropic.com` on 2026-09-09 at `high` and
  at `xhigh` — and since what is rejected is the `thinking.type` value, which
  every budget level sends identically, thinking was unusable on those rows at
  **every** level. The two `fable` rows reject `thinking.type.disabled` too
  (`req_011CerzNQTwZdGcBeTt9o3Ea`), so they answered nothing at all, thinking
  on or off — including `claude-fable-5-1`, a row this release's own catalog
  refresh (#172) added. The defect is older than this release: it reproduces on
  `0985fcf`, where the adaptive-vs-budget split was a literal id whitelist of
  `opus-4-6` / `opus-4-7` / `sonnet-4-6`.

  The split now asks the model row. `compat.forceAdaptiveThinking` — a field
  the catalog already ships, on 12 rows, and that nothing read — decides, in
  both directions, so a catalog refresh can move a row with no code change. A
  family fallback (`claude-(opus|sonnet|fable)-(4.6|4.7|4.8|5)`) covers the
  mirrors upstream has not flagged: without it `github-copilot`,
  `vercel-ai-gateway` and `opencode` would keep sending the rejected request
  for the same models behind a proxy — 25 of the 37 adaptive rows reach the
  branch that way, `github-copilot/claude-opus-4.7` among them. **What was
  measured is six first-party `anthropic` ids** — the five that changed shape
  plus the `claude-opus-4-7` control; the other 17 rows that changed are
  mirrors, they need credentials this repo does not have, and they were equally
  unverified while they were building a request their model rejects.

  **Thinking `off` now means off here.** On any row that accepts it that is
  still `thinking: {"type": "disabled"}` — measured to work on `claude-opus-5`,
  `claude-opus-4-8` and `claude-sonnet-5`. On a row that cannot be turned off
  the honest answer is the least thinking it offers: the `fable` rows get
  `thinking: {"type": "adaptive"}` with `output_config: {"effort": "low"}` and
  no `display`, so the reasoning you asked not to have stays out of the
  transcript. A literal `SimpleStreamOptions(reasoning="off")` is answered the
  same way instead of buying `medium`'s token budget, which is what it did
  before; `--thinking off` and `/thinking off` were never affected, because the
  harness turns them into "no level" before any adapter runs.

  **What you give up:** on those rows `xhigh` is now an *effort* and not a
  token budget, so a `maxTokens` override in `models.json` no longer bounds how
  much they think — the model decides, which is what `adaptive` means. The two
  rows that genuinely cannot be turned off (`claude-fable-5`,
  `claude-fable-5-1` — both answer *"thinking.type.disabled" is not supported
  for this model*) send the lowest adaptive effort for "off" instead, which is
  the least thinking those rows offer. `claude-sonnet-5` is NOT one of them:
  upstream declared `"off": null` for it too, but the endpoint accepts
  `disabled` there (measured), so the catalog row was corrected and "off" on
  that model still means no thinking and no reasoning bill. See
  [#258](https://github.com/handochan/aelix-ai/issues/258) and ADR-0135.
- **The context meter moves during a turn, and after `/model`.** The footer's
  `◔ 42% · 84K/200K` sat on the previous turn's number for a whole
  ten-minute multi-tool turn, and `/model` changed the denominator without
  recomputing anything. The refresh already ran once per provider round-trip —
  but each one estimated over a message list the harness then extended only
  when the turn ended, so they all painted the same pre-turn figure,
  which on the first turn of a fresh session is literally `◔ 0%`. The
  mid-turn number now comes from the assistant message the provider just
  finished — its own reported usage, the same term the turn-end estimate
  anchors on, so the meter no longer jumps at the boundary — and every model
  change refreshes it through the harness's `model_select` hook, which covers
  `/model`, the picker, the post-`/login` pick and an extension's `set_model`
  alike. The meter's own per-round-trip stats read is now **skipped**
  while a live number is held, because it is measurably worse than what is
  already on screen: that removes work rather than adding it. It halves the
  per-round-trip reads rather than eliminating them — the `/stats` history row
  on the same event still takes one (the in-memory half of a read measured
  0.035 ms at 200 messages and 0.349 ms at 2000, before the session-branch disk
  read a persisted session adds on top), and the live paint costs **1.13 µs**.
  **What you give up:** the mid-turn figure counts the last round-trip only, so
  tool output produced *since* that response is not in it until the next one —
  a floor that steps, not a continuously rising bar; the optional
  input/output-token and cost segments (default-OFF) still update at turn end
  only, so mid-turn they sit one turn behind the context% beside them; and after
  a compaction the segment's deliberate blank window now ends at the first
  post-compaction assistant response instead of at the next turn end. See
  [#249](https://github.com/handochan/aelix-ai/issues/249), ADR-0116, ADR-0121
  §4.
- **A resumed session comes back at the thinking level you left it at.** Two
  things were wrong and either alone was enough. `/thinking high` outside a turn
  wrote **nothing** to the session file — the harness queued a
  `thinking_level_change` only while a turn was running, so a session whose level
  came from the picker held zero control entries and `build_context()` reported
  `off`. And when a session *did* carry the entry, neither place that builds a
  harness from a resumed session read it: a freshly built harness measured `off`
  against a session context saying `high`. So `--continue`, `--resume`,
  `--session`, `--fork` and the in-session `/resume` all started from scratch —
  and `/resume` additionally threw away the level set in that very process,
  because Aelix rebuilds the harness on a session swap (Pi does not, which is why
  Pi never needed this). The level is now written when it changes, restored at
  both seams, and clamped to the resumed model: `xhigh` on a `high`-max model
  comes back `high`, not `off`. An explicit `off` stays `off` —
  `defaultThinkingLevel` no longer overwrites it, because the TUI seed is now
  *told* a level was applied instead of guessing from the value. `--thinking`
  (and an agent profile's `thinking:`) still wins over the session at launch, and
  it is now written down too, so `aelix --thinking high` followed by `--continue`
  comes back at `high` instead of `off`; the session wins over
  `defaultThinkingLevel` (the ADR-0196 order). One place that order inverts: an
  in-session `/resume` takes the target session's own level over the launch flag,
  because you asked for that session.
  **What you give up:** the session file grows one control entry per level
  change, one the first time a session with no level of its own is opened while
  `defaultThinkingLevel` is set (after which that session out-ranks a later
  change to the global default), one the first time such a session is launched
  under `--thinking`, and one per `/new` or `/resume` into a session that has no
  level of its own. The model recorded in a session is still **not**
  restored — that is the follow-up. `/reload` is a third rebuild seam and is
  untouched here: it still drops the level. See
  [#198](https://github.com/handochan/aelix-ai/issues/198) and ADR-0239.
- **The `/settings` row for the update check could not be switched off, and the
  one for skill commands claimed a restart it never needed.** Selecting **Check
  for updates** printed `✖ Check for updates: 'check_for_updates'` and changed
  nothing: the row shipped as a toggle whose key was in neither of the two tables
  that dispatch a toggle, so the first keypress raised a `KeyError` the menu
  swallowed into a red line, and the only way to turn the check off was to
  hand-edit `settings.json` — which is not what either README said. It toggles
  now, and no key is needed in `settings.json` for the fix to reach you: a global
  pin is simply overwritten, so this is every install, not only fresh ones. A
  test now asserts that every boolean row's toggle actually **succeeds** — ten of
  the twelve were already driven, but the loop only checked the mirror payload,
  so a swallowed `KeyError` read as a pass. A boolean row also re-reads the value
  it wrote before printing it, so the one case it still cannot change — a project
  `.aelix/settings.json` carrying `checkForUpdates`, which wins over the global
  file this setting is written to — now says so instead of confirming a change
  that did not happen, and the global value it did write is flushed rather than
  left pending behind that message. **Thinking blocks** and **Compaction
  summary** under such a pin keep flipping for the session, as before, and now
  say that is all they do. Going the other way, **Skill commands** promised
  "takes effect after you restart aelix" while the gate is re-read on every line
  you type; it is now marked live and says so. **What you give up:** nothing at
  runtime — the `/skill:` gate covers the TUI surface, not the command list an
  RPC client is offered. See
  [#244](https://github.com/handochan/aelix-ai/issues/244) and ADR-0229.
- **Windows tool output is readable again, and the model is told which shell it
  is on.** Every child process this agent decodes itself — the bash tool, `!`
  commands, hooks, `rg`/`fd`, subagent stderr — was decoded as UTF-8 with
  replacement, so on a Korean Windows box, where PowerShell writes CP949,
  `위치 줄:1` arrived as `��ġ ��:1` — arithmetic, not a guess, and not even
  recognisable as corruption, because `c4 a1` is a *valid* UTF-8 sequence.
  Output is now decoded **run by run**: each stretch of non-ASCII bytes takes
  UTF-8 strict first, and only a run UTF-8 rejected is offered to the console
  output code page. So a UTF-8 run standing next to a legacy-code-page run in
  the same buffer decodes correctly on both sides — measured, `한글` beside a
  CP949 `오류` comes back as `한글 오류`, where flipping the whole buffer to
  CP949 would have returned `�븳湲� 오류` and destroyed the half that was
  already right. With **no** separator between them the two halves are one run,
  and there the promise is narrower than it sounds: the split saves the UTF-8
  half only when the code page rejects the run as a whole. `한글` glued to a
  CP949 `오류` still comes back `한글오류`, but `문자` glued to the same `오류`
  reads `臾몄옄오류` — CP949 accepts all ten bytes, so it takes them, and the
  half `U+FFFD` used to get right is now confidently wrong. Measured over 4000
  glued pairs per shape, that costs the UTF-8 half 13.3% of the time for one
  character on each side and 38.7% for two. It is left as it is on purpose:
  telling that buffer apart from `치위` — a real CP949 word whose first two
  bytes are also valid UTF-8, and the shape this issue was reported from —
  cannot be done from the bytes. Two
  details are what make the promise true rather than nearly true. CP932/936/949
  /950 use ASCII bytes as DBCS *trail* bytes (measured: 3288 of CP932's 9604
  lead/trail pairs), so a failed run is offered the ASCII that follows it as
  well — without that, Japanese `エラー` came back exactly as mojibake as
  before. And a code page that decodes all 256 single bytes (CP437/850/866 —
  every Western box) is offered nothing at all, because its accepting bytes is
  no evidence about them: not a whole run, and not the stretch inside a run
  that UTF-8 could not begin at. That second half is what the Windows CI leg
  taught us — `b"ok \xff\n"` came back as `ok \xa0`, because CP437 maps `0xFF`
  to a NO-BREAK SPACE, so the marker that says "these bytes were lost" was not
  wrong but *invisible*. The rule as it now stands means something simple and
  checkable: **on a Western Windows box this release changes nothing.** With no
  DBCS page in the chain the decoder is byte-for-byte the `errors="replace"`
  call it replaced — measured over 351 exhaustive windows and 20000 random
  buffers, against six single-byte chains and every combination of the cut-end
  claims: 488 424 decodes, none of which differs.
  And where the buffer's own END is a cut rather than something the child
  chose — a timed-out or aborted command, a stderr ring that scrolled, a child
  that died mid-line — the severed character stays a visible `U+FFFD` instead
  of being spelled by the code page: measured over 24 console lines cut at all
  297 offsets inside a character, 19 read as a confident wrong character on
  CP949 before that rule and none after. A buffer is only ever repaired at an
  end its reader really can cut, which is why a bash result claims its tail and
  not its head.
  A PowerShell that Aelix spawns itself is additionally asked for UTF-8
  (`[Console]::OutputEncoding`), but that preamble runs only *after* the shell
  has parsed your command — measured on pwsh 7.6.5, a parse error discards it
  unexecuted — so the decoder is what covers children that are not ours **and
  our own shell's parse errors, which is the failure this issue reported**.
  `cmd` is asked for nothing at all, and that is a correction made after the
  Windows CI leg ran: an earlier build of this release prepended
  `chcp 65001 >nul&` there, and on windows-latest (run 34272507388, py3.11 and
  py3.12) that prefix stopped an **unquoted space-containing executable path
  with no arguments** from running — `cmd` answered `'C:\…\a' is not
  recognized as an internal or external command`. `cmd /c` keeps the quotes
  `subprocess` puts around such a command only while the whole text between
  them is the name of an executable file, so any prefix loses them, and there
  is no spelling of a preamble that is not a prefix. The decoder covers those
  children instead. On macOS and Linux the decoded bytes are
  unchanged, provably: with no fallback codec the new path is the old call, and
  the test pins that through the platform default rather than by passing an
  empty chain. Separately, the bash tool now tells the model which shell
  actually resolved here, so it stops sending `a && b` into a Windows PowerShell
  parser; the sentence advises `;`, which is correct on 5.1, 6 and 7.
  **What you give up:** on a **CJK** Windows box a child writing genuinely
  binary bytes may decode as legacy-code-page text instead of `U+FFFD`, where
  those bytes happen to be a valid DBCS sequence (a buffer holding a NUL byte is
  exempt — that is a binary file, and it takes the old replacement path whole).
  On a **Western** box nothing decodes as legacy text, and that is a capability
  withheld rather than a regression: a German or French console app writing its
  OEM page reads as `U+FFFD`, exactly as it did under `0.1.0-beta.1`, whose
  `errors="replace"` marked the same characters — measured over 16 accented
  console lines, 16 of 16 marked now, 16 of 16 marked in beta.1, and the two
  decodes equal on all 16. What is given up is what an earlier cut of *this*
  release briefly did with those lines: offer them the OEM page, which read all
  16 correctly. It is withheld because the same 16 lines came back *confidently
  wrong* 16 times out of 16 when the child wrote the ANSI page instead
  (measured: cp1252 bytes read through cp850) — and on a Western box ANSI and
  OEM always differ (1252 against 850 or 437), where in the CJK locales this
  was reported from they are the same number. The single-byte answer is a coin flip the bytes cannot call, and it
  is the same guess that spelled a binary `0xFF` as an invisible character.
  Where a buffer's own end is a cut, the **head** claim cannot tell a severed
  UTF-8 tail from a whole legacy character whose two bytes both lie in
  `0x80-0xBF` — 31.4% of CP949-encodable Hangul, `가` among them — so the two
  readers that claim a cut head (subagent stderr, the RPC stderr window) lose
  such a character to `U+FFFD`, where this same release's *unclaimed* sites keep
  it. Not a loss against the previous release: both of those readers were
  `.decode("utf-8", errors="replace")` before this change and answered `U+FFFD
  U+FFFD` for CP949 `가` too (measured). Accepted because the
  same claim removes a confidently wrong head from 120 of 192 in-character head
  cuts on the same Korean corpus, and because only those two readers make it. A
  CJK run that happens to
  *open* with a valid UTF-8 pair is still read as CJK, which is right on the box
  this was reported from and wrong for a genuine one-character UTF-8 prefix; and
  the first command Aelix runs under PowerShell — the shell the Windows chain
  resolves first — switches that console to 65001 for the session
  (`SetConsoleOutputCP`, via `[Console]::OutputEncoding`); under `cmd` nothing
  does, so a `cmd` child's output stays on the console page and takes the
  decoder's route. **Against `0.1.0-beta.1` that is no change**, which is the
  same promise as above: beta.1 decoded those bytes `utf-8`/`errors="replace"`,
  so an OEM-page character read `U+FFFD` there too (measured: a cp850 `Grüße`
  comes back identically through both paths, as do 16 of 16 accented
  German/French console lines). The price the correction above books is
  therefore against an **intermediate build of this release** and not against
  anything published — while the `cmd` preamble existed those characters came
  back as UTF-8, and now they do not. Paid because one mojibake line is worth
  less than a command that does not run. MCP stdio servers are deliberately
  untouched: the `mcp` SDK decodes those, not this repo. `!command` credential
  resolution keeps its argv byte for byte — it gets the decoder and no preamble,
  because its stdout *is* the key. See
  [#239](https://github.com/handochan/aelix-ai/issues/239) and ADR-0238.
- **`xhigh` builds a bigger thinking budget than `high` — on the ten rows that
  can still receive one.** On models that think with a Claude-style token
  budget the two levels built the same request: measured on
  `anthropic/claude-opus-5`, both sent `thinking.budget_tokens: 16384` byte for
  byte while the optional 🧠 thinking-level statusline segment said `xhigh`.
  `xhigh` is now a budget tier of its own at **32768**, twice `high`.

  **What that changes on the wire, enumerated from the catalog this release
  ships: 11 rows.** Thirteen rows offer `xhigh` and take the budget path; on 11
  of them (output cap 128000, all `vercel-ai-gateway` rows serving OpenAI ids
  over the Anthropic Messages API) the request goes from `budget_tokens: 16384`
  to `32768`. The other two **do not change**: `openai/gpt-5.2-chat` and
  `openai/gpt-5.3-chat` cap output at 16384, where the rule that leaves 1024
  tokens for the visible answer shrinks either tier to 15360. Counted against
  the catalog AFTER the same release's refresh (#172) **and** after the same
  release's #258, which is what ships. Before #258 the count was 21 of 23,
  because ten Claude rows — five `anthropic` ids and five `github-copilot`
  mirrors — took the budget path too; they now think adaptively, where a
  budget is not what steers the model.

  **The ten Claude rows that left this tier were never receiving it.** The
  request Aelix built for them was sent verbatim to `api.anthropic.com` on
  2026-09-09, at `high` and at `xhigh`, and all eight first-party attempts
  returned `400 invalid_request_error`: *"`thinking.type.enabled` is not
  supported for this model. Use `thinking.type.adaptive` and
  `output_config.effort` to control thinking behavior."* — `claude-opus-5`
  (`req_011CerQpNc69m6CAsK93KroH`, `req_011CerQpLuQC5P5Xaw7MzyVQ`),
  `claude-fable-5` (`req_011CerQpRVUJivivpJ9SmDHp`,
  `req_011CerQpQ3uQqfCeUsKaPg9M`), `claude-opus-4-8`
  (`req_011CerQpUWYMoCu4L9t8WS7w`, `req_011CerQpSw3MHtbeDFKJYEpi`) and
  `claude-sonnet-5` (`req_011CerQpXRAezGeumCSuhkSk`,
  `req_011CerQpVws2QN9E2uMrD6yC`). What is rejected is the `thinking.type`
  value, which is the same on every budget-path level, so **thinking never
  worked on those rows at any level** — not just `xhigh`. The same 400 lands on
  0985fcf, so this tier neither introduced the failure nor is what repairs it:
  [#258](https://github.com/handochan/aelix-ai/issues/258), in this same
  release, moves them onto the adaptive request they accept — see its own entry
  below. `claude-opus-4-7`, which was already adaptive, answered normally at
  both levels in the same run (`req_011CerQpYrVRK4GK5pf5sJ8x`,
  `req_011CerQpdX2jsWYUfDcBa1x6`). The `github-copilot` mirrors are the same
  models behind a proxy and were **not** measured.

  So the tier's larger budget is what actually ships on the **eleven**
  `vercel-ai-gateway` `openai/*` rows served over the Anthropic Messages API.
  No request was made against that gateway; there, what is measured is the
  request Aelix builds. The adaptive rows were never affected. On a call that carries its own
  `max_tokens` the request's `max_tokens` rises with the budget — with a 32000-token base on `claude-opus-5`, 48384 before and
  **64768** now. What you pass there caps the *visible answer*, not the
  payload: the thinking budget is added on top and the sum clamped to the
  model's own cap, so `max_tokens=16384` at `xhigh` sends `max_tokens: 49152`
  with `budget_tokens: 32768` and still returns you at most 16384 tokens of
  answer. That is unchanged behaviour, now written down on the field itself; no
  in-tree caller supplies both a `max_tokens` and a thinking level today, so
  this is for embedders.
  Asking for `xhigh` on one of the **252 rows that do not offer it** —
  `aelix --thinking xhigh --model anthropic/claude-opus-4-1`, or an agent
  profile's `thinking:` — still sends `high`'s 16384: the Anthropic adapter now
  clamps the level against the model row the way the Google and OpenAI adapters
  already did.
  That clamp has one other **embedder-visible** effect, on a path no CLI flag
  reaches: a literal `SimpleStreamOptions(reasoning="off")` is clamped to
  `"minimal"` on the three catalog rows that declare `"off": null`
  (`anthropic/claude-fable-5`, `anthropic/claude-fable-5-1`,
  `anthropic/claude-sonnet-5`). On this release that no longer buys thinking:
  #258, below, answers the string `"off"` where it arrives, so those rows send
  their lowest adaptive effort and every other row sends
  `thinking: {"type": "disabled"}` — against `budget_tokens: 8192` on 0985fcf,
  where `resolve_anthropic_thinking` gated on `if not reasoning` and `"off"` is
  truthy. The harness collapses `off` to `None` long before any adapter sees
  it, so `--thinking off` and `/thinking off` were never affected either way;
  only a direct caller of the provider API can reach this. Both Google adapters
  still map `"off"` to `"high"`, which is worse, so the cross-adapter contract
  stays open as [#259](https://github.com/handochan/aelix-ai/issues/259).
  **What you give up:** a top tier that is slower and costs more than it did
  when it was `high` under another name. And if you override `maxTokens` or
  `contextWindow` in `models.json` so an *xhigh-offering* row's effective
  output cap lands between 16385 and 33792, `xhigh` leaves the answer exactly
  1024 tokens and no more. No shipped row that offers `xhigh` is in that range
  (their caps are 16384, 64000 and 128000). What can **no longer** happen is
  the inversion: a higher level never sends a smaller budget than a lower one
  at any cap. See ADR-0135 and
  [#250](https://github.com/handochan/aelix-ai/issues/250).

- **A very long prompt no longer eats the answer on a self-inconsistent
  catalog row.** On the 46 reasoning rows whose `maxTokens` is at least their
  `contextWindow` — the `fireworks` deepseek/glm ids among them — the output
  cap is computed from what the window has left, so it moves with your prompt.
  Land it just above a thinking tier's budget and the rule that reserves 1024
  tokens for the visible answer did not fire: in the request Aelix builds for
  `accounts/fireworks/models/deepseek-v3p1`, a 583217-character prompt at
  `--thinking high` left the answer **626** tokens. The budget is now capped by
  the room the model's output cap leaves, so the answer keeps its 1024 whatever
  the prompt. No `models.json` override needed to hit the old behaviour, which
  is why this is listed on its own. See
  [#250](https://github.com/handochan/aelix-ai/issues/250).

- **A tiny `maxTokens` override turns thinking off instead of building a
  request Anthropic rejects.** Override a Claude-style row to
  `"maxTokens": 1024` and Aelix sent `budget_tokens: 1024` alongside
  `max_tokens: 1024`; at 512 the budget was larger than the whole request.
  The API wants a thinking budget of at least 1024 that is strictly smaller
  than `max_tokens`, so both were 400s waiting to happen — reachable only
  through `models.json`, which checks that your number is positive and nothing
  else. Below **2048** there is no budget that is both valid and leaves the
  answer its 1024 tokens, so the request now goes out with thinking disabled
  and you get an answer. See
  [#250](https://github.com/handochan/aelix-ai/issues/250).

- **A `thinkingLevelMap` override on a Gemini 2.x model no longer crashes the
  stream.** `"thinkingLevelMap": {"xhigh": "xhigh"}` on `gemini-2.5-pro` in
  `~/.aelix/agent/models.json` raised an unhandled `KeyError: 'xhigh'` out of
  the stream factory on both the Generative AI and the Vertex adapter — and
  because it escaped synchronously it never became an error event you could
  read. An effort the budget table does not know now sends `thinkingBudget:
  -1`, the API's *dynamic* budget — thinking stays on and Gemini decides how
  much of it to do. In practice that effort is always `xhigh`: the level is
  already clamped against the model row, so the four table keys cover every
  other spelling. Answering it with the family's `high` row was the first
  revision and was reverted, because for Gemini 2.5 that row already *is* the
  API's ceiling (32768 pro, 24576 flash) — reporting a request Aelix cannot
  honour by spending the most expensive one the family can make. For the same
  ceiling reason Gemini gets **no separate `xhigh` tier**: there is no room
  above `high`. On the Gemini 3 / Gemma 4 `thinkingLevel` rows the same `xhigh`
  instead resolves to `HIGH`, the top of that scale, because `thinkingLevel`
  has no dynamic value to hand back — same rule, different alphabet. See
  [#250](https://github.com/handochan/aelix-ai/issues/250).
- **A program sitting in the folder Aelix is running in can no longer become the
  shell.** The shell chain — what runs a `models.json` / `auth.json` `!command`,
  what the bash tool runs your commands under, and which grammar the AUTO
  permission gate reads them with — resolved its candidates with `shutil.which`,
  and on Windows that searches the current directory **before** `PATH`: read
  from CPython's own source, 3.11 unconditionally and 3.12-3.14 unless a Windows
  environment variable says otherwise, both *even when the search path is passed
  explicitly* — and then measured on CI's `windows-latest` runner under both
  interpreters, where stock `which` handed back the copy planted in the current
  directory. Cloning a repository and starting Aelix inside it was enough for a
  `pwsh.exe` there to be handed your `op read`. The same hole was open on macOS
  and Linux by another route — a `!command` was run by a bare `sh`, and an empty
  or `.` entry in `PATH` means the current directory; measured on darwin, a
  planted `sh` ran instead of `/bin/sh`.

  Aelix now walks `PATH` itself, skipping any entry that is not absolute, applies
  `PATHEXT` the way Windows does, resolves the POSIX `sh` and the bash tool's
  `bash` to absolute paths as well, and puts an existing
  `%SystemRoot%\System32\cmd.exe` ahead of the bare name `cmd.exe`, which
  Windows looks for in the application's own directory and then, unless
  `NoDefaultCurrentDirectoryInExePath` is set, in the current directory — both
  *before* the system directories and `PATH`. That step goes in
  **unconditionally**, so on a stock box, where `%COMSPEC%` already is that same
  path, the chain names one program twice: gating it on `%COMSPEC%` being unset,
  empty or relative would make the floor's presence depend on the very variable
  it exists to survive, and the duplicate costs at most one repeated spawn
  attempt, on the caller that falls through, after an attempt on an
  existence-checked path that already worked. When `%SystemRoot%` is unset,
  empty, or set to anything that is not an absolute path, the step falls back to
  the stock `C:\Windows` rather than to the bare name — a fixed system path,
  not one your working directory can influence, which is exactly what a relative
  `%SystemRoot%` resolves against, and the same default Aelix already uses to
  find `taskkill.exe`. CPython hardened its own `shell=True` spawn the same way
  (gh-101283); Aelix goes further and **drops** a
  relative `%COMSPEC%` instead of passing it on, because CPython's protection for
  that case is `executable=`, which a site that names a shell rather than
  spawning one cannot use.

  **What you give up:** a shell reached through a relative `PATH` entry (`.`,
  `bin`, `node_modules/.bin`) is no longer found — name the directory absolutely.
  On Windows that includes a rooted-but-drive-less entry such as `\tools`, which
  resolves against whatever drive you happen to be on rather than against a
  named one.
  A `$SHELL` you exported yourself is still taken verbatim: it is you naming a
  shell, not Aelix guessing one. Windows behaviour is **reasoned from CPython and
  Microsoft's documented search order and proven only by CI's `windows-latest`
  leg**; nobody has run it on a Windows desktop. See
  [#241](https://github.com/handochan/aelix-ai/issues/241) and ADR-0238.

- **Pressing Esc no longer kills a helper an extension's command left running.**
  `aelix.exec(...)` runs a command's tree contained, and after the command exits
  it keeps reading the pipes for a moment so a process the command backgrounded
  can finish writing. A cancellation that landed in that moment — Esc, ^C, or
  any cancelled turn — still ran the kill ladder, and on Linux and macOS that
  was a group kill aimed at a process this run had already reaped: it killed the
  backgrounded helper in every one of **eight** measured runs (six on macOS, two
  on Linux), while the command itself was reported as the success it was. The
  window was 0.1 s for a quiet helper and up to 2 s for one that kept writing.
  Esc there now ends **that reading** and nothing else: the helper survives,
  exactly as it does when you do not press Esc. One race is left, narrowed
  rather than closed — a cancellation that arrives between the command's own
  exit and this run noticing it can still reach the helper. That gap is under
  a millisecond ordinarily, but up to ~54 ms when the call was given a
  `timeout_ms`, because the wait polls at a 0.05 s cap: measured through
  `aelix.exec` with `timeout_ms`, an Esc 2 ms after the exit still killed the
  helper 6 times in 6, 1 in 6 at 20 ms and at 50 ms, and none at 80 ms.
  ADR-0238 records it as narrowed, not closed. The cancellation itself is
  unchanged — it is still what you get back, and the command's output is still
  discarded with it. See ADR-0238 and
  [#230](https://github.com/handochan/aelix-ai/issues/230).

- **A `models.json` / `auth.json` `!command` is no longer assumed to run under
  `sh` on Windows.** It ran `sh -c` on every platform, so on a stock Windows
  install the spawn failed and the value resolved to nothing — which you saw as
  `Failed to resolve … from shell command:`, blaming your command for the
  missing shell. Aelix now runs the shell it can find there, in the order
  `$SHELL` → `sh` → `pwsh` → `powershell` → `%COMSPEC%` → `cmd.exe`, so a box
  with an `sh` on `PATH` and no `SHELL` set keeps running `!command`s under it —
  and **write the command for the shell that will run it**: one that only
  invokes a program (`!op read op://vault/key`) is portable, one that uses shell
  syntax is not. PowerShell runs with `-NoProfile`, because a profile that
  prints a banner would otherwise be prepended to your API key (measured on
  PowerShell 7), and with `-NonInteractive`, so a prompt PowerShell itself
  raises — `Read-Host`, `Get-Credential` — is refused outright: its text can no
  longer end up inside your key, and a masked prompt can no longer sit waiting
  on a console you cannot see (the text half measured on PowerShell 7, the
  masked half read from its sources; Windows PowerShell 5.1, which is what a
  stock box actually resolves, is unmeasured). A helper that opens the console
  itself — `git`, `ssh`, `gpg` — is still not covered. The shell Aelix starts
  there is given no console window of its own. See ADR-0238 and
  [#227](https://github.com/handochan/aelix-ai/issues/227).

- **`auth.json`'s cached `!command` values are trimmed the way
  `resolve_config_value_uncached` always did** (`.strip()`), on every platform: surrounding
- **A spawn that fails before your command starts is now reported as a failed
  command, not as a broken tool.** The bash tool caught exactly two of the ways
  `Popen` fails — the shell is missing, or a path component is not a directory.
  A `$SHELL` (or a `shell_path` setting) naming a file that *exists* but is not
  a runnable program took neither branch and escaped, and so did a working
  directory you cannot enter. Instead of the `[bash] failed to spawn` line and
  exit 127 the tool already had, a `!command` typed into the **TUI** took the
  whole session down with it — that loop catches only end-of-input — the CLI
  REPL had nothing on the path either, and a tool call got `Tool 'bash' raised:
  …` with no exit code to reason about. Measured on macOS through the tool: a
  shell with the exec bit and no valid image escaped as `[Errno 8] Exec format
  error`, one with the bit cleared as `[Errno 13] Permission denied`, and an
  unreadable `cwd` as `[Errno 13]` — while a *missing* `cwd` already returned
  127, so the two now agree. On Windows this is the common case rather than the
  exotic one: a non-PE file on `%COMSPEC%` or `$SHELL` arrives as `[WinError
  193] %1 is not a valid Win32 application`, which CPython maps to an errno
  with no exception class of its own. All seven errnos now report exit 127,
  through the same allowlist a `models.json` / `auth.json` `!command` has used
  since #227.
  **What you give up:** a spawn failure that is *not* about the shell or the
  directory — the host is out of descriptors or memory, or the error carries no
  errno at all — still raises rather than claiming exit 127, because "127"
  reads to a model as *command not found* and it would keep retrying against a
  machine that cannot spawn anything. One seam: on Windows, CPython folds every
  error code its table does not name into `EINVAL`, which *is* in the
  allowlist, so a rarity like "this program needs elevation" is reported as
  exit 127 there. See ADR-0238 and
  [#243](https://github.com/handochan/aelix-ai/issues/243).

- **`auth.json`'s cached `!command` values are trimmed the way `models.json`'s
  uncached ones always were** (`.strip()`), on every platform: surrounding
  whitespace, a leading newline and a trailing `\r` or tab no longer survive
  into the key. Before this, a command that ended in CRLF left a bare carriage
  return inside an `Authorization` header.

- **`BashOperations.exec` no longer swallows a cancellation of its own task.**
  While tidying up the abort watcher after a command had finished — or after the
  tool had just timed it out and killed it — `exec` awaited the watcher inside a
  `suppress(CancelledError, Exception)`, so a cancellation of the task running
  `exec` that landed in that window was thrown away and `exec` returned a normal
  result. It waits for the watcher now instead of awaiting it, so only the
  caller's cancellation comes out, and a cancellation now wins over a timeout
  report. Only a caller that supplies an abort signal reaches that window — in
  this build the RPC `bash` command and embedders, not a model-issued bash call
  or the TUI's `!command`, both of which pass `signal=None`. Measured against a
  command that takes about 4 ms: roughly 2 % of the aborts that landed while the
  command was still running were lost (48 of 1967 across ten runs) and a cancel
  aimed at the window was lost every time; after, no aimed cancel and none of
  380 randomly-timed ones was lost. A command that exited successfully after
  backgrounding a helper still keeps that helper. Contributors only; see
  ADR-0238 and [#234](https://github.com/handochan/aelix-ai/issues/234).

- **A plain `uv sync` now produces an environment the whole test suite can run
  in.** `aelix-server` is a workspace member that nothing depends on — not the
  root project, not any other package — so `uv sync` resolved without it and
  `tests/server` and
  `tests/cli/test_stdio_encoding_win32.py::test_server_main_sync_hardens_before_boot`
  failed on the import in any fresh checkout or worktree, with nothing wrong in
  the product code. It is a dev-group dependency now, so `--all-packages` is no
  longer the difference between a green suite and a red one. Contributors only;
  dependency groups are not build input, and the published `aelix` wheel's
  `Requires-Dist` is unchanged (measured on the built wheel, and
  `tests/packaging_gate` covers it). See
  [#224](https://github.com/handochan/aelix-ai/issues/224).

- **A timed-out hook or an aborted delegation no longer leaves its command
  running.** Both teardown ladders ended the process they had spawned, and that
  process is routinely the least interesting thing in the tree: a `sh` holding a
  pipeline, a `cmd.exe` waiting on the command it launched, an RPC child whose
  grandchildren are the actual work. On POSIX it leaked whenever the shell
  forked — `sh -c "sleep 6 | cat"` left `sh`, `sleep` and `cat` behind, while
  `sh -c "sleep 5"` was fine because `sh` execs and there is nothing to leave.
  On Windows it leaked every time at all three sites, because
  `start_new_session=True` is accepted and silently ignored there (CPython names
  the parameter `unused_start_new_session`). The delegation case was measured on
  macOS, not Windows: aborting a turn ran the whole
  `terminate()` → 1s → `kill()` → 5s ladder and the child's grandchild was still
  running when it finished. The RPC delegation channel, subprocess hooks and
  `models.json`'s `!command` now put their child in a process group on POSIX and
  a Job Object on Windows, and end the tree instead of the root. A hook that
  deliberately backgrounds a helper and returns 0 still keeps it — only the
  timeout and cancellation paths kill.

  `!command` also keeps the terminal as its *controlling* terminal — which turns
  out to make a helper's tty read a **detectable stop**, not a working prompt;
  see the `!command` entry under Changed. The new sites ask for a process group
  inside the same session rather than a new session, and `!command` is the site
  where `gpg` / `pass` and pinentry run.

  On Windows the delegated child can now be asked to stop at all: it is spawned
  in its own console process group, `stop()` sends `CTRL_BREAK_EVENT`, and the
  child answers it the way it answers SIGTERM elsewhere. Letting it exit on its
  own also surfaced a crash nobody could reach before — the child's stdin
  reader held a lock the interpreter needs at shutdown — which is fixed in the
  same change. See ADR-0238 and
  [#202](https://github.com/handochan/aelix-ai/issues/202) — and the print
  channel and the reaper are converted too
  ([#220](https://github.com/handochan/aelix-ai/issues/220)): the delegation
  spawn puts its child in a job object of its own, the reaper asks that child to
  stop with `CTRL_BREAK_EVENT` when there is a grace to wait out and ends the
  job when there is not, and the print child grew the `SIGBREAK` handler that
  gives the asking somewhere to land. One
  consequence of that on Windows, deliberate and stated rather than discovered:
  a **successful** delegation now also ends whatever the child left running
  behind it, because finishing with the child is what closes its job — the same
  behaviour the RPC child has had since #202, and on POSIX still nothing at all.
  The print child's exit code on a signal is fixed in the same change: it was 1
  with two tracebacks, because the handler called `sys.exit` from inside an
  asyncio task and the loop's own teardown replaced that `SystemExit` with a
  `RuntimeError`; it now returns 143 on POSIX — measured against a real child —
  and, on Windows, the 149 that `128 + SIGBREAK` implies, which the
  `windows-latest` leg is what actually measures. That number is also the only
  thing that tells a cooperative exit apart from a hard job kill — both used to
  be 1.

- **A command Aelix runs on a timeout of its own now takes its whole tree with
  it — and a command that succeeded is reported as one.** Three places run a
  bounded command: an extension's `aelix.exec(...)`, the `git clone` behind
  `aelix extension discover --refresh`, and the `fd` scan behind `@`-mention
  completion. All three were `subprocess.run(..., timeout=)`, whose kill on a
  timeout reaches the root process and nothing else. Measured on macOS: every
  one of the three left behind a grandchild that had inherited the command's
  output pipe — and at the `exec` and `git clone` sites that survivor was
  measured re-parented to `launchd` and still sitting in Aelix's own process
  group, including through a real model at the `exec` surface. On Windows the
  same timeout did not merely leak: CPython follows its kill there with a
  `communicate()` that has no bound at all, and that call cannot return while
  any descendant still holds the pipe, so the worker was wedged for as long as
  the leftover lived. And a command that exited **0** straight away after
  backgrounding a helper was reported as a timeout once its entire deadline had
  passed — the wait was for the pipe to close and the helper was still holding
  it — so a successful `sh -c "helper & echo done"` came back to the extension
  as `code=124 killed=True` with `done` already in its output. All three sites
  now run through one contained runner: the timeout bounds the command itself,
  the kill ends the process group (POSIX) or the job object (Windows) it was
  given, and after the command exits its output is drained until the pipes fall
  idle rather than until they close. `@`-mention completion also stops crashing
  on a filename that is not valid UTF-8 — `fd`'s output is decoded with
  replacement instead of strictly under the locale codec, where a single
  undecodable byte raised out of the completer. See
  [#221](https://github.com/handochan/aelix-ai/issues/221) and ADR-0238.

- **A `bash` tool call that runs past its timeout — or that you stop with Esc —
  now takes its whole tree with it, and comes back at once instead of waiting
  out whatever the command left behind.** The tool spawned its command into a
  session of its own on macOS and Linux and a plain process group on Windows,
  and then killed by pid: `killpg` here, `taskkill /T /F` there. On Windows that
  is the leak Pi measured before we did (#9129). `taskkill /T` follows *live*
  parent links only, and MSYS `bash` runs each stage of a pipeline through a
  short-lived subshell, so by the time the kill lands the leaves have a dead
  parent — `taskkill` ends the layers it can still see, exits 0, and
  `find`/`xargs`/`head` keep running. At this site that is worse than a leak:
  the tool read the command's output until the pipe closed, and the survivors
  were holding the pipe, so **the tool call itself did not return**, past its own
  timeout. The command goes into a job object there now, which holds every
  descendant regardless of whether its parent is still alive, and the `rg`/`fd`
  helper behind the `grep` and `find` tools took the same change. As with the
  rest of this work, the Windows half is reasoned from CPython's and Pi's source
  and measured only by the suite — `windows-latest` is the one leg where a job
  object or `taskkill.exe` actually runs.

  On macOS and Linux the group kill already reached a pipeline, and what you get
  instead is **the wait**. A descendant that made a session of its own is
  outside the group by definition and survives the kill — that is what a process
  group is — and the tool was then waiting for *it* to close the command's
  output pipe. Measured: a command whose helper called `setsid` and slept 8 s
  returned at **8.02 s** under a 1.0 s timeout, and at 8.02 s and 8.03 s when it
  was stopped with Esc or by a cancelled turn. After a kill the output is now
  drained only until it falls idle for 0.1 s, and never for longer than 1 s from
  the kill — the same rule and the same constants the contained runner from #221
  uses — so stopping a stuck command costs about 0.1 s rather than the life of
  whatever it left behind. The trailing output of a descendant still writing
  after the idle window is cut: the command was killed, and its bytes are a
  courtesy. A command that exits **successfully** after backgrounding a helper
  was left alone here, because changing it changes what a model sees; it is
  decided now, under **Changed** above — see
  [#232](https://github.com/handochan/aelix-ai/issues/232).

  **The command's stdin is `/dev/null` now, not the terminal Aelix was started
  from** — the contract `aelix.exec(...)` took in #221, and what Pi does at this
  site. The child already had no controlling terminal, so it never stopped for
  input the way a background job does; it *competed* with the TUI for your
  keystrokes instead (measured: the child received what you typed and Aelix's
  own reader got nothing) and it could turn your terminal's echo off and leave
  it off after exiting. `!cat` typed into the TUI never returned, and ate the
  next key on its way. It now reads nothing and exits 0, and `git commit` with
  no `-m` fails with "Aborting commit due to empty commit message." instead of
  opening an editor you cannot see.
  **Both of those are macOS and Linux sentences.** On Windows there is no
  session to take away — the containment there is a new process group plus a job
  object — so the command keeps the console Aelix was started from: a program
  that reads its stdin gets EOF from `NUL`, but one that opens `CONIN$` directly
  (git's credential prompts) or opens the console for a masked prompt
  (`Read-Host -AsSecureString`, `Get-Credential`) still prompts on that console,
  and an unanswered prompt still costs the command's whole timeout — when there
  is one, since a configured timeout of `0` means unbounded. That half needs a
  human at a Windows console and is **unverified**, not fixed. See ADR-0238 and
  [#222](https://github.com/handochan/aelix-ai/issues/222).

- **`models.json`'s own documentation no longer breaks the file it describes.**
  Two of the guide's three examples carried a `cost` with only `input` and
  `output`, while the validator requires all four keys — and a schema error
  makes Aelix discard the **whole** `models.json`, not just that model. The
  guide ships inside the wheel, so the broken example was being distributed.
  The prose was also backwards (it said `cost` was required; in fact omitting
  it succeeds and a *partial* `cost` fails), and the page now states what you
  silently get for every field you leave out — a minimal entry for a flagship
  model yields an 8x-too-small context window, reasoning off, and no image
  support, with no warning.

- **`aelix -p "..."` no longer stalls ~30s on an inherited but idle stdin
  pipe.** Any piped stdin promotes the run to print mode, and the print path
  then waited for a first byte before continuing — even when the prompt was
  already on argv. A process spawned with `stdin=PIPE`, or run under a CI
  harness, paid the full deadline for input it would never use (measured 35.2s,
  now 6.5s). The wait is time-boxed rather than skipped: `build_initial_message`
  concatenates stdin with the argv prompt, so `cat notes.txt | aelix -p
  "summarise this"` still picks up both, and a producer that takes a couple of
  seconds to get going (`curl … | aelix -p …`, `ssh host cmd | aelix -p …`)
  still lands inside the 5s grace window. Expiry always prints a note naming
  `AELIX_STDIN_TIMEOUT`, because from inside the process an idle pipe is
  indistinguishable from a producer that was about to write — so input may be
  dropped, but never silently. With nothing on argv the behaviour is unchanged,
  since there stdin *is* the prompt.
- **`aelix extension install` and `update` no longer report success for a pack
  this build already knows cannot load** (#154). The host decides — offline, and
  without importing a line of the pack — whether an installed extension's
  `aelix-plugin.toml` will bind; `verify` and `list` read that verdict, but
  `install` never asked for it and printed an unconditional "Installed. Restart
  aelix" even for a pack whose manifest demands a newer API level than this
  build provides. `install`, `discover install` and `update` now report the
  verdict for the distribution they just wrote — and only that one, so a
  pre-existing broken endpoint elsewhere in the environment is not blamed on the
  new pack — in the same wording `verify` uses. A pack that binds prints exactly
  what it printed before — including on a reinstall, on an update, and when the
  target is a symlink to the pack directory. A bare `aelix extension update`
  closes with a one-line summary naming the packs that will not bind, so the
  outcome does not scroll away behind the per-pack reports; across many packs the
  exit code is the hardest outcome, not the first (`1` and `2` outrank `3`, since
  `3` is the one code that asserts the installer succeeded). When the command
  *cannot* tie the
  install to an installed extension distribution — a repeat `git+URL` install, a
  repeat install of a source tree whose name cannot be read without executing it
  (setup.py-only, a `[tool.poetry]` name, a `dynamic` name), or a target that is
  not an extension at all — it now says it has **no verdict** and names `verify`,
  rather than printing the success line for a distribution it never identified.
  Attribution also reads pip's own PEP 610 `direct_url.json` record, which
  answers the first two of those with the real verdict instead of a shrug.
  **New exit code 3**: pip installed the distribution, but some endpoint of it
  will not bind. `0` still means installed-and-bindable (and is also what "no
  verdict" returns — something *is* on disk, and unknown is not failure); `2`
  still means the installer never ran; **`1` now means the installer ran and
  failed**, with its own exit code printed rather than returned, because pip's
  codes are not disjoint from this verb's — pip defines `VIRTUALENV_NOT_FOUND =
  3` (raised under `PIP_REQUIRE_VIRTUALENV`) and `UNKNOWN_ERROR = 2`, so a
  passthrough left "installed but inert" and "pip refused to run" reading
  identically. Nothing is ever auto-uninstalled — the report says the package is
  on disk and hands over the exact `aelix extension remove` command. The
  packaging hint printed for a manifest missing from a wheel now names the
  starter scaffold at a path that exists — `aelix_coding_agent/examples/starter/`
  in an installed environment — instead of a bare `examples/starter/`, which is
  not a directory at the repo root and does not exist once installed. `install`
  also accepts
  `--trust-extension-path DIST` now, so a pack installed outside the
  environment's real site directories (`pip --target` plus a matching
  `PYTHONPATH`) is not called broken when it is merely unvouched; the flag means
  exactly what it means to `verify` and to `aelix` itself.
- A malformed `aelix-plugin.toml` no longer echoes the manifest's contents
  into the error printed on startup (#91). Pydantic's validation errors
  interpolate the whole parsed document, which for a manifest declaring MCP
  servers includes `contributes.mcp_servers[].env` — plugin-supplied API
  tokens. Errors now carry the failing field and message only. Affects both
  directory-installed and package-installed extensions.
- The same extension discovered both as an installed package and through a
  scanned extensions directory now loads once rather than twice (#91). Its
  `setup()` previously ran twice against the same runtime.

### Known behaviour changes

- **`aelix extension discover --refresh` no longer prompts on your terminal for
  git or ssh credentials, on macOS and Linux** (#221). The catalog clone runs
  in a session of its own there, so that a timeout can end the clone *and*
  everything it spawned: measured, `git remote-http` blocked in libcurl against
  a server that accepts and never answers outlives a kill aimed at `git` alone
  and is still running three seconds later. A process in a session of its own
  has no controlling terminal, and the terminal is where git, ssh and a
  credential helper ask you for a password, a passphrase or a host-key
  confirmation. **Configure a credential helper (https) or an ssh agent and a
  known host key (ssh) — the clone now fails at once with git's or ssh's own
  message (`fatal: could not read Username for '…'`, `Host key verification
  failed.`; the errno text git appends after that colon is your platform's
  `strerror(ENXIO)` — `Device not configured` on macOS, `No such device or
  address` on Linux) instead of waiting at a prompt you cannot see, and the
  timeout error names the cause.** Askpass programs and GUI/keychain helpers
  need no terminal and keep working — including asking you: if `GIT_ASKPASS` or
  `SSH_ASKPASS` is set (VS Code exports `GIT_ASKPASS` unconditionally in its
  integrated terminal) git still calls it, and a dialog nobody answers still
  costs the full 60 s clone timeout before the clone fails, exactly as it did
  before. **On Windows there is no session to take away**: the containment
  there is a new process group plus a job object, the clone keeps the console
  Aelix was started from, and a prompt can still appear on it — one nobody
  answers costs the same full 60 s (adversary-1; Windows is not a supported
  host, see the README). Stopping a refresh by hand now takes two `^C`: the
  clone runs outside the terminal's foreground group, and `asyncio.run`'s
  `Runner._on_sigint` cancels the main task and returns on the first —
  measured, one `^C` left the clone running to its full bound (the timeout
  ladder ended it) and two ran the interrupt ladder at 0.25 s
  (callers-census-1).
- **An extension's `aelix.exec(...)` no longer inherits your terminal; it now
  decodes output as UTF-8, and a timeout now takes its whole tree with it**
  (#221). Its stdin is `/dev/null` rather than the terminal Aelix was started
  from, which is the contract this surface has upstream. Output is decoded
  UTF-8 with replacement, so bytes that are not valid text become `U+FFFD`
  instead of raising out of the extension — and line endings still normalise to
  `\n` as they did. (This bullet used to add "on Windows, output in a legacy
  code page that used to decode correctly under your locale now shows
  replacement characters". #239 pays that back in the same unreleased block:
  this site decodes run-wise through the console code page now, so the clause
  was struck rather than shipped contradicting the entry above.) A
  successful exit kills nothing — a helper the command backgrounded before
  exiting **successfully** still survives — while the timeout, an interrupt raised
  inside the call, and a cancelled turn *that lands while the command is still
  running* each end the whole tree (docs-adr-2). A cancelled turn that lands
  once the command has been reaped — inside that reading — kills nothing: it
  ends the reading of its output, and the helper survives (#230). **A command
  that expects a terminal — a prompt,
  a pager, an editor — now fails immediately instead of stalling until its
  timeout; one that reaches for an askpass-style program instead of the
  terminal can still block until its timeout, as it always could.** On Windows
  that first half does not hold: the child gets no session (there are none),
  only a new process group and a job object, so it keeps the console Aelix was
  started from and a program that opens the console directly — rather than
  reading the stdin we set to `NUL` — can still prompt and still stall until
  its timeout (adversary-1). Output written by a *descendant* more than two
  seconds after the command itself exited is no longer waited for — the command
  still reports its own exit code, but that trailing output is cut. And a
  cancelled turn now ends a command that is **still running**: **Esc, or ^C in
  `aelix -p`, kills the command's tree** instead of leaving it to run out its
  timeout (measured: on the old code a ^C reached the command through the
  terminal in 0.02 s; with a session of its own and no such handle it would
  have waited the command's whole remaining life, 28.58 s of a 30 s sleeper).
  Once the command has been reaped, Esc kills nothing — see the `### Fixed`
  entry for #230. `code=124 killed=True` on a
  timeout is unchanged.
- **AUTO mode now prompts instead of auto-allowing when your `$SHELL` is one
  the safety classifier cannot read** (#104). The AUTO posture decides whether
  to auto-run a `bash` command by parsing it with a tree-sitter **bash**
  grammar. That verdict is only sound for the POSIX shell family (`bash`,
  `sh`, `dash`, `ksh`, `mksh`, `zsh` — version suffixes such as `bash-5.2` are
  recognised). Under any other shell — `fish`, `nushell`, or PowerShell/`cmd`
  on the experimental Windows track — the grammar reads the command line as
  unremarkable words and returns "allow", which is active mis-permissioning
  rather than a missed detection. Such commands now fall through to the
  approval prompt. **If you use fish or another non-POSIX shell on Linux or
  macOS, you will see prompts in AUTO mode where commands previously ran
  unattended.** `DENY` verdicts are still enforced for every shell, and the
  other permission postures are unchanged.

## [0.1.0-beta.1] - 2026-08-20

The first published release of Aelix, cut as the tag `v0.1.0-beta.1`
(distribution version `0.1.0b1`).

Nothing was published before it. This file previously carried a
`## [0.1.0] - 2026-06-20` entry describing an "initial public release" — no such
tag and no such GitHub Release ever existed, and its contents are the first
block of *Added* below. The *Changed* entries therefore describe changes made
during development, relative to the state of the repository rather than to any
earlier published version.

### Added

- **Agent runtime (`aelix-agent-core`)** — stateful `Agent`, hook-aware
  `AgentHarness`, typed `HookBus`, and the low-level async agent loop.
- **AI primitives (`aelix-ai`)** — provider-agnostic message, streaming, and
  tool types with pi-ai parity.
- **Providers** — Anthropic and OpenAI-compatible backends (incl. OpenRouter),
  with reasoning/thinking wiring, custom-model loading from `models.json`, and
  config-value auth indirection (env-var / command).
- **Built-in tools** — bash, read, write, edit, ls, grep, and find, with
  pi-parity schemas and behavior (including image read/resize and `rg`/`fd`
  acquisition).
- **Compaction** — context summarization with entry-level cut-points,
  split-turn handling, file-op preservation, and a token cap.
- **Extensions API (`aelix-coding-agent`)** — 4-tier extension architecture,
  extension loader, built-in policy/guardrail extensions, runtime tool
  registration, and example tools.
- **Project Trust** — running in an untrusted directory gates project-local
  extensions (`.aelix/extensions/`) and MCP servers (`.aelix/mcp.json`) behind a
  trust prompt with on-disk persistence; deny-by-default in headless mode.
- **Cooperative abort** — `Esc` cancels in-flight tools (bash, grep, find, read,
  write, edit, ls) without orphaning processes, and the RPC `abort_bash` kills
  the running shell.
- **TUI** — an interactive terminal shell (optional `[tui]` extra) with slash
  commands, streaming Markdown output, compact tool cards, a status footer and
  context meter, steer/queue, session resume/fork, and an external-editor
  binding.
- **CLI** — the real `aelix` command (session, fork, export, and model flags)
  plus a headless RPC mode and OAuth credential management.
- **Release engineering** — CI (ruff + pytest on Python 3.11 / 3.12) and a
  tag-triggered PyPI publish workflow using Trusted Publishing (OIDC).

- **Beta / pre-release track** — pre-releases (beta/rc/alpha) are cut as
  **GitHub Releases only** and installed via a checksum-verified `install.sh`
  one-liner (`uv`-based, wheels verified against a published `SHA256SUMS`
  manifest); PyPI publishing is reserved for GA. The `release.yml` workflow now
  attaches a `SHA256SUMS` manifest to each Release and skips the PyPI `publish`
  job for hyphenated (pre-release) tags. First beta version: `0.1.0b1`
  (tag `v0.1.0-beta.1`). See `RELEASING.md` → *Beta / pre-release track*.

- **One delegation can now carry several tasks** — the `agent` tool gains
  `mode: "parallel"` (run up to 8 tasks at once, at most 4 at a time) and
  `mode: "chain"` (run them in order, where a later task can write `{previous}`
  to insert the previous one's summary). Every task in one call runs under one
  agent profile in one working directory, results come back in the order you
  listed them, and a chain stops at the first failure and names the steps that
  never ran. Asking for more tasks than the limit is **refused** — the list is
  never quietly trimmed to fit. A single-task delegation is unchanged in every
  respect. See ADR-0199.

- **A multi-task delegation asks once, showing every task** — one consent
  prompt for the whole call, listing each task and the one directory they share,
  rather than one prompt per subagent or one prompt standing in for tasks you
  never saw. If that prompt would be taller than your terminal, the whole call
  is refused with an explanation of how many tasks would fit, instead of being
  drawn with its `Cancel` option pushed off the bottom of the screen. An
  ordinary read-only delegation still shows no prompt at all. A chain is never
  offered the "allow file edits for this run" option: its later steps are fed
  text written by an earlier subagent, which no one has read, so the dialog says
  so and declines to grant write authority for it. See ADR-0199.

- **A running batch is visible while it runs** — one status-line row for the
  whole batch (`agent scout ×4 · 2 running · 1 done · 1 queued · 33s`), one line
  per subagent in the tool card that stays in the transcript afterwards, and a
  small panel above the input box while two or more subagents are live. A single
  delegation keeps exactly the display it had. See ADR-0199.

- **The agent now knows how to extend itself** (#117) — the default system
  prompt gained a short "Extending yourself" block, scoped to the case where you
  ask for a tool, command or hook to be added to Aelix itself. It names the real
  contract (one Python file with `def setup(aelix)`, imported and run
  in-process — no manifest, no build step), gives both extension directories as
  absolute paths, and points at two files that ship inside the wheel — a worked
  example and the full API — so the agent reads the real API instead of guessing
  at one. Asked in plain language to add a tool, a fresh install previously
  failed *and* claimed success, inventing a `tools_definition.json` manifest
  that exists nowhere in Aelix; the word "extension" did not appear anywhere in
  the prompt it was given. The block adds about 1,200 characters of fixed text
  to the base system prompt, plus the four absolute paths it embeds — so the
  exact size depends on your working directory and where Aelix is installed.

  The global directory (`~/.aelix/agent/extensions/`, or
  `$AELIX_CODING_AGENT_DIR`) is offered first because it is not trust-gated; the
  project-local one (`<project>/.aelix/extensions/`) is offered second and
  labelled with its condition, because an untrusted project drops its
  project-local extensions with no error and no warning. The block also says a
  `.aelix/` write may ask for approval and that the prompt is not a refusal,
  and that a declined *or* policy-blocked write ends the attempt — it must not
  be retried through `bash` or written somewhere else to get around it.

  Every instruction the block emits is executed as part of the test suite
  rather than string-matched, so a command the agent is told to run cannot ship
  broken: the API grep hint is re-run through the real bash tool, ripgrep and
  the Python fallback, and the file it says to read is read back through the
  real `read` tool to prove the content actually arrives.

  The block is **omitted** whenever you supply your own prompt:
  `--system-prompt` / `--system-prompt-file`, or an agent profile with
  `system_prompt: replace`. Those remain full overrides — nothing is silently
  appended to them.

### Changed

- **The per-prompt delegation cap now counts subagents, not `agent()` calls, and
  a call that does not fit what is left is refused whole.** The limit of 12 has
  not moved, but one call can now start up to 8 subagents, so the two readings
  are no longer the same thing — counting calls would have allowed 96 subagents
  from a single prompt. A call asking for more subagents than the prompt has
  left is refused before anything is shown or started, and the refusal tells the
  model how many it may still ask for; nothing is trimmed and no subagent is
  started only for its siblings to come back as refusals. `/agents run` is still
  not rate-limited. See ADR-0199.

- **`timeout_ms` now has a maximum, and one `agent()` call is capped in total.**
  A task may ask for at most 30 minutes, and one call — however many tasks it
  carries — is bounded by the same 30 minutes, so an eight-step chain at the
  default per-task timeout can no longer occupy the session for 80 minutes.
  Previously only a *minimum* was checked, so a model could ask for a timeout of
  any size. A task that runs out of the call's remaining time returns a readable
  refusal instead of being silently dropped, and every task that already
  finished still reports its result. See ADR-0199.

- **Tightening the permission posture with shift+tab during a delegation now
  applies to the subagents that have not started yet.** In a batch of eight,
  subagents five to eight begin only after the first four finish, which can be
  much later; until now they would have launched at the posture that was in
  effect when the call began. Tightening always applies; loosening never raises
  a subagent above what was approved at the prompt. See ADR-0199.

- **`auto-accept-edits` / `auto` no longer auto-approve writes under `.aelix/`** —
  editing an agent profile (`.aelix/agents/*.md`), a project extension
  (`.aelix/extensions/*.py`), the project MCP config (`.aelix/mcp.json`) or
  project settings (`.aelix/settings.json`) now shows the usual approval prompt
  instead of being written silently. Those files **execute on a later run**, so an
  unattended agent that could write them could author what the next session runs.
  Ordinary in-project writes are unaffected. See ADR-0197 §(i).
- **`auto-accept-edits` / `auto` now resolve symlinks before deciding whether a
  write may be auto-approved.** Both of that gate's rules — "inside the project
  root" and "not a security-sensitive path" — were previously decided on the
  path as written, so a symlink checked into the repository (git stores them as
  mode 120000) could land an auto-approved write in `.aelix/`, `~/.ssh/` or the
  home directory. Such writes now show the usual approval prompt. A symlinked
  project root still works, and a symlink that stays inside the tree is still
  auto-approved.
- **`--no-agents` now beats `--agents` wherever the two appear on one command
  line**, which is what both flags have always been documented to do. The parse
  loop was really last-flag-wins, so a wrapper script or shell alias pinning
  `--no-agents` could be silently re-opened by a later `--agents`. A lone
  `--agents` is unaffected.
- **The delegation consent dialog now appears only when write authority is
  actually at stake** — when the subagent would run with a permission mode that
  can change files without asking, or when the agent profile itself declares it
  needs one (`approval_mode: auto` or `ask`) and you can therefore grant it at
  the dialog. An ordinary read-only delegation — a profile with no
  `approval_mode:` line, under an ordinary permission posture — now starts
  without a prompt: the dialog there could only offer "Run read-only (plan)" or
  "Cancel", and a confirmation with no real answer teaches you to dismiss the one
  that matters. Nothing gains authority — the subagent runs at exactly the mode
  that dialog would have granted, still cannot mutate anything, and is still
  bounded by the per-prompt and per-session delegation caps and shown in the
  status line. Running a *project-local* agent profile still takes its own
  explicit confirmation, which is unchanged. See ADR-0197 §(i) and residual R7.

  **`yolo` is the exception, and the only one** (#196, ADR-0231): there no
  dialog appears at all, because `yolo` means "run mutating tools without a
  prompt" and a delegation was the last prompt it had. The child is named in
  the status line while it runs instead — profile, posture, source file, task
  count — and the finished tool card's `[agent … · yolo · …]` footer records
  the posture afterwards.
- **A profile's `approval_mode:` now decides whether a delegation may be widened
  at the dialog.** `auto` and `ask` declare that the agent needs write authority,
  so their dialog offers "Allow file edits for this run (auto-accept-edits)";
  `inherit` (the default) and `deny` declare nothing and are never offered it —
  which is why a plain read-only delegation no longer prompts at all. Authority
  follows what the profile *declares*: the way to let an agent write is to edit
  its profile, a file you can review and sign, rather than to upgrade it from a
  modal in the middle of a turn. `deny` can never be widened, and a project-local
  profile can never be widened whatever it says. See ADR-0197 §(i).
- **A delegation dialog answer that matches none of the offered options is now a
  decline.** Previously only `Esc` and `Cancel` declined and any other string
  granted the delegation at the inherited posture. Not reachable from the shipped
  TUI, which can only return an offered option or `None`, but `ctx.ui` is a public
  extension seam. See ADR-0197 §(i).
- **Delegation is now capped per prompt and per session** — at most 12 subagents
  started by the model in one user prompt, and at most 4 live at once. Both
  return a readable refusal to the model rather than an error. `/agents run` is
  not rate-limited. See ADR-0197 §(i) residual R1.
- **A delegated child that finishes right at its timeout is no longer reported as
  a timeout.** The gap between the child closing its output and the OS reporting
  its exit status was being charged to the caller's budget, so a completed run
  with the correct answer could come back as `status=timeout, ok=False`.
- **The temporary file holding a delegated agent's system prompt is now reclaimed
  after a crash.** It was already deleted on every normal, error, timeout, kill
  and cancellation path, but a parent killed outright (SIGKILL, OOM) left it in
  the system temp directory permanently — one per delegation, mode 0600. Aelix
  now sweeps prompt files belonging to processes that are gone, at startup.

### Fixed

- **`aelix --list-models` with no credentials no longer points at a command that
  does not exist.** It advised running `aelix auth`; the `aelix` console script
  parses that as the first user message, so the one instruction a brand-new user
  received could not work. It now names the provider environment variables and
  the `/login` command inside the TUI, both of which exist.
- **The headless "No model selected." message no longer ends with a TUI-only
  instruction.** `--print` and `--mode json` print it when no provider can be
  resolved, and it closed with `Then use /model to select a model.` — `/model`
  is a TUI command, so a headless reader had no prompt to type it at. It now
  leads with `--model <id>`, which works on the invocation that just failed, and
  offers `/model` only as the interactive alternative.

[Unreleased]: https://github.com/handochan/aelix-ai/compare/v0.1.3...HEAD
[0.1.3]: https://github.com/handochan/aelix-ai/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/handochan/aelix-ai/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/handochan/aelix-ai/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/handochan/aelix-ai/compare/v0.1.0-beta.2...v0.1.0
[0.1.0-beta.2]: https://github.com/handochan/aelix-ai/compare/v0.1.0-beta.1...v0.1.0-beta.2
[0.1.0-beta.1]: https://github.com/handochan/aelix-ai/releases/tag/v0.1.0-beta.1
