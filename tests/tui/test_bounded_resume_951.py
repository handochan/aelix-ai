"""#951 — a resumed transcript is painted from its newest messages, in a few writes.

Measured on 45a7753e with the lead's driver (``.omc/specs/release-013/951-952/``):
a session of 3,200 entries opened in 5.1 s at startup and 4.5 s through
``/resume``, and wrote 3.33 MB to the terminal in 4,854 writes, because every
message since the last compaction was rendered and each rendered block was one
``console.print``. Now a repaint paints the newest ``RECENT_MESSAGES`` (100)
under one line that says how many are left out and how to see them
(``/history``, ``/history all``, or ``resumeTranscript: "all"``), and each chunk
of up to 100 messages is one commit, so one write (ADR-0328).

The pyte tests drive the real ``run_tui`` (``_pyte.render_shell_to_screen``) and
read the painted grid and its scrollback, as ``test_startup_replay`` does;
markers are space-free tokens for the reason that file gives.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aelix_coding_agent.core.runnable_models as runnable_models
import pytest
from aelix_agent_core.harness.core import AgentHarness, AgentHarnessOptions
from aelix_agent_core.runtime import ReloadSeed, create_agent_session_runtime
from aelix_agent_core.session import (
    JsonlSessionCreateOptions,
    JsonlSessionRepo,
    LocalFileSystem,
    Session,
)
from aelix_agent_core.session.entries import MessageEntry
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_ai.settings import SettingsManager
from aelix_ai.streaming import (
    AssistantEndEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    Context,
    Model,
    SimpleStreamOptions,
)
from rich.console import Console

from tests.tui.test_reload_extensions_25 import _Registry
from tests.tui.test_run_tui_smoke import _harness_chrome, _quit_within, _wait

if TYPE_CHECKING:
    from aelix_coding_agent.tui.chrome import AelixChrome

_TOTAL = 250  # 150 left out by the default bound of 100


def _token(i: int) -> str:
    return f"{'U' if i % 2 == 0 else 'A'}{i:04d}Z"


def _message(i: int) -> Any:
    text = [TextContent(text=_token(i))]
    return UserMessage(content=text) if i % 2 == 0 else AssistantMessage(content=text)


def _entries(total: int) -> list[Any]:
    return [
        MessageEntry(
            id=f"e{i}",
            parent_id=f"e{i - 1}" if i else None,
            timestamp="2026-12-16T00:00:00.000Z",
            message=_message(i),
        )
        for i in range(total)
    ]


class _Session:
    def __init__(self, entries: list[Any]) -> None:
        self._entries = entries

    async def get_branch(self, from_id: str | None = None) -> list[Any]:
        return list(self._entries)


def _flat(display: list[str]) -> str:
    return "".join(row.rstrip() for row in display)


async def _render(
    total: int,
    *,
    lines: tuple[str, ...] = (),
    settled_on: str,
    or_settled_on: str | None = None,
    settings: object | None = None,
    new_session: bool = False,
) -> str:
    from _pyte import render_shell_to_screen
    from test_run_tui_smoke import FakeHarness, FakeRuntime

    class _NewSessionRuntime(FakeRuntime):
        async def new_session(self) -> Any:
            self.session = _Session([])  # a new session is empty
            return type("Result", (), {"cancelled": False})()

    runtime = (_NewSessionRuntime if new_session else FakeRuntime)(FakeHarness())
    runtime.session = _Session(_entries(total))  # type: ignore[attr-defined]

    async def drive(chrome: AelixChrome) -> None:
        for line in lines:
            chrome.submit_line(line)

    return _flat(
        await render_shell_to_screen(
            runtime=runtime,
            rows=24,
            cols=120,
            drive=drive,
            settled=lambda display: (
                settled_on in _flat(display)
                or (or_settled_on is not None and or_settled_on in _flat(display))
            ),
            settled_what=f"{settled_on!r} to reach the pyte grid",
            settings_manager=settings,
            include_history=True,
        )
    )


# === the bounded paint ========================================================


async def test_a_long_session_opens_on_its_last_100_messages_under_a_count() -> None:
    """FAILS on 45a7753e: all 250 are painted and no line says what is left out."""

    screen = await _render(_TOTAL, settled_on="Resumed session")
    assert "150 earlier messages not shown" in screen, screen[-600:]
    assert "/history shows 100 more" in screen
    assert _token(149) not in screen and _token(0) not in screen
    assert _token(150) in screen and _token(_TOTAL - 1) in screen
    assert "Resumed session (250 messages, the last 100 shown)" in screen
    # The count comes first, the transcript under it, the marker last.
    assert screen.index("earlier messages") < screen.index(_token(150))
    assert screen.index(_token(_TOTAL - 1)) < screen.index("Resumed session")


async def test_a_session_within_the_bound_is_painted_whole_with_no_count() -> None:
    screen = await _render(100, settled_on="Resumed session")
    assert _token(0) in screen and _token(99) in screen
    assert "not shown" not in screen
    assert "Resumed session (100 messages)" in screen


async def test_resume_transcript_all_paints_every_message() -> None:
    """A guard: passes on 45a7753e too, which paints everything; its partner above fails."""

    settings = SettingsManager.in_memory({"resumeTranscript": "all"})
    screen = await _render(_TOTAL, settled_on="Resumed session", settings=settings)
    assert _token(0) in screen and _token(_TOTAL - 1) in screen
    assert "not shown" not in screen
    assert "Resumed session (250 messages)" in screen


# === /history =================================================================


async def test_history_adds_100_earlier_messages() -> None:
    """FAILS on 45a7753e: ``/history`` is not a command, so the repaint never lands."""

    screen = await _render(_TOTAL, lines=("/history",), settled_on="Transcript repainted")
    assert "Transcript repainted (200 of 250 messages shown)" in screen
    assert "50 earlier messages not shown" in screen
    assert _token(50) in screen and _token(149) in screen
    assert _token(49) not in screen and _token(0) not in screen


async def test_history_all_paints_every_message() -> None:
    screen = await _render(_TOTAL, lines=("/history all",), settled_on="Transcript repainted")
    assert "Transcript repainted (250 of 250 messages shown)" in screen
    assert _token(0) in screen and _token(_TOTAL - 1) in screen


async def test_history_with_nothing_left_out_says_so() -> None:
    screen = await _render(4, lines=("/history",), settled_on="on screen already")
    assert "Every message since the last compaction is on screen already." in screen


async def test_history_after_new_has_nothing_left_out() -> None:
    """``/new`` forgets the cut: a ``/history`` after it has no earlier messages to add."""

    screen = await _render(
        _TOTAL, lines=("/new", "/history"), settled_on="on screen already", new_session=True
    )
    assert "Every message since the last compaction is on screen already." in screen
    assert "Transcript repainted" not in screen


class _Recorder:
    """A renderer and a commit that write what they were asked into ``calls``."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def replay(self, chunk: list[Any], *, one_commit: bool = False) -> None:
        self.calls.append(f"replay {len(chunk)} {one_commit}")

    def reset_expand_store(self) -> None:
        self.calls.append("reset_expand_store")

    def commit(self, line: object) -> None:
        self.calls.append(f"commit {getattr(line, 'plain', line)}")


