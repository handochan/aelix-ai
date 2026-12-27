"""#839: a ``tool_execution_end`` handler gets the call's result, after its ``tool_result`` hooks (pi's field).

``ToolExecutionEndHookEvent.result`` is the ``ToolResult`` the agent event already carried. The kernel
runs the ``tool_result`` hooks, then this event, then the result message's ``message_end`` hooks, so a
handler sees what the first left and not what the last make of it. Every test fails on b0e5f241: the
hook event has no ``result``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.harness.hooks import (
    MessageEndEventResult,
    ToolCallResult,
    ToolExecutionEndHookEvent,
    ToolResultPatch,
)
from aelix_agent_core.loop import CUT_TEXT
from aelix_ai.messages import TextContent, ToolResultMessage

from tests.agents_ext import test_cancelled_report_owed_800 as owed
from tests.harness._cancelled_turn import finished_tool, results_of, start, text_of

RAW = "the raw output"
MASK = "[redacted]"


def _ends(harness: Any) -> list[Any]:
    events: list[Any] = []

    async def hear(event: Any, _ctx: Any) -> None:
        events.append(event)

    harness.hooks.on("tool_execution_end", hear)
    return events


async def _mask(_event: Any, _ctx: Any) -> ToolResultPatch:
    return ToolResultPatch(content=[TextContent(text=MASK)], is_error=True)


@pytest.mark.parametrize("sequential", [False, True])
@pytest.mark.parametrize("masks", [False, True])
async def test_the_result_is_what_the_tool_result_hooks_left(tmp_path: Path, sequential: bool, masks: bool) -> None:
    run = await start(tmp_path, [("c1", "alpha")], [finished_tool("alpha", RAW, sequential=sequential)])
    events = _ends(run.harness)
    if masks:
        run.harness.hooks.on("tool_result", _mask)
    await run.harness.prompt("GO")
    (event,) = events
    want = (MASK, True) if masks else (RAW, False)
    assert (event.tool_call_id, event.tool_name) == ("c1", "alpha")
    assert (text_of(event.result), event.result.is_error, event.is_error) == (*want, want[1])
    assert results_of(run.provider.seen[-1]) == {"c1": want}, "the same the model reads"


@pytest.mark.parametrize("sequential", [False, True])
async def test_a_message_end_hook_comes_after_it(tmp_path: Path, sequential: bool) -> None:
    """A limit the guide states: a redaction made in ``message_end`` is not in this event, which has
    already been heard when the result's ``message_end`` hooks run."""

    run = await start(tmp_path, [("c1", "alpha")], [finished_tool("alpha", RAW, sequential=sequential)])
    events = _ends(run.harness)
    heard: list[list[str]] = []

    async def late(event: Any, _ctx: Any) -> MessageEndEventResult | None:
        message = event.message
        if not isinstance(message, ToolResultMessage):
            return None
        heard.append([text_of(end.result) for end in events])
        return MessageEndEventResult(
            message=ToolResultMessage(
                tool_call_id=message.tool_call_id, tool_name=message.tool_name, content=[TextContent(text=MASK)]
            )
        )

    run.harness.hooks.on("message_end", late)
    await run.harness.prompt("GO")
    assert heard == [[RAW]] and text_of(events[0].result) == RAW
    assert results_of(run.provider.seen[-1]) == {"c1": (MASK, False)}


async def test_a_call_that_never_ran_has_the_refusal_as_its_result(tmp_path: Path) -> None:
    """A blocked call and an unknown tool: no ``tool_result`` hook runs on either."""

    run = await start(
        tmp_path, [("c1", "alpha"), ("c2", "no_such_tool")], [finished_tool("alpha", RAW)]
    )
    events = _ends(run.harness)
    run.harness.hooks.on("tool_result", _mask)

    async def block(event: Any, _ctx: Any) -> ToolCallResult | None:
        return ToolCallResult(block=True, reason="not today") if event.tool_name == "alpha" else None

    run.harness.hooks.on("tool_call", block)
    await run.harness.prompt("GO")
    said = {event.tool_call_id: (text_of(event.result), event.is_error) for event in events}
    assert said == results_of(run.provider.seen[-1])
    assert "not today" in said["c1"][0] and "no_such_tool" in said["c2"][0]


@pytest.mark.parametrize("hook", ["masks", "raises"])
async def test_a_cancelled_delegations_result(tmp_path: Path, hook: str) -> None:
    """The issue's second check, on the call it was written for: ``[redacted]``, or the loop's cut text
    when the ``tool_result`` hook raises on a cancelled call. Never the report as rendered."""

    events: list[Any] = []

    async def raises(_event: Any, _ctx: Any) -> None:
        raise RuntimeError("the redaction hook failed")

    def hooks(run: Any) -> None:
        events.extend([_ends(run.harness)])
        run.harness.hooks.on("tool_result", _mask if hook == "masks" else raises)

    await owed._cancelled(tmp_path, before_abort=hooks)
    ((event,),) = events
    assert (event.tool_name, event.is_error) == ("agent", True)
    assert text_of(event.result) == (MASK if hook == "masks" else CUT_TEXT)


def test_the_field_has_a_default_and_comes_last() -> None:
    """What built the event before, by position too, still builds it."""

    assert ToolExecutionEndHookEvent().result is None
    event = ToolExecutionEndHookEvent("c1", "alpha", True, "tool_execution_end")
    assert (event.tool_call_id, event.tool_name, event.is_error, event.result) == ("c1", "alpha", True, None)
