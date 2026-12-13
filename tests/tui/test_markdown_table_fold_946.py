"""#946 — a markdown table's text is never cut to ``…``.

rich builds a markdown table with columns that wrap at spaces and cut a word
wider than the column, ending it in ``…``. A path, a URL, an identifier or
Korean written with no spaces is one such word, so the rest of the cell was in
the session and nowhere on screen.

Measured through :func:`markdown_lines`, the one function the live tail, the
committed block and the replay all go through. The claim, for a table at the
top level of an answer, at every width from 2 cells up: every character of the
source is in the output, no ``…`` appears that the source did not have, and no
row is wider than the width it was rendered at. Width 1 is left out: a wide
character takes two cells and cannot be drawn there.

What the sweep counts is characters, not their order: it would not see two
cells swapped. ``TERM`` is pinned for every test here, because with
``TERM=dumb`` rich renders every console at 80 columns whatever width it was
asked for (on the commit before this change too).
"""

from __future__ import annotations

import io
import re
from collections import Counter
from importlib.metadata import version

import pytest
from aelix_coding_agent.agents.discovery import ProfileDiscoveryResult
from aelix_coding_agent.agents.profile import AgentProfile
from aelix_coding_agent.tui import commands
from aelix_coding_agent.tui.commands import BuiltinCommand, build_help_renderable
from aelix_coding_agent.tui.stream import StreamRenderer, markdown_lines
from rich.cells import cell_len
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

LONG_TOKENS = """| 항목 | 설명 | 경로 |
|---|---|---|
| 프로필 | 다른에이전트프로필을사용하다가기본으로돌아오는옵션이없는것같습니다수정해주세요 | packages/aelix-coding-agent/src/aelix_coding_agent/agents/service.py |
| 표 | A fairly long sentence that should wrap across several lines in a narrow terminal without losing a word | https://github.com/users/example/projects/1/views/1?filterQuery=status%3ATodo |
| 설정 | short | `max_concurrent_children_per_session_and_other_long_identifier_names` |
"""

TABLES = {
    "long tokens": LONG_TOKENS,
    "twelve numbers": (
        "| a | b | c | d | e | f | g | h | i | j | k | l |\n"
        + "|"
        + "---|" * 12
        + "\n| 1 | 22 | 333 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |\n"
    ),
    "one column": (
        "| only |\n|---|\n"
        "| averyveryveryveryveryveryveryveryveryverylongsinglewordthatdoesnotbreakanywhere |\n"
    ),
    "styled and aligned": (
        "| **Name** | `code` | [link](https://example.com/a/very/long/path/that/keeps/going) |\n"
        "|:--|:-:|--:|\n"
        "| *emph* 한국어문장이길게이어집니다정말로길게 "
        "| `x = some_function_name(argument_one, argument_two)` | right |\n"
    ),
    "empty cells": "| a | b |\n|---|---|\n|  | onlysecond |\n| onlyfirst |  |\n",
    # Every streamed table is this between its delimiter row and its first row.
    "header only": "| HEADER | 머리글 | third |\n|---|---|---|\n",
    "one long cell": "| h |\n|---|\n| " + "A" * 3000 + "Z |\n",
}


@pytest.fixture(autouse=True)
def _a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TERM", "xterm-256color")


def _plain(text: str, width: int) -> str:
    """What *text* shows at *width*, with every escape (links included) parsed away."""

    return Text.from_ansi("".join(markdown_lines(text, width))).plain


def _letters(text: str) -> Counter[str]:
    """The characters that carry content: no space, rule or markdown punctuation."""

    return Counter(re.sub(r"[\s|`*:\-\[\]()─━]", "", text))


def _source_letters(markdown: str) -> Counter[str]:
    return _letters(re.sub(r"\]\(.*?\)", "]", markdown))


