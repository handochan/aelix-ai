"""Native input observation over the CLI control and event wire."""

import asyncio
import contextlib
import inspect
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from aelix_agent_core import runtime as runtime_module
from aelix_agent_core.harness import core
from aelix_agent_core.harness.core import AgentHarness, AgentHarnessOptions, TranscriptOutcome
from aelix_agent_core.harness.hooks import (
    ContextResult,
    MessageEndEventResult,
    SessionBeforeForkResult,
    SessionBeforeSwitchResult,
)
from aelix_agent_core.harness.inbox import Notice
from aelix_agent_core.runtime.agent_session_runtime import AgentSessionRuntime
from aelix_ai.messages import AssistantMessage, TextContent, ToolCallContent, UserMessage
from aelix_ai.streaming import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantStartEvent,
    Model,
    TextDeltaEvent,
)
from aelix_coding_agent.rpc.control_transcript import TranscriptService

from tests.rpc.control_v1 import rigs
from tests.rpc.test_rpc_real_child import RpcChild

pytestmark = pytest.mark.usefixtures("rig_env")
rig_env = rigs.rig_env


async def enable(rig, request_id="enable"):
    reply = await rigs.request(rig.wire, request_id, "inputs/observe", {"enabled": True})
    assert reply["success"], reply
    return reply["data"]


def observed(rig, event):
    return [
        row
        for row in rig.wire.records
        if row.get("event") == event and row["type"] == "aelix_input"
    ]


async def prompt(rig, request_id, message, **kwargs):
    rig.wire.send({"type": "prompt", "id": request_id, "message": message, **kwargs})
    assert (await rig.wire.response(request_id))["success"]
    await rig.harness.wait_for_idle()


@pytest.mark.parametrize(
    "scenario",
    ["repeat", "body_changed", "pass_through", "reordered", "prefix_reordered", "one_added"],
)
async def test_placement_and_active_join(tmp_path: Path, scenario: str):
    async with rigs.open_rig("full", tmp_path) as rig:
        hello = await enable(rig)
        if scenario == "prefix_reordered":
            await rig.harness.session.append_message(
                AssistantMessage(content=[TextContent(text="prior answer")], stop_reason="stop")
            )

        def reduce(event, _):
            if isinstance(event.message, UserMessage):
                return MessageEndEventResult(
                    message=UserMessage(content=[TextContent(text="admitted")])
                )
            return None

        def context(event, _):
            messages = list(event.messages)
            if scenario == "body_changed":
                messages[-1] = UserMessage(content=[TextContent(text="request only")])
            if scenario == "reordered":
                messages.insert(0, messages.pop())
            if scenario == "prefix_reordered":
                messages[0], messages[1] = messages[1], messages[0]
            if scenario == "one_added":
                messages.append(UserMessage(content=[TextContent(text="a reminder")]))
            return ContextResult(messages=messages)

        rig.harness.hooks.on("message_end", reduce)
        if scenario != "repeat":
            rig.harness.hooks.on("context", context)
        await prompt(rig, "direct", "same", streamingBehavior="steer")
        if scenario == "repeat":
            await prompt(rig, "repeated", "same")
        consumed = observed(rig, "consumed")
        settled = observed(rig, "input_settled")
        count = 2 if scenario == "repeat" else 1
        assert [(row["turnIndex"], row["inputIndex"]) for row in consumed] == [(1, 1)] * count
        ledger = rig.harness._input_observation
        assert not ledger._records and ledger._bytes == 0, "a settled input holds no budget"
        assert len(consumed) == len(settled) == count
        assert len({row["inputId"] for row in consumed}) == count
        assert consumed[0]["requestId"] == "direct"
        assert consumed[0]["route"] == "prompt"
        assert consumed[0]["bindingId"] == hello["bindingId"]
        if scenario in ("repeat", "pass_through"):
            assert all(row["message"]["content"][0]["text"] == "admitted" for row in consumed)
        else:
            assert consumed[0]["reason"] == "contextMismatch"
            assert "message" not in consumed[0]
        assistant = next(
            row
            for row in rig.wire.records
            if row["type"] == "message_start" and row["message"]["role"] == "assistant"
        )
        assert rig.wire.records.index(consumed[0]) < rig.wire.records.index(assistant)
        assert all(row["outcome"] == "committed" for row in settled)
        page = await rigs.request(rig.wire, "page", "transcript/list", {})
        for row in settled:
            entry = next(e for e in page["data"]["entries"] if e["entryId"] == row["entryId"])
            assert entry["sequence"] == row["sequence"]
            assert entry["parentEntryId"] == row["parentEntryId"]
            assert entry["message"]["content"][0]["text"] == "admitted"


