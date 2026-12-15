"""Sprint 6h₁₀b (ADR-0105) — AelixChrome: the persistent live bottom region.

A single long-running ``Application(full_screen=False)`` that runs for the whole
session. Unlike Sprint 6h₁₀a's per-turn ``PromptSession.prompt_async`` (which
exits on every Enter and therefore cannot keep a chrome live during a turn), this
Application never exits between turns, so the status line / footer / working
spinner / input editor stay pinned at the terminal's bottom edge while assistant
+ tool output scroll into native scrollback ABOVE them.

Architecture (source-verified against prompt-toolkit 3.0.52; ADR-0105 §arch):
- ``full_screen=False`` → inline, no alternate screen; chat history scrolls into
  the terminal's scrollback (the Pi / Claude Code UX).
- :func:`~prompt_toolkit.application.run_in_terminal.in_terminal` → the canonical
  "print above a running app" protocol; suspends the renderer, lets Rich write
  into scrollback, repaints the chrome below. :meth:`print_above` uses it.
- ``refresh_interval`` → drives the working spinner at ~20 FPS with no busy loop.
- ``renderer_height_is_known`` filter → gates chrome rows until the first CPR
  arrives (no first-render flicker; same guard ``PromptSession.bottom_toolbar``
  uses).

Rich remains the *rendering engine* (status/footer segments rendered to ANSI and
wrapped in :class:`~prompt_toolkit.formatted_text.ANSI`); prompt-toolkit owns the
*terminal layout + ownership*. Rich ``Live`` is NOT used here (it would contend
with the prompt-toolkit renderer).

Test-safety: inject ``pt_input`` (a ``create_pipe_input`` pipe) + ``pt_output``
(``DummyOutput``) and drive headlessly under ``create_app_session`` — validated
to not block on CPR (the 6h₁₀b architecture spike).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast

from prompt_toolkit.application import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.application.run_in_terminal import in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.data_structures import Point
from prompt_toolkit.filters import Condition, has_completions, is_done, renderer_height_is_known
from prompt_toolkit.formatted_text import ANSI, fragment_list_width, to_formatted_text
from prompt_toolkit.history import FileHistory, History, InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.key_binding.bindings.named_commands import get_by_name
from prompt_toolkit.keys import KEY_ALIASES, Keys
from prompt_toolkit.layout import (
    ConditionalContainer,
    DynamicContainer,
    Float,
    FloatContainer,
    HSplit,
    Layout,
    Window,
)
from prompt_toolkit.layout.containers import (
    AnyContainer,
    Container,
    ScrollOffsets,
    to_container,
)
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl, UIContent
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.layout.menus import CompletionsMenuControl, _get_menu_item_fragments
from prompt_toolkit.layout.processors import (
    BeforeInput,
    Processor,
    Transformation,
    TransformationInput,
)
from prompt_toolkit.layout.screen import WritePosition
from prompt_toolkit.layout.utils import explode_text_fragments
from prompt_toolkit.utils import get_cwidth, take_using_weights
from rich.console import Console, RenderableType

from aelix_coding_agent.cli.session_labels import truncate_cells
from aelix_coding_agent.tui.input import parse_input_line
from aelix_coding_agent.tui.input_marks import (
    InputLexer,
    InputStyles,
    SubmittedLine,
    input_styles,
    no_color,
    paint_shell,
    shell_hint,
    shell_sigil,
    submitted_input,
)

if TYPE_CHECKING:
    from prompt_toolkit.completion import Completer
    from prompt_toolkit.formatted_text import StyleAndTextTuples
    from prompt_toolkit.input.base import Input
    from prompt_toolkit.key_binding import KeyBindingsBase
    from prompt_toolkit.layout.controls import GetLinePrefixCallable
    from prompt_toolkit.layout.mouse_handlers import MouseHandlers
    from prompt_toolkit.layout.screen import Screen
    from prompt_toolkit.output.base import Output

    from aelix_coding_agent.extensions.widget_protocols import Theme
    from aelix_coding_agent.tui.input import ParsedInput

logger = logging.getLogger(__name__)


def _translate_key_spec(spec: str) -> tuple[str, ...] | None:
    """Issue #20 — human key spec → prompt-toolkit key sequence.

    Extensions register human-readable specs (``"ctrl+t"``); prompt-toolkit
    wants its native names (``"c-t"``). Supported: ``ctrl+<key>`` →
    ``c-<key>``; ``shift+<key>`` → ``s-<key>``; ``alt+<key>``/``meta+<key>``
    → the ``("escape", <key>)`` two-key sequence; a spec WITHOUT ``+`` passes
    through as a native prompt-toolkit name (``"c-t"``, ``"f5"``,
    ``"escape"``). Anything else → ``None`` (caller skips + warns). Final
    validation stays with ``KeyBindings.add`` — it raises ``ValueError`` on
    names this translator can't vet (also handled by the caller).
    """

    s = spec.strip()
    if not s:
        return None
    if "+" not in s:
        if len(s) == 1:
            # A bare printable character ('y') would bind GLOBALLY and hijack
            # normal typing of that letter (adversarial-review HIGH) — reject;
            # every legitimate prompt-toolkit name is multi-char ('c-y', 'f5',
            # 'escape', 'tab').
            return None
        return (s,)
    parts = [p.strip().lower() for p in s.split("+")]
    if len(parts) != 2 or not all(parts):
        return None
    modifier, key = parts
    if modifier == "ctrl":
        return (f"c-{key}",)
    if modifier == "shift":
        return (f"s-{key}",)
    if modifier in ("alt", "meta"):
        return ("escape", key)
    return None

_DEFAULT_SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

# Sprint 6h₃₂ — the working spinner glyph is wrapped in a vibrant 24-bit green so
# it reads as "alive / in progress" against the dim ``({elapsed}s · esc …)``
# suffix and the default-weight message. ``_render_working`` returns a raw ANSI
# string (consumed via ``_ansi_row`` → ``ANSI(...)``), so the SGR escapes render;
# they degrade to no-op on terminals that strip truecolor. Only the glyph is
# coloured — the message keeps the terminal's default foreground.
_SPINNER_COLOR = "\x1b[38;2;87;224;120m"
_SPINNER_RESET = "\x1b[0m"

# Sprint 6h₂₆ (ADR-0156) — the selected-row pointer drawn in front of the
# highlighted completion (claude/qwen-additive polish over pi's plain menu).
_MENU_MARKER = "→"
# The counter row is styled with the menu's already-defined meta class so it
# tracks the active theme without adding a new style key.
_MENU_COUNTER_STYLE = "class:completion-menu.meta.completion"


class _Eof:
    """Sentinel pushed onto the input queue by Ctrl+D."""


_EOF = _Eof()


class NoticeWake:
    """#722 (ADR-0293) — the item the notice waker puts in the input queue.

    ``get_input`` hands it to the input loop like a line, so the loop — and
    nothing else — starts the notice turn, at a moment it was parked there.
    """

    __slots__ = ()

# Sprint 6h₂₅ (ADR-0153, WP-3) — live input affordances.
_INPUT_PREFIX = "❯ "
_INPUT_PLACEHOLDER = "Type your message or @path/to/file"
# #596 — what a bare ``!`` / ``!!`` waits for, after the marker it became.
_SHELL_PLACEHOLDER = "a shell command"
# #596 — the lines above and below the input: the frame pi's editor and Claude
# Code's prompt both draw. Heavy in shell mode under NO_COLOR, where the shell
# colour that otherwise marks the mode is dropped.
_FRAME_LINE = "─"
_FRAME_LINE_HEAVY = "━"
_FRAME_ROWS = 2
# #66 item 6b — the neutral (DEFAULT-mode) style for the ``❯ `` input prefix.
# Non-default permission modes recolor it via ``prompt_style_provider`` (single
# source: ``permission_mode.MODE_META[...].badge_style``); DEFAULT keeps this.
_DEFAULT_PROMPT_STYLE = "class:aelix.prompt bold fg:cyan"

# #66 item 2 — idle Ctrl+C exit affordance. An empty-buffer Ctrl+C arms a short
# window; a second Ctrl+C within it requests EOF (the exact Ctrl+D teardown). A
# running-turn Ctrl+C stays abort-only, and a non-empty buffer just clears the
# line (neither arms the timer).
_CTRL_C_EXIT_WINDOW = 2.0
_CTRL_C_EXIT_HINT = "Press Ctrl+C again to exit"

# Issue #81 — large bracketed-paste collapse (Claude-Code-inspired, Aelix-native).
# A paste with at least ``_PASTE_COLLAPSE_MIN_LINES`` lines OR ``_PASTE_COLLAPSE_MIN_CHARS``
# characters is replaced in the *editor* by a ``[Pasted text #N +M lines]``
# placeholder; the original is held in a per-session registry and re-expanded at
# submit so the model always receives the full text (only the input box is
# compressed — the transcript echo and the model prompt both get the original).
# A second, immediately-consecutive paste of the IDENTICAL content inserts the
# raw text instead of collapsing again ("paste again to reveal", per the issue).
# The registry is bounded so a long editing session can't grow it without limit.
_PASTE_COLLAPSE_MIN_LINES = 6
_PASTE_COLLAPSE_MIN_CHARS = 1000
_PASTE_REGISTRY_MAX = 100


def _paste_line_count(data: str) -> int:
    """Number of lines in ``data`` (``splitlines`` drops one trailing newline)."""

    return len(data.splitlines()) or (1 if data else 0)


def _should_collapse_paste(data: str) -> bool:
    """True when a bracketed paste is large enough to collapse to a placeholder.

    Collapses on line count OR raw length so both a many-line paste and a single
    very long line (e.g. minified JSON) are compressed in the editor."""

    if not data:
        return False
    return (
        _paste_line_count(data) >= _PASTE_COLLAPSE_MIN_LINES
        or len(data) >= _PASTE_COLLAPSE_MIN_CHARS
    )


def _paste_placeholder(counter: int, data: str) -> str:
    """The ``[Pasted text #N +M lines]`` token the editor shows for a collapse."""

    return f"[Pasted text #{counter} +{_paste_line_count(data)} lines]"


class _PlaceholderProcessor(Processor):
    """Render a dim placeholder on the FIRST input line while the buffer is empty.

    Sprint 6h₂₅ (ADR-0153, WP-3). prompt-toolkit 3.0.52 has no first-class
    placeholder for a bare :class:`BufferControl`, so this small processor
    appends the placeholder fragments only when ``document.text == ""`` (it
    disappears on the first keystroke). Operates on ``lineno == 0`` only and is
    a pure transformation, so it is headless-safe (no I/O, no app state).
    """

    def __init__(self, text: str, style: str = "class:aelix.placeholder fg:gray") -> None:
        self._text = text
        self._style = style

    def apply_transformation(
        self, transformation_input: TransformationInput
    ) -> Transformation:
        # Parameter name matches ``Processor.apply_transformation``; the old
        # ``ti`` spelling worked only because prompt_toolkit calls it
        # positionally.
        ti = transformation_input
        if ti.lineno == 0 and ti.document.text == "":
            # APPEND, don't replace: this processor is chained AFTER BeforeInput,
            # which has already prepended the ``❯ `` prefix fragments on line 0.
            # Replacing them would swallow the prefix on the idle/empty buffer —
            # the state the user stares at most — so it must reappear only after
            # a keystroke. Concatenating keeps the prefix and the placeholder
            # together: ``❯ Type your message or @path/to/file``.
            return Transformation(ti.fragments + [(self._style, self._text)])
        # #596 — a bare ``!`` / ``!!``: the sigil became the marker, so say what
        # the empty line waits for.
        text = ti.document.text
        if ti.lineno == 0 and shell_sigil(text) and not parse_input_line(text).text:
            return Transformation(ti.fragments + [(self._style, _SHELL_PLACEHOLDER)])
        return Transformation(ti.fragments)


class _HideShellSigil(Processor):
    """#596 (ADR-0287) — the typed ``!`` / ``!!`` is drawn AS the prompt marker
    (Claude Code's ``!`` prompt), so it is taken out of the line here.

    The text keeps its sigil — history, ``!!``, paste and the submit path read
    the buffer and are unchanged — and only the drawing moves it: positions past
    it shift left, and the chrome keeps the cursor from standing in front of it
    (two buffer positions would otherwise share one cell). A click on the marker
    maps to a position inside the sigil, which the same clamp moves past it.
    Backspace right after the marker deletes the sigil's last ``!``: that is how
    shell mode is left without Esc, and how ``!!`` steps down to ``!``.
    """

    def apply_transformation(
        self, transformation_input: TransformationInput
    ) -> Transformation:
        ti = transformation_input
        n = len(shell_sigil(ti.document.text)) if ti.lineno == 0 else 0
        if not n:
            return Transformation(ti.fragments)
        return Transformation(
            explode_text_fragments(ti.fragments)[n:],
            source_to_display=lambda i: max(0, i - n),
            display_to_source=lambda i: i + n,
        )


class _ModePrompt(BeforeInput):
    """A ``BeforeInput`` ``❯ `` prefix whose STYLE follows the permission mode.

    #66 item 6b. ``BeforeInput`` re-reads ``self.style`` on every
    ``apply_transformation`` (see prompt-toolkit ``processors.py``), so exposing
    ``style`` as a property that resolves the chrome's live
    ``prompt_style_provider`` makes the ❯ recolor per mode with no rebuild. The
    ``text`` stays the plain ``❯ `` string (so the placeholder processor + the
    prefix-wiring tests see it unchanged); only the color is dynamic. DEFAULT
    mode / no provider → the neutral :data:`_DEFAULT_PROMPT_STYLE` (bold cyan).
    """

    def __init__(self, chrome: AelixChrome, text: str) -> None:
        self._chrome = chrome
        super().__init__(text)  # sets self.text=text, self.style="" (ignored)

    @property
    def text(self) -> str:  # type: ignore[override]
        # #596 (ADR-0287) — in shell mode the marker IS the sigil (``! `` /
        # ``!! ``); ``_HideShellSigil`` takes it out of the line.
        sigil = self._chrome._shell_sigil_now()
        return f"{sigil} " if sigil else self._text

    @text.setter
    def text(self, value: str) -> None:
        self._text = value

    @property
    def style(self) -> str:  # type: ignore[override]
        # #596 — shell mode wins over the permission colour: a ``!`` line runs in
        # the user's shell directly, and the permission gate never sees it.
        if self._chrome._shell_sigil_now():
            return f"{self._chrome._input_styles().shell} bold"
        provider = self._chrome.prompt_style_provider
        if provider is not None:
            try:
                return provider()
            except Exception:  # noqa: BLE001 — a faulty provider must not break input
                pass
        return _DEFAULT_PROMPT_STYLE

    @style.setter
    def style(self, value: str) -> None:
        # ``BeforeInput.__init__`` assigns ``self.style = ""``; swallowed — the
        # property computes the live per-mode style on every render.
        pass


class _MarkedCompletionsMenuControl(CompletionsMenuControl):
    """``CompletionsMenuControl`` + a selected-row marker and a match counter.

    Sprint 6h₂₆ (ADR-0156). Two additive affordances over the stock control:

    * the current (highlighted) row is prefixed with :data:`_MENU_MARKER` in
      place of the single leading space the stock control emits, and
    * a synthetic trailing row renders ``(current/total)`` so the user can see
      their position in a long completion list.

    Implementation is deliberately surgical: it overrides ONLY
    :meth:`create_content` and :meth:`preferred_height`, reusing the base
    control's width / meta-column / show-meta helpers so the per-command
    description column (``display_meta``) keeps rendering unchanged. The marker
    swap relies on the documented shape of
    :func:`~prompt_toolkit.layout.menus._get_menu_item_fragments`: with
    ``space_after=True`` its first fragment is always ``("", " ")`` (a single
    leading space), so the current row swaps that fragment's text for the
    marker glyph and leaves every non-current row untouched.

    Pure :class:`~prompt_toolkit.layout.controls.UIControl`: no I/O, so it
    renders headlessly under ``DummyOutput`` (verified in the menu-control
    render tests).
    """

    def create_content(self, width: int, height: int) -> UIContent:
        complete_state = get_app().current_buffer.complete_state
        if not complete_state:
            return UIContent()

        completions = complete_state.completions
        index = complete_state.complete_index  # may be None when nothing is selected
        menu_width = self._get_menu_width(width, complete_state)
        menu_meta_width = self._get_menu_meta_width(width - menu_width, complete_state)
        show_meta = self._show_meta(complete_state)
        # 1-based display; None index (no selection) reads as the first row.
        counter = f"({(index or 0) + 1}/{len(completions)})"

        def get_line(i: int) -> StyleAndTextTuples:
            if i == len(completions):
                # Synthetic counter row pinned to the bottom of the content.
                pad = " " * max(0, (menu_width + menu_meta_width) - get_cwidth(counter) - 1)
                return to_formatted_text([(_MENU_COUNTER_STYLE, " " + counter + pad)])
            c = completions[i]
            is_current = i == index
            frags = list(
                _get_menu_item_fragments(c, is_current, menu_width, space_after=True)
            )
            # Swap the stock leading space for the marker on the current row only.
            if is_current and frags and frags[0][1] == " ":
                frags[0] = (frags[0][0], _MENU_MARKER)
            if show_meta:
                frags += self._get_menu_item_meta_fragments(c, is_current, menu_meta_width)
            return frags

        return UIContent(
            get_line=get_line,
            cursor_position=Point(x=0, y=index or 0),
            line_count=len(completions) + 1,  # +1 for the synthetic counter row
        )

    def preferred_height(
        self,
        width: int,
        max_available_height: int,
        wrap_lines: bool,
        get_line_prefix: GetLinePrefixCallable | None,
    ) -> int | None:
        complete_state = get_app().current_buffer.complete_state
        # +1 = counter row; 0 when there is nothing to show (inert / headless).
        return (len(complete_state.completions) + 1) if complete_state else 0


class _MarkedCompletionsMenu(ConditionalContainer):
    """``CompletionsMenu`` shape mounting :class:`_MarkedCompletionsMenuControl`.

    Sprint 6h₂₆ (ADR-0156). Mirrors
    :class:`~prompt_toolkit.layout.menus.CompletionsMenu` exactly (same window
    sizing, scroll offsets, scrollbar margin, z-index, and
    ``has_completions & ~is_done`` visibility filter) but swaps in the marked
    control. The synthetic counter row consumes one menu row, so at
    ``max_height`` the window scrolls (``scroll_offset`` keeps the selected row
    visible) while the counter pins to the content bottom. With no completions
    the :class:`~prompt_toolkit.layout.ConditionalContainer` filter renders
    nothing, so the menu stays inert exactly like the stock one.
    """

    def __init__(self, max_height: int = 8, scroll_offset: int = 1) -> None:
        super().__init__(
            content=Window(
                content=_MarkedCompletionsMenuControl(),
                width=Dimension(min=8),
                height=Dimension(min=1, max=max_height),
                scroll_offsets=ScrollOffsets(top=scroll_offset, bottom=scroll_offset),
                right_margins=[ScrollbarMargin(display_arrows=False)],
                dont_extend_width=True,
                style="class:completion-menu",
                z_index=10**8,
            ),
            filter=has_completions & ~is_done,
        )


# #632 (ADR-0280) — the rows a pinned chrome's pad may take: "all the spare
# ones". The pad never takes a row anything else wants, so any number at least
# as tall as a terminal means the same thing.
_ALL_SPARE_ROWS = 10_000
# #632 — the longest the bottom pin waits for a CPR answer: the settle inside
# the 2026 bracket (``AelixChrome._settle_pinned``) and the hold that keeps the
# chrome off the screen meanwhile (``_hold_for_cpr``). A local answer comes in
# milliseconds (7 ms per turn of two prints, measured in a pty); past 0.1 s it
# is a remote link, and the chrome is drawn as before #632 until it comes,
# instead of being absent and stalling the output for the round trip (with
# 0.5 s, an answer 0.5 s late kept the chrome off for 1013 ms per turn; with
# 0.1 s, 108 ms — ADR-0280 D4).
_CPR_HOLD_LIMIT = 0.1
# #632 — ``AelixChrome._fresh_cpr`` when no CPR was asked after clear(): pin
# detection waits for the next one a print asks.
_AWAIT_NEXT_CPR = object()


def _writes_vt(output: object) -> bool:
    """Whether ``output.write_raw`` reaches a terminal that interprets ANSI.

    False for prompt-toolkit's legacy ``Win32Output`` (it has the console API
    and no VT output behind it): its ``write_raw`` prints the characters
    through ``WriteConsoleW``. ``Windows10_Output`` and ``ConEmuOutput`` keep a
    ``vt100_output`` and send ``write_raw`` there.
    """

    return not hasattr(output, "get_win32_screen_buffer_info") or hasattr(output, "vt100_output")


_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _plain(ansi: str) -> str:
    """*ansi* without its escape sequences (CSI, OSC): what a row shows."""

    return _ESCAPE.sub("", ansi)


class _BottomPad(Container):
    """Spare rows above the chrome, so a pinned chrome sits on the last rows (#632).

    Inline prompt-toolkit reserves ``max(rows below its first row, last height,
    preferred)`` rows and moves that first row down only when a line is printed
    above it. When the chrome shrinks after growing — an in-flow modal
    (ADR-0159) closing, the working row going away, a stream tail committed —
    the reserved rows stay, and the body ``HSplit`` lays its children out from
    the top, so they were left empty BELOW the footer.

    ``preferred=0, max=rows()``: the pad takes only rows no other child wants, so
    it never makes the rendered region taller and cannot scroll the terminal.
    While the chrome is pinned it takes all of them: the empty band then sits
    between the transcript and the chrome, where the next ``print_above``
    writes. ``last_rows`` is the band it drew last (ADR-0280).
    """

    def __init__(self, rows: Callable[[], int]) -> None:
        self._rows = rows
        self.last_rows = 0

    def reset(self) -> None:
        pass

    def preferred_width(self, max_available_width: int) -> Dimension:
        return Dimension()

    def preferred_height(self, width: int, max_available_height: int) -> Dimension:
        return Dimension(min=0, preferred=0, max=max(0, self._rows()))

    def write_to_screen(
        self,
        screen: Screen,
        mouse_handlers: MouseHandlers,
        write_position: WritePosition,
        parent_style: str,
        erase_bg: bool,
        z_index: int | None,
    ) -> None:
        self.last_rows = write_position.height

    def get_children(self) -> list[Container]:
        return []


class _CappedWidth(Container):
    """Lays ``content`` out no wider than ``width()`` cells, from the left (#596).

    The input and the lines around it stop at the render ceiling (ADR-0219), as
    the transcript's user echo does, so the frame and the text inside it agree on
    a wide terminal. The obvious ``VSplit`` with a filler hung prompt-toolkit's
    width division in the #596 prototype; this hands the child a narrower
    ``WritePosition`` instead and leaves the rest of the row empty. Heights are
    measured at the same narrower width, so a draft wraps where it is drawn.
    """

    def __init__(self, content: AnyContainer, width: Callable[[], int]) -> None:
        self.content = to_container(content)
        self._width = width

    def _cap(self, width: int) -> int:
        try:
            return max(1, min(width, int(self._width())))
        except Exception:  # noqa: BLE001 — a faulty reader must not break the layout
            return width

    def reset(self) -> None:
        self.content.reset()

    def preferred_width(self, max_available_width: int) -> Dimension:
        return self.content.preferred_width(self._cap(max_available_width))

    def preferred_height(self, width: int, max_available_height: int) -> Dimension:
        return self.content.preferred_height(self._cap(width), max_available_height)

    def write_to_screen(
        self,
        screen: Screen,
        mouse_handlers: MouseHandlers,
        write_position: WritePosition,
        parent_style: str,
        erase_bg: bool,
        z_index: int | None,
    ) -> None:
        wp = write_position
        self.content.write_to_screen(
            screen,
            mouse_handlers,
            WritePosition(xpos=wp.xpos, ypos=wp.ypos, width=self._cap(wp.width), height=wp.height),
            parent_style,
            erase_bg,
            z_index,
        )

    def is_modal(self) -> bool:
        return self.content.is_modal()

    def get_key_bindings(self) -> KeyBindingsBase | None:
        return self.content.get_key_bindings()

    def get_children(self) -> list[Container]:
        return [self.content]


class _RoomSplit(HSplit):
    """The chrome's rows, with a call that settles what fits before each layout pass (#668).

    ``before_layout(width, height)`` runs before the rows are measured: in the
    renderer's first pass, *height* is the terminal's rows, and before the rows
    are laid out, the rows the frame got. prompt-toolkit keeps a control's text
    for the whole render once it has read it, so whatever that text depends on
    is settled before then (``AelixChrome._settle_pending_room``).
    """

    def __init__(
        self, children: Sequence[AnyContainer], *, before_layout: Callable[[int, int], None]
    ) -> None:
        super().__init__(children)
        self._before_layout = before_layout

    def preferred_height(self, width: int, max_available_height: int) -> Dimension:
        self._before_layout(width, max_available_height)
        return super().preferred_height(width, max_available_height)

    def write_to_screen(
        self,
        screen: Screen,
        mouse_handlers: MouseHandlers,
        write_position: WritePosition,
        parent_style: str,
        erase_bg: bool,
        z_index: int | None,
    ) -> None:
        self._before_layout(write_position.width, write_position.height)
        super().write_to_screen(
            screen, mouse_handlers, write_position, parent_style, erase_bg, z_index
        )


# #596 — the most rows the completion menu takes (``_MarkedCompletionsMenu``'s
# ``max_height``); its reserve is never taller.
_MENU_MAX_ROWS = 8


class _MenuReserve(Container):
    """Empty rows in the layout for the completion menu to be drawn over (#596).

    The menu is a Float, and a Float adds no height to the inline app, so it
    could only cover what lay under the cursor: on a pinned 24-row screen the
    four rows under the input — the frame line, the status row with the shell
    hint, the footer — with three or four of its entries (#508 verify V5).
    While the menu shows, this takes its height in the layout, the way a modal
    does (ADR-0159): above the input once the chrome is pinned, so the menu
    opens upward and the input keeps its row while the transcript scrolls up;
    below it otherwise, a dropdown that moves only the status row and footer.
    ``preferred=min=0`` lets a terminal too short for it shrink it, and the
    menu then takes the rows it got (``_ReservedMenuFloat``).
    """

    def __init__(self, rows: Callable[[], int]) -> None:
        self._rows = rows
        self.drawn: tuple[int, int, int] | None = None  # (render, ypos, rows)

    def reset(self) -> None:
        pass

    def preferred_width(self, max_available_width: int) -> Dimension:
        return Dimension()

    def preferred_height(self, width: int, max_available_height: int) -> Dimension:
        rows = max(0, self._rows())
        return Dimension(min=0, preferred=rows, max=rows)

    def write_to_screen(
        self,
        screen: Screen,
        mouse_handlers: MouseHandlers,
        write_position: WritePosition,
        parent_style: str,
        erase_bg: bool,
        z_index: int | None,
    ) -> None:
        if write_position.height > 0:
            render = get_app().render_counter
            self.drawn = (render, write_position.ypos, write_position.height)

    def get_children(self) -> list[Container]:
        return []


class _ReservedMenuFloat(Float):
    """The completion menu's Float, drawn exactly over a :class:`_MenuReserve` (#596).

    ``top`` and ``height`` are read by prompt-toolkit's ``_draw_float`` after the
    body is written, so they are the rows the reserve got in THIS render; with
    none (no menu, a modal, the CPR hold) the height is 0 and nothing is drawn.
    ``xcursor`` still puts it under the token being completed.
    """

    def __init__(self, content: AnyContainer, reserves: Sequence[_MenuReserve]) -> None:
        self._reserves = tuple(reserves)
        super().__init__(content=content, xcursor=True)

    def _drawn(self) -> tuple[int, int] | None:
        try:
            render = get_app().render_counter
        except Exception:  # noqa: BLE001 — no app → nothing reserved
            return None
        for reserve in self._reserves:
            if reserve.drawn is not None and reserve.drawn[0] == render:
                return reserve.drawn[1], reserve.drawn[2]
        return None

    @property  # type: ignore[override]
    def top(self) -> int | None:
        drawn = self._drawn()
        return drawn[0] if drawn is not None else 0

    @top.setter
    def top(self, value: int | None) -> None:
        pass  # ``Float.__init__`` assigns it; the property computes it per render

    @property  # type: ignore[override]
    def height(self) -> int:
        drawn = self._drawn()
        return drawn[1] if drawn is not None else 0

    @height.setter
    def height(self, value: object) -> None:
        pass


class AelixChrome:
    """The persistent prompt-toolkit Application + live bottom regions.

    The host (``run_tui``) wires :attr:`on_interrupt` (Ctrl+C during a turn) and
    toggles :meth:`set_running` around each turn. Extensions reach the setters
    through :class:`~aelix_coding_agent.tui.context.AelixTUIContext`.
    """

    def __init__(
        self,
        *,
        console: Console | None = None,
        history_path: str | None = None,
        pt_input: Input | None = None,
        pt_output: Output | None = None,
        prompt: str = "» ",
        time_fn: Callable[[], float] = time.monotonic,
        extension_shortcuts: Callable[[], dict[str, Any]] | None = None,
        detach_key: bool = False,
    ) -> None:
        self._console = console if console is not None else Console()
        # #775 (ADR-0298) — Ctrl+B moves the one running foreground delegation
        # into a background job. Bound at construction, only while background
        # jobs are on (``run_tui`` passes ``jobs is not None``); off, Ctrl+B is
        # prompt_toolkit's emacs ``backward-char`` as before. The host wires the
        # two callbacks once its jobs UI exists.
        self._detach_key = detach_key
        self.detach_ready: Callable[[], bool] | None = None
        self.on_detach: Callable[[], bool] | None = None
        # Set synchronously where the host schedules an abort of the turn (Esc,
        # Ctrl+C, SIGTERM/SIGHUP, ``/quit`` mid-turn: :meth:`note_interrupt`),
        # cleared when the turn ends: a Ctrl+B that follows in the same loop
        # turn is not taken, and a move already under way is refused (R14, R20).
        self.interrupt_pending = False
        self._prompt = prompt
        self._time = time_fn  # injectable clock (spinner cadence; tests)
        # CSI 2026 bracket depth (ADR-0194) — merges overlapping brackets from
        # concurrent print_above callers; see _sync_update.
        self._sync_depth = 0
        # Issue #20 — LIVE provider of extension shortcuts ({key_spec:
        # ExtensionShortcut}). Key SPECS are enumerated once at KeyBindings
        # build time (prompt-toolkit bindings are pre-registered), but the
        # HANDLER is re-looked-up through this provider on every fire, so a
        # #24 reload's handler swaps take effect immediately. Known W1
        # limitation: a shortcut key ADDED by a reloaded extension binds on
        # the next TUI start (the KeyBindings table is built once).
        self._extension_shortcuts_provider = extension_shortcuts
        # Live async shortcut-handler tasks — held so the fire-and-forget
        # coroutines are drained via done-callback (no "Task exception was
        # never retrieved" GC noise); see _fire_extension_shortcut.
        self._shortcut_tasks: set[asyncio.Task[Any]] = set()
        self.on_interrupt: Callable[[], None] | None = None
        # Steer / follow-up callbacks (Sprint 6h₁₂e — queue-while-running). Fired
        # from the Enter / Alt+Enter bindings ONLY while a turn is running, so the
        # serialized _input_loop is bypassed (the host wires these to harness
        # steer()/follow_up() concurrently — mirror of the on_interrupt pattern).
        self.on_steer: Callable[[str], None] | None = None
        self.on_follow_up: Callable[[str], None] | None = None
        # #701 (ADR-0292) — asked first when Enter or Alt+Enter sends a line
        # while a turn runs: ``None`` when it is not a command (it steers or
        # follows up, as before); ``("ran", "")`` when the host ran it; or
        # ``("refused", why)``, and the line stays in the input with *why* on
        # the row under it. A typed ``/`` line never reaches the model as text.
        self.on_mid_turn_command: Callable[[SubmittedLine], tuple[str, str] | None] | None = None
        # The draft a mid-turn command was refused for, and why; drawn on the
        # status row while the input still holds that draft and a turn runs.
        self._command_refusal: tuple[str, str] | None = None
        # Ctrl+T toggles thinking-block visibility; Alt+Up restores queued
        # steer/follow-up messages back into the editor (Sprint 6h₁₅, ADR-0123).
        self.on_thinking_toggle: Callable[[], None] | None = None
        self.on_dequeue: Callable[[], None] | None = None
        # Ctrl+V paste-image (pi parity ``interactive-mode.ts:2430-2450``,
        # Sprint 6h₁₉, ADR-0127). Fires a host-wired callback that reads the
        # clipboard image, writes it to a temp file, and inserts the path at
        # the cursor. None in headless tests / when no host is attached.
        self.on_image_paste: Callable[[], None] | None = None
        # Ctrl+G external-editor (pi parity, Sprint 6h₂₃, ADR-0131). Fires a
        # host-wired callback that snapshots the current editor text into a
        # temp file, suspends prompt-toolkit via ``in_terminal``, spawns
        # ``$EDITOR`` (or ``vi`` fallback), then replaces the editor text with
        # the edited result. None in headless tests / when no host is attached.
        self.on_external_editor: Callable[[], None] | None = None
        # shift+tab cycles the permission posture (WP-0, ADR-0157). Fires a
        # host-wired callback (``run_tui._cycle_permission``) that advances
        # ``PermissionPosture.cycle()`` + repaints the footer badge. Safe idle or
        # mid-turn (it only flips a field + repaints; the gate reads the posture
        # on the next tool_call under its lock). None in headless tests.
        self.on_permission_cycle: Callable[[], None] | None = None
        # #66 item 6b — a host-wired provider returning the prompt-toolkit style
        # for the ``❯ `` input prefix, following the permission mode (single
        # source: ``MODE_META[...].badge_style``). ``None`` (headless / no
        # posture) → the neutral bold-cyan default (:data:`_DEFAULT_PROMPT_STYLE`).
        self.prompt_style_provider: Callable[[], str] | None = None
        # #596 (ADR-0287) — Enter on a ``!`` / ``!!`` line while a turn runs: the
        # host runs the command at once instead of steering the line to the model
        # (pi checks for ``!`` before its streaming-steer branch); Alt+Enter
        # (``after_turn=True``) queues it to run once the turn is over. ``None``
        # (headless) → the line steers, as before. "A turn runs" is
        # :meth:`shell_busy`: the chrome's own turn, or whatever ``busy_provider``
        # says holds the session — an extension's turn, a compaction, a command
        # the input loop is still running. ``shell_running`` says a ``!`` command
        # is running; Enter on another one is refused then, as pi refuses it.
        self.on_shell: Callable[..., None] | None = None
        self.busy_provider: Callable[[], bool] | None = None
        self.shell_running: Callable[[], bool] | None = None
        # #682 — aelix is stopped (#663, ADR-0289 D4): every ``!`` line is
        # refused, and the shell hint says so. ``None`` (headless) → never.
        self.stopped_provider: Callable[[], bool] | None = None
        # #596 — the live theme the input marks are coloured from (``@`` references
        # take ``accent``, shell mode takes ``shell``), the width under the user's
        # render ceiling (ADR-0219) the input frame stops at, and the footer's base
        # style (the theme's ``statusline`` role). ``None`` (headless) → the
        # default colours, the terminal's columns and an undimmed footer.
        self.input_theme: Callable[[], Theme | None] | None = None
        self.render_width: Callable[[], int] | None = None
        self.footer_style_provider: Callable[[], str] | None = None
        self._styles_key: tuple[object, bool] | None = None
        self._styles: InputStyles | None = None

        # === state the live regions read ===
        self._status: dict[str, str] = {}
        # #66 item 2 — monotonic timestamp of the last idle empty-buffer Ctrl+C
        # (via ``self._time``); a second press within ``_CTRL_C_EXIT_WINDOW``
        # requests EOF. ``None`` = not armed. Reset on line-clear / exit / expiry.
        self._last_ctrl_c: float | None = None
        # #654 — when an abort last gave input back (:meth:`note_abort_gave_back`). A
        # Ctrl+C within ``_CTRL_C_EXIT_WINDOW`` of it does not clear what just came back.
        self._gave_back_at: float | None = None
        self._footer_line: str = ""
        self._footer_agent_profile: str | None = None
        self._header_line: str = ""
        self._breadcrumb_line: str = ""
        self._working_message: str | None = None
        self._working_visible: bool = False
        self._running: bool = False
        # Sprint 6h₂₅ (ADR-0153, WP-3) — turn-elapsed clock. ``set_running(True)``
        # stamps a monotonic start; ``_render_working`` renders ``({elapsed}s)``
        # while running, ticking with the existing ``refresh_interval`` repaints
        # (no extra loop). Reset to None on ``set_running(False)``.
        self._run_started: float | None = None
        # #702 — how long the run that just ended took, on the same clock, for
        # the line the turn leaves (``last_run_seconds``).
        self._last_run_seconds: float | None = None
        self._spinner_frames: tuple[str, ...] = _DEFAULT_SPINNER
        self._spinner_index: int = 0
        # Spinner advances by wall-clock time (not render cadence) so its speed
        # is stable regardless of repaint frequency (ADR-0105 review).
        self._spinner_interval: float = 0.08
        self._spinner_last: float = 0.0
        self._widgets_above: dict[str, list[str]] = {}
        self._widgets_below: dict[str, list[str]] = {}
        # #596 (ADR-0287) — the pending area: ``!`` commands run during a turn,
        # drawn under the stream until the turn is over (pi's
        # ``pendingMessagesContainer``). ANSI rows, set whole by the host.
        self._pending_rows: list[str] = []
        # #668 — a row is free for pi's ``Spacer(1)`` above the queued lines
        # (``QueuedMessages.compose``); drawn by ``_pending_spacer_drawn``.
        self._pending_spacer = False
        # #668 — which of ``_pending_rows`` is the hint under the queued lines,
        # and whether the frame has a row spare for the spacer and for the hint
        # (``_settle_pending_room``, before each layout pass).
        self._pending_hint_row: int | None = None
        self._pending_room: tuple[bool, bool] = (True, True)

        history: History = FileHistory(history_path) if history_path else InMemoryHistory()
        # multiline=True so the editor holds newlines: a bracketed multi-line
        # paste keeps its line breaks (was mangled under multiline=False), and
        # Ctrl+J inserts an explicit newline (see _build_key_bindings). Enter
        # still SUBMITS — our app-level "enter" binding overrides the default
        # multiline "insert newline" behaviour. (ADR-0121 — pi uses Shift+Enter
        # for newline, but prompt-toolkit 3.0.52 maps the Shift+Enter CSI-u
        # sequence to plain c-m, indistinguishable from Enter, so Ctrl+J is the
        # achievable explicit-newline key.)
        self.buffer = Buffer(name="input", multiline=True, history=history)
        # #596 — the cursor never stands in front of a sigil drawn as the marker.
        self.buffer.on_cursor_position_changed += self._keep_cursor_after_sigil
        self.buffer.on_text_changed += self._keep_cursor_after_sigil
        # #701 — an edit takes a mid-turn command's refusal away for good.
        self.buffer.on_text_changed += self._drop_command_refusal
        # Submitted lines flow through a queue (loop-agnostic at construction;
        # robust to input arriving before/after a get_input() call).
        self._input_queue: asyncio.Queue[str | _Eof | NoticeWake] = asyncio.Queue()
        # #722 — called after a modal is mounted or unmounted (the notice waker
        # re-checks its "no dialog open" gate), and the footer's jobs segment
        # (width → text, or ``None``), drawn ahead of the footer line.
        self.on_modal_change: Callable[[], None] | None = None
        self.jobs_segment: Callable[[int], str | None] | None = None
        # #612 (fix round 1, V-F3) — who waits for the modal slot to be empty
        # (:meth:`until_no_modal`): a delegated child's approval dialog.
        self._no_modal_waiters: list[asyncio.Future[None]] = []
        # #612 (fix round 2, F2) — raised each time the modal on screen changes
        # (:meth:`modal_generation`): a child's dialog holds approving keys again
        # when it is back on top after a modal mounted over it closed.
        self._modal_generation = 0
        # Issue #81 — pasted-text collapse. ``_paste_registry`` maps a live
        # ``[Pasted text #N +M lines]`` placeholder → its original text; the
        # placeholder is what the editor shows, and ``_expand_pastes`` substitutes
        # the original back in at submit so the model gets the full content.
        # ``_paste_counter`` is monotonic across the session (the #N never resets,
        # like Claude Code). ``_last_pasted_raw`` remembers the most recent
        # collapsed paste so an immediately-repeated identical paste reveals the
        # raw text instead of collapsing a second time.
        self._paste_registry: dict[str, str] = {}
        self._paste_counter: int = 0
        self._last_pasted_raw: str | None = None
        # The placeholder inserted for ``_last_pasted_raw`` — so an immediately
        # repeated identical paste REPLACES that placeholder with the raw text
        # (a true "reveal") instead of appending a second, still-expandable copy.
        self._last_placeholder: str | None = None
        # #654 — the line last submitted from idle, until its turn ends: the text
        # sent, the box as it read, and the paste entries that reading names. Apart
        # from the registry, which submit empties (:meth:`give_back_text`).
        self._submitted_line: tuple[str, str, dict[str, str]] | None = None

        # Modal overlays (dialogs / custom components) live as Floats over the
        # main content; the overlay manager appends/removes from this list. The
        # completions dropdown is a permanent leading Float anchored to the cursor
        # — inert until ``set_command_completer`` installs a completer (no
        # completions → nothing renders); kept first so transient overlays
        # (``add_float``) draw above it.
        # #596 — drawn over rows the layout reserves for it while it shows
        # (``_MenuReserve``): above the input once the chrome is pinned, below it
        # otherwise. It used to hang under the cursor and cover what was there.
        self._menu_above = _MenuReserve(lambda: self._menu_rows() if self._pinned else 0)
        self._menu_below = _MenuReserve(lambda: 0 if self._pinned else self._menu_rows())
        self._completions_float = _ReservedMenuFloat(
            # Sprint 6h₂₆ (ADR-0156): the marked menu adds a selected-row marker
            # and a (current/total) match counter; otherwise identical to the
            # stock CompletionsMenu(max_height=8, scroll_offset=1).
            content=_MarkedCompletionsMenu(max_height=_MENU_MAX_ROWS, scroll_offset=1),
            reserves=(self._menu_above, self._menu_below),
        )
        self._floats: list[Float] = [self._completions_float]
        # Sprint 6h₂₈ (ADR-0159) — the in-flow modal slot. A captured modal
        # (``/model`` picker, ``/settings``, the WP-0 approval dialog, …) is
        # mounted HERE rather than as a centered ``Float``: a Float never
        # contributes to the non-fullscreen app's rendered height
        # (``FloatContainer.preferred_height`` delegates to the body only), so a
        # modal taller than the few rows the inline app owns at the terminal
        # bottom overflowed below the edge and clipped (the user-reported "Yes/No
        # is cut off"). Mounting the modal as a real HSplit child ABOVE the input
        # makes the body's preferred height grow to include it, so the renderer
        # allocates the taller region (capped at terminal rows) and the terminal
        # scrolls prior scrollback UP — the whole modal renders, never clipped.
        # ``None`` → the placeholder (0 rows) renders, so the slot is invisible
        # when idle. Set BEFORE the app is built (``_render_modal_slot`` reads it).
        self._modal: AnyContainer | None = None
        # #701 — the modals mounted under the one on screen, each with the
        # window to focus when it is on top again. A dialog the turn opens (a
        # tool approval) can mount over a picker the user opened mid-turn; the
        # picker comes back when it closes instead of being left unanswered.
        self._modal_stack: list[tuple[AnyContainer, AnyContainer | None]] = []
        self._modal_focus: AnyContainer | None = None
        # A zero-row idle placeholder — measured to contribute 0 rows, so the
        # slot adds no gap to the chrome when no modal is open.
        self._modal_placeholder: Window = Window(height=0)
        # #632 (ADR-0280) — ``_pinned`` is set once the chrome reaches the
        # terminal bottom with no modal open, i.e. the transcript has filled the
        # screen; from then on ``_BottomPad`` keeps the chrome on the last rows,
        # until clear() empties the screen. ``_pin_failed`` latches a failure of
        # the private repaint the pin leans on (``_settle_pinned``): the chrome
        # then lays out as it did before #632 for the rest of the session.
        # ``_band_rows`` is the empty band above the chrome at the last render
        # whose height was known; ``_hold_since`` times ``_hold_for_cpr``.
        # ``_restart_seq`` counts what starts the renderer over — every print
        # and clear() — so a settle that outlived one does nothing;
        # ``_fresh_cpr`` is the CPR answer pin detection waits for after
        # clear() or a resize (an answer to a query asked before them
        # describes a screen that is gone).
        self._pinned = False
        self._pin_failed = False
        self._band_rows = 0
        self._hold_since: float | None = None
        self._restart_seq = 0
        self._fresh_cpr: object | None = None
        self._noted_size: object | None = None
        self._input_row: ConditionalContainer | None = None
        self._pad = _BottomPad(lambda: _ALL_SPARE_ROWS if self._pinned else 0)
        self._input_window: Window | None = None
        self.app: Application[None] = self._build_app(pt_input, pt_output)

    # === layout ============================================================

    def _build_app(self, pt_input: Input | None, pt_output: Output | None) -> Application[None]:
        height1 = Dimension(min=1, max=1)

        def _ansi_row(
            getter: Callable[[], str], *, gate_visible: bool = False
        ) -> ConditionalContainer:
            # A 1-row chrome line. Windows take no ``filter``; conditional
            # visibility goes on a ConditionalContainer wrapper.
            cond = renderer_height_is_known
            if gate_visible:
                cond = cond & Condition(lambda: self._working_visible or self._running)
            return ConditionalContainer(
                Window(
                    FormattedTextControl(lambda: ANSI(getter())),
                    height=height1,
                    dont_extend_height=True,
                    style="class:aelix.chrome",
                ),
                filter=cond,
            )

        # WP-8 (Feature 5) — the footer is the ONE chrome row that may grow to
        # multiple lines (the mockup-A multi-line statusline). Unlike the fixed
        # ``height1`` helper above, it carries a ``min=1`` Dimension with NO fixed
        # ``max`` so ``self._footer_line`` may hold ``\n``-separated rows. Header /
        # breadcrumb / status stay single-line (they still use ``_ansi_row`` and
        # their setters strip ``\n``). ``dont_extend_height`` keeps it as tall as
        # its content (1 row in the default single-line mode).
        #
        # #596 — the Window's style carries the theme's ``statusline`` colour, so
        # the footer reads as a layer under the input. On the Window rather than
        # around the text: a segment's own colour wins over it, and its trailing
        # ``\x1b[0m`` falls back to it instead of to full-strength default.
        def _footer_row() -> ConditionalContainer:
            return ConditionalContainer(
                Window(
                    FormattedTextControl(lambda: ANSI(self._render_footer())),
                    height=Dimension(min=1),
                    dont_extend_height=True,
                    style=self._footer_style,
                ),
                filter=renderer_height_is_known,
            )

        header = ConditionalContainer(
            Window(
                FormattedTextControl(lambda: ANSI(self._header_line)),
                height=height1,
                dont_extend_height=True,
            ),
            filter=renderer_height_is_known & Condition(lambda: bool(self._header_line)),
        )
        # Dedicated breadcrumb row (6h₁₀e §D): descriptor breadcrumb chains land
        # here (``set_breadcrumb_line``) so they no longer collide with the
        # ``set_header`` factory line. Same CPR + non-empty gate as the header.
        breadcrumb = ConditionalContainer(
            Window(
                FormattedTextControl(lambda: ANSI(self._breadcrumb_line)),
                height=height1,
                dont_extend_height=True,
            ),
            filter=renderer_height_is_known & Condition(lambda: bool(self._breadcrumb_line)),
        )
        # height grows with multi-line content up to 10 rows, then the buffer
        # scrolls internally (keeps the chrome from pushing scrollback off-screen).
        #
        # ``dont_extend_height`` is the load-bearing attribute here. Without it the
        # editor was the ONE body child with ``max (10) > preferred``, so prompt-
        # toolkit's ``HSplit._divide_heights`` handed it every spare row after the
        # ``preferred`` pass (``containers.py`` "increase until we use all the
        # available space"). At IDLE the inline renderer reserves
        # ``max(min_available, last_screen_height, preferred)`` rows and only
        # ``renderer.reset()``/``erase()`` (fired inside ``run_in_terminal``) clear
        # that floor — so between turns the reserved height stays frozen at the
        # TALLEST recent turn and the editor absorbed the slack, creeping upward a
        # row at a time over a session. A pinned ``preferred=1`` (the earlier
        # attempt) only moved the START row; the ``max`` pass still fed the editor
        # the whole floor (an empty buffer resolved to 10 rows under a 20-row
        # floor). ``dont_extend_height=True`` makes ``_merge_dimensions`` clamp the
        # reported ``max`` down to the ``preferred`` (== the buffer's line count),
        # so the editor is CONTENT-DRIVEN: it can no longer grow past its own text.
        # The spare rows fall through to the HSplit's remaining-space filler
        # instead of ratcheting the editor. This is a pure LAYOUT attribute — it
        # adds no erase/redraw and stays off the flicker path.
        #
        # ``preferred`` is intentionally LEFT UNSPECIFIED: an explicit value makes
        # ``_merge_dimensions`` ignore the control's content height, which is
        # exactly what we now want to honour (empty -> 1, 3-line draft -> 3,
        # capped at ``max=10`` with internal scroll beyond). ``min=1`` keeps a
        # baseline row; the sibling body rows already use ``dont_extend_height``.
        # Sprint 6h₂₅ (ADR-0153, WP-3) — a live ``❯ `` input prefix (bold cyan)
        # plus a dim empty-buffer placeholder. Both are pure ``BufferControl``
        # input processors (no I/O), so they render headlessly under DummyOutput.
        # BeforeInput draws the prefix BEFORE the placeholder/text on line 0.
        input_window = Window(
            BufferControl(
                self.buffer,
                input_processors=[
                    # #596 — first, so the marker below lands where the sigil was.
                    _HideShellSigil(),
                    # #66 item 6b — the ❯ prefix color follows the permission mode
                    # (``_ModePrompt`` reads ``self.prompt_style_provider`` live).
                    _ModePrompt(self, _INPUT_PREFIX),
                    _PlaceholderProcessor(_INPUT_PLACEHOLDER),
                ],
                # #596 — ``@`` references coloured as typed.
                lexer=InputLexer(self._input_styles),
            ),
            wrap_lines=True,
            height=Dimension(min=1, max=10),
            dont_extend_height=True,
        )
        self._input_window = input_window

        # #596 (ADR-0287) — a line above and below the input, as pi's editor and
        # Claude Code's prompt draw them: the theme's ``dim``, or its ``shell``
        # colour in shell mode. ``char`` fills the row, so the line is as wide as
        # the frame it sits in. The frame (both lines and the input) stops at the
        # render ceiling, as the transcript does.
        def _frame_line() -> Window:
            return Window(
                height=height1,
                char=self._frame_line_char,
                style=self._frame_line_style,
                dont_extend_height=True,
            )

        input_frame = _CappedWidth(
            HSplit([_frame_line(), input_window, _frame_line()]), self._chrome_width
        )
        # Sprint 6h₂₈ (ADR-0159) — the in-flow modal slot. A DynamicContainer
        # re-resolves its child every render via ``_render_modal_slot`` (a plain
        # ConditionalContainer can't SWAP which container it shows — it only
        # toggles a FIXED child's visibility — so DynamicContainer is required to
        # mount/unmount the active modal). Placed ABOVE ``input_window`` so the
        # modal renders in the same in-flow zone as widgets_above / the stream
        # tail / the autocomplete menu — "below the chat, above the prompt".
        modal_slot = DynamicContainer(self._render_modal_slot)
        # #66 item 3 (corrected) — while an in-flow modal (picker / settings) is
        # open the user types INTO the modal, so the chat input row ("❯ Type your
        # message…") is unused and confusing. HIDE ONLY the input row; the chat
        # scrollback keeps its natural height, exactly as before (this is NOT the
        # reverted full-screen picker behaviour). ``self._input_window`` still points at
        # the RAW Window (set above) so focus() / focus_input() target the live
        # control and ``focused_element`` below stays valid; the
        # ConditionalContainer only toggles VISIBILITY. Non-capturing floats
        # (autocomplete / toasts) use add_float — is_modal_open() stays False for
        # them — so the input stays visible while a completion menu is open.
        # #632 — ``hold`` draws no row in the repaint before a CPR answer while
        # a pinned chrome has a band open: drawn then, the chrome would sit under
        # the printed lines and jump to the bottom one round trip later
        # (``_hold_for_cpr``). The other rows are gated on the CPR already.
        hold = Condition(self._hold_for_cpr)
        # #596 — the row holds the framed input; the frame hides with it.
        input_conditional = ConditionalContainer(
            input_frame, filter=Condition(lambda: not self.is_modal_open()) & ~hold
        )
        self._input_row = input_conditional
        # #66 item 5 — the "Working…" row sits ABOVE the input (was below).
        # gate_visible keeps it at 0 rows when idle (no blank gap), and it
        # renders below any open modal_slot (no collision).
        working_row = _ansi_row(self._render_working, gate_visible=True)
        # A 1-row breathing gap between the "Working…" row and the input. Gated on
        # the SAME working-visible condition as the working row so the gap only
        # appears while a turn runs (no permanent blank line when idle) — AND on
        # ``not is_modal_open()`` so it collapses with the input row it separates
        # (a modal opening mid-turn hides the input, so the gap has nothing to
        # separate and would otherwise leave a stray blank row above the modal).
        working_spacer = ConditionalContainer(
            Window(height=1),
            filter=renderer_height_is_known
            & Condition(
                lambda: (self._working_visible or self._running)
                and not self.is_modal_open()
            ),
        )
        # ``widgets_above``/``widgets_below`` stay UNGATED on purpose. An empty
        # ``FormattedTextControl`` reports ``line_count == 1``, so each holds a
        # permanent 1-row floor — that row is a LAYOUT STABILISER, not dead space.
        # The streaming tail lives in ``widgets_above``: ``shell.py`` writes it via
        # ``set_widget("__stream__", …)`` and clears it with a falsy tail, which
        # POPS the key — so an empty dict is a normal MID-STREAM state. The clear
        # runs inside ``print_above_many``'s ``apply_before_redraw`` hook, i.e.
        # inside the erase/CPR two-phase fold-in the round-3 flicker fix made
        # atomic. Gating these rows on non-empty (tried, reverted) turned every
        # mid-stream clear from an atomic CONTENT update into a HEIGHT change,
        # shifting the input/status/footer by a row on each chunk — worse flicker
        # than the blank row it reclaimed. See the lifecycle regression test in
        # ``tests/tui/test_input_box_height.py``.
        self._stream_slot = ConditionalContainer(
            Window(
                FormattedTextControl(self._render_widgets_above),
                dont_extend_height=True,
            ),
            filter=~hold,
        )
        # #596 (ADR-0287) — the pending area, under the stream tail: a ``!``
        # command run during a turn is drawn here, not committed among the
        # answer's lines (verify V4: committed, it split a sentence and a tool's
        # output). Rows only while it holds any, each already cut to the width;
        # hidden under a modal, which needs the rows.
        self._pending_slot = ConditionalContainer(
            Window(
                FormattedTextControl(self._render_pending_rows),
                dont_extend_height=True,
                wrap_lines=False,
            ),
            filter=~hold & Condition(lambda: bool(self._pending_rows) and not self.is_modal_open()),
        )
        # #668 — ``_RoomSplit`` settles, before each layout pass, whether the
        # frame has a row spare for the queued lines' spacer and hint.
        body = self._body = _RoomSplit(
            [
                self._pad,
                header,
                breadcrumb,
                self._stream_slot,
                self._pending_slot,
                ConditionalContainer(modal_slot, filter=~hold),
                working_row,
                working_spacer,
                ConditionalContainer(self._menu_above, filter=~hold),
                input_conditional,
                ConditionalContainer(self._menu_below, filter=~hold),
                ConditionalContainer(
                    Window(
                        FormattedTextControl(self._render_widgets_below),
                        dont_extend_height=True,
                    ),
                    filter=~hold,
                ),
                _ansi_row(self._render_status),
                _footer_row(),
            ],
            before_layout=self._settle_pending_room,
        )
        layout = Layout(
            FloatContainer(content=body, floats=self._floats),
            focused_element=input_window,
        )
        app = Application(
            layout=layout,
            key_bindings=self._build_key_bindings(),
            full_screen=False,
            # Sprint 6h₂₄ v2 — flicker fix. The chrome's redraw cadence is what
            # the user perceives as "the bottom UI flickers": every
            # ``refresh_interval`` tick re-evaluates the spinner + status + tail
            # widget, and ``min_redraw_interval`` is the floor for how often
            # those re-evaluations flush to the terminal. At 50 ms (20 FPS) both
            # the working spinner and the tail-widget rerenders thrash visibly
            # during a token stream. The actual perceptual smoothness of a
            # spinner sits around 10 Hz (the human flicker threshold for small
            # glyph changes is ~16 Hz), so 100 ms keeps motion live while
            # halving the terminal write rate. ``min_redraw_interval`` lifted to
            # 80 ms (12.5 FPS) so back-to-back ``invalidate`` calls (e.g. tail
            # + status + footer in the same loop tick) coalesce into one frame.
            refresh_interval=0.1,
            min_redraw_interval=0.08,
            input=pt_input,
            output=pt_output,
            after_render=self._note_render,
        )
        # Alt+Enter (ADR-0119 follow-up) is the 2-key sequence ("escape",
        # "enter"), which makes Esc a PREFIX key — so a standalone Esc (the
        # "esc to cancel" affordance while a turn runs) would otherwise wait
        # ~0.5s (``ttimeoutlen`` default) before flushing. ``ttimeoutlen`` is an
        # instance attribute (NOT a constructor kwarg in this prompt-toolkit
        # version); shrink it so single-Esc stays snappy while Alt+Enter still
        # registers (its esc+enter bytes arrive together within the window).
        app.ttimeoutlen = 0.05
        return app

    def _build_key_bindings(self) -> KeyBindings:
        kb = KeyBindings()

        # #671 — these are the Application's bindings, so they apply under any
        # capturing modal for every key the modal does not bind itself, and they
        # beat a modal's ``<any>`` (prompt_toolkit runs the specific binding).
        # Those that read or edit the input line, submit or queue it, or quit
        # acted on the one the modal hides: Alt+Enter queued it for the model,
        # Ctrl+D quit, Tab completed in it, Ctrl+G opened it in ``$EDITOR``. They
        # are off while a modal is open: the key goes to the modal's bindings or
        # to prompt_toolkit's defaults, on the modal's own buffer when it has one
        # (pi routes keys to the focused component only). Esc and Ctrl+C stay,
        # and a modal that takes them wins: Esc touches no input, and under a
        # modal Ctrl+C leaves the input alone (fix round 2, below).
        input_keys = Condition(lambda: not self.is_modal_open())

        # Sprint 6h₁₂e — Enter is NO LONGER gated on ``not self._running``: the
        # input editor stays live during a turn so Enter mid-turn steers (pi
        # interactive-mode parity). The idle path is unchanged (feeds the queue).
        #
        # Both ``enter`` (c-m / CR) and ``c-j`` (LF) submit: with ``multiline=True``
        # the prompt-toolkit defaults would treat c-j (and c-m) as "insert newline",
        # but in this terminal/parser both CR and LF are how "Enter" is delivered
        # (the pipe-input tests feed ``\n`` = c-j to submit), so we bind BOTH to the
        # accept handler to keep submit working. Manual newline entry is via
        # backslash-continuation (a single ``\`` before the cursor — see below); pi
        # uses Shift+Enter, but prompt-toolkit 3.0.52 collapses the Shift+Enter
        # CSI-u sequence to c-m (== Enter), so a distinct newline key isn't
        # available (ADR-0121).
        @kb.add("enter", filter=input_keys)
        @kb.add("c-j", filter=input_keys)
        def _accept(event: object) -> None:
            # When the completions menu has a highlighted entry, Enter confirms it
            # (applies + closes the menu) rather than submitting the line — the
            # conventional autocomplete contract. Only submit when no completion
            # is currently selected.
            complete_state = self.buffer.complete_state
            if complete_state is not None and complete_state.current_completion is not None:
                self.buffer.apply_completion(complete_state.current_completion)
                return
            text = self.buffer.text
            # Backslash-continuation: an ODD run of backslashes right before the
            # cursor inserts a newline there instead of submitting (manual
            # multi-line entry — same idiom Claude Code uses; terminal-independent).
            # One ``\`` is consumed; ``\\`` is a literal backslash + submit. #700 —
            # the run is read before the CURSOR, wherever it is in the draft: it
            # was read at the end of the buffer, with the cursor required there,
            # so ``abc\|def`` sent the line.
            before = self.buffer.document.text_before_cursor
            trailing = len(before) - len(before.rstrip("\\"))
            if trailing % 2 == 1:
                self.buffer.delete_before_cursor(1)
                self.buffer.insert_text("\n")
                return
            # Issue #81 — expand any collapsed-paste placeholders back to their
            # original text so the model receives the full content (the editor
            # only ever displayed the compact ``[Pasted text …]`` placeholder).
            # History stores the EXPANDED text so an Up-arrow recall is
            # self-contained even after the registry is cleared on submit.
            submit_text = self._expand_pastes(text)
            # #596 (ADR-0287) — what Enter does is read off the TYPED buffer, as
            # the input draws it, and the pastes are expanded after: a collapsed
            # paste that begins with ``!`` is a prompt here as on screen (verify
            # V1), and ``!`` typed before one stays a ``!`` command (Codex 596-06).
            parsed = submitted_input(text, self._expand_pastes)
            if parsed.kind in ("bash", "bash_transient") and self.on_shell is not None:
                if parsed.text and self._shell_running_now():
                    # pi's "A bash command is already running": refused, the draft
                    # kept. The status row already says so (``shell_hint``).
                    self.invalidate()
                    return
                if self.shell_busy():
                    # Mid-turn (or under a command) the line runs now, as pi's
                    # does (its ``!`` branch precedes the streaming-steer one),
                    # and the turn goes on. Before #596 it was steered as text. A
                    # bare sigil runs nothing, here as at idle.
                    _consume(submit_text)
                    if parsed.text:
                        self.on_shell(parsed)
                    return
            # #701 (ADR-0292) — a command typed while a turn runs is run or
            # refused here, never steered to the model as text.
            if self._running and submit_text.strip() and _mid_turn(submit_text, parsed):
                return
            # Mid-turn Enter steers (injects into the running turn) instead of
            # feeding the serialized input queue — bypasses _input_loop, which is
            # blocked awaiting harness.prompt(). Idle / no-callback → normal submit.
            if self._running and submit_text.strip() and self.on_steer is not None:
                self.buffer.reset()
                with contextlib.suppress(Exception):
                    self.buffer.history.append_string(submit_text)
                self._reset_paste_state()
                # #667 — with its classification, should the turn end first.
                self.on_steer(SubmittedLine(submit_text, parsed))
                return
            self.buffer.reset()
            # The queue accept path bypasses prompt-toolkit's normal handler, so
            # record history explicitly.
            if submit_text.strip():
                with contextlib.suppress(Exception):
                    self.buffer.history.append_string(submit_text)
                self._submitted_line = (
                    submit_text,
                    text,
                    {p: d for p, d in self._paste_registry.items() if p in text},
                )
            self._reset_paste_state()
            # #596 — the classification travels with the text, so the input loop
            # runs what was drawn rather than re-reading the expanded line.
            self._input_queue.put_nowait(SubmittedLine(submit_text, parsed))

        def _consume(submit_text: str) -> None:
            self.buffer.reset()
            with contextlib.suppress(Exception):
                self.buffer.history.append_string(submit_text)
            self._reset_paste_state()

        def _mid_turn(submit_text: str, parsed: ParsedInput, *, follow_up: bool = False) -> bool:
            """#701 — whether the host took a mid-turn line as a command.

            Ran: the input clears, as for any line sent. Refused: the draft
            stays, and the status row says why until it is edited. *follow_up*:
            Alt+Enter, carried as the line's ``after_turn``.
            """

            decide = self.on_mid_turn_command
            if decide is None:
                return False
            verdict = decide(SubmittedLine(submit_text, parsed, after_turn=follow_up))
            if verdict is None:
                return False
            outcome, why = verdict
            if outcome == "ran":
                self._command_refusal = None
                _consume(submit_text)
            else:
                self._command_refusal = (self.buffer.text, why)
                self.invalidate()
            return True

        @kb.add("escape", "enter")
        def _follow_up(event: object) -> None:
            # Alt+Enter is the follow-up affordance: while a turn is running it
            # queues the line for AFTER the turn (harness.follow_up). It is only
            # meaningful mid-turn — idle Alt+Enter is a no-op (does NOT submit; the
            # input editor is single-line so there is no newline-insert to shadow).
            # #671 — and under a modal. Taken and dropped rather than filtered:
            # with no binding for the pair, the key processor runs it as Esc then
            # Enter, and the Esc closes the modal.
            if self.is_modal_open():
                return
            # Issue #81 — expand collapsed-paste placeholders (see _accept).
            submit_text = self._expand_pastes(self.buffer.text)
            # #596 (ADR-0287) — on a line the input draws in shell mode, Alt+Enter
            # queues a SHELL command that runs once the turn is over (the owner's
            # choice, 2026-11-03; pi queues the text to the model). Idle, or a
            # bare sigil: nothing, as for any line.
            parsed = submitted_input(self.buffer.text, self._expand_pastes)
            if parsed.kind in ("bash", "bash_transient") and self.on_shell is not None:
                if parsed.text and self.shell_busy():
                    _consume(submit_text)
                    self.on_shell(parsed, after_turn=True)
                return
            # #701 — Alt+Enter on a command runs or refuses it as Enter does:
            # queued as a follow-up, it reached the model as text. A template's
            # expansion is queued as a follow-up (``after_turn``).
            if (
                self._running
                and submit_text.strip()
                and _mid_turn(submit_text, parsed, follow_up=True)
            ):
                return
            if self._running and submit_text.strip() and self.on_follow_up is not None:
                self.buffer.reset()
                with contextlib.suppress(Exception):
                    self.buffer.history.append_string(submit_text)
                self._reset_paste_state()
                self.on_follow_up(SubmittedLine(submit_text, parsed))
                return

        @kb.add("c-t")  # Toggle thinking-block visibility (Sprint 6h₁₅).
        def _toggle_thinking(event: object) -> None:
            if self.on_thinking_toggle is not None:
                self.on_thinking_toggle()

        @kb.add("escape", "up")  # Alt+Up: restore queued messages to the editor.
        def _dequeue(event: object) -> None:
            if self.is_modal_open():  # #671 — taken and dropped, as Alt+Enter
                return
            if self.on_dequeue is not None:
                self.on_dequeue()

        @kb.add("c-v", filter=input_keys)  # Ctrl+V: paste clipboard image (pi parity).
        def _paste_image(event: object) -> None:
            if self.on_image_paste is not None:
                self.on_image_paste()

        # #671 — not under a modal: the placeholder only the input's submit
        # expands went into a dialog's buffer ("[Pasted text #1 …]" came back).
        @kb.add(Keys.BracketedPaste, filter=input_keys)  # Issue #81: collapse large text pastes.
        def _bracketed_paste(event: Any) -> None:
            # Overrides prompt-toolkit's default bracketed-paste handler (which
            # inserts the raw data). Normalize line endings the same way the
            # default does (iTerm2 & friends send \r\n / \r in a paste).
            data = event.data.replace("\r\n", "\n").replace("\r", "\n")
            buf = event.current_buffer
            # Small pastes insert as-is (no placeholder — the collapse is only a
            # win for large content that would otherwise flood the editor).
            if not _should_collapse_paste(data):
                buf.insert_text(data)
                self._last_pasted_raw = data
                self._last_placeholder = None
                return
            # "Paste again to reveal": an immediately-repeated identical paste
            # REPLACES the placeholder the first paste inserted with the raw text
            # and pops its registry entry, then disarms. Replacing (not appending)
            # is critical: leaving the placeholder in the buffer would let
            # _expand_pastes re-expand it at submit and send the content TWICE
            # (Issue #81 review, HIGH). Falls back to a plain insert if the
            # placeholder is no longer in the buffer (the user edited it away).
            if data == self._last_pasted_raw:
                placeholder = self._last_placeholder
                if placeholder is not None and placeholder in buf.text:
                    idx = buf.text.index(placeholder)
                    buf.text = (
                        buf.text[:idx] + data + buf.text[idx + len(placeholder) :]
                    )
                    buf.cursor_position = idx + len(data)
                    self._paste_registry.pop(placeholder, None)
                else:
                    buf.insert_text(data)
                self._last_pasted_raw = None
                self._last_placeholder = None
                return
            placeholder = self._register_paste(data)
            buf.insert_text(placeholder)
            self._last_pasted_raw = data
            self._last_placeholder = placeholder

        @kb.add("c-g", filter=input_keys)  # Ctrl+G: open the current input in $EDITOR (pi parity).
        def _external_editor(event: object) -> None:
            if self.on_external_editor is not None:
                self.on_external_editor()

        @kb.add("c-i", filter=input_keys)  # Tab: start completion, then cycle through entries.
        def _complete(event: object) -> None:
            buf = self.buffer
            if buf.complete_state is not None:
                buf.complete_next()
            else:
                buf.start_completion(select_first=False)

        @kb.add("c-space", filter=input_keys)  # Explicitly open the completions menu.
        def _start_complete(event: object) -> None:
            self.buffer.start_completion(select_first=False)

        @kb.add(
            "c-d",
            filter=input_keys & Condition(lambda: not self._running and not self.buffer.text),
        )
        def _eof(event: object) -> None:
            self._input_queue.put_nowait(_EOF)

        @kb.add("c-c")
        def _interrupt(event: object) -> None:
            # #66 item 2 — Ctrl+C behaviour by state:
            #  · running turn → abort (unchanged); never arms the exit timer.
            #  · idle, NON-empty buffer → clear the line (conventional REPL);
            #    never arms the exit timer. #654: not within the window after an
            #    abort gave input back, or a double Ctrl+C wipes what just came back.
            #  · idle, EMPTY buffer → first press arms a short window + shows a
            #    transient status hint; a second press within the window requests
            #    EOF (the exact Ctrl+D teardown), never exit() directly.
            #  · #671 — idle under a modal that does not take Ctrl+C itself → as an
            #    empty buffer, whatever the hidden input holds: it is neither read
            #    nor cleared. A ``custom()`` overlay binds no key, so this is the
            #    way out from under one (fix round 2: gating it off left none).
            if self._running or self.interrupt_armed:  # #409: a retry countdown, running or not
                if self.on_interrupt is not None:
                    self.on_interrupt()
                return
            if not self.is_modal_open() and self.buffer.text:
                if self._gave_back_just_now():
                    return
                self.buffer.reset()
                self._reset_paste_state()  # Issue #81 — drop dangling paste entries.
                self._last_ctrl_c = None
                return
            now = self._time()
            if (
                self._last_ctrl_c is not None
                and now - self._last_ctrl_c <= _CTRL_C_EXIT_WINDOW
            ):
                self._last_ctrl_c = None
                self.request_eof()
                return
            # First press (or a press after the window elapsed) → (re-)arm.
            self._last_ctrl_c = now
            self.invalidate()

        # Esc is THREE bindings with MUTUALLY EXCLUSIVE filters, so their relative
        # order does not matter (prompt-toolkit runs the last binding whose filter
        # passes, and at most one of these ever passes).
        #
        # Dismissing the completion menu WINS over interrupting the turn. The input
        # editor stays LIVE during a turn (Enter mid-turn steers — see the ``enter``
        # binding above), so the slash-command menu can be open WHILE a turn runs:
        # typing ``/`` mid-turn pops it, and the Esc the user presses to dismiss it
        # used to abort the turn instead. (The old comment here claimed the menu
        # "has no focus during a turn" — it does.)
        #
        # This binding is NOT redundant: prompt-toolkit has no default
        # escape → cancel_completion binding. emacs mode binds ``escape`` to an
        # explicit no-op ("By default, ignore escape key" — it exists only to stop
        # a stray Esc being inserted as a Meta prefix), and only vi INSERT mode
        # cancels completion, on c-e. So merely excluding this case from the
        # interrupt binding would leave the menu open and Esc inert.
        @kb.add("escape", filter=has_completions)
        def _escape_dismiss_completions(event: Any) -> None:
            # Cancel on the SAME buffer ``has_completions`` inspected
            # (``get_app().current_buffer``), which ``event.current_buffer`` is.
            event.current_buffer.cancel_completion()

        @kb.add("escape", filter=Condition(lambda: self._running or self.interrupt_armed) & ~has_completions)
        def _escape_interrupt(event: object) -> None:
            # Esc interrupts an in-progress turn (same as Ctrl-C while running);
            # running-gated so Esc stays inert when idle (no interference with
            # editing), and menu-gated so it never steals the menu's dismiss key.
            if self.on_interrupt is not None:
                self.on_interrupt()

        # #596 (ADR-0287) — idle Esc in shell mode clears the whole input, as pi's
        # does (``interactive-mode.ts`` ``onEscape``: streaming first, then bash
        # mode). The same clear idle Ctrl+C gives a non-empty line. Not while a
        # turn runs or a countdown is armed (Esc interrupts those, above), not
        # over the menu, and not while a modal owns the keys.
        @kb.add(
            "escape",
            filter=Condition(
                lambda: not (self._running or self.interrupt_armed)
                and self._input_has_focus()
                and bool(shell_sigil(self.buffer.text))
            )
            & ~has_completions,
        )
        def _escape_clear_shell(event: object) -> None:
            # #654 — the Esc that stopped the turn is often pressed twice, and a
            # queued ``!`` line it just gave back would go with the second press.
            if self._gave_back_just_now():
                return
            self.buffer.reset()
            self._reset_paste_state()
            self._last_ctrl_c = None

        # shift+tab cycles the permission posture (WP-0, ADR-0157). prompt-toolkit
        # maps the shift+tab / backtab escape sequence (CSI Z) to the single key
        # name ``s-tab`` (the literal ``"backtab"`` is NOT a valid prompt-toolkit
        # key name and raises at binding time). ``s-tab`` is FREE (Tab itself is
        # c-i, bound above for completion). Safe idle + running (the handler just
        # flips a field + repaints; the gate reads the posture on the next
        # tool_call under its lock).
        #
        # FILTER (nit WP-0): gate on the input window holding focus. A modal Float
        # (the approval dialog / /model picker / /settings) focuses its own Window
        # but does NOT consume ``s-tab``, so prompt-toolkit would otherwise fall
        # through to this GLOBAL binding and silently cycle the posture behind the
        # open modal (a confusing UX wart — and posture changes mid-prompt). The
        # focus check keeps shift+tab inert whenever a modal owns focus.
        @kb.add(
            "s-tab",
            filter=Condition(lambda: self._input_has_focus() and not self.is_modal_open()),
        )
        def _cycle_permission(event: object) -> None:
            if self.on_permission_cycle is not None:
                self.on_permission_cycle()
            # #66 item 6b — repaint so the ❯ prompt color tracks the new mode
            # (the footer badge is repainted by the host's cycle callback).
            self.invalidate()

        # #775 — Ctrl+B, before the extension shortcuts, so an extension's
        # ``ctrl+b`` is skipped as any other built-in collision is.
        self._add_detach_key(kb)

        # Issue #20 — extension shortcuts LAST, so built-ins can never be
        # shadowed (already-bound key sequences are skipped with a warning).
        self._register_extension_shortcuts(kb)

        return kb

    def note_interrupt(self) -> None:
        """The host is about to abort the running turn (#775): no delegation moves from here on."""

        self.interrupt_pending = True

    def _detach_offered(self) -> bool:
        ready = self.detach_ready
        if ready is None or self.interrupt_pending:
            return False
        try:
            return bool(ready())
        except Exception:  # noqa: BLE001 — an unanswerable host offers nothing
            return False

    def _add_detach_key(self, kb: KeyBindings) -> None:
        """Ctrl+B while exactly one foreground delegation can move (#775, ADR-0298).

        The filter is read at the key press: the input has focus, no modal and
        no completion menu is open, no interrupt is pending, and the host
        answers that exactly one call is ready (opencode's gate, Qwen's
        "exactly one"). Otherwise prompt_toolkit's emacs ``backward-char``
        takes the key, as it did before. The handler asks again; when the call
        is no longer ready it moves the cursor itself, since the key is taken.
        """

        if not self._detach_key:
            return
        backward_char = get_by_name("backward-char")

        @kb.add(
            "c-b",
            filter=Condition(
                lambda: self._input_has_focus()
                and not self.is_modal_open()
                and self._detach_offered()
            )
            & ~has_completions,
        )
        def _detach(event: Any) -> None:
            moved = False
            if self._detach_offered() and self.on_detach is not None:
                with contextlib.suppress(Exception):
                    moved = bool(self.on_detach())
            if not moved:
                backward_char.call(event)

    def _register_extension_shortcuts(self, kb: KeyBindings) -> None:
        """Issue #20 — bind extension-registered shortcuts into the app.

        Key specs come from the live provider ONCE at build time; each
        binding's handler re-resolves the shortcut through the provider at
        FIRE time (reload-safe for handler swaps — the same live-read idiom
        as CommandDispatchService). Rules: built-ins win (an already-bound
        sequence is skipped), an untranslatable/invalid key spec is skipped,
        and every skip logs a warning naming the spec. Handlers are invoked
        with NO arguments; an awaitable result is scheduled fire-and-forget
        on the prompt-toolkit event loop.
        """

        provider = self._extension_shortcuts_provider
        if provider is None:
            return
        try:
            shortcuts = provider() or {}
        except Exception:  # noqa: BLE001 — a faulty provider must not break the TUI
            logger.warning("extension shortcut provider failed", exc_info=True)
            return
        # NOTE: binding keys are ``Keys`` enum members whose ``str()`` is
        # ``'Keys.ControlT'`` — the canonical name lives in ``.value``
        # (``'c-t'``); plain characters have no ``.value``. BOTH sides of the
        # collision check are additionally canonicalized through
        # ``KEY_ALIASES`` (``'enter'``≡``'c-m'``, ``'tab'``≡``'c-i'``) —
        # without it an extension spec ``'enter'`` sailed past the guard and
        # SHADOWED the core Enter submit (adversarial-review HIGH,
        # live-reproduced).
        def _canonical(seq: tuple[str, ...]) -> tuple[str, ...]:
            return tuple(KEY_ALIASES.get(k, k) for k in seq)

        bound = {
            _canonical(tuple(getattr(k, "value", str(k)) for k in b.keys))
            for b in kb.bindings
        }
        # Same gate as the built-in ``s-tab`` binding: extension shortcuts
        # stay inert while a modal (approval dialog / picker) owns focus —
        # arbitrary extension code must not fire over a permission prompt
        # (adversarial-review MEDIUM).
        ext_filter = Condition(
            lambda: self._input_has_focus() and not self.is_modal_open()
        )
        for spec in shortcuts:
            seq = _translate_key_spec(spec)
            if seq is None:
                logger.warning(
                    "extension shortcut %r skipped: unsupported key spec", spec
                )
                continue
            if _canonical(seq) in bound:
                logger.warning(
                    "extension shortcut %r skipped: key already bound "
                    "(built-ins win)",
                    spec,
                )
                continue

            def _make_handler(spec_: str) -> Callable[[object], None]:
                def _fire(event: object) -> None:
                    self._fire_extension_shortcut(spec_)

                return _fire

            try:
                kb.add(*seq, filter=ext_filter)(_make_handler(spec))
            except ValueError:
                logger.warning(
                    "extension shortcut %r skipped: prompt-toolkit rejected "
                    "key %r",
                    spec,
                    seq,
                )
                continue
            bound.add(_canonical(seq))

    def _fire_extension_shortcut(self, key_spec: str) -> None:
        """Resolve the shortcut LIVE and run its handler (never raises)."""

        provider = self._extension_shortcuts_provider
        if provider is None:
            return
        try:
            shortcut = (provider() or {}).get(key_spec)
            handler = getattr(shortcut, "handler", None)
            if not callable(handler):
                return  # removed by a reload — inert until restart rebinds
            result = handler()
            if inspect.isawaitable(result):
                # Hold a reference + drain via done-callback: a bare
                # ensure_future whose coroutine raises would surface as
                # "Task exception was never retrieved" GC noise
                # (adversarial-review MEDIUM).
                task = asyncio.ensure_future(result)
                self._shortcut_tasks.add(task)

                def _done(t: asyncio.Task[Any], spec_: str = key_spec) -> None:
                    self._shortcut_tasks.discard(t)
                    if not t.cancelled() and t.exception() is not None:
                        logger.warning(
                            "extension shortcut %r async handler failed",
                            spec_,
                            exc_info=t.exception(),
                        )

                task.add_done_callback(_done)
        except Exception:  # noqa: BLE001 — a faulty extension must not crash the TUI
            logger.warning(
                "extension shortcut %r handler failed", key_spec, exc_info=True
            )

    # === region renderers (ANSI strings) ===================================

    def _render_status(self) -> str:
        # Strip newlines: this is a fixed height=1 chrome row.
        parts = [v.replace("\n", " ") for v in self._status.values()]
        # #596 — shell mode says what Enter will do. The status row is always one
        # row, so the hint costs no height (no shift, nothing for the bottom pin).
        sigil = self._shell_sigil_now()
        if sigil and not self.is_modal_open():
            hint = shell_hint(
                sigil,
                running=self.shell_busy(),
                width=self._terminal_width(),
                bare=not parse_input_line(self.buffer.text).text,
                shell_busy=self._shell_running_now(),
                stopped=self._ask(self.stopped_provider),
            )
            parts.insert(0, paint_shell(self._theme_now(), hint))
        refusal = self._command_refusal_now()
        if refusal and not self.is_modal_open():
            parts.insert(0, f"\x1b[33m{refusal}\x1b[0m")
        # #66 item 2 — the transient "Press Ctrl+C again to exit" hint. Rendered
        # (not stored in ``_status``) so it self-clears once the arm window
        # elapses — the app's ``refresh_interval`` repaints drop it with no timer.
        hint = self._ctrl_c_exit_hint()
        if hint:
            parts.append(hint)
        if not parts:
            return ""
        return "  ".join(parts)

    def _drop_command_refusal(self, _buffer: object = None) -> None:
        refusal = self._command_refusal
        if refusal is not None and self.buffer.text != refusal[0]:
            self._command_refusal = None

    def _command_refusal_now(self) -> str:
        """#701 — why the command in the input did not run, while it still waits.

        Only while a turn runs and the input holds the line that was refused:
        an edit, a send or the turn's end takes it away.
        """

        refusal = self._command_refusal
        if refusal is None:
            return ""
        draft, why = refusal
        if not self._running or self.buffer.text != draft:
            return ""
        from aelix_coding_agent.tui.selection_panel import fit, flat  # noqa: PLC0415

        return fit(flat(why), max(10, self._terminal_width() - 2))

    def _ctrl_c_exit_hint(self) -> str:
        """The idle-exit hint while a Ctrl+C exit window is armed, else ``""``.

        Pure read (no state mutation): the arm timestamp lives in
        ``_last_ctrl_c`` and is (re-)set / cleared by the ``c-c`` binding. Once
        ``_CTRL_C_EXIT_WINDOW`` has elapsed the hint simply stops rendering; the
        next idle empty-buffer Ctrl+C re-arms with a fresh timestamp.
        """

        if self._last_ctrl_c is None:
            return ""
        if self._time() - self._last_ctrl_c > _CTRL_C_EXIT_WINDOW:
            return ""
        return _CTRL_C_EXIT_HINT

    # === #596 — input marks, the input frame and the footer layer ===========

    def _theme_now(self) -> Theme | None:
        if self.input_theme is None:
            return None
        try:
            return self.input_theme()
        except Exception:  # noqa: BLE001 — a faulty provider must not break the chrome
            return None

    def _input_styles(self) -> InputStyles:
        """The input marks' styles for the live theme, rebuilt only when it changes."""

        theme = self._theme_now()
        colorless = no_color()
        key = self._styles_key
        if self._styles is None or key is None or key[0] is not theme or key[1] != colorless:
            self._styles = input_styles(theme, colorless=colorless)
            self._styles_key = (theme, colorless)
        return self._styles

    def _shell_sigil_now(self) -> str:
        return shell_sigil(self.buffer.text)

    def shell_busy(self) -> bool:
        """#596 — whether a ``!`` line Entered now runs at once (see ``on_shell``)."""

        if self._running:
            return True
        return self._ask(self.busy_provider)

    def _shell_running_now(self) -> bool:
        return self._ask(self.shell_running)

    @staticmethod
    def _ask(provider: Callable[[], bool] | None) -> bool:
        if provider is None:
            return False
        try:
            return bool(provider())
        except Exception:  # noqa: BLE001 — a faulty provider must not break input
            return False

    def _frame_line_style(self) -> str:
        styles = self._input_styles()
        return styles.shell if self._shell_sigil_now() else styles.rule

    def _frame_line_char(self) -> str:
        if self._shell_sigil_now() and self._input_styles().no_color:
            return _FRAME_LINE_HEAVY
        return _FRAME_LINE

    def _footer_style(self) -> str:
        provider = self.footer_style_provider
        extra = ""
        if provider is not None:
            try:
                extra = provider()
            except Exception:  # noqa: BLE001 — a faulty provider must not break the footer
                extra = ""
        return f"class:aelix.chrome {extra}".rstrip()

    def _menu_rows(self) -> int:
        """Rows the completion menu takes now: its entries and counter, at most
        :data:`_MENU_MAX_ROWS`; 0 when it does not show (as ``has_completions``
        decides it), or while a modal owns the keys and the input is hidden."""

        state = self.buffer.complete_state
        if state is None or not state.completions or self.is_modal_open():
            return 0
        return min(len(state.completions) + 1, _MENU_MAX_ROWS)

    def _keep_cursor_after_sigil(self, buf: Buffer) -> None:
        n = len(shell_sigil(buf.text))
        if n and buf.cursor_position < n:
            buf.cursor_position = n

    def _terminal_width(self) -> int:
        try:
            return max(1, self.app.output.get_size().columns)
        except Exception:  # noqa: BLE001 — size unavailable (pre-run)
            return 80

    def _chrome_width(self) -> int:
        """The input frame's width: the render width under the user's ceiling."""

        if self.render_width is not None:
            try:
                return max(1, int(self.render_width()))
            except Exception:  # noqa: BLE001 — fall back to the terminal's columns
                pass
        return self._terminal_width()

    def _render_working(self) -> str:
        if not (self._working_visible or self._running):
            return ""
        frame = ""
        if self._spinner_frames:
            now = self._time()
            if now - self._spinner_last >= self._spinner_interval:
                self._spinner_index = (self._spinner_index + 1) % len(self._spinner_frames)
                self._spinner_last = now
            frame = f"{_SPINNER_COLOR}{self._spinner_frames[self._spinner_index]}{_SPINNER_RESET}"
        message = (self._working_message or "Working…").replace("\n", " ")
        line = f"{frame} {message}".strip()
        # Sprint 6h₂₅ (ADR-0153, WP-3) — while a turn runs, append a dim suffix
        # group: elapsed seconds + the cancel affordance. The elapsed counter
        # ticks with the existing ``refresh_interval`` repaints (no extra loop).
        # NOTE: a ``↑ N tokens`` clause is intentionally OMITTED — the streaming
        # event path carries text deltas (strings), not an incremental
        # output-token / usage signal, so no real source exists to count from
        # without fabricating a number (deferred; see ADR-0153 WP-3).
        if self._running:
            parts: list[str] = []
            # set_running sets _running and _run_started atomically, so this is a
            # belt-and-suspenders guard against a hypothetical out-of-band
            # _running mutation — _run_started is normally non-None when running.
            if self._run_started is not None:
                elapsed = max(0, int(self._time() - self._run_started))
                parts.append(f"{elapsed}s")
            parts.append("esc to cancel")
            line += " \x1b[2m(" + " · ".join(parts) + ")\x1b[0m"
        return line

    def _render_widgets_above(self) -> ANSI:
        # #668 the queued lines' spacer stands in for the blank rows these end with.
        # #706 a frame with fewer rows for these than they draw gets the rows that
        # fit: the stream's oldest go first, its newest row stays
        # (``_rows_that_fit``; prompt-toolkit alone cut the newest).
        return ANSI("\n".join(self._above_rows_that_fit()))

    def _render_pending_rows(self) -> ANSI:
        return ANSI("\n".join(self._pending_rows_drawn()))

    def _pending_rows_drawn(self) -> list[str]:
        """#668 — the pending area's rows as drawn: the spacer first when it is,
        and the hint left out while the frame has no row spare for it."""

        rows = list(self._pending_rows)
        hint = self._pending_hint_row
        if hint is not None and not self._pending_room[1] and 0 <= hint < len(rows):
            del rows[hint]
        if self._pending_spacer_drawn():
            rows.insert(0, "")
        return rows

    def _settle_pending_room(self, width: int, height: int) -> None:
        """#668 — whether this frame has a row spare for the spacer above the
        queued lines and for the hint under them (the owner's "only when a row
        is spare"), before its rows are measured (``_RoomSplit``); and #706/#948,
        the rows the window above the input gets (:meth:`_note_above_room`).

        Each is drawn only while the frame, with it, still fits in *height*; the
        hint goes first. A frame taller than the terminal cuts the window above
        the input, the tallest of its windows: since #706 the stream's oldest
        rows first (``_rows_that_fit``), before it prompt-toolkit cut the newest.
        Drawn then, the spacer and the hint took rows the stream needs, and a
        cut that landed on a paragraph's blank row put two blank rows over the
        lines (verify r2 B1). A row the stream needs is not spare.

        What the other rows ask for is read first, the two flexible windows'
        left out: the text of those depends on what is settled here, and
        prompt-toolkit keeps a control's text once it has read it in a render.
        """

        self._pending_room = (True, True)
        flexible = {id(self._stream_slot), id(self._pending_slot)}
        dims = [
            None if id(child) in flexible else child.preferred_height(width, height)
            for child in self._body.children
        ]
        others = sum(dim.preferred for dim in dims if dim is not None)
        asks = self._pending_spacer or self._pending_hint_row is not None
        rooms = ((True, True), (True, False), (False, False)) if self._pending_rows and asks else ()
        for room in rooms:
            self._pending_room = room
            stream = max(1, len(self._above_rows()[0])) if self._stream_slot.filter() else 0
            pending = len(self._pending_rows_drawn()) if self._pending_slot.filter() else 0
            if others + stream + pending <= height:
                break
        self._note_above_room(dims, height)  # #948: and :meth:`stream_room`, every pass

    def text_above_pending(self) -> bool:
        """#668 — rows with text sit above the pending area (the stream, a widget),
        not only the empty row the widgets keep: a spacer above the queued lines
        is wanted (``QueuedMessages.compose``)."""

        return any(_plain(line).strip() for slot in self._widgets_above.values() for line in slot)

    def _pending_spacer_drawn(self) -> bool:
        """#668 — pi's ``Spacer(1)`` above the queued lines, in a row the host gave
        it (``set_pending_rows(spacer=True)``): drawn while text sits above the
        pending area and the frame has a row spare for it. Under nothing but the
        empty row the widgets keep, it is not."""

        return (
            self._pending_spacer
            and self._pending_room[0]
            and bool(self._pending_rows)
            and not self.is_modal_open()
            and self.text_above_pending()
        )

    def _render_widgets_below(self) -> ANSI:
        return self._render_widget_lines(self._widgets_below)

    @staticmethod
    def _render_widget_lines(slots: dict[str, list[str]], *, drop_blank_tail: bool = False) -> ANSI:
        lines: list[str] = []
        for slot in slots.values():
            lines.extend(slot)
        while drop_blank_tail and lines and not _plain(lines[-1]).strip():
            lines.pop()
        return ANSI("\n".join(lines))

    # === public output / input =============================================

    def _sync_update(self, on: bool) -> None:
        """Emit the CSI 2026 Begin/End Synchronized Update sequence (WP-9).

        Sprint 6h₂₅ (ADR-0153). ``\\x1b[?2026h`` tells a supporting terminal to
        buffer screen updates until ``\\x1b[?2026l`` (it then paints the whole
        scrollback write + chrome repaint in ONE frame, removing tearing).
        Written through the SAME stream Rich uses (``self._console.file``) so it
        brackets the Rich ``print`` atomically. Best-effort + exception-
        suppressed: terminals without support ignore the unknown private CSI, and
        a non-writable file (DummyOutput path in tests) is a harmless no-op.

        Depth-counted (flicker fix round 3, ADR-0194): the bracket now opens
        BEFORE ``in_terminal()`` — i.e. before joining prompt_toolkit's
        run-in-terminal serialization chain — so two concurrent callers (the
        output pump + a descriptor's fire-and-forget ``print_above``,
        descriptors.py) can overlap brackets. DEC 2026 is a boolean MODE, not
        a nesting counter: the first caller's ``l`` would strip the waiter's
        bracket and its suspend would paint unsynchronized. Counting depth
        merges overlapping brackets into one (``h`` only on 0→1, ``l`` only on
        1→0); terminals auto-release a stale bracket on a short timeout, so
        the merged span stays bounded. The counter mutates OUTSIDE the
        suppress so a failed write can never unbalance it.
        """

        if on:
            self._sync_depth += 1
            if self._sync_depth != 1:
                return
        else:
            if self._sync_depth == 0:
                return  # unbalanced close: never emit a stray l
            self._sync_depth -= 1
            if self._sync_depth != 0:
                return
        with contextlib.suppress(Exception):
            self._console.file.write("\x1b[?2026h" if on else "\x1b[?2026l")
            self._console.file.flush()

    @property
    def scrollback_columns(self) -> int:
        """Columns the SCROLLBACK console will lay committed output out at.

        Issue #166 — this is a genuinely different number from prompt-toolkit's.
        Rich's ``Console.size`` consults ``$COLUMNS`` and lets it OVERRIDE the
        ioctl; prompt-toolkit's vt100 output asks the ioctl only. With an
        exported ``COLUMNS`` that disagrees with the real terminal (a ``.bashrc``
        export, ``env COLUMNS=``, ``docker exec -e``, a CI wrapper), the renderer
        and this console lay out at two different widths in the same frame, and
        the console re-wraps the renderer's rows into ragged long/short pairs.

        Exposed so callers can take the ``min()`` of the two — the rule
        ``aelix_agents.consent._terminal_rows`` already settled on for the row
        axis ("$LINES MAY ONLY MAKE THIS SMALLER", finding F4). Read live, never
        cached: Rich recomputes its size per access unless a width was injected.
        """

        try:
            return int(self._console.width)
        except Exception:  # noqa: BLE001 — degraded console → "no opinion"
            return 0

    async def print_above(self, renderable: object) -> None:
        """Render ``renderable`` to scrollback ABOVE the pinned chrome."""

        # CSI 2026 synchronized output (WP-9, re-scoped — flicker fix round 3):
        # the bracket must wrap the WHOLE suspend cycle, not just the Rich
        # write. ``in_terminal`` erases the chrome on ENTRY and repaints it on
        # EXIT (prompt_toolkit run_in_terminal.py — ``renderer.erase()`` in
        # ``__aenter__``, ``app._redraw()`` in the ``__aexit__`` finally), so a
        # bracket INSIDE the block left both frames unsynchronized: supporting
        # terminals painted "chrome gone" and "chrome back" as separate frames
        # and the chrome visibly blinked once per commit batch. Outside the
        # block, erase → scrollback write → chrome repaint collapse into ONE
        # painted frame. Safe: the exit redraw is synchronous
        # (``Application._redraw`` calls ``renderer.render`` directly, so its
        # bytes are flushed before ``__aexit__`` returns), and terminals
        # auto-release a stale 2026 bracket on a short timeout, so an
        # exception inside cannot wedge the screen (belt: the finally below).
        self._restart_seq += 1
        seq = self._restart_seq
        self._sync_update(True)
        try:
            async with in_terminal():
                self._print_one(renderable)
            await self._settle_pinned(seq)
        finally:
            self._sync_update(False)
        self.app.invalidate()

    async def print_above_many(
        self,
        renderables: Sequence[object],
        *,
        apply_before_redraw: Callable[[], None] | None = None,
    ) -> None:
        """Batch-render ``renderables`` to scrollback in ONE ``in_terminal`` block.

        Sprint 6h₂₄ — flicker fix. Each ``in_terminal()`` suspends the renderer,
        emits to scrollback, then re-paints the chrome below; doing this once per
        committed line during a fast token stream is what the user perceives as
        flicker. Grouping consecutive renderables under a single suspend cuts the
        number of full-chrome repaints to one per batch (down from one per
        committed line), without changing visible ordering.

        Empty ``renderables`` skips the suspend entirely (``apply_before_redraw``
        still runs, synchronously, if given — it must not be silently dropped).

        Flicker fix round 3 (supersedes the 6h₂₅ INSIDE-the-block placement):
        the CSI 2026 bracket now wraps the WHOLE suspend — ``in_terminal``
        erases the chrome on entry and repaints it on exit, both previously
        OUTSIDE the bracket, so the chrome still blinked per batch on
        supporting terminals. See :meth:`print_above` for the full rationale.

        ``apply_before_redraw`` runs INSIDE the suspend, after the scrollback
        writes and before the exit repaint — chrome state it mutates (e.g. the
        ``__stream__`` tail widget) is painted in the SAME frame as the batch.
        This is the atomic stable-line/final handoff: committed text lands in
        scrollback and leaves the live window in one paint, never two.
        """

        if not renderables:
            if apply_before_redraw is not None:
                apply_before_redraw()
            return
        self._restart_seq += 1
        seq = self._restart_seq
        self._sync_update(True)
        try:
            async with in_terminal():
                for renderable in renderables:
                    self._print_one(renderable)
                if apply_before_redraw is not None:
                    apply_before_redraw()
            await self._settle_pinned(seq)
        finally:
            self._sync_update(False)
        self.app.invalidate()

    def clear(self) -> None:
        """Clear the terminal scrollback without killing the live chrome.

        Sprint 6h₁₂d (`/clear`): writes the clear-scrollback + clear-screen +
        home sequence (``\\x1b[3J\\x1b[2J\\x1b[H``) through the app output, then
        invalidates so the chrome repaints below. Best-effort + headless-safe:
        :class:`~prompt_toolkit.output.DummyOutput` swallows the writes and the
        whole body is exception-suppressed, so it never raises in tests.
        """

        self._pinned = False
        self._band_rows = 0
        self._restart_seq += 1
        with contextlib.suppress(Exception):
            output = self.app.output
            if _writes_vt(output):
                # The scrollback; ``Renderer.clear`` below clears the screen.
                # A legacy Windows console has no VT to read it, and its
                # erase_screen clears the whole buffer, history included.
                output.write_raw("\x1b[3J")
            # #632 — through the renderer, not as raw ANSI: the renderer kept
            # the old screen's first row and height, so its next frame was
            # drawn from the old cursor (the garbled first frame after
            # /clear), and the pin would have been set again from them.
            # ``Renderer.clear`` erases, clears and homes the cursor through
            # the output (the console API on a legacy Windows console, where
            # raw ANSI does not move the cursor) and asks where it is.
            self.app.renderer.clear()
            self._arm_fresh_cpr()
        self.invalidate()

    def copy_to_clipboard(self, text: str) -> bool:
        """Copy ``text`` to the system clipboard via the OSC 52 escape sequence.

        OSC 52 is terminal-native (no dependency, works over SSH) — the terminal
        emulator puts the base64 payload on its clipboard. Best-effort +
        headless-safe (``DummyOutput`` swallows; the whole body is
        exception-suppressed). Returns ``True`` if the write was attempted.
        """

        try:
            payload = base64.b64encode(text.encode("utf-8")).decode("ascii")
            output = self.app.output
            output.write_raw(f"\x1b]52;c;{payload}\x07")
            output.flush()
            return True
        except Exception:  # noqa: BLE001 — clipboard is best-effort, never raises
            return False

    async def get_input(self) -> str:
        """Await one submitted input line. Raises ``EOFError`` on Ctrl+D.

        #722 — or the :class:`NoticeWake` the notice waker queued (only while
        background jobs are active); the caller checks for it.
        """

        item = await self._input_queue.get()
        if isinstance(item, _Eof):
            raise EOFError
        return item  # type: ignore[return-value]

    def queue_wake(self, wake: NoticeWake) -> None:
        """#722 — put the notice waker's item in the input queue."""

        self._input_queue.put_nowait(wake)

    def _footer_with_jobs(self) -> str:
        """#722 — the footer line, with the jobs segment ahead of its first row."""

        producer = self.jobs_segment
        if producer is None:
            return self._footer_line
        try:
            segment = producer(self._terminal_width())
        except Exception:  # noqa: BLE001 — a broken segment never breaks the footer
            segment = None
        if not segment:
            return self._footer_line
        if not self._footer_line:
            return segment
        first, sep, rest = self._footer_line.partition("\n")
        return f"{segment}  ·  {first}{sep}{rest}"

    def _render_footer(self) -> str:
        footer = self._footer_with_jobs()
        profile = self._footer_agent_profile
        if not profile:
            return footer
        # Budget at paint time so terminal resizes need no footer recomposition.
        first, newline, rest = footer.partition("\n")
        prefix = "  ·  agent: " if first else "agent: "
        used = fragment_list_width(to_formatted_text(ANSI(first))) + len(prefix)
        available = self._terminal_width() - used
        if available < 2:
            return footer
        return f"{first}{prefix}{truncate_cells(profile, available)}{newline}{rest}"

    def drop_queued_input(self) -> None:
        """Forget lines waiting for the input loop: a signal ends the session ahead of them."""

        with contextlib.suppress(asyncio.QueueEmpty):
            while True:
                self._input_queue.get_nowait()

    def request_eof(self) -> None:
        """Push an EOF sentinel so a pending get_input raises EOFError.

        Used by the SIGTERM/SIGHUP handler to unblock the input loop and let
        run_tui's finally perform a full, ordered teardown.
        """

        self._input_queue.put_nowait(_EOF)

    @property
    def running(self) -> bool:
        """True while a turn is in progress (mirrors :meth:`set_running`)."""
        return self._running

    def submit_line(self, text: str) -> None:
        """Inject ``text`` into the input queue as if the user submitted it.

        ADR-0119 follow-up: lets the steer host re-route a message that landed
        AFTER the turn ended (the late-steer race) through the normal turn path,
        instead of leaving it orphaned in the steering queue (echoed + counted
        but inert until the next prompt).
        """

        self._input_queue.put_nowait(text)

    # === state setters (driven by AelixTUIContext) =========================

    def set_status(self, key: str, text: str | None) -> None:
        if text is None:
            self._status.pop(key, None)
        else:
            self._status[key] = text
        self.invalidate()

    def set_working_message(self, message: str | None) -> None:
        self._working_message = message
        self.invalidate()

    def set_working_visible(self, visible: bool) -> None:
        self._working_visible = visible
        self.invalidate()

    def get_working_message(self) -> str | None:
        """The current working-row message (``None`` = the default ``Working…``)."""
        return self._working_message

    def get_working_visible(self) -> bool:
        """Whether the working row is force-visible independent of ``set_running``."""
        return self._working_visible

    def set_working_indicator(
        self, frames: list[str] | None, interval_ms: int | None = None
    ) -> None:
        # ``frames`` None → restore default; [] → hide the glyph (static message).
        self._spinner_frames = tuple(frames) if frames is not None else _DEFAULT_SPINNER
        self._spinner_index = 0
        if interval_ms is not None and interval_ms > 0:
            self._spinner_interval = interval_ms / 1000.0
        self.invalidate()

    def set_running(self, running: bool) -> None:
        was_running = self._running
        self._running = running
        # Sprint 6h₂₅ (ADR-0153, WP-3) — stamp the turn-start on rising edge so
        # _render_working can show elapsed seconds; clear on falling edge.
        # #702 — on the EDGES only: a command run while a turn runs sets
        # ``running`` again and puts back what it found (``_run_cancellable``),
        # which restarted the turn's clock. The falling edge keeps how long the
        # run took (``last_run_seconds``).
        if running and not was_running:
            self._run_started = self._time()
            self._last_run_seconds = None
        elif not running:
            if self._run_started is not None:
                self._last_run_seconds = max(0.0, self._time() - self._run_started)
            self._run_started = None
        # #66 item 2 — a turn starting disarms any pending idle Ctrl+C-exit window
        # so a fast turn can't let a stale first-press count as the "second press".
        if running:
            self._last_ctrl_c = None
        else:
            self._submitted_line = None  # #654: its turn is over, nothing can withdraw it
            self._command_refusal = None  # #701: the command can run now
            self.interrupt_pending = False  # #775: the turn it was for is over
        self.invalidate()

    @property
    def last_run_seconds(self) -> float | None:
        """#702 — how long the last run took, from ``set_running(True)`` to ``(False)``.

        ``None`` while one runs and before the first. The working row's clock
        (``_time``), so a test's injected clock decides it too.
        """

        return self._last_run_seconds

    def set_footer_line(self, text: str, *, agent_profile: str | None = None) -> None:
        # WP-8 (Feature 5) — the footer row is multi-line-capable, so it KEEPS
        # ``\n`` (the footer Window's Dimension is min=1 with no fixed max). The
        # caller (``_refresh_footer``) decides single- vs multi-line; in
        # single-line mode it passes a ``\n``-free string, so this is a no-op
        # change there. Header / breadcrumb / status still strip ``\n`` (below).
        self._footer_line = text
        self._footer_agent_profile = agent_profile
        self.invalidate()

    def set_footer_block(self, lines: list[str], *, agent_profile: str | None = None) -> None:
        """Set the footer to a list of rows (joined by ``\\n``); multi-line-capable.

        WP-8 (Feature 5). A convenience over :meth:`set_footer_line` for the
        grouped multi-line statusline composer. Empty list clears the footer.
        """

        self.set_footer_line("\n".join(lines), agent_profile=agent_profile)

    def footer_line_count(self) -> int:
        """The number of rows the footer currently occupies (≥1).

        WP-8 (Feature 5) — :func:`overlay._reserve_rows` reads this so a taller
        multi-line footer grows the modal reserve and a near-cap modal never
        clips. An empty footer still reserves 1 row (its ConditionalContainer is
        gated on ``renderer_height_is_known``, not on content, and reports its
        ``min=1`` Dimension).
        """

        if not self._footer_line:
            return 1
        return self._footer_line.count("\n") + 1

    def set_header_line(self, text: str) -> None:
        self._header_line = text.replace("\n", " ")  # fixed height=1 row
        self.invalidate()

    def set_breadcrumb_line(self, text: str) -> None:
        self._breadcrumb_line = text.replace("\n", " ")  # fixed height=1 row
        self.invalidate()

    def set_pending_rows(
        self, rows: list[str] | None, *, spacer: bool = False, hint_row: int | None = None
    ) -> None:
        """#596 — replace the pending area's rows (ANSI, one per row; ``None`` empties it).

        #668 — *spacer*: a row is free for a spacer above them (the queued lines').
        *hint_row*: which row is the hint under the queued lines. Both are drawn
        only while the frame has a row spare for them (``_settle_pending_room``).
        """

        self._pending_rows = list(rows or [])
        self._pending_spacer = spacer
        self._pending_hint_row = hint_row
        self.invalidate()

    def stream_live(self) -> bool:
        """#701 — whether the answer's live window (``__stream__``) holds text now.

        A panel that closes then prints its summary through the output queue,
        which keeps it under the answer, instead of straight above the chrome.
        """

        return bool(self._widgets_above.get("__stream__"))

    def set_widget(self, key: str, lines: list[str] | None, *, above: bool = True) -> None:
        slots = self._widgets_above if above else self._widgets_below
        if lines is None:
            slots.pop(key, None)
        else:
            slots[key] = list(lines)
        self.invalidate()

    def set_title(self, title: str) -> None:
        # Best-effort; some outputs (DummyOutput) do not support titles.
        with contextlib.suppress(Exception):
            self.app.output.set_title(title)

    # === completion seam ===================================================

    def set_command_completer(self, completer: Completer | None) -> None:
        """Install (or clear) the input-buffer completer.

        Idempotent + None-safe. When a completer is set, completions pop live
        while typing a slash command (``/…``) so the descriptor command-route
        dropdown surfaces without needing Tab; Tab / Ctrl-Space still work and
        the menu is inert for non-slash input. Clearing with ``None`` disables
        completion entirely.
        """
        if completer is None:
            from prompt_toolkit.completion import DummyCompleter

            self.buffer.completer = DummyCompleter()
            self.buffer.complete_while_typing = Condition(lambda: False)
        else:
            from aelix_coding_agent.tui.completion import wants_completion

            self.buffer.completer = completer
            # Auto-complete only in a completable context — a ``/`` slash command
            # or an ``@file`` mention token — so ordinary prose types
            # uninterrupted; the menu (and Tab/c-space) cover everything else.
            self.buffer.complete_while_typing = Condition(
                lambda: wants_completion(self.buffer.document.text_before_cursor)
            )

    # === editor remote-control seam ========================================

    def get_editor_text(self) -> str:
        # Issue #81 — expand collapsed-paste placeholders so consumers that
        # snapshot the editor (Ctrl+G external editor) see and can edit the
        # REAL content, never an opaque ``[Pasted text …]`` token
        # (editing/deleting which would otherwise silently drop the paste). The
        # registry is left intact; it is reconciled at submit / on set_editor_text.
        return self._expand_pastes(self.buffer.text)

    def set_editor_text(self, text: str) -> None:
        # Replaces the whole buffer (external-editor result),
        # which already carries expanded text (see get_editor_text), so any
        # previously-registered placeholders are gone from the buffer — drop the
        # now-orphaned registry so a stale entry can't re-expand at submit.
        self._reset_paste_state()
        self.buffer.text = text
        self.buffer.cursor_position = len(text)  # cursor to end, so paste appends

    def paste_to_editor(self, text: str) -> None:
        self.buffer.insert_text(text)

    def give_back_text(self, texts: list[str]) -> None:
        """#654 (ADR-0286) — ``texts`` come back ahead of what the box holds.

        The submitted line reads as it did when Enter went down, its words and placeholders
        in place, or a long typed line as text. Any other text as large as a collapsed paste
        (a queued line, whose box reading is gone) shows as one, so 200 lines do not scroll
        the box away. Submit expands both byte for byte. What the box held keeps its
        placeholders, which :meth:`set_editor_text` would drop.
        """

        submitted = self._submitted_line
        shown: list[str] = []
        for t in texts:
            if submitted is not None and t == submitted[0]:
                self._paste_registry.update(submitted[2])
                shown.append(submitted[1])
            else:
                shown.append(self._register_paste(t) if _should_collapse_paste(t) else t)
        draft = self.buffer.text
        text = "\n\n".join([*shown, draft] if draft.strip() else shown)
        self.buffer.text = text
        self.buffer.cursor_position = len(text)

    def note_abort_gave_back(self) -> None:
        """#654 — an abort just gave input back; see the Ctrl+C and idle Esc bindings. Alt+Up
        does not call this: it is a key pressed on purpose, and Ctrl+C after it clears as ever."""

        self._gave_back_at = self._time()

    def _gave_back_just_now(self) -> bool:
        return (
            self._gave_back_at is not None
            and self._time() - self._gave_back_at <= _CTRL_C_EXIT_WINDOW
        )

    # === pasted-text collapse (Issue #81) ==================================

    def _register_paste(self, data: str) -> str:
        """Store a collapsed paste under a fresh ``[Pasted text #N +M lines]``
        placeholder and return it. The registry is bounded (:data:`_PASTE_REGISTRY_MAX`)
        so a long editing session without a submit can't grow it without limit —
        but eviction only drops entries whose placeholder is NO LONGER in the live
        buffer, so a still-visible token can never be stranded (which would leak
        the literal placeholder to the model and lose its content — Issue #81
        review). If every entry is still live the bound is briefly exceeded rather
        than corrupt the buffer."""

        self._paste_counter += 1
        placeholder = _paste_placeholder(self._paste_counter, data)
        self._paste_registry[placeholder] = data
        if len(self._paste_registry) > _PASTE_REGISTRY_MAX:
            live = self.buffer.text
            for key in list(self._paste_registry):
                if len(self._paste_registry) <= _PASTE_REGISTRY_MAX:
                    break
                if key != placeholder and key not in live:
                    del self._paste_registry[key]
        return placeholder

    def _expand_pastes(self, text: str) -> str:
        """Substitute every registered paste placeholder in ``text`` with its
        original content so the model receives the full text (the editor only
        ever showed the compact placeholder). Returns ``text`` unchanged when
        nothing is registered.

        A single left-to-right regex pass (alternation of the registered
        placeholders, longest first so a shorter ``#N`` id can't shadow a longer
        one) maps each match through the registry — so original text spliced in
        by an earlier substitution is never re-scanned and cannot be
        double-expanded even if a pasted blob happens to contain another live
        placeholder token."""

        if not self._paste_registry:
            return text
        placeholders = sorted(self._paste_registry, key=len, reverse=True)
        pattern = re.compile("|".join(re.escape(p) for p in placeholders))
        return pattern.sub(lambda m: self._paste_registry[m.group(0)], text)

    def _reset_paste_state(self) -> None:
        """Drop the paste registry + re-paste memory. Called when a line is
        consumed (submit) or discarded (Ctrl+C clear). ``_paste_counter`` is
        deliberately NOT reset — ``#N`` stays monotonic across the session (like
        Claude Code) so a placeholder never collides with an earlier one."""

        self._paste_registry.clear()
        self._last_pasted_raw = None
        self._last_placeholder = None

    # === overlay support ===================================================

    def _render_modal_slot(self) -> AnyContainer:
        """The container the in-flow modal slot draws (Sprint 6h₂₈, ADR-0159).

        Returns the active modal when one is mounted, else the zero-row
        placeholder (so the slot is invisible + contributes 0 rows when idle).
        Called every render by the :class:`DynamicContainer` in the body HSplit.
        """

        return self._modal if self._modal is not None else self._modal_placeholder

    def mount_modal(self, content: AnyContainer, *, focus: AnyContainer | None = None) -> None:
        """Mount ``content`` in the in-flow modal slot (Sprint 6h₂₈, ADR-0159).

        REPLACES the role :meth:`add_float` played for ``show_modal``: the slot
        is a real HSplit child, so the body's preferred height grows to include
        the modal and the non-fullscreen renderer allocates the taller region
        (capped at terminal rows) — the modal renders fully, never clipped below
        the terminal edge. Kept separate from :meth:`add_float` so the
        completions menu + descriptor toasts (which never clip) stay as Floats.
        """

        if self._modal is not None and self._modal is not content:
            self._modal_stack.append((self._modal, self._modal_focus))
        self._modal = content
        self._modal_focus = focus
        self._modal_changed()
        # #671 — prompt_toolkit caches the merged key bindings by the focused
        # window and the set of controls, and finds a window's parents in a map
        # it rebuilds at each render. A key handled after the modal took focus
        # but before that render cached the modal's window with no parent, so
        # its own Esc, Ctrl+C and number keys stayed out for as long as it was
        # open (CI: Esc sent at once never closed it). Rebuilt here, at mount.
        self.app.layout.update_parents_relations()
        self.invalidate()

    def unmount_modal(self, content: AnyContainer | None = None) -> None:
        """Remove the in-flow modal so the slot collapses to 0 rows (ADR-0159).

        #701 — *content* names the modal leaving: the container mounted, or
        the window it focuses (what a panel's own close holds; ``show_modal``
        mounts a wrapper around it). ``None`` is the one on screen, which no
        close may assume is its own: a turn's dialog can have mounted over it
        (a ``/skill`` panel's save still running under a tool approval took the
        approval down, its future left pending, verify V3). One mounted over
        another hands the slot back to the one under it, focused again; one that
        was already covered just leaves the stack, and a second unmount of the
        same modal (a panel's own close, then ``show_modal``'s cleanup) does
        nothing.
        """

        if content is not None and content is not self._modal and content is not self._modal_focus:
            self._modal_stack = [
                e for e in self._modal_stack if e[0] is not content and e[1] is not content
            ]
            return
        if self._modal_stack:
            self._modal, self._modal_focus = self._modal_stack.pop()
            with contextlib.suppress(Exception):
                self.app.layout.update_parents_relations()
            if self._modal_focus is not None:
                self.focus(self._modal_focus)
        else:
            self._modal = None
            self._modal_focus = None
        self._modal_changed()
        self.invalidate()

    def _modal_changed(self) -> None:
        """#722 — tell the notice waker a dialog opened or closed; #612 — wake
        :meth:`until_no_modal` once none is open."""

        self._modal_generation += 1
        if self._modal is None:
            for waiter in self._no_modal_waiters:
                if not waiter.done():
                    waiter.set_result(None)
        callback = self.on_modal_change
        if callback is not None:
            with contextlib.suppress(Exception):  # never breaks a modal
                callback()

    def modal_generation(self) -> int:
        """A number that changes each time the modal on screen changes — mounted over, closed, or none (#612).

        A delegated child's approval dialog reads it when it is drawn: one it
        has not been drawn at since is a dialog that was covered and is on top
        again, not yet repainted, and it holds approving keys until it has been
        on screen for its hold (fix round 2, F2). A modal that leaves from under
        the one on screen changes nothing on screen, and does not change it.
        """

        return self._modal_generation

    def is_modal_open(self) -> bool:
        """Whether an in-flow modal is currently mounted (ADR-0159)."""

        return self._modal is not None

    async def until_no_modal(self) -> None:
        """Return once no in-flow modal is mounted — at once when none is (#612, V-F3).

        A delegated child's approval dialog waits here behind any dialog, panel
        or consent prompt (the issue's "열린 대화창이 없으면 즉시 열고, 있으면 그 뒤에
        줄을 선다"; the lead's call, fix round 1). Each wake re-checks the slot, and
        nothing awaits between the check that finds it empty and the return, so a
        caller that mounts with no await after this mounts into an empty slot.
        """

        while self._modal is not None:
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._no_modal_waiters.append(waiter)
            try:
                await waiter
            finally:
                with contextlib.suppress(ValueError):
                    self._no_modal_waiters.remove(waiter)

    def modal_on_top(self, content: AnyContainer) -> bool:
        """Whether ``content`` — the container mounted, or the window it focuses — is the
        modal on screen now, not one another modal covers (#776)."""

        return self._modal is not None and content in (self._modal, self._modal_focus)

    def add_float(self, float_: Float) -> None:
        self._floats.append(float_)
        self.invalidate()

    def remove_float(self, float_: Float) -> None:
        with contextlib.suppress(ValueError):
            self._floats.remove(float_)
        self.invalidate()

    def focus(self, target: AnyContainer) -> bool:
        """Focus ``target``; whether it took. A failure is logged, never raised.

        #671 — it used to be suppressed without a word: a modal built with no
        focusable window left the keys with the input it hides, and nothing
        said so. Logged at debug: nothing configures logging, so a warning is
        written to stderr, over the TUI's own drawing.
        """

        try:
            self.app.layout.focus(target)
        except Exception as exc:  # noqa: BLE001 — a torn-down layout must not crash the TUI
            logger.debug("could not focus %r: %s", target, exc)
            return False
        return True

    def focus_input(self) -> None:
        if self._input_window is not None:
            self.focus(self._input_window)

    def _input_has_focus(self) -> bool:
        """Whether the editor input window currently holds layout focus.

        Used to gate the global ``s-tab`` permission-cycle binding so it stays
        inert while a modal Float (approval dialog / picker / settings) owns
        focus (nit WP-0). Fail-safe: any error → ``False`` (binding inert).
        """

        if self._input_window is None:
            return False
        try:
            return self.app.layout.has_focus(self._input_window)
        except Exception:  # noqa: BLE001 — pre-run / torn-down layout → inert
            return False

    # === lifecycle =========================================================

    def invalidate(self) -> None:
        # No-op before the app runs / after it exits.
        with contextlib.suppress(Exception):
            self.app.invalidate()

    async def run(self) -> None:
        # #948 — the answer's stream renderer asks the running chrome how many
        # rows its live tail can have (``stream.lend_tail_room``).
        from aelix_coding_agent.tui.stream import lend_tail_room

        with lend_tail_room(self.stream_room):
            await self.app.run_async()

    def exit(self) -> None:
        # ``app.exit()`` raises if the app is not running — harmless at teardown.
        with contextlib.suppress(Exception):
            self.app.exit()

    #: #409 — Esc and Ctrl+C reach :attr:`on_interrupt` while this is set, running
    #: or not. The host sets it for the length of an auto-retry countdown, whose
    #: widget says "Esc to cancel": a compaction's summary retry counts down in an
    #: extension's ``compact`` too, which runs outside the ``set_running`` turn
    #: wrapper, where both keys were otherwise idle-mode keys (Esc inert, Ctrl+C
    #: the exit window). Declared here, at the end of the class, so the lines
    #: above keep their numbers (gated citations name them).
    interrupt_armed: bool = False

    # === #706/#948 — the rows of the window above the input =================

    #: The rows the window above the input gets this frame (``None``: every row
    #: it draws), and the rows the stream would get in it wanting more
    #: (:meth:`stream_room`), both noted by :meth:`_note_above_room`.
    _above_room: int | None = None
    _stream_room: int | None = None

    def stream_room(self) -> int | None:
        """#948 — how many rows the answer's live tail can have on screen.

        The rows the window above the input would get if the tail asked for
        every row, as prompt-toolkit shares the frame out (:func:`_shares`), the
        queued lines' optional spacer and hint left out (a row the stream needs
        is not spare for them), less the rows the other widgets above the input
        draw, and never under one row while the window gets any. A table the
        answer ends with is held in the tail while it fits (``StreamRenderer``).
        """

        return self._stream_room

    def _above_rows(self) -> tuple[list[str], range]:
        """#706 — the rows the widgets above the input draw, and which are the stream's.

        In the order the widgets were set, a line with a line end in it a row
        for each part (an extension may hand ``"a\\nb"`` to ``set_widget``); with
        the queued lines' spacer drawn, the blank rows they end with left out
        (#668).
        """

        rows: list[str] = []
        stream = range(0)
        for key, slot in self._widgets_above.items():
            drawn = "\n".join(slot).split("\n") if slot else []
            if key == "__stream__":
                stream = range(len(rows), len(rows) + len(drawn))
            rows.extend(drawn)
        if self._pending_spacer_drawn():
            while rows and not _plain(rows[-1]).strip():
                rows.pop()
        return rows, range(min(stream.start, len(rows)), min(stream.stop, len(rows)))

    def _above_rows_that_fit(self) -> list[str]:
        rows, stream = self._above_rows()
        room = self._above_room
        return rows if room is None else _rows_that_fit(rows, stream, room)

    def _note_above_room(self, dims: list[Dimension | None], height: int) -> None:
        """#706/#948 — note ``_above_room`` and :meth:`stream_room` for this frame.

        *dims* are the frame's rows' asks, ``None`` for the window above the
        input and the pending area, whose rows are counted here as drawn.
        """

        children = self._body.children
        above = children.index(self._stream_slot)
        shown = bool(self._stream_slot.filter())
        pending_shown = bool(self._pending_slot.filter())
        rows, _stream = self._above_rows()

        def share(want: int, pending: int, total: int) -> int:
            asks = [
                dim
                if dim is not None
                else _asks(want if index == above else pending if pending_shown else 0)
                for index, dim in enumerate(dims)
            ]
            return _shares(asks, total)[above]

        drawn = len(self._pending_rows_drawn())
        self._above_room = share(max(1, len(rows)) if shown else 0, drawn, height)
        if not shown:
            return  # #948 verify r2 F1: a frame the CPR hold blanks lends no room of 0
        total = self.app.output.get_size().rows
        hint = self._pending_hint_row
        least = len(self._pending_rows) - (
            1 if hint is not None and 0 <= hint < len(self._pending_rows) else 0
        )
        full = share(total if shown else 0, least, total)
        widgets = sum(
            len("\n".join(slot).split("\n"))
            for key, slot in self._widgets_above.items()
            if key != "__stream__" and slot
        )
        self._stream_room = max(min(full, 1), full - widgets)

    # === #632 (ADR-0280) — the bottom pin ===================================

    def _note_render(self, _app: object = None) -> None:
        """After every render: note the band, and pin once the screen is full.

        The chrome is pinned when, with no modal open, it reaches the terminal
        bottom: the rows above its first row plus its own height — the input
        counted as one row — fill the screen. A modal is left out on purpose,
        and a tall draft is counted as one row: either one alone would
        otherwise pin the chrome to the bottom of a screen the transcript has
        not filled, where today it follows the text (#632 F2). Nothing is
        noted from a render whose height is unknown (the repaint before a CPR
        answer), and nothing is pinned from a CPR answer to a query asked
        before clear() or a resize (``_fresh_cpr``); any failure leaves the
        chrome unpinned.
        """

        try:
            renderer = self.app.renderer
            size = self.app.output.get_size()
            if self._noted_size is not None and size != self._noted_size:
                # A resize erased and asked a CPR: older answers are stale, and
                # a settle still waiting is moot (prompt-toolkit repaints on
                # the resize's answer).
                self._restart_seq += 1
                self._arm_fresh_cpr()
            self._noted_size = size
            if not renderer.height_is_known:
                return
            self._band_rows = self._pad.last_rows
            self._hold_since = None
            if self._pinned or self._pin_failed or self._modal is not None:
                return
            if not self._fresh_cpr_answered():
                return
            above = renderer.rows_above_layout
            content = self.app.layout.container.preferred_height(size.columns, size.rows)
            draft = 0
            if self._input_row is not None:
                rows = self._input_row.preferred_height(size.columns, size.rows).preferred
                # #596 — the row is the framed input: its two lines are chrome,
                # always drawn, so only the draft's rows past the first are left out.
                draft = max(0, rows - _FRAME_ROWS - 1)
            # #596 — the completion menu's reserve is left out as a modal is: an
            # open menu alone must not pin a screen the transcript has not filled.
            draft += self._menu_rows()
        except Exception:  # noqa: BLE001 — height unknown / torn down → not pinned
            return
        if above + content.preferred - draft >= size.rows:
            self._pinned = True

    def _arm_fresh_cpr(self) -> None:
        """Make pin detection wait for the CPR answer to the query asked last.

        prompt-toolkit applies every CPR answer to the current geometry
        (``Renderer.report_absolute_cursor_row``), and ``Renderer.reset`` keeps
        the queries still outstanding. An answer to one asked before clear()
        or a resize arrives first and describes a screen that is gone; pinned
        from it, the chrome would sit on the last rows of an empty screen for
        good. The answers come back in the order asked, so the newest query's
        is the first one that counts. With no new query (no CPR, or one was
        already pending and prompt-toolkit asked none), wait for the next one
        a print asks.
        """

        try:
            pending = self.app.renderer._waiting_for_cpr_futures
        except Exception:  # noqa: BLE001 — renderer without the queue → no gate
            self._fresh_cpr = None
            return
        if not self.app.output.responds_to_cpr:
            self._fresh_cpr = None  # the height was read synchronously
        else:
            self._fresh_cpr = pending[-1] if pending else _AWAIT_NEXT_CPR

    def _fresh_cpr_answered(self) -> bool:
        """Whether the CPR answer ``_arm_fresh_cpr`` waits for has arrived."""

        waited = self._fresh_cpr
        if waited is None:
            return True
        if waited is _AWAIT_NEXT_CPR:
            return False
        if not isinstance(waited, asyncio.Future) or not waited.done() or waited.cancelled():
            return False
        self._fresh_cpr = None
        return True

    def _rearm_fresh_cpr(self) -> None:
        """After a print's CPR query: wait for it if the one awaited is gone.

        Gone: cancelled, or dropped unanswered — a ``wait_for_cpr_responses``
        that gives up empties the whole queue, later queries included.
        """

        waited = self._fresh_cpr
        if waited is _AWAIT_NEXT_CPR:
            self._arm_fresh_cpr()
            return
        if not isinstance(waited, asyncio.Future) or (waited.done() and not waited.cancelled()):
            return
        try:
            dropped = waited.cancelled() or waited not in self.app.renderer._waiting_for_cpr_futures
        except Exception:  # noqa: BLE001 — renderer without the queue → stop waiting
            self._fresh_cpr = None
            return
        if dropped:
            self._arm_fresh_cpr()

    def _hold_for_cpr(self) -> bool:
        """Whether this repaint draws no chrome row: before a CPR answer, band open.

        ``in_terminal`` repaints right after its print, before the CPR answer
        says where the app's first row now is, so the pad cannot be sized: a
        pinned chrome with a band open would be drawn under the printed lines
        and jump down to the last rows one round trip later. A terminal with
        CSI 2026 never paints that frame (``_settle_pinned``); one without it
        would show the jump on every print until the band fills, so the frame
        draws nothing instead — the input, the widgets above and below it (the
        stream tail, a delegation panel) and an open modal. Held at most
        :data:`_CPR_HOLD_LIMIT` seconds: a print's settle then ends the hold
        and repaints; otherwise (a resize) the next ``refresh_interval``
        repaint draws it, as before #632; so does any failure.
        """

        if not self._pinned or self._band_rows <= 0:
            return False
        try:
            renderer = self.app.renderer
            if not renderer.waiting_for_cpr or renderer.height_is_known:
                return False
        except Exception:  # noqa: BLE001 — torn-down renderer → draw
            return False
        now = self._time()
        if self._hold_since is None:
            self._hold_since = now
        return now - self._hold_since <= _CPR_HOLD_LIMIT

    async def _settle_pinned(self, seq: int) -> None:
        """Repaint a pinned chrome inside the caller's CSI 2026 bracket.

        ADR-0194 left the CPR-gated rows out of the bracketed frame: the exit
        repaint of ``in_terminal`` runs before the CPR answer, and the answer's
        repaint lands after ``?2026l``. For a pinned chrome that frame is also
        in the wrong place. Waiting here for the answer and repainting at once
        — ``Application._redraw``, private, the call ``in_terminal`` itself
        makes — puts the chrome on the last rows inside the bracket. Skipped
        without CPR: Windows reads the rows below the cursor synchronously, so
        ``in_terminal``'s repaint is already right.

        The wait is at most :data:`_CPR_HOLD_LIMIT`: the output pump is waiting
        on this print, and a slower answer is a remote link. Then the hold ends
        and the frame is repainted, still inside the bracket, as before #632:
        left held, a 2026 terminal would paint a frame with no chrome row for
        the rest of the round trip (#632 round 2). prompt-toolkit repaints when
        the answer comes. ``Renderer.wait_for_cpr_responses`` goes on in the
        background; it gives up after a second, returning normally, so whether
        an answer came is read from the queries it waited on (``asked``), not
        from the live queue, where a resize's own query would look like a
        missing answer.

        ``seq`` is this print's ``_restart_seq``. A clear(), a resize or a later
        print since makes the wait moot: the first two start the renderer over,
        and the later print settles itself. A failure — no answer, or the wait
        or the repaint raising — drops the pin for the session; the chrome then
        lays out as it did before #632.
        """

        self._rearm_fresh_cpr()
        if not self._pinned:
            return
        try:
            if not self.app.output.responds_to_cpr:
                return
            renderer = self.app.renderer
            asked = list(renderer._waiting_for_cpr_futures)
            waiting = asyncio.ensure_future(renderer.wait_for_cpr_responses())
            done, _ = await asyncio.wait({waiting}, timeout=_CPR_HOLD_LIMIT)
            if waiting not in done:
                waiting.add_done_callback(lambda task: self._check_late_cpr(task, asked, seq))
                if not self._settle_is_moot(seq):
                    self._hold_since = float("-inf")  # the hold is over for this print
                    self.app._redraw()
                return
            waiting.result()
            if self._settle_is_moot(seq):
                return
            if not self._answered(asked):
                self._drop_pin("no CPR answer within the wait")
                return
            self.app._redraw()
        except Exception:  # noqa: BLE001 — a private API that moved → today's layout
            logger.debug("bottom pin: the pinned repaint failed", exc_info=True)
            self._drop_pin("the pinned repaint raised")

    def _settle_is_moot(self, seq: int) -> bool:
        """A clear() or a later print since, the pin gone, or a block running."""

        return (
            seq != self._restart_seq
            or not self._pinned
            or bool(getattr(self.app, "_running_in_terminal", False))
        )

    def _answered(self, asked: list[asyncio.Future[None]]) -> bool:
        """Whether every CPR query a settle waited on got its answer.

        ``wait_for_cpr_responses`` cancels the ones it gave up on. With none
        asked (no query was outstanding), the renderer must know its height.
        """

        if asked:
            return all(f.done() and not f.cancelled() for f in asked)
        renderer = self.app.renderer
        return not renderer.waiting_for_cpr and renderer.height_is_known

    def _check_late_cpr(
        self, task: asyncio.Future[None], asked: list[asyncio.Future[None]], seq: int
    ) -> None:
        """The background end of a settle that stopped waiting at the limit."""

        try:
            if task.cancelled() or task.exception() is not None:
                return
            if self._settle_is_moot(seq) or self._answered(asked):
                return
        except Exception:  # noqa: BLE001 — torn down → nothing to drop
            return
        self._drop_pin("no CPR answer within a second")

    def _drop_pin(self, why: str) -> None:
        """Lay the chrome out as before #632 for the rest of the session."""

        logger.debug("bottom pin dropped: %s", why)
        self._pinned = False
        self._pin_failed = True
        self.invalidate()

    # #732 — the last scrollback write, which a ``BlankRowAbove`` after it reads.
    _last_printed: object = None

    def _print_one(self, renderable: object) -> None:
        """One scrollback write (:func:`_print_to`), remembered for the next one.

        #732 — a :class:`BlankRowAbove` draws its blank row only when the last
        row the scrollback got is not blank already: the user's echo ends on
        one, so a turn that committed nothing after it would have drawn two.
        """

        if isinstance(renderable, BlankRowAbove):
            if not _ends_on_blank_row(self._console, self._last_printed):
                self._console.print()
            renderable = renderable.renderable
        _print_to(self._console, renderable)
        self._last_printed = renderable


class SoftWrapped:
    """A scrollback commit whose long lines the TERMINAL wraps, not Rich (#386).

    Rich hard-wraps a line wider than the console with real newlines. That is
    right for prose and wrong for a command meant to be copied: the update
    notice's install line broke at 80 columns, and the PowerShell one at 120
    (Windows Terminal's default width), and what a user copied was pieces of
    it. Printed with ``soft_wrap=True`` each line is written whole, the terminal
    wraps it, and a terminal joins a soft wrap again on copy. ``renderable`` is
    the attribute name the commit spies already unwrap.
    """

    __slots__ = ("renderable",)

    def __init__(self, renderable: object) -> None:
        self.renderable = renderable


class BlankRowAbove:
    """A scrollback commit drawn one blank row under what is above it (#732).

    The row is drawn only when the scrollback's last row is not blank already
    (:meth:`AelixChrome._print_one`), so it is one row under an answer and
    under the user's echo, which ends on a blank row, alike. ``renderable`` is
    the attribute name the commit spies already unwrap.
    """

    __slots__ = ("renderable",)

    def __init__(self, renderable: object) -> None:
        self.renderable = renderable


def _print_to(console: Console, renderable: object) -> None:
    """One scrollback write; a :class:`SoftWrapped` one is not hard-wrapped."""

    if isinstance(renderable, SoftWrapped):
        console.print(renderable.renderable, soft_wrap=True)
    else:
        console.print(renderable)


def _ends_on_blank_row(console: Console, renderable: object) -> bool:
    """#732 — whether *renderable*, printed, leaves a last row that looks blank.

    Rendered again at the console's width, once per :class:`BlankRowAbove`.
    Nothing printed yet, a renderable that draws no row, or a render that
    raises reads as not blank: the row is drawn. On a console that paints, a
    space with a background (or reversed) is not blank: an answer that ends in
    a code block ends on its padding row, spaces on the block's colour.
    """

    if renderable is None:
        return False
    if isinstance(renderable, SoftWrapped):
        renderable = renderable.renderable
    try:
        lines = console.render_lines(cast(RenderableType, renderable), pad=False)
    except Exception:  # noqa: BLE001 — a probe must never cost the write
        return False
    if not lines:
        return False
    paints = console.color_system is not None and not console.no_color
    for segment in lines[-1]:
        if segment.text.strip():
            return False
        style = segment.style
        if paints and segment.text and style is not None and (style.bgcolor or style.reverse):
            return False
    return True


def _asks(rows: int) -> Dimension:
    """What a window that draws *rows* rows and no more asks of the frame."""

    return Dimension(min=0, max=rows, preferred=rows)


def _shares(dims: list[Dimension], height: int) -> list[int]:
    """#706 — the rows prompt-toolkit's ``HSplit`` gives each of *dims* out of *height*.

    Its ``_divide_heights`` (prompt-toolkit 3.0.52) up to the preferred sizes:
    every child its minimum, then a row at a time to each in turn, by weight,
    while it is under its preferred size, until the rows run out; where the
    minimums do not fit it draws none of them. What it hands out past the
    preferred sizes goes to children that can grow past theirs, never to a
    ``dont_extend_height`` window such as the one above the input. The padding
    windows it puts between children take no row and leave the turns as they
    are. Measured against the window's own ``render_info`` in
    ``tests/tui/test_stream_table_rows_948.py``.
    """

    sizes = [dim.min for dim in dims]
    if sum(sizes) > height:
        return [0] * len(dims)
    stop = min(height, sum(dim.preferred for dim in dims))
    turns = take_using_weights(list(range(len(dims))), [dim.weight for dim in dims])
    while sum(sizes) < stop:
        index = next(turns)
        if sizes[index] < dims[index].preferred:
            sizes[index] += 1
    return sizes


def _rows_that_fit(rows: list[str], stream: range, room: int) -> list[str]:
    """#706 — *rows*, the widgets above the input, cut to the *room* rows they get.

    What goes first: the blank rows the stream's text ends with (the line end
    the output pump splits into one, a table's blank bottom edge), then the
    stream's oldest rows, down to its newest; then the other widgets' rows,
    from the bottom up, as 0.1.2 cut them; the newest answer row last. Before
    #706 prompt-toolkit cut the window's bottom rows: a steering line or a
    ``!`` block under the stream hid what the model was writing. pi draws the
    whole screen as one list and keeps its bottom rows in view
    (``packages/tui/src/tui-main-screen.ts``,
    ``previousViewportTop = Math.max(0, bufferLength - height)``).
    """

    excess = len(rows) - max(0, room)
    if excess <= 0:
        return rows
    gone: set[int] = set()
    last = stream.stop
    while excess and last > stream.start and not _plain(rows[last - 1]).strip():
        last -= 1
        gone.add(last)
        excess -= 1
    first = stream.start
    while excess and first < last - 1:
        gone.add(first)
        first += 1
        excess -= 1
    widgets = [i for i in reversed(range(len(rows))) if i not in gone and not first <= i < last]
    for index in [*widgets, *range(first, last)][:excess]:
        gone.add(index)
    return [row for index, row in enumerate(rows) if index not in gone]


__all__ = ["AelixChrome", "BlankRowAbove", "SoftWrapped"]
