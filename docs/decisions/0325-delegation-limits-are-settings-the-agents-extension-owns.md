# 0325. Delegation limits are settings the agents extension owns, and an extension's `/settings` row can be a number

Status: Accepted (2026-12-14, #947)
Date: 2026-12-14
Issue: [#947](https://github.com/handochan/aelix-ai/issues/947)
Relates: ADR-0197 (the three bands, and the per-prompt bound's finding), ADR-0199
(the bounds of parallel and chain delegation), ADR-0256 (an extension's row in
`/settings`), ADR-0293 (`backgroundJobs.limits.<key>` and its admission), ADR-0295
(a delegation's slot is the job service's).

## Context

The owner asked (2026-12-14): "agent 관련 옵션, 한 세션에서 최대 몇 회 호출 등 이러한
옵션들을 에이전트 설정에서 모두 변경 가능하게 반영해주세요."

On `9206d09f`:

| Bound | Value | How a user changed it |
| --- | --- | --- |
| Agents the model may start per user prompt (`runtime.MAX_DELEGATIONS_PER_PROMPT`) | 12 | not at all: a module constant |
| Agents the model may start in one session | none | there was no such bound |
| Delegated agents alive at once (`backgroundJobs.limits.agents`, ADR-0293) | 4, at most 16 | by editing the global `settings.json`; no setter, no row in `/settings` |
| Members of one parallel call running at once (`batch.MAX_CONCURRENCY`) | 4 | not at all; with the setting above at 16 one call still ran four at a time |

`/settings` had two delegation rows, both switches (`Agent delegation`,
`Background jobs`).

The per-prompt bound is not a tuning number. It was put there after a measurement
(ADR-0197's review, `runtime.MAX_DELEGATIONS_PER_PROMPT`'s docstring): a default
parent with a default profile starts a read-only child with no dialog, and before
the bound an instruction in a file the model read could start 200 processes with 0
dialogs shown. Whatever makes it changeable must not make it changeable by the turn
it bounds.

ADR-0197 puts every delegation cap in the bundled `aelix_agents` extension;
`tests/agents/test_p2_band_boundaries.py` refuses a cap-shaped name anywhere in
`aelix_coding_agent`. The settings menu is product core, and ADR-0256 lets an
extension contribute a row to it, but only a boolean one.

pi has no built-in delegation and so no such bound; its `subagent` example
extension takes none. Nothing here follows or diverges from pi.

## Decision

**D1. Two limits are stored under `delegation` in the global settings.**

```json
{ "delegation": { "maxPerPrompt": 12, "maxPerSession": null } }
```

- `maxPerPrompt`: agents the model may start for one user prompt. An integer from 1
  to 100, default 12.
- `maxPerSession`: agents the model may start in one session. `null` (no limit, the
  default) or an integer from 1 to 1000. 0 is read as no limit.

The count for a session is kept by the delegation runtime, which lives as long as
one harness build, so `/new`, `/resume`, `/fork` and a `/reload` that rebuilds the
harness start a new count. Both bounds charge what the per-prompt bound charged: one
per child the model starts, never refunded, and nothing for `/agents run`, a host's
`children/resume` or a background job's own run. One door is charged that was not: a
background start whose call is cancelled while the job service starts it. The
service shields a launch it has registered, so that child can run to its end, and
before this change it ran uncounted on the per-prompt bound too (the Codex review
measured a second agent starting under a session limit of 1). A cancel that lands
before the service registered anything is charged as well: the bound errs toward
fewer agents.

**D2. Global settings only.** `SettingsManager.get_delegation_settings` reads
`~/.aelix/agent/settings.json` and never a project's `.aelix/settings.json`, as
`get_features_agents` and `get_background_jobs_settings` do: a trusted repository
must not raise how many agents its own instructions can start.

**D3. Read once, then moved only by the user's own row, and taken at each prompt.**
`aelix_agents.limits.DelegationLimits` reads `delegation` when the agents extension
first builds a runtime and never again. The CLI builds one extension object per
process and keeps it across every rebuild, so there this is once per process, and
`/reload` does not re-read the file; a host that builds a second extension object
reads again for that one. Its `set` is the only thing that moves a value afterwards,
and the `/settings` row calls it only once the number is in the file: the row drains
earlier write errors, refuses on a global file that did not load, writes, flushes,
and reads the errors of that write (the order of RPC `settings/set`). A write that
failed is taken back out of the store, so the limit stays where it was in the
session, the refused number is not saved by a later write of another setting, and
the row says the setting is unavailable. The same holds for `Agents at once`, whose
value the admission reads from the store at each reservation (measured with a
settings file made unparsable after it loaded, and in the verify with a read-only
settings folder; a full disk was not measured). What the undo leaves: the store
holds the value from before the write and still marks the key as changed, so the
next write of any setting writes that key as the session holds it. A hand edit of
the same key made while the file was being repaired is overwritten then, a value
that was not a number is removed, and a key that was absent can leave an empty
`delegation` object behind (the verify measured each). The built-in rows keep the
refused value itself in that state; this keeps the old one.

The runtime takes both values at the start of each user prompt
(`reset_delegation_budget`) and holds them until the next. So a change made in
`/settings` applies from the next prompt with no restart, the hook that admits a
call and the per-child check behind it read one number, and a batch the user
approved is not cut short by a row changed while it starts. A write to the settings
file by anything else, a tool call of the model's among them, is read at the next
launch.

`backgroundJobs.limits.agents` is unchanged in this respect: the admission reads it
at each reservation (ADR-0293). It bounds how many run at once, not how many a turn
may start.

**D4. The numbers, ranges and defaults live in `aelix_agents/limits.py`.** The
settings store holds what the user wrote and validates nothing, as it does for
`backgroundJobs`. A stored value that is not an integer in its range falls back to
the default with one `Warning:` line on stderr at startup, naming the key and the
range. `runtime.py` refuses to import if its `MAX_DELEGATIONS_PER_PROMPT` or
`MAX_LIVE_CHILDREN` differs from the defaults `limits.py` declares.

**D5. An extension's `/settings` row can be a whole number (amends ADR-0256).**
`register_setting` takes `kind="int"` with a required `minimum` and `maximum`; its
getter answers an `int`, and its setter is given the typed number brought into that
range. `kind` defaults to `"bool"`, and a boolean registration is what it was. The
menu shows an `int` row's value, asks for a number with the range in the prompt and
confirms with the owner's getter after the write.

**D6. Three rows.** The agents extension registers `Agents per prompt` and
`Agents per session` (0 = no limit) whenever it has a settings store, and
`Agents at once` (`backgroundJobs.limits.agents`, 1 to 16) only on a build that
registered the `agent` job kind. With background jobs off the live bound is
`runtime.MAX_LIVE_CHILDREN`, which no setting moves, so the row is not offered
there. A host that builds the extension with no store (an embedder, the tests) gets
no row and the defaults.

**D7. One parallel call takes as many slots as it has tasks.** While background
jobs are on, the call's reservation was `min(batch.MAX_CONCURRENCY, tasks, free)`
and is now `min(tasks, free)`. What is free is bounded by `backgroundJobs.limits.agents`,
so at the default 4 nothing changes, and a setting of 8 lets one eight-task call run
eight at once. `batch.MAX_CONCURRENCY` still sizes the semaphore while background
jobs are off.

**D8. A refusal of these two bounds names the limit and where a human changes
it.** The per-prompt texts keep their sentences, with the user's number, and end
with "The user can change this limit in /settings (Agents per prompt) or as
delegation.maxPerPrompt in the global settings." The per-session texts say "one
session", do not suggest a new turn (it would not reset the count) and end the same
way with their own row and key. When both bounds leave the same room the
per-session text is the one given, because a new turn would be refused too. The
sentence that frames a surprising number of delegations as untrusted input stays in
every one of them. The live bound's refusal is the admission's own, as before: it
names `backgroundJobs.limits.agents` and no row.

**D9. What stays fixed.** The delegation depth (1), the tasks one call may carry
(8: a number in the tool's schema, and what the consent dialog is laid out for), a
task's size, and each limit's own maximum above. The RPC `settings/get` and
`settings/set` of control v1 are not extended.

## Rejected

- **Reading the limits at each use**, as the admission reads its bounds. In a
  permission mode that runs a write without asking, one tool call to the settings
  file would lift the bound of the turn that made it. D3 costs a hand edit one
  restart and gives nothing to the turn.
- **Applying a row's change at once, inside a running prompt** (the first shape of
  this change). The hook had admitted a six-task call under the old number and the
  per-child check then refused its last two under the new one: "6 tasks · 4 ok · 2
  did not start", after one consent dialog for six (Codex review). ADR-0199's S5 and
  S7 exist to make that shape unreachable.
- **`/agents use default` as a spelling of the default.** See ADR-0196's note of
  this date.
- **Declaring the rows in `tui/settings_rows.py`.** Their ranges and defaults would
  be delegation policy in product core, which ADR-0197's band rule and its gate
  forbid.
- **Per-session as the only bound, replacing per-prompt.** A long session delegates
  legitimately many times; the per-prompt bound is what a single injected turn
  meets.
- **Making the tasks per call a setting.** It is in the model-facing schema and in
  the consent dialog's layout; changing it mid-session would change the tool the
  model was given.

## Consequences

- A user who met "this turn has already started the maximum number of delegated
  agents (12)" can raise it, to at most 100.
- A user can bound a session's delegations, which nothing bounded.
- The per-prompt bound is no longer the same number for every user. Its maximum,
  the per-session bound and the live bound are what is left as fixed ceilings.
- `register_setting` has three optional parameters more (`kind`, `minimum`,
  `maximum`) and `RegisteredSetting` the same three fields more; an extension written
  for ADR-0256 runs unchanged.

## Measured

- `tests/agents_ext/test_delegation_limits_947.py`: validation and clamping of each
  limit; the settings read once (one call of the reader) and a later change of the
  stored object not seen; a per-prompt limit of 2 refusing the third call and one of
  15 admitting fifteen; a per-session limit of 3 refusing across prompts with the
  per-session text, and that text on a tie; a row's write reaching the store, the
  flush and the next prompt, and not the prompt that is running; a failed write
  leaving the limit; the limits object kept across a second build; a project file's
  `delegation` not read; one key of `backgroundJobs.limits` written over a file
  another process changed.
- `tests/extensions/test_int_settings_947.py`: the registration's checks, the
  setter's range, the menu row and its confirmation.
- Live, macOS, 120x60 pty, scratch HOME and agent dir, `features.agents` on, a real
  model on OpenRouter: `/settings` filtered by "agents" lists `Agents per prompt 12`,
  `Agents per session 0` and `Agents at once 4`; setting the first to 1 wrote
  `"delegation": {"maxPerPrompt": 1}`, and in the next prompt the model's first
  `agent` call ran a real child and its second was refused with the per-prompt text.
- The #947 verify, in-process: one eight-task call with `backgroundJobs.limits.agents`
  at 8 peaks at 8 live children, and at 4 on the commit before.

Not measured: Windows beyond what CI's Windows jobs run of these tests.