@pytest.mark.parametrize("name", sorted(TABLES))
def test_no_width_cuts_a_table(name: str) -> None:
    markdown = TABLES[name]
    wanted = _source_letters(markdown)
    for width in range(2, 161):
        shown = _plain(markdown, width)
        missing = wanted - _letters(shown)
        assert not missing, f"width {width}: lost {dict(missing)}"
        assert "…" not in shown, f"width {width}: a cell was cut"
        widest = max((cell_len(row) for row in shown.splitlines()), default=0)
        assert widest <= width, f"width {width}: a row is {widest} cells"


def test_the_fix_is_measured_against_what_rich_does_alone() -> None:
    """The control: rich's own table cuts the long cells at these widths.

    At least four cuts, not exactly four: rich 14 cuts the four long cells and
    rich 13.7, which the package also allows, cuts more.
    """

    for width in (120, 80, 50, 30):
        buffer = io.StringIO()
        Console(file=buffer, force_terminal=True, width=width, legacy_windows=False).print(
            Markdown(LONG_TOKENS), end=""
        )
        assert Text.from_ansi(buffer.getvalue()).plain.count("…") >= 4
        assert _plain(LONG_TOKENS, width).count("…") == 0


def test_a_long_word_continues_on_the_next_row_of_its_cell() -> None:
    shown = _plain(LONG_TOKENS, 80)
    rows = shown.splitlines()
    first = next(i for i, row in enumerate(rows) if "packages/aelix-coding-agent" in row)
    assert "프로필" in rows[first]
    # The path does not end on its first row, and what follows is under it.
    assert "service.py" not in rows[first]
    column = rows[first].index("packages/")
    assert rows[first + 1][:column].strip() == "" or "프로필" not in rows[first + 1]
    assert rows[first + 1][column:].strip() != ""


def test_a_table_that_fits_is_drawn_as_rich_draws_it() -> None:
    """Nothing changes for a table with room: same rows as ``rich.markdown`` alone."""

    markdown = "| a | b |\n|---|---|\n| one | two |\n"
    buffer = io.StringIO()
    Console(file=buffer, force_terminal=True, width=80, legacy_windows=False).print(
        Markdown(markdown), end=""
    )
    assert "".join(markdown_lines(markdown, 80)) == buffer.getvalue()


_RULES = ("─", "━")  # rich 14 draws the first under a header, rich 13.7 the second


def _is_table(shown: str) -> bool:
    return any(rule in shown for rule in _RULES)


def _boundary(markdown: str) -> int:
    """The narrowest width at which *markdown*'s table is drawn as a table."""

    return next(width for width in range(2, 400) if _is_table(_plain(markdown, width)))


def test_a_table_with_no_room_for_its_columns_is_one_line_to_a_row() -> None:
    shown = _plain(LONG_TOKENS, _boundary(LONG_TOKENS) - 1)
    assert not _is_table(shown)
    flat = "".join(shown.split())
    # The header row, then each body row from its first cell, cells apart by "|".
    assert flat.startswith("항목|설명|경로프로필|다른에이전트")
    assert "service.py표|Afairlylong" in flat and "status%3ATodo설정|short|max_concurrent" in flat
    # No record ("header: value") anywhere: that form lost text while streaming.
    assert "항목:" not in flat and "설명:" not in flat


def test_a_header_only_table_with_no_room_is_its_header_row() -> None:
    """One line, which the rows that arrive later are added under."""

    width = _boundary(TABLES["header only"]) - 1
    shown = _plain(TABLES["header only"], width)
    assert "".join(shown.split()) == "HEADER|머리글|third"
    assert not _is_table(shown)


def test_an_empty_cell_keeps_its_place_in_a_row_written_as_a_line() -> None:
    width = _boundary(TABLES["empty cells"]) - 1
    rows = [
        row.rstrip() for row in _plain(TABLES["empty cells"], width).splitlines() if row.strip()
    ]
    flat = ["".join(row.split()) for row in rows]
    assert "|onlysecond" in "".join(flat) and "onlyfirst|" in "".join(flat)


