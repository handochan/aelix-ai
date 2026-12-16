"""#948 — a streamed table row is never cut by the stream's commit boundary.

While an answer streams, the stream renderer commits the lines above its live
tail to the scrollback, and a committed line is never drawn again. A table row
is drawn side by side: its first lines carry the start of every cell. When a
row grew taller than the 12-line window before its later cells arrived, its
top lines were committed without them, and the later cells never reached the
screen (#946's verify r3: a ~900-character unbroken cell at 80 columns). Rows
committed before a wider row arrived kept their old columns.

Now a table the answer ends with is held in the live tail while it fits in
the rows the chrome has for the tail, and past that its complete rows are
committed, never past the line where the 12-line window alone would end the
commit, never its last row. #706 rides along: the window above the input is
cut to the rows it gets, the stream's oldest rows first, so the stream's
newest rows and the widgets there stay on screen.

``TERM`` is pinned: under ``TERM=dumb`` rich renders at 80 columns whatever
width it is given.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import re
from collections.abc import Callable

import pyte
import pytest
from _polling import wait_until  # sibling helpers (pytest prepend import mode)
from _pyte import await_first_paint, repaint_settled
from aelix_coding_agent.tui import stream
from aelix_coding_agent.tui.chrome import AelixChrome, _rows_that_fit
from aelix_coding_agent.tui.stream import StreamRenderer, _Layout, markdown_lines
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.layout.containers import Window
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console
from rich.style import Style
from rich.text import Text


@pytest.fixture(autouse=True)
def _a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")


def _row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |\n"


def _table(head: list[str], body: list[list[str]]) -> str:
    return _row(head) + "|" + "---|" * len(head) + "\n" + "".join(_row(cells) for cells in body)


def _plain(ansi: str) -> str:
    return Text.from_ansi(ansi).plain


def _once(markdown: str, width: int) -> str:
    """The answer drawn in one render: what a replay and ``/resume`` show."""

    return _plain("".join(markdown_lines(markdown, width)))


def _stream(
    markdown: str,
    width: int,
    *,
    chunk: int = 7,
    tail_room: Callable[[], int | None] | None = None,
) -> tuple[list[str], list[str]]:
    """Every commit and every tail the renderer gives out, *chunk* characters a delta."""

    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=width,
        time_fn=lambda: next(ticks),
        tail_room=tail_room,
    )
    text = ""
    for start in range(0, len(markdown), chunk):
        text += markdown[start : start + chunk]
        renderer.update(text)
    renderer.update(text, final=True)
    return commits, tails


# === 1. no partial row is committed ==========================================

TALL_ROW = _table(
    ["id", "data", "kind", "note"],
    [["EARLYCELL", "Q" * 900, "LATERKIND", "LATERNOTE"], ["NEXTROW", "x", "y", "z"]],
)


@pytest.mark.parametrize("width", [80, 120])
@pytest.mark.parametrize("chunk", [7, 40])
@pytest.mark.parametrize("room", [None, 8, 30])
def test_a_row_taller_than_the_tail_keeps_its_later_cells(
    width: int, chunk: int, room: int | None
) -> None:
    """#946 verify r3's shape: a ~900-character cell, then two short cells.

    On 45a7753e, at 80 columns, the row's top lines went to the scrollback
    while the long cell still grew: ``LATERKIND`` and ``LATERNOTE`` were in it
    0 times, and 69 of the long cell's letters were in it twice.
    """

    commits, _tails = _stream(
        TALL_ROW, width, chunk=chunk, tail_room=(lambda: room) if room else None
    )
    shown = _plain("".join(commits))
    flat = "".join(shown.split())
    assert flat.count("Q") == 900
    for word in ("EARLYCELL", "LATERKIND", "LATERNOTE", "NEXTROW"):
        assert flat.count(word) == 1, word
    assert (
        flat.index("EARLYCELL")
        < flat.index("LATERKIND")
        < flat.index("LATERNOTE")
        < flat.index("NEXTROW")
    )
    once = _once(TALL_ROW, width).splitlines()
    body = len(once) - next(i for i, line in enumerate(once) if "EARLYCELL" in line)
    assert shown.splitlines()[-body:] == once[-body:]  # the rows in the final layout
    if room == 30:  # held whole: the header too (a budget of 12 may let it out alone)
        assert shown.splitlines() == once


def test_a_row_taller_than_the_room_stays_live_until_the_rows_under_it_fill_the_room() -> None:
    """The last resort: one row taller than every row the tail may have.

    Nothing of it is committed while it can grow, nor later while the rows
    under it take fewer lines than the room: committed then, it would be
    more than the window alone let out. The chrome shows the tail's last
    rows meanwhile (#706).
    """

    rows = [["first", "W" * 1500]] + [[f"n{n:02d}", "short"] for n in range(20)]
    tall = _table(["a", "b"], rows)
    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=60,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 10,
    )
    cut = tall.index("| n00")
    text = ""
    for end in range(9, len(tall) + 9, 9):
        text = tall[:end]
        renderer.update(text)
        committed = _plain("".join(commits))
        assert committed.count("W") in (0, 1500), "a part of the row reached the scrollback"
        # the lines from the next row's first (the old bottom edge's) to the end
        under = len(markdown_lines(text, 60)) - len(markdown_lines(tall[:cut], 60)) + 1
        if "first" in committed:
            assert under >= 12, under  # the window alone would have let it out by now
        elif end <= cut and text.count("W") > 1200:
            assert len(tails[-1].splitlines()) > 10 and "first" in _plain(tails[-1])
    assert "first" in _plain("".join(commits)), "it goes out once the rows under it fill 12 lines"
    renderer.update(tall, final=True)
    assert _plain("".join(commits)) == _once(tall, 60)


def _three_line_rows(count: int, words: str = "xyz") -> str:
    """*count* rows whose middle cell wraps to a line a word (``r07x``) at 16 columns."""

    body = [[f"r{n:02d}", " ".join(f"r{n:02d}{w}" for w in words), "."] for n in range(count)]
    return _table(["id", "w", "e"], body)


@pytest.mark.parametrize("room", [None, 10, 20])
def test_a_table_taller_than_the_room_is_committed_a_whole_row_at_a_time(
    room: int | None,
) -> None:
    """Every commit ends where a row ends, and every row is committed once.

    On 45a7753e the boundary was the line 12 above the end, wherever a row
    was: a commit ended between ``r03x`` and ``r03z`` of one row.
    """

    markdown = _three_line_rows(30)
    width = 16  # the middle column wraps each of its words onto a line
    shown = _once(markdown, width).splitlines()
    assert [i for i, line in enumerate(shown) if "r00" in line][-3:] == [4, 5, 6]
    committed = ""
    commits, _tails = _stream(markdown, width, chunk=5, tail_room=(lambda: room) if room else None)
    for chunk in commits:
        committed += _plain(chunk)
        for n in range(30):
            first, last = f"r{n:02d}x", f"r{n:02d}z"
            assert (first in committed) == (last in committed), f"row {n} was cut: {chunk!r}"
    for n in range(30):
        assert committed.count(f"r{n:02d}x") == 1, n


def _ids(ansi: str) -> list[str]:
    """The row ids (``r07``) in *ansi*, in order: one a row."""

    return re.findall(r"\br\d\d\b", _plain(ansi))


def _words(ansi: str) -> set[str]:
    """Every row id and cell word (``r07``, ``r07x``): each is on one line only."""

    return set(re.findall(r"\br\d\d[a-z]?\b", _plain(ansi)))


def _overlaps(
    markdown: str, width: int, rooms: Callable[[int], int], *, chunk: int = 5
) -> tuple[list[str], list[int]]:
    """Stream *markdown* with the room ``rooms(update)``; return the ids the
    scrollback got, in order, and each update at which the tail drew a line
    the scrollback already had."""

    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    update = 0
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=width,
        time_fn=lambda: next(ticks),
        tail_room=lambda: rooms(update),
    )
    twice: list[int] = []
    text = ""
    for start in range(0, len(markdown), chunk):
        update += 1
        text += markdown[start : start + chunk]
        renderer.update(text)
        if _words("".join(commits)) & _words(tails[-1]):
            twice.append(update)
    renderer.update(text, final=True)
    return _ids("".join(commits)), twice


ROWS = [f"r{n:02d}" for n in range(30)]


@pytest.mark.parametrize("words", [8, 14], ids=["one-line rows", "two-line rows"])
@pytest.mark.parametrize("room", [12, 20])
def test_rows_laid_out_again_by_a_wider_row_are_committed_once(words: int, room: int) -> None:
    """A commit inside a table is counted in rows, not lines.

    Rows 00-29 are one line (or two) each at 40 columns until the last row's
    long id takes the first column's room, and every row wraps to more lines.
    Counted in lines, the commit after that resumed in the middle of the rows
    already in the scrollback (10 of them twice, measured with
    ``_Layout.line_of`` returning its default); a commit that ended inside a
    two-line row could not be counted in rows at all (Codex r1 reversion 1).
    """

    text = " ".join(["aa", "bb", "cc", "dd", "ee", "ff", "gg", "hh", "ii", "jj"] * 2)[: 3 * words]
    body = [[name, text] for name in ROWS]
    body.append(["LONGIDENTIFIERLONGIDENTIFIERLONG99", text])
    markdown = _table(["id", "text"], body) + "\nAfter the table.\n"
    before = _once(_table(["id", "text"], body[:-1]), 40)
    assert len(before.splitlines()) == 5 + 30 * (1 if words == 8 else 2)
    ids, twice = _overlaps(markdown, 40, lambda _update: room)
    assert ids == ROWS
    assert twice == []


@pytest.mark.parametrize(
    ("words", "rooms"),
    [
        pytest.param("xyz", lambda update: 12, id="the window, then a paragraph"),
        pytest.param("abcdefg", lambda update: 12, id="seven-line rows, then a paragraph"),
        pytest.param("xyz", lambda update: 8 if update < 60 else 40, id="the room grows past"),
        pytest.param("xyz", lambda update: 8 if update < 60 else 20, id="the room grows, under"),
    ],
)
def test_the_tail_never_shows_a_row_the_scrollback_has(
    words: str, rooms: Callable[[int], int]
) -> None:
    """Once a line is committed, no later tail draws it again: not when the room
    grows past the table, nor when it grows and the table is still taller,
    nor when a paragraph closes the table (a closed table no longer changes,
    so the window alone may then end a commit inside one of its rows)."""

    markdown = _three_line_rows(30, words) + "\nA paragraph after the table.\n"
    for chunk in (2, 5):
        ids, twice = _overlaps(markdown, 16, rooms, chunk=chunk)
        assert ids == ROWS
        assert twice == []


def _one_line_rows(count: int) -> str:
    return _table(["id", "v"], [[f"r{n:02d}", "."] for n in range(count)])


def test_a_table_exactly_as_tall_as_the_room_is_held() -> None:
    """Held while its lines, less its blank bottom edge (the chrome cuts that row
    first, V-F7), fit in the room; past that, the commit ends at the last row
    start at or above ``room`` lines from the end: the header (three lines) may
    go out alone, and nothing goes out while the cut would fall inside it
    (V-F1: never more than the window alone let out)."""

    markdown = _one_line_rows(20)
    layout = _Layout()
    markdown_lines(markdown, 40, layout=layout)
    table = layout.open_table()
    assert table is not None and table.row_starts() == [0, *range(3, 23)]
    height = table.height
    for room in range(height - 7, height + 2):
        commits: list[str] = []
        ticks = iter(range(10_000_000))
        renderer = StreamRenderer(
            commit=commits.append,
            set_tail=lambda _tail: None,
            width=40,
            time_fn=lambda ticks=ticks: next(ticks),
            tail_room=lambda room=room: room,
        )
        for end in range(1, len(markdown) + 1):
            renderer.update(markdown[:end])
        over = height - room
        lines = table.start + (0 if over < 3 else over)  # the blank line above it goes out
        assert len("".join(commits).splitlines()) == lines, room
        assert _ids("".join(commits)) == ROWS[: max(0, over - 3)], room


def test_over_the_room_the_fewest_rows_are_committed() -> None:
    """One-line rows: past the room, the tail is exactly the room's rows."""

    markdown = _one_line_rows(40)
    _commits, tails = _stream(markdown, 40, chunk=3, tail_room=lambda: 20)
    heights = {len(tail.splitlines()) for tail in tails[:-1] if "r30" in _plain(tail)}
    assert heights == {20}


def _feed(
    pieces: list[str], width: int, room: int | None
) -> tuple[list[str], list[str], StreamRenderer]:
    """Every commit and tail for *pieces* streamed one update each, then the end."""

    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=width,
        time_fn=lambda: next(ticks),
        tail_room=(lambda: room) if room else None,
    )
    text = ""
    for index, piece in enumerate(pieces):
        text += piece
        renderer.update(text, final=index == len(pieces) - 1)
    return commits, tails, renderer


