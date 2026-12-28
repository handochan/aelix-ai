"""#865 (ADR-0331) - the input ledger, its epoch and its fences, one rule at a time.

The wire tests drive these through ``--mode rpc``. Here each rule is called directly, for
the states a scenario passes too quickly to hold: the same object queued twice, a second
claim, a boundary the ledger cannot prove, a sink that refuses.
"""

from __future__ import annotations

import errno
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aelix_agent_core.harness import _input_observation as io
from aelix_agent_core.harness._input_observation import InputAttempt, InputObservation
from aelix_agent_core.session import JsonlSessionCreateOptions, JsonlSessionRepo, LocalFileSystem
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.rpc.control import RpcControlPlane
from aelix_coding_agent.rpc.control_inputs import BUSY, InputObservationService, _Epoch
from aelix_coding_agent.rpc.control_transcript import TranscriptService, request_id_valid


def _user(text: str) -> UserMessage:
    return UserMessage(content=[TextContent(text=text)])


class _Sink:
    """What a ledger emitted, with the answers its sink gives first."""

    def __init__(self, *refusals: str) -> None:
        self.rows: list[dict[str, Any]] = []
        self.refusals = list(refusals)
        self.ledger = InputObservation(
            self.emit, self.settle, lambda _wanted: None, request_id_valid
        )

    def emit(self, event: str, fields: dict[str, Any], body: bytes | None) -> str | None:
        self.rows.append({"event": event, **fields})
        return self.refusals.pop(0) if self.refusals and event == "input_settled" else None

    @staticmethod
    def settle(record: InputAttempt) -> dict[str, Any]:
        qualified = record.stored_matches and record.returnable
        return {"outcome": "committed" if qualified else "storageOnly", "entryId": record.entry_id}

    def of(self, event: str) -> list[dict[str, Any]]:
        return [row for row in self.rows if row["event"] == event]

    def admit(self, message: UserMessage, stream: str = "s1", position: int = 0) -> InputAttempt:
        self.ledger.select_slot(message, stream, position, None)
        self.ledger.admit(message, message, stream, notice=False, base_persistence=True)
        record = self.ledger.take_receipt_target(message)
        assert record is not None
        return record

    def answer(self, stop_reason: Any, *, sent: bool = True) -> None:
        """Live state takes an answer; ``sent``: its classic ``message_end`` goes out too."""

        message = AssistantMessage(stop_reason=stop_reason)
        self.ledger.admit(message, message, "a1", notice=False, base_persistence=True)
        if sent:
            self.ledger.after_classic_event(SimpleNamespace(type="message_end", message=message))


# --- origins ------------------------------------------------------------------


async def test_an_origin_belongs_to_its_method_and_is_taken_once() -> None:
    ledger = _Sink().ledger
    taken = []

    class Host:
        async def steer(self) -> None:
            taken.append(io.take_input_origin(ledger, "prompt", "native"))
            taken.append(io.take_input_origin(ledger, "steer", "native"))
            taken.append(io.take_input_origin(ledger, "steer", "native"))

    host = Host()
    await io.call_with_input_origin(ledger, "steer", "rpc", "r1", host, Host.steer, host.steer)
    assert taken == [("native", None), ("rpc", "r1"), ("native", None)]


def test_only_an_rpc_input_carries_a_request_id() -> None:
    sink = _Sink()
    sink.ledger.enqueue(_user("a"), "extension", "steer", "r1")
    sink.ledger.enqueue(_user("b"), "rpc", "steer", "r2")
    assert [row.get("requestId") for row in sink.of("queued")] == [None, "r2"]


# --- queues -------------------------------------------------------------------


def test_a_message_that_is_no_user_input_is_not_tracked() -> None:
    sink = _Sink()
    sink.ledger.enqueue(AssistantMessage(content=[]), "extension", "nextTurn")
    assert sink.rows == [] and not sink.ledger._records


