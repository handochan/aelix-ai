"""How much of a loaded session's transcript the TUI paints (#951, ADR-0328).

Every repaint of a loaded session — the startup paint of ``-c`` / ``-r`` /
``--session`` / ``--fork``, ``/resume``, and the swaps ``/import``, ``/fork``
and ``/clone`` repaint after — reads the active branch since the last compaction
(``session/context.build_display_messages``, as pi's ``buildContextEntries``
does) and paints the newest :data:`RECENT_MESSAGES` of those messages. One line
above them says how many earlier ones are not on screen and how ``/history``
shows them; the ``resumeTranscript`` setting set to ``"all"`` paints every one.

WHY A BOUND. Measured on 45a7753e with the lead's ``time_tui.py`` driver (a
120x40 pty, ``.omc/specs/release-013/951-952/``), opening a session took time
in proportion to its length: 0.76 s to "Resumed session" for 200 entries, 1.60 s
for 800 and 5.1 s for 3,200, writing 0.21, 0.84 and 3.33 MB to the terminal.
The cost is rendering (``markdown_lines`` 3.3 s of a profiled 8.9 s start) and
one terminal write per block (4,854 writes). Codex paints a few turns and
opencode a 40-entry tail; pi and Claude Code paint everything since the last
compaction (``research-other-agents.md`` in the lead's evidence).

WHY MESSAGES, AND WHY 100: see ADR-0328 for the measurement behind the number.

DISPLAY ONLY. What the model is sent next is the harness's own state, seeded
from the whole branch (``cli/entry._seed_startup_state`` at startup,
``AgentSessionRuntime`` on a swap); nothing here reads or changes it
(``tests/tui/test_bounded_resume_951.py`` pins the next request's context).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from aelix_ai.settings import ResumeTranscript
from rich.text import Text

from aelix_coding_agent.tui.render import _join_text, _result_text

#: The newest messages a repaint paints when ``resumeTranscript`` is ``"recent"``
#: (the default), and how many more each bare ``/history`` adds. ADR-0328 has the
#: measurement it was chosen from.
RECENT_MESSAGES = 100

#: Messages per :meth:`EventRenderer.replay` call in one repaint. Each call is
#: one commit, so one console write: one terminal write on POSIX, and on Windows
#: Rich splits a write of over 8,192 characters at line ends (``rich/console.py``
#: ``Console._write_buffer``, read, not measured). Between two calls the loop is
#: yielded to the output pump, which paints what is ready (the reason #165
#: chunked the startup paint). A ``"recent"`` repaint is one chunk.
REPAINT_CHUNK = 100


@dataclass(frozen=True)
class Branch:
    """What a repaint reads: the messages the replay draws, and which branch they are.

    ``messages`` are the display messages of the active branch since the last
    compaction that :meth:`EventRenderer.replay` draws something for (a custom
    message with ``display=False`` is left out: counted, it took a place in the
    newest 100 and painted nothing). ``session`` and ``entries`` say which branch
    it is: the session file (or the session object's ``id`` when it has no file)
    and the ids of its display entries (``select_display_entries``).
    """

    messages: list[Any]
    session: object = None
    entries: tuple[object, ...] = ()


#: A branch with nothing in it, of no session.
NO_BRANCH = Branch([])


def session_key(session: Any) -> object:
    """What tells two sessions apart for :class:`Branch`: the file, else the object."""

    return getattr(session, "session_file", None) or id(session)


@dataclass
class TranscriptView:
    """What the last repaint put on screen: ``shown`` of ``total`` messages of a branch.

    ``total`` is the branch since the last compaction when the repaint ran; the
    ``total - shown`` earlier ones are the messages ``/history`` can add.
    ``session`` and ``entries`` are the :class:`Branch` it was taken of, so a
    ``/history`` after the branch changed with no repaint (a ``/compact``, an
    auto-compaction, an extension's ``switch_session``, ``new_session``, ``fork``
    or ``navigate_tree``) knows the screen is not of this branch.
    """

    total: int = 0
    shown: int = 0
    session: object = None
    entries: tuple[object, ...] = ()

    @property
    def hidden(self) -> int:
        return max(0, self.total - self.shown)

    def on_screen(self, branch: Branch) -> int:
        """How many of ``branch``'s messages are on screen.

        When the view was taken of ``branch`` as it was then (the same session,
        and the view's entries are where ``branch``'s start), the ``shown`` it
        painted and every message written since; of any other branch, none.
        """

        same = branch.session == self.session and (
            branch.entries[: len(self.entries)] == self.entries
        )
        if not same:
            return 0
        return max(0, min(len(branch.messages), self.shown + len(branch.messages) - self.total))


def draws(msg: Any, has_view: Callable[[str], bool] | None = None) -> bool:
    """Whether ``EventRenderer.replay`` draws anything for ``msg``.

    The gates of ``EventRenderer._replay_blocks``, read without rendering: a
    user message with no text, an assistant message with no thinking, text or
    tool call and no failure line, a tool result with no text whose tool has no
    extension view (*has_view*, the renderer's tool-renderer-desc lookup: the
    view is drawn before the empty-text gate, verify r2 F1), a custom message
    with ``display=False``, and any other role draw nothing. A text block that
    renders to no rows (an HTML comment) counts as drawn, and so does a tool
    result with text or a view whatever the view draws; telling would take the
    render the bound skips.
    """

    role = getattr(msg, "role", None)
    if role == "user":
        return bool(_join_text(getattr(msg, "content", [])).strip())
    if role == "assistant":
        if getattr(msg, "stop_reason", None) in ("error", "aborted"):
            return True
        return any(_block_draws(block) for block in getattr(msg, "content", []) or [])
    if role == "toolResult":
        if _result_text(msg).strip():
            return True
        name = getattr(msg, "tool_name", "") or ""
        return bool(name) and has_view is not None and _has_view(has_view, name)
    if role == "custom":
        return bool(getattr(msg, "display", False))
    return False


def _has_view(has_view: Callable[[str], bool], name: str) -> bool:
    try:
        return bool(has_view(name))
    except Exception:  # noqa: BLE001 — a lookup that raises draws the default, empty
        return False


def _block_draws(block: Any) -> bool:
    kind = getattr(block, "type", None)
    if kind == "toolCall":
        return True
    if kind == "thinking":
        return bool((getattr(block, "thinking", "") or "").strip())
    return kind == "text" and bool((getattr(block, "text", "") or "").strip())


def shown_count(total: int, mode: ResumeTranscript) -> int:
    """How many of ``total`` messages a repaint in ``mode`` paints."""

    if mode == "all":
        return total
    return min(total, RECENT_MESSAGES)


def history_count(on_screen: int, total: int, arg: str) -> int | None:
    """How many messages ``/history <arg>`` repaints, or :data:`None` for a bad arg.

    ``""`` paints the newest ``on_screen`` + :data:`RECENT_MESSAGES` of the
    branch's ``total``, ``"all"`` every one. ``on_screen`` is
    :meth:`TranscriptView.on_screen` of the branch as it is now.
    """

    word = arg.strip().lower()
    if word == "all":
        return total
    if word:
        return None
    return min(total, on_screen + RECENT_MESSAGES)


def hidden_line(hidden: int) -> Text:
    """The line above a cut transcript: how many are not shown, and how to see them."""

    noun = "message" if hidden == 1 else "messages"
    more = min(hidden, RECENT_MESSAGES)
    return Text(
        f"⋯ {hidden:,} earlier {noun} not shown · /history shows {more:,} more,"
        " /history all shows all",
        style="dim",
    )


def resumed_line(view: TranscriptView) -> Text:
    """``↻ Resumed session (N messages)``, naming the cut when there is one."""

    if view.hidden:
        return Text(
            f"↻ Resumed session ({view.total:,} messages, the last {view.shown:,} shown)",
            style="green",
        )
    return Text(f"↻ Resumed session ({view.total:,} messages)", style="green")


async def paint(
    messages: Sequence[Any],
    shown: int,
    *,
    replay: Callable[[list[Any]], None],
    commit: Callable[[object], None],
) -> None:
    """Commit the cut line (when one is due), then the newest ``shown`` messages.

    ``replay`` takes one chunk and commits it once (``EventRenderer.replay`` with
    ``one_commit=True``); the loop is yielded after every chunk.
    """

    hidden = max(0, len(messages) - shown)
    if hidden:
        commit(hidden_line(hidden))
    tail = list(messages[hidden:])
    for offset in range(0, len(tail), REPAINT_CHUNK):
        replay(tail[offset : offset + REPAINT_CHUNK])
        await asyncio.sleep(0)


def resolve_shown(total: int, shown: int | None, settings: Any) -> int:
    """``shown`` when given, otherwise what ``resumeTranscript`` asks for.

    ``settings`` is the shell's ``SettingsManager`` or :data:`None` (the default,
    ``"recent"``); it is read at every repaint, so a ``/settings`` change applies
    to the next one. An empty branch reads nothing: startup paints one for every
    new session, and a launch with nothing to show does not ask about this setting.
    """

    if shown is not None:
        return shown
    if total == 0:
        return 0
    mode: ResumeTranscript = settings.get_resume_transcript() if settings is not None else "recent"
    return shown_count(total, mode)


def repainted_line(view: TranscriptView) -> Text:
    """The line under a ``/history`` repaint."""

    return Text(
        f"↺ Transcript repainted ({view.shown:,} of {view.total:,} messages shown)",
        style="green",
    )


@dataclass
class Transcript:
    """The shell's transcript repaints and what the last one put on screen.

    ``renderer`` is the shell's ``EventRenderer`` and ``commit`` its ``_commit``;
    ``load`` reads a session's :class:`Branch`; ``settings`` is its
    ``SettingsManager`` or :data:`None`.
    """

    renderer: Any
    commit: Callable[[object], None]
    load: Callable[[Any], Awaitable[Branch]]
    settings: Any = None
    view: TranscriptView = field(default_factory=TranscriptView)

    async def show(self, session: Any, shown: int | None = None) -> None:
        """Paint ``session``'s newest ``shown`` messages (by default per ``resumeTranscript``)."""

        branch = await self.load(session) if session is not None else NO_BRANCH
        total = len(branch.messages)
        await self._paint(branch, resolve_shown(total, shown, self.settings))

    async def _paint(self, branch: Branch, count: int) -> None:
        await paint(branch.messages, count, replay=self._replay, commit=self.commit)
        total = len(branch.messages)
        self.view = TranscriptView(total, min(count, total), branch.session, branch.entries)

    async def cleared(self, session: Any) -> None:
        """The screen was emptied (``/clear``, ``/new``): none of ``session``'s branch is on it.

        What is written after it is on screen, so ``/history`` counts from the
        branch as it is now. A branch that cannot be read leaves a view of no
        branch, which ``/history`` reads as nothing on screen.
        """

        try:
            branch = await self.load(session) if session is not None else NO_BRANCH
        except Exception:  # noqa: BLE001 — /clear and /new must not fail on the count
            branch = NO_BRANCH
        self.view = TranscriptView(len(branch.messages), 0, branch.session, branch.entries)

    def _replay(self, chunk: list[Any]) -> None:
        self.renderer.replay(chunk, one_commit=True)

    async def history(
        self,
        args: str,
        *,
        running: bool,
        session: Any,
        clear: Callable[[], None],
        refresh: Callable[[], None],
    ) -> None:
        """``/history [all]``: one line saying why not, or a repaint.

        Refused while a turn runs (the clear would take the live answer with it)
        and with no session; a word other than ``all`` gets the usage line; with
        every message of the branch on screen it says so. Otherwise ``clear``
        empties the screen, the expand ids it showed are dropped, and the newest
        :func:`history_count` messages of the branch as it is now are painted.
        """

        if running:
            self.commit(
                Text("Can't repaint the transcript while a turn is running.", style="yellow")
            )
            return
        if session is None:
            self.commit(Text("History is unavailable (no session).", style="yellow"))
            return
        branch = await self.load(session)
        total = len(branch.messages)
        on_screen = self.view.on_screen(branch)
        shown = history_count(on_screen, total, args)
        if shown is None:
            self.commit(
                Text(
                    "Usage: /history shows earlier messages, /history all shows all of them.",
                    style="yellow",
                )
            )
            return
        if on_screen >= total:
            self.commit(
                Text("Every message since the last compaction is on screen already.", style="dim")
            )
            return
        clear()
        self.renderer.reset_expand_store()  # the ids on the cleared screen are gone
        await self._paint(branch, shown)
        self.commit(repainted_line(self.view))
        refresh()


__all__ = [
    "NO_BRANCH",
    "RECENT_MESSAGES",
    "REPAINT_CHUNK",
    "Branch",
    "Transcript",
    "TranscriptView",
    "draws",
    "hidden_line",
    "history_count",
    "paint",
    "repainted_line",
    "resolve_shown",
    "resumed_line",
    "session_key",
    "shown_count",
]