@pytest.mark.parametrize("room", [None, 9, 12])
def test_no_more_of_a_table_is_committed_than_the_window_alone_lets_out(room: int | None) -> None:
    """Verify r1 V-F1: at a room of 12 or fewer the budget is the 12-line window,
    and 13513a78 committed the header with the first body row there; the wider
    last row then left R00 out of line (column 14 against 64 for R01-R10,
    ``eleven_rows_budget12.py``). Every commit now ends at or above the line
    where the window alone ends it, so this table commits as on 0.1.2."""

    body = [[f"R{k:02d}A", f"name{k}", f"R{k:02d}Z"] for k in range(10)]
    body.append(["R10A", "a much wider name cell that moves the next column right", "R10Z"])
    markdown = "Intro line.\n\n" + _table(["id", "name", "note"], body) + "\nAfter the table.\n"
    commits: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=lambda _tail: None,
        width=80,
        time_fn=lambda: next(ticks),
        tail_room=(lambda: room) if room else None,
    )
    text = ""
    for start in range(0, len(markdown), 5):
        text += markdown[start : start + 5]
        before = len(commits)
        renderer.update(text)
        if len(commits) > before:
            assert renderer._done <= len(markdown_lines(text, 80)) - 12, text
    renderer.update(text, final=True)
    shown = _plain("".join(commits)).splitlines()
    once = _once(markdown, 80).splitlines()
    assert [line for line in once if re.search(r"R\d\dA", line) and line not in shown] == []