class _Branches:
    """``Transcript.load``: what each session's branch holds now."""

    def __init__(self, **branches: list[str]) -> None:
        self.ids = dict(branches)

    async def __call__(self, session: Any) -> Any:
        from aelix_coding_agent.tui import transcript_view as tv

        ids = self.ids[session]
        return tv.Branch([_message(i) for i in range(len(ids))], session, tuple(ids))


def _ids(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{i}" for i in range(count)]


def _transcript(load: Any) -> tuple[Any, _Recorder]:
    from aelix_coding_agent.tui import transcript_view as tv

    recorder = _Recorder()
    return tv.Transcript(renderer=recorder, commit=recorder.commit, load=load), recorder


async def test_history_clears_repaints_and_refreshes_and_waits_for_the_turn() -> None:
    from aelix_coding_agent.tui import transcript_view as tv

    transcript, recorder = _transcript(_Branches(a=_ids("e", _TOTAL)))
    calls = recorder.calls
    await transcript.show("a")
    assert transcript.view.hidden == 150
    kwargs = {
        "session": "a",
        "clear": lambda: calls.append("clear"),
        "refresh": lambda: calls.append("refresh"),
    }
    calls.clear()
    await transcript.history("", running=True, **kwargs)
    assert calls == ["commit Can't repaint the transcript while a turn is running."]
    assert transcript.view.hidden == 150
    calls.clear()
    await transcript.history("", running=False, **{**kwargs, "session": None})
    assert calls == ["commit History is unavailable (no session)."]
    calls.clear()
    await transcript.history("", running=False, **kwargs)
    assert calls[:3] == ["clear", "reset_expand_store", "commit " + tv.hidden_line(50).plain]
    assert calls[3:5] == ["replay 100 True", "replay 100 True"]
    assert calls[5:] == ["commit ↺ Transcript repainted (200 of 250 messages shown)", "refresh"]


async def test_history_with_an_unknown_argument_prints_its_usage() -> None:
    screen = await _render(_TOTAL, lines=("/history 7",), settled_on="Usage: /history")
    assert "Usage: /history shows earlier messages, /history all shows all of them." in screen
    assert "Transcript repainted" not in screen


# === /history follows the branch it paints (fix round 1) ======================
#
# The view records the session and the display entries it was taken of. A
# ``/history`` after the branch changed with no repaint (a ``/compact``, an
# auto-compaction, an extension's ``switch_session``, ``new_session``, ``fork``
# or ``navigate_tree``) counts nothing of the new branch as on screen, and a
# ``/clear`` empties what is. On 94906c35 the count was taken from the old view:
# 0 of 5 painted under "5 earlier messages not shown" (the verifier's
# ``probe_history_after_compaction.py``), and ``/clear`` then ``/history all``
# said every message was on screen.


class _TurnHarness:
    """A ``FakeHarness`` whose turn changes the session as a real turn can."""

    @staticmethod
    def build(on_prompt: Any) -> Any:
        from test_run_tui_smoke import FakeHarness

        class _Harness(FakeHarness):
            async def prompt(self, text: str, *, source: str = "interactive", images: Any = None):
                on_prompt()
                return await super().prompt(text, source=source, images=images)

        return _Harness()


def _entries_from(start: int, total: int, prefix: str = "e") -> list[Any]:
    return [
        MessageEntry(
            id=f"{prefix}{i}",
            parent_id=f"{prefix}{i - 1}" if i > start else None,
            timestamp="2026-12-16T00:00:00.000Z",
            message=_message(i),
        )
        for i in range(start, start + total)
    ]


async def _render_after_turn(change: str, line: str, *, settled_on: tuple[str, ...]) -> str:
    """Resume 250 messages, run one turn that ``change``s the session, then ``line``."""

    from _pyte import render_shell_to_screen
    from test_run_tui_smoke import FakeRuntime

    session = _Session(_entries(_TOTAL))

    def on_prompt() -> None:
        if change == "compaction":  # the branch since it: five other entries
            session._entries = _entries_from(1000, 5, prefix="k")
        elif change == "switch":  # an extension's switch_session: no repaint
            runtime.session = _Session(_entries_from(2000, 300, prefix="s"))
        elif change == "navigate":  # navigate_tree to a sibling of the last 50
            session._entries = [*_entries(200), *_entries_from(3000, 30, prefix="n")]

    runtime = FakeRuntime(_TurnHarness.build(on_prompt))
    runtime.session = session  # type: ignore[attr-defined]

    async def drive(chrome: AelixChrome) -> None:
        chrome.submit_line("a turn")
        chrome.submit_line(line)

    return _flat(
        await render_shell_to_screen(
            runtime=runtime,
            rows=24,
            cols=120,
            drive=drive,
            settled=lambda display: any(mark in _flat(display) for mark in settled_on),
            settled_what=f"one of {settled_on!r} to reach the pyte grid",
            include_history=True,
        )
    )


def _after(screen: str, mark: str) -> str:
    return screen[screen.rindex(mark) :] if mark in screen else ""


async def test_history_after_a_compaction_paints_the_branch_since_it() -> None:
    """FAILS on 94906c35: 0 of the 5 messages painted under "5 earlier messages not shown"."""

    screen = await _render_after_turn(
        "compaction", "/history", settled_on=("Transcript repainted", "on screen already")
    )
    assert "Transcript repainted (5 of 5 messages shown)" in screen, screen[-700:]
    tail = _after(screen, "a turn")
    assert _token(1000) in tail and _token(1004) in tail
    assert "earlier message" not in tail


async def test_history_after_an_extension_switch_paints_the_newest_of_that_session() -> None:
    """FAILS on 94906c35: the old view's count made it 250 of 300 under "50 earlier"."""

    screen = await _render_after_turn(
        "switch", "/history", settled_on=("Transcript repainted", "on screen already")
    )
    assert "Transcript repainted (100 of 300 messages shown)" in screen, screen[-700:]
    tail = _after(screen, "a turn")
    assert "200 earlier messages not shown" in tail
    assert _token(2200) in tail and _token(2299) in tail and _token(2199) not in tail


async def test_history_after_navigating_to_a_sibling_paints_the_newest_of_it() -> None:
    """FAILS on 94906c35: 230 - (150 - 100) = 180 of 230, as if 80 were on screen."""

    screen = await _render_after_turn(
        "navigate", "/history", settled_on=("Transcript repainted", "on screen already")
    )
    assert "Transcript repainted (100 of 230 messages shown)" in screen, screen[-700:]
    tail = _after(screen, "a turn")
    assert "130 earlier messages not shown" in tail
    assert _token(130) in tail and _token(3029) in tail
    assert _token(129) not in tail and _token(249) not in tail


async def test_clear_then_history_all_repaints_what_was_cleared() -> None:
    """FAILS on 94906c35: it said every message was on screen and repainted none."""

    screen = await _render_cleared(4, "/history all")
    assert "Transcript repainted (4 of 4 messages shown)" in screen, screen[-700:]
    assert _token(0) in screen and _token(3) in screen


async def test_clear_then_history_paints_the_newest_100() -> None:
    """FAILS on 94906c35: 200 of 250, counting the 100 cleared ones as on screen."""

    screen = await _render_cleared(_TOTAL, "/history")
    assert "Transcript repainted (100 of 250 messages shown)" in screen, screen[-700:]
    assert "150 earlier messages not shown" in screen
    assert _token(150) in screen and _token(149) not in screen


async def _render_cleared(total: int, line: str) -> str:
    return await _render(
        total,
        lines=("/clear", line),
        settled_on="Transcript repainted",
        or_settled_on="on screen already",
    )


async def test_messages_that_never_draw_are_not_counted_or_shown() -> None:
    """FAILS on 94906c35: 100 ``display=False`` customs took the 100 places.

    The one user message was cut under "1 earlier message not shown" and the
    repaint drew nothing (Codex r1).
    """

    from _pyte import render_shell_to_screen
    from aelix_agent_core.session.entries import CustomMessageEntry
    from test_run_tui_smoke import FakeHarness, FakeRuntime

    entries: list[Any] = _entries(1)
    for i in range(100):
        entries.append(
            CustomMessageEntry(
                id=f"c{i}",
                parent_id=entries[-1].id,
                timestamp="2026-12-16T00:00:00.000Z",
                custom_type="status",
                content="HIDDEN_CUSTOM",
                display=False,
            )
        )
    runtime = FakeRuntime(FakeHarness())
    runtime.session = _Session(entries)  # type: ignore[attr-defined]

    async def drive(chrome: AelixChrome) -> None:
        return None

    screen = _flat(
        await render_shell_to_screen(
            runtime=runtime,
            rows=24,
            cols=120,
            drive=drive,
            settled=lambda display: "Resumed session" in _flat(display),
            settled_what="the resumed marker",
            include_history=True,
        )
    )
    assert _token(0) in screen, screen[-600:]
    assert "not shown" not in screen
    assert "Resumed session (1 messages)" in screen


def test_draws_follows_the_replay_gates() -> None:
    from aelix_coding_agent.tui import transcript_view as tv
    from aelix_coding_agent.tui.render import EventRenderer

    def kind(**fields: Any) -> Any:
        return type("M", (), fields)()

    def block(kind_: str, **fields: Any) -> Any:
        return type("B", (), {"type": kind_, **fields})()

    cases = [
        (UserMessage(content=[TextContent(text="hi")]), True),
        (UserMessage(content=[TextContent(text="  ")]), False),
        (AssistantMessage(content=[TextContent(text="ok")]), True),
        (AssistantMessage(content=[TextContent(text=" ")]), False),
        (AssistantMessage(content=[]), False),
        (AssistantMessage(content=[], stop_reason="error", error_message="x"), True),
        (AssistantMessage(content=[], stop_reason="aborted"), True),
        (kind(role="assistant", content=[block("thinking", thinking="hmm")]), True),
        (kind(role="assistant", content=[block("thinking", thinking=" ")]), False),
        (kind(role="assistant", content=[block("toolCall", tool_name="read", input={})]), True),
        (kind(role="assistant", content=[block("image")]), False),
        (kind(role="toolResult", tool_name="read", content=[TextContent(text="x")]), True),
        (kind(role="toolResult", tool_name="read", content=[], is_error=False), False),
        (kind(role="custom", custom_type="s", content="x", display=True), True),
        (kind(role="custom", custom_type="s", content="x", display=False), False),
        (kind(role="bashExecution"), False),
    ]
    for message, expected in cases:
        assert tv.draws(message) is expected, message
        drawn: list[Any] = []
        renderer = EventRenderer(commit=drawn.append, set_tail=lambda _a: None, width=100)
        renderer.replay([message])
        assert bool(drawn) is expected, (message, drawn)


def test_draws_counts_an_extension_view_of_an_empty_result() -> None:
    """Verify r2 F1: the replay draws an extension's view of a tool's result
    before it skips a result with no text, so ``draws`` asks the renderer's
    lookup. On 582b7031 such a result was dropped: the view never repainted."""

    from aelix_agent_core.contracts import DescriptorEnvelope, ToolRendererDescPayload
    from aelix_ai.messages import ToolResultMessage
    from aelix_coding_agent.tui import transcript_view as tv
    from aelix_coding_agent.tui.descriptors import DescriptorRenderer
    from aelix_coding_agent.tui.render import EventRenderer

    env = DescriptorEnvelope(
        kind="tool-renderer-desc",
        namespace="fixture",
        id="probe-view",
        payload=ToolRendererDescPayload(tool_name="probe", view="text", title="PROBE-TITLE"),
    )

    def lookup(name: str) -> DescriptorEnvelope | None:
        return env if name == "probe" else None

    def boom(_name: str) -> bool:
        raise RuntimeError("lookup failed")

    for tool, has_view, expected in [
        ("probe", lookup, True),
        ("read", lookup, False),
        ("probe", None, False),
        ("probe", boom, False),
    ]:
        message = ToolResultMessage(tool_call_id="c1", tool_name=tool, content=[], is_error=False)
        view = None if has_view is None else (lambda n, f=has_view: f(n) is not None)
        assert tv.draws(message, view) is expected, (tool, has_view)
        drawn: list[Any] = []
        renderer = EventRenderer(commit=drawn.append, set_tail=lambda _a: None, width=100)
        if has_view is not None:
            renderer.get_tool_renderer_desc = has_view  # type: ignore[assignment]
            renderer.descriptor_renderer = DescriptorRenderer  # type: ignore[assignment]
        renderer.replay([message])
        assert bool(drawn) is expected, (tool, has_view, drawn)


async def test_an_extension_view_of_an_empty_result_is_repainted() -> None:
    """Verify r2 F1, end to end: the real ``run_tui`` startup paint over a branch
    [prompt, a ``probe`` call, its empty result, an answer] with an extension's
    text view of ``probe`` draws the view's box, as 0.1.2 did, and counts it."""

    from _pyte import render_shell_to_screen
    from aelix_agent_core.contracts import DescriptorEnvelope, ToolRendererDescPayload
    from aelix_ai.messages import ToolCallContent, ToolResultMessage
    from aelix_coding_agent.extensions.api import EventBus
    from test_run_tui_smoke import FakeHarness, FakeRuntime, _FakeExtRuntime

    env = DescriptorEnvelope(
        kind="tool-renderer-desc",
        namespace="probe-ext",
        id="probe-view",
        payload=ToolRendererDescPayload(tool_name="probe", view="text", title="PROBE-TITLE"),
    )
    messages = [
        UserMessage(content=[TextContent(text="run the probe tool please")]),
        AssistantMessage(content=[ToolCallContent(tool_call_id="c1", tool_name="probe", input={})]),
        ToolResultMessage(tool_call_id="c1", tool_name="probe", content=[], is_error=False),
        AssistantMessage(content=[TextContent(text="DONE-MARKER")]),
    ]
    entries: list[Any] = []
    for index, message in enumerate(messages):
        entries.append(
            MessageEntry(
                id=f"e{index}",
                parent_id=f"e{index - 1}" if index else None,
                timestamp="2026-12-16T00:00:00.000Z",
                message=message,
            )
        )

    class _Session:
        async def get_branch(self, from_id: str | None = None) -> list[Any]:
            return entries

    class _Ext(_FakeExtRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.event_bus = EventBus()
            self.event_bus.on("ui:list-modules", lambda probe: probe.modules.append(env))

    harness = FakeHarness()
    harness.runtime = _Ext()  # type: ignore[attr-defined]
    runtime = FakeRuntime(harness)
    runtime.session = _Session()  # type: ignore[attr-defined]

    async def drive(_chrome: Any) -> None:
        for _ in range(100):
            await asyncio.sleep(0.02)

    screen = "\n".join(
        row.rstrip()
        for row in await render_shell_to_screen(
            runtime=runtime,
            rows=40,
            cols=120,
            drive=drive,
            settled=lambda d: "DONE-MARKER" in "".join(d),
            settled_what="DONE-MARKER",
            include_history=True,
        )
    )
    assert "PROBE-TITLE" in screen, screen
    assert "Resumed session (4 messages)" in screen, screen


async def test_history_unit_rows_for_a_changed_branch() -> None:
    """``Transcript`` over a fake ``load``: compaction, another session, and ``all``."""

    from aelix_coding_agent.tui import transcript_view as tv

    branches = _Branches(a=_ids("e", _TOTAL), b=_ids("s", 300))
    transcript, recorder = _transcript(branches)
    await transcript.show("a")
    kwargs: dict[str, Any] = {"running": False, "clear": lambda: None, "refresh": lambda: None}
    branches.ids["a"] = _ids("k", 5)  # a compaction: the branch since it is five
    recorder.calls.clear()
    await transcript.history("", session="a", **kwargs)
    assert recorder.calls == [
        "reset_expand_store",
        "replay 5 True",
        "commit ↺ Transcript repainted (5 of 5 messages shown)",
    ]
    recorder.calls.clear()
    await transcript.history("", session="a", **kwargs)
    assert recorder.calls == [
        "commit Every message since the last compaction is on screen already."
    ]
    recorder.calls.clear()
    await transcript.history("", session="b", **kwargs)  # switched with no repaint
    assert recorder.calls == [
        "reset_expand_store",
        "commit " + tv.hidden_line(200).plain,
        "replay 100 True",
        "commit ↺ Transcript repainted (100 of 300 messages shown)",
    ]
    recorder.calls.clear()
    await transcript.history("all", session="b", **kwargs)
    assert recorder.calls[-1] == "commit ↺ Transcript repainted (300 of 300 messages shown)"
    await transcript.cleared("b")
    assert (transcript.view.total, transcript.view.shown) == (300, 0)


async def test_cleared_with_a_branch_that_will_not_read_counts_nothing_on_screen() -> None:
    from aelix_coding_agent.tui import transcript_view as tv

    async def broken(_session: Any) -> Any:
        raise OSError("gone")

    transcript, _recorder = _transcript(broken)
    await transcript.cleared("a")
    assert transcript.view == tv.TranscriptView()
    await transcript.cleared(None)
    assert transcript.view == tv.TranscriptView()


# === every repaint path is bounded (verify r1 F4) =============================


class _NamedSession(_Session):
    def __init__(self, path: str, entries: list[Any]) -> None:
        super().__init__(entries)
        self.session_file = path


async def _painted_by(line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """``(messages, shown)`` of each paint: a 4-message startup, then ``line`` swaps to 250."""

    from aelix_coding_agent.tui import transcript_view as tv
    from aelix_coding_agent.tui.shell import run_tui
    from test_run_tui_smoke import FakeHarness, FakeRuntime, _conversation_file, _ResumeMeta

    painted: list[tuple[int, int]] = []
    real_paint = tv.paint

    async def _spy(messages: Any, shown: int, **kw: Any) -> None:
        painted.append((len(messages), shown))
        await real_paint(messages, shown, **kw)

    monkeypatch.setattr(tv, "paint", _spy)
    other = _conversation_file(tmp_path, "other.jsonl")
    target = _NamedSession(other, _entries(_TOTAL))

    class _Repo:
        async def list(self, options: object = None) -> list[Any]:
            return [_ResumeMeta("bbbbbbbb", other, "2026-05-27T14:00")]

    class _Runtime(FakeRuntime):
        _repo = _Repo()

        async def _swap(self) -> Any:
            self.session = target
            return type("Result", (), {"cancelled": False})()

        async def switch_session(self, path: str, **_kw: object) -> Any:
            return await self._swap()

        async def import_from_jsonl(self, path: str, *_a: object, **_kw: object) -> Any:
            return await self._swap()

    runtime = _Runtime(FakeHarness())
    runtime.session = _NamedSession(str(tmp_path / "active.jsonl"), _entries(4))
    async with _harness_chrome() as (_base, chrome, pipe):
        task = asyncio.ensure_future(
            run_tui(
                runtime,  # type: ignore[arg-type]
                cwd=str(tmp_path),
                chrome=chrome,
                install_signal_handlers=False,
            )
        )
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: painted == [(4, 4)])
        pipe.send_text(line + "\n")
        if line == "/resume":
            await _wait(lambda: chrome.is_modal_open(), what="the /resume picker")
            pipe.send_text("\r")
        await _wait(lambda: len(painted) == 2)
        pipe.send_text("/quit\n")
        await _quit_within(task)
    return painted


async def test_resume_paints_the_newest_100(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/resume`` repaints through the bound (verifier's tv-27 survived with no such test)."""

    assert await _painted_by("/resume", tmp_path, monkeypatch) == [(4, 4), (_TOTAL, 100)]


async def test_import_fork_clone_repaint_paints_the_newest_100(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_replay_after_swap`` (``/import``, ``/fork``, ``/clone``) repaints through the bound (tv-28)."""

    source = tmp_path / "in.jsonl"
    source.write_text("", encoding="utf-8")
    painted = await _painted_by(f"/import {source}", tmp_path, monkeypatch)
    assert painted == [(4, 4), (_TOTAL, 100)]


async def test_history_with_no_host_action_says_it_is_unavailable() -> None:
    """The handler's own guard (tv-31): without it the call raised and printed "history failed"."""

    from aelix_coding_agent.tui.commands import BUILTIN_COMMANDS, CommandContext

    committed: list[Any] = []
    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=object(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd=".",
        commands=list(BUILTIN_COMMANDS),
    )
    command = next(c for c in BUILTIN_COMMANDS if c.name == "history")
    await command.handler(ctx, "")
    assert [getattr(line, "plain", line) for line in committed] == ["History is unavailable."]


def test_the_settings_row_writes_resume_transcript() -> None:
    """The ``/settings`` row cycles and persists the value (tv-34 dropped its setter)."""

    from aelix_coding_agent.tui.settings_rows import apply_setting, build_settings_rows

    settings = SettingsManager.in_memory({})
    row = next(r for r in build_settings_rows(settings) if r.key == "resume_transcript")
    assert row.read(settings) == "recent"
    result = apply_setting(row, settings)
    assert settings.get_resume_transcript() == "all"
    assert result.live == ("resume_transcript", "all")
    apply_setting(row, settings)
    assert settings.get_resume_transcript() == "recent"


# === few writes ===============================================================


def _renderer(commits: list[Any]) -> Any:
    from aelix_coding_agent.tui.render import EventRenderer

    return EventRenderer(commit=commits.append, set_tail=lambda _a: None, width=100)


def _printed(renderables: list[Any]) -> str:
    buffer = io.StringIO()
    console = Console(
        file=buffer, force_terminal=True, color_system="truecolor", width=100, legacy_windows=False
    )
    for renderable in renderables:
        console.print(renderable)
    return buffer.getvalue()


def test_one_commit_replay_prints_what_the_per_block_replay_printed() -> None:
    """FAILS on 45a7753e: ``replay`` takes no ``one_commit``.

    The repaint's chunks are one commit each, so the pump prints each with one
    ``console.print``; the bytes must be those the per-block commits printed.
    """

    messages = [
        UserMessage(content=[TextContent(text="first question")]),
        AssistantMessage(content=[TextContent(text="**bold** answer\n\n- one\n- two\n")]),
        UserMessage(content=[TextContent(text="second question")]),
        AssistantMessage(content=[TextContent(text="| a | b |\n|---|---|\n| 1 | 2 |\n")]),
    ]
    per_block: list[Any] = []
    _renderer(per_block).replay(messages)
    one: list[Any] = []
    _renderer(one).replay(messages, one_commit=True)
    assert len(per_block) > 1
    assert len(one) == 1
    assert _printed(one) == _printed(per_block)


async def test_a_repaint_is_one_commit_per_chunk_after_its_count() -> None:
    from aelix_coding_agent.tui import transcript_view as tv

    replayed: list[int] = []
    committed: list[str] = []
    messages = list(range(_TOTAL))
    await tv.paint(
        messages,
        _TOTAL - 1,
        replay=lambda chunk: replayed.append(len(chunk)),
        commit=lambda r: committed.append(str(r)),
    )
    assert committed == [str(tv.hidden_line(1))]
    assert replayed == [tv.REPAINT_CHUNK, tv.REPAINT_CHUNK, _TOTAL - 1 - 2 * tv.REPAINT_CHUNK]
    replayed.clear()
    committed.clear()
    await tv.paint(messages, 100, replay=lambda c: replayed.append(len(c)), commit=committed.append)
    assert replayed == [100] and len(committed) == 1


# === the arithmetic ===========================================================


def test_shown_count_and_history_count() -> None:
    from aelix_coding_agent.tui import transcript_view as tv

    assert tv.RECENT_MESSAGES == 100
    assert tv.shown_count(3200, "recent") == 100
    assert tv.shown_count(3200, "all") == 3200
    assert tv.shown_count(40, "recent") == 40
    assert tv.history_count(100, 250, "") == 200
    assert tv.history_count(102, 252, "") == 202
    assert tv.history_count(0, 5, "") == 5  # capped at the branch
    assert tv.history_count(100, 250, " ALL ") == 250
    assert tv.history_count(100, 250, "more") is None
    assert tv.history_count(200, 250, "") == 250


def _branch(ids: list[str], session: object = "a") -> Any:
    from aelix_coding_agent.tui import transcript_view as tv

    return tv.Branch([_message(i) for i in range(len(ids))], session, tuple(ids))


def test_what_a_view_counts_as_on_screen() -> None:
    """The view's own branch and what was written after it; nothing of another branch."""

    from aelix_coding_agent.tui import transcript_view as tv

    view = tv.TranscriptView(250, 100, "a", tuple(_ids("e", 250)))
    assert view.hidden == 150
    assert view.on_screen(_branch(_ids("e", 250))) == 100
    assert view.on_screen(_branch(_ids("e", 252))) == 102  # two written since
    assert view.on_screen(_branch(_ids("e", 250), session="b")) == 0  # another session
    assert view.on_screen(_branch(["c0", *_ids("k", 20)])) == 0  # a compaction
    assert view.on_screen(_branch(_ids("e", 200))) == 0  # navigated to an ancestor
    assert view.on_screen(_branch([*_ids("e", 249), "x249", "x250"])) == 0  # a sibling
    cleared = tv.TranscriptView(250, 0, "a", tuple(_ids("e", 250)))
    assert cleared.on_screen(_branch(_ids("e", 253))) == 3  # written after /clear
    assert tv.TranscriptView().on_screen(_branch([])) == 0


def test_the_count_and_marker_lines() -> None:
    from aelix_coding_agent.tui import transcript_view as tv

    assert tv.hidden_line(3100).plain == (
        "⋯ 3,100 earlier messages not shown · /history shows 100 more, /history all shows all"
    )
    assert tv.hidden_line(1).plain.startswith(
        "⋯ 1 earlier message not shown · /history shows 1 more"
    )
    assert tv.resumed_line(tv.TranscriptView(total=3200, shown=100)).plain == (
        "↻ Resumed session (3,200 messages, the last 100 shown)"
    )
    assert tv.resumed_line(tv.TranscriptView(total=40, shown=40)).plain == (
        "↻ Resumed session (40 messages)"
    )


# === display only =============================================================

_MODEL = Model(id="fixture", provider="fixture")


class _Rig:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.seen: list[list[Any]] = []
        self.runtime: Any = None

    async def _stream(
        self, model: Model, context: Context, options: SimpleStreamOptions
    ) -> AsyncIterator[AssistantMessageEvent]:
        self.seen.append(list(context.messages))
        yield AssistantStartEvent(partial=AssistantMessage(content=[]))
        yield AssistantEndEvent(
            message=AssistantMessage(content=[TextContent(text="done")], stop_reason="end_turn")
        )

    def build(self, session: Session) -> AgentHarness:
        harness = AgentHarness(
            AgentHarnessOptions(
                model=_MODEL, stream_fn=self._stream, session=session, cwd=str(self.tmp)
            )
        )
        harness.state.auto_retry_enabled = False
        return harness

    async def factory(
        self, session: Session, *, reload_seed: ReloadSeed | None = None
    ) -> AgentHarness:
        return self.build(session)

    @classmethod
    async def create(cls, tmp: Path, total: int) -> _Rig:
        rig = cls(tmp)
        fs = LocalFileSystem()
        repo = JsonlSessionRepo(fs=fs, sessions_root=str(tmp / "sessions"))
        session = await repo.create(JsonlSessionCreateOptions(cwd=str(tmp)))
        for i in range(total):
            await session.append_message(_message(i))
        rig.runtime = await create_agent_session_runtime(
            rig.build(session), rig.factory, repo=repo, fs=fs
        )
        return rig


def _text(message: Any) -> str:
    return "".join(getattr(c, "text", "") for c in getattr(message, "content", []))


async def test_the_next_request_after_a_bounded_resume_carries_every_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound is display only: the model is sent all 250 messages and the new one.

    FAILS on 45a7753e only because there is no bounded paint to spy on (the
    ``transcript_view`` import); the request half is a guard that held there too.
    """

    from aelix_coding_agent.tui import transcript_view as tv
    from aelix_coding_agent.tui.shell import run_tui

    painted: list[tuple[int, int]] = []
    real_paint = tv.paint

    async def _spy(messages: Any, shown: int, **kw: Any) -> None:
        painted.append((len(messages), shown))
        await real_paint(messages, shown, **kw)

    monkeypatch.setattr(tv, "paint", _spy)
    monkeypatch.setattr(runnable_models, "turn_refusal", lambda _m: None)
    rig = await _Rig.create(tmp_path, _TOTAL)
    async with _harness_chrome() as (_base, chrome, pipe):
        task = asyncio.ensure_future(
            run_tui(
                rig.runtime,
                cwd=str(tmp_path),
                chrome=chrome,
                install_signal_handlers=False,
                model_registry=_Registry(),  # type: ignore[arg-type]
            )
        )
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(painted))
        assert painted == [(_TOTAL, 100)]
        pipe.send_text("what came first\n")
        await _wait(lambda: len(rig.seen) == 1 and rig.runtime.harness.is_idle)
        pipe.send_text("/quit\n")
        await _quit_within(task)

    sent = rig.seen[0]
    assert len(sent) == _TOTAL + 1
    assert [_text(m) for m in sent[:_TOTAL]] == [_token(i) for i in range(_TOTAL)]
    assert _text(sent[-1]) == "what came first"


# === fix round 1, mutant survivors ============================================


def test_two_sessions_without_a_file_are_two_sessions() -> None:
    """Kills tv1-18: the key is the file when there is one, else the object."""

    from aelix_coding_agent.tui import transcript_view as tv

    a, b = _Session([]), _Session([])
    assert tv.session_key(a) != tv.session_key(b)
    assert tv.session_key(_NamedSession("/x/s.jsonl", [])) == "/x/s.jsonl"
    # Two branches with no display ids (the build_context path) told apart by the key.
    view = tv.TranscriptView(3, 3, tv.session_key(a), ())
    assert view.on_screen(tv.Branch([1, 2, 3], tv.session_key(b), ())) == 0
    assert view.on_screen(tv.Branch([1, 2, 3], tv.session_key(a), ())) == 3


async def test_new_then_a_turn_then_history_has_nothing_left_out() -> None:
    """Kills tv1-22: ``/new`` records an empty view, so the turn after it is all on screen.

    Without it the old session's view is kept, the new branch reads as another
    session's, and ``/history`` clears the screen to repaint the turn.
    """

    from _pyte import render_shell_to_screen
    from test_run_tui_smoke import FakeRuntime

    def on_prompt() -> None:
        runtime.session._entries = _entries_from(5000, 2, prefix="t")

    class _NewSessionRuntime(FakeRuntime):
        async def new_session(self) -> Any:
            self.session = _Session([])
            return type("Result", (), {"cancelled": False})()

    runtime = _NewSessionRuntime(_TurnHarness.build(on_prompt))
    runtime.session = _Session(_entries(_TOTAL))  # type: ignore[attr-defined]

    async def drive(chrome: AelixChrome) -> None:
        chrome.submit_line("/new")
        chrome.submit_line("a turn")
        chrome.submit_line("/history")

    screen = _flat(
        await render_shell_to_screen(
            runtime=runtime,
            rows=24,
            cols=120,
            drive=drive,
            settled=lambda d: any(m in _flat(d) for m in ("on screen already", "Transcript repainted")),
            settled_what="/history's answer to reach the pyte grid",
            include_history=True,
        )
    )
    assert "Every message since the last compaction is on screen already." in screen, screen[-500:]
    assert "Transcript repainted" not in screen


async def test_a_session_with_nothing_to_draw_opens_with_no_resumed_line() -> None:
    """Kills tv1-23: an empty startup session says nothing was resumed."""

    screen = await _render(0, lines=("/history",), settled_on="on screen already")
    assert "Every message since the last compaction is on screen already." in screen
    assert "Resumed session" not in screen, screen[-500:]


def test_an_empty_branch_reads_no_setting() -> None:
    """Startup paints the empty branch of every new session (fix round 1); it asks no setting.

    The launch path's settings are a real ``SettingsManager``, but
    ``test_update_notice.py`` and ``test_update_dialog_124.py`` launch with an
    object that has ``get_check_for_updates`` only: reading ``resumeTranscript``
    for nothing ended ``run_tui`` there (24 tests, AttributeError).
    """

    from aelix_coding_agent.tui import transcript_view as tv

    class _Asks:
        def get_resume_transcript(self) -> str:
            raise AssertionError("read for an empty branch")

    assert tv.resolve_shown(0, None, _Asks()) == 0
    assert tv.resolve_shown(0, None, object()) == 0
    assert tv.resolve_shown(5, 3, object()) == 3  # an explicit count reads nothing either