async def test_disabled_extension_preserves_embedding_calls():
    calls = []

    class Host(AgentHarness):
        async def steer(self, text, *, images=None, final=False):
            calls.append(("steer", text))
            await super().steer(text, images=images, final=final)

        async def follow_up(self, text, *, images=None):
            calls.append(("follow_up", text))
            await super().follow_up(text, images=images)

        async def prompt(
            self, text, *, images=None, source="interactive", on_accept=None, _refused_by=None
        ):
            calls.append(("prompt", text))
            return []

    host = Host(AgentHarnessOptions(model=Model(id="fixture", api="anthropic")))
    host._action_send_user_message("one", deliver_as="steer")
    host._action_send_user_message("two", deliver_as="follow_up")
    host._action_send_message("three", trigger_turn=True)
    await asyncio.gather(*host._pending_tasks)
    assert calls == [("steer", "one"), ("follow_up", "two"), ("prompt", "three")]
    assert len(host._steering_queue._messages) == len(host._follow_up_queue._messages) == 1
    assert tuple(inspect.signature(TranscriptOutcome).parameters) == (
        "status",
        "stored",
        "replaced",
    )
    for name in ("steer", "follow_up", "prompt"):
        assert inspect.signature(getattr(AgentHarness, name)).parameters.keys() == (
            inspect.signature(getattr(Host, name)).parameters.keys()
        )


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
async def test_observation_preserves_public_host_input_dispatch(
    tmp_path: Path, monkeypatch, enabled
):
    calls = []

    class Host(AgentHarness):
        async def steer(self, text, *, images=None, final=False):
            calls.append(("steer", text))
            await super().steer(f"host: {text}", images=images, final=final)
            if text == "wire-steer":
                await super().steer("host's separate input")

        async def follow_up(self, text, *, images=None):
            calls.append(("followUp", text))
            await super().follow_up(f"host: {text}", images=images)

        async def prompt(
            self, text, *, images=None, source="interactive", on_accept=None, _refused_by=None
        ):
            calls.append(("prompt", text))
            return await super().prompt(
                f"host: {text}",
                images=images,
                source=source,
                on_accept=on_accept,
                _refused_by=_refused_by,
            )

    monkeypatch.setattr(core, "AgentHarness", Host)
    async with rigs.open_rig("full", tmp_path) as rig:
        if enabled:
            await enable(rig)
        for command in ("steer", "follow_up"):
            text = f"wire-{command}"
            rig.wire.send({"type": command, "id": text, "message": text})
            assert (await rig.wire.response(text))["success"]
            rig.harness._action_send_user_message(f"extension-{command}", deliver_as=command)
            await asyncio.gather(*rig.harness._pending_tasks)

        def texts(queue):
            return [message.content[0].text for message in queue._messages]

        assert texts(rig.harness._steering_queue) == [
            "host: wire-steer",
            "host's separate input",
            "host: extension-steer",
        ]
        assert texts(rig.harness._follow_up_queue) == [
            "host: wire-follow_up",
            "host: extension-follow_up",
        ]
        await prompt(rig, "wire-prompt", "wire-prompt")
        rig.harness._action_send_message("extension-prompt", trigger_turn=True)
        await asyncio.gather(*rig.harness._pending_tasks)
        assert calls == [
            ("steer", "wire-steer"),
            ("steer", "extension-steer"),
            ("followUp", "wire-follow_up"),
            ("followUp", "extension-follow_up"),
            ("prompt", "wire-prompt"),
            ("prompt", "extension-prompt"),
        ]
        assert not observed(rig, "queued")
        assert not observed(rig, "consumed")
        assert [r["reason"] for r in observed(rig, "stream_gap")] == (
            ["unverifiable"] if enabled else []
        )


@pytest.mark.parametrize(
    "missing", [AttributeError, RuntimeError, None], ids=["legacy", "raising", "rejecting"]
)
async def test_rejected_enable_leaves_classic_input_unobserved(
    tmp_path: Path, monkeypatch, missing
):
    """A runtime that has no fence, or whose lookup of it raises, does not support the method; the
    rest of RPC works. One that has a fence and refuses it leaves nothing attached."""

    make_runtime = runtime_module.create_agent_session_runtime
    reject = True

    class HostRuntime:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        async def set_transcript_observer(self, install, retire):
            await self.wrapped.set_transcript_observer(install, retire)

        def __getattr__(self, name):
            if name == "_set_input_observation_fence":
                if missing is not None:
                    raise missing(name)
                return self._set_fence
            return getattr(self.wrapped, name)

        def _set_fence(self, fence):
            self.wrapped._set_input_observation_fence(fence)
            if fence is not None and reject:
                fence()
                raise ValueError("host rejected fence")

    async def factory(*args, **kwargs):
        return HostRuntime(await make_runtime(*args, **kwargs))

    monkeypatch.setattr(runtime_module, "create_agent_session_runtime", factory)
    async with rigs.open_rig("full", tmp_path) as rig:
        caps = (await rigs.request(rig.wire, "caps", "capabilities", {}))["data"]["methods"]
        reply = await rigs.request(rig.wire, "rejected", "inputs/observe", {"enabled": True})
        assert not reply["success"]
        rig.wire.send({"type": "steer", "id": "classic", "message": "classic"})
        assert (await rig.wire.response("classic"))["success"]
        assert not any(r["type"] == "aelix_input" for r in rig.wire.records)
        assert rig.harness._input_observation is None
        assert rig.harness.session.get_storage()._input_replayed is None
        assert rig.runtime.wrapped._transcript_fence is None
        assert "transcript/list" in caps
        assert ("inputs/observe" in caps) is (missing is None)
        if missing is None:
            await prompt(rig, "drain", "drain")
            reject = False
            epoch = await enable(rig)
            await prompt(rig, "observed", "observed")
            (started,) = observed(rig, "prompt_started")
            ack = next(r for r in rig.wire.records if r.get("id") == "enable")
            assert rig.wire.records.index(ack) < rig.wire.records.index(started)
            assert started["seq"] == 1 and started["subscriptionId"] == epoch["subscriptionId"]