def test_the_boundary_is_two_cells_a_column() -> None:
    """A wide character takes two cells: one fewer and it has nowhere to go."""

    for columns in (1, 3, 8, 20):
        table = "|" + " h |" * columns + "\n|" + "---|" * columns + "\n|" + " v |" * columns + "\n"
        boundary = _boundary(table)
        assert not _is_table(_plain(table, boundary - 1))
        if version("rich").startswith("14."):
            # rich 14's markdown table spends two cells a column on its edges
            # and gutters, so the table starts at four a column.
            assert boundary == 4 * columns, (columns, boundary)


def test_twelve_narrow_columns_stay_a_table_at_eighty_columns() -> None:
    shown = _plain(TABLES["twelve numbers"], 80)
    assert _is_table(shown)
    assert not any(row.startswith("a: ") for row in shown.splitlines())


_WIDTHS = [8, 11, 12, 15, 16, 17, 20, 24, 30, 40, 80]


@pytest.mark.parametrize("width", _WIDTHS)
def test_table_or_lines_does_not_depend_on_what_the_cells_hold(width: int) -> None:
    """The choice follows the column count and the width, so it cannot flip mid-stream.

    An answer is rendered again at every delta and its stable rows are
    committed: a layout that changed when a long cell arrived left both
    layouts in the scrollback, with rows repeated. Wide characters and a
    line separator inside a cell are here because each is measured another
    way than a plain letter, and neither may move the answer.
    """

    head = "| A | B | C | D |\n|---|---|---|---|\n"
    variants = [
        head,
        head + "| 00 | x | y | z |\n",
        head + "| 99 | " + "longlonglonglong" * 6 + " | y | z |\n",
        head + "| 한글 | 가나다라마바사아자차카타파하가나다라마바사 | 表 | 😀 |\n",
        head + "| a | one\u2028two | y | z |\n",
    ]
    answers = {_is_table(_plain(text, width)) for text in variants}
    assert len(answers) == 1, f"width {width}: the layout changed with the content"


def _stream(markdown: str, width: int, *, chunk: int | None = None) -> str:
    """What the stream renderer commits for *markdown* arriving piece by piece."""

    committed: list[str] = []
    ticks = iter(range(10_000_000))
    renderer = StreamRenderer(
        commit=committed.append,
        set_tail=lambda _tail: None,
        width=width,
        time_fn=lambda: next(ticks),
    )
    pieces = (
        markdown.splitlines(keepends=True)
        if chunk is None
        else [markdown[i : i + chunk] for i in range(0, len(markdown), chunk)]
    )
    text = ""
    for piece in pieces:
        text += piece
        renderer.update(text)
    renderer.update(text, final=True)
    return Text.from_ansi("".join(committed)).plain


def test_a_growing_table_is_committed_in_one_layout() -> None:
    """Through the real stream renderer: rows committed early, a long cell late."""

    text = "| A | B | C | D |\n|---|---|---|---|\n"
    text += "".join(f"| {index:02d} | x | y | z |\n" for index in range(20))
    text += "| 99 | " + "longlonglonglong" * 4 + " | y | z |\n"
    shown = _stream(text, 30)
    assert _is_table(shown) and " | " not in shown
    for index in range(20):
        assert shown.count(f"{index:02d}") == 1, f"row {index:02d} was committed twice or never"


@pytest.mark.parametrize("chunk", [None, 5, 40])
def test_a_table_written_as_lines_streams_into_the_scrollback_whole(chunk: int | None) -> None:
    """The delta verify's case: many columns, no room, values arriving late.

    Written as ``header: value`` records this lost the values of a 20-column
    table's first columns from the screen: the header-only state and each half
    arrived row put lines into the scrollback before the values came. One line
    to a row only ever adds lines below.
    """

    columns = 20
    head = "|" + "".join(f" h{i:02d} |" for i in range(columns)) + "\n|" + "---|" * columns + "\n"
    body = "".join(
        "|" + "".join(f" r{row}c{i:02d} |" for i in range(columns)) + "\n" for row in range(12)
    )
    width = 60
    once = _plain(head + body, width)
    assert not _is_table(once), "this width is meant to leave the columns no room"
    streamed = _stream(head + body, width, chunk=chunk)
    assert streamed == once
    flat = "".join(streamed.split())
    for row in range(12):
        for i in range(columns):
            assert flat.count(f"r{row}c{i:02d}") == 1, f"r{row}c{i:02d}"