def test_a_line_that_is_not_finished_keeps_the_table_open() -> None:
    """Codex r1 C1: a ``-`` after the last row is drawn as a list item until the
    rest of its line, ``W99 | … |``, makes it a row. 13513a78 took the table
    for closed there, the window alone cut inside R04, and the wider row then
    drew R04 again: 101 ``word`` where one render has 85 (0.1.2 the same)."""

    rows = [
        f"| R{n:02d} | {('word ' * (13 if n == 1 else 12)).strip()} | y |\n" for n in range(1, 8)
    ]
    later = "W99 | " + "later " * 5 + " | LongStatusLabel\n"
    pieces = ["| id | log | status |\n| --- | --- | --- |\n", *rows, "-", later]
    commits, _tails, _renderer = _feed(pieces, 40, 38)
    shown = _plain("".join(commits))
    assert re.findall(r"\b(?:R\d\d|W99)\b", shown) == [f"R{n:02d}" for n in range(1, 8)] + ["W99"]
    assert shown.count("word") == _once("".join(pieces), 40).count("word") == 85


def test_rows_committed_stay_counted_when_text_above_the_table_changes_height() -> None:
    """Codex r1 C2: a link reference defined after both tables turns the first
    table's four unresolved ``[a][…]`` into links, and the second table's start
    moves from line 18 to 7. 13513a78 looked its committed rows up by that
    start, fell back to the line count and left R10-R20 out (0.1.2 left R16-R26
    out). The table is now found by its place among the tables."""

    ref = "this-reference-is-deliberately-long-enough-to-wrap-at-forty-columns"
    head = "| id | val |\n| --- | --- |\n"
    first = head + "| A | " + " ".join(f"[a][{ref}]" for _ in range(4)) + " |\n"
    second = head + "".join(f"| R{n:02d} | x |\n" for n in range(1, 27))
    pieces = [first, "\n", *second.splitlines(keepends=True), f"\n[{ref}]: https://example.com/\n"]
    commits, _tails, _renderer = _feed(pieces, 40, 18)
    assert re.findall(r"\bR\d\d\b", _plain("".join(commits))) == [f"R{n:02d}" for n in range(1, 27)]


def test_a_table_that_forms_under_committed_text_commits_as_0_1_2_did() -> None:
    """Codex r1 C3: a 535-dash delimiter turns three committed lines of prose
    into the top of a table. 13513a78 then committed R01 at once in the narrow
    layout (``y`` at column 6 where one render has 14). The window alone
    decides such a table, as on 0.1.2."""

    pieces = [
        "| A | B |\n|" + "-" * 535,
        " | --- |\n| R01 | y |\n| R02 | z |\n| R03 | k |\n",
        "| MuchWiderId | last |\n",
    ]
    commits, tails, _renderer = _feed(pieces, 40, 24)
    assert (commits, tails) == _before_948_pieces(pieces, 40)