def test_one_object_queued_twice_leaves_in_queue_order() -> None:
    sink = _Sink()
    shared = _user("same object")
    sink.ledger.enqueue(shared, "rpc", "steer", "first")
    sink.ledger.enqueue(shared, "rpc", "steer", "second")
    first, second = sink.of("queued")
    sink.ledger.remove([shared])
    (gone,) = sink.of("input_settled")
    assert (gone["inputId"], gone["promptId"], gone["outcome"]) == (
        first["inputId"],
        None,
        "withdrawn",
    ), "removed while idle: decided at once, by no claim"
    sink.ledger.remove([shared])
    assert sink.of("input_settled")[-1]["inputId"] == second["inputId"]
    assert not sink.ledger._records and sink.ledger._bytes == 0


def test_a_restored_attempt_goes_ahead_of_what_was_queued_since() -> None:
    sink = _Sink()
    shared = _user("same object")
    sink.ledger.enqueue(shared, "rpc", "nextTurn", "old")
    sink.ledger.start("prompt")
    sink.ledger.detach([shared])
    sink.ledger.enqueue(shared, "rpc", "steer", "new")
    sink.ledger.restore([shared])
    old, new, again = sink.of("queued")
    assert (again["inputId"], again["attempt"], again["requestId"]) == (old["inputId"], 2, "old")
    sink.ledger.detach([shared])
    assert sink.admit(shared).input_id == old["inputId"]
    sink.ledger.detach([shared])
    assert sink.admit(shared, "s2", 1).input_id == new["inputId"]


def test_a_restored_user_message_nobody_saw_ends_the_epoch() -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    sink.ledger.restore([AssistantMessage(content=[])])
    assert sink.ledger.active
    sink.ledger.restore([_user("from nowhere")])
    assert sink.rows[-1] == {"event": "stream_gap", "reason": "unverifiable"}


# --- claims -------------------------------------------------------------------


def test_a_second_claim_before_the_first_ends_is_unverifiable() -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    sink.ledger.start("prompt")
    assert sink.rows[-1] == {"event": "stream_gap", "reason": "unverifiable"}
    assert not sink.ledger.active


def test_each_claim_starts_with_no_outcome_of_the_one_before() -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    sink.ledger.set_outcome("complete")
    sink.ledger.release(settled=True)
    sink.ledger.start("prompt")
    sink.ledger.release(settled=True)
    assert [row["outcome"] for row in sink.of("prompt_settled")] == ["complete", "failed"]


@pytest.mark.parametrize(
    ("answers", "aborted", "outcome"),
    [
        (["stop"], False, "complete"),
        (["stop"], True, "complete"),
        (["error"], False, "failed"),
        (["error"], True, "aborted"),
        (["aborted"], True, "aborted"),
        ([], True, "aborted"),
        ([], False, "failed"),
        (["error", "stop"], False, "complete"),
        (["toolUse", "error"], False, "failed"),
    ],
)
def test_the_claims_outcome_follows_its_last_answer(
    answers: list[Any], aborted: bool, outcome: str
) -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    for stop_reason in answers:
        sink.answer(stop_reason)
    sink.ledger.complete(aborted)
    sink.ledger.release(settled=True)
    assert sink.of("prompt_settled")[0]["outcome"] == outcome


@pytest.mark.parametrize("unsent", [None, 0, 1])
def test_an_answer_the_wire_never_ended_ends_the_epoch(unsent: int | None) -> None:
    """Whichever it was, and whatever else the wire ended after it."""

    sink = _Sink()
    sink.ledger.start("prompt")
    for index in range(2):
        sink.answer("toolUse", sent=index != unsent)
        sink.ledger.after_classic_event(
            SimpleNamespace(type="message_end", message=_user("a line"))
        )
        sink.ledger.after_classic_event(SimpleNamespace(type="turn_end", message=None))
    sink.ledger.release(settled=True)
    (last,) = [row for row in sink.rows if row["event"] in ("prompt_settled", "stream_gap")]
    assert last["event"] == ("prompt_settled" if unsent is None else "stream_gap")


