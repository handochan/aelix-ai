"""#855: a run a host's ``children/stop`` ended says so, in the end frame and in what the model reads.

The real ``agent`` tool, job service and print channel over a real child process (the rigs of
``test_agent_background_611`` and ``test_detach_611``), stopped through the build's own
``HostControls`` as ``rpc/control_children.py`` stops it. ``HostControls._door`` puts
``REASON_STOPPED_BY_HOST`` on the row (``RunningChild.abort_reason``) before it asks a door, and
takes it back when the door left the row unmarked, so the host is named when its stop is what marked it.

Fail on b0e5f241: the job row (the frame says "stopped by the session (stop, /new, …)", the result
and the notice "stopped by the user (/jobs)"), the foreground row (both say "stopped by the
session …"), the moved row (as the job row), the stop before the child has a process, the run the
service had to cancel (its frame says "the turn was cancelled"), and an Esc that lands during the
host's kill (the same). The others are guards on the base and fail when the claim is not given back
or is made on a row already being killed; each says so.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aelix_agents.child_events import ChildEventHub
from aelix_agents.host_controls import HostControls
from aelix_agents.print_channel import FLOOR_REASON, PrintChannel, tighten_child
from aelix_agents.runtime import CallEnvelopes, SpawnRecordMeta
from aelix_ai.tools import ToolCancelled
from aelix_coding_agent.builtin.permission_mode import PermissionMode
from aelix_coding_agent.jobs.commands import JobsCommand

from tests.agents_ext import test_detach_611 as detach
from tests.agents_ext._detach_rig import reap_children  # noqa: F401 — the fixture
from tests.agents_ext.test_agent_background_611 import (  # noqa: F401 — jobs_on is the fixture
    POSIX,
    _rig,
    _script,
    _settled,
    _spawned_id,
    _text,
    jobs_on,
    wait_for,
)
from tests.agents_ext.test_child_events_612 import _child, _grant, _resolved, _runtime
from tests.agents_ext.test_print_channel_spawn import _stub

pytestmark = pytest.mark.usefixtures("jobs_on")

SPAWN = {"action": "spawn", "profile": "scout", "task": "t"}
RUN = {"profile": "scout", "task": "t"}
HOST = "stopped by the RPC host (children/stop)"  # ``host_controls.REASON_STOPPED_BY_HOST``
SESSION = "stopped by the session (stop, /new, /resume, /fork or quit)"
USER = "stopped by the user (/jobs)"
MODEL = 'stopped by you (agent(action="stop"))'


def _ends(rig: Any) -> list[tuple[str, str, str | None]]:
    """``(end, outcome, reason)`` of every terminal ``aelix_child`` state frame, as it is published."""

    ends: list[tuple[str, str, str | None]] = []

    def hear(event: str, data: dict[str, Any]) -> None:
        if event == "state" and data.get("end"):
            ends.append((data["end"], data["outcome"], data["reason"]))

    rig.ext.runtime.controls.subscribe(hear)
    return ends


async def _spawned(tmp_path: Path, script: str | None = None) -> tuple[Any, str, Any, str, list[Any]]:
    """A background agent that said "ready": the rig, its agent id, its job, its hub row id, the end frames.

    The service escalates a stop to a cancel after its grace (0.2 s here, 5 s shipped), which a
    loaded machine reaches; 10 s keeps the stop the runner's own.
    """

    rig = await _rig(tmp_path, script=script or _script(gate=tmp_path / "gate", partial="ready"))
    rig.service._stop_grace = 10.0
    ends = _ends(rig)
    agent_id = _spawned_id(await rig.call(SPAWN))
    (job,) = rig.jobs()
    await wait_for(lambda: (rig.jobs()[0].progress or {}).get("last_text") == "ready")
    (row,) = rig.ext.runtime.controls.list()
    return rig, agent_id, job, row["id"], ends


async def _foreground(tmp_path: Path, script: str) -> tuple[Any, asyncio.Future[Any], str, list[Any]]:
    """A foreground call whose child said "ready": the rig, the call, its hub row id, the end frames."""

    rig = await _rig(tmp_path, script=script)
    heard: list[str] = []
    rig.ext.runtime.controls.subscribe(lambda event, _data: heard.append(event))
    ends = _ends(rig)
    call = asyncio.ensure_future(rig.call(RUN))
    await wait_for(lambda: "text" in heard)
    (row,) = rig.ext.runtime.controls.list()
    assert row["jobId"] is None
    return rig, call, row["id"], ends


async def _finish(rig: Any) -> None:
    """Every child reaped before the loop closes, a cancelled call's too (its cancel does not wait for it)."""

    await rig.ext.runtime.drain_cleanups()
    await rig.service.shutdown()