def test_a_render_the_layout_cannot_count_commits_as_before() -> None:
    """``splitlines`` breaks a line at U+0085 where the render drew none, so
    the layout's line numbers would be off by one: the stream falls back to
    the window alone."""

    markdown = "A note\x85 with a next-line character.\n\n" + TALL_ROW
    layout = _Layout()
    assert len(markdown_lines(markdown, 80, layout=layout)) != layout.lines
    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=80,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 40,
    )
    pieces = [markdown[i : i + 11] for i in range(0, len(markdown), 11)]
    text = ""
    for index, piece in enumerate(pieces):
        text += piece
        renderer.update(text, final=index == len(pieces) - 1)
    assert (commits, tails) == _before_948(markdown, 80, 11)


def test_rows_written_as_lines_start_where_their_lines_do() -> None:
    """#946's narrow form: one ``Text`` a row, which wraps; each row's first
    line is where its text starts."""

    head = [f"h{n}" for n in range(20)]
    markdown = _table(head, [["word " * 6, *["c"] * 19], ["z"] * 20])
    layout = _Layout()
    lines = [_plain(line) for line in markdown_lines(markdown, 12, layout=layout)]
    table = layout.open_table()
    assert table is not None and table.row_starts() is not None
    first = [
        next(i for i, line in enumerate(lines) if line.startswith(mark)) - table.start
        for mark in ("h0", "word", "z")
    ]
    assert table.row_starts() == first
    assert first[2] - first[1] > 1  # the first body row wraps


def _swap_rows_one_and_two(style: Style, row_of: Callable[[Style], int | None]) -> int | None:
    row = row_of(style)
    return {1: 2, 2: 1}.get(row, row) if row is not None else None


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param(lambda style, row_of: None, id="no row is found"),
        pytest.param(_swap_rows_one_and_two, id="two rows out of order"),
    ],
)
def test_rows_the_measure_cannot_place_commit_as_before(
    monkeypatch: pytest.MonkeyPatch,
    tag: Callable[[Style, Callable[[Style], int | None]], int | None],
) -> None:
    """A measuring render that does not find every row, in order, gives no row
    starts: the table is committed by the window alone, as on 45a7753e."""

    row_of = stream._row_of
    monkeypatch.setattr(stream, "_row_of", lambda style: tag(style, row_of))
    markdown = _one_line_rows(30)
    layout = _Layout()
    markdown_lines(markdown, 40, layout=layout)
    table = layout.open_table()
    assert table is not None and table.row_starts() is None
    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=40,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 40,
    )
    pieces = [markdown[i : i + 11] for i in range(0, len(markdown), 11)]
    text = ""
    for index, piece in enumerate(pieces):
        text += piece
        renderer.update(text, final=index == len(pieces) - 1)
    assert (commits, tails) == _before_948(markdown, 40, 11)


def test_rows_a_later_render_cannot_place_resume_at_the_table_top(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows committed under an anchor, then a render that cannot place the
    table's rows: the commit resumes at the table's top (``_Layout.line_of``),
    so a row may go out twice, and none is left out."""

    markdown = _one_line_rows(40)
    pieces = [markdown[i : i + 11] for i in range(0, len(markdown), 11)]
    commits: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=lambda _t: None,
        width=40,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 12,
    )
    text = ""
    half = len(pieces) // 2
    for piece in pieces[:half]:
        text += piece
        renderer.update(text)
    assert renderer._anchor is not None, "rows committed, counted in rows"
    monkeypatch.setattr(stream, "_row_of", lambda style: None)
    for piece in pieces[half:]:
        text += piece
        renderer.update(text)
    renderer.update(text, final=True)
    ids = re.findall(r"\br\d\d\b", _plain("".join(commits)))
    assert set(ids) == {f"r{n:02d}" for n in range(40)}


def test_a_line_ended_by_a_carriage_return_closes_the_table() -> None:
    """markdown-it ends a line at a lone ``\\r`` as at ``\\n``, and so does the count
    of the source's complete lines that tells an open table from a closed one."""

    closed, still_open = _Layout(), _Layout()
    markdown_lines("| a | b |\r|---|---|\r| 1 | 2 |\r\r", 40, layout=closed)
    markdown_lines("| a | b |\r|---|---|\r| 1 | 2 |\r", 40, layout=still_open)
    assert len(closed.tables) == 1 and closed.open_table() is None
    assert still_open.open_table() is not None


@pytest.mark.parametrize("where", ["quote", "list"])
def test_a_table_in_a_quote_or_a_list_is_committed_as_before(where: str) -> None:
    """Only a top-level table is held (a README limit): one in a quote or a list
    item is committed by the window alone, as on 45a7753e, whatever the room.
    Fed a line at a time: a cut inside a quoted table's line trips the parser's
    own IndexError, which #948 does not touch."""

    rows = _one_line_rows(20).splitlines()
    marks = ["> "] * len(rows) if where == "quote" else ["- ", *["  "] * (len(rows) - 1)]
    markdown = "Intro.\n\n" + "".join(m + row + "\n" for m, row in zip(marks, rows, strict=True))
    pieces = markdown.splitlines(keepends=True)
    commits, tails, _renderer = _feed(pieces, 40, 40)
    assert (commits, tails) == _before_948_pieces(pieces, 40)


def test_a_segment_of_several_lines_above_a_table_counts_each_line() -> None:
    """A header line with no delimiter row under it is a paragraph, which rich
    gives out as one segment with a line end per line; the table under it starts
    after every one of them, and its rows are committed once each."""

    paragraph = "| " + " | ".join(f"header{n}" for n in range(12)) + " |\n|\n\n"
    markdown = paragraph + _one_line_rows(30)
    layout = _Layout()
    lines = markdown_lines(markdown, 40, layout=layout)
    (table,) = layout.tables
    starts = table.row_starts()
    assert layout.lines == len(lines) and starts is not None
    assert "r00" in _plain(lines[table.start + starts[1]])
    commits, _tails = _stream(markdown, 40, tail_room=lambda: 17)
    ids = re.findall(r"\br\d\d\b", _plain("".join(commits)))
    assert ids == [f"r{n:02d}" for n in range(30)]


# === 2. a table that fits is committed whole =================================


def test_a_table_that_fits_reaches_the_scrollback_in_one_layout() -> None:
    """A later, wider row lays every column out again; nothing went out before it.

    On 45a7753e the first rows were committed in the narrow layout while the
    table grew past 12 lines, and the scrollback held two layouts.
    """

    body = [[f"{n:02d}", "short", "x"] for n in range(14)]
    body.append(["99", "a much wider cell that moves the next column to the right", "x"])
    markdown = "Intro paragraph.\n\n" + _table(["id", "text", "end"], body)
    width = 100
    commits, tails = _stream(markdown, width, tail_room=lambda: 30)
    assert all("00" not in _plain(chunk) for chunk in commits[:-1] if chunk)
    assert _plain("".join(commits)) == _once(markdown, width)
    assert max(len(tail.splitlines()) for tail in tails) <= 30


def test_a_held_table_is_let_go_by_the_line_after_it() -> None:
    """Held while the answer ends in its rows; the blank line after it ends it,
    its layout is final then, and the window alone decides (Codex r1 C4: it was
    held through a link reference definition until visible text came)."""

    table = _table(["id", "val"], [[f"R{n:02d}", "x"] for n in range(1, 16)])
    commits: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=lambda _tail: None,
        width=40,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 24,
    )
    renderer.update(table)
    assert len(markdown_lines(table, 40)) == 20  # a blank line, then 19 of the table's
    assert not _plain("".join(commits)).strip(), "a table that ends the answer and fits is held"
    renderer.update(table + "\n")
    assert _ids("".join(commits)) == [], "the header goes out alone"
    assert re.findall(r"\bR0[1-4]\b", _plain("".join(commits))) == ["R01", "R02", "R03", "R04"]
    renderer.update(table + "\n[ref]: https://example.com/\n")
    markdown = table + "\n[ref]: https://example.com/\n\nThen.\n"
    renderer.update(markdown, final=True)
    assert _plain("".join(commits)) == _once(markdown, 40)