@pytest.mark.parametrize("cut", [False, True])
def test_an_answer_a_hook_replaced_with_a_class_of_its_own_counts_as_one(cut: bool) -> None:
    """FAILS on 1b947751. ``message_end`` hooks may return any object with the role. Counted by
    the replacement's class it was one answer sent and none taken, which could also hide the
    later answer a cancel had kept off the wire."""

    sink = _Sink()
    sink.ledger.start("prompt")
    original = AssistantMessage(stop_reason="toolUse")
    look_alike: Any = SimpleNamespace(role="assistant", stop_reason="toolUse", content=[])
    sink.ledger.admit(original, look_alike, None, notice=False, base_persistence=True)
    sink.ledger.after_classic_event(SimpleNamespace(type="message_end", message=original))
    sink.answer("stop", sent=not cut)
    sink.ledger.complete(False)
    sink.ledger.release(settled=True)
    (last,) = [row for row in sink.rows if row["event"] in ("prompt_settled", "stream_gap")]
    assert last["event"] == ("stream_gap" if cut else "prompt_settled")
    assert cut or last["outcome"] == "complete"


@pytest.mark.parametrize(
    ("sent", "own_class", "outcome"),
    [("stop", True, "complete"), ("error", True, "failed"), ("stop", False, "complete"), ("error", False, "complete")],
)
def test_a_hooks_answer_with_no_stop_reason_ends_its_claim_as_the_turn_ends(
    sent: Any, own_class: bool, outcome: str
) -> None:
    """The loop takes a hook's answer only when it is an ``AssistantMessage``, and one of those
    with no reason goes on as no failure. An object of a class of its own leaves the answer's own
    reason. ``turn_end`` says the same; 42c7d9ac said ``failed`` for the first and the last two."""

    sink = _Sink()
    sink.ledger.start("prompt")
    original = AssistantMessage(stop_reason=sent)
    left: Any = SimpleNamespace(role="assistant", content=[]) if own_class else AssistantMessage()
    sink.ledger.admit(original, left, None, notice=False, base_persistence=True)
    sink.ledger.after_classic_event(SimpleNamespace(type="message_end", message=original))
    sink.ledger.complete(False)
    sink.ledger.release(settled=True)
    assert [row["outcome"] for row in sink.of("prompt_settled")] == [outcome]


def test_a_prefix_that_was_never_admitted_holds_no_budget() -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    sink.ledger.initial_prefix(2)
    sink.ledger.select_slot(_user("one"), "s1", 0, 0)
    sink.ledger.select_slot(_user("two"), "s2", 1, 1)
    assert len(sink.ledger._records) == 1, "the first was replaced before its admission"
    sink.ledger.release(settled=True)
    assert not sink.ledger._records and sink.ledger._bytes == 0
    assert sink.of("input_settled") == []


# --- settlement ---------------------------------------------------------------


def _stored(sink: _Sink, stored: UserMessage | None) -> InputAttempt:
    message = _user("admitted")
    sink.ledger.start("prompt")
    sink.ledger.enqueue(message, "rpc", "steer", "r1")
    sink.ledger.detach([message])
    record = sink.admit(message)
    sink.ledger.persisted(record, "stored", "e1", stored)
    sink.ledger.qualify("s1", True)
    return record


@pytest.mark.parametrize(
    ("stored", "outcome"),
    [
        (_user("admitted"), "committed"),
        (_user("another body"), "storageOnly"),
        (None, "storageOnly"),
    ],
)
def test_a_row_is_committed_only_with_the_admitted_body(stored: Any, outcome: str) -> None:
    sink = _Sink()
    _stored(sink, stored)
    sink.ledger.release(settled=True)
    assert [row["outcome"] for row in sink.of("input_settled")] == [outcome]
    assert not sink.ledger._records and sink.ledger._bytes == 0


def test_a_withdrawn_input_stays_withdrawn_when_its_row_is_rewritten() -> None:
    sink = _Sink()
    record = _stored(sink, _user("admitted"))
    sink.ledger.withdraw([(_user("admitted"), _user("admitted"))], None)
    assert sink.ledger.replayed("e1", "e2", _user("admitted")) is False
    assert (record.decision, record.entry_id) == ("withdrawn", "e1")
    sink.ledger.release(settled=True)
    assert [row["outcome"] for row in sink.of("input_settled")] == ["withdrawn"]


