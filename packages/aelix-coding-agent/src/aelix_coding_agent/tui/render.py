"""Sprint 6h₁₀a (ADR-0104) / 6h₁₀b (ADR-0105) — harness-event → output renderer.

:class:`EventRenderer` is the TUI's :meth:`AgentHarness.subscribe` sink. It
mirrors the rpc/print frontends but renders to the TUI instead of JSONL/stdout.

Sprint 6h₁₀b rework (ADR-0105): output no longer goes to a Rich ``Live`` (the
live region is owned by the prompt-toolkit chrome). Instead the renderer emits
through two synchronous sinks the chrome shell wires up:

- ``commit(renderable)`` — a finished Rich renderable → scrollback (queued, then
  flushed above the chrome via ``in_terminal``).
- ``set_tail(ansi)`` — the in-progress streamed-text window → the chrome stream
  widget (``StreamRenderer`` owns the window/throttle logic).

Dispatch is ``match`` on the ``type`` Literal; unknown types are no-ops
(forward-compatible). Terminal failures surface on ``message_end`` via
``stop_reason`` (loop.py path; the streaming ``error`` event is never re-emitted
as a ``MessageUpdateEvent``). Out-of-band prints finalize any open text stream
first so they never interleave with the live tail.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aelix_ai.messages import AssistantMessage
from aelix_ai.settings import DEFAULT_TOOL_CARD_MAX_LINES
from aelix_ai.utils.terminal_text import (
    Controls,
    contains_steering_chars,
    safe_error_for_terminal,
    safe_for_terminal,
)
from rich.cells import cell_len, set_cell_size
from rich.console import Group, RenderableType
from rich.constrain import Constrain
from rich.padding import Padding
from rich.style import Style
from rich.text import Span, Text

from .stream import (
    StreamRenderer,
    drop_format_controls,
    markdown_lines,
    plain_lines,
    space_format_controls,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from aelix_agent_core.contracts.descriptor import DescriptorEnvelope
    from aelix_agent_core.types import AgentEvent
    from aelix_ai.streaming import AssistantMessageEvent

    from .descriptors import DescriptorRenderer


# === #177 — what reaches the terminal ======================================
#
# Nearly every string this module writes was authored by someone other than the
# user: the MODEL writes tool names, tool arguments, reasoning and answers; a
# TOOL (or the file, page or process behind it) writes results; a PROVIDER
# writes error messages; an EXTENSION writes custom messages and components;
# and on ``/resume`` all of it comes back out of a session file that can arrive
# with a repository. ``rich`` is not a defence: it strips five control codes
# (BEL, BS, VT, FF, CR) and passes ESC, the one-byte C1 CSI (0x9B) and the
# BiDi overrides. MEASURED on aab1f210 through ``render_tool_call_line`` and a
# ``Console(force_terminal=True)``: a ``read`` path carrying an ST-terminated
# OSC 52 (a clipboard write) and ``ESC [ 2 J`` (erase the screen) reached the
# output bytes intact, and so did a tool result, a reasoning block, an error
# line and every replayed copy of them. So every such string goes through ``safe_for_terminal`` on its way to
# a renderable, in one of four shapes below — chosen by what the text IS, not
# by where it is drawn.


def _header_text(text: str) -> str:
    """One row: a tool name, a path, a command, an argument summary.

    Every steering character becomes a SPACE rather than vanishing, so a
    newline inside a ``bash`` command still separates its words (this is the
    ``command.replace("\\n", " ")`` the bash header always did, extended to the
    rest of C0/C1, DEL, BiDi and the Unicode line separators). An escape
    sequence collapses to its inert literal — ``ESC [ 2 J`` reads ``[2J`` — which
    is the convention of ``safe_for_terminal`` and says, on screen, that the
    model wrote something odd.
    """

    return safe_for_terminal(text, controls=Controls.SPACE)


def _safe_prose(text: str) -> str:
    """Model or extension prose: reasoning, an answer, a custom message body.

    Newlines and tabs survive (layout wants them); everything else that steers
    is deleted. Per CHARACTER, with no sequence parsing, and that is load-bearing
    for the streamed answer: the strip then commutes with concatenation, so
    sanitising each delta as it arrives yields exactly the string sanitising the
    finished ``text_end`` content yields. A sequence-aware strip would not —
    ``ESC`` in one delta and ``[2J`` in the next strip differently from the
    joined text — and the stream renderer's committed prefix would then
    disagree with its own final frame.

    Prose also loses the three BiDi marks the shared helper keeps (U+200E,
    U+200F, U+061C; :data:`stream._FORMAT_CONTROLS`), also per character. The
    answer's Markdown can still DECODE one out of an entity after this ran;
    ``markdown_lines`` removes what it rendered for that reason.
    """

    return drop_format_controls(safe_for_terminal(text, keep_newline=True, keep_tab=True))


#: One ANSI escape SEQUENCE: an OSC (``ESC ]`` … BEL / ``ESC \`` / 0x9C) or a
#: CSI-like sequence introduced by ``ESC`` or the one-byte C1 CSI. A port of
#: pi's ``ansiRegex`` (``packages/coding-agent/src/utils/ansi.ts``), which pi
#: runs over every tool result it displays (``core/tools/render-utils.ts``
#: ``getTextOutput``: ``sanitizeBinaryOutput(stripAnsi(text))``).
#:
#: Two deliberate differences from pi's pattern. The OSC body is
#: ``[^\x07\x1b\x9c\n]*`` instead of a lazy ``[\s\S]*?``: a lazy scan from every
#: ``ESC ]`` to the end of a 50 KB result that never terminates one is
#: quadratic, while stopping at the next possible terminator is linear —
#: MEASURED on a string of bare ``ESC ]``: the lazy form took 53 / 205 / 829 ms
#: for 2,500 / 5,000 / 10,000 of them, this one 1.5 ms for 25,000, on the UI
#: loop the renderer runs on. And the
#: body may not cross a NEWLINE, so stripping never changes how many lines a
#: result has — a stray ``ESC ]`` cannot swallow the next thirty lines of a
#: card (and with them the ``+N more lines`` count), it can only lose the rest
#: of its own line, which is what the terminal would have done with it.
_ANSI_SEQUENCE_RE = re.compile(
    r"\x1b\][^\x07\x1b\x9c\n]*(?:\x07|\x1b\\|\x9c)"
    r"|[\x1b\x9b][\[\]()#;?]*(?:\d{1,4}(?:[;:]\d{0,4})*)?[\dA-PR-TZcf-nq-uy=><~]"
)


def _safe_tool_output(text: str) -> str:
    """A tool result body, an edit diff, anything a TOOL printed.

    Whole escape sequences go first (:data:`_ANSI_SEQUENCE_RE`), then every
    remaining steering character. The sequence pass exists because coloured
    output is ORDINARY here — ``pytest``, ``git diff --color``, ``ls --color``
    — and the character pass alone would leave ``[31mFAILED[0m`` on every line
    of it. This is pi's rule for tool output (colour is dropped, not rendered),
    and it is also what lets a coloured ``git diff`` be recognised as a diff:
    its hunk header starts with ``ESC [ 36 m`` until this runs.
    """

    return safe_for_terminal(_ANSI_SEQUENCE_RE.sub("", text), keep_newline=True, keep_tab=True)


def _result_text(result: Any) -> str:
    """Extract a printable string from a ``ToolResult`` (or any payload)."""

    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts: list[str] = []
        for block in content:
            text = getattr(block, "text", None)
            parts.append(text if isinstance(text, str) else str(block))
        return "\n".join(parts)
    return str(content)


def _block_type(block: Any) -> Any:
    """Type discriminator tolerant of both dataclass blocks and raw dicts.

    ``TextContent``/``ImageContent`` objects expose ``.type`` as an attribute,
    but a ``custom_message`` entry's ``content`` is stored VERBATIM off the
    JSONL wire as ``[{"type": "text", "text": ...}]`` plain dicts
    (``entry_from_json``, no re-materialisation) — where ``type`` is a KEY,
    not an attribute (issue #62 review). Read both.
    """

    if isinstance(block, dict):
        return block.get("type")
    return getattr(block, "type", None)


def _block_text(block: Any) -> str:
    if isinstance(block, dict):
        return block.get("text", "") or ""
    return getattr(block, "text", "") or ""


def _join_text(content: Any) -> str:
    """Join the ``TextContent`` blocks of a message body into one string.

    Non-text blocks (images) are skipped. Blocks may be dataclass content
    objects OR raw wire dicts (custom messages — see :func:`_block_type`).
    Defensive: a non-iterable / odd payload yields ``""`` rather than raising
    during transcript replay.
    """

    if not isinstance(content, (list, tuple)):
        return ""
    return "\n".join(_block_text(b) for b in content if _block_type(b) == "text")


def component_to_text(component: Any, width: int) -> Text:
    """Snapshot a pi-tui ``Component`` (``render(width) -> list[str]`` of raw
    ANSI lines) into a Rich ``Text`` for the scrollback (issue #62, ADR-0183).

    The extension custom-message renderer returns a ``Component``; the shell
    closure converts it here so the (multi-line, ANSI) result is committed
    identically to a live-streamed block. Extracted module-level so the
    conversion is unit-testable (review MEDIUM: it was previously buried in a
    ``run_tui`` closure and never asserted).
    """

    lines = component.render(width)
    text = Text.from_ansi("\n".join(str(line) for line in lines))
    # #177 — a component's lines are ANSI BY CONTRACT, so the SGR has to be
    # read as style rather than stripped; ``from_ansi`` does that and drops the
    # ESC-introduced sequences it parses. What it leaves in ``.plain`` is the
    # rest: the one-byte C1 CSI (0x9B), BiDi overrides, an ESC it did not parse.
    # Replacing each with a SPACE keeps ``.plain`` the same LENGTH, so every
    # style span still covers exactly the characters it covered — the red stays
    # on the word that was red. A component is extension PROSE, so it also
    # loses the three BiDi marks the shared helper keeps (U+200E, U+200F,
    # U+061C), as a space for the same reason. Measured on 70651cd7: each of
    # them reached the bytes from a component, live and on replay.
    text.plain = space_format_controls(
        safe_for_terminal(text.plain, controls=Controls.SPACE, keep_newline=True, keep_tab=True)
    )
    # ``.plain`` is not all of it. ``from_ansi`` also reads an OSC 8 hyperlink
    # into ``Style.link``, and rich writes that target back out VERBATIM when it
    # draws the span. MEASURED on 33b6c43f: a target of
    # ``https://e.x/`` + BEL + an OSC 52 came out as an OSC 8 closed by the BEL
    # followed by a live clipboard write, live and on replay. A link survives
    # only when its target is clean (:func:`_link_is_clean`); otherwise the
    # LINK goes and the text and colour of the span stay.
    text.spans = [
        Span(span.start, span.end, _without_unsafe_link(span.style)) for span in text.spans
    ]
    if isinstance(text.style, Style):
        text.style = _without_unsafe_link(text.style)
    return text


#: The URL schemes a component's OSC 8 link may carry (#177). The ones a
#: terminal opens for a person on a click; anything else (``javascript:``, a
#: custom handler scheme) is dropped with the rest of an unclean link.
_LINK_SCHEMES = frozenset({"http", "https", "file", "mailto"})


def _link_is_clean(url: str) -> bool:
    """True when an OSC 8 target can be written back to the terminal as it is.

    No C0, C1 or DEL (``contains_steering_chars`` with nothing spared — a BEL or
    an ST ends the OSC 8 early and whatever follows is a new sequence), no BiDi
    or format control (the target is shown on hover), and a scheme from
    :data:`_LINK_SCHEMES`.
    """

    if not url or contains_steering_chars(url) or drop_format_controls(url) != url:
        return False
    scheme, colon, _rest = url.partition(":")
    return bool(colon) and scheme.lower() in _LINK_SCHEMES


def _without_unsafe_link(style: str | Style) -> str | Style:
    if isinstance(style, Style) and style.link and not _link_is_clean(style.link):
        return style.update_link(None)
    return style


def _compact_args(args: dict[str, Any]) -> str:
    """One-line, length-capped argument summary for a tool header.

    The values are ``repr``-ed, which already escapes a control character in a
    string; the KEYS were not, and a model writes those too (#177). The whole
    summary is made one terminal-safe row before it is capped, in that order —
    capping first would measure cells over characters that render as nothing.
    """

    if not args:
        return ""
    items = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return _cap_cells(_header_text(items), _HEADER_MAX_CELLS)


#: The ``custom_type`` of the record a ``!cmd`` leaves in the session
#: (``cli/repl.py``'s ``BASH_EXECUTION_TYPE``; spelled out because the renderer
#: does not import the REPL). Its body replays in the tool-output shape (#177).
_BASH_EXECUTION_TYPE = "bash_execution"

#: #702 — the ``final_error`` of the ``auto_retry_end`` an aborted retry wait
#: emits (``aelix_agent_core.harness.core``, the turn's backoff and the
#: compaction summary's), spelled out for the same reason.
_RETRY_CANCELLED = "Retry cancelled"

#: Tool-header summary cap, in terminal CELLS. Deliberately NOT derived from the
#: live width: the header is committed as a bare Rich ``Text`` to the adaptive
#: scrollback console, which soft-wraps it, so this is a density choice rather
#: than an overflow guard.
_HEADER_MAX_CELLS = 80

#: Cap on the PATH a ``read``/``write``/``edit`` header shows, in cells (#177).
#: Larger than :data:`_HEADER_MAX_CELLS` because a path is the one argument a
#: reader needs whole — two 80-column rows is deeper than any real checkout
#: nests — and cut from the FRONT, because the file name is at the end. It
#: exists for the path that is not real: the argument is model-authored, and an
#: uncapped 55 KB "path" is ~700 rows of header that scroll the transcript off
#: the screen without a single escape character in it.
_HEADER_PATH_MAX_CELLS = 160

#: Trailing reasoning lines held in the live tail while a thinking block
#: streams. Matches ``StreamRenderer``'s window so reasoning and answer text
#: occupy the same amount of screen while they are in flight.
_THINKING_LIVE_WINDOW = 12

#: Floor on how often the reasoning tail repaints, in seconds. Same 10 FPS floor
#: ``StreamRenderer`` settled on: above ~16 Hz the eye reads widget growth as
#: thrash rather than as a smooth update, and every push repaints a chrome
#: widget.
_THINKING_TAIL_MIN_DELAY = 0.1

#: Ceiling the adaptive throttle can back off to, in seconds. Same 2.0 as
#: ``StreamRenderer``'s ``max_delay``: past that the window stops reading as live.
_THINKING_TAIL_MAX_DELAY = 2.0

#: Rows of headroom above :data:`_THINKING_LIVE_WINDOW` when sizing the slice of
#: the accumulator that can still reach the window. The budget is counted in
#: CHARACTERS against a width counted in CELLS; one cell per character (ASCII) is
#: the case that yields the fewest rows per character, so ``width × (window +
#: slack)`` characters is ``window + slack`` rows at worst and more for any run of
#: wide glyphs. The slack keeps that worst case clear of the window exactly.
_THINKING_TAIL_LINE_SLACK = 2


def _cap_cells(text: str, limit: int) -> str:
    """Cap *text* at *limit* terminal CELLS, appending ``…`` when it is cut.

    Cells, not codepoints. These two headers measured with ``len()`` until issue
    #166: a Hangul or emoji summary passing an 80-CODEPOINT check is up to 160
    cells, so it silently ate two or three scrollback rows where an ASCII one
    took a single row. The adaptive console soft-wrapped it, which is why the
    unit mismatch was invisible — and why leaving it in place while the width
    became dynamic would have made the CJK case drift further, not less.
    ``_truncate_lines`` below has always measured cells; this makes the file
    agree with itself.
    """

    return text if cell_len(text) <= limit else set_cell_size(text, limit - 1) + "…"


def _cap_cells_keep_end(text: str, limit: int) -> str:
    """Cap *text* at *limit* cells by dropping its START, prefixing ``…``.

    :func:`_cap_cells` keeps the head, which for a path keeps the directories
    and loses the file name. Walks from the end so a wide glyph is never split.
    """

    if cell_len(text) <= limit:
        return text
    budget = limit - 1
    kept: list[str] = []
    used = 0
    for ch in reversed(text):
        width = cell_len(ch)
        if used + width > budget:
            break
        kept.append(ch)
        used += width
    return "…" + "".join(reversed(kept))


def _truncate_lines(text: str, max_lines: int, max_line_width: int = 76) -> tuple[list[str], int]:
    """Keep the first ``max_lines`` lines, each hard-capped at ``max_line_width``.

    PURE. Returns ``(kept_lines, hidden_count)`` where ``hidden_count`` is the
    number of trimmed trailing lines. Width is measured in **terminal cells**
    (CJK / wide chars count as 2) via ``rich.cells`` so a line of Hangul doesn't
    overflow; a too-wide line is cut to ``max_line_width - 1`` cells plus ``…``.
    The default leaves room for the 2-cell ``│ `` card gutter within an 80-col
    chrome.

    #177 — every KEPT line is made terminal-safe (:func:`_safe_tool_output`)
    BEFORE it is measured, in that order: a cell count taken over escape bytes
    that render as nothing is a wrong count, and a cut taken through the middle
    of a sequence can leave a different, still-live one. Only the kept lines
    pay for it, so a 50 KB result costs a 40-line strip here. The strip never
    removes a newline, so ``hidden`` is the same number either way.
    """

    lines = text.split("\n")
    kept = [_safe_tool_output(line) for line in lines[:max_lines]]
    hidden = len(lines) - len(kept)
    capped: list[str] = [
        line if cell_len(line) <= max_line_width else set_cell_size(line, max_line_width - 1) + "…"
        for line in kept
    ]
    return capped, hidden


def _tool_header(tool_name: str, args: dict[str, Any]) -> str:
    """Tool-aware one-line argument summary for the ``●`` start header.

    ``read``/``write``/``edit`` show the ``path`` (read appends an
    ``offset:limit`` line range when present); ``bash`` shows the ``command``;
    every other tool falls back to :func:`_compact_args`.

    Every argument here is MODEL-authored, and until #177 the path came back
    exactly as written — ``ESC``, an OSC, CR and LF included — with no cap. Each
    one is now a terminal-safe row (:func:`_header_text`) before it is formatted
    or measured; the path is capped at :data:`_HEADER_PATH_MAX_CELLS` from the
    front, the command at :data:`_HEADER_MAX_CELLS` from the back.
    """

    if tool_name in ("read", "write", "edit"):
        raw_path = args.get("path")
        if isinstance(raw_path, str) and raw_path:
            path = _cap_cells_keep_end(_header_text(raw_path), _HEADER_PATH_MAX_CELLS)
            if tool_name == "read":
                offset = args.get("offset")
                limit = args.get("limit")
                if offset or limit:
                    # Args come from unvalidated model tool-call JSON — a
                    # non-numeric offset/limit must degrade to the bare path,
                    # not raise inside the (unguarded) start-header render.
                    try:
                        start = int(offset) if offset else 0
                        if limit:
                            return f"{path}:{start}-{start + int(limit)}"
                        return f"{path}:{start}-"
                    except (TypeError, ValueError):
                        return path
            return path
    elif tool_name == "bash":
        command = args.get("command")
        if isinstance(command, str) and command:
            return _cap_cells(_header_text(command), _HEADER_MAX_CELLS)
    return _compact_args(args)


def _bash_exit_code(result: Any) -> int | None:
    """Extract a bash exit code from a ``ToolResult`` payload, else ``None``."""

    details = getattr(result, "details", None)
    code = getattr(details, "exit_code", None)
    return code if isinstance(code, int) else None


_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", re.MULTILINE)


def _looks_like_diff(text: str) -> bool:
    """True for difflib-style unified-diff output.

    Requires a real ``@@ -n,n +n,n @@`` hunk header (not bare ``@@``) so
    ordinary output — markdown with a ``---`` rule, lines starting with
    ``+``/``-`` — is not mis-coloured as a diff.
    """
    return _HUNK_HEADER_RE.search(text) is not None


def _render_diff(
    text: str,
    *,
    max_lines: int = 40,
    expand_id: int | None = None,
    max_line_width: int = 76,
) -> Group:
    """Colourise a unified diff: +green / -red / @@cyan / ---|+++ bold.

    ``expand_id`` (when the diff is truncated) is appended to the elision footer
    as a ``/expand N`` hint so the user can recover the full diff (ADR-0121).
    """
    kept, hidden = _truncate_lines(text, max_lines=max_lines, max_line_width=max_line_width)
    rows: list[Text] = []
    for line in kept:
        if line.startswith(("+++", "---")):
            style = "bold"
        elif line.startswith("@@"):
            style = "cyan"
        elif line.startswith("+"):
            style = "green"
        elif line.startswith("-"):
            style = "red"
        else:
            style = "dim"
        rows.append(Text(line, style=style))
    if hidden > 0:
        suffix = f" · /expand {expand_id}" if expand_id is not None else ""
        hint = f"… (+{hidden} more lines{suffix})"
        rows.append(Text(hint, style="dim"))
    return Group(*rows)


# Sprint 6h₂₅ (ADR-0153, TUI v2 quick-wins WP-6 trivial tier) — shared user-echo
# vocabulary. Human input was the weakest visual element (monochrome ``» text``
# with no separation, buried among colored tool cards / diffs / thinking). The
# trivial-tier lift was ONE helper every human-input site shares: a leading blank
# line for separation + a bold-cyan echo that stands out.
#
# #48 lands the medium tier that comment deferred — the full-width background
# bar. Padding + blank lines were still only NEGATIVE space, so a human turn read
# as "a gap" rather than as its own object, and a wrapped one lost even that.
_USER_MESSAGE_LABELS: dict[str, str] = {
    "prompt": "» ",
    "steer": "Steering: ",
    "follow_up": "Follow-up: ",
}

#: The user-echo bar. BOTH ENDS PINNED TO A HEX, AND NO ``bold``.
#:
#: The rest of this module names a colour and lets the terminal supply the
#: ground (``bold cyan``, ``dim``, …), which is only safe while the ground is
#: whatever the user already reads text on. A bar owns its ground, so BOTH
#: halves have to be stated — and stated as COLOURS, which is the part the first
#: version of this got wrong.
#:
#: IT SHIPPED AS ``bold black on cyan`` AND THAT NAMES NO COLOUR AT ALL. Rich
#: emits ``\x1b[1;30;46m`` for it, byte-identical at truecolor, 256, standard and
#: windows: SGR 30 and 46 are palette SLOTS 0 and 6, so what a reader sees is
#: entirely their theme's choice. The comment this replaces argued that as a
#: feature — "it tracks the user's theme" — three paragraphs after rejecting
#: ``reverse`` for delegating half the pair to that same theme. It delegated
#: both.
#:
#: SGR 1 IS THE HALF THAT ACTUALLY BROKE IT. Twelve of seventeen surveyed
#: terminals render bold plus a basic 30–37 foreground with the BRIGHT slot
#: instead (xterm ``boldColors`` default true, urxvt, Konsole — where it is not
#: configurable — mintty, PuTTY, Windows Terminal ``intenseTextStyle: bright``,
#: ConHost, iTerm2, xterm.js and so VS Code, WezTerm, Tilix, the Linux console);
#: VTE/GNOME, Alacritty, kitty, foot and Ghostty do not. Where it applies,
#: ``bold black`` arrives as slot 8 — a mid grey — on a cyan ground. MEASURED
#: over 24 published schemes: 4.65:1 → **1.16:1** on Gruvbox Dark, 6.14 → 1.42 on
#: Campbell, 10.61 → 2.02 on xterm. Without bold at all the floor is still
#: **1.67:1** (Catppuccin Latte), and 11 of 38 scheme rows miss WCAG AA before
#: bold is considered — eight of them LIGHT schemes.
#:
#: THE GROUND IS LIGHT BECAUSE A BAR HAS TO BE A BAND. Contrast says whether the
#: words can be read; it says nothing about whether the bar separates from the
#: transcript around it, which is the entire reason #48 exists — the turn read as
#: "a gap between coloured tool cards" and the bar was meant to give it its own
#: ground. That is the ground against the TERMINAL's own background, and it is
#: the axis a first pass at this ranked seven candidates without. MEASURED over
#: 25 shipped schemes, a dark teal ground (``#0f3a3f``) sits at 1.33:1 median
#: against the fifteen dark terminals and under 1.5:1 on FOURTEEN of the
#: twenty-five: the words stay legible and the bar stops being a bar. The
#: palette-slot design never had that problem, and that is the one thing it got
#: right — its ground is each theme's own slot 6, a saturated cyan on that
#: theme's background, so a large edge by construction. Keeping the polarity —
#: dark ink on a light-ish cyan — keeps it: 6.90 median on dark terminals and
#: 2.28 on light ones, against the old style's 6.24 and 3.30.
#:
#: The hue is cyan because that is already aelix's colour — the tool-card marker
#: and header are cyan, so the bar reads as part of the same product rather than
#: as a foreign stripe. It is DESATURATED to about a third of the old ground's
#: chroma because the bar is up to 120 cells wide and a saturated band that size
#: is the loudest thing on the screen. Within this family saturation is FREE:
#: measured from chroma 30 to 120, every step clears 7:1 on the text, reduces to
#: a teal at 256, and keeps the band visible on all 25 schemes. Chroma 49 is a
#: taste position on that dial, not a constraint.
#:
#: NO ``bold``, AND THAT IS THIS GROUND'S DOING. With a pinned foreground SGR 1
#: is normally free — ``38;2`` has no palette slot for bold-is-bright to
#: substitute, and xterm exempts SGR 38 by name. But rich REDUCES, and this pair
#: reduces to ``30;47``: a BASIC foreground again. Add SGR 1 and the same twelve
#: terminals turn slot 0 into slot 8, MEASURED at **1.30:1** worst (VS Code
#: Light+) against 2.82:1 without it. A dark ground would have reduced to slot 15,
#: already bright and immune; this one does not, so the weight goes.
#:
#: WHAT THE PIN DOES **NOT** BUY. Rich still reduces when the terminal admits
#: less, and the reduced colour is a different colour:
#:
#:   truecolor  ``38;2;4;23;26;48;2;131;176;180``  7.73:1, theme-proof
#:   256        ``38;5;16;48;5;109``               8.78:1, cube values, still teal
#:   standard   ``30;47``                          slots 0 and 7 — THEME DATA AGAIN
#:
#: ``standard`` is reached by ``TERM=xterm``, ``TERM=screen`` and an unset
#: ``TERM``, and there the worst of the 24 schemes is 2.82:1. That is not a floor;
#: it is close to the ceiling, because MEASURED over every slot pair rich can
#: emit, the best any 16-colour pair guarantees is 3.44:1 (slot 15 on slot 0,
#: worst case Catppuccin Latte) — and that pair is only reachable from a ground
#: dark enough to stop being a band. Against the old style's 1.16 it is more than
#: double.
#:
#: TMUX REDUCES AGAIN, AND HERE IT LANDS ON THE OLD BAR. Inside tmux ``TERM`` is
#: ``tmux-256color``, so rich resolves 256 EVEN WHEN THE OUTER TERMINAL IS
#: TRUECOLOR — the 256 row above is what a large share of users actually see,
#: which is why the ground was chosen to stay teal there. When the outer terminal
#: is 16-colour, tmux re-picks the nearest slot for each end SEPARATELY; measured
#: against tmux 3.4, cube 16 → slot 0 and cube 109 → slot 6, i.e. black on cyan —
#: byte-for-byte the bar this replaces. A floor rather than a fix, but not a
#: regression, which is what the dark grounds could not say: their light
#: foreground and teal ground both folded onto slot 6, 1.00:1, an invisible bar.
#:
#: ``reverse`` was the other candidate and was REJECTED on measurement. Rich
#: emits it as ``1;7;36``: foreground cyan plus SGR 7, and the terminal then
#: swaps, so the TEXT becomes the terminal's own background colour. On a dark
#: theme that is dark-on-cyan and fine; on a light one it is near-white on cyan,
#: which is the low-contrast case. It delegates half the pair to the user's
#: theme, and it is the half that can go wrong. "Cannot clash" was true of hue
#: and not of contrast.
#:
#: It is NOT routed through ``tui/themes.py``. That registry is the
#: EXTENSION-facing surface (``context.py`` hands it to widget factories); no
#: renderer in this module has ever consulted it, and its roles are
#: foreground-only. Wiring the transcript renderer to it is real work and is what
#: #58 (auto light/dark) is actually about — doing it here, for one line, would
#: leave the other twenty hardcoded styles behind and claim a theme integration
#: that does not exist.
#:
#: MEASURED through the commit path (``chrome.print_above`` →
#: ``chrome._console.print``): the SGR survives, pyte reads the cells back, and
#: with ``Padding`` every wrapped row is covered edge to edge. Piped output drops
#: the colour entirely — the text and its ``» `` marker still carry the turn
#: there, which is why the marker was not replaced by the bar. ``NO_COLOR`` does
#: NOT drop it entirely, which an earlier version of this comment claimed:
#: ``Segment.remove_color`` strips colour and KEEPS attributes. With no attribute
#: left on this style there is now nothing for it to keep, so the bytes are clean
#: — but the claim was wrong when it was written and would be wrong again the
#: moment an attribute came back.
#:
#: MEASURING THIS YOURSELF NEEDS A FRESH PROCESS. ``Style._add`` is
#: ``lru_cache``d on a value-equal key and the combined style memoises ``_ansi``
#: WITHOUT keying on the colour system, so whichever console renders this style
#: first decides the bytes every later console in that process reports. The old
#: style hid this — ``1;30;46`` at every depth — and a pinned one does not.
_USER_ECHO_STYLE = "#04171a on #83b0b4"

# #654 (ADR-0286) — what an Esc that took the user's text back says about it.
INPUT_RETURNED_NOTICE = "Your message is back in the input; the model will not see it."

# Sprint 6h₃₂ — the tool-call header marker. A bold filled ``●`` (replacing the
# thin ``⚙`` gear) reads at a glance against the dim result card below it; the
# tool NAME is bolded so it stands out from its argument summary. Shared by the
# live render path and transcript replay via :func:`render_tool_call_line`.
_TOOL_MARKER = "●"


# THE ECHO'S STRIP. C0 and DEL and C1, minus the newline and the tab, become a
# space rather than vanishing so a word boundary survives. C1 is in the set because
# ``\x9b`` IS a CSI — the one-byte spelling of ``\x1b[`` — which is the same reason
# ``aelix_agents/panel._flatten`` and ``cli/session_labels._clean`` carry it.
# The newline is spared because a multi-line paste is meant to be several rows of
# one bar.
#
# THE TAB IS SPARED FOR THE SAME REASON AND IT WAS NOT, AT FIRST. Mapping it to a
# space made every nesting level of a tab-indented paste — a Makefile, Go, tab
# indented C — render as ONE column, and the loss is permanent: the echo is
# replayed from the session file on every ``/resume``. Neither harm this strip
# exists for is a property of ``\t``. MEASURED at width 60: Rich expands the tab
# to its 8-column stop BEFORE writing, so the spaces are painted INSIDE the
# background run, no raw ``\t`` reaches the terminal in either arm, and every bar
# row is still exactly the full width. What ``\x1b`` and ``\x9b`` do — end the
# run and change the terminal's colour state — a tab does not do.
#
# #177 — this was a private ``str.translate`` map, and it is now
# ``safe_for_terminal`` in SPACE mode, because the map was the C0/C1 half of that
# helper and nothing else: the BiDi overrides (``\u202e`` renders
# ``trusted=false`` as ``trusted=true``), U+2028/2029 and the zero-width
# characters passed it. Same spaces, same spared ``\n`` and ``\t``.


#: Below this the ``Padding`` inset leaves no columns for text, so constraining
#: to it renders an empty bar rather than a narrow one.
_ECHO_MIN_CONSTRAIN = 2


def _strip_controls(text: str) -> str:
    """Replace every control character except ``\n`` and ``\t`` with a space.

    The echo is the one renderer here that puts a caller's bytes on the terminal
    unchanged, and the bar made that visible: an escape inside the text ends the
    background run and reaches the glass. See :func:`render_user_message`, and
    the comment above for why the tab is not one of those.
    """

    return safe_for_terminal(text, controls=Controls.SPACE, keep_newline=True, keep_tab=True)


def render_user_message(text: str, kind: str = "prompt", *, width: int | None = None) -> Group:
    """Build the canonical echo for a human turn (Sprint 6h₂₅, ADR-0153).

    Every site that echoes the user's own input — the live prompt, the replayed
    transcript, and steer / follow-up injections — routes through this helper so
    they share ONE visual language. The turn is a full-width, THREE-ROW bar
    (:data:`_USER_ECHO_STYLE`) — the text with one painted row above and one
    below — still fenced by an unpainted blank line outside it.

    #48 — WHY A BAR AND NOT MORE PADDING. ADR-0153 gave the echo a leading blank
    and bold cyan; Sprint 6h₃₂ added the trailing blank because one was "too
    subtle when the turn landed mid-stream". Both rounds bought separation with
    NEGATIVE space, and negative space is what a human turn was already made of —
    it read as a gap between coloured tool cards rather than as an object. The
    bar gives it its own ground, which is the one property none of the
    surrounding renderers use (tool cards colour their marker, diffs their
    gutter, reasoning is dim italic — all on the terminal's ground).

    THE VERTICAL INSET IS NOT A THIRD ROUND OF THAT (2026-08-19, owner). The two
    failed rounds bought separation by making the GAP bigger; this makes the
    OBJECT bigger, because the rows go inside the ground rather than outside it.
    A blank line above the bar reads as more of the same nothing that already
    surrounds every renderer here; a painted row above the text reads as the
    top edge of a thing. The unpainted fences from 6h₃₂ stay where they are, so
    the band does not touch the card above or below it.

    THE PRICE, MEASURED: a human turn is five emitted rows instead of three, of
    which three are painted. On an 80x24 terminal that is a fifth of the screen
    per turn, and it is the reason this is an owner decision rather than a
    tidy-up.

    ``Padding`` rather than a padded :class:`Text`: MEASURED, a manually
    right-padded ``Text`` covers only the FIRST row once the line wraps, leaving
    a ragged bar; ``Padding`` with a style fills every wrapped row edge to edge —
    the padded rows included, which is what makes the top and bottom edges span
    the width instead of ending where the text does. The ``(1, 1)`` inset keeps
    the glyphs off the terminal's left column and gives the band its two edge
    rows.

    ``kind`` selects the leading marker: ``"prompt"`` keeps the ``» `` chevron;
    ``"steer"`` / ``"follow_up"`` use a distinct ``Steering: `` / ``Follow-up: ``
    label inside the SAME bar. An unknown kind degrades to the prompt chevron.

    ``width`` BOUNDS THE PAINTED BAR, and the first version of this shipped
    without it. ``Padding`` resolves its width at print time from the console it
    is printed to, and ``chrome._console`` is a bare :class:`~rich.console.Console`
    — raw terminal columns — while every other renderer here is laid out against
    ``terminal_columns(...)``, which is capped at 120 (ADR-0219). MEASURED on the
    shipped build: the bar was 40 / 80 / 120 / **200** cells at those console
    widths, i.e. on a wide terminal a 200-cell band under 120-cell prose.

    :class:`~rich.constrain.Constrain` bounds the PAINT, not just the text —
    measured on the emitted SGR rather than on line length, because a wrapper
    that narrowed the text and let the padding fill the console would buy
    nothing. It only ever caps: at 40, 80 and 120 columns the output is
    byte-identical to the unbounded form.

    ``None`` means unbounded and exists for the many tests that construct this
    directly. Every production caller passes a width, and
    ``test_run_tui_smoke.py`` pins that end to end on the COMMITTED bytes, so a
    caller that silently falls back to the default is caught by what reaches the
    terminal rather than by the presence of a keyword.

    THE TEXT IS STRIPPED OF CONTROLS FIRST, and the bar is what made that
    necessary. ``Text`` does not interpret escapes but it does not remove them
    either, so a paste went to the terminal verbatim. MEASURED at width 40 with
    ``error: \\x1b[31mFAILED\\x1b[0m in test_x`` pasted in: 23 of the 40 cells were
    painted and 17 were NOT — the reset in the middle of the user's own text ended
    the bar's background — and the raw ``\\x1b[31m`` reached the glass, changing
    the terminal's colour state from inside a row this renderer claims to own.
    ``\\x9b``, the one-byte CSI, did the same. Stripped, that paste paints all 40
    and the escape shows as the literal characters it is. (An earlier draft of
    this paragraph reported 17 as the painted count; 17 is the complement.)

    Pasting coloured build output into a coding agent is ordinary input, so this
    is not a hostile-input defence first — it is a "the bar is one solid object"
    defence. It is BOTH, though: the same text is persisted to the session file
    and replayed by ``/resume``, and a session folder can arrive with a repository
    rather than being written by this user.

    ``\\n`` SURVIVES. A multi-line paste is meant to be several rows of one bar,
    which is what ``Padding`` gives it; deleting the newlines would join the
    lines into a run-on instead.
    """

    label = _USER_MESSAGE_LABELS.get(kind, _USER_MESSAGE_LABELS["prompt"])
    bar: RenderableType = Padding(
        Text(f"{label}{_strip_controls(text)}"), (1, 1), style=_USER_ECHO_STYLE
    )
    if width is not None and width > _ECHO_MIN_CONSTRAIN:
        # Below this the ``(1, 1)`` inset's HORIZONTAL half alone is the whole
        # budget and Constrain
        # renders an empty bar — measured, two blank rows where the turn used to
        # be. A terminal that narrow is already unusable; losing the echo of your
        # own input to a width CAP is a defect the cap introduced, so it does not
        # apply there and the console's own width takes over, which is what this
        # rendered before the cap existed.
        bar = Constrain(bar, width)
    return Group(Text(""), bar, Text(""))


def render_tool_call_line(tool_name: str, summary: str) -> Text:
    """Build the styled one-line header for a tool call (Sprint 6h₃₂).

    A bold ``●`` marker (more visible than the prior thin ``⚙`` gear) + the tool
    NAME in bold, then the argument ``summary`` in the default card weight inside
    parentheses. The whole line keeps the card's cyan hue; only the marker and
    name are bolded so the name reads first and the args stay secondary. Shared
    by the live (:meth:`EventRenderer._render_tool_start`) and replayed
    (:meth:`EventRenderer.replay`) paths so a resumed transcript is pixel-identical
    to a freshly-streamed turn.

    #177 — THIS is the boundary both paths share, so it is where the header is
    made terminal-safe, whatever the caller did first. The tool NAME is the
    model's as much as the arguments are: ``tool_execution_start`` is emitted
    before the name is looked up (``loop.py``), so a call to a tool that does
    not exist still draws a header, and on ``/resume`` the name comes out of the
    session file. It is capped at :data:`_HEADER_MAX_CELLS`; the summary was
    already capped by :func:`_tool_header` and is only stripped here.
    """

    line = Text()
    line.append(f"{_TOOL_MARKER} ", style="bold cyan")
    line.append(_cap_cells(_header_text(tool_name), _HEADER_MAX_CELLS), style="bold cyan")
    if summary:
        line.append(f"({_header_text(summary)})", style="cyan")
    return line


class EventRenderer:
    """Renders the harness :data:`AgentEvent` stream via commit/tail sinks.

    :param commit: sync sink for a finished Rich renderable (→ scrollback).
    :param set_tail: sync sink for the in-progress streamed-text window (→ chrome).
    :param width: render width for streamed text.
    """

    def __init__(
        self,
        *,
        commit: Callable[[object], None],
        set_tail: Callable[[str], None],
        width: int | Callable[[], int] = 80,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._commit = commit
        self._set_tail = set_tail
        self._time = time_fn
        # Issue #166 — a CALLABLE re-measures the terminal; an int keeps the
        # historical fixed behaviour for the many tests that pass one. The
        # resolution point is ``_new_stream``, which already runs once per
        # assistant message, so a resize is picked up from the next message on.
        # Committed scrollback is never reflowed: those bytes belong to the host
        # terminal (the app is ``full_screen=False``), which is the same
        # guarantee every other terminal program offers.
        self._width_of: Callable[[], int] = width if callable(width) else (lambda: width)
        self._text_stream: StreamRenderer | None = None
        # Written only while ``_text_stream`` is open, and cleared when it
        # closes (#285): text left here with no stream to commit it was printed
        # in front of the NEXT block's live tail and then dropped.
        self._text_accum: str = ""
        # #285 — "a reasoning flush closed the open answer stream early". A
        # ``text_end`` with no stream open is either the late end of that block
        # (in scrollback already: draw nothing) or a block that arrived WHOLE
        # (``text_start`` -> ``text_end``, no delta: commit it). The first is
        # ordinary: openai-completions sends its end events in block order at
        # end-of-stream, so the reasoning's ``thinking_end`` runs
        # ``_flush_thinking``, which closes the answer stream before the
        # answer's own ``text_end`` arrives — committing at that one prints the
        # answer twice. Set by ``_finalize_text`` when a flush closes a stream
        # that drew something, spent by the next stream-less ``text_end`` whose
        # text renders to something, cleared at ``message_start``. Only a flush
        # sets it: a block closed by its own ``text_end`` has no end still to
        # come, and a mark it left would swallow the next whole block of the
        # message (a streamed Responses message, then one that arrives whole).
        # Not keyed on ``content_index``: an adapter may rebuild ``text_delta``
        # without its index (it defaults to 0) while ``text_start``/``text_end``
        # carry the real one (review round 3).
        self._text_closed_early: bool = False
        self._thinking_accum: str = ""
        # Issue #170 — reasoning STREAMS to the live tail as it arrives instead
        # of appearing all at once when the block closes. Every shipping adapter
        # already emits ``thinking_delta`` in real time (anthropic, google,
        # openai-responses, openai-completions); the renderer was the only thing
        # holding them, so on a slow reasoning model the user watched a spinner
        # with nothing behind it.
        #
        # Only the live tail repaints while a part streams. Scrollback commits
        # at the boundary before text/tool output or when the block ends.
        self._thinking_index: int | None = None
        # Untrimmed, terminal-safe prefixes per content index (#169, #908).
        # The end snapshot includes earlier parts of a reopened index.
        self._thinking_committed: dict[int, str] = {}
        self._thinking_tail_when: float | None = None
        # "A live window is currently painted for this block." The RELEASE half
        # of the tail. Derived state is not good enough here: the obvious
        # ``was_streaming and not self.hide_thinking`` re-reads a flag the user
        # can flip MID-BLOCK (Ctrl+T, /settings), so the clear was skipped for
        # exactly the tail that was painted under the old value and the
        # reasoning the user just asked to hide stayed welded above the prompt.
        self._thinking_tail_shown: bool = False
        # Adaptive throttle, mirroring ``StreamRenderer``'s governor
        # (tui/stream.py:364-367). ``_THINKING_TAIL_MIN_DELAY`` is a FLOOR, not the
        # interval: if a push ever gets expensive the gap widens with it, so the
        # renderer can never spend an unbounded share of the turn inside its own
        # repaint. Reset per block, like ``_thinking_tail_when``.
        self._thinking_min_delay: float = _THINKING_TAIL_MIN_DELAY
        # Issue #133 item 2 — set when ``_render_message_error`` has already
        # printed a terminal-outcome line for the message that just ended, so
        # ``_render_turn_abort`` does not print a SECOND line for the same abort.
        # Scoped to the message_end -> turn_end adjacency it guards: cleared on
        # message_start AND consumed by ``_render_turn_abort``. See that method
        # for why it is a bool rather than the message object.
        self._outcome_reported: bool = False
        # #654 — between ``agent_start`` and ``agent_end``; whether the abort line
        # of that span has to say the input came back; and whether this run has
        # said so (:meth:`note_input_returned`).
        self._agent_running: bool = False
        self._input_returned: bool = False
        self._input_return_said: bool = False
        # #189 — the TEXT of the terminal-outcome line this renderer has already
        # committed for the message that just ended. Distinct from
        # ``_outcome_reported`` on purpose: that flag is CONSUMED by
        # ``_render_turn_abort`` on ``turn_end``, which fires before the
        # exception the harness re-raises reaches ``tui/shell.py`` — so by the
        # time the shell could ask, the bool is already back to False. This one
        # is consumed by the shell instead (:meth:`take_reported_error`), and it
        # holds the text rather than a bool so the shell can suppress ONLY the
        # duplicate and still print a genuinely different error.
        self._reported_error: str | None = None
        # #240 — the message that just ended carried ``stop_reason == "error"``.
        # A THIRD flag, because neither of the two above answers the question
        # the shell's credential-cache recovery asks. ``_outcome_reported`` is
        # already back to False by the time ``turn_end`` has run;
        # ``_reported_error`` is read-and-cleared by the #189 dedup (and only
        # in the ``except`` arm, which a provider failure never reaches) and
        # also fires for ``"aborted"``, which is the user's Esc and says
        # nothing about a credential. This one is set for ``"error"`` ALONE
        # and consumed by ``tui/shell.py`` AFTER ``harness.prompt`` returns.
        # See :meth:`take_turn_ended_in_error` for why that is the only signal.
        self._turn_ended_in_error: bool = False
        # #702 — how the last agent run ended, for the line the TUI leaves when
        # a typed turn is over: ``None`` before any run, else the last assistant
        # message's ``stop_reason`` (an auto-retry that succeeded ends on its
        # success). Consumed by :meth:`take_run_end`.
        self._run_seen: bool = False
        self._run_stop: str | None = None
        # /expand support (ADR-0121) — full, untruncated tool-result bodies kept
        # by sequential id so ``/expand N`` can recover the text a truncated card
        # elided. Only TRUNCATED cards get an id (that's when /expand is useful);
        # the id is surfaced on the truncation footer (``… /expand N``). Bounded
        # so a long session can't grow this without limit (oldest dropped first).
        self._expand_store: dict[int, str] = {}
        self._expand_seq: int = 0
        self._expand_max: int = 100
        # Issue #66 (TUI polish) — configurable cap on the NORMAL tool-card output
        # body, lowered 12 -> 5 by #247. The number is NOT spelled here: it is
        # imported so this seed and ``get_tool_card_max_lines()`` are one value
        # across the package boundary. run_tui overwrites this field at startup
        # from the persisted setting (clamped [3, 40]) whenever a SettingsManager
        # exists, which is every production launch — there is one run_tui call
        # site and it always passes one. So the seed itself governs only three
        # narrow cases: a suppressed getter exception, renderers built directly
        # by unit tests, and the ``_pyte`` harness (settings_manager=None).
        # Governs ONLY the normal-output card path in _render_tool_end — the
        # separate 40-line diff/error cap is a distinct literal and stays 40.
        self.tool_card_max_lines: int = DEFAULT_TOOL_CARD_MAX_LINES
        # ADR-0115 still holds and is why the COMMIT happens where it does:
        # ``thinking_end`` arrives at end-of-stream, after the answer already
        # streamed, so a part is committed BEFORE the text/tool that follows it.
        # Thinking-block visibility (Sprint 6h₁₅, ADR-0123). Default VISIBLE to
        # match pi's ``hideThinkingBlock`` default (False) — issue #50 reconcile:
        # the run_tui startup seed overwrites this from the persisted setting, so
        # this hardcoded default only governs headless / no-settings contexts and
        # must agree with the settings default (visible). When HIDDEN (persisted
        # setting or live Ctrl+T), pi shows an italic "Thinking…" placeholder to
        # keep reasoning-heavy models from flooding the transcript. Aelix
        # divergence from pi: pi's Ctrl+T rebuilds the whole chat to retroactively
        # toggle PAST blocks; inline scrollback can't, so the toggle affects
        # subsequent renders — but a collapsed block is routed through the /expand
        # store so its full reasoning stays recoverable (``💭 Thinking… (/expand N)``).
        #
        # A PROPERTY rather than a plain attribute (see the setter): since #170
        # reasoning is painted live, so turning the setting ON has to take the
        # already-painted window down. Doing that in the setter covers all three
        # writers in shell.py named run_tui (startup seed), _apply_live_setting
        # (/settings live-apply), and _toggle_thinking (Ctrl+T).
        self._hide_thinking: bool = False
        self.collapse_completed_thinking: bool = False
        self._hidden_thinking_label: str = "Thinking…"
        # Aelix-original DISPLAY gate: when True, the persisted compaction-summary
        # message (a ``UserMessage`` carrying ``COMPACTION_SUMMARY_PREFIX``) is
        # collapsed to a one-line marker on transcript replay. Seeded by run_tui
        # from ``SettingsManager.get_hide_compaction_summary()`` (live-applied via
        # /settings). The summary stays in the LLM context — this gates DISPLAY.
        self.hide_compaction_summary: bool = False
        # §B — live tool-result interception. Late-bound by run_tui to read the
        # descriptor registry by reference (returns a matching tool-renderer-desc
        # envelope for a tool_name, or None). ``descriptor_renderer`` builds the
        # custom view. Both unset → default Text-dump rendering (unchanged).
        self.get_tool_renderer_desc: Callable[[str], DescriptorEnvelope | None] | None = None
        self.descriptor_renderer: DescriptorRenderer | None = None
        # Issue #62 (ADR-0183) — extension custom-message rendering hook.
        # Late-bound by run_tui: given a DISPLAY-tier custom message (rich
        # ``CustomMessage`` with custom_type/content/details), returns a Rich
        # renderable from the extension's registered MessageRenderer, or None
        # to fall through to the default rendering (the get_tool_renderer_desc
        # idiom). Unset (headless/tests) → default rendering.
        self.render_custom_message: Callable[[Any], object | None] | None = None

    @property
    def hide_thinking(self) -> bool:
        """Whether to hide the live tail and collapse completed reasoning."""

        return self._hide_thinking

    @hide_thinking.setter
    def hide_thinking(self, value: bool) -> None:
        turning_on = value and not self._hide_thinking
        self._hide_thinking = value
        if turning_on:
            # Ctrl+T is most naturally pressed WHILE reasoning is scrolling by —
            # that is the moment it becomes noise. Honour it immediately instead
            # of at block close: the window comes down now, and the block still
            # commits as the collapsed placeholder when it ends.
            self._clear_thinking_tail()

    def on_agent_event(self, event: AgentEvent) -> None:
        if event.type == "agent_start":
            self._agent_running = True
            self._input_return_said = False
            self._run_seen = True
            self._run_stop = None
        elif event.type == "agent_end":
            self._agent_running = False
        elif event.type == "message_start":
            self._reset_message_state()
        elif event.type == "message_update":
            self._on_stream_event(event.assistant_message_event)
        elif event.type == "message_end":
            # Terminal failures arrive here as a MessageEndEvent whose message
            # carries stop_reason ∈ {"error","aborted"} (loop.py:457-482).
            self._finalize_text()
            self._close_thinking()
            self._render_message_error(event.message)
            self._note_run_stop(event.message)
        elif event.type == "turn_end":
            # ``_finalize_text`` FIRST so the partial streamed answer is committed
            # to scrollback before the abort notice — the notice has to read as
            # terminating the text above it, not as a header over nothing.
            self._finalize_text()
            # Same rule for reasoning, and the reason this branch is load-bearing:
            # abort emits ONLY turn_end (no message_end, and the cancelled adapter
            # never sends thinking_end), so without this the last painted frame of
            # reasoning stayed pinned above the prompt for the rest of the session.
            self._close_thinking()
            # ``getattr``, not ``event.message``: this branch never touched the
            # message before, and the renderer is a plain broadcast subscriber
            # that is fed bare ``SimpleNamespace(type="turn_end")`` stubs (e.g.
            # tests/tui/test_run_tui_smoke.py's refresh-generation tests). Reading
            # the attribute unconditionally turned those into an AttributeError
            # inside the subscriber — caught in review by the full suite.
            self._render_turn_abort(getattr(event, "message", None))
            self._note_run_stop(getattr(event, "message", None))
        elif event.type == "tool_execution_start":
            self._render_tool_start(event.tool_name, event.args)
        elif event.type == "tool_execution_end":
            self._render_tool_end(event.tool_name, event.result, event.is_error)
        elif event.type == "auto_retry_end":
            # #702 (Codex 702-retry-cancel) — Esc or Ctrl+C in a retry's backoff
            # ends the run there, after the ``error`` the retry was for and with
            # no ``turn_end`` of its own: the cancel is how it ended.
            if (
                getattr(event, "success", True) is False
                and getattr(event, "final_error", None) == _RETRY_CANCELLED
            ):
                self._run_stop = "aborted"
        # tool_execution_update / turn_start / unknown → no-op.

    def finalize(self) -> None:
        """Close any open streamed-text OR reasoning window (e.g. turn error)."""

        self._finalize_text()
        self._close_thinking()

    # === streaming-layer dispatch ==========================================

    def _on_stream_event(self, sev: AssistantMessageEvent) -> None:
        if sev.type == "text_delta":
            stream = self._text_stream
            if stream is None:
                stream = self._open_text_stream()
            # #177 — the answer is model prose; stripped per DELTA, which
            # :func:`_safe_prose` guarantees equals stripping the whole text, so
            # ``text_end``'s replacement below cannot disagree with the prefix
            # the stream already committed.
            self._text_accum += _safe_prose(sev.delta)
            stream.update(self._text_accum)
        elif sev.type == "text_end":
            if self._text_stream is None:
                if not markdown_lines(_safe_prose(sev.content or ""), self._width_of()):
                    # #285 — no stream open, and a text that renders to nothing
                    # by the test ``replay`` applies to a stored block: this end
                    # does nothing at all. Opening a stream would commit the
                    # reasoning still streaming around it (the rest of that block
                    # would commit again at its ``thinking_end``). Tested BEFORE
                    # the mark, which it neither spends nor sets: spending it let
                    # the late end of the block the flush closed draw that block
                    # a second time (review round 4). Texts that render to
                    # nothing, for example: only spaces, tabs and newlines; a
                    # lone ``>``; a raw HTML block such as ``<br>`` or
                    # ``<div></div>``; an HTML comment; a link-reference
                    # definition; only characters ``_safe_prose`` deletes, which
                    # are exactly C0 but tab and newline, DEL, C1, U+061C,
                    # U+200B, U+200E-U+200F, U+2028-U+202E, U+2066-U+2069 and
                    # U+FEFF. Of the whitespace the strip keeps, only space, tab
                    # and newline render to nothing: NBSP and the other Unicode
                    # spaces (U+1680, U+2000-U+200A, U+202F, U+205F, U+3000)
                    # draw two rows, and ZWJ, ZWNJ, SHY and WJ (format
                    # characters the strip keeps) and an entity Markdown decodes
                    # after the strip (``&#8238;``) draw one, here and in
                    # ``replay`` alike.
                    return
                if self._text_closed_early:
                    # The late end of the block a reasoning flush closed (see
                    # ``_text_closed_early``): its text is in scrollback already.
                    self._text_closed_early = False
                    return
                # #285 — the block arrived whole: ``text_start`` -> ``text_end``
                # with no delta (a Responses server that puts the text only in
                # ``output_item.done``, or an extension adapter). It gets the
                # delta path's commit: reasoning above it, then one final frame.
                # The cost is one extra Markdown render per stream-less end.
                self._open_text_stream()
            # The end event's copy wins over the deltas, as it does in the final
            # message (pi re-renders that message; scrollback that a long stream
            # already committed stays as it streamed).
            if sev.content:
                self._text_accum = _safe_prose(sev.content)
            self._finalize_text()
        elif sev.type == "thinking_delta":
            index = getattr(sev, "content_index", 0)
            if self._thinking_index is not None and index != self._thinking_index:
                # A new block started without an explicit end for the previous
                # one — close that one out before opening this.
                self._flush_thinking(self._thinking_accum)
            self._thinking_index = index
            # #177 — stripped on the way IN, so the live tail (which renders a
            # slice of this accumulator) never sees a raw escape.
            self._thinking_accum += _safe_prose(sev.delta)
            self._push_thinking_tail()
        elif sev.type == "thinking_end":
            self._end_thinking(sev.content, getattr(sev, "content_index", self._thinking_index))
        elif sev.type in ("done", "end"):
            self._finalize_text()
        elif sev.type == "error":
            self._finalize_text()
            self._close_thinking()
            message = sev.error_message or f"request {sev.reason}"
            # #177 — a provider's words, and sometimes a provider's whole
            # response body; ``safe_error_for_terminal`` is the bound every
            # error line on its way to a terminal gets (8 lines, 200 per line).
            self._commit(Text(f"✖ {safe_error_for_terminal(message)}", style="bold red"))

    # === helpers ===========================================================

    def render_width(self) -> int:
        """The width every renderer in this module lays out against, live.

        Public because ``tui/shell.py`` echoes the user's own turn from two sites
        this class does not own — the live prompt and a steer / follow-up
        injection — and those need the SAME number, not a second derivation of
        it. ``run_tui`` builds this renderer with
        ``width=lambda: terminal_columns(chrome, max_width=render_width_cap)``
        (issue #166), so reading it here is reading the one source rather than
        recomputing a matching one that can drift from it.

        A live ioctl per call, deliberately: callers resolve it once per thing
        they lay out, the same way :meth:`replay` does for a whole repaint.
        """

        return self._width_of()

    def _card_line_width(self) -> int:
        """Cells a tool-card / diff line may occupy at the current width.

        Four cells are reserved: two for the ``│ `` gutter each row is built with
        below, and two of slack so a cell-width measurement never lands exactly
        on the terminal edge.

        The floor is the HISTORICAL 76, and that is the important part. Cards and
        the approval dialog overflow differently, so the same rule does not apply
        to both:

        * the dialog is a prompt-toolkit float with ``wrap_lines=False`` — a row
          wider than the screen is CLIPPED, losing content silently, so its width
          must never exceed the terminal;
        * a card row is committed as a bare Rich ``Text`` to the ADAPTIVE
          scrollback console, which WRAPS it. Exceeding the terminal costs a
          second screen row; it loses nothing.

        Deriving this cap from the terminal in both directions therefore made
        narrow terminals strictly worse than before. Measured on a 60-column
        terminal with a 63-cell tool-output line: at the old fixed 76 the line
        survived and the console wrapped it, while ``60 - 4 = 56`` cut it to
        ``...T…`` — output DELETED that main displayed. Only widen.
        """

        return max(76, self._width_of() - 4)

    def _new_stream(self) -> StreamRenderer:
        return StreamRenderer(
            commit=lambda ansi: self._commit(Text.from_ansi(ansi)),
            set_tail=self._set_tail,
            width=self._width_of(),
        )

    def _open_text_stream(self) -> StreamRenderer:
        """Open the answer stream.

        Buffered reasoning is committed FIRST so it lands above the answer it
        preceded (ADR-0115) — for a block that streams and, since #285, for one
        that arrives whole at its ``text_end``.
        """

        self._flush_thinking(self._thinking_accum)
        stream = self._text_stream = self._new_stream()
        return stream

    def _reset_message_state(self) -> None:
        self._finalize_text()
        # Belt and braces: every terminal path already closes the reasoning
        # window, but a message that starts with one still painted would inherit
        # the previous turn's frame, and that is the one failure mode a user
        # cannot tell from a hang.
        self._clear_thinking_tail()
        self._text_accum = ""
        # Per message: a turn aborted or failed between the flush and the late
        # ``text_end`` never sends the end that would spend the mark, and left
        # set it would swallow the next message's first whole block.
        self._text_closed_early = False
        self._thinking_accum = ""
        self._thinking_index = None
        # A new message can start again at index 0, even with an end-only block.
        self._thinking_committed.clear()
        self._thinking_tail_when = None
        self._thinking_min_delay = _THINKING_TAIL_MIN_DELAY
        # A new message has not been reported on yet. This is the ONLY caller of
        # _reset_message_state (on_agent_event's ``message_start`` branch), so the
        # flag can never survive into a message it did not come from.
        self._outcome_reported = False
        self._reported_error = None
        self._turn_ended_in_error = False

    def _finalize_text(self, *, by_flush: bool = False) -> None:
        if self._text_stream is not None:
            self._text_stream.update(self._text_accum, final=True)
            drew = by_flush and bool(markdown_lines(self._text_accum, self._width_of()))
            self._text_stream = None
            self._text_accum = ""
            if drew:
                # #285 — a reasoning flush closed the answer before its own
                # ``text_end``: that end is still to come, and must not draw
                # the block a second time. Only if the block drew something: a
                # stream whose text renders to nothing has nothing to repeat,
                # and its own end, rendering to nothing too, does nothing, so a
                # mark left here would take the next whole block of the message
                # for that end and drop it (review round 4).
                self._text_closed_early = True

    def _render_message_error(self, message: object) -> None:
        if isinstance(message, AssistantMessage) and message.stop_reason in (
            "error",
            "aborted",
        ):
            detail = message.error_message or f"request {message.stop_reason}"
            # #177 — sanitised for the GLASS only. ``_reported_error`` keeps the
            # raw text because ``tui/shell.py`` compares it, byte for byte, with
            # ``str(exc)`` to suppress the duplicate (#189).
            self._commit(Text(f"✖ {safe_error_for_terminal(detail)}", style="bold red"))
            self._outcome_reported = True
            self._reported_error = detail
            # #240 — NARROWER than the two flags above on purpose. An
            # ``"aborted"`` message is the user's own Esc (or a signal); it
            # says nothing about the credential that was used, and paying a
            # shell start for every interrupt is a cost with no recovery behind
            # it. Only ``"error"`` — the shape a provider 401 arrives in — arms
            # the cache drop.
            if message.stop_reason == "error":
                self._turn_ended_in_error = True

    def _note_run_stop(self, message: object) -> None:
        if isinstance(message, AssistantMessage) or getattr(message, "role", None) == "assistant":
            stop = getattr(message, "stop_reason", None)
            if isinstance(stop, str):
                self._run_stop = stop

    def take_run_end(self) -> tuple[bool, str | None]:
        """#702 — ``(an agent run started, its last stop_reason)`` since the last call.

        Read-and-cleared, so a prompt that an ``input`` hook handled (no run)
        does not report the previous turn's. ``"aborted"`` is Esc, Ctrl+C or a
        signal (the close-out's ``turn_end``); ``"error"`` a provider failure
        the loop returned on.
        """

        seen, stop = self._run_seen, self._run_stop
        self._run_seen, self._run_stop = False, None
        return seen, stop

    def take_turn_ended_in_error(self) -> bool:
        """Did the message that just ended carry ``stop_reason == "error"``? (#240)

        Read-and-cleared like :meth:`take_reported_error`, and reset on the next
        ``message_start``, so a turn nobody asked about cannot arm the next one.

        It exists because ``harness.prompt`` does NOT raise for the failure its
        caller cares about. Every shipping adapter converts a provider failure
        into an ``AssistantErrorEvent`` (``providers/openai_completions.py``
        ``except Exception`` → ``yield AssistantErrorEvent(...)``);
        ``loop.py::_stream_assistant_response`` turns that into a terminal
        ``AssistantMessage(stop_reason="error")`` and the agent loop RETURNS on
        it, so ``prompt`` returns a normal result. Measured against a real
        :class:`AgentHarness` fed a 401-shaped error event: ``prompt`` returned
        normally with ``stop_reason == "error"`` and no exception. A recovery
        keyed off ``except Exception`` therefore never runs for a rejected
        credential — precisely the case it would be written for.
        """

        ended, self._turn_ended_in_error = self._turn_ended_in_error, False
        return ended

    def take_reported_error(self) -> str | None:
        """The terminal-outcome text already committed, read-and-cleared (#189).

        ``tui/shell.py`` wraps ``harness.prompt`` in a catch-and-print so a
        failed turn cannot kill the REPL. But an exception that escapes the
        agent loop reaches the glass TWICE: ``harness/core.py`` catches it,
        synthesises an ``AssistantMessage(stop_reason="error",
        error_message=str(exc))``, emits the ``message_end`` this renderer
        prints — and then re-raises the very same exception for the shell to
        print again. The harness comment there reasons that "the only
        behavioural delta is the added events"; the added events ARE a second
        copy, because the TUI already had a renderer for them.

        Returning the TEXT rather than a bool is what makes the suppression
        safe: the two strings are identical by construction (both are
        ``str(exc)``), so a mismatch means the shell is holding a DIFFERENT
        error and must still print it. The failure direction is therefore
        "print twice", never "print nothing".

        Read-and-clear: a turn whose error was reported but never re-raised
        (every shipping adapter converts provider failures to an
        ``AssistantErrorEvent``, which returns normally) must not leave a value
        behind that suppresses the NEXT turn's genuine error. ``message_start``
        clears it too, so both ends are covered.
        """

        text, self._reported_error = self._reported_error, None
        return text

    def _render_turn_abort(self, message: object) -> None:
        """Issue #133 item 2 — a user interrupt must leave a trace.

        pi prints "Operation aborted" from its ``message_end`` handler
        (interactive-mode.ts:2752-2757) because pi's abort is signal-based: the
        stream returns a message with stopReason "aborted" and ``message_end``
        fires normally on the way out (agent-loop.ts:195-199). Aelix aborts by
        CANCELLING the turn task, and the close-out (harness/core.py:6265-6300)
        deliberately emits ONLY ``turn_end`` + ``agent_end`` — no
        ``message_start``/``message_end`` pair, so that abort stays off the
        session write path. ``_render_message_error`` is message_end-only and
        therefore never ran: the Working row simply vanished and nothing at all
        reached scrollback.

        ``stop_reason == "aborted"`` on ``turn_end`` is produced by that close-out
        and, today, by nothing else — the harness never threads ``signal`` into
        ``agent_loop`` (core.py:6217-6223, loop.py:140), so no adapter can raise
        it. Normal turns carry "end_turn"/"tool_use"; provider failures carry
        "error" and already print via ``_render_message_error``. Cancelling the
        retry COUNTDOWN goes through ``abort_retry`` and prints its own line;
        the TUI routes an interrupt during the retry REQUEST to
        ``harness.abort()`` instead, though that abort does not currently take
        effect (see the retry note below).

        The dedupe guard is not decoration. ``AssistantErrorEvent`` is typed
        ``reason: Literal["aborted", "error"]``, so an adapter that starts
        honouring a signal WOULD emit message_end(aborted) immediately followed
        by turn_end(aborted) for that same message — and both sites would print.

        The guard is a BOOL that is cleared at both ends of the only window it
        has to cover. An earlier version keyed on the message OBJECT and claimed
        that "cannot go stale"; that was wrong in both directions, and both
        failures are measured, not theoretical:

        * Identity goes stale on REPLACEMENT. loop.py:473-482 identity-swaps the
          message when a message_end handler returns a replacement, so
          ``_render_message_error`` sees the ORIGINAL while turn_end carries the
          REPLACEMENT — ``is`` misses and the notice prints twice.
        * A bool cleared ONLY at message_start goes stale on the RETRY path.
          Measured by calling ``AgentHarness.abort()`` on a real harness while an
          auto-retry attempt was in flight, the emitted sequence is
          message_end("error") -> turn_end("error") -> auto_retry_start ->
          turn_start -> turn_end("aborted") with NO message_start in between, so
          a flag left set by the failed attempt would SUPPRESS the notice.
          Scope, honestly stated: this was reached through the programmatic
          ``abort()`` API. From the TUI keyboard it is currently NOT reachable,
          because interrupting an in-flight auto-retry does not abort at all
          today (Ctrl+C x2 and Esc all measured as no-ops against a hanging
          retry, on this build AND on the parent commit — a separate pre-existing
          gap, not something this change introduces or fixes). So this half of
          the guard is defensive for the keyboard path and load-bearing for the
          programmatic one.

        Hence: cleared on message_start, and CONSUMED here. The window it guards
        is exactly the adjacent message_end -> turn_end pair, which is the only
        shape that can double-print.

        Yellow, not the bold red every genuine failure uses: the whole point of
        the line is that the user can tell "I stopped it" from "it crashed".
        """

        # Read-and-clear BEFORE the stop_reason check: the turn is over either
        # way, so a flag set by this turn must never outlive it.
        already_reported = self._outcome_reported
        self._outcome_reported = False
        returned = self._input_returned
        self._input_returned = False
        if getattr(message, "stop_reason", None) != "aborted":
            return
        if already_reported:
            return
        if returned:
            self._input_return_said = True
        notice = (
            f"✖ Operation aborted. {INPUT_RETURNED_NOTICE}" if returned else "✖ Operation aborted"
        )
        self._commit(Text(notice, style="yellow"))

    def note_input_returned(self) -> None:
        """#654 (ADR-0286) — what the user sent is back in the input box. Say so once.

        While the turn is open the abort line below says it, as one line. A withdraw
        after ``agent_end`` (the retry countdown, whose line is already out) has no
        such line left to join. Once per run: an Esc during the overflow summary comes
        here for the queued lines and again for the withdrawn prompt.
        """

        if self._input_return_said:
            return
        if self._agent_running:
            self._input_returned = True
        else:
            self._input_return_said = True
            self._commit(Text(INPUT_RETURNED_NOTICE, style="yellow"))

    def _thinking_tail_source(self, width: int) -> str:
        """The suffix of the accumulator that can still reach the visible window.

        Rendering the WHOLE accumulator to keep 12 lines is quadratic: cost per
        frame grows with the block while the frames keep coming at the throttle
        floor, so a 150KB chain of thought spent tens of seconds inside
        ``plain_lines`` — on the prompt-toolkit loop, since the harness calls the
        subscriber synchronously (harness/core.py:2801-2808). At 50KB, 98% of the
        rendered lines were discarded unread.

        Rich wraps each newline-separated line independently, so a slice that
        begins at a line boundary renders byte-identically to the full text from
        that boundary on. Hence: take a suffix generous enough to fill the window
        at this width even if every character lands on its own row, then
        resynchronise to the first boundary inside its first half — which leaves
        at least the other half, still more than the window needs. Only a slice
        with no boundary at all in that half (one unbroken mega-paragraph) can
        differ from the full render, and only in where the earliest visible row
        happens to break.
        """

        text = self._thinking_accum
        keep = max(1, width) * (_THINKING_LIVE_WINDOW + _THINKING_TAIL_LINE_SLACK)
        if len(text) <= keep * 2:
            return text
        window = text[-keep * 2 :]
        boundary = window.find("\n")
        if 0 <= boundary < keep:
            window = window[boundary + 1 :]
        return window

    def _push_thinking_tail(self) -> None:
        """Show the reasoning so far in the live tail (issue #170).

        Throttled, and skipped entirely when ``hide_thinking`` is on — the point
        of that setting is to NOT show reasoning, so streaming it and then
        collapsing it would be the loudest possible way to honour it.
        """

        if self.hide_thinking or not self._thinking_accum.strip():
            return
        if self._text_stream is not None:
            # The answer owns the live window once it starts streaming, and both
            # write the same last-writer-wins sink (shell.py:5047). A provider
            # that resumes reasoning after answer text — openai-completions
            # replays it on the same content_index — would otherwise flip the
            # window between the answer being typed and a reasoning fragment.
            # The reasoning is not lost: it still commits when the block closes.
            return
        now = self._time()
        # ``None`` = nothing shown for this block yet. The FIRST push is never
        # throttled: it is the "reasoning has started" moment, the single most
        # useful frame, and on a fresh block the user is otherwise looking at an
        # empty spinner. (Initialising this to 0.0 instead hid the first frame
        # whenever the clock started near zero — real ``monotonic()`` is large
        # enough to mask it, an injected test clock is not.)
        if self._thinking_tail_when is not None and (
            now - self._thinking_tail_when < self._thinking_min_delay
        ):
            return
        self._thinking_tail_when = now
        width = self._width_of()
        started = self._time()
        lines = plain_lines(self._thinking_tail_source(width), width, style="dim italic")
        render_time = self._time() - started
        # The governor ``StreamRenderer`` has had since 6h₂₄ (tui/stream.py:364-367):
        # hold the gap at ten times the render it just paid for. With the slice
        # above this should never leave the floor — which is the point. It is the
        # backstop that keeps ANY future renderer that is not O(1) in block size
        # from eating the turn, rather than a second copy of the same fix.
        self._thinking_min_delay = min(
            max(render_time * 10, _THINKING_TAIL_MIN_DELAY), _THINKING_TAIL_MAX_DELAY
        )
        self._set_tail("".join(lines[-_THINKING_LIVE_WINDOW:]))
        self._thinking_tail_shown = True

    def _clear_thinking_tail(self) -> None:
        """Take the live reasoning window down, if one is up.

        Gated on "a tail was painted", never on the CURRENT ``hide_thinking``
        value: the tail was written under whatever the flag was when the deltas
        arrived, and the user can flip it mid-block.
        """

        if not self._thinking_tail_shown:
            return
        self._thinking_tail_shown = False
        self._set_tail("")

    def _close_thinking(self) -> None:
        """End-of-turn close-out: commit whatever reasoning streamed, drop the tail.

        Called from every path that ends a turn without a ``thinking_end`` —
        abort, provider error, message error. Reasoning that was on screen lands
        in scrollback, matching what ``_finalize_text`` already does one line
        earlier for a partial ANSWER; the alternative (blink it out of existence
        the moment the user hits Esc) would make the two halves of the same turn
        disagree about whether partial output survives.
        """

        if self._thinking_index is None and not self._thinking_tail_shown:
            return
        self._flush_thinking(self._thinking_accum)

    def _end_thinking(self, content: str | None, index: int | None) -> None:
        pending = self._thinking_accum if index == self._thinking_index else ""
        committed = self._thinking_committed.get(index, "") if index is not None else ""
        snapshot = _safe_prose(content or "")
        pending = self._thinking_continuation(committed, pending, snapshot)
        self._flush_thinking(pending, index=index)

    @staticmethod
    def _thinking_continuation(committed: str, pending: str, snapshot: str) -> str:
        """What an index's end adds after part of it is in scrollback (#908).

        ``committed`` is in scrollback, ``pending`` streamed since, ``snapshot``
        is the end event's copy. Responses streams a ``\\n\\n`` delta per summary
        part that its final summary does not keep, so a snapshot that is not an
        exact extension is aligned with what was shown ignoring whitespace.
        """
        if not committed:
            return snapshot or pending
        if snapshot.startswith(committed + pending):
            return snapshot[len(committed) :]
        end, at = EventRenderer._visible(snapshot)
        shown = EventRenderer._visible(committed + pending)[0]
        streamed = EventRenderer._visible(pending)[0]
        if end.startswith(shown):
            # A cumulative snapshot: the pending part, then what follows it.
            return EventRenderer._pending_then_tail(pending, snapshot, at, len(shown))
        if streamed and end.startswith(streamed):
            # A snapshot of the reopened segment alone.
            return EventRenderer._pending_then_tail(pending, snapshot, at, len(streamed))
        # An unknown shape: only what streamed since the commit. The snapshot
        # cannot be placed against what is shown, so none of it is committed:
        # any part of it could print shown text again (a word or token test
        # cannot tell, because deltas join without boundaries). The saved
        # block is the snapshot, and a replay shows it.
        return pending

    @staticmethod
    def _visible(text: str) -> tuple[str, list[int]]:
        """``text`` without whitespace, and where each kept character is in it."""
        at = [i for i, char in enumerate(text) if not char.isspace()]
        return "".join(text[i] for i in at), at

    @staticmethod
    def _pending_then_tail(pending: str, snapshot: str, at: list[int], matched: int) -> str:
        """``pending``, then ``snapshot`` after its first ``matched`` visible characters."""
        tail = snapshot[at[matched - 1] + 1 :] if matched else snapshot
        if pending.strip():
            # The snapshot's own separator joins the two.
            return pending.rstrip() + tail
        # The tail opens a row: a separator within one line is not indentation.
        gap = tail[: len(tail) - len(tail.lstrip())]
        return tail if "\n" in gap else tail.lstrip()

    def _flush_thinking(self, content: str, *, index: int | None = None) -> None:
        """Commit a terminal-safe part and release its own live tail."""
        # #285 — an answer still open is closed EARLY: its own ``text_end`` is
        # yet to come (``_text_closed_early``).
        self._finalize_text(by_flush=True)
        if index is None:
            index = self._thinking_index
        if index == self._thinking_index:
            self._thinking_accum = ""
            self._thinking_index = None
            self._thinking_tail_when = None  # the next block starts unthrottled
            self._thinking_min_delay = _THINKING_TAIL_MIN_DELAY
            self._clear_thinking_tail()
        committed = self._thinking_committed.get(index, "") if index is not None else ""
        if index is not None and content:
            self._thinking_committed[index] = committed + content
        if committed:
            # Keep joiners inside real text (for example emoji sequences).
            if not content.replace("\u200d", "").strip():
                return
            if committed.endswith("\n") or content.lstrip(" \t").startswith("\n"):
                content = re.sub(r"^(?:[ \t]*\n)+", "", content)
                self._commit_thinking(content, preserve_indent=True)
                return
        self._commit_thinking(content)

    def _commit_thinking(self, content: str, *, preserve_indent: bool = False) -> None:
        # Replay shares presentation (#164) without reading or updating live state.
        text = content.rstrip() if preserve_indent else content.strip()
        if not text:
            return
        if self.hide_thinking or self.collapse_completed_thinking:
            # Keep the completed body in the /expand store and commit a
            # one-line placeholder for it.
            n = self._store_expandable(text)
            self._commit(
                Text(f"💭 {self._hidden_thinking_label} (/expand {n})", style="dim italic")
            )
        else:
            self._commit(Text(text, style="dim italic"))

    def _render_tool_start(self, tool_name: str, args: dict[str, Any]) -> None:
        # Reasoning that preceded a tool call renders above its card too.
        self._flush_thinking(self._thinking_accum)
        self._finalize_text()
        summary = _tool_header(tool_name, args)
        self._commit(render_tool_call_line(tool_name, summary))

    def _render_tool_end(self, tool_name: str, result: Any, is_error: bool) -> None:
        self._finalize_text()
        raw = _result_text(result)
        # §B — a stored tool-renderer-desc for this tool_name renders a custom view
        # (table/grid/form/text) instead of the default Text dump. The default
        # rendering is unchanged whenever no descriptor matches (or the lookup /
        # build raises — a faulty renderer must not swallow tool output). A
        # matched descriptor keeps full precedence: no truncation is applied.
        # #177 — the view gets the body AS IT ARRIVED, because it DECODES it:
        # its JSON keys, ``rows_path`` and ``text_path`` are looked up byte for
        # byte, and it makes safe what it DRAWS (:meth:`_render_with_descriptor`).
        # Handing it the cleaned body lost data (review round 3, measured on
        # d61473c9): a key holding a literal U+200B, as ``json.dumps(...,
        # ensure_ascii=False)`` writes it, no longer matched its column, and
        # ``FIELD<ZWSP>`` and ``FIELD`` became one form field.
        if self._render_with_descriptor(tool_name, raw.rstrip()):
            return
        # #177 — every other reader gets the body made terminal-safe ONCE, here:
        # the edit success line, diff detection and the ``/expand`` store all
        # get the same safe body. ``/expand N`` prints the stored text with no
        # renderer of its own in between (``commands.py``), so storing the raw
        # body would have reopened every card this closes.
        text = _safe_tool_output(raw).rstrip()
        exit_code = _bash_exit_code(result) if tool_name == "bash" else None
        if not text:
            return
        # §C′ (ADR-0138) — the edit tool now returns a SUCCESS MESSAGE as content
        # and its diff in ``details`` (Pi parity). Surface the colorized diff from
        # details: pi's diff is a line-numbered +/- format (NOT a ``@@`` unified
        # diff), so _looks_like_diff would miss it, but _render_diff colours by
        # the +/- prefix and renders it correctly.
        if not is_error and tool_name == "edit":
            diff_text = getattr(getattr(result, "details", None), "diff", "")
            if isinstance(diff_text, str) and diff_text.strip():
                # #177 — the diff quotes the FILE, which is not ours either.
                diff_text = _safe_tool_output(diff_text)
                cap = self._card_line_width()
                _, diff_hidden = _truncate_lines(diff_text, max_lines=40, max_line_width=cap)
                expand_id = self._store_expandable(diff_text) if diff_hidden > 0 else None
                diff_group = _render_diff(diff_text, expand_id=expand_id, max_line_width=cap)
                self._commit(Group(Text(text, style="green"), *diff_group.renderables))
                return
        # §C (ADR-0116) — diff-shaped tool output (edit/write difflib, or a
        # bash `git diff`) renders with +/- colour instead of flat dim text.
        # Errors keep the red card below (a failed edit isn't a diff to review).
        if not is_error and _looks_like_diff(text):
            cap = self._card_line_width()
            _, diff_hidden = _truncate_lines(text, max_lines=40, max_line_width=cap)
            expand_id = self._store_expandable(text) if diff_hidden > 0 else None
            diff_group = _render_diff(text, expand_id=expand_id, max_line_width=cap)
            if exit_code is not None and exit_code != 0:
                # Preserve the bash exit footer for diff-shaped output that
                # still reports a non-zero exit (e.g. `git diff --exit-code`).
                self._commit(Group(*diff_group.renderables, Text(f"exit {exit_code}", style="red")))
            else:
                self._commit(diff_group)
            return
        # §A — truncated, styled card under the ● header: a dim left-gutter block
        # (red when is_error), with a "+N more lines" footer when truncated and an
        # "exit N" footer for non-zero/failed bash. One committed renderable.
        # Error output is head-truncated too, but a Python traceback's diagnostic
        # tail (the exception type/message) lives at the bottom — so give errors a
        # higher cap to keep that visible (full detail still via a future /expand).
        kept, hidden = _truncate_lines(
            text,
            max_lines=40 if is_error else self.tool_card_max_lines,
            max_line_width=self._card_line_width(),
        )
        body_style = "red" if is_error else "dim"
        rows: list[Text] = [Text(f"│ {line}", style=body_style) for line in kept]
        if hidden > 0:
            expand_id = self._store_expandable(text)
            rows.append(Text(f"│ … (+{hidden} more lines · /expand {expand_id})", style="dim"))
        if exit_code is not None and exit_code != 0:
            rows.append(Text(f"│ exit {exit_code}", style="red"))
        self._commit(Group(*rows))

    def _store_expandable(self, full_text: str) -> int:
        """Retain ``full_text`` under a fresh id; return the id (for ``/expand``).

        Bounded to ``_expand_max`` entries — the oldest id is dropped when the
        store is full so a long session can't grow it without limit.
        """

        self._expand_seq += 1
        n = self._expand_seq
        self._expand_store[n] = full_text
        if len(self._expand_store) > self._expand_max:
            oldest = min(self._expand_store)
            del self._expand_store[oldest]
        return n

    def get_expanded(self, n: int) -> str | None:
        """Return the full, untruncated body stored for ``/expand N`` (or None).

        Untruncated but NOT raw (#177): every body is stored after it was made
        terminal-safe, because the ``/expand`` handler prints it as it is.
        """

        return self._expand_store.get(n)

    def reset_expand_store(self) -> None:
        """Drop all ``/expand`` ids + thinking flush state (W-review 6h₁₅ MEDIUM).

        The :class:`EventRenderer` is long-lived and reused across a session
        swap (``/new`` / ``/resume``), but ``/expand`` ids are scoped to the
        visible transcript — without this, after a swap ``/expand N`` would still
        return the PREVIOUS session's body (a cross-session leak, now widened by
        collapsed thinking landing in the same store). Called from ``run_tui``'s
        rebind seam so it fires on every swap.
        """

        self._expand_store.clear()
        self._expand_seq = 0
        self._thinking_committed.clear()

    def replay(self, messages: list[Any], *, one_commit: bool = False) -> None:
        """Re-render a loaded session's static messages into scrollback.

        pi ``renderCurrentSessionState`` parity (Sprint 6h₁₄b, ADR-0122): used by
        ``/resume`` after a session hot-swap, and (issue #165) by ``run_tui``'s
        startup paint. Reuses the live helpers (``_tool_header``,
        ``_render_tool_end``, ``markdown_lines``); truncated tool-result cards
        are stored too, so ``/expand`` works on them.

        It does NOT look identical to a freshly-streamed transcript, and this
        docstring said it did until issue #164. What still differs, and why each
        is left open rather than forgotten:

        * a **toolResult** carries no ``details`` on the wire
          (``messages.py``'s ``ToolResultMessage`` has none), so an edit's diff,
          a bash ``exit N`` footer and the green edit-success style cannot be
          recovered here — closing them needs a kernel-side field, not a render
          change;
        * ``tool_name`` is empty on a persisted toolResult, so a descriptor's
          custom card is silently skipped;
        * headers and cards do not interleave — replay walks one assistant
          message's ``●`` headers, then the toolResult cards;
        * a ``UserMessage`` records no steer/follow-up kind, so every echo is
          ``» ``; an image-only user turn renders nothing at all;
        (One entry used to sit here and no longer does: TWO thinking blocks in
        one message replayed BOTH while the live path showed only the first.
        That was the live side losing content, and #170 fixed it there — the
        idempotency latch is now keyed per ``content_index``, so the two agree
        by both being right rather than by replay being matched down.)
        (A second one never made this list and should have: a turn that failed
        by EXCEPTION replayed its failure TWICE — once as Markdown body text,
        once as the ``✖`` line — because ``harness/core.py`` writes the same
        sentence into ``content`` and ``error_message`` and only the second is
        live-rendered. Measured LIVE 1 / REPLAY 2. #194 fixed it HERE, in the
        assistant branch below, because every session already on disk carries
        both fields; ADR-0247 has the reasoning and the alternatives.)

        Static (no streaming) — never opens a text-stream window. Each message:
        user → ``» {text}``; assistant → thinking (dim italic) + text + ``●``
        tool-call headers + a terminal-error line; toolResult → the result card.

        #951 — ``one_commit=True`` collects the blocks and commits them as one
        :class:`~rich.console.Group`, so the chrome prints the call's repaint
        with one ``Console.print``, one terminal write on POSIX. Every block
        used to be committed on its own, and the chrome printed each with its
        own write: measured on 45a7753e, 4,854 ``TextIOWrapper.write`` calls for
        the startup repaint of a 3,200-entry session (cProfile, the lead's
        ``time_tui.py`` driver). A ``Group`` prints the rows its blocks print
        one by one (``tests/tui/test_bounded_resume_951.py``). The transcript
        repaints pass it (``tui/transcript_view.py``); the default keeps one
        commit per block, which is what the replay tests read.
        """

        self._finalize_text()  # belt-and-braces: no open stream during replay
        if not one_commit:
            self._replay_blocks(messages)
            return
        commit = self._commit
        blocks: list[Any] = []
        self._commit = blocks.append
        try:
            self._replay_blocks(messages)
        finally:
            self._commit = commit
        if blocks:
            commit(blocks[0] if len(blocks) == 1 else Group(*blocks))

    def _replay_blocks(self, messages: list[Any]) -> None:
        """:meth:`replay`'s walk: each message's blocks, through ``self._commit``."""

        # Resolved ONCE for the whole replay: ``_width_of`` does a live ioctl
        # per call (issue #166), so reading it per block would lay block 3 out
        # at a different measure than block 1 if the terminal were resized
        # mid-repaint.
        replay_width = self._width_of()
        for msg in messages:
            role = getattr(msg, "role", None)
            if role == "user":
                text = _join_text(getattr(msg, "content", []))
                if text.strip():
                    # Aelix-original: collapse the compaction-summary message to a
                    # one-line marker when the display gate is on (the summary
                    # stays in context; only its transcript render is suppressed).
                    from aelix_agent_core.session.context import (
                        COMPACTION_SUMMARY_PREFIX,
                    )

                    if self.hide_compaction_summary and text.startswith(COMPACTION_SUMMARY_PREFIX):
                        self._commit(
                            Text(
                                "⋯ (context compacted — summary hidden)",
                                style="dim",
                            )
                        )
                    else:
                        # Sprint 6h₂₅ (ADR-0153) — shared user-echo vocabulary so a
                        # replayed transcript echoes input identically to a live
                        # turn. ``replay_width`` is the same measure the rest of
                        # this repaint uses, resolved once above.
                        self._commit(render_user_message(text, width=replay_width))
            elif role == "assistant":
                stop = getattr(msg, "stop_reason", None)
                # Issue #194 — a turn that failed by EXCEPTION says so twice on
                # disk. ``harness/core.py`` synthesises the failure message with
                # ``content=[TextContent(text=f"[error] {exc}")]`` AND
                # ``error_message=str(exc)``, and both fields persist. The live
                # path renders only the second — a synthetic message is never
                # streamed, so no ``text_delta`` ever reaches the glass — but
                # replay walks ``content`` and THEN commits the stop-reason
                # line. Measured through a real harness over a real JSONL
                # session (``.omc/specs/194-measure.py``): LIVE 1, REPLAY 2 —
                # the same sentence once through Markdown (so a provider
                # message's backticks are eaten as code spans) and once as
                # ``✖ …``.
                #
                # Fixed HERE, not at the writer, for two reasons that were
                # measured rather than assumed:
                #
                # * every session already on disk carries both fields, so a
                #   writer-only change leaves every past failure doubled. The
                #   persisted-shape test in
                #   ``tests/tui/test_failed_turn_replay.py`` builds that message
                #   by hand and never touches the writer at all;
                # * that ``content`` is not decoration, it is what the MODEL
                #   reads next. Measured: the ``[error] …`` text is in the
                #   ``Context.messages`` the following ``prompt()`` sends AND in
                #   ``build_session_context`` after a reload. Deleting it to
                #   save one line of screen would hide the failure from the
                #   model.
                #
                # The match is EXACT because an ADAPTER-reported failure carries
                # the partial text the model really streamed
                # (``providers/anthropic.py:860`` snapshots ``output_content``
                # onto the error message), and that text must still replay.
                # ``harness/core.py`` is the only ``[error] `` synthesiser in
                # ``packages/``, so nothing else produces this shape.
                #
                # ``is not None`` and NOT a truth test: ``error_message=""`` is
                # a shape the writer itself produces — ``str(exc)`` is ``""``
                # for any exception raised with no message (a bare
                # ``TimeoutError()``, a third-party sentinel ``raise Stop()``),
                # and the body it pairs with is then ``"[error] "``. A truth
                # test read that as "no error message" and left the echo on
                # screen, so the exact defect #194 closes survived for exactly
                # the failures that carry the least information. Measured
                # through a real harness + a real JSONL round trip
                # (``.omc/specs/194-measure.py`` ARM 4): REPLAY 2 with ``if
                # err:``, 1 with this. ``error_message=None`` is a different
                # case and is deliberately NOT suppressed: there is no echo to
                # match, the ``✖`` line degrades to ``✖ request error``, and the
                # body is then the only record of what happened.
                echoed_failure: str | None = None
                if stop == "error":
                    err = getattr(msg, "error_message", None)
                    if err is not None:
                        echoed_failure = f"[error] {err}".strip()
                for block in getattr(msg, "content", []) or []:
                    btype = getattr(block, "type", None)
                    if btype == "thinking":
                        self._commit_thinking(_safe_prose(getattr(block, "thinking", "") or ""))
                    elif btype == "text":
                        body = getattr(block, "text", "") or ""
                        if echoed_failure is not None and body.strip() == echoed_failure:
                            # #194 — this block IS the ``✖`` line below, in the
                            # other of its two spellings. Skipping it here is
                            # "one line, not zero" for every input: the commit
                            # that replaces it is unconditional for ``stop ==
                            # "error"``. It is built from the very field this
                            # echo was built from, except when that field is
                            # ``""`` — then the echo said ``[error]`` and
                            # nothing else, and the surviving line is
                            # ``✖ request error``, which says strictly more.
                            #
                            # Both sides have only their OUTER whitespace
                            # stripped (``.strip()``, here and where
                            # ``echoed_failure`` is built). A persisted body
                            # that was re-wrapped or re-indented INSIDE does
                            # not match and keeps its render — deliberately:
                            # the exact-match rule is the whole safety
                            # argument, and loosening it is what eats an
                            # adapter-reported partial answer.
                            continue
                        # Issue #164 — render Markdown the way the live path
                        # does. Committing ``Text(body)`` put the raw SOURCE on
                        # screen: literal ``**bold**``, literal backticks, no
                        # bullets, no syntax highlighting.
                        #
                        # ``Text.from_ansi`` and not a bare ``Markdown``
                        # renderable: that is what the live commit sink builds
                        # (``_new_stream``), so replay commits the same TYPE.
                        # The guard is on the RENDERED lines, not on
                        # ``body.strip()`` — an HTML comment or a link-reference
                        # definition is non-blank and renders to nothing, and
                        # the live path commits nothing for it.
                        # #177 — stripped AFTER the #194 comparison above, which
                        # has to see the body exactly as the writer stored it.
                        rendered = markdown_lines(_safe_prose(body), replay_width)
                        if rendered:
                            self._commit(Text.from_ansi("".join(rendered)))
                    elif btype == "toolCall":
                        name = getattr(block, "tool_name", "") or ""
                        summary = _tool_header(name, getattr(block, "input", {}) or {})
                        self._commit(render_tool_call_line(name, summary))
                if stop in ("error", "aborted"):
                    detail = getattr(msg, "error_message", None) or f"request {stop}"
                    self._commit(Text(f"✖ {safe_error_for_terminal(detail)}", style="bold red"))
            elif role == "toolResult":
                # _render_tool_end reads result.content / .is_error and applies
                # the same truncation + /expand-store as a live tool card.
                self._render_tool_end(
                    getattr(msg, "tool_name", "") or "",
                    msg,
                    bool(getattr(msg, "is_error", False)),
                )
            elif role == "custom":
                # Issue #62 (ADR-0183) — DISPLAY-tier custom message (rich
                # ``CustomMessage`` from build_display_messages). The display
                # gate fires BEFORE any renderer lookup (pi
                # interactive-mode.ts:3109-3116): display=False stays in the
                # LLM context but never renders.
                if getattr(msg, "display", False):
                    self._render_custom(msg)

    def _render_custom(self, msg: Any) -> None:
        """Render one custom message: extension hook, else default.

        Pi ``CustomMessageComponent.rebuild()`` parity
        (``custom-message.ts:58-97``): a hook failure or ``None`` falls
        through SILENTLY to the default rendering — a bold ``[custom_type]``
        label + the plain content text (pi draws a themed box + markdown;
        Aelix scrollback is plain-text-first, divergence noted in ADR-0183).
        """

        hook = self.render_custom_message
        if hook is not None:
            try:
                renderable = hook(msg)
                if renderable is not None:
                    self._commit(renderable)
                    return
            except Exception:  # noqa: BLE001 — pi swallows renderer errors and
                # falls back (custom-message.ts:68-70). Aelix keeps the silent
                # FALLBACK (a bad renderer must not break replay) but, per the
                # "every skip/failure logs" convention (ADR-0181), records it at
                # DEBUG so a plugin dev can diagnose — no per-message warning spam.
                logger.debug(
                    "custom-message renderer failed for %r; using default rendering",
                    getattr(msg, "custom_type", None),
                    exc_info=True,
                )
        content = getattr(msg, "content", None)
        text = content if isinstance(content, str) else _join_text(content or [])
        # #177 — both halves are the extension's (and, on replay, the session
        # file's): the type is a one-row label, the body is prose. Except the
        # record of the user's own ``!cmd``: its body is the bytes a process
        # wrote, so it takes the tool-output shape, the one its live line took
        # (:meth:`user_bash_output`) — the colour codes go whole rather than
        # leaving ``[31m`` behind, and the marks stay, as in any tool output.
        custom_type = getattr(msg, "custom_type", "") or "custom"
        label = Text(f"[{_header_text(str(custom_type))}]", style="bold magenta")
        if text.strip():
            if custom_type == _BASH_EXECUTION_TYPE:
                self._commit(Group(label, Text(_safe_tool_output(text))))
            else:
                self._commit(Group(label, Text(_safe_prose(text))))
        else:
            self._commit(label)

    def _render_with_descriptor(self, tool_name: str, text: str) -> bool:
        lookup = self.get_tool_renderer_desc
        renderer = self.descriptor_renderer
        if lookup is None or renderer is None or not tool_name:
            return False
        try:
            envelope = lookup(tool_name)
            if envelope is None:
                return False
            # #177 — ``text`` is the result body as it arrived, so the view
            # decodes the tool's own data and looks its keys up as written. It
            # is not safe, and decoding would not make it so: ``"\\u001b]52;…"``
            # is eleven inert characters in the body and a raw ESC in the
            # decoded value (measured on 33b6c43f: the text view's
            # ``text_path`` value, a table cell, both halves of a form row and a
            # grid of strings drew an OSC 52 and ``ESC [ 2 J``, live and on
            # replay). And the title and column headers are the extension's
            # descriptor (measured on 70651cd7: an OSC 52 in either reached the
            # bytes). So the view gets the shapes to draw with, and applies them
            # to every string it draws, after its lookups: the descriptor's own
            # words are one header row each, everything taken from the result
            # (a decoded value, or the body itself when it is not JSON) is tool
            # output.
            rows = renderer.project_tool_result(envelope, text)
            self._commit(
                renderer.build_tool_renderable(
                    envelope, rows, heading=_header_text, value=_safe_tool_output
                )
            )
        except Exception:  # noqa: BLE001 — fall back to default on any failure
            return False
        return True

    def user_bash_output(self, output: str) -> Text:
        """The live line for the output of the user's own ``!cmd`` (#177).

        Bytes a process wrote, so they take the tool-output shape
        (:func:`_safe_tool_output`): escape sequences go whole, the rest of
        C0/C1 and BiDi go, newlines and tabs stay. ``tui/shell.py`` committed
        ``Text(output)`` raw while the replay of the same output (the
        ``bash_execution`` custom message) was already stripped. MEASURED on
        33b6c43f in a pty: ``!cat`` of a file holding an OSC 52 wrote it to the
        terminal live. Here rather than in the shell so the shapes stay in one
        module. The replay takes this shape too (:meth:`_render_custom`), so a
        resumed ``!cmd`` shows ``FAILED`` where its live line did, not
        ``[31mFAILED``.
        """

        return Text(_safe_tool_output(output.rstrip("\n")))


__all__ = [
    "EventRenderer",
    "component_to_text",
    "render_tool_call_line",
    "render_user_message",
    "_tool_header",
    "_truncate_lines",
]