# === 3. the room comes from the running chrome ===============================


def test_the_running_chrome_lends_its_room_and_takes_it_back() -> None:
    chrome_room = 33
    renderer_room: list[int] = []

    with stream.lend_tail_room(lambda: chrome_room):
        renderer = StreamRenderer(commit=lambda _c: None, set_tail=lambda _t: None)
        renderer_room.append(renderer._budget())
    after = StreamRenderer(commit=lambda _c: None, set_tail=lambda _t: None)
    assert renderer_room == [33]
    assert after._budget() == 12  # no chrome: the window alone, as before
    assert stream._TAIL_ROOMS == []


def test_the_room_lent_last_is_the_one_read() -> None:
    def budget() -> int:
        return StreamRenderer(commit=lambda _c: None, set_tail=lambda _t: None)._budget()

    with stream.lend_tail_room(lambda: 20):
        with stream.lend_tail_room(lambda: 40):
            assert budget() == 40
        assert budget() == 20
    assert stream._TAIL_ROOMS == []


def test_a_room_under_the_window_holds_no_less_than_the_window() -> None:
    renderer = StreamRenderer(commit=lambda _c: None, set_tail=lambda _t: None, tail_room=lambda: 3)
    assert renderer._budget() == 12


# === 4. nothing else changes =================================================


def _before_948(markdown: str, width: int, chunk: int) -> tuple[list[str], list[str]]:
    """The commit rule as it was on 45a7753e: everything above the last 12 lines."""

    return _before_948_pieces(
        [markdown[i : i + chunk] for i in range(0, len(markdown), chunk)], width
    )


def _before_948_pieces(pieces: list[str], width: int) -> tuple[list[str], list[str]]:
    commits: list[str] = []
    tails: list[str] = []
    printed = 0
    text = ""
    for index, piece in enumerate(pieces):
        text += piece
        final = index == len(pieces) - 1
        lines = markdown_lines(text, width)
        stable = len(lines) if final else max(0, len(lines) - 12)
        if lines[printed:stable]:
            commits.append("".join(lines[printed:stable]))
            printed = stable
        tails.append("" if final else "".join(lines[stable:]))
    return commits, tails


NOT_TABLES = {
    "prose": "".join(
        f"Paragraph {n} of the answer, long enough to wrap once.\n\n" for n in range(30)
    ),
    "code": "Before.\n\n```python\n"
    + "".join(f"x_{n} = {n}\n" for n in range(40))
    + "```\n\nAfter.\n",
    "lists": "".join(f"- item {n}\n  - nested {n}\n" for n in range(20)) + "\n1. one\n2. two\n",
    "headings and quotes": "".join(
        f"## Heading {n}\n\n> quoted {n}\n> more\n\n" for n in range(12)
    ),
    "a table inside the window": "Text.\n\n"
    + _table(["a", "b"], [["1", "2"], ["3", "4"]])
    + "\nEnd.\n",
    "a pipe in prose": "".join(f"a | b | c line {n}\n" for n in range(30)),
    "a tall table in a list item": "- item\n\n"
    + "".join(f"  {line}\n" for line in _one_line_rows(30).splitlines()),
}


