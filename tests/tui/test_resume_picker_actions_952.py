"""#952 — ``/resume`` archives (^X) and removes (^D) the highlighted session (ADR-0329).

Each key asks on the picker's help line; Enter does it, Esc or Ctrl+C keeps the
row, and nothing else is taken until then. A done action takes the row out in
place, the cursor on the row that followed; the last row's closes the picker.
The session this TUI has open is not in the list, and one another aelix has open
is refused. The ``/resume`` tests drive the real ``run_tui`` and the real
picker against the real repository; ``picker_actions`` is imported inside the
unit tests, so on a tree without it those tests fail on their assertions.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from _polling import wait_until  # sibling helper (pytest prepend import mode)
from aelix_agent_core.session.jsonl_repo import JsonlSessionRepo
from aelix_agent_core.session.session_lock import SessionWriterLock
from aelix_coding_agent.tui.chrome import AelixChrome
from aelix_coding_agent.tui.context import AelixTUIContext
from aelix_coding_agent.tui.footer_data import AelixFooterData
from aelix_coding_agent.tui.shell import run_tui
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input.base import PipeInput
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.utils import get_cwidth
from rich.console import Console

from tests.tui.test_resume_pickers_skip_empty_754 import _folder
from tests.tui.test_run_tui_smoke import (
    FakeHarness,
    _quit_within,
    _ResumeRuntime,
    _ResumeSession,
    _spy_commits,
    _wait,
)

_CTRL_X, _CTRL_D, _CTRL_C, _ENTER, _ESC, _DOWN = "\x18", "\x04", "\x03", "\r", "\x1b", "\x1b[B"
_HINT = "↑/↓ move · type to filter · Enter select · Esc cancel"
_ESC_SETTLES = 1.3


@asynccontextmanager
async def _ctx() -> AsyncGenerator[tuple[AelixTUIContext, AelixChrome, PipeInput]]:
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        console = Console(file=io.StringIO(), force_terminal=True, width=100)
        chrome = AelixChrome(console=console)
        ctx = AelixTUIContext(chrome, AelixFooterData(cwd="."))
        task = asyncio.create_task(chrome.run())
        try:
            yield ctx, chrome, pipe
        finally:
            chrome.exit()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, timeout=3)


def _actions(
    labels: list[str], ran: list[int], *, refuse: str | None = None, words: list[str] | None = None
) -> Any:
    from aelix_coding_agent.tui import picker_actions as pa

    def runner(word: str) -> Callable[[int], str]:
        def run(index: int) -> str:
            if refuse is not None:
                raise pa.RowActionRefused(refuse)
            ran.append(index)
            if words is not None:
                words.append(word)
            return f"did {labels[index]}"

        return run

    return pa.RowActions(
        labels,
        (
            pa.RowAction("c-x", "^X", "archive", "Archive it?", runner("archive")),
            pa.RowAction("c-d", "^D", "remove", "Remove it?", runner("remove")),
        ),
    )


async def _pick(keys: list[str], labels: list[str], actions: Any) -> str | None:
    async with _ctx() as (ctx, chrome, pipe):
        fut = asyncio.ensure_future(ctx.select("Pick", labels, own=True, actions=actions))
        await wait_until(chrome.is_modal_open, what="the picker to open")
        for key in keys:
            pipe.send_text(key)
            # A lone Esc is held for the emacs Meta bindings it may start, for
            # the Application's timeoutlen (1 s; measured 1.06 s to close a
            # picker with or without actions), and then it is a key.
            await asyncio.sleep(_ESC_SETTLES if key == _ESC else 0.12)
        return await asyncio.wait_for(fut, timeout=5)


# === the picker ===============================================================


async def test_a_key_asks_and_enter_takes_the_row_out_in_place() -> None:
    labels, ran = ["alpha", "bravo", "charlie"], []
    actions = _actions(labels, ran)
    chosen = await _pick([_CTRL_X, _ENTER, _ENTER], labels, actions)
    assert ran == [0]
    assert labels == ["bravo", "charlie"]
    assert chosen == "bravo"  # the cursor is on the row that followed
    assert actions.done == [("alpha", "did alpha")]


async def test_the_cursor_stays_put_after_a_middle_and_a_last_row_go() -> None:
    labels, ran = ["alpha", "bravo", "charlie", "delta"], []
    chosen = await _pick(
        [_DOWN, _CTRL_D, _ENTER, _DOWN, _CTRL_D, _ENTER, _ENTER], labels, _actions(labels, ran)
    )
    assert ran == [1, 2]  # bravo, then (the cursor on charlie, one down) delta
    assert labels == ["alpha", "charlie"]
    assert chosen == "charlie"  # delta went from the bottom: the row above it


@pytest.mark.parametrize("keep", [_ESC, _CTRL_C])
async def test_esc_or_ctrl_c_keeps_the_row_and_the_picker(keep: str) -> None:
    labels, ran = ["alpha", "bravo"], []
    chosen = await _pick([_CTRL_X, keep, _ENTER], labels, _actions(labels, ran))
    assert ran == [] and labels == ["alpha", "bravo"]
    assert chosen == "alpha"


async def test_other_keys_are_ignored_while_it_asks() -> None:
    labels, ran = ["alpha", "bravo"], []
    chosen = await _pick(
        [_CTRL_X, "b", _DOWN, " ", _CTRL_D, _ESC, _ENTER], labels, _actions(labels, ran)
    )
    assert ran == []
    assert chosen == "alpha"  # no filter typed, no cursor moved, nothing chosen by Space


async def test_another_action_key_does_not_change_the_question() -> None:
    labels, ran, words = ["alpha", "bravo"], [], []
    chosen = await _pick([_CTRL_X, _CTRL_D, _ENTER, _ENTER], labels, _actions(labels, ran, words=words))
    assert (ran, words) == ([0], ["archive"])  # the question asked is the one answered
    assert chosen == "bravo"


async def test_ctrl_j_answers_the_question_and_does_not_choose_the_row() -> None:
    """The picker takes Ctrl+J as Enter; while it asks, Ctrl+J is the answer."""

    labels, ran = ["alpha", "bravo"], []
    chosen = await _pick([_CTRL_X, "\n", _ENTER], labels, _actions(labels, ran))
    assert ran == [0] and labels == ["bravo"]
    assert chosen == "bravo"


async def test_an_action_key_with_no_row_under_the_cursor_asks_nothing() -> None:
    labels, ran = ["alpha", "bravo"], []
    actions = _actions(labels, ran)
    async with _ctx() as (ctx, chrome, pipe):
        fut = asyncio.ensure_future(ctx.select("Pick", labels, own=True, actions=actions))
        await wait_until(chrome.is_modal_open, what="the picker to open")
        pipe.send_text("zzz")  # a filter no row matches
        await asyncio.sleep(0.15)
        pipe.send_text(_CTRL_X)
        await asyncio.sleep(0.3)
        assert actions.pending is None
        assert "Archive it?" not in _modal_text(chrome)
        assert ran == [] and not fut.done()
        for _ in range(3):
            pipe.send_text("\x7f")  # Backspace: the filter is empty again
        await asyncio.sleep(0.15)
        pipe.send_text(_ESC)
        assert await asyncio.wait_for(fut, timeout=5) is None


async def test_a_refusal_is_drawn_on_the_status_line() -> None:
    labels, ran = ["alpha", "bravo"], []
    actions = _actions(labels, ran, refuse="Not archived: it is open elsewhere")
    async with _ctx() as (ctx, chrome, pipe):
        fut = asyncio.ensure_future(ctx.select("Pick", labels, own=True, actions=actions))
        await wait_until(chrome.is_modal_open, what="the picker to open")
        pipe.send_text(_CTRL_X)
        await wait_until(lambda: "Archive it?" in _modal_text(chrome), what="the question")
        pipe.send_text(_ENTER)
        await wait_until(
            lambda: "Not archived: it is open elsewhere" in _modal_text(chrome), what="the refusal"
        )
        assert labels == ["alpha", "bravo"] and not fut.done()
        pipe.send_text(_ESC)
        assert await asyncio.wait_for(fut, timeout=5) is None


async def test_a_refused_action_keeps_the_row() -> None:
    labels, ran = ["alpha", "bravo"], []
    actions = _actions(labels, ran, refuse="Not archived: it is open elsewhere")
    chosen = await _pick([_CTRL_X, _ENTER, _ENTER], labels, actions)
    assert labels == ["alpha", "bravo"] and actions.done == []
    assert chosen == "alpha"


async def test_the_last_row_closes_the_picker() -> None:
    labels, ran = ["alpha"], []
    actions = _actions(labels, ran)
    assert await _pick([_CTRL_D, _ENTER], labels, actions) is None
    assert labels == [] and ran == [0]


def test_the_help_line_names_the_keys_and_the_question() -> None:
    from aelix_coding_agent.tui import picker_actions as pa

    actions = pa.session_row_actions([], [])
    hint = actions.hint(_HINT)
    assert hint == (
        "↑/↓ move · type to filter · Enter select · ^X archive · ^D remove · Esc cancel"
    )
    assert get_cwidth(hint) <= 78  # inside the picker's rule (_PICK_MAX_WIDTH)
    actions.pending = (actions.actions[1], "row")
    asked = actions.hint(_HINT)
    assert asked.rstrip() == "Move this session to the trash? Enter yes · Esc no"
    assert get_cwidth(asked) == get_cwidth(hint)  # the frame keeps its width while it asks
    assert pa.NO_ROW_ACTIONS.hint(_HINT) == _HINT
    # A help line of one item has no place before its last item for the keys.
    assert pa.RowActions([], actions.actions).hint("Esc cancel") == "Esc cancel"


async def test_the_help_line_is_drawn() -> None:
    labels, ran = ["alpha", "bravo"], []
    actions = _actions(labels, ran)
    async with _ctx() as (ctx, chrome, pipe):
        fut = asyncio.ensure_future(ctx.select("Pick", labels, own=True, actions=actions))
        await wait_until(chrome.is_modal_open, what="the picker to open")
        text = _modal_text(chrome)
        assert "^X archive · ^D remove · Esc cancel" in text, text
        pipe.send_text(_CTRL_X)
        await wait_until(lambda: "Archive it? Enter yes · Esc no" in _modal_text(chrome), what="the question")
        pipe.send_text(_ESC)
        await asyncio.sleep(_ESC_SETTLES)
        assert actions.pending is None and not fut.done()  # Esc kept the row and the picker
        pipe.send_text(_ESC)
        assert await asyncio.wait_for(fut, timeout=5) is None


def _modal_text(chrome: AelixChrome, title: str = "Pick") -> str:
    from prompt_toolkit.formatted_text import to_plain_text
    from prompt_toolkit.layout.controls import FormattedTextControl

    for window in chrome.app.layout.find_all_windows():
        control = window.content
        if isinstance(control, FormattedTextControl):
            with contextlib.suppress(Exception):
                text = to_plain_text(control.text() if callable(control.text) else control.text)
                if title in text:
                    return text
    return ""


# === /resume ==================================================================


async def _drive(
    monkeypatch: pytest.MonkeyPatch,
    repo: JsonlSessionRepo,
    cwd: str,
    active: str,
    keys: Callable[[PipeInput, AelixChrome], Any],
) -> tuple[_ResumeRuntime, list[str]]:
    """``/resume`` in the real ``run_tui``, the real picker, then ``keys``, then /quit."""

    runtime = _ResumeRuntime(FakeHarness(), repo, _ResumeSession(active, []), cancelled=True)  # type: ignore[arg-type]
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        commits = _spy_commits(chrome)
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=cwd, chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/resume\n")
        await _wait(chrome.is_modal_open, what="the /resume picker")
        await keys(pipe, chrome)
        await _wait(lambda: not chrome.is_modal_open(), what="the picker to close")
        pipe.send_text("/quit\n")
        await _quit_within(task)
    return runtime, commits


async def _press(pipe: PipeInput, *keys: str) -> None:
    for key in keys:
        pipe.send_text(key)
        await asyncio.sleep(_ESC_SETTLES if key == _ESC else 0.15)


async def test_resume_archives_and_removes_the_highlighted_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, cwd, paths = await _folder(
        tmp_path,
        [("conversation", "third"), ("conversation", "second"), ("conversation", "first"),
         ("conversation", "active")],
    )
    third, second, first, active = (Path(p) for p in paths)
    root = Path(repo._sessions_root or tmp_path / "sroot")  # noqa: SLF001 — resolved by list()
    folder = first.parent.name

    async def keys(pipe: PipeInput, _chrome: AelixChrome) -> None:
        # Rows, newest used first: first, second, third (the active one is not listed).
        await _press(pipe, _CTRL_X, _ENTER)  # archive "first"
        await _press(pipe, _CTRL_D, _ENTER)  # the cursor is on "second": to the trash
        await _press(pipe, _ESC)

    runtime, commits = await _drive(monkeypatch, repo, cwd, str(active), keys)

    assert runtime.switch_calls == []  # Esc: nothing resumed
    assert not first.exists() and not second.exists()
    assert (root / ".archive" / folder / first.name).is_file()
    assert (root / ".trash" / folder / second.name).is_file()
    assert third.is_file() and active.is_file()
    joined = "\n".join(commits)
    short_first = first.stem.split("_", 1)[1][:8]
    short_second = second.stem.split("_", 1)[1][:8]
    assert f"Archived · aelix sessions restore {short_first}" in joined, commits
    assert f"Moved to the trash · aelix sessions restore {short_second}" in joined, commits


async def test_resume_refuses_a_session_open_in_another_aelix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, cwd, paths = await _folder(
        tmp_path, [("conversation", "held"), ("conversation", "active")]
    )
    held, active = Path(paths[0]), Path(paths[1])
    holder = SessionWriterLock(str(held))
    assert holder.try_acquire()

    async def keys(pipe: PipeInput, chrome: AelixChrome) -> None:
        await _press(pipe, _CTRL_X, _ENTER, _ESC)

    try:
        runtime, commits = await _drive(monkeypatch, repo, cwd, str(active), keys)
    finally:
        holder.release()
    assert held.is_file()
    assert not (Path(repo._sessions_root or "") / ".archive").exists()  # noqa: SLF001
    assert not any("Archived" in c for c in commits), commits
    assert runtime.switch_calls == []


def test_a_refusal_fits_the_status_line_without_the_file_name(tmp_path: Path) -> None:
    from aelix_coding_agent.tui import picker_actions as pa

    path = tmp_path / "sessions" / "--proj--" / "2026-12-15T16-54-33-361Z_7a862dbf-e8eb-491d.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{}\n")
    labels = ["row"]
    actions = pa.session_row_actions([type("M", (), {"path": str(path), "id": "7a862dbf"})()], labels)
    holder = SessionWriterLock(str(path))
    assert holder.try_acquire()
    try:
        with pytest.raises(pa.RowActionRefused) as refused:
            actions.actions[0].run(0)
    finally:
        holder.release()
    assert str(refused.value) == "Not archived: it is open in another aelix process"


# === fix round 1 ==============================================================


async def _refused_then(keys: list[str]) -> tuple[str, str]:
    """A refusal on the status line, then ``keys``: the modal's text before and after."""

    labels, ran = ["alpha", "bravo"], []
    actions = _actions(labels, ran, refuse="Not archived: it is open elsewhere")
    async with _ctx() as (ctx, chrome, pipe):
        fut = asyncio.ensure_future(ctx.select("Pick", labels, own=True, actions=actions))
        await wait_until(chrome.is_modal_open, what="the picker to open")
        await _press(pipe, _CTRL_X, _ENTER)
        await wait_until(lambda: "open elsewhere" in _modal_text(chrome), what="the refusal")
        before = _modal_text(chrome)
        await _press(pipe, *keys)
        after = _modal_text(chrome)
        pipe.send_text(_ESC)
        await asyncio.sleep(_ESC_SETTLES)
        if not fut.done():
            pipe.send_text(_ESC)
        await asyncio.wait_for(fut, timeout=5)
    return before, after


