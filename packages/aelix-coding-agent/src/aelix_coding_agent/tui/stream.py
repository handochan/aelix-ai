"""Sprint 6h₁₀a (ADR-0104) / 6h₁₀b (ADR-0105) — streamed-text windowing.

aider ``mdstream.py`` parity: **stable** lines are committed to scrollback while
a small **trailing window** stays live, with an *adaptive throttle* so fast token
streams do not thrash the renderer (ADR-0088 Q10 — "~30 FPS max").

Sprint 6h₁₀b rework (ADR-0105): the live region is now owned by the
prompt-toolkit chrome (a continuously-running ``Application``), so Rich ``Live``
can no longer drive it (they would both fight for the terminal's one bottom
region + cursor). ``StreamRenderer`` is therefore **sink-based**: it keeps the
window/throttle logic but emits through two injected sinks —

- ``commit(ansi)`` — newly-stable ANSI lines → scrollback (the chrome's
  ``print_above`` pump in production; a list in tests).
- ``set_tail(ansi)`` — the live trailing window → the chrome stream widget
  (``""`` clears it on ``final``).

Both sinks are synchronous (called from the synchronous harness subscribe sink);
the async ``in_terminal`` flush happens in the chrome output pump, decoupled via
a queue so ordering is preserved.
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import re
import time
from collections.abc import Callable, Iterator

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.markdown import Markdown, MarkdownElement, TableElement
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))


#: The fewest cells a table gives each of its columns, on average. A wide
#: character takes two, and a column of one has nowhere to put it. Under this
#: the table is written one row to a line instead (:func:`_rows_as_lines`).
_MIN_TABLE_COLUMN = 2

#: Room added to a table's own width when it is measured, so the measurement is
#: never the width it was measured in.
_MEASURE_SLACK = 64

#: What stands between two cells of a row written as a line.
_CELL_GAP = " | "


def _natural_width(cells: list[Text]) -> int:
    """The widest line among *cells*, in terminal cells, as rich measures a ``Text``.

    ``splitlines``, not a split on ``\n``: rich MEASURES a cell's text by every
    line boundary ``str.splitlines`` knows (U+2028 among them; it draws such a
    cell on one line all the same), and a width that disagreed with rich's
    would put a cell's content into what :func:`_table_is_too_narrow` takes
    for the table's own edges and gutters.
    """

    return max((cell_len(line) for cell in cells for line in cell.plain.splitlines()), default=0)


def _column_texts(table: Table) -> list[list[Text]]:
    """Each column of *table* as ``[header, cell, ...]``, every entry a ``Text``."""

    columns: list[list[Text]] = []
    for column in table.columns:
        entries = [column.header, *column.cells]
        columns.append([e if isinstance(e, Text) else Text(str(e)) for e in entries])
    return columns


def _table_is_too_narrow(
    table: Table, columns: list[list[Text]], console: Console, options: ConsoleOptions
) -> bool:
    """Whether ``options.max_width`` leaves *table*'s columns under the minimum each.

    Decided from the number of columns and the width alone, never from what
    the cells hold. An answer is rendered again at every delta and the rows
    already stable are committed to the scrollback, so a choice that followed
    the content could change a table's layout after its first rows were
    committed: the scrollback then held both layouts and repeated rows
    (measured by the Codex review of #946, at 16 columns with a long cell
    arriving in a later row). A GFM table's column count is fixed by its
    delimiter row, so this answer is the same from the first row to the last.

    The cost of not looking at the cells: a table whose cells are short
    enough to fit is still written as lines wherever its columns average
    under two cells, though rich alone would have drawn it whole (20
    one-character columns under 80 cells wide, 9 under 36, four short ones
    under 16).

    What is compared is the room left after the table's own edges and gutters,
    which rich reports as the difference between the table's measured width
    and its cells' (measured with room to spare, so a cell of any length is
    not clamped to the measuring width).
    """

    if not columns:
        return False
    natural = sum(_natural_width(column) for column in columns)
    roomy = options.update_width(natural + 4 * len(columns) + _MEASURE_SLACK)
    chrome = console.measure(table, options=roomy).maximum - natural
    return options.max_width - chrome < len(columns) * _MIN_TABLE_COLUMN


def _rows_as_lines(columns: list[list[Text]]) -> Group:
    """*columns* with each row on a line of its own, its cells separated by ``|``.

    What a table becomes where the terminal has no room for its columns. The
    header row is first, in bold; every line folds, so nothing is cut here
    either. pi falls back to the table's markdown source in the same place
    (``packages/tui/src/components/markdown.ts``, ``renderTable``).

    ONE LINE TO A ROW, AND NOTHING THAT DEPENDS ON A LATER ROW. The stream
    renderer commits every line above its live window while the answer still
    arrives, and never takes a committed line back. A row drawn here is the
    same lines whatever follows it, so a table that grows only adds lines
    below. The first shape of this fallback wrote each row as ``header: value``
    records: a row was one line a column, the header-only state and a half
    arrived row put their lines into the scrollback before the values came,
    and a 20-column table at 80 cells lost the values of its first columns
    from the screen (the #946 delta verify).
    """

    lines: list[Text] = []
    for row in range(max(len(column) for column in columns)):
        line = Text(overflow="fold")
        for index, column in enumerate(columns):
            if index:
                line.append(_CELL_GAP, style="dim")
            if row < len(column):
                line.append_text(column[row])
        if row == 0:
            line.stylize("bold")
        lines.append(line)
    return Group(*lines)


class _FoldedTableElement(TableElement):
    """A markdown table none of whose text is cut.

    rich builds a markdown table with its columns' default overflow,
    ``ellipsis``: a cell wraps at spaces, and a word wider than its column (a
    path, a URL, an identifier, Korean or Japanese written with no spaces) is
    cut to the column and ends in ``…``, the rest of it never drawn. Measured
    on rich 14.3.4 at 120, 80, 50 and 30 columns, a three-column table with
    four such cells lost all four. The answer's text was in the session and
    nowhere on screen.

    This element takes the table rich built, so its box and styles stay rich's
    own for the installed version, and sets every column to ``fold``: a word
    that does not fit continues on the next row of its cell. Where the width
    leaves the columns under :data:`_MIN_TABLE_COLUMN` cells each, each row is
    written on a line of its own (:func:`_rows_as_lines`). pi wraps cells the
    same way and falls back to the markdown source when the table cannot fit
    (``packages/tui/src/components/markdown.ts``, ``renderTable``).

    What this does not reach: a table inside a list item or a block quote is
    given what the nesting leaves of the width, and where that is under two
    cells a wide character has nowhere to go; and ``<br>`` in a cell is inline
    HTML, which rich's markdown drops for every paragraph, tables included.
    """

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        for renderable in super().__rich_console__(console, options):
            if not isinstance(renderable, Table):
                yield renderable
                continue
            columns = _column_texts(renderable)
            if _table_is_too_narrow(renderable, columns, console, options):
                yield _rows_as_lines(columns)
                continue
            for column in renderable.columns:
                column.overflow = "fold"
            yield renderable


class _AelixMarkdown(Markdown):
    """rich's ``Markdown`` with :class:`_FoldedTableElement` for its tables."""

    elements = {**Markdown.elements, "table_open": _FoldedTableElement}


#: #177 — BiDi and format controls that may not reach the terminal from PROSE:
#: U+202A-202E, U+2066-2069, the marks U+200E/200F/061C (the shared helper keeps
#: the marks), U+2028/2029, U+200B and U+FEFF. Markdown DECODES ``&#8238;`` into
#: a raw U+202E after every strip that ran on the source (measured on 33b6c43f:
#: live tail, committed block and replay), so :func:`markdown_lines` drops them
#: from what it rendered. U+200D (ZWJ) is kept: it composes ``👩‍💻``.
_FORMAT_CONTROLS = dict.fromkeys(
    [*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x061C]
    + [0x2028, 0x2029, 0x200B, 0xFEFF]
)


def drop_format_controls(text: str) -> str:
    """*text* without :data:`_FORMAT_CONTROLS`.

    Per CHARACTER, so it commutes with concatenation the way the streamed
    answer needs (``render._safe_prose``), and it never touches an escape
    sequence, so it is safe to run over rendered ANSI.
    """

    return text.translate(_FORMAT_CONTROLS)


_FORMAT_CONTROLS_AS_SPACE = dict.fromkeys(_FORMAT_CONTROLS, " ")


def space_format_controls(text: str) -> str:
    """*text* with each of :data:`_FORMAT_CONTROLS` replaced by a SPACE.

    For text whose LENGTH must not change: an extension component's ``.plain``,
    under style spans that index into it (``render.component_to_text``).
    """

    return text.translate(_FORMAT_CONTROLS_AS_SPACE)


def plain_lines(text: str, width: int, *, style: str = "") -> list[str]:
    """Render *text* as PLAIN styled lines wrapped at *width* (no markdown).

    The reasoning counterpart to :func:`markdown_lines`. Thinking is not
    markdown: it is emitted as prose, it is shown dim italic, and running it
    through a Markdown renderer would restyle it (headings, bullets, code spans)
    and lose that. Kept next to its sibling so the two rendering modes are one
    read apart rather than one in ``stream.py`` and one improvised elsewhere.
    """

    if not text:
        return []
    buf = io.StringIO()
    # ``legacy_windows=False`` pinned as in ``approval_dialog._panel_to_ansi``
    # (issue #206): rich auto-detects that flag ONCE off the process stdout
    # (``rich/console.py:562-577``) and a missing Windows VT bit then rewrites
    # ROUNDED boxes to SQUARE anywhere in the process. This console only ever
    # writes into a ``StringIO`` whose ANSI is re-parsed downstream
    # (``render.py``'s ``Text.from_ansi`` → ``chrome.print_above``), so pinning
    # is free here. HONEST SCOPE: nothing on THIS path draws a substituted box
    # today — measured, rich renders markdown tables with ``box.SIMPLE``, which
    # is not in ``LEGACY_WINDOWS_SUBSTITUTIONS``. It is here so all four buffer
    # consoles carry one rule and a future Panel cannot regress silently.
    # NOT applied to ``chrome.py``'s live console, which writes to the real
    # terminal and would then emit raw ANSI at a host that cannot read it.
    Console(file=buf, force_terminal=True, width=width, legacy_windows=False).print(
        Text(text, style=style), end=""
    )
    return buf.getvalue().splitlines(keepends=True)


def markdown_lines(text: str, width: int, *, layout: _Layout | None = None) -> list[str]:
    """Markdown-render *text* at *width* into ANSI lines (``keepends=True``).

    The single place this project turns assistant prose into styled output
    (#164: the replay once committed the raw markdown source instead). Only the
    stream renderer passes *layout* (#948): the render notes in it where it drew
    its top-level tables, and draws the same bytes as without it.

    Returns ``[]`` for input that renders to nothing. That is not the same as
    empty input: ``<!-- hidden -->``, a link-reference definition and a footnote
    definition are all non-blank yet produce zero rendered lines, and the live
    path commits nothing for them (``stream.py``'s ``if new_stable:`` never
    fires). A caller that guards on ``text.strip()`` instead of on this return
    value emits a stray blank line the live path does not.
    """

    if not text:
        return []
    buf = io.StringIO()
    # ``legacy_windows=False`` pinned for the reason given in
    # :func:`plain_lines` above (issue #206) — same honest scope: markdown
    # tables render with ``box.SIMPLE`` today, so this is the one-rule pin,
    # not a fix for a box that currently downgrades.
    Console(file=buf, force_terminal=True, width=width, legacy_windows=False).print(
        _AelixMarkdown(text) if layout is None else _MeasuredMarkdown(text, layout), end=""
    )
    # #177 — AFTER rendering, because rendering is where ``&#8238;`` becomes
    # U+202E (see :data:`_FORMAT_CONTROLS`), and BEFORE ``splitlines``, which
    # breaks on U+2028/2029 and would otherwise count a decoded ``&#8232;`` as a
    # line of its own. The live tail, the committed lines and the replay all
    # come out of this one function.
    return drop_format_controls(buf.getvalue()).splitlines(keepends=True)


class StreamRenderer:
    """Windowed streamed-text renderer (sink-based; no Rich ``Live``).

    :param commit: sync sink for newly-stable ANSI line text (→ scrollback).
    :param set_tail: sync sink for the live trailing-window ANSI text (→ chrome).
    :param width: render width (snapshotted for the stream's lifetime).
    :param live_window: trailing lines kept live instead of committed.
    :param min_delay/max_delay: adaptive throttle bounds (seconds).
    :param time_fn: monotonic clock; injectable for deterministic tests.
    :param tail_room: rows the chrome can give the live tail, asked at each
        update (#948); by default the running chrome's (:func:`lend_tail_room`).
    """

    def __init__(
        self,
        *,
        commit: Callable[[str], None],
        set_tail: Callable[[str], None],
        width: int = 80,
        live_window: int = 12,
        min_delay: float = 0.1,
        max_delay: float = 2.0,
        time_fn: Callable[[], float] = time.monotonic,
        tail_room: Callable[[], int | None] | None = None,
    ) -> None:
        # Sprint 6h₂₄ v2 (flicker fix tier 2) set both defaults. ``live_window``
        # 6 → 12: each commit is an ``in_terminal`` suspend (a flicker frame), and
        # a doubled window halves how often one comes; most streams commit zero
        # or one batch. ``min_delay`` 1/20 → 0.1: a 10 FPS floor on how often
        # ``set_tail`` repaints the chrome's widget, under the ~16 Hz where growth
        # reads as thrash; the adaptive bump (render_time × 10) raises it further.
        self._commit = commit
        self._set_tail = set_tail
        self._width = max(1, width)
        self._live_window = max(0, live_window)
        self._floor = min_delay
        self._min_delay = min_delay
        self._max_delay = max_delay
        self._time = time_fn
        self._tail_room = tail_room

        self._done = 0  # lines committed to scrollback, as the last render drew them
        self._when: float = 0.0
        self._started: bool = False
        self._stopped: bool = False

    @property
    def min_delay(self) -> float:
        return self._min_delay

    @property
    def stopped(self) -> bool:
        return self._stopped

    def update(self, text: str, *, final: bool = False) -> None:
        """Render the full accumulated ``text``; ``final=True`` flushes + closes."""

        if self._stopped:
            return
        if not self._started and not text:
            if final:
                self._stopped = True
            return

        now = self._time()
        if not final and self._started and (now - self._when) < self._min_delay:
            return  # throttle: coalesce deltas arriving faster than min_delay
        self._when = now
        self._started = True

        start = self._time()
        lines = self._render_lines(text)
        render_time = self._time() - start
        self._min_delay = _clamp(render_time * 10, self._floor, self._max_delay)

        num_stable = len(lines) if final else max(0, len(lines) - self._live_window)
        done, num_stable, live = self._plan(lines, num_stable, final=final)
        new_stable = lines[done:num_stable]
        if new_stable:
            self._commit("".join(new_stable))
            done = num_stable
            self._anchor = None if final else _anchor_at(self._layout, num_stable)
        self._done = done

        if final:
            self._set_tail("")
            self._stopped = True
            return
        self._set_tail("".join(lines[live:]))

    def _render_lines(self, text: str) -> list[str]:
        # aider mdstream parity: the FULL accumulated text is re-rendered each
        # delta; only the stable prefix above the live window is committed, so
        # partial-markdown volatility (unclosed fences, forming tables) rides in
        # the live window. #948: the render also notes where its top-level
        # tables and their rows are, kept only when its line count is the one
        # the lines have (``splitlines`` also breaks at U+0085, U+001C-001E).
        layout = _Layout()
        lines = markdown_lines(text, self._width, layout=layout)
        self._layout = layout if len(lines) == layout.lines else None
        return lines

    def _plan(self, lines: list[str], stable: int, *, final: bool) -> tuple[int, int, int]:
        """#948 — this update's (first line to commit, end of the commit, first live line).

        *stable* is where the commit would end by the window alone. Without an
        open table the answer is ``(committed, stable, stable)``, as before #948.

        An open table (:meth:`_Layout.open_table`) can still grow: its last row
        may be unfinished, and a later, wider row lays every column out again.
        It is held whole in the live tail while its lines, less the blank ones
        it ends with (which the chrome cuts first), fit in the rows the chrome
        has for the tail (:meth:`_budget`), so it reaches the scrollback in one
        layout. Taller, the commit ends at the last row start at or above
        ``budget`` lines from the end, so never past where the window alone
        ends it (0.1.2's cut); the header may go out alone, the last row never
        does, and a row stays live until the rows under it fill the budget.

        Rows committed that way are counted in rows (``_anchor``), so a later
        render that lays them out in more or fewer lines, or that moves the
        table, still commits each row once. A table that forms under lines
        already committed, or whose rows the render could not find, is
        committed by the window alone, as before #948.
        """

        done = self._done
        layout = self._layout
        if layout is None:
            return done, stable, stable
        anchor = self._anchor
        if anchor is not None:
            done = layout.line_of(*anchor)
        table = None if final else layout.open_table()
        starts = None if table is None else table.row_starts()
        own = anchor is not None and table is not None and anchor[0] == table.ordinal
        if table is None or starts is None or (done > table.start and not own):
            return done, stable, stable if anchor is None else max(stable, done)
        top = table.start
        budget = self._budget()
        if done <= top and len(lines) - _blank_tail(lines) - top <= budget:
            return done, min(stable, top), min(stable, top)
        limit = len(lines) - budget
        end = max([done, *(top + start for start in starts if top + start <= limit)])
        return done, end, end

    def _budget(self) -> int:
        """#948 — the most lines a held table may keep in the live tail.

        The rows the chrome has for the tail (``tail_room``, else the running
        chrome's, :func:`lend_tail_room`), and never under ``live_window``:
        what fits in the window was never committed before #948 either.
        """

        room = self._tail_room or (_TAIL_ROOMS[-1] if _TAIL_ROOMS else None)
        rows = room() if room is not None else None
        return max(self._live_window, rows or 0)

    # #948 — declared at the end of the class, so the lines above keep their
    # numbers (``render.py`` cites the throttle's). ``_layout`` is where the
    # last render drew its tables (``None`` where its count could not be
    # trusted); ``_anchor`` is ``(table ordinal, rows committed, table start)``
    # while the commit ends at a row start of the open table.
    _layout: _Layout | None = None
    _anchor: tuple[int, int, int] | None = None


#: #948 — the rows the chrome can give the live tail, lent while it runs.
_TAIL_ROOMS: list[Callable[[], int | None]] = []


@contextlib.contextmanager
def lend_tail_room(room: Callable[[], int | None]) -> Iterator[None]:
    """#948 — let every :class:`StreamRenderer` ask *room* how many rows its tail can have.

    ``AelixChrome.run`` lends its count for as long as its application runs.
    The renderer is built where no chrome is in reach (``render.py``), so it
    asks here; one built with ``tail_room`` asks that instead.
    """

    _TAIL_ROOMS.append(room)
    try:
        yield
    finally:
        _TAIL_ROOMS.remove(room)


#: #948 — CSI and OSC sequences: what a rendered line draws, less these, is its text.
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

#: #948 — markdown-it's line ends (it reads ``\r\n`` and ``\r`` as ``\n``).
_SOURCE_LINE_ENDS = re.compile(r"\r\n?|\n")


def _blank_tail(lines: list[str]) -> int:
    """How many of *lines*, from the last, draw no text (a table's bottom edge)."""

    count = 0
    for line in reversed(lines):
        if _ESCAPES.sub("", line).strip():
            break
        count += 1
    return count


#: #948 — the meta key a measured render tags each body row of a table with.
_ROW_KEY = "aelix.stream.row"


class _DrawnTable:
    """#948 — a top-level table as one render drew it.

    ``ordinal`` is its place among the render's top-level tables, ``start``
    the render's line its first row is on, ``height`` the lines it took and
    ``source_end`` the source line after its last row (markdown-it's ``map``).
    The render notes the line each body row starts on as it draws it.
    """

    def __init__(self, ordinal: int, start: int, source_end: int | None, rows: int | None) -> None:
        self.ordinal = ordinal
        self.start = start
        self.height = 0
        self.source_end = source_end
        self._rows = rows
        self._starts = [0]
        self._in_order = True

    def note_row(self, row: int, line: int) -> None:
        """Row *row* (0 the first body row) draws on the render's *line*."""

        if row == len(self._starts) - 1:
            self._starts.append(line - self.start)
        elif row >= len(self._starts):
            self._in_order = False  # a row before the one above it: not a layout to rely on

    def row_starts(self) -> list[int] | None:
        """The line each row starts on, counted from ``start``, the header's first.

        ``None`` when the render did not find every body row, in order; the
        stream then commits this table by the window alone, as before #948.
        """

        found = self._in_order and self._rows is not None and len(self._starts) == self._rows + 1
        return self._starts if found else None


class _Layout:
    """#948 — where one render drew its top-level tables, noted while it runs.

    ``lines`` counts the line ends the render has given out so far; a table
    takes that count as the line it starts on. ``source_lines`` is how many
    lines of the source are complete (end in a line end).
    """

    def __init__(self) -> None:
        self.lines = 0
        self.source_lines = 0
        self.tables: list[_DrawnTable] = []
        self.drawing: _DrawnTable | None = None

    def open_table(self) -> _DrawnTable | None:
        """The table the answer ends with, if it can still change.

        The last top-level table, while nothing but the source's unfinished last
        line follows it: that line can still become one of its rows (a ``-``
        drawn as a list item turns into ``-W99 | …``), and a complete line after
        the table, a blank one included, ends it.
        """

        table = self.tables[-1] if self.tables else None
        if table is None or table.source_end is None:
            return None
        return table if table.source_end >= self.source_lines else None

    def line_of(self, ordinal: int, rows: int, start: int) -> int:
        """The line under the first *rows* rows of the *ordinal*-th table.

        Found by its place among the tables, so text above it that is drawn
        taller or shorter than before does not lose it (a link reference
        defined later). A table whose rows cannot be placed resumes at its top,
        and one that is gone at the line it started on: a row may then be drawn
        again, never left out.
        """

        if ordinal >= len(self.tables):
            return start
        table = self.tables[ordinal]
        starts = table.row_starts()
        if starts is None:
            return table.start
        return table.start + (starts[rows] if rows < len(starts) else table.height)


def _anchor_at(layout: _Layout | None, line: int) -> tuple[int, int, int] | None:
    """``(ordinal, rows above, start)`` when *line* is where a row of the open table starts.

    Its top counts: rows above is 0 there, and the table stays the anchor.
    """

    table = None if layout is None else layout.open_table()
    starts = None if table is None else table.row_starts()
    if table is None or starts is None or line - table.start not in starts:
        return None
    return table.ordinal, starts.index(line - table.start), table.start


def _tag_rows(drawn: Table | Group) -> int | None:
    """Tag each body row of *drawn* with its index under :data:`_ROW_KEY`; the rows tagged.

    A style with nothing but meta draws nothing and moves no cell, so the
    render's bytes are the ones it draws untagged. A :class:`Group` is one
    ``Text`` a row, the header first (:func:`_rows_as_lines`). ``None`` where a
    row has a style of its own, which the tag would have to be merged with.
    """

    if isinstance(drawn, Group):
        rows = drawn.renderables[1:]
        for index, row in enumerate(rows):
            if not isinstance(row, Text):
                return None
            row.stylize(Style(meta={_ROW_KEY: index}))
        return len(rows)
    if any(row.style is not None for row in drawn.rows):
        return None
    drawn.rows = [
        dataclasses.replace(row, style=Style(meta={_ROW_KEY: index}))
        for index, row in enumerate(drawn.rows)
    ]
    return len(drawn.rows)


def _row_of(style: Style) -> int | None:
    """The body row a segment of this *style* belongs to, if a tag says."""

    row = style.meta.get(_ROW_KEY)
    return row if isinstance(row, int) else None


class _MeasuredTableElement(_FoldedTableElement):
    """#948 — :class:`_FoldedTableElement` that notes where a top-level table was drawn."""

    layout: _Layout | None = None
    source_end: int | None = None

    @classmethod
    def create(cls, markdown: Markdown, token: object) -> MarkdownElement:
        element = cls()
        if getattr(token, "level", None) == 0 and isinstance(markdown, _MeasuredMarkdown):
            element.layout = markdown.layout
            where = getattr(token, "map", None)
            element.source_end = where[1] if where else None
        return element

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        layout = self.layout
        for drawn in super().__rich_console__(console, options):
            if layout is None or not isinstance(drawn, Table | Group):
                yield drawn
                continue
            table = _DrawnTable(len(layout.tables), layout.lines, self.source_end, _tag_rows(drawn))
            layout.tables.append(table)
            layout.drawing = table
            yield drawn
            # Resumed once ``drawn``'s segments have all gone out through
            # :meth:`_MeasuredMarkdown.__rich_console__`, which counted them.
            layout.drawing = None
            table.height = layout.lines - table.start


class _MeasuredMarkdown(_AelixMarkdown):
    """#948 — :class:`_AelixMarkdown` that counts the line ends it gives out into *layout*,
    and the line each tagged table row starts on."""

    elements = {**_AelixMarkdown.elements, "table_open": _MeasuredTableElement}

    def __init__(self, markup: str, layout: _Layout) -> None:
        super().__init__(markup)
        self.layout = layout
        layout.source_lines = len(_SOURCE_LINE_ENDS.findall(markup))

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        layout = self.layout
        rows: dict[Style, int | None] = {}  # a row's cells share their styles
        for item in super().__rich_console__(console, options):
            if isinstance(item, Segment):
                table = layout.drawing
                if table is not None and item.style is not None:
                    row = rows[item.style] if item.style in rows else _row_of(item.style)
                    rows[item.style] = row
                    if row is not None:
                        table.note_row(row, layout.lines)
                layout.lines += item.text.count("\n")
            yield item


__all__ = [
    "StreamRenderer",
    "drop_format_controls",
    "lend_tail_room",
    "markdown_lines",
    "plain_lines",
    "space_format_controls",
]
