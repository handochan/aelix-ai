"""#582 — ``/thinking <level>`` takes a level, not any string.

``/thinking HIGH`` and ``/thinking hgih`` used to be handed to the harness as
typed: the string was recorded in the session, and the request went out at the
model's first level (usually ``off``) under a green ``thinking → …`` line.
"""

from __future__ import annotations

from typing import Any

import pytest
from aelix_coding_agent.tui.commands import BUILTIN_COMMANDS, CommandContext, match_command


class _Model:
    reasoning = True

    def __init__(self, level_map: dict[str, Any] | None = None) -> None:
        # {} → off/minimal/low/medium/high; xhigh and max need a map entry.
        self.thinking_level_map = level_map if level_map is not None else {}


class _State:
    thinking_level: str | None = "low"


class _Harness:
    def __init__(self, model: Any = None) -> None:
        self.current_model = model
        self._state = _State()
        self.set: list[str] = []

    async def set_thinking_level(self, level: str) -> None:
        self.set.append(level)
        self._state.thinking_level = level


def _plain(item: object) -> str:
    return getattr(item, "plain", str(item))


async def _thinking(harness: _Harness, args: str) -> list[str]:
    committed: list[Any] = []
    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=harness,  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
    )
    command = match_command("/thinking", ctx.commands)
    assert command is not None and command.handler is not None
    await command.handler(ctx, args)
    return [_plain(item) for item in committed]


@pytest.mark.parametrize("typed", ["hgih", "banana", "hi gh", "1", "of"])
async def test_a_string_that_names_no_level_is_refused_and_nothing_is_set(typed: str) -> None:
    harness = _Harness(_Model())
    (line,) = await _thinking(harness, typed)
    assert harness.set == [] and harness._state.thinking_level == "low"
    assert line == (
        f'Unknown thinking level "{typed}". Available levels: off, minimal, low, medium, high'
    )


@pytest.mark.parametrize(("typed", "level"), [("HIGH", "high"), ("  Medium ", "medium")])
async def test_a_level_is_taken_whatever_its_case(typed: str, level: str) -> None:
    harness = _Harness(_Model())
    (line,) = await _thinking(harness, typed)
    assert harness.set == [level], "the level, not the string as typed, reaches the session"
    assert line == f"thinking → {level}"


async def test_the_available_levels_are_the_models_own() -> None:
    harness = _Harness(_Model({"xhigh": "xhigh", "minimal": None}))
    (line,) = await _thinking(harness, "nope")
    assert line.endswith("Available levels: off, low, medium, high, xhigh")


async def test_with_no_model_every_level_is_named() -> None:
    harness = _Harness(None)
    (line,) = await _thinking(harness, "nope")
    assert line.endswith("Available levels: off, minimal, low, medium, high, xhigh, max")


async def test_a_level_this_model_does_not_offer_is_still_set_and_shown_as_served() -> None:
    """Unchanged (#251): refusing a real level the model lacks is #255's question."""

    harness = _Harness(_Model())
    (line,) = await _thinking(harness, "xhigh")
    assert harness.set == ["xhigh"]
    assert line.startswith("thinking → xhigh")


async def test_a_control_character_in_the_typed_text_is_not_echoed_raw() -> None:
    harness = _Harness(_Model())
    (line,) = await _thinking(harness, "hi\x1b[31mgh")
    assert "\x1b" not in line and harness.set == []


async def test_a_model_that_offers_no_level_is_said_to_offer_none() -> None:
    """Every level ``null`` in the map: not "all seven are available"."""

    every = dict.fromkeys(("off", "minimal", "low", "medium", "high", "xhigh", "max"))
    harness = _Harness(_Model(every))
    (line,) = await _thinking(harness, "typo")
    assert line == 'Unknown thinking level "typo". Available levels: none for this model'
    assert harness.set == []


# === through a real harness: the session's record and the next request ======


async def _typed(typed: str) -> tuple[list[str], list[Any], list[Any]]:
    """``/thinking <typed>`` on a real harness at ``low``, then one prompt.

    Answers the lines committed, the session's ``thinking_level_change``
    records and the ``reasoning`` the next request was built with.
    """

    from collections.abc import AsyncIterator

    from aelix_agent_core.harness.core import AgentHarness, AgentHarnessOptions
    from aelix_agent_core.session import MemorySessionStorage, Session
    from aelix_ai.messages import AssistantMessage, TextContent
    from aelix_ai.streaming import (
        AssistantEndEvent,
        AssistantMessageEvent,
        AssistantStartEvent,
        Context,
        Model,
        SimpleStreamOptions,
    )

    sent: list[Any] = []

    async def stream(
        model: Model, context: Context, options: SimpleStreamOptions
    ) -> AsyncIterator[AssistantMessageEvent]:
        sent.append(options.reasoning)
        yield AssistantStartEvent(partial=AssistantMessage(content=[]))
        yield AssistantEndEvent(
            message=AssistantMessage(content=[TextContent(text="ok")], stop_reason="end_turn")
        )

    session = Session(MemorySessionStorage())
    model = Model(id="probe-reasoner", provider="probe", reasoning=True)
    harness = AgentHarness(AgentHarnessOptions(model=model, stream_fn=stream, session=session))
    await harness.set_thinking_level("low")
    committed: list[Any] = []
    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=harness,
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
    )
    command = match_command("/thinking", ctx.commands)
    assert command is not None and command.handler is not None
    await command.handler(ctx, typed)
    await harness.prompt("hello")
    records = [
        getattr(entry, "thinking_level", None)
        for entry in await session.get_entries()
        if entry.type == "thinking_level_change"
    ]
    return [_plain(item) for item in committed], records, sent


async def test_an_upper_case_level_is_recorded_and_sent_as_the_level() -> None:
    lines, records, sent = await _typed("HIGH")
    assert lines == ["thinking → high"]
    assert records == ["low", "high"] and sent == ["high"]


@pytest.mark.parametrize("typed", ["hgih", "banana"])
async def test_a_typo_is_not_recorded_and_the_request_stays_where_it_was(typed: str) -> None:
    lines, records, sent = await _typed(typed)
    assert lines[0].startswith(f'Unknown thinking level "{typed}".')
    assert records == ["low"] and sent == ["low"]


async def test_a_level_the_model_lacks_is_recorded_and_served_at_its_tier() -> None:
    """Unchanged by #582 (#251): ``xhigh`` is kept, and shown with the tier it is served at.

    The stream options carry the level as set; the provider adapter is what
    clamps it to the tier the line names (``aelix_ai.models.clamp_thinking_level``).
    """

    lines, records, sent = await _typed("xhigh")
    assert lines == ["thinking → xhigh (high)"]
    assert records == ["low", "xhigh"] and sent == ["xhigh"]