async def _read(rig: Any, agent_id: str) -> str:
    return _text(await rig.call({"action": "result", "id": agent_id}))


# === who stopped it ===============================================================


@pytest.mark.parametrize(
    ("who", "frame", "said"),
    [("host", HOST, HOST), ("user", SESSION, USER), ("model", SESSION, MODEL)],
)
async def test_a_background_agents_end_names_who_stopped_it(
    tmp_path: Path, who: str, frame: str, said: str
) -> None:
    """The host's stop: one text in the end frame, the result and the notice. ``/jobs stop`` and the
    model's stop keep the words they had (a guard on the base)."""

    rig, agent_id, job, row_id, ends = await _spawned(tmp_path)
    try:
        if who == "host":
            await rig.ext.runtime.controls.stop(row_id)
        elif who == "user":
            await JobsCommand(rig.service)(f"stop {job.job_id}")
        else:
            await rig.call({"action": "stop", "id": agent_id})
        await _settled(rig, job.job_id)
        assert ends == [("stopped", "aborted", frame)]
        (notice,) = rig.harness.undelivered_notices()
        for text in (await _read(rig, agent_id), notice.body):
            assert f"The delegated agent did not finish: {said}" in text
            assert [other for other in (HOST, USER, MODEL, SESSION) if other in text] == [said]
    finally:
        await _finish(rig)


async def test_a_foreground_calls_result_names_the_host(tmp_path: Path) -> None:
    rig, call, row_id, ends = await _foreground(tmp_path, _script(gate=tmp_path / "gate", partial="ready"))
    try:
        await rig.ext.runtime.controls.stop(row_id)
        text = _text(await asyncio.wait_for(call, 20))
        assert ends == [("stopped", "aborted", HOST)]
        assert f"The delegated agent did not finish: {HOST}" in text
    finally:
        await _finish(rig)


async def test_a_stop_before_the_child_has_a_process_names_the_host(tmp_path: Path) -> None:
    """The row is published before the spawn, so a host can stop it first. The reason is on the row
    before the door marks it: a claim made after the door would come too late for this envelope."""

    rig = await _rig(tmp_path, script=_script(gate=tmp_path / "gate"))
    controls, ends = rig.ext.runtime.controls, _ends(rig)
    try:
        call = asyncio.ensure_future(rig.call(RUN))
        await wait_for(lambda: controls.list())
        (row,) = controls.list()
        assert row["state"] == "starting"
        await controls.stop(row["id"])
        text = _text(await asyncio.wait_for(call, 20))
        assert ends == [("stopped", "aborted", HOST)] and HOST in text
    finally:
        await _finish(rig)


@detach.REAL_CHILD
@pytest.mark.usefixtures("reap_children")
async def test_a_run_ctrl_b_moved_names_the_host(tmp_path: Path) -> None:
    """The row and its hub are the call's; the job it became is what the model reads (#775)."""

    rig, _gate, _text_of_the_move, row = await detach._moved(tmp_path)
    rig.service._stop_grace = 10.0
    ends = _ends(rig)
    try:
        (job,) = rig.jobs()
        await rig.ext.runtime.controls.stop(row.id)
        await detach.settled(rig)
        said = detach._text(await detach.call(rig, {"action": "result", "id": job.job_id}))
        assert ends == [("stopped", "aborted", HOST)]
        assert HOST in said and USER not in said
    finally:
        await detach.finish(rig)


async def test_a_run_the_service_had_to_cancel_still_names_the_host_in_its_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child is dead but its run does not return, so the service cancels it (``_escalate``): the
    envelope is the cancel path's (``_cancelled_envelope``). The model reads "No result was recorded
    for it.", as after ``/jobs stop`` (a known limit, ADR-0307's note of 2026-12-27)."""

    script = _script(gate=tmp_path / "gate", partial="ready")
    real = PrintChannel(argv_builder=lambda *_a, **_k: [sys.executable, "-c", script])
    held, release = asyncio.Event(), asyncio.Event()

    class Stalled:
        async def run(self, *args: Any, **kwargs: Any) -> Any:
            result = await real.run(*args, **kwargs)
            held.set()
            await release.wait()
            return result

    rig = await _rig(tmp_path, channel=Stalled())
    rig.service._exit_grace = 30.0  # the liveness loop must not cancel the run first
    escalate = rig.service._escalate

    async def once_held(job: Any) -> None:
        await asyncio.wait_for(held.wait(), 20)
        await escalate(job)

    monkeypatch.setattr(rig.service, "_escalate", once_held)
    ends = _ends(rig)
    try:
        agent_id = _spawned_id(await rig.call(SPAWN))
        (job,) = rig.jobs()
        await wait_for(lambda: (rig.jobs()[0].progress or {}).get("last_text") == "ready")
        (row,) = rig.ext.runtime.controls.list()
        await rig.ext.runtime.controls.stop(row["id"])
        await _settled(rig, job.job_id)
        assert ends == [("stopped", "aborted", HOST)]
        assert "No result was recorded for it." in await _read(rig, agent_id)
    finally:
        release.set()
        await _finish(rig)