def test_a_cell_longer_than_any_measuring_width_is_drawn_whole() -> None:
    """70,000 characters: over the 65,536 cells a table was once measured in."""

    shown = _plain("| h |\n|---|\n| " + "A" * 70_000 + "Z |\n", 30)
    assert shown.count("A") == 70_000 and shown.count("Z") == 1
    assert max(cell_len(row) for row in shown.splitlines()) <= 30


def test_a_very_long_cell_does_not_move_the_choice_between_table_and_lines() -> None:
    """Twenty columns at 40 cells are lines whatever a cell holds.

    A measuring width that capped the table's own width (65,536 once) took a
    70,001-character cell's overflow for the table's edges, found room that
    was not there and drew a table that lost the cell: 70,178 letters in the
    #946 verify. The choice is the same as for the same table with short cells.
    """

    columns = 20
    head = "|" + " h |" * columns + "\n|" + "---|" * columns + "\n"
    short = head + "|" + " v |" * columns + "\n"
    long = head + "| " + "A" * 70_000 + "Z |" + " v |" * (columns - 1) + "\n"
    assert not _is_table(_plain(short, 40))
    shown = _plain(long, 40)
    assert not _is_table(shown)
    assert shown.count("A") == 70_000 and shown.count("Z") == 1


def test_the_header_row_of_a_table_written_as_lines_is_bold() -> None:
    """The one thing that tells the header from a body row there."""

    # Twelve one-letter columns: the widest width that is still lines holds a
    # whole row on one line, so the first line is the header and the last a row.
    names = "abcdefghijkl"
    table = (
        "|" + "".join(f" {name} |" for name in names) + "\n|" + "---|" * 12 + "\n"
        "|" + "".join(f" {name.upper()} |" for name in names) + "\n"
    )
    width = _boundary(table) - 1
    lines = [line for line in markdown_lines(table, width) if Text.from_ansi(line).plain.strip()]
    header, body = Text.from_ansi(lines[0]), Text.from_ansi(lines[-1])
    assert header.plain.split()[::2] == list(names) and body.plain.split()[::2] == list(
        "ABCDEFGHIJKL"
    )

    def bold(text: Text, word: str) -> bool:
        start = text.plain.index(word)
        return any(
            span.start <= start < span.end and getattr(span.style, "bold", False)
            for span in text.spans
        )

    assert bold(header, "a") and bold(header, "l")
    assert not bold(body, "A")


def test_a_table_inside_a_list_or_a_quote_folds_where_it_has_room() -> None:
    """Not the whole-width claim: nesting takes its share of the width first."""

    path = "packages/aelix-coding-agent/src/x.py"
    in_a_list = f"- item\n\n  | k | path |\n  |---|---|\n  | a | {path} |\n"
    in_a_quote = f"> | k | path |\n> |---|---|\n> | a | {path} |\n"
    for nested in (in_a_list, in_a_quote):
        for width in (30, 60):
            shown = _plain(nested, width)
            assert "…" not in shown
            assert not (_letters(path) - _letters(shown)), f"width {width}: lost part of the path"


# === the tables commands commit =============================================
#
# Each of these calls the renderer aelix ships and fails on the commit before
# the change, where the long word ended in ``…``.

_LONG_PATH = (
    "/Users/someone/.aelix/agent/sessions/" + "a-long-session-directory-name-" * 3 + "x.jsonl"
)
_LONG_MODEL = "openrouter/anthropic/claude-sonnet-with-a-rather-long-variant-suffix:thinking"
_LONG_WORD = "Reads/searches/the/codebase/and/returns/findings/as/a/report/like/packages/x.py"