@pytest.mark.parametrize("name", sorted(NOT_TABLES))
@pytest.mark.parametrize("width", [40, 80])
def test_a_stream_without_a_tall_table_commits_and_tails_as_before(name: str, width: int) -> None:
    markdown = NOT_TABLES[name]
    commits: list[str] = []
    tails: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=commits.append,
        set_tail=tails.append,
        width=width,
        time_fn=lambda: next(ticks),
        tail_room=lambda: 40,
    )
    chunk = 11
    text = ""
    pieces = [markdown[i : i + chunk] for i in range(0, len(markdown), chunk)]
    for index, piece in enumerate(pieces):
        text += piece
        renderer.update(text, final=index == len(pieces) - 1)
    assert (commits, tails) == _before_948(markdown, width, chunk)


DOCUMENTS = [
    TALL_ROW,
    _three_line_rows(6),
    "Intro.\n\n"
    + _table([f"h{i}" for i in range(20)], [[f"c{i}" for i in range(20)]])
    + "\nOut.\n",
    "> " + _table(["q", "r"], [["1", "2"]]).replace("\n", "\n> ") + "\n",
    "- item\n\n  " + _table(["l", "m"], [["1", "2"]]).replace("\n", "\n  ") + "\n",
    *NOT_TABLES.values(),
]


@pytest.mark.parametrize("width", [12, 40, 80, 120])
def test_measuring_a_render_draws_the_same_bytes(width: int) -> None:
    for document in DOCUMENTS:
        layout = _Layout()
        assert markdown_lines(document, width, layout=layout) == markdown_lines(document, width)


def test_the_layout_finds_the_table_the_answer_ends_with() -> None:
    markdown = "Intro paragraph.\n\n" + _table(["a", "b"], [["1", "x y z"], ["2", "w"]])
    layout = _Layout()
    lines = markdown_lines(markdown, 40, layout=layout)
    table = layout.open_table()
    assert table is not None and layout.lines == len(lines)
    assert _plain(lines[table.start + 1]).split() == ["a", "b"]
    starts = table.row_starts()
    assert starts is not None
    assert [_plain(lines[table.start + s]).split()[0] for s in starts[1:]] == ["1", "2"]
    closed = _Layout()
    markdown_lines(markdown + "\nAfter.\n", 40, layout=closed)
    assert closed.open_table() is None and len(closed.tables) == 1


# === 5. #706: the stream window shows its newest rows ========================


def _paragraphs(count: int) -> list[str]:
    rows: list[str] = []
    for n in range(1, count + 1):
        rows += [f"Line {n:02d} of the streamed answer.", ""]
    return rows


async def _frame(
    cols: int,
    rows: int,
    stream_rows: list[str],
    pending: list[str],
    *,
    spacer: bool = False,
    hint_row: int | None = None,
    widgets: tuple[tuple[str, list[str]], ...] = (),
) -> tuple[list[str], AelixChrome]:
    """The real chrome painted into a pyte screen while a turn runs.

    *widgets* are set in their order around the stream (``"__stream__"`` among
    them places it; otherwise it goes last), as the shell and extensions set them.
    """

    seen: list[AelixChrome] = []

    def build(chrome: AelixChrome) -> None:
        seen.append(chrome)
        order = dict(widgets)
        order.setdefault("__stream__", stream_rows)
        for key, lines in order.items():
            chrome.set_widget(key, stream_rows if key == "__stream__" else lines)
        chrome.set_working_visible(True)
        if pending:
            chrome.set_pending_rows(pending, spacer=spacer, hint_row=hint_row)

    grid = await _paint(rows=rows, cols=cols, build_state=build)
    return [row.rstrip() for row in grid], seen[0]


async def _paint(*, rows: int, cols: int, build_state: Callable[[AelixChrome], None]) -> list[str]:
    """``_pyte.render_chrome_to_screen`` with the cursor answered at the screen's
    first row, where the frame is drawn (the shared helper answers row 10, which
    a screen of nine rows does not have), and the screen read before the chrome
    exits: the exit's last line end scrolls a frame as tall as the screen up a
    row, and its first row out of the grid."""

    capture = io.StringIO()
    output = Vt100_Output(
        capture, get_size=lambda: Size(rows=rows, columns=cols), term="xterm-256color"
    )
    output.enable_cpr = True
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=output):
        chrome = AelixChrome(
            console=Console(file=io.StringIO(), force_terminal=True, width=cols),
            pt_input=pipe,
            pt_output=output,
            time_fn=lambda: 0.0,
        )
        build_state(chrome)
        task = asyncio.create_task(chrome.run())
        try:
            await await_first_paint(chrome)
            pipe.send_text("\x1b[1;1R")
            renderer = chrome.app.renderer
            await wait_until(lambda: renderer.height_is_known, what="the CPR answer")
            await repaint_settled(chrome, why="the CPR answer ungated the chrome rows")
            painted = capture.getvalue()
        finally:
            chrome.exit()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, timeout=3)
    screen = pyte.Screen(cols, rows)
    pyte.Stream(screen).feed(painted)
    return list(screen.display)


def _window_height(chrome: AelixChrome) -> int:
    window = chrome._stream_slot.content
    assert isinstance(window, Window) and window.render_info is not None
    return window.render_info.window_height


def _window_rows(chrome: AelixChrome) -> list[str]:
    """The rows the window above the input put on the screen in the last frame,
    as its own ``render_info`` has them."""

    window = chrome._stream_slot.content
    assert isinstance(window, Window) and window.render_info is not None
    info = window.render_info
    return [
        "".join(text for _style, text, *_ in info.ui_content.get_line(line)).rstrip()
        for line in info.displayed_lines
    ]


def _pumped(tail: str) -> list[str]:
    """The tail as the output pump hands it to ``set_widget``: split at its line
    ends, so a tail that ends in one gives a last, empty row."""

    return tail.split("\n")