def test_a_terminal_the_sink_cannot_carry_falls_back_to_storage_only() -> None:
    sink = _Sink("bodyUnencodable")
    _stored(sink, _user("admitted"))
    sink.ledger.release(settled=True)
    refused, sent = sink.of("input_settled")
    assert refused["outcome"] == "committed"
    assert sent["outcome"] == "storageOnly" and "entryId" not in sent


# --- the line and the epoch ---------------------------------------------------


def test_a_line_may_be_exactly_its_limit_with_the_newline() -> None:
    line = io.encode_line({"a": "한x"}, limit=1024)
    assert json.loads(line) == {"a": "한x"} and line.endswith(b"\n")
    assert io.encode_line({"a": "한x"}, limit=len(line)) == line
    with pytest.raises(io.LineTooLarge):
        io.encode_line({"a": "한x"}, limit=len(line) - 1)


def _epoch(write: Any, *, coordinates: dict[str, Any] | None = None) -> tuple[_Epoch, list[str]]:
    detached: list[str] = []
    storage = SimpleNamespace(
        native_session_id="native",
        _settled_input_coordinates=lambda wanted, limit: dict(coordinates or {}),
        _input_replayed=None,
    )
    binding = SimpleNamespace(id="b1", storage=storage, harness=SimpleNamespace())
    epoch = _Epoch(binding, write, lambda: detached.append("detached"))  # type: ignore[arg-type]
    epoch.attach()
    epoch.ledger.active = True
    return epoch, detached


@pytest.mark.parametrize(
    ("changes", "outcome"),
    [
        ({}, "committed"),
        ({"returnable": False}, "storageOnly"),
        ({"stored_matches": False}, "storageOnly"),
        ({"entry_id": "elsewhere"}, "unknown"),
    ],
)
def test_the_epoch_joins_a_row_only_when_all_of_it_is_proved(
    changes: dict[str, Any], outcome: str
) -> None:
    epoch, _ = _epoch(lambda _line: None, coordinates={"e1": ("e0", 4)})
    record = InputAttempt(
        "i1", 1, "rpc", "steer", entry_id="e1", stored_matches=True, returnable=True
    )
    for name, value in changes.items():
        setattr(record, name, value)
    epoch._begin_cut({"e1"})
    data = epoch._settle_entry(record)
    assert data["outcome"] == outcome
    if outcome == "committed":
        assert data == {
            "outcome": "committed",
            "nativeSessionId": "native",
            "entryId": "e1",
            "parentEntryId": "e0",
            "sequence": 4,
        }


def test_a_sink_that_fails_ends_the_epoch() -> None:
    def broken(_line: bytes) -> None:
        raise BrokenPipeError(errno.EPIPE, "gone")

    epoch, detached = _epoch(broken)
    epoch.ledger.start("prompt")
    assert not epoch.ledger.active and detached == ["detached"]
    assert epoch.binding.harness._input_observation is None


# --- who may change it, and what ends it --------------------------------------


@pytest.mark.parametrize(
    ("stable", "available", "clean"),
    [(False, True, True), (True, False, True), (True, True, False)],
)
def test_a_change_needs_a_stable_available_clean_binding(
    stable: bool, available: bool, clean: bool
) -> None:
    transcript = SimpleNamespace(
        runtime=SimpleNamespace(_set_input_observation_fence=lambda _fence: None),
        binding=SimpleNamespace(),
        available=available,
    )
    service = InputObservationService(transcript, lambda _line: None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=BUSY):
        service.configure({"enabled": True}, "r1", stable=stable, clean=clean)
    assert service.epoch is None


def _plane(**service: Any) -> tuple[RpcControlPlane, list[str], Any]:
    fenced: list[str] = []
    stub = SimpleNamespace(fence=lambda: fenced.append("fence"), **service)
    harness = SimpleNamespace(current_model=None, phase="idle", thinking_level="off")
    plane = RpcControlPlane(SimpleNamespace(harness=harness))  # type: ignore[arg-type]
    plane._input_observation = stub  # type: ignore[assignment]
    return plane, fenced, stub


@pytest.mark.parametrize("command", ["new_session", "switch_session", "fork", "clone"])
def test_a_classic_swap_fences_at_its_admission(command: str) -> None:
    plane, fenced, _ = _plane()
    assert plane.classic_gate("bash") == (None, True) and fenced == []
    assert plane.classic_gate(command) == (None, True)
    assert fenced == ["fence"]


