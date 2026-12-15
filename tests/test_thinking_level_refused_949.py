"""#949 — the setter that RPC and extensions reach refuses a value that is not a level.

#582 made the TUI's ``/thinking <level>`` refuse a string that names no level. RPC
``set_thinking_level`` and an extension's ``set_thinking_level`` reach
``AgentHarness.set_thinking_level`` without that check, and it took anything. Measured on
``45a7753e`` (``.omc/specs/release-013/949/probe_claim.base.out``, a harness at ``low`` with a recording
``stream_fn``): ``banana``, ``HIGH``, ``5``, ``null`` and ``["x"]`` over RPC were answered
``success: true``, ``get_state`` then said that value, the session recorded it as a
``thinking_level_change`` and the next request's ``reasoning`` was that value; an
extension's ``set_thinking_level("banana")`` returned and did the same.

The setter now refuses any value outside the seven levels, exactly as written, with
``AgentHarnessError("invalid_argument")`` before it assigns, fires
``thinking_level_select`` or records anything. RPC answers the command ``success: false``
with that message; an extension's call raises it in the extension. A level the model does
not offer is still stored and clamped on the way out (#255's question, untouched). pi
clamps a non-level silently (``agent-session.ts`` ``setThinkingLevel``); the divergence is
ADR-0239's #949 amendment.

The last rows are the start-up seams, which never call the setter: a session that 0.1.2
recorded ``banana`` into, and a ``defaultThinkingLevel`` of ``banana``, still start and
resume, at the model's first level and at ``off`` (on ``claude-haiku-4-5``), as on
``45a7753e``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.harness.core import AgentHarness, AgentHarnessError, AgentHarnessOptions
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
from aelix_coding_agent.rpc._jsonl import serialize_json_line
from aelix_coding_agent.rpc.rpc_mode import (
    _handle_command,
    _handle_set_thinking_level,
    build_dispatch_table,
    run_rpc_mode,
)
from aelix_coding_agent.rpc.rpc_types import (
    RpcCommandSetThinkingLevel,
    RpcErrorResponse,
    RpcSuccessResponse,
)

_LEVELS = "off, minimal, low, medium, high, xhigh, max"
_REASONER = Model(id="probe-reasoner", provider="probe", reasoning=True)

class _EqualsHigh:
    """Not a string, but compares equal to ``"high"``: a level is a ``str``, so it is refused."""

    __hash__ = None  # type: ignore[assignment]

    def __eq__(self, other: object) -> bool:
        return other == "high"

    def __repr__(self) -> str:
        return "_EqualsHigh()"


# What 45a7753e took and recorded (the probe), and the near misses a caller sends.
_NON_LEVELS: list[Any] = [
    _EqualsHigh(),
    "banana",
    "HIGH",
    "High",
    " high",
    "high\n",
    "",
    "none",
    "x-high",
    5,
    None,
    True,
    1.5,
    ["high"],
    {"level": "high"},
]


def _message(value: Any) -> str:
    if isinstance(value, str):
        return f'Unknown thinking level "{value}". Valid levels: {_LEVELS}'
    return f"A thinking level is a string, not {type(value).__name__}. Valid levels: {_LEVELS}"


def _stream(sent: list[Any], gate: asyncio.Event | None = None) -> Any:
    """Answers ``ok`` and records the ``reasoning`` each request was built with."""

    async def fn(
        model: Model, context: Context, options: SimpleStreamOptions
    ) -> AsyncIterator[AssistantMessageEvent]:
        sent.append(options.reasoning)
        if gate is not None:
            await gate.wait()
        yield AssistantStartEvent(partial=AssistantMessage(content=[]))
        yield AssistantEndEvent(
            message=AssistantMessage(content=[TextContent(text="ok")], stop_reason="end_turn")
        )

    return fn


async def _records(session: Session) -> list[Any]:
    return [
        getattr(entry, "thinking_level", None)
        for entry in await session.get_entries()
        if entry.type == "thinking_level_change"
    ]


async def _at_low(
    sent: list[Any], gate: asyncio.Event | None = None, **options: Any
) -> tuple[AgentHarness, Session, list[Any]]:
    """A harness with a session, set to ``low`` (recorded), and a ``thinking_level_select`` tap."""

    session = Session(MemorySessionStorage())
    harness = AgentHarness(
        AgentHarnessOptions(model=_REASONER, stream_fn=_stream(sent, gate), session=session, **options)
    )
    await harness.set_thinking_level("low")
    fired: list[Any] = []

    async def tap(event: Any, *_args: Any) -> None:
        fired.append(event.level)

    harness.hooks.on("thinking_level_select", tap)  # type: ignore[call-overload]
    return harness, session, fired


# === the setter ===============================================================


@pytest.mark.parametrize("value", _NON_LEVELS, ids=repr)
async def test_the_setter_refuses_a_non_level_before_it_sets_fires_or_records(value: Any) -> None:
    sent: list[Any] = []
    harness, session, fired = await _at_low(sent)
    try:
        with pytest.raises(AgentHarnessError) as caught:
            await harness.set_thinking_level(value)
        assert caught.value.code == "invalid_argument"
        assert harness.state.thinking_level == "low"
        assert fired == []
        assert harness._pending_session_writes == []
        await harness.prompt("hello")
        assert await _records(session) == ["low"]
        assert sent == ["low"]
    finally:
        await harness.dispose()


@pytest.mark.parametrize("value", ["banana", "HIGH", 5, None, ["high"]], ids=repr)
async def test_the_refusal_names_the_value_and_lists_the_levels(value: Any) -> None:
    harness = AgentHarness(AgentHarnessOptions(model=_REASONER, stream_fn=_stream([])))
    try:
        with pytest.raises(AgentHarnessError) as caught:
            await harness.set_thinking_level(value)
        assert str(caught.value) == _message(value)
    finally:
        await harness.dispose()


async def test_the_refusal_quotes_at_most_64_characters_a_terminal_cannot_be_steered_by() -> None:
    """The value came from a host or an extension: it is quoted without its steering
    characters (``safe_for_terminal``) and cut at 64 characters with ``…``."""

    harness = AgentHarness(AgentHarnessOptions(model=_REASONER, stream_fn=_stream([])))
    hostile = "\x1b[2J\x9b31m‮" + "y" * 200
    alien = type("\x1b]0;pwned\x07Level", (), {})()
    long_named = type("Q" * 100, (), {})()
    try:
        with pytest.raises(AgentHarnessError) as long_one:
            await harness.set_thinking_level(hostile)
        with pytest.raises(AgentHarnessError) as typed_one:
            await harness.set_thinking_level(alien)  # type: ignore[arg-type]
        with pytest.raises(AgentHarnessError) as long_typed:
            await harness.set_thinking_level(long_named)  # type: ignore[arg-type]
    finally:
        await harness.dispose()
    quoted = ("[2J31m" + "y" * 200)[:64]
    assert str(long_one.value) == f'Unknown thinking level "{quoted}…". Valid levels: {_LEVELS}'
    assert str(typed_one.value) == (
        f"A thinking level is a string, not ]0;pwnedLevel. Valid levels: {_LEVELS}"
    )
    assert str(long_typed.value) == (
        f"A thinking level is a string, not {'Q' * 64}…. Valid levels: {_LEVELS}"
    )


async def test_a_non_level_during_a_turn_queues_no_write() -> None:
    """In a turn the setter queues its write before the emit; a refused value queues none."""

    sent: list[Any] = []
    gate = asyncio.Event()
    harness, session, fired = await _at_low(sent, gate)
    turn = asyncio.ensure_future(harness.prompt("hello"))
    try:
        for _ in range(200):
            if sent:
                break
            await asyncio.sleep(0)
        assert harness.phase == "turn" and sent == ["low"]
        with pytest.raises(AgentHarnessError):
            await harness.set_thinking_level("banana")
        assert harness._pending_session_writes == []
        assert harness.state.thinking_level == "low" and fired == []
        gate.set()
        await asyncio.wait_for(turn, 10)
        assert await _records(session) == ["low"]
    finally:
        gate.set()
        await harness.dispose()


@pytest.mark.parametrize("level", ["off", "minimal", "medium", "high", "xhigh", "max"])
async def test_every_level_is_still_set_recorded_and_sent(level: str) -> None:
    """Unchanged: ``xhigh`` and ``max``, which this model does not offer, are stored and
    sent as set; the adapter clamps them when it builds the request (#255, #251). ``off``
    goes out as no ``reasoning`` at all, as before."""

    sent: list[Any] = []
    harness, session, fired = await _at_low(sent)
    try:
        await harness.set_thinking_level(level)
        await harness.prompt("hello")
        assert harness.state.thinking_level == level and fired == [level]
        assert await _records(session) == ["low", level]
        assert sent == [None if level == "off" else level]
    finally:
        await harness.dispose()


# === RPC ======================================================================


async def _rpc(commands: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Any], list[Any]]:
    """``commands`` through ``run_rpc_mode`` over a harness at ``low`` with a session.

    Answers the responses, the session's level records and each request's ``reasoning``.
    """

    sent: list[Any] = []
    harness, session, _fired = await _at_low(sent)
    stdin = asyncio.StreamReader()
    for command in commands:
        stdin.feed_data(serialize_json_line(command).encode("utf-8"))
    stdin.feed_eof()
    out: list[bytes] = []
    await run_rpc_mode(harness, stdin=stdin, stdout_write=out.append, install_signal_handlers=False)
    frames = [json.loads(line) for line in b"".join(out).decode("utf-8").splitlines() if line.strip()]
    return [f for f in frames if f.get("type") == "response"], await _records(session), sent


@pytest.mark.parametrize("value", ["banana", "HIGH", 5, None, ["x"]], ids=repr)
async def test_rpc_answers_a_non_level_with_an_error_and_records_nothing(value: Any) -> None:
    answers, records, sent = await _rpc(
        [
            {"type": "set_thinking_level", "level": value, "id": "t"},
            {"type": "get_state", "id": "g"},
            {"type": "prompt", "message": "hello", "id": "p"},
        ]
    )
    refused = next(a for a in answers if a["command"] == "set_thinking_level")
    assert refused == {
        "id": "t",
        "type": "response",
        "command": "set_thinking_level",
        "success": False,
        "error": _message(value),
    }
    state = next(a for a in answers if a["command"] == "get_state")
    assert state["data"]["thinkingLevel"] == "low"
    assert records == ["low"] and sent == ["low"]


async def test_rpc_still_sets_a_level() -> None:
    answers, records, sent = await _rpc(
        [
            {"type": "set_thinking_level", "level": "xhigh", "id": "t"},
            {"type": "get_state", "id": "g"},
            {"type": "prompt", "message": "hello", "id": "p"},
        ]
    )
    taken = next(a for a in answers if a["command"] == "set_thinking_level")
    assert taken == {"id": "t", "type": "response", "command": "set_thinking_level", "success": True}
    assert next(a for a in answers if a["command"] == "get_state")["data"]["thinkingLevel"] == "xhigh"
    assert records == ["low", "xhigh"] and sent == ["xhigh"]


async def test_the_handler_answers_the_refusal_and_lets_a_hook_raise_through() -> None:
    """The handler answers only the harness's ``invalid_argument``. A
    ``thinking_level_select`` handler's raise leaves it, as on ``45a7753e``, and
    ``_handle_command``'s arm answers that one."""

    sent: list[Any] = []
    harness, _session, _fired = await _at_low(sent)
    try:
        answer = await _handle_set_thinking_level(
            harness, RpcCommandSetThinkingLevel(level="banana", id="t")
        )
        assert isinstance(answer, RpcErrorResponse)
        assert (answer.id, answer.command, answer.error) == ("t", "set_thinking_level", _message("banana"))

        async def refuse(event: Any, *_args: Any) -> None:
            raise RuntimeError("not today")

        harness.hooks.on("thinking_level_select", refuse)  # type: ignore[call-overload]
        with pytest.raises(AgentHarnessError) as caught:
            await _handle_set_thinking_level(harness, RpcCommandSetThinkingLevel(level="high", id="h"))
        assert caught.value.code == "hook"
        wired = await _handle_command(
            harness, {"type": "set_thinking_level", "level": "medium", "id": "m"}, build_dispatch_table()
        )
        assert isinstance(wired, RpcErrorResponse)
        assert wired.error == "thinking_level_select hook handler raised: not today"
    finally:
        await harness.dispose()


# === the extension API ========================================================


async def _extension_harness(sent: list[Any]) -> tuple[AgentHarness, Session, Any, list[Any]]:
    from aelix_coding_agent.extensions.loader import load_extensions

    holder: dict[str, Any] = {}
    heard: list[Any] = []

    def factory(aelix: Any) -> None:
        holder["api"] = aelix

        def on_select(event: Any, ctx: Any) -> None:
            heard.append(event.level)

        aelix.on("thinking_level_select", on_select)

    loaded = await load_extensions([factory])
    assert loaded.errors == []
    session = Session(MemorySessionStorage())
    harness = AgentHarness(
        AgentHarnessOptions(
            model=_REASONER,
            stream_fn=_stream(sent),
            session=session,
            extensions=loaded.extensions,
            runtime=loaded.runtime,
        )
    )
    await harness.set_thinking_level("low")
    heard.clear()
    return harness, session, holder["api"], heard


async def _spin() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize("value", ["banana", "HIGH", 5, None], ids=repr)
async def test_an_extensions_call_raises_in_the_extension_and_sets_nothing(value: Any) -> None:
    sent: list[Any] = []
    harness, session, api, heard = await _extension_harness(sent)
    try:
        with pytest.raises(AgentHarnessError) as caught:
            api.set_thinking_level(value)
        assert caught.value.code == "invalid_argument"
        assert str(caught.value) == _message(value)
        await _spin()
        assert harness.state.thinking_level == "low" and api.get_thinking_level() == "low"
        assert heard == []
        await harness.prompt("hello")
        assert await _records(session) == ["low"] and sent == ["low"]
    finally:
        await harness.dispose()


async def test_an_extensions_call_still_sets_a_level() -> None:
    sent: list[Any] = []
    harness, session, api, heard = await _extension_harness(sent)
    try:
        assert api.set_thinking_level("high") is None
        await _spin()
        assert harness.state.thinking_level == "high" and heard == ["high"]
        await harness.prompt("hello")
        assert await _records(session) == ["low", "high"] and sent == ["high"]
    finally:
        await harness.dispose()


# === start-up: what 0.1.2 already wrote still starts ==========================


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``tests/cli/test_session_model_restore_376.py``'s sandbox: no key, an empty agent dir."""

    from aelix_coding_agent.cli.runtime_bootstrap import register_providers

    from tests.cli.test_launch_route_344 import _FakePipedStdin
    from tests.env_sandbox import sandbox_home

    for name in list(os.environ):
        if re.search(r"(_API_KEY|_KEY|_TOKEN|_SECRET)$", name) or name.startswith(
            ("OPENROUTER_", "AELIX_MCP_CONFIG", "AELIX_DOTENV_", "CLOUDFLARE_")
        ):
            monkeypatch.delenv(name)
    sandbox_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(sys, "stdin", _FakePipedStdin())
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "models.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AELIX_CODING_AGENT_DIR", str(agent))
    monkeypatch.setenv("AELIX_SETTINGS_PATH", str(agent / "settings.json"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ant-fake")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    register_providers()
    return tmp_path


async def _launch(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> tuple[int, dict[str, Any]]:
    """The real ``_async_main`` with ``run_rpc_mode`` replaced by a driver of the real table."""

    from aelix_coding_agent import modes
    from aelix_coding_agent.cli import entry as entry_mod

    seen: dict[str, Any] = {}

    async def drive(
        harness: Any, *, model_registry: Any, runtime_host: Any, harness_factory: Any, **_host: Any
    ) -> None:
        live = runtime_host.harness
        table = build_dispatch_table(model_registry, runtime_host=runtime_host)
        seen["start"] = live.state.thinking_level
        seen["model"] = (live.current_model.provider, live.current_model.id)
        seen["banana"] = await _handle_command(
            live, {"type": "set_thinking_level", "level": "banana", "id": "b"}, table
        )
        seen["high"] = await _handle_command(
            live, {"type": "set_thinking_level", "level": "high", "id": "h"}, table
        )
        seen["end"] = live.state.thinking_level

    monkeypatch.setattr(modes, "run_rpc_mode", drive)
    return await entry_mod._async_main(argv), seen


async def test_a_session_0_1_2_recorded_banana_into_resumes_at_the_models_first_level(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``resolve_resumed_thinking_level`` clamps what the file says, as on ``45a7753e``:
    ``banana`` on ``claude-haiku-4-5`` (``off`` to ``high``) is its first level, ``off``."""

    from tests.cli.test_session_model_restore_376 import _HAIKU, _session, _sessions

    path = await _session(env, _HAIKU, thinking="banana")
    code, seen = await _launch(monkeypatch, ["--continue", "--session-dir", _sessions(env), "--mode", "rpc"])

    assert code == 0, capsys.readouterr().err
    assert seen["model"] == _HAIKU and seen["start"] == "off"
    assert isinstance(seen["banana"], RpcErrorResponse)
    assert isinstance(seen["high"], RpcSuccessResponse) and seen["end"] == "high"
    with open(path, encoding="utf-8") as handle:
        levels = [
            entry["thinkingLevel"]
            for entry in map(json.loads, filter(str.strip, handle))
            if entry["type"] == "thinking_level_change"
        ]
    assert levels == ["banana", "high"]


async def test_a_default_thinking_level_of_banana_starts_at_off(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``_settings_thinking_default`` reads a non-level as no default, as on ``45a7753e``."""

    from tests.cli.test_session_model_restore_376 import _HAIKU, _sessions

    (env / "agent" / "settings.json").write_text(
        json.dumps(
            {
                "defaultProvider": "anthropic",
                "defaultModel": "claude-haiku-4-5",
                "defaultThinkingLevel": "banana",
            }
        ),
        encoding="utf-8",
    )
    code, seen = await _launch(monkeypatch, ["--session-dir", _sessions(env), "--mode", "rpc"])

    assert code == 0, capsys.readouterr().err
    assert seen["model"] == _HAIKU and seen["start"] == "off"
    assert isinstance(seen["banana"], RpcErrorResponse)
    assert isinstance(seen["high"], RpcSuccessResponse) and seen["end"] == "high"