async def test_a_refusal_goes_when_the_cursor_leaves_its_row() -> None:
    """FAILS on 94906c35 (V-F9): the refusal stayed under the next row."""

    before, after = await _refused_then([_DOWN])
    assert "▸ alpha" in before and "Not archived: it is open elsewhere" in before
    assert "▸ bravo" in after and "open elsewhere" not in after, after


async def test_a_refusal_does_not_come_back_with_the_cursor() -> None:
    before, after = await _refused_then([_DOWN, "\x1b[A"])  # down, then back up
    assert "open elsewhere" in before
    assert "▸ alpha" in after and "open elsewhere" not in after  # it went with the first move


async def test_a_refusal_goes_when_the_next_question_asks() -> None:
    """FAILS on 94906c35 (V-F9): the refusal was drawn under the next question."""

    _before, after = await _refused_then([_CTRL_D])
    assert "Remove it? Enter yes · Esc no" in after
    assert "open elsewhere" not in after, after


def test_a_split_move_takes_the_row_and_tells_the_transcript_where_each_part_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: there is no ``SessionSplitError``; the put-back's OSError escaped."""

    from aelix_coding_agent.cli import session_archive
    from aelix_coding_agent.tui import picker_actions as pa

    path = tmp_path / "sessions" / "--proj--" / "2026-12-15T16-54-33-361Z_7a862dbf.jsonl"
    moved = tmp_path / "sessions" / ".archive" / "--proj--" / path.name

    def split(*_args: object, **_kwargs: object) -> Path:
        raise session_archive.SessionSplitError(moved, path.with_suffix(""), moved.with_suffix(""), "in use")

    monkeypatch.setattr(session_archive, "move", split)
    labels = ["row"]
    actions = pa.session_row_actions([type("M", (), {"path": str(path), "id": "7a862dbf"})()], labels)
    text = actions.actions[0].run(0)
    assert text == "Archived, its agents' folder left behind: see the transcript"
    committed: list[str] = []
    actions.done.append(("row", text))
    actions.report(lambda line: committed.append(line.plain))
    assert committed[0] == f"{text} · row"
    assert str(moved) in committed[1] and str(path.with_suffix("")) in committed[1]