async def test_a_control_transition_fences_before_it_starts() -> None:
    plane, fenced, _ = _plane()

    async def start() -> list[str]:
        return list(fenced)

    assert await plane.transition(start) == ["fence"]


async def test_a_running_classic_command_or_mutation_is_not_clean() -> None:
    seen: list[bool] = []

    def configure(_params: Any, _id: Any, *, stable: bool, clean: bool) -> dict[str, Any]:
        assert stable
        seen.append(clean)
        return {}

    plane, _, _ = _plane(configure=configure)
    await plane.handle("inputs/observe", {"enabled": True}, "r")
    plane.classic_gate("bash")
    await plane.handle("inputs/observe", {"enabled": True}, "r")
    plane.classic_done("bash")
    async with plane.lock:
        await plane.handle("inputs/observe", {"enabled": True}, "r")
    assert seen == [True, False, False]


@pytest.mark.parametrize("available", [True, False])
def test_discovery_follows_the_transcripts_binding(available: bool) -> None:
    transcript = SimpleNamespace(available=available)
    plane, _, stub = _plane(transcript=transcript, _set_fence=lambda _fence: None)
    plane.transcript = transcript  # type: ignore[assignment]
    assert ("inputs/observe" in plane.capabilities()["methods"]) is available
    stub._set_fence = None
    assert "inputs/observe" not in plane.capabilities()["methods"]


def test_unbinding_the_transcript_fences_the_epoch_first() -> None:
    order: list[str] = []
    service = TranscriptService(SimpleNamespace(), lambda *_: None)  # type: ignore[arg-type]
    service.binding = SimpleNamespace(  # type: ignore[assignment]
        storage=SimpleNamespace(release_transcript_cut=lambda: order.append("released"))
    )
    service._input_fence = lambda: order.append("fence")
    service.unbind()
    assert order == ["fence", "released"] and service.binding is None


async def test_the_settled_cut_refuses_a_store_that_is_still_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = JsonlSessionRepo(fs=LocalFileSystem(), sessions_root=str(tmp_path))
    session = await repo.create(JsonlSessionCreateOptions(cwd=str(tmp_path)))
    first = await session.append_message(_user("one"))
    second = await session.append_message(_user("two"))
    storage: Any = session.get_storage()
    await storage.prepare_transcript_receipts()
    wanted = {first, second}

    def cut() -> dict[str, Any]:
        return storage._settled_input_coordinates(wanted, limit=8192)

    assert cut() == {second: (first, 2), first: (None, 1)}
    async with storage._lock:
        assert cut() == {}
    with monkeypatch.context() as patch:
        patch.setattr(type(storage), "settlement_pending", property(lambda _self: True))
        assert cut() == {}
    storage._transcript_header_readable = False
    assert cut() == {second: (first, None), first: (None, None)}


@dataclass(frozen=True)
class _Subclass(AssistantMessage):
    """A hook's answer of a class that derives from the loop's: the loop takes it."""


@pytest.mark.parametrize(
    ("sent", "left", "outcome"),
    [
        ("error", SimpleNamespace(role="assistant", content=[], stop_reason="stop"), "failed"),
        ("stop", SimpleNamespace(role="assistant", content=[], stop_reason="error"), "complete"),
        ("error", _Subclass(stop_reason="stop"), "complete"),
    ],
    ids=["own class says stop", "own class says error", "a subclass says stop"],
)
def test_a_reason_a_hooks_answer_carries_counts_only_when_the_loop_takes_it(
    sent: Any, left: Any, outcome: str
) -> None:
    sink = _Sink()
    sink.ledger.start("prompt")
    original = AssistantMessage(stop_reason=sent)
    sink.ledger.admit(original, left, None, notice=False, base_persistence=True)
    sink.ledger.after_classic_event(SimpleNamespace(type="message_end", message=original))
    sink.ledger.complete(False)
    sink.ledger.release(settled=True)
    assert [row["outcome"] for row in sink.of("prompt_settled")] == [outcome]