async def test_transcript_service_accepts_two_argument_runtime_installer():
    calls = []

    class LegacyRuntime:
        async def set_transcript_observer(self, install, retire):
            calls.append((install, retire))

    runtime = LegacyRuntime()
    service = TranscriptService(runtime, lambda *_: None)
    await service.start()
    assert calls == [(service.install, service.unbind)]
    assert inspect.signature(AgentSessionRuntime.set_transcript_observer).parameters.keys() == (
        inspect.signature(LegacyRuntime.set_transcript_observer).parameters.keys()
    )


async def test_direct_runtime_fences_at_transition_entry(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        seen = []

        def veto(*_):
            seen.extend(row["reason"] for row in observed(rig, "stream_gap"))
            return SessionBeforeSwitchResult(cancel=True)

        rig.harness.hooks.on("session_before_switch", veto)
        assert (await rig.runtime.new_session()).cancelled
        assert seen == ["bindingChanged"]


async def test_discovery_repeat_disable_and_rebind(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        capabilities = await rigs.request(rig.wire, "capabilities", "capabilities", {})
        assert "inputs/observe" in capabilities["data"]["methods"]
        await prompt(rig, "opt-out", "classic")
        assert not observed(rig, "prompt_started")
        epoch = await enable(rig)
        assert await enable(rig, "repeat-enable") == epoch
        await prompt(rig, "opt-in", "observed")
        assert observed(rig, "prompt_started")[0]["seq"] == 1
        rig.wire.send({"type": "new_session", "id": "swap"})
        assert (await rig.wire.response("swap"))["success"]
        (gap,) = observed(rig, "stream_gap")
        assert gap["reason"] == "bindingChanged"
        assert gap["subscriptionId"] == epoch["subscriptionId"]
        fresh = await enable(rig, "fresh-enable")
        assert fresh["bindingId"] != epoch["bindingId"]
        assert fresh["subscriptionId"] != epoch["subscriptionId"]
        service = rig.runtime._transcript_retire.__self__
        assert service._input_fence is not None
        disabled = await rigs.request(rig.wire, "disable", "inputs/observe", {"enabled": False})
        assert service._input_fence is None and rig.runtime._transcript_fence is None
        assert disabled["data"] == {"enabled": False, "bindingId": None, "subscriptionId": None}


@pytest.mark.parametrize("route", ["steer", "followUp"])
@pytest.mark.parametrize("queue_fault", [False, True])
async def test_busy_route_is_observed_at_the_actual_enqueue(tmp_path: Path, route, queue_fault):
    async with rigs.open_rig("turn", tmp_path) as rig:
        # The turn rig begins held, so end its baseline turn before enabling.
        rig.gate.set()
        await rig.harness.wait_for_idle()
        await enable(rig)
        rig.gate.clear()
        wire = rig.wire
        wire.send({"type": "prompt", "id": "first", "message": "initial"})
        assert (await wire.response("first"))["success"]
        await _first_placement(rig)

        async def fail_queue_update(_event, _ctx):
            if queue_fault:
                raise RuntimeError("fixture hook refused")

        rig.harness.hooks.on("queue_update", fail_queue_update)
        wire.send({"type": "prompt", "id": "busy", "message": "queued", "streamingBehavior": route})
        reply = await wire.response("busy")
        assert reply["success"] is not queue_fault
        (queued,) = observed(rig, "queued")
        assert queued["route"] == route and queued["requestId"] == "busy"
        assert rig.wire.records.index(queued) < rig.wire.records.index(reply)
        assert [f.get("requestId") for f in observed(rig, "consumed")] == ["first"]
        rig.gate.set()
        await rig.harness.wait_for_idle()
        direct, pending = observed(rig, "consumed")
        (marker,) = observed(rig, "prompt_settled")
        assert direct["turnIndex"] == 1 and pending["turnIndex"] == 2
        assert direct["inputIndex"] == 1 and pending["inputIndex"] == 2
        assert direct["queuedPromptId"] is None
        assert pending["queuedPromptId"] == queued["queuedPromptId"]
        assert pending["inputId"] == queued["inputId"]
        assert pending["consumedPromptId"] == queued["queuedPromptId"] == marker["promptId"]


@pytest.mark.parametrize(("command", "route"), [("steer", "steer"), ("follow_up", "followUp")])
async def test_a_queue_command_keeps_its_source_and_request_id(tmp_path: Path, command, route):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        rig.wire.send({"type": command, "id": "wire", "message": "queued"})
        assert (await rig.wire.response("wire"))["success"]
        (queued,) = observed(rig, "queued")
        assert (queued["source"], queued["route"], queued.get("requestId")) == (
            "rpc",
            route,
            "wire",
        )


async def _first_placement(rig):
    async with asyncio.timeout(4):
        return await rig.wire.record(lambda row: row.get("event") == "consumed")


@pytest.mark.parametrize(
    "mode", ["prefix", "extension-steer", "extension-follow-up", "transform-plus-send"]
)
async def test_source_collision_keeps_occurrence_origins(tmp_path: Path, mode):
    from aelix_agent_core.harness.hooks import BeforeAgentStartResult, InputTransform

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        shared = UserMessage(content=[TextContent(text="same")])

        async def prefix(_event, _ctx):
            if mode == "prefix":
                return BeforeAgentStartResult(messages=[shared, shared])
            if mode in ("extension-steer", "extension-follow-up"):
                route = "steer" if mode == "extension-steer" else "follow_up"
                rig.harness._action_send_user_message("same", deliver_as=route)
                await rig.wire.record(lambda row: row.get("event") == "queued")
            return None

        async def transform(_event, _ctx):
            if mode == "transform-plus-send":
                rig.harness._action_send_user_message("same")
                return InputTransform(text="same")
            return None

        rig.harness.hooks.on("input", transform)
        rig.harness.hooks.on("before_agent_start", prefix)
        await prompt(rig, "composer", "same" if mode != "transform-plus-send" else "original")
        consumed = observed(rig, "consumed")
        expected = {
            "prefix": [("extension", "prefix"), ("extension", "prefix"), ("rpc", "prompt")],
            "extension-steer": [("rpc", "prompt"), ("extension", "steer")],
            "extension-follow-up": [("rpc", "prompt"), ("extension", "followUp")],
            "transform-plus-send": [("extension", "nextTurn"), ("rpc", "prompt")],
        }
        assert [(row["source"], row["route"]) for row in consumed] == expected[mode]
        assert len({row["inputId"] for row in consumed}) == len(consumed)
        assert all(row["placement"] == "available" for row in consumed)
        assert [row.get("requestId") for row in consumed].count("composer") == 1
        assert all(row["message"]["content"][0]["text"] == "same" for row in consumed)


_DECIDED = {
    "before-drain": {"direct": "withdrawn", "one": "withdrawn"},
    "after-drain": {"direct": "committed", "one": "withdrawn"},
    "after-an-answer": {"direct": "committed", "one": "committed", "two": "withdrawn"},
    "plain-before-drain": {"direct": "committed", "one": "withdrawn"},
    "plain-after-drain": {"direct": "committed", "one": "committed"},
}


@pytest.mark.parametrize("answer", ["waiting", "opened", "streaming"])
@pytest.mark.parametrize("case", list(_DECIDED))
async def test_abort_decides_queued_and_admitted_occurrences(
    tmp_path: Path, case: str, answer: str
):
    """A host tells the cancels apart, whatever the model call that is cut had sent: nothing at all,
    an open response with no token yet (every shipped adapter opens it so), or some tokens."""

    outcomes = _DECIDED[case]
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        entered: asyncio.Queue[None] = asyncio.Queue()
        release = asyncio.Event()

        async def stream(*_):
            if answer != "waiting":
                yield AssistantStartEvent(partial=AssistantMessage(content=[]))
            if answer == "streaming":
                part = AssistantMessage(content=[TextContent(text="part")])
                yield TextDeltaEvent(delta="part", partial=part)
            entered.put_nowait(None)
            await release.wait()
            release.clear()
            call = AssistantMessage(
                content=[ToolCallContent("c", "ls", {"path": "."})], stop_reason="toolUse"
            )
            yield AssistantDoneEvent(reason="toolUse", message=call)

        async def send(kind, name):
            rig.wire.send({"type": kind, "id": name, "message": name})
            assert (await rig.wire.response(name))["success"]

        async def answered():
            release.set()
            await asyncio.wait_for(entered.get(), 4)

        rig.harness._options.stream_fn = stream
        await send("prompt", "direct")
        await asyncio.wait_for(entered.get(), 4)
        await send("steer", "one")
        drained = not case.endswith("before-drain")
        if drained:
            await answered()
        if case == "after-an-answer":
            await answered()
            await send("steer", "two")
        if case.startswith("plain"):
            await rig.harness.abort()
        else:
            rig.wire.send({"type": "abort", "id": "abort"})
            assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()

        rows = [row for row in rig.wire.records if row["type"] == "aelix_input"]
        slots = [
            row.get("input", row) for row in rows if row["event"] in ("prompt_started", "queued")
        ]
        names = {slot["inputId"]: slot["requestId"] for slot in slots}
        settled = observed(rig, "input_settled")
        assert {names[row["inputId"]]: row["outcome"] for row in settled} == outcomes
        assert [row["requestId"] for row in observed(rig, "consumed")] == ["direct", "one"][
            : 1 + drained
        ]
        assert (rows[-1]["event"], rows[-1]["outcome"]) == ("prompt_settled", "aborted")
        frames = [
            row["type"]
            for row in rig.wire.records
            if row["type"].startswith("message_") and row["message"]["role"] == "assistant"
        ]
        cut = frames.count("message_start") - frames.count("message_end")
        assert cut == (answer != "waiting"), "the cut answer has no message_end"
        page = await rigs.request(rig.wire, "page", "transcript/list", {})
        users = [e["message"] for e in page["data"]["entries"] if e["message"]["role"] == "user"]
        assert [user["content"][0]["text"] for user in users[1:]] == [
            name for name, outcome in outcomes.items() if outcome == "committed"
        ]


@dataclass(frozen=True)
class _LookAlike:
    """What an extension may return for a message: the reducer asks for the role only."""

    role: str
    content: list
    stop_reason: str
    timestamp: float | None = None
    usage: dict | None = None
    error_message: str | None = None


@pytest.mark.parametrize("role", ["assistant", "user"])
async def test_a_message_a_hook_replaced_with_a_class_of_its_own(tmp_path: Path, role: str):
    """FAILS on 1b947751. ``message_end`` hooks may return any object with the role. The harness
    keeps an answer like that as any other, so its claim settles. The body of an input like that
    cannot be proved, so the epoch ends: the input was reported ``notAdmitted``, and stored."""

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)

        def rewrite(event, _):
            if event.message.role != role:
                return None
            text = [TextContent(text="[masked]")]
            return MessageEndEventResult(
                message=_LookAlike(role=role, content=text, stop_reason="stop")
            )

        rig.harness.hooks.on("message_end", rewrite)
        await prompt(rig, "replaced", "ask")
        assert "[masked]" in Path(rig.harness.session_file).read_text(encoding="utf-8")
        ended = [
            (row["event"], row.get("outcome") or row["reason"])
            for row in rig.wire.records
            if row["type"] == "aelix_input"
            and row["event"] in ("input_settled", "prompt_settled", "stream_gap")
        ]
        assert ended == (
            [("input_settled", "committed"), ("prompt_settled", "complete")]
            if role == "assistant"
            else [("stream_gap", "unverifiable")]
        )


@pytest.mark.parametrize("written", [False, True], ids=["no-row", "row"])
async def test_a_cancel_while_the_answer_is_stored_ends_the_epoch(tmp_path: Path, written: bool):
    """The one cut the host could not tell: live state took the answer, and the cancel landed in its
    append, so its ``message_end`` never came."""

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        session = rig.harness.session
        append = session.append_message_receipt
        storing = asyncio.Event()

        async def hold(message):
            if written or isinstance(message, UserMessage):
                receipt = await append(message)
            if isinstance(message, UserMessage):
                return receipt
            storing.set()
            return await asyncio.Future()

        session.append_message_receipt = hold
        rig.wire.send({"type": "prompt", "id": "cut", "message": "cut"})
        await asyncio.wait_for(storing.wait(), 4)
        session.append_message_receipt = append
        rig.wire.send({"type": "abort", "id": "abort"})
        assert (await rig.wire.response("abort"))["success"]
        await rig.harness.wait_for_idle()

        def answers(messages):
            return [m["content"] for m in messages if m["role"] == "assistant" and m["content"]]

        rig.wire.send({"type": "get_messages", "id": "live"})
        live = (await rig.wire.response("live"))["data"]["messages"]
        assert [content[0]["text"] for content in answers(live)] == ["ok"]
        page = await rigs.request(rig.wire, "page", "transcript/list", {})
        assert len(answers([e["message"] for e in page["data"]["entries"]])) == written
        assert not [
            row
            for row in rig.wire.records
            if row["type"] == "message_end" and row["message"]["role"] == "assistant"
        ]
        assert [row["reason"] for row in observed(rig, "stream_gap")] == ["unverifiable"]
        assert not observed(rig, "input_settled") and not observed(rig, "prompt_settled")
        await enable(rig, "fresh")
        await prompt(rig, "next", "next")
        assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"


@pytest.mark.parametrize(
    ("sent", "kept", "outcome"), [("stop", "error", "failed"), ("error", "stop", "complete")]
)
async def test_the_marker_reads_the_answer_its_hooks_left(
    tmp_path: Path, sent: str, kept: str, outcome: str
):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)

        async def stream(*_):
            message = AssistantMessage(content=[TextContent(text="answer")], stop_reason=sent)
            if sent == "error":
                yield AssistantErrorEvent(reason="error", error=message)
            else:
                yield AssistantDoneEvent(reason="stop", message=message)

        def rewrite(event, _):
            if isinstance(event.message, AssistantMessage):
                return MessageEndEventResult(message=replace(event.message, stop_reason=kept))
            return None

        rig.harness._options.stream_fn = stream
        rig.harness.hooks.on("message_end", rewrite)
        await prompt(rig, "hooked", "hooked")
        (turn_end,) = (row for row in rig.wire.records if row["type"] == "turn_end")
        assert turn_end["message"]["stop_reason"] == kept
        assert [row["outcome"] for row in observed(rig, "prompt_settled")] == [outcome]