# === two stops, or a stop and another end ==========================================


@pytest.mark.parametrize("first", ["host", "user", "floor"])
async def test_the_first_end_of_a_run_is_the_one_it_names(tmp_path: Path, first: str) -> None:
    """A host's stop on a row already being stopped changes nothing: after another host stop, after
    ``/jobs stop``, and after a permission floor that could not be applied. A guard on the base
    except ``host``; a claim made whatever the row's state fails ``user`` and ``floor``."""

    rig, agent_id, job, row_id, ends = await _spawned(tmp_path)
    controls = rig.ext.runtime.controls
    _runtime_of_it, child = controls._hub.live(row_id)
    try:
        if first == "host":
            await asyncio.gather(controls.stop(row_id), controls.stop(row_id))
        elif first == "user":
            assert rig.service.request_stop(job.job_id, reason="user")
        else:
            child.wire.broken = True
            floor = asyncio.ensure_future(tighten_child(child, PermissionMode.PLAN))
            while not child.stopped:  # turn by turn: the kill must still be under way below
                await asyncio.sleep(0)
            assert child.envelope is None, "the premise: the floor's kill has not ended the run yet"
        await controls.stop(row_id)
        if first == "floor":
            await asyncio.wait_for(floor, 20)
        await _settled(rig, job.job_id)
        frame, said = {
            "host": (HOST, HOST),
            "user": (SESSION, USER),
            "floor": (FLOOR_REASON, FLOOR_REASON),
        }[first]
        assert [reason for _end, _outcome, reason in ends] == [frame]
        assert said in await _read(rig, agent_id)
    finally:
        await _finish(rig)


_ENDS_BADLY = """
    import time
    start()
    say("ready")
    while not os.path.exists({gate!r}):
        time.sleep(0.02)
    sys.stderr.write("boom: it broke on its own\\n")
    sys.exit(3)
"""


@pytest.mark.parametrize("how", ["answers-nothing", "raises"])
@pytest.mark.parametrize("then", ["ok", "error", "user", "floor", "new"])
async def test_a_stop_the_doors_refused_names_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, then: str
) -> None:
    """The host's stop reaches no door that marks the row: the job service answers without stopping
    (``JobsFacade.stop`` for a job it does not know), or it and the row's own stop both raise. The run
    goes on, and what ends it later — its own answer, its own failure, ``/jobs stop``, a floor that
    could not be applied, ``/new`` — is what the frame and the result name. A guard on the base;
    without the claim given back, ``error``, ``user``, ``floor`` and ``new`` all name the host."""

    gate = tmp_path / "gate"
    script = _stub(_ENDS_BADLY.format(gate=str(gate))) if then == "error" else None
    rig, agent_id, job, row_id, ends = await _spawned(tmp_path, script)
    controls = rig.ext.runtime.controls
    runtime_of_it, child = controls._hub.live(row_id)
    asked: list[str] = []

    async def no_stop(named: str) -> None:
        asked.append(named)
        if how == "raises":
            raise RuntimeError("no stop")

    try:
        with monkeypatch.context() as refusing:
            refusing.setattr(controls, "_stop_job", no_stop)
            refusing.setattr(runtime_of_it, "stop", no_stop)
            assert await controls.stop(row_id) == {"state": "running"}
        assert asked == ([job.job_id] if how == "answers-nothing" else [job.job_id, child.id])
        assert child.stopped is False, "the premise: no door marked the row"
        if then in ("ok", "error"):
            gate.touch()
        elif then == "user":
            await JobsCommand(rig.service)(f"stop {job.job_id}")
        elif then == "floor":
            child.wire.broken = True
            await asyncio.wait_for(tighten_child(child, PermissionMode.PLAN), 20)
        else:
            await rig.service.owner_ended(rig.service.owner, "owner_end")
        await wait_for(lambda: ends)
        ((_end, _outcome, reason),) = ends
        want = {"ok": None, "error": "boom: it broke on its own", "floor": FLOOR_REASON}.get(then, SESSION)
        assert reason == want
        if then in ("ok", "error", "user"):
            await _settled(rig, job.job_id)
            said = await _read(rig, agent_id)
            assert {"ok": "the background answer", "error": "boom", "user": USER}[then] in said
            assert HOST not in said
    finally:
        await _finish(rig)