@pytest.mark.parametrize(("cols", "rows"), [(80, 20), (80, 24), (50, 24)])
@pytest.mark.parametrize("queued", [0, 3, 5])
async def test_a_short_terminal_shows_the_newest_streamed_rows(
    cols: int, rows: int, queued: int
) -> None:
    """#706's table: 12 paragraphs over 0, 3 or 5 steering lines.

    On 45a7753e the window was drawn from its top: at 80x20 under five
    steering lines the screen held paragraphs 06-08, and 09-12 were nowhere.
    """

    steering = [f"Steering: STEER_{n} queued line" for n in range(queued)]
    grid, _chrome = await _frame(cols, rows, _paragraphs(12), steering)
    assert any(row.startswith("Line 12 of") for row in grid), grid
    if steering:
        newest = max(i for i, row in enumerate(grid) if row.startswith("Line 12 of"))
        assert newest < grid.index(steering[0])


@pytest.mark.parametrize(("cols", "rows"), [(80, 24), (80, 16), (80, 9), (120, 40)])
@pytest.mark.parametrize("pumped", [False, True], ids=["rows", "pumped"])
async def test_the_room_is_the_rows_the_stream_window_gets(
    cols: int, rows: int, pumped: bool
) -> None:
    """``stream_room`` is what the frame's layout gives the stream's window, and
    a tail taller than that shows exactly its newest rows: on screen, read
    from the pyte grid, the rows the window holds are the last ``room``.

    The pumped tail ends in a line end, which the pump splits into a last,
    empty row (Codex r1: at 80x24 an exact-fit table lost its first line, at
    80x9 a one-row window showed that empty row and not the answer).
    """

    _grid, chrome = await _frame(cols, rows, ["only row"], ["Steering: one"])
    room = chrome.stream_room()
    assert room is not None and room > 0
    for count in sorted({1, room - 1, room, room + 1, room + 10} - {0}):
        text = [f"S{n:03d}" for n in range(1, count + 1)]
        tail = _pumped("\n".join(text) + "\n") if pumped else text
        grid, chrome = await _frame(cols, rows, tail, ["Steering: one"])
        assert chrome.stream_room() == room
        assert _window_rows(chrome) == (tail if len(tail) <= room else text[-room:]), count
        assert [row for row in grid if re.fullmatch(r"S\d{3}", row)] == text[-room:], count


@pytest.mark.parametrize("count", [3, 30])
async def test_the_room_counts_the_spacer_and_the_hint_as_left_out(count: int) -> None:
    """The steering lines as the shell sets them: with a spacer above and a hint
    under them, each drawn only when a row is spare (#668). A row the stream
    needs is not spare, so the room leaves them out (Codex r1: at 80x24 with
    one steering line the room was 13 with them, and a 14-row table that fits
    once the hint drops had its first rows committed)."""

    pending = ["Steering: one", "↳ Alt+Up to edit all queued messages"]
    _grid, bare = await _frame(80, 24, ["only row"], pending[:1])
    tail = [f"S{n:03d}" for n in range(1, count + 1)]
    grid, chrome = await _frame(80, 24, tail, pending, spacer=True, hint_row=1)
    room = chrome.stream_room()
    assert room is not None and room == bare.stream_room()
    assert _window_rows(chrome) == tail[-room:]
    assert f"S{count:03d}" in grid
    if count >= room:
        assert not any(row.startswith("↳") for row in grid), "the hint gave its row"


async def test_a_frame_that_hides_the_window_keeps_the_room_it_lent() -> None:
    """Verify r2 F1: a frame the CPR hold blanks hides the window above the
    input, and noting that frame set the room to 0, so an update before the
    next pass budgeted 12 lines, not the terminal's room (at width 118 one such
    update sent an 11-row table's header out in the narrow layout). A hidden
    window lends nothing new: the room stays what the last shown frame lent."""

    from prompt_toolkit.filters import Never

    tail = [f"S{n:03d}" for n in range(1, 41)]
    _grid, chrome = await _frame(80, 24, tail, ["Steering: one"])
    room = chrome.stream_room()
    assert room is not None and room > 1
    chrome._stream_slot.filter = Never()
    chrome._settle_pending_room(80, 24)
    assert chrome._above_room == 0
    assert chrome.stream_room() == room


async def test_the_room_is_the_rows_the_pending_area_leaves() -> None:
    """Codex r1: at 80x16 under eight pending lines the room was reported as 0
    (all eight subtracted) while prompt-toolkit shares the rows out a row at a
    time and gave the stream's window 4. The room is that share."""

    pending = [f"! line {n}" for n in range(8)]
    tail = [f"S{n:03d}" for n in range(1, 41)]
    grid, chrome = await _frame(80, 16, tail, pending)
    room = chrome.stream_room()
    assert room is not None and room == _window_height(chrome) == 4
    assert _window_rows(chrome) == tail[-room:]
    assert "S040" in grid


async def test_the_running_chrome_lends_its_own_room(monkeypatch: pytest.MonkeyPatch) -> None:
    # A pipe and a dummy output: a bare chrome asks prompt_toolkit for the real
    # terminal, which a Windows runner without a console refuses
    # (NoConsoleScreenBufferError, CI on PR #953).
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        lent: list[list[Callable[[], int | None]]] = []

        async def run_async() -> None:
            lent.append(list(stream._TAIL_ROOMS))

        monkeypatch.setattr(chrome.app, "run_async", run_async)
        await chrome.run()
    assert lent == [[chrome.stream_room]]
    assert stream._TAIL_ROOMS == []