@pytest.mark.parametrize("kind", ["disabled-busy", "enabled-busy", "occupied", "malformed"])
async def test_configuration_preserves_stable_epoch_and_bounded_errors(tmp_path: Path, kind):
    async with rigs.open_rig("full", tmp_path) as rig:
        wire = rig.wire
        caps = await rigs.request(wire, "caps", "capabilities", {})
        assert "inputs/observe" in caps["data"]["methods"]
        enabled = kind == "enabled-busy"
        epoch = await enable(rig) if enabled else None
        if kind.endswith("busy"):
            rig.gate.clear()
            wire.send({"type": "prompt", "id": "busy", "message": "hold"})
            assert (await wire.response("busy"))["success"]
            if enabled:
                assert await enable(rig, "repeated-busy") == epoch
            reply = await rigs.request(wire, "change", "inputs/observe", {"enabled": not enabled})
            rig.gate.set()
            await rig.harness.wait_for_idle()
            assert reply["error"] == "Input observation requires an idle binding with empty queues"
            events = [row for row in wire.records if row["type"] == "aelix_input"]
            assert [row["event"] for row in events] == (
                ["prompt_started", "consumed", "input_settled", "prompt_settled"] if enabled else []
            ), "a refused disable leaves the epoch and its running claim alone"
            if enabled:
                assert await enable(rig, "still-on") == epoch
        elif kind == "occupied":
            await rig.harness.next_turn("queued while off")
            reply = await rigs.request(wire, "change", "inputs/observe", {"enabled": True})
            assert reply["error"] == "Input observation requires an idle binding with empty queues"
            assert not observed(rig, "queued")
        else:
            for bad_id in ("", "a" * 1023, chr(0xD800), 42):
                start = len(wire.records)
                wire.send(
                    {
                        "type": "aelix_control",
                        "id": bad_id,
                        "method": "inputs/observe",
                        "params": {"enabled": True},
                    }
                )
                row = await wire.record(
                    lambda r, start=start: (
                        r.get("error") == "Invalid input observation request ID"
                        and any(r is other for other in wire.records[start:])
                    )
                )
                assert "id" not in row
            for index, params in enumerate(
                (None, [], {}, {"enabled": 1}, {"enabled": True, "x": 0})
            ):
                reply = await rigs.request(wire, f"bad-{index}", "inputs/observe", params)
                assert reply["error"] == "Invalid input observation params"
            await enable(rig)
            classic_id = "classic" * 150
            await prompt(rig, classic_id, "legacy overbounded correlation is allowed")
            (row,) = observed(rig, "consumed")
            assert row["source"] == "rpc" and "requestId" not in row