async def test_a_refused_stop_then_an_esc_says_the_turn_was_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A foreground row whose own stop raised, then the turn's cancel. A guard on the base; the
    cancel path reads the row's reason since #855, so a claim kept past the refusal shows here."""

    rig, call, row_id, ends = await _foreground(tmp_path, _script(gate=tmp_path / "gate", partial="ready"))
    controls = rig.ext.runtime.controls

    async def no_stop(_id: str) -> None:
        raise RuntimeError("no stop")

    try:
        with monkeypatch.context() as refusing:
            refusing.setattr(rig.ext.runtime, "stop", no_stop)
            await controls.stop(row_id)
        call.cancel()
        with pytest.raises(ToolCancelled) as cancelled:
            await call
        assert ends == [("cancelled", "aborted", "the turn was cancelled")]
        assert HOST not in _text(cancelled.value.result)
    finally:
        await _finish(rig)


@POSIX
async def test_an_esc_during_the_hosts_kill_still_names_the_host(tmp_path: Path) -> None:
    """The child ignores SIGTERM, so the turn's cancel lands while the host's stop waits out its
    grace: the host ended the run, and the cancelled call's report says so."""

    deaf = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    rig, call, row_id, ends = await _foreground(
        tmp_path, deaf + _script(gate=tmp_path / "gate", partial="ready")
    )
    controls = rig.ext.runtime.controls
    _runtime_of_it, child = controls._hub.live(row_id)
    try:
        stop = asyncio.ensure_future(controls.stop(row_id))
        await wait_for(lambda: child.stopped)
        assert not call.done()
        call.cancel()
        with pytest.raises(ToolCancelled) as cancelled:
            await call
        await stop
        assert [reason for _end, _outcome, reason in ends] == [HOST]
        assert HOST in _text(cancelled.value.result)
    finally:
        await _finish(rig)


async def test_a_stop_after_the_esc_that_is_ending_the_run_names_nobody() -> None:
    """A channel that still awaits after the turn's cancel, as ``RpcChannel`` does (``eager_kill`` set,
    then its shutdown): the row is live, not ``stopped``, and being killed. A host's stop then is not
    what ended it. A guard on the base; fails when the claim reads ``stopped`` alone."""

    arrived, unwinding, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Unwinding:
        async def run(self, _plan: Any, *, child: Any, on_stream: Any = None) -> Any:
            child.proc = object()
            arrived.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                child.eager_kill = True
                unwinding.set()
                await release.wait()
                raise

    runtime, hub, frames = _runtime(channel=Unwinding())
    record = SpawnRecordMeta(tool_call_id="tc-9", mode="single", index=0, envelopes=CallEnvelopes())
    turn = asyncio.ensure_future(runtime.spawn_granted(_grant(), _resolved(), "go", record=record))
    await asyncio.wait_for(arrived.wait(), 10)
    (row,) = runtime._children.values()

    async def marked(_id: str) -> None:
        row.stopped = True

    runtime.stop = marked  # type: ignore[method-assign] — the kill itself needs a real process
    turn.cancel()
    await asyncio.wait_for(unwinding.wait(), 10)
    await HostControls(hub).stop(row.id)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await turn
    (terminal,) = [data for event, data in frames if event == "state" and "end" in data]
    assert terminal["reason"] == "the turn was cancelled"


async def test_a_refused_stop_gives_back_only_what_it_claimed() -> None:
    """A row being killed that holds a reason of its own and is not ``stopped`` yet, and a door that
    raises: nothing was claimed, so nothing is taken back. No product path reaches this state today
    (``tighten_child`` marks the row in the step that sets its reason)."""

    async def no_stop(_id: str) -> None:
        raise RuntimeError("no stop")

    hub = ChildEventHub()
    row = _child(state="running", eager_kill=True, abort_reason=FLOOR_REASON)
    hub.publish(SimpleNamespace(stop=no_stop), row, None)
    await HostControls(hub).stop(row.id)
    assert row.abort_reason == FLOOR_REASON