async def test_resume_opened_again_does_not_list_what_it_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, cwd, paths = await _folder(
        tmp_path, [("conversation", "zebra-kept"), ("conversation", "yak-shelved"), ("conversation", "active")]
    )
    shelved = Path(paths[1])
    seen: dict[str, str] = {}

    async def keys(pipe: PipeInput, chrome: AelixChrome) -> None:
        await _wait(lambda: "yak-shelved" in _modal_text(chrome, "Resume session"), what="the rows")
        seen["first"] = _modal_text(chrome, "Resume session")
        await _press(pipe, _CTRL_X, _ENTER, _ESC)  # archive the newest-used row: yak-shelved
        await _wait(lambda: not chrome.is_modal_open(), what="the picker to close")
        pipe.send_text("/resume\n")
        await _wait(chrome.is_modal_open, what="the /resume picker again")
        await _wait(lambda: "zebra-kept" in _modal_text(chrome, "Resume session"), what="its rows")
        seen["again"] = _modal_text(chrome, "Resume session")
        await _press(pipe, _ESC)

    runtime, _commits = await _drive(monkeypatch, repo, cwd, paths[2], keys)
    assert "▸ " in seen["first"] and "(1/2)" in seen["first"], seen["first"]
    assert not shelved.exists()
    assert "yak-shelved" not in seen["again"] and "(1/1)" in seen["again"], seen["again"]
    assert runtime.switch_calls == []


async def test_resume_leaves_out_the_open_session_reached_through_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: the open session, named through a link, was listed as another."""

    repo, cwd, paths = await _folder(
        tmp_path, [("conversation", "other-one"), ("conversation", "active-one")]
    )
    sroot = tmp_path / "sroot"
    link = tmp_path / "link"
    try:
        link.symlink_to(sroot, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no symbolic links here: {exc}")
    active_through_link = str(link / Path(paths[1]).resolve().relative_to(sroot.resolve()))
    seen: dict[str, str] = {}

    async def keys(pipe: PipeInput, chrome: AelixChrome) -> None:
        await _wait(lambda: "other-one" in _modal_text(chrome, "Resume session"), what="the rows")
        seen["rows"] = _modal_text(chrome, "Resume session")
        await _press(pipe, _ESC)

    await _drive(monkeypatch, repo, cwd, active_through_link, keys)
    assert "active-one" not in seen["rows"] and "(1/1)" in seen["rows"], seen["rows"]