def _render(renderable: object, width: int) -> str:
    buffer = io.StringIO()
    Console(file=buffer, width=width, no_color=True, legacy_windows=False).print(renderable)
    return buffer.getvalue()


def _flat(shown: str) -> str:
    """*shown* with its panel borders and every break taken out.

    Only for a table with ONE folding column: two columns folding side by side
    interleave when the rows are joined, and :func:`_holds` is the check there.
    """

    return "".join(re.sub(r"[│╭╮╰╯─]", " ", shown).split())


def _holds(shown: str, *values: str) -> bool:
    """Whether every character of every one of *values* is somewhere in *shown*."""

    wanted: Counter[str] = Counter()
    for value in values:
        wanted += _letters(value)
    return not (wanted - _letters(shown))


def _profile() -> AgentProfile:
    return AgentProfile(
        name="scout",
        description=_LONG_WORD,
        body="Body.",
        file_path=_LONG_PATH,
        scope="user",
        model=_LONG_MODEL,
        tools=("read", "an_extension_tool_with_a_name_longer_than_its_column_at_sixty"),
    )


def test_help_folds_a_description_that_is_one_long_word() -> None:
    listed = [BuiltinCommand("probe", _LONG_WORD, None)]
    shown = _render(build_help_renderable(listed), 50)
    assert "…" not in shown
    assert _LONG_WORD in _flat(shown)


def test_help_cuts_no_built_in_description_at_eighty_columns() -> None:
    shown = _render(build_help_renderable(list(commands.BUILTIN_COMMANDS)), 80)
    flat = _flat(shown)
    for command in commands.BUILTIN_COMMANDS:
        assert "".join(command.description.split()) in flat, command.name


@pytest.mark.parametrize("width", [60, 80, 100])
def test_agents_list_folds_its_model_tools_and_description(width: int) -> None:
    shown = _render(
        commands._render_agents_table(ProfileDiscoveryResult(profiles=[_profile()])), width
    )
    assert "…" not in shown
    tool = "an_extension_tool_with_a_name_longer_than_its_column_at_sixty"
    assert _holds(shown, "scout", "user", _LONG_MODEL, "read", tool, _LONG_WORD)


@pytest.mark.parametrize("width", [50, 80])
def test_agents_show_folds_the_profiles_file_and_model(width: int) -> None:
    shown = "".join(
        _render(part, width) for part in commands._render_agent_profile(_profile(), None)
    )
    assert "…" not in shown
    flat = _flat(shown)
    assert _LONG_PATH in flat and _LONG_MODEL in flat


async def test_session_folds_the_session_file_at_fifty_columns() -> None:
    class _Meta:
        id = "0123"
        cwd = "/work/" + "nested-directory/" * 6

    class _Session:
        session_file = _LONG_PATH

        async def get_metadata(self) -> object:
            return _Meta()

        async def get_session_name(self) -> None:
            return None

    class _Harness:
        session = _Session()

    committed: list[object] = []
    ctx = commands.CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=_Harness(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(commands.BUILTIN_COMMANDS),
    )
    command = commands.match_command("/session", ctx.commands)
    assert command is not None and command.handler is not None
    await command.handler(ctx, "")
    shown = "".join(_render(item, 50) for item in committed)
    assert "…" not in shown
    assert _LONG_PATH in _flat(shown)


async def test_mcp_list_folds_a_stdio_servers_command() -> None:
    from aelix_coding_agent.tui.mcp_viewer import run_mcp_viewer

    from tests.tui.test_mcp_viewer import _Conn, _Contrib, _Manager

    command = "/opt/tools/" + "a-directory-with-a-long-name/" * 3 + "server-binary"
    manager = _Manager(
        [_Conn("files", "stdio", connected=False, contrib=_Contrib(command=command))]
    )
    committed: list[object] = []
    await run_mcp_viewer(manager=manager, commit=committed.append)
    shown = _render(committed[0], 60)
    assert "…" not in shown
    assert _holds(shown, "files", "stdio", command, "disconnected")