@pytest.mark.parametrize("panel_first", [True, False])
@pytest.mark.parametrize(("rows", "queued"), [(16, 0), (24, 5), (40, 0)])
async def test_a_widget_above_the_input_keeps_its_rows_over_the_streams_oldest(
    panel_first: bool, rows: int, queued: int
) -> None:
    """Verify r1 V-F6: the running-agents panel (six rows) lost rows at 80x24
    under five queued lines, which 0.1.2 kept whole. The window above the input
    holds the widgets and the stream in the order they were set; where it is
    short, the stream's oldest rows go first, so the panel keeps its six rows
    and the stream its newest, ``S20`` included, and the room leaves the
    panel's rows out."""

    panel = [f"PANEL{n}" for n in range(1, 7)]
    tail = [f"S{n:02d}" for n in range(1, 21)]
    order = (("panel", panel), ("__stream__", tail))
    steering = [f"Steering: STEER_{n} queued line" for n in range(queued)]
    grid, chrome = await _frame(
        80, rows, tail, steering, widgets=order if panel_first else order[::-1]
    )
    room = chrome.stream_room()
    assert room is not None
    newest = tail[-min(room, len(tail)) :]
    assert _window_rows(chrome) == ([*panel, *newest] if panel_first else [*newest, *panel])
    if rows < 40:
        assert room == _window_height(chrome) - len(panel) < len(tail)
    shown = [row for row in grid if re.fullmatch(r"S\d\d|PANEL\d+", row)]
    assert shown == ([*panel, *newest] if panel_first else [*newest, *panel])


@pytest.mark.parametrize("panel_first", [True, False])
async def test_a_window_too_short_for_a_widget_keeps_the_newest_answer_row(
    panel_first: bool,
) -> None:
    """Codex r1: ten widget rows set after the stream filled the window at
    80x16 and no answer row was left. The newest answer row stays, and the
    widget keeps its top rows, as 0.1.2 cut it from the bottom."""

    panel = [f"PANEL{n:02d}" for n in range(1, 11)]
    tail = [f"S{n:02d}" for n in range(1, 21)]
    order = (("panel", panel), ("__stream__", tail))
    grid, chrome = await _frame(80, 16, tail, [], widgets=order if panel_first else order[::-1])
    height = _window_height(chrome)
    assert height < len(panel) + 1
    kept = panel[: height - 1]
    assert _window_rows(chrome) == ([*kept, "S20"] if panel_first else ["S20", *kept])
    assert chrome.stream_room() == 1
    shown = [row for row in grid if re.fullmatch(r"S\d\d|PANEL\d+", row)]
    assert shown == ([*kept, "S20"] if panel_first else ["S20", *kept])


async def test_a_widget_line_with_line_ends_counts_the_rows_it_draws() -> None:
    """Codex r1 C8: ``set_widget`` with ``["P1\\nP2\\nP3"]`` draws three rows,
    and the room was charged one."""

    tail = [f"S{n:02d}" for n in range(1, 41)]
    _grid, one = await _frame(80, 24, tail, [], widgets=(("panel", ["P1"]),))
    grid, three = await _frame(80, 24, tail, [], widgets=(("panel", ["P1\nP2\nP3"]),))
    room_one, room_three = one.stream_room(), three.stream_room()
    assert room_one is not None and room_three is not None and room_three == room_one - 2
    assert _window_rows(three) == ["P1", "P2", "P3", *tail[-room_three:]]
    assert "S40" in grid


def test_the_rows_that_fit_go_in_their_order() -> None:
    """The cut, row by row: the stream's trailing blank rows, its oldest rows
    down to its newest, the widgets' rows from the bottom, the newest answer
    row last."""

    rows = ["W1", "W2", "s1", "s2", "s3", "", "", "A1"]
    stream_rows = range(2, 7)
    expect = {
        8: rows,
        7: ["W1", "W2", "s1", "s2", "s3", "", "A1"],
        6: ["W1", "W2", "s1", "s2", "s3", "A1"],
        5: ["W1", "W2", "s2", "s3", "A1"],
        4: ["W1", "W2", "s3", "A1"],
        3: ["W1", "W2", "s3"],
        2: ["W1", "s3"],
        1: ["s3"],
        0: [],
    }
    for room, kept in expect.items():
        assert _rows_that_fit(rows, stream_rows, room) == kept, room
    assert _rows_that_fit(["W1", "W2", "W3"], range(0), 2) == ["W1", "W2"]


def test_the_widgets_above_keep_their_text_for_every_reader() -> None:
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
    chrome.set_widget("__stream__", ["one", "two"])
    above = chrome._render_widgets_above()
    assert above.value == "one\ntwo" and "two" in str(above)
    fragments = above.__pt_formatted_text__()
    assert "".join(text for _style, text, *_ in fragments) == "one\ntwo"


# === 6. #948 and #706 together: a table held in the room it is lent ==========


async def test_a_table_that_fits_the_room_exactly_is_on_screen_whole() -> None:
    """Codex r1: at 80x24 a 23-column table whose rows fold to two lines each
    measured 16 lines and fit the room of 16, so it was held; the pump's last,
    empty row made the window scroll one row and ``FIRSTHDR`` left the screen."""

    _grid, sizing = await _frame(80, 24, ["only row"], [])
    room = sizing.stream_room()
    assert room is not None
    head = ["FIRSTHDR", *(f"h{n:02d}" for n in range(1, 23))]
    rows: list[list[str]] = []
    markdown = ""
    for count in range(1, 30):
        rows = [[f"R{n:02d}", *["c"] * 22] for n in range(1, count + 1)]
        markdown = _table(head, rows)
        if len(markdown_lines(markdown, 80)) - 1 > room:  # its blank bottom edge left out
            rows = rows[:-1]
            markdown = _table(head, rows)
            break
    commits, tails = _stream(markdown, 80, chunk=11, tail_room=lambda: room)
    assert not _plain("".join(commits[:-1])).strip(), "held whole"
    grid, chrome = await _frame(80, 24, _pumped(tails[-2]), [])
    assert any("FIRSTHDR" in row for row in grid), grid
    assert any(row.lstrip().startswith(f"R{len(rows):02d}") for row in grid), grid
