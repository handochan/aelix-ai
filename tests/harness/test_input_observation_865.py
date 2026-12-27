"""Input attempts follow native mutation and release boundaries."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from aelix_agent_core.harness._input_observation import _RECORD_BYTES
from aelix_agent_core.harness.hooks import (
    BeforeAgentStartResult,
    InputHandled,
    MessageEndEventResult,
)
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_ai.streaming import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantStartEvent,
    TextDeltaEvent,
)
from aelix_coding_agent.rpc.rpc_mode import _call_rpc_input

from tests.rpc.control_v1 import rigs
from tests.rpc.test_input_observation_865 import enable, observed, prompt

pytestmark = pytest.mark.usefixtures("rig_env")
rig_env = rigs.rig_env


@pytest.mark.parametrize(
    "fault", ["next-turn-detach", "direct-context-failure", "direct-context-cancel"]
)
async def test_a_native_reinsert_keeps_origin_and_advances_attempt(tmp_path: Path, fault):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        armed = True
        entered = asyncio.Event()
        session = rig.harness.session
        original = session.build_context

        async def context(*args, **kwargs):
            nonlocal armed
            if armed and fault.startswith("direct"):
                armed = False
                if fault.endswith("cancel"):
                    entered.set()
                    await asyncio.Future()
                raise OSError("fixture context fault")
            return await original(*args, **kwargs)

        async def queue(_event, _ctx):
            nonlocal armed
            if armed and not rig.harness._next_turn_queue:
                armed = False
                raise RuntimeError("fixture detach fault")

        session.build_context = context
        if fault == "next-turn-detach":
            rig.harness.hooks.on("queue_update", queue)
            await rig.harness.next_turn("restored")
        if fault.endswith("cancel"):
            task = asyncio.create_task(
                _call_rpc_input(
                    rig.harness, "prompt", "failed", rig.harness.prompt, "restored", source="rpc"
                )
            )
            await asyncio.wait_for(entered.wait(), 4)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert observed(rig, "prompt_settled")[0]["outcome"] == "aborted"
        else:
            await prompt(rig, "failed", "restored")
        failed = observed(rig, "prompt_started")[0]
        assert observed(rig, "consumed") == []
        old = observed(rig, "queued")[0] if fault == "next-turn-detach" else failed["input"]
        restored = observed(rig, "queued")[-1]
        assert restored["queuedPromptId"] == failed["promptId"]
        assert (restored["inputId"], restored["attempt"]) == (old["inputId"], 2)
        assert restored["source"] == old["source"] and restored["route"] == old["route"]
        assert restored.get("requestId") == old.get("requestId")
        assert any(
            row["inputId"] == old["inputId"]
            and row["attempt"] == 1
            and row["outcome"] == "notAdmitted"
            for row in observed(rig, "input_settled")
        )

        await prompt(rig, "second", "second prompt")
        admitted = observed(rig, "consumed")
        assert [(row["attempt"], row["message"]["content"][0]["text"]) for row in admitted] == [
            (2, "restored"),
            (1, "second prompt"),
        ]
        assert admitted[0]["inputId"] == restored["inputId"]
        assert admitted[1]["inputId"] != restored["inputId"]
        active = await rigs.request(rig.wire, "active", "transcript/list", {})
        users = [r for r in active["data"]["entries"] if r["message"]["role"] == "user"]
        assert [r["message"]["content"][0]["text"] for r in users][-2:] == [
            "restored",
            "second prompt",
        ]
        assert users[-1]["parentEntryId"] == users[-2]["entryId"]


@pytest.mark.parametrize("hook", ["input", "before_agent_start"])
async def test_held_ordinary_claim_settles_only_after_the_hook_returns(tmp_path: Path, hook):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = asyncio.Event()
        continuing = asyncio.Event()

        async def hold(_event, _ctx):
            entered.set()
            await continuing.wait()

        rig.harness.hooks.on(hook, hold)
        rig.wire.send({"type": "prompt", "id": "held", "message": "parked"})
        await asyncio.wait_for(entered.wait(), 4)
        rig.wire.send({"type": "steer", "id": "steer", "message": "parked too"})
        assert (await rig.wire.response("steer"))["success"]
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        assert rig.harness.phase == "turn"
        assert not observed(rig, "prompt_settled")
        continuing.set()
        assert (await rig.wire.response("held"))["success"]
        await rig.harness.wait_for_idle()
        (placement,) = observed(rig, "consumed")
        assert placement["reason"] == "noModelRequest"
        (marker,) = observed(rig, "prompt_settled")
        assert marker["outcome"] == "aborted"
        assert all(row["outcome"] == "withdrawn" for row in observed(rig, "input_settled"))


async def test_unadmitted_prefix_does_not_emit_an_unknown_terminal(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = asyncio.Event()
        prefix = UserMessage(content=[TextContent(text="extension prefix")])

        async def park(event, _ctx):
            if event.message is prefix:
                entered.set()
                await asyncio.Future()

        rig.harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[prefix])
        )
        rig.harness.hooks.on("message_start", park)
        rig.wire.send({"type": "prompt", "id": "composer", "message": "composer"})
        await asyncio.wait_for(entered.wait(), 4)
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()

        known = set()
        for row in rig.wire.records:
            if row["type"] != "aelix_input":
                continue
            if row["event"] == "prompt_started":
                known.add((row["input"]["inputId"], row["input"]["attempt"]))
            elif row["event"] in ("queued", "consumed"):
                known.add((row["inputId"], row["attempt"]))
            elif row["event"] == "input_settled":
                assert (row["inputId"], row["attempt"]) in known
        assert not observed(rig, "consumed")
        assert [row["outcome"] for row in observed(rig, "input_settled")] == ["withdrawn"]
        assert [row["outcome"] for row in observed(rig, "prompt_settled")] == ["aborted"]


@pytest.mark.parametrize(
    "kind", ["handled", "refused", "synthetic", "failed-context", "notice-empty"]
)
async def test_release_uses_native_claim_disposition(tmp_path: Path, kind):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        harness = rig.harness
        if kind == "handled":
            harness.hooks.on("input", lambda *_: InputHandled())
            await prompt(rig, "handled", "extension handles this")
        elif kind == "refused":
            harness.set_prompt_check(lambda _: "fixture refused preflight")
            rig.wire.send({"type": "prompt", "id": "refused", "message": "refused"})
            assert not (await rig.wire.response("refused"))["success"]
            await harness.wait_for_idle()
        elif kind == "synthetic":

            async def fail(*_):
                raise RuntimeError("fixture synthetic assistant")
                yield  # Make the failing provider an async generator.

            harness._options.stream_fn = fail
            await prompt(rig, "synthetic", "committed before provider failure")
        elif kind == "failed-context":

            def fail_context(*_):
                raise RuntimeError("fixture fails before building a request")

            harness.hooks.on("context", fail_context)
            await prompt(rig, "pre-request", "committed before context failure")
        else:
            result = await harness.prompt_notices()
            assert not result.started
        (marker,) = observed(rig, "prompt_settled")
        assert (
            marker["outcome"]
            == {
                "handled": "handled",
                "refused": "failed",
                "synthetic": "failed",
                "failed-context": "failed",
                "notice-empty": "noWork",
            }[kind]
        )
        if kind in {"synthetic", "failed-context"}:
            (consumed,) = observed(rig, "consumed")
            if kind == "failed-context":
                assert consumed["reason"] == "noModelRequest"
            else:
                assert consumed["placement"] == "available"
            assistant = next(
                row
                for row in rig.wire.records
                if row["type"] == "message_start" and row["message"]["role"] == "assistant"
            )
            assert rig.wire.records.index(consumed) < rig.wire.records.index(assistant)
            assert observed(rig, "input_settled")[0]["outcome"] == "committed"
        elif kind != "notice-empty":
            assert observed(rig, "input_settled")[0]["outcome"] == "notAdmitted"
            assert not observed(rig, "consumed")
        else:
            assert observed(rig, "prompt_started")[0]["promptKind"] == "notice"


@pytest.mark.parametrize(
    "fault",
    [
        "write-refused",
        "post-append-cancel",
        "body-unencodable",
        "body-surrogate",
        "replay-proven",
        "replay-unproven",
    ],
)
async def test_settlement_uses_the_active_r9_occurrence(tmp_path: Path, fault):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        session = rig.harness.session
        storage = session.get_storage()
        original = session.append_message_receipt
        root_id = await session.get_leaf_id()
        old_id = None

        async def append(message):
            nonlocal old_id
            if message.role == "user" and fault == "write-refused":
                raise OSError("fixture definite refusal")
            receipt = await original(message)
            if message.role == "user":
                old_id = receipt.entry_id
                if fault == "post-append-cancel":
                    raise asyncio.CancelledError
            return receipt

        async def replay(_event, _ctx):
            if fault == "replay-proven":
                await session.withdraw_tail(root_id, lambda _: False)
            elif fault == "replay-unproven":
                await storage.set_leaf_id(root_id)
                await session.append_message(UserMessage(content=[TextContent(text="written")]))

        def reducer(event, _):
            if not isinstance(event.message, UserMessage):
                return None
            if fault == "body-unencodable":
                return MessageEndEventResult(
                    message=UserMessage(
                        content=[TextContent(text="written")], timestamp=float("nan")
                    )
                )
            if fault == "body-surrogate":
                return MessageEndEventResult(
                    message=UserMessage(content=[TextContent(text=chr(0xD800))])
                )
            return None

        session.append_message_receipt = append
        rig.harness.hooks.on("settled", replay)
        rig.harness.hooks.on("message_end", reducer)
        await prompt(rig, "written", "written")
        (row,) = observed(rig, "input_settled")
        (consumed,) = observed(rig, "consumed")
        assert (
            row["outcome"]
            == {
                "write-refused": "notStored",
                "post-append-cancel": "unknown",
                "body-unencodable": "storageOnly",
                "body-surrogate": "storageOnly",
                "replay-proven": "committed",
                "replay-unproven": "unknown",
            }[fault]
        )
        active = await rigs.request(rig.wire, "active", "transcript/list", {})
        assert active["success"]
        entries = {entry["entryId"]: entry for entry in active["data"]["entries"]}
        if fault == "replay-proven":
            assert old_id not in entries and row["entryId"] in entries
            assert entries[row["entryId"]]["message"] == consumed["message"]
        if fault in {"body-unencodable", "body-surrogate"}:
            assert consumed["reason"] == "bodyUnencodable"
            assert "message" not in consumed
            assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"
        if fault == "post-append-cancel":
            assert old_id in entries


async def test_shared_reducer_reference_does_not_merge_withdrawals(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        shared = UserMessage(content=[TextContent(text="same shared body")])
        gate = asyncio.Queue()

        def reducer(event, _):
            return (
                MessageEndEventResult(message=shared)
                if isinstance(event.message, UserMessage)
                else None
            )

        async def stream(*_):
            release = asyncio.Event()
            gate.put_nowait(release)
            await release.wait()
            yield AssistantDoneEvent(reason="stop", message=AssistantMessage(stop_reason="stop"))

        rig.harness._options.stream_fn = stream
        rig.harness.hooks.on("message_end", reducer)
        rig.wire.send({"type": "prompt", "id": "first", "message": "first"})
        first_gate = await asyncio.wait_for(gate.get(), 4)
        rig.wire.send({"type": "steer", "id": "steer", "message": "steer"})
        assert (await rig.wire.response("steer"))["success"]
        first_gate.set()
        await asyncio.wait_for(gate.get(), 4)
        rig.wire.send({"type": "abort", "id": "stop"})
        assert (await rig.wire.response("stop"))["success"]
        await rig.harness.wait_for_idle()
        a, b = observed(rig, "consumed")
        assert a["inputId"] != b["inputId"] and a["message"] == b["message"]
        assert [(row["inputId"], row["outcome"]) for row in observed(rig, "input_settled")] == [
            (a["inputId"], "committed"),
            (b["inputId"], "withdrawn"),
        ]


@pytest.mark.parametrize("over", [0, 1])
async def test_exact_final_lf_byte_budget(tmp_path: Path, over):
    line_bytes = 1_048_576

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        first_payload = '한\x00"'
        next_payload = ""
        assistant = AssistantMessage(stop_reason="stop")

        async def stream(*_):
            yield AssistantStartEvent(partial=assistant)
            yield AssistantDoneEvent(reason="stop", message=assistant)

        def reducer(event, _):
            if isinstance(event.message, UserMessage):
                return MessageEndEventResult(
                    message=UserMessage(content=[TextContent(text=next_payload or first_payload)])
                )
            return None

        rig.harness._options.stream_fn = stream
        rig.harness.hooks.on("message_end", reducer)
        await prompt(rig, "size-a", "short original")
        (calibration,) = observed(rig, "consumed")
        # Both claims have fixed-size UUIDs, the same request id length, and
        # one-digit event sequence and per-claim ordinal.
        compact = json.dumps(calibration, ensure_ascii=False, separators=(",", ":")).encode()
        next_payload = first_payload + ("x" * (line_bytes - len(compact) - 1 + over))
        await prompt(rig, "size-b", "short original")
        actual = observed(rig, "consumed")[-1]
        if over:
            assert actual["reason"] == "bodyTooLarge"
            assert "message" not in actual
        else:
            encoded = json.dumps(actual, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
            assert len(encoded) == line_bytes
            assert actual["message"]["content"][0]["text"] == next_payload
        assert len(observed(rig, "prompt_settled")) == 2


async def test_aggregate_body_budget_expires_before_assistant_output(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        body = UserMessage(content=[TextContent(text="b" * 900_000)])
        rig.harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[body] * 5)
        )
        await prompt(rig, "due", "the native prompt still runs")
        (gap,) = observed(rig, "stream_gap")
        assert gap["reason"] == "budgetExceeded"
        assistant = next(
            row for row in rig.wire.records if row.get("message", {}).get("role") == "assistant"
        )
        assert rig.wire.records.index(gap) < rig.wire.records.index(assistant)
        assert not observed(rig, "consumed")
        assert not observed(rig, "prompt_settled")


async def test_retained_body_budget_at_storage_admission(tmp_path: Path, monkeypatch):
    limit = 4 * 1_048_576

    async def measure(size):
        async with rigs.open_rig("full", tmp_path / str(size)) as rig:
            await enable(rig)
            ledger = rig.harness._input_observation
            body = UserMessage(content=[TextContent(text="b" * size)])
            rig.harness.hooks.on(
                "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[body] * 4)
            )

            def reduce(event, _ctx):
                if isinstance(event.message, UserMessage):
                    return MessageEndEventResult(message=body)
                return None

            session = rig.harness.session
            append = session.append_message_receipt
            samples = []

            async def sample_write(message, *args, **kwargs):
                if isinstance(message, UserMessage):
                    buffers = [r.body.data for r in ledger._pending if r.body and r.body.data]
                    backing_bytes = sum(map(sys.getsizeof, buffers))
                    charged_bytes = ledger._bytes - len(ledger._records) * _RECORD_BYTES
                    samples.append((ledger.active, len(buffers), backing_bytes, charged_bytes))
                return await append(message, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(session, "append_message_receipt", sample_write)
                rig.harness.hooks.on("message_end", reduce)
                await prompt(rig, "bounded", "fifth")

            assert [r["reason"] for r in observed(rig, "stream_gap")] == ["budgetExceeded"]
            return samples

    # Check backing capacity on four near-limit bodies and catch an over-budget
    # fifth snapshot before the context hook can gap it.
    for size in (1_040_000, 900_000):
        samples = await measure(size)
        assert len(samples) == 5
        assert max(sample[2] for sample in samples) <= limit, samples
        assert samples[3][:2] == (True, 4)
        assert samples[4] == (False, 0, 0, 0)
        assert all(backing == charged for _, _, backing, charged in samples), samples


@pytest.mark.parametrize("overlap", [False, True])
async def test_retained_budget_includes_backing_storage_and_live_witness(
    tmp_path: Path, overlap: bool
):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        harness = rig.harness
        ledger = harness._input_observation
        prefix = UserMessage(content=[TextContent(text="prefix")])
        size = 1_039_370 if overlap else 1_040_000
        entered, continuing = asyncio.Event(), asyncio.Event()
        measured = []

        def reduce(event, _ctx):
            if isinstance(event.message, UserMessage):
                return MessageEndEventResult(
                    message=UserMessage(content=[TextContent(text="a" * size)])
                )
            return None

        async def hold(*_):
            if entered.is_set():
                return
            buffers = [record.body.data for record in ledger._pending]
            measured.append(sum(sys.getsizeof(data) for data in buffers))
            assert ledger._witness is not None
            entered.set()
            await continuing.wait()

        harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[prefix] * 3)
        )
        harness.hooks.on("message_end", reduce)
        harness.hooks.on("context", hold)
        rig.wire.send({"type": "prompt", "id": "bounded", "message": "composer"})
        try:
            await asyncio.wait_for(entered.wait(), 4)
            if overlap:
                for _ in range(4):
                    await harness.steer("queued")
                assert [row["reason"] for row in observed(rig, "stream_gap")] == ["budgetExceeded"]
                assert len(observed(rig, "queued")) == 3
            else:
                assert measured[0] < ledger._bytes <= 4 * 1_048_576
        finally:
            continuing.set()
        assert (await rig.wire.response("bounded"))["success"]
        await harness.wait_for_idle()
        if not overlap:
            assert len(observed(rig, "consumed")) == 4


async def test_notice_abort_in_preflight_tracks_the_run_that_actually_happens(tmp_path: Path):
    from aelix_agent_core.harness.inbox import Notice

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        parked = asyncio.Event()
        release = asyncio.Event()
        requests = []

        async def hook(_event, _ctx):
            parked.set()
            await release.wait()
            return BeforeAgentStartResult(
                messages=[UserMessage(content=[TextContent(text="prefix")])]
            )

        async def stream(_model, context, _options):
            requests.append(context.messages)
            yield AssistantDoneEvent(reason="stop", message=AssistantMessage(stop_reason="stop"))

        harness = rig.harness
        harness._options.stream_fn = stream
        harness.hooks.on("before_agent_start", hook)
        assert harness.post_notice(Notice("fixture-id", "fixture", "notice body"))
        task = asyncio.create_task(harness.prompt_notices())
        try:
            await asyncio.wait_for(parked.wait(), 4)
            await harness.abort(withdraw_unanswered=True)
            assert not observed(rig, "prompt_settled")
        finally:
            release.set()
        assert (await task).started
        assert len(requests) == 1
        assert observed(rig, "prompt_started")[0]["promptKind"] == "notice"
        (consumed,) = observed(rig, "consumed")
        assert consumed["route"] == "prefix"
        assert consumed["message"]["content"][0]["text"] == "prefix"
        assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"


@pytest.mark.parametrize(
    ("cut", "outcomes", "live", "stored"),
    [
        ("esc-before-a-token", ["withdrawn", "aborted"], ["aborted"], []),
        ("esc", ["withdrawn", "aborted"], ["aborted"], []),
        ("second-esc", ["withdrawn", "aborted"], ["aborted"], []),
        ("plain-abort", ["committed", "aborted"], ["aborted"], []),
        ("embedder-cancel", ["committed", "aborted"], [], []),
        ("raise", ["committed", "failed"], ["error"], ["error"]),
        ("raise-in-a-retry", ["committed", "failed"], ["error"], ["error", "error"]),
        ("no-result", ["committed", "failed"], ["error"], ["error"]),
        ("notice-turn", ["aborted"], ["aborted"], []),
    ],
)
async def test_a_cut_answer_leaves_nothing_and_its_claim_settles(
    tmp_path: Path, monkeypatch, cut, outcomes, live, stored
):
    """The rule of control-v1 section 8: an assistant interval with no ``message_end`` at the claim's
    marker was cut, and the harness keeps nothing of it. What live state and the file hold instead is
    the empty ``aborted`` message that ``turn_end`` carried, or the failure message, whose own
    interval is whole. A provider that raises is not retried, whatever its text says."""

    from aelix_agent_core.harness import core
    from aelix_agent_core.harness.inbox import Notice

    monkeypatch.setattr(core, "_AUTO_RETRY_BASE_DELAY_MS", 1)
    part = "said before the cut"
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        harness, wire = rig.harness, rig.wire
        requests = []
        streaming, closing = asyncio.Event(), asyncio.Event()

        async def stream(_model, context, _options):
            requests.append(repr(context.messages))
            if streaming.is_set():
                yield AssistantDoneEvent(
                    reason="stop", message=AssistantMessage(stop_reason="stop")
                )
                return
            if cut == "raise-in-a-retry" and len(requests) == 1:
                refused = AssistantMessage(stop_reason="error", error_message="503 unavailable")
                yield AssistantErrorEvent(error=refused, error_message=refused.error_message)
                return
            yield AssistantStartEvent(partial=AssistantMessage(content=[]))
            if cut != "esc-before-a-token":
                partial = AssistantMessage(content=[TextContent(text=part)])
                yield TextDeltaEvent(delta=part, partial=partial)
            streaming.set()
            if cut.startswith("raise"):
                raise RuntimeError("503 unavailable")
            if cut != "no-result":
                await asyncio.Future()

        async def park(*_):
            if cut == "second-esc" and not closing.is_set():
                closing.set()
                await asyncio.Future()

        harness._options.stream_fn = stream
        harness.hooks.on("turn_end", park)
        if cut == "notice-turn":
            assert harness.post_notice(Notice("n-1", "aelix.test", "a job ended"))
            turn = asyncio.create_task(harness.prompt_notices())
        else:
            turn = asyncio.create_task(harness.prompt("ask"))
        await asyncio.wait_for(streaming.wait(), 4)
        if cut == "embedder-cancel":
            turn.cancel()
        elif outcomes[-1] == "aborted":
            await harness.abort(withdraw_unanswered=cut != "plain-abort")
        if cut == "second-esc":
            await asyncio.wait_for(closing.wait(), 4)
            await harness.abort(withdraw_unanswered=True)
        await asyncio.wait_for(asyncio.gather(turn, return_exceptions=True), 4)

        rows = [row for row in wire.records if row["type"] == "aelix_input"]
        assert [row["outcome"] for row in rows if "outcome" in row] == outcomes
        assert rows[-1]["event"] == "prompt_settled"
        assert rows[-1] is wire.records[-1], "the marker ends everything the claim put on the wire"
        spans: dict[str, list[str]] = {}
        for row in wire.records:
            if row["type"].startswith("message_") and row["message"]["role"] == "assistant":
                spans.setdefault(row["transcript"]["streamId"], []).append(row["type"])
        assert [span for span in spans.values() if span[-1] != "message_end"] == [
            ["message_start", "message_update"][: 1 + (cut != "esc-before-a-token")]
        ]
        assert len(requests) == 1 + (cut == "raise-in-a-retry")

        page = await rigs.request(wire, "page", "transcript/list", {})
        entries = [entry["message"] for entry in page["data"]["entries"]]
        assert [m["stop_reason"] for m in entries if m["role"] == "assistant"] == stored
        kept = [m for m in harness._state.messages if isinstance(m, AssistantMessage)]
        assert [message.stop_reason for message in kept] == live
        assert all(message.content == [] for message in kept if message.stop_reason == "aborted")
        wire.send({"type": "get_messages", "id": "live"})
        places = {
            "get_messages": json.dumps(await wire.response("live")),
            "transcript/list": json.dumps(page),
            "session file": Path(harness.session_file).read_text(encoding="utf-8"),
        }
        await prompt(rig, "next", "next")
        places["next request"] = requests[-1]
        assert [place for place, text in places.items() if part in text] == []
        assert "next" in requests[-1] and not observed(rig, "stream_gap")


@pytest.mark.parametrize("fault", ["cut", "join"])
async def test_a_settlement_that_raises_ends_the_epoch_and_not_the_release(
    tmp_path: Path, caplog, fault
):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        prefix = UserMessage(content=[TextContent(text="prefix")])
        rig.harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[prefix])
        )
        storage = rig.harness.session.get_storage()
        settled = storage._settled_input_coordinates

        def coordinates(wanted, *, limit):
            if fault == "cut":
                raise OSError("fixture cannot read its index")
            found = settled(wanted, limit=limit)
            prefix_row = min(found, key=lambda entry_id: found[entry_id][1])
            return {**found, prefix_row: None}  # joined after the direct input, and raises

        storage._settled_input_coordinates = coordinates
        rig.wire.send({"type": "prompt", "id": "stranded", "message": "stranded"})
        assert (await rig.wire.response("stranded"))["success"]
        with caplog.at_level("DEBUG", logger="aelix_agent_core.harness._input_observation"):
            try:
                await asyncio.wait_for(rig.harness.wait_for_idle(), 4)
            except TimeoutError:
                rig.harness._phase = "idle"  # the rig's close waits for the turn as well
                rig.harness._idle_event.set()
                pytest.fail("the settlement's error stopped the release: the turn never ended")
        rows = [row for row in rig.wire.records if row["type"] == "aelix_input"]
        assert (rows[-1]["event"], rows[-1]["reason"]) == ("stream_gap", "unverifiable")
        assert len(observed(rig, "input_settled")) == (fault == "join")
        assert not observed(rig, "prompt_settled")
        assert "settling the claim's inputs raised" in caplog.text
        storage._settled_input_coordinates = settled
        await enable(rig, "again")
        await prompt(rig, "next", "next")
        assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"


async def test_cancel_during_release_ends_epoch_before_exposing_idle(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = asyncio.Event()

        async def held_settlement():
            entered.set()
            await asyncio.Future()

        harness = rig.harness
        settle = harness._settle_session_storage
        harness._settle_session_storage = held_settlement
        task = asyncio.create_task(harness.prompt("release will be interrupted"))
        try:
            await asyncio.wait_for(entered.wait(), 4)
            assert harness.phase == "turn" and not observed(rig, "prompt_settled")
            task.cancel()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            harness._settle_session_storage = settle
            if not task.done():
                task.cancel()
                await asyncio.wait({task})
        assert harness.phase == "idle"
        (gap,) = observed(rig, "stream_gap")
        assert gap["reason"] == "unverifiable"
        assert not observed(rig, "input_settled")
        assert not observed(rig, "prompt_settled")


async def test_unproved_shared_reference_through_callback_is_unavailable(tmp_path: Path):
    from aelix_agent_core.harness.hooks import ContextResult

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        shared = UserMessage(content=[TextContent(text="body")])
        rig.harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[shared, shared])
        )
        rig.harness.hooks.on(
            "context", lambda event, _: ContextResult(messages=list(event.messages))
        )
        await prompt(rig, "ambiguous", "direct")
        rows = observed(rig, "consumed")
        assert len(rows) == 3
        assert all(row["reason"] == "contextMismatch" for row in rows)
        assert all(row["outcome"] == "committed" for row in observed(rig, "input_settled"))


async def test_logical_withdrawal_wins_if_storage_rollback_refuses(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = asyncio.Event()

        async def stream(*_):
            entered.set()
            await asyncio.Future()
            yield

        async def refuse_rollback(*_):
            raise OSError("fixture cannot roll back")

        rig.harness._options.stream_fn = stream
        rig.harness.session.withdraw_tail = refuse_rollback
        rig.wire.send({"type": "prompt", "id": "direct", "message": "still physically active"})
        await asyncio.wait_for(entered.wait(), 4)
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()
        (row,) = observed(rig, "input_settled")
        assert row["outcome"] == "withdrawn" and "entryId" not in row
        active = await rigs.request(rig.wire, "active", "transcript/list", {})
        assert (
            active["data"]["entries"][-1]["message"]["content"][0]["text"]
            == "still physically active"
        )


async def test_cancelling_a_shared_prefix_restores_the_detached_queue_slot(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        harness = rig.harness
        shared = UserMessage(content=[TextContent(text="shared before reduction")])
        entered = asyncio.Event()

        def prefix(*_):
            if not entered.is_set():
                return BeforeAgentStartResult(messages=[shared])
            return None

        async def hold(event, _ctx):
            if event.message is shared and not entered.is_set():
                entered.set()
                await asyncio.Future()

        harness.hooks.on("before_agent_start", prefix)
        harness.hooks.on("message_start", hold)
        harness._action_send_message(shared)
        task = asyncio.create_task(harness.prompt("also pending"))
        try:
            await asyncio.wait_for(entered.wait(), 4)
        finally:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        queued = observed(rig, "queued")
        original, restored, _ = queued
        assert restored["inputId"] == original["inputId"]
        assert restored["attempt"] == 2 and restored["route"] == "nextTurn"
        await prompt(rig, "next", "new submission")
        admitted = observed(rig, "consumed")
        assert admitted[0]["inputId"] == original["inputId"]
        assert admitted[0]["route"] == "nextTurn"
        assert admitted[0]["message"]["content"][0]["text"] == "shared before reduction"


def _holding_stream(rig):
    """Every model request waits for its own event: ``entered`` hands them out in order."""

    entered: asyncio.Queue[asyncio.Event] = asyncio.Queue()

    async def stream(*_):
        release = asyncio.Event()
        entered.put_nowait(release)
        await release.wait()
        yield AssistantDoneEvent(reason="stop", message=AssistantMessage(stop_reason="stop"))

    rig.harness._options.stream_fn = stream
    return entered


@pytest.mark.parametrize(
    "state",
    ["steer", "follow-up", "notice", "held", "write-owed", "draining", "storing", "settling"],
)
async def test_a_change_is_refused_while_the_session_owes_something(
    tmp_path: Path, monkeypatch, state
):
    from aelix_agent_core.harness.inbox import Notice

    async with rigs.open_rig("full", tmp_path) as rig:
        harness = rig.harness
        storage = harness.session.get_storage()
        locks = {"draining": harness._drain_lock, "storing": storage._lock}
        if state == "steer":
            await harness.steer("queued")
        elif state == "follow-up":
            await harness.follow_up("queued")
        elif state == "notice":
            assert harness.post_notice(Notice("n-1", "aelix.test", "waiting"))
        elif state == "held":
            harness.hold_turns("a host holds the turns")
        elif state == "write-owed":
            harness._pending_session_writes.append(object())
        elif state == "settling":
            monkeypatch.setattr(type(storage), "settlement_pending", property(lambda _self: True))
        if state in locks:
            await locks[state].acquire()
        try:
            reply = await rigs.request(rig.wire, "no", "inputs/observe", {"enabled": True})
        finally:
            if state in locks:
                locks[state].release()
        assert reply["error"] == "Input observation requires an idle binding with empty queues"
        assert harness._input_observation is None
        if state == "held":
            harness.hold_turns(None)
        elif state == "write-owed":
            harness._pending_session_writes.clear()
        if state in ("held", "write-owed", *locks):
            await enable(rig)


async def test_input_a_hook_adds_does_not_inherit_the_clients_request(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        added = False

        async def add_one(_event, _ctx):
            nonlocal added
            if not added:
                added = True
                await rig.harness.steer("from the hook")

        rig.harness.hooks.on("queue_update", add_one)
        rig.wire.send({"type": "steer", "id": "client", "message": "from the client"})
        assert (await rig.wire.response("client"))["success"]
        assert [(row["source"], row.get("requestId")) for row in observed(rig, "queued")] == [
            ("rpc", "client"),
            ("native", None),
        ]


async def test_a_direct_harness_prompt_is_native(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        await rig.harness.prompt("from the embedder")
        (started,) = observed(rig, "prompt_started")
        assert started["input"]["source"] == "native" and "requestId" not in started["input"]


@pytest.mark.parametrize("held", [False, True])
async def test_an_extensions_trigger_is_its_own_prompt(tmp_path: Path, held: bool):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        if held:
            rig.harness.hold_turns("a host holds the turns")
        rig.harness._action_send_message("triggered", trigger_turn=True)
        await asyncio.gather(*rig.harness._pending_tasks, return_exceptions=held)
        (started,) = observed(rig, "prompt_started")
        assert (started["input"]["source"], started["input"]["route"]) == ("extension", "prompt")
        (consumed,) = observed(rig, "consumed")
        assert consumed.get("reason") == ("noModelRequest" if held else None)
        assert observed(rig, "prompt_settled")[0]["outcome"] == ("failed" if held else "complete")


async def test_a_body_over_the_line_bound_reaches_the_model_and_is_unavailable(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        body = "b" * 1_100_000
        got = []

        async def stream(_model, context, _options):
            got.append(context.messages[-1].content[0].text == body)
            yield AssistantDoneEvent(reason="stop", message=AssistantMessage(stop_reason="stop"))

        rig.harness._options.stream_fn = stream
        await prompt(rig, "big", body)
        assert got == [True]
        (consumed,) = observed(rig, "consumed")
        assert consumed["reason"] == "bodyTooLarge" and "message" not in consumed
        assert observed(rig, "input_settled")[0]["outcome"] == "committed"
        assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"


async def test_a_body_edited_in_place_after_admission_is_unavailable(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)

        def edit(event, _ctx):
            event.messages[-1].content[:] = [TextContent(text="edited for the request")]

        rig.harness.hooks.on("context", edit)
        await prompt(rig, "edited", "admitted")
        (consumed,) = observed(rig, "consumed")
        assert consumed["reason"] == "contextMismatch" and "message" not in consumed


@pytest.mark.parametrize("stage", ["converter", "transform"])
async def test_an_embedders_context_stage_has_to_keep_each_message_apart(tmp_path: Path, stage):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        shared = UserMessage(content=[TextContent(text="body")])
        rig.harness.hooks.on(
            "before_agent_start", lambda *_: BeforeAgentStartResult(messages=[shared, shared])
        )
        if stage == "converter":
            rig.harness._options.convert_to_llm = lambda messages: list(messages)
        else:
            rig.harness._options.transform_context = lambda messages, _signal: list(messages)
        await prompt(rig, "ambiguous", "direct")
        assert [row.get("reason") for row in observed(rig, "consumed")] == ["contextMismatch"] * 3


async def test_a_message_the_model_never_gets_does_not_move_a_placement(tmp_path: Path):
    from aelix_agent_core.session.context import CustomMessage

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        rig.harness._action_send_message(CustomMessage("note", "display only", True, None, None))
        assert not observed(rig, "queued"), "a custom message is no user input"
        await prompt(rig, "after-note", "direct")
        (consumed,) = observed(rig, "consumed")
        assert consumed["placement"] == "available"
        assert consumed["message"]["content"][0]["text"] == "direct"


async def test_a_notice_placed_during_a_turn_is_no_input(tmp_path: Path):
    from aelix_agent_core.harness.inbox import Notice

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = _holding_stream(rig)
        rig.wire.send({"type": "prompt", "id": "direct", "message": "direct"})
        first = await asyncio.wait_for(entered.get(), 4)
        assert rig.harness.post_notice(Notice("n-1", "aelix.test", "a job ended"))
        rig.wire.send({"type": "steer", "id": "steer", "message": "a line"})
        assert (await rig.wire.response("steer"))["success"]
        first.set()
        (await asyncio.wait_for(entered.get(), 4)).set()
        await rig.harness.wait_for_idle()
        assert rig.harness._inbox.placed_count == 1
        assert not observed(rig, "stream_gap")
        assert [row["requestId"] for row in observed(rig, "consumed")] == ["direct", "steer"]
        assert [row["inputIndex"] for row in observed(rig, "consumed")] == [1, 2]


async def test_an_abort_withdraws_a_queued_follow_up(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = _holding_stream(rig)
        rig.wire.send({"type": "prompt", "id": "direct", "message": "direct"})
        await asyncio.wait_for(entered.get(), 4)
        rig.wire.send({"type": "follow_up", "id": "later", "message": "later"})
        assert (await rig.wire.response("later"))["success"]
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()
        (queued,) = observed(rig, "queued")
        terminals = {row["inputId"]: row for row in observed(rig, "input_settled")}
        assert terminals[queued["inputId"]]["outcome"] == "withdrawn"
        assert len(terminals) == 2 and not observed(rig, "stream_gap")


async def test_lines_given_back_while_idle_are_withdrawn(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        await rig.harness.steer("a line")
        await rig.harness.next_turn("another")
        await rig.harness.give_back_queued()
        queued = {row["inputId"] for row in observed(rig, "queued")}
        settled = observed(rig, "input_settled")
        assert {row["inputId"] for row in settled} == queued and len(settled) == 2
        assert {(row["promptId"], row["outcome"]) for row in settled} == {(None, "withdrawn")}


async def test_a_withdrawn_turn_queues_its_next_turn_input_again(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = _holding_stream(rig)
        await rig.harness.next_turn("kept for the next prompt")
        rig.wire.send({"type": "prompt", "id": "stopped", "message": "stopped"})
        await asyncio.wait_for(entered.get(), 4)
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()
        first, again = observed(rig, "queued")
        assert (again["inputId"], again["attempt"]) == (first["inputId"], 2)
        assert {
            (row["inputId"], row["attempt"]): row["outcome"]
            for row in observed(rig, "input_settled")
        }[(first["inputId"], 1)] == "withdrawn"
        rig.wire.send({"type": "prompt", "id": "next", "message": "next"})
        (await asyncio.wait_for(entered.get(), 4)).set()
        await rig.harness.wait_for_idle()
        kept, direct = observed(rig, "consumed")[-2:]
        assert (kept["inputId"], kept["attempt"]) == (first["inputId"], 2)
        assert direct["requestId"] == "next"
        assert [row["outcome"] for row in observed(rig, "input_settled")[-2:]] == ["committed"] * 2


@pytest.mark.parametrize("queued", [False, True], ids=["direct", "next-turn"])
async def test_an_input_cancelled_as_it_starts_is_withdrawn_or_queued_again(tmp_path: Path, queued):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        if queued:
            await rig.harness.next_turn("later")
        entered = asyncio.Event()

        async def park(event, _ctx):
            if isinstance(event.message, UserMessage) and not entered.is_set():
                entered.set()
                await asyncio.Future()

        rig.harness.hooks.on("message_start", park)
        rig.wire.send({"type": "prompt", "id": "stopped", "message": "stopped"})
        await asyncio.wait_for(entered.wait(), 4)
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()
        assert not observed(rig, "stream_gap") and not observed(rig, "consumed")
        outcomes = {
            (row["inputId"], row["attempt"]): row["outcome"]
            for row in observed(rig, "input_settled")
        }
        direct = observed(rig, "prompt_started")[0]["input"]["inputId"]
        assert outcomes.pop((direct, 1)) == "withdrawn"
        attempts = [(row["inputId"], row["attempt"]) for row in observed(rig, "queued")]
        assert [attempt for _, attempt in attempts] == ([1, 2] if queued else [])
        assert outcomes == ({attempts[0]: "notAdmitted"} if queued else {})
        await prompt(rig, "next", "next")
        kept = [(row["inputId"], row["attempt"]) for row in observed(rig, "consumed")]
        assert kept[:-1] == attempts[1:], "the queued one goes ahead of the next prompt, once"


async def test_a_notice_turn_after_a_refused_turn_has_its_own_request(tmp_path: Path):
    from aelix_agent_core.harness.inbox import Notice

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        rig.harness.hold_turns("a host holds the turns")
        rig.harness._action_send_message("triggered", trigger_turn=True)
        await asyncio.gather(*rig.harness._pending_tasks, return_exceptions=True)
        rig.harness.hold_turns(None)
        await rig.harness.steer("a line")
        assert rig.harness.post_notice(Notice("n-1", "aelix.test", "a job ended"))
        assert (await rig.harness.prompt_notices()).started
        assert [(row["route"], row.get("reason")) for row in observed(rig, "consumed")] == [
            ("prompt", "noModelRequest"),
            ("steer", None),
        ]


async def test_a_cancelled_notice_turn_is_aborted(tmp_path: Path):
    from aelix_agent_core.harness.inbox import Notice

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered = asyncio.Event()

        async def hold(_event, _ctx):
            entered.set()
            await asyncio.Future()

        rig.harness.hooks.on("before_agent_start", hold)
        assert rig.harness.post_notice(Notice("n-1", "aelix.test", "a job ended"))
        task = asyncio.create_task(rig.harness.prompt_notices())
        await asyncio.wait_for(entered.wait(), 4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [row["outcome"] for row in observed(rig, "prompt_settled")] == ["aborted"]


async def test_a_host_that_stores_messages_itself_ends_the_epoch(tmp_path: Path, monkeypatch):
    from aelix_agent_core.harness import core

    persisted = []

    class PersistenceHost(core.AgentHarness):
        async def _persist_observed_message(self, message, answered, *, notice, tracked, replaced):
            persisted.append(message.role)
            return await super()._persist_observed_message(
                message, answered, notice=notice, tracked=tracked, replaced=replaced
            )

    monkeypatch.setattr(core, "AgentHarness", PersistenceHost)
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        await prompt(rig, "own", "own")
        assert persisted == ["user", "assistant"]
        assert [row["reason"] for row in observed(rig, "stream_gap")] == ["unverifiable"]
        assert not observed(rig, "consumed") and not observed(rig, "input_settled")


async def test_a_disposal_ends_the_epoch_before_its_shutdown_handlers(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        seen = []
        rig.harness.hooks.on(
            "session_shutdown",
            lambda *_: seen.append([row["reason"] for row in observed(rig, "stream_gap")]),
        )
        await rig.runtime.dispose()
        assert seen == [["bindingChanged"]]
