# 0331. Opted-in RPC hosts place admitted inputs before assistant output and publish after settlement

Status: Accepted (2026-12-27, #865)
Date: 2026-12-27
Issue: [#865](https://github.com/handochan/aelix-ai/issues/865)
Relates: ADR-0309 (the stored-message identity this joins to), ADR-0302 (control-v1 only grows),
ADR-0286 (input given back by an abort), ADR-0307 (a session change settles the turn first),
ADR-0317 (the stdout writer the frames go through).

## Context

ACP #41 phase 1 reports queue receipts. Studio phase 2 needs the origin, the admitted content and
the final eligibility of each additional user row, in assistant output order. The issue lists four
things the classic wire does not tell a host, reproduced on `cad65ce9`: the same text sent as a
prompt, a steer and a follow-up gives three equal `message_end` messages; two runs with different
sources give the same user frames; a steer accepted after the last drain runs in the next prompt;
and an input that a cancel withdrew had already appeared in `message_end` and `get_messages`.

The maintainer confirmed the scope and the wire on 2026-11-21, as the issue records:

- “(b) 최소 범위 + 제한 문서화 (권장)”
- “이대로 확정 (권장)”
- “1 MiB + unavailable (권장)”
- “RPC 사용자 입력만 (권장)”

pi (`packages/coding-agent/src/modes/rpc/rpc-mode.ts`, `origin/main` `295ba95e`, read 2026-12-27)
answers a steer with its disposition and reports the pending count and the queue's texts. It gives
one submission no ID that its later frames carry, so this family has no counterpart there.

## Decision

1. **Opt-in, on the binding of ADR-0309.** The CLI lists `inputs/observe` in `capabilities` on a
   stable, writer-owned JSONL binding whose runtime has the transition fence. A change needs an idle
   session with empty input and notice queues and no control mutation running; the acknowledgement
   precedes event 1. A repeated set keeps the epoch
   ([fixtures](../../tests/rpc/control_v1/fixtures/event.aelix_input.json),
   [wire tests](../../tests/rpc/test_input_observation_865.py)).
2. **One `inputId` for each occurrence, from its ingress.** When the harness queues it again, the
   attempt goes up and the source, route and request ID stay. A `queued` frame names the claim that
   was active at the enqueue; a `consumed` frame names the claim that admitted it and ADR-0309's
   stream. The frame carries the body after the `message_end` reducers, and only when the first model
   request holds that body at that position; otherwise the placement is `unavailable` with a reason.
3. **Settled from the active path.** After the writes and the withdrawals of a claim, each input it
   owned gets one outcome: `withdrawn` when the claim gave it back, else what the writer's active path
   shows. Then the claim gets its marker, then the harness becomes idle
   ([lifecycle tests](../../tests/harness/test_input_observation_865.py)).
   A cancel, or a provider that raises, can cut an answer that has begun: the classic wire has its
   `message_start` and never its `message_end`. The claim settles as any other, and the host drops
   the cut answer, because the harness keeps nothing of it
   (`test_a_cut_answer_leaves_nothing_and_its_claim_settles` reads live state, the file,
   `transcript/list` and the next request). An earlier version of this change ended the epoch there,
   for a sample consumer that did not know how such an answer ends. But the shipped adapters open the
   answer before its first token (read in all six; measured on openai-completions in
   `test_an_abort_of_an_open_response_is_settled_on_a_real_child`), so an abort of an open response
   had no outcome.
   Two cancels still end the epoch, with `unverifiable`: one that lands in the answer's own append,
   when live state has the answer and the classic wire does not
   (`test_a_cancel_while_the_answer_is_stored_ends_the_epoch`), and an embedder's, while the claim's
   writes settle (`test_cancel_during_release_ends_epoch_before_exposing_idle`). An error in the
   settlement ends the epoch the same way and never holds the harness's release
   (`test_a_settlement_that_raises_ends_the_epoch_and_not_the_release`).
4. **Bounds.** A line is at most 1 MiB with its newline; a larger or unencodable body makes the
   placement `unavailable`, and the model request goes on. An epoch holds at most 128 unsettled
   inputs and 4 MiB. Past either, or when the observer cannot prove a boundary, it ends with a `stream_gap`
   (the byte, budget and record tests in the two files above).
5. **Every session change ends the epoch** with `bindingChanged`, at the request and before the
   outgoing turn settles or gives its queued lines back. A change that is then vetoed ends it too:
   the turn goes on unobserved, and the host enables again once it is idle
   (`test_a_clone_during_a_turn_retires_the_epoch_before_the_lines_come_back`). So does a change that
   is refused for its own parameters
   (`test_a_change_refused_for_its_parameters_ends_the_epoch`). One refused because a turn or another
   control operation runs does not (run: `sessions/branch`, `resources/reload`, `new_session`,
   `clone`).
6. **The consumer's part** (ACP #41 phase 2): hold a placement and what depends on it until its
   claim's marker, and add rows for RPC steers and follow-ups only. The native reports the inputs
   of every source on the wire's list. A notice (#722) is not an input: a turn it starts is a claim,
   one placed in a running turn makes no event, and neither has an `inputId`
   (`test_a_notice_turn_is_a_claim_and_keeps_its_answer`,
   `test_a_notice_placed_during_a_turn_is_no_input`).

`children/resume` (ADR-0318) runs a child and submits nothing to the parent's session, so it makes
no event; while it runs it holds the mutation lock and a change is refused
(`test_a_running_children_resume_refuses_a_change_and_holds_the_epoch`). A `children/notices` turn is
a claim of kind `notice`.

## Compatibility for hosts that do not opt in

The bar is the lead's call of 2026-12-27, not the maintainer's. A host that never sends
`inputs/observe` gets the bytes it got before, apart from the added method in `capabilities`. On a
real `--mode rpc` child with a fixed clock and seeded identifiers (macOS, Python 3.12, a loopback
model), a prompt with a steer and a follow-up and then a cancelled prompt gave 44 stdout lines equal
to those of `b0e5f241` except the `capabilities` reply, whose one difference was that method, and the
same session file; the `get_state` replies the driver polls with were left out.

The state added to public classes has underscore names, so a host subclass that owns
`input_observation`, `input_fence` or `settled_input_coordinates` still constructs and settles
([host tests](../../tests/rpc/test_input_observation_host_compat_865.py)). A host that overrides
`prompt`, `steer`, `follow_up` or the message persistence keeps its behaviour; an epoch that meets
such an override ends with `unverifiable`, because the observer cannot tell what the override
admits. How many times a host's property is read is not part of the bar. `capabilities` reads the
control plane's `transcript` as often as `b0e5f241` does, which a test in that module holds.

## Limits

- An `input` or `before_agent_start` handler that never returns keeps its claim open after an abort
  (#851), so the input it holds stays undecided
  (`test_held_ordinary_claim_settles_only_after_the_hook_returns` holds one and then releases it).
- While a host is more than 1 MiB behind, its turn waits and its input is held (ADR-0317). With the
  pipe stopped, a 600,000-byte prompt made no model request until the host read again; then the
  prompt and a steer sent meanwhile were both committed, with no gap (one run, same machine).
- `withdrawn` is the harness's decision. When the write that takes the input off the active path is
  refused, or an embedder's cancel cuts it, the input is still on that path and in the next model
  request (`test_logical_withdrawal_wins_if_storage_rollback_refuses`).
- An answer the classic writer cannot encode is kept and has no `message_end` on the wire, so a host
  takes it for a cut one (run on a real child, with a lone surrogate in an argument's name). `b0e5f241`
  drops the same lines.
- A `message_end` hook may return an object of a class of its own. The claim of an answer like that
  settles as any other, by the stop reason the answer had before the hook, as `turn_end` does; an input
  like that ends the epoch, because its body cannot be compared
  (`test_a_message_a_hook_replaced_with_a_class_of_its_own`,
  `test_a_hooks_answer_with_no_stop_reason_ends_its_claim_as_the_turn_ends`).
- The observer checks the harness's persistence method, not the session's. A host whose session
  stores two inputs as one row gets `committed` for both, with one `entryId` (one run, a session that
  gave an equal prompt the earlier one's receipt).
- A message object that an extension queues and also returns as a prefix can swap the two
  occurrences' IDs: after an abort that lands as the queued one starts, attempt 2 has the prefix's ID
  and route, and the queued ID ends `notAdmitted` (one run; two equal objects keep their own IDs).
- On a `FileSystem` whose read suspends, a `transcript/list` in flight at the release can make a
  stored input `unknown` (one run, a read held for 0.5 s). `LocalFileSystem`, the CLI's, reads
  without suspending, so there it does not happen.
- Out of scope: a general history projection, a body sent in parts, and an epoch that survives a
  session change. The certificate covers the harness's own model request, not a provider's encoding
  of it. ACP and Studio publication need evidence of their own.