async def test_record_budget_gap_keeps_classic_queue_delivery(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        for index in range(129):
            await rig.harness.next_turn(f"line {index}")
        (gap,) = observed(rig, "stream_gap")
        assert gap["seq"] == 129 and gap["reason"] == "budgetExceeded"
        assert len(observed(rig, "queued")) == 128
        assert len(rig.harness._next_turn_queue) == 129
        await prompt(rig, "after-gap", "keep going")
        assert not observed(rig, "prompt_started")
        fresh = await enable(rig, "fresh")
        assert fresh["subscriptionId"] != gap["subscriptionId"]


async def test_budget_accounts_for_container_growth_at_enqueue(tmp_path: Path, monkeypatch):
    from aelix_agent_core.harness import _input_observation

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        harness = rig.harness
        for _ in range(4):
            await harness.steer("seed")
        ledger = harness._input_observation
        charge = getattr(ledger, "_retained_bytes", ledger._bytes)
        limit = charge + _input_observation._RECORD_BYTES
        monkeypatch.setattr(_input_observation, "RETAINED_BYTES", limit)

        await harness.steer("grows the ledger")
        assert [row["reason"] for row in observed(rig, "stream_gap")] == ["budgetExceeded"]
        assert len(observed(rig, "queued")) == 4
        assert len(harness._steering_queue._messages) == 5


async def test_enable_acknowledgement_precedes_first_pipelined_claim(tmp_path: Path):
    async with rigs.open_rig("full", tmp_path) as rig:
        wire = rig.wire
        wire.send(
            {
                "type": "aelix_control",
                "id": "enable",
                "method": "inputs/observe",
                "params": {"enabled": True},
            },
            {"type": "prompt", "id": "prompt", "message": "sent with enable"},
        )
        ack = await wire.response("enable")
        assert ack["success"], ack
        assert (await wire.response("prompt"))["success"]
        await rig.harness.wait_for_idle()
        (claim,) = observed(rig, "prompt_started")
        (marker,) = observed(rig, "prompt_settled")
        assert claim["seq"] == 1 and claim["subscriptionId"] == ack["data"]["subscriptionId"]
        assert wire.records.index(ack) < wire.records.index(claim) < wire.records.index(marker)


@pytest.mark.parametrize("vetoed", [False, True], ids=["copied", "vetoed"])
async def test_a_clone_during_a_turn_retires_the_epoch_before_the_lines_come_back(
    tmp_path: Path, vetoed: bool
):
    """#854 settles the running turn and gives its queued lines back before it copies the branch;
    a vetoed copy leaves the turn running. The epoch ends at the request in both, once, and no
    ledger stays attached to the harness, the storage or the runtime."""

    async with rigs.open_rig("full", tmp_path) as rig:
        epoch = await enable(rig)
        rig.gate.clear()
        rig.wire.send({"type": "prompt", "id": "running", "message": "running"})
        assert (await rig.wire.response("running"))["success"]
        await _first_placement(rig)
        rig.wire.send({"type": "steer", "id": "line", "message": "a queued line"})
        assert (await rig.wire.response("line"))["success"]
        old = rig.harness
        storage = old.session.get_storage()
        if vetoed:
            old.hooks.on("session_before_fork", lambda *_: SessionBeforeForkResult(cancel=True))
        rig.wire.send({"type": "clone", "id": "clone"})
        reply = await rig.wire.response("clone")
        assert reply["success"] and reply["data"]["cancelled"] is vetoed, reply
        (gap,) = observed(rig, "stream_gap")
        assert gap["reason"] == "bindingChanged"
        assert gap["subscriptionId"] == epoch["subscriptionId"]
        events = [row for row in rig.wire.records if row["type"] == "aelix_input"]
        assert events[-1] is gap, "nothing of the retired epoch follows its gap"
        assert old._input_observation is None and storage._input_replayed is None
        assert rig.runtime._transcript_fence is None
        returned = [row for row in rig.wire.records if row["type"] == "input_withdrawn"]
        if vetoed:
            assert returned == [] and old.phase == "turn" and rig.runtime.harness is old
            busy = await rigs.request(rig.wire, "busy", "inputs/observe", {"enabled": True})
            assert busy["error"] == "Input observation requires an idle binding with empty queues"
        else:
            assert rig.wire.records.index(gap) < rig.wire.records.index(returned[0])
            assert rig.runtime.harness is not old
        rig.gate.set()
        await rig.runtime.harness.wait_for_idle()
        fresh = await enable(rig, "fresh")
        assert fresh["subscriptionId"] != epoch["subscriptionId"]
        assert (fresh["bindingId"] == epoch["bindingId"]) is vetoed
        rig.wire.send({"type": "prompt", "id": "after", "message": "after"})
        assert (await rig.wire.response("after"))["success"]
        await rig.runtime.harness.wait_for_idle()
        assert [row["requestId"] for row in observed(rig, "consumed")] == ["running", "after"]
        assert observed(rig, "input_settled")[-1]["outcome"] == "committed"


@pytest.mark.parametrize("change", ["fork", "switch_session", "sessions/branch"])
async def test_a_change_refused_for_its_parameters_ends_the_epoch(tmp_path: Path, change: str):
    command = {
        "fork": {"type": "fork", "entryId": "no-such-entry"},
        "switch_session": {"type": "switch_session", "sessionPath": str(tmp_path / "none.jsonl")},
        "sessions/branch": {"type": "aelix_control", "method": change, "params": {"entryId": "x"}},
    }[change]
    async with rigs.open_rig("full", tmp_path) as rig:
        epoch = await enable(rig)
        rig.wire.send({**command, "id": "change"})
        assert not (await rig.wire.response("change"))["success"]
        assert rig.runtime.harness is rig.harness
        assert [row["reason"] for row in observed(rig, "stream_gap")] == ["bindingChanged"]
        assert (await enable(rig, "fresh"))["bindingId"] == epoch["bindingId"]


async def test_a_running_children_resume_refuses_a_change_and_holds_the_epoch(tmp_path: Path):
    """``children/resume`` (#836) holds the mutation lock and submits nothing to this session."""

    async with rigs.open_rig("full", tmp_path, setup="children") as rig:
        rig.wire.send(
            {
                "type": "aelix_control",
                "id": "resume",
                "method": "children/resume",
                "params": {"id": "child-session-1", "task": "hold"},
            }
        )
        async with asyncio.timeout(4):
            await rig.wire.record(lambda row: row.get("event") == "resume_entered")
        reply = await rigs.request(rig.wire, "change", "inputs/observe", {"enabled": True})
        assert reply["error"] == "Input observation requires an idle binding with empty queues"
        cancel = await rigs.request(rig.wire, "cancel", "commands/cancel", {"requestId": "resume"})
        assert cancel["success"], cancel
        await rig.wire.response("resume")
        await enable(rig)
        resumed = await rigs.request(
            rig.wire, "again", "children/resume", {"id": "child-session-1", "task": "go"}
        )
        assert resumed["success"], resumed
        assert not [row for row in rig.wire.records if row["type"] == "aelix_input"]
        await prompt(rig, "own", "own")
        assert observed(rig, "prompt_started")[0]["seq"] == 1


async def test_a_notice_turn_is_a_claim_and_keeps_its_answer(tmp_path: Path):
    """``children/notices`` answers ``placedInTurn`` (#857) with the observer on, and its turn is
    a ``notice`` claim whose queued steer is placed in it."""

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        rig.gate.clear()
        assert rig.harness.post_notice(Notice("n-1", "aelix.test", "a job ended"))
        rig.wire.send(
            {"type": "aelix_control", "id": "notices", "method": "children/notices", "params": {}}
        )
        async with asyncio.timeout(4):
            await rig.wire.record(
                lambda row: row["type"] == "message_start" and row["message"]["role"] == "assistant"
            )
        with rig.harness.watch_steering() as wake:
            rig.wire.send({"type": "steer", "id": "line", "message": "during the notice turn"})
            assert (await rig.wire.response("line"))["success"]
            assert wake.done(), "a queued steer still ends a parent's agent(wait) (#913)"
        rig.gate.set()
        reply = await rig.wire.response("notices")
        assert reply["success"], reply
        assert (reply["data"]["placed"], reply["data"]["placedInTurn"]) == (1, 1)
        (started,) = observed(rig, "prompt_started")
        assert started["promptKind"] == "notice" and "input" not in started
        (consumed,) = observed(rig, "consumed")
        assert (consumed["requestId"], consumed["turnIndex"]) == ("line", 2)
        (settled,) = observed(rig, "input_settled")
        assert settled["outcome"] == "committed"
        assert observed(rig, "prompt_settled")[0]["outcome"] == "complete"


async def test_a_steer_after_the_last_drain_is_consumed_by_the_next_prompt(tmp_path: Path):
    """The issue's third case: the turn has drained its queues for the last time and not ended."""

    async with rigs.open_rig("full", tmp_path) as rig:
        await enable(rig)
        ending, release = asyncio.Event(), asyncio.Event()

        async def hold(_event, _ctx):
            ending.set()
            await release.wait()

        rig.harness.hooks.on("agent_end", hold)
        rig.wire.send({"type": "prompt", "id": "first", "message": "first"})
        await asyncio.wait_for(ending.wait(), 4)
        rig.wire.send({"type": "steer", "id": "late", "message": "late"})
        assert (await rig.wire.response("late"))["success"]
        release.set()
        await rig.harness.wait_for_idle()
        (queued,) = observed(rig, "queued")
        (first,) = observed(rig, "prompt_settled")
        assert queued["queuedPromptId"] == first["promptId"]
        assert [row["requestId"] for row in observed(rig, "consumed")] == ["first"]
        assert [row["promptId"] for row in observed(rig, "input_settled")] == [first["promptId"]]
        await prompt(rig, "second", "second")
        direct, late = observed(rig, "consumed")[1:]
        assert (direct["requestId"], late["requestId"]) == ("second", "late")
        second = observed(rig, "prompt_started")[1]["promptId"]
        assert late["inputId"] == queued["inputId"]
        assert (late["queuedPromptId"], late["consumedPromptId"]) == (first["promptId"], second)
        assert [row["outcome"] for row in observed(rig, "input_settled")] == ["committed"] * 3


async def test_an_abort_of_an_open_response_is_settled_on_a_real_child(tmp_path: Path):
    """A real ``--mode rpc`` child and the shipped openai-completions adapter, over a loopback model:
    one answer, then an abort before the response opens, once it is open, and after a token."""

    stage = "answered"
    asked = asyncio.Event()

    def chunk(delta, finish=None):
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "m"}
        return b"data: " + json.dumps({**body, "choices": [choice]}).encode() + b"\n\n"

    async def serve(reader, writer):
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            head = await reader.readuntil(b"\r\n\r\n")
            length = re.search(rb"content-length: (\d+)", head, re.IGNORECASE)
            assert length is not None
            await reader.readexactly(int(length[1]))
            asked.set()
            if stage != "waiting":
                head = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close"
                writer.write(head + b"\r\n\r\n")
            if stage in ("streaming", "answered"):
                writer.write(chunk({"role": "assistant", "content": "part"}))
            if stage == "answered":
                writer.write(chunk({}, "stop") + b"data: [DONE]\n\n")
            else:
                await writer.drain()
                await reader.read()  # until the child hangs up
        writer.close()

    def reached(row):
        kind = {"opened": "message_start", "streaming": "message_update"}[stage]
        return row["type"] == kind and row["message"]["role"] == "assistant"

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        model = {"id": "m", "name": "m", "contextWindow": 128000, "maxTokens": 1000}
        provider = {"baseUrl": f"http://127.0.0.1:{port}/v1", "apiKey": "x", "models": [model]}
        provider["api"] = "openai-completions"
        (tmp_path / "agent").mkdir()
        (tmp_path / "agent" / "models.json").write_text(
            json.dumps({"providers": {"loop": provider}}), encoding="utf-8"
        )
        options = ("--offline", "--provider", "loop", "--model", "m", "--thinking", "off")
        child = await RpcChild.start(tmp_path, *options)
        try:
            enable = {"method": "inputs/observe", "params": {"enabled": True}}
            reply = await child.request("enable", type="aelix_control", **enable)
            assert reply["success"], (reply, child.stderr())
            seen = {}
            for stage in ("answered", "waiting", "opened", "streaming"):  # noqa: B007 — serve reads it
                asked.clear()
                at = len(child.events)
                assert (await child.request(f"p-{stage}", type="prompt", message=stage))["success"]
                if stage != "answered":
                    await asyncio.wait_for(asked.wait(), 60)
                    if stage != "waiting":
                        await child.event(reached, at)
                    await child.request(f"s-{stage}", type="steer", message="never drained")
                    assert (await child.request(f"a-{stage}", type="abort"))["success"]
                last = await child.event(
                    lambda row: row.get("event") in ("prompt_settled", "stream_gap"), at
                )
                assert last["event"] == "prompt_settled", (stage, last)
                rows = child.events[at:]
                seen[stage] = (
                    sum(row["type"] == "message_update" for row in rows) > 0,
                    [row.get("outcome") or row["event"] for row in rows if "subscriptionId" in row],
                )
            page = await child.request(
                "page", type="aelix_control", method="transcript/list", params={}
            )
        finally:
            await child.stop()
    cut = ["prompt_started", "consumed", "queued", "withdrawn", "withdrawn", "aborted"]
    assert seen == {
        "answered": (True, ["prompt_started", "consumed", "committed", "complete"]),
        "waiting": (False, cut),
        "opened": (False, cut),
        "streaming": (True, cut),
    }, child.stderr()
    assert [row["message"]["role"] for row in page["data"]["entries"]] == ["user", "assistant"]
