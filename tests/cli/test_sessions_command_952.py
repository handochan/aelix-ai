"""#952 — ``aelix sessions``: list, archive, remove, restore, prune, empty-trash (ADR-0329).

Run in-process through ``run_sessions_command`` against a ``--session-dir`` in
``tmp_path``, plus one real child interpreter without prompt-toolkit or rich: the
command is for any install, and a headless one is where sessions pile up.
"""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
)
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import sessions_command
from aelix_coding_agent.cli.session_archive import SessionMoveError
from aelix_coding_agent.cli.sessions_command import run_sessions_command

from tests.env_sandbox import child_env

_DAY = 86400.0


def _stamp(path: str, days_ago: float) -> None:
    """Every ``timestamp`` in ``path`` set ``days_ago`` days back, and its mtime too."""

    when = time.time() - days_ago * _DAY
    iso = datetime.fromtimestamp(when, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        record = json.loads(line)
        record["timestamp"] = iso
        out.append(json.dumps(record))
    Path(path).write_bytes(("\n".join(out) + "\n").encode("utf-8"))
    os.utime(path, (when, when))


async def _session(repo: JsonlSessionRepo, cwd: str, text: str, days_ago: float) -> str:
    session = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    await session.append_model_change("scripted", "s-1")
    await session.append_message(UserMessage(content=[TextContent(text=text)]))
    await session.append_message(AssistantMessage(content=[TextContent(text="REPLY")]))
    path = (await session.get_metadata()).path
    _stamp(path, days_ago)
    return path


class _Here:
    """A sessions root and a project folder with sessions aged as asked."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "sessions"
        self.cwd = tmp_path / "proj"
        self.cwd.mkdir()
        self.repo = JsonlSessionRepo(sessions_root=str(self.root))

    async def add(self, text: str, days_ago: float = 0.0) -> str:
        return await _session(self.repo, str(self.cwd.resolve()), text, days_ago)

    async def listed(self) -> list[str]:
        opts = JsonlSessionListOptions(cwd=str(self.cwd.resolve()))
        return sorted(Path(m.path).name for m in await self.repo.list(opts))

    def files(self, place: str) -> list[str]:
        base = self.root / place if place != "sessions" else self.root
        return sorted(p.name for p in base.glob("--*--/*.jsonl"))

    async def run(self, *argv: str) -> int:
        return await run_sessions_command([*argv, "--session-dir", str(self.root)])


def _id(path: str) -> str:
    return Path(path).stem.split("_", 1)[1]


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Here:
    project = _Here(tmp_path)
    monkeypatch.chdir(project.cwd)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    return project


# === usage ====================================================================


@pytest.mark.parametrize("flag", ["--help", "-h"])
async def test_help_prints_the_usage(capsys: pytest.CaptureFixture[str], flag: str) -> None:
    assert await run_sessions_command([flag]) == 0
    out = capsys.readouterr().out
    for verb in ("[list]", "archive", "remove", "restore", "prune", "empty-trash"):
        assert f"aelix sessions {verb}" in out, verb


@pytest.mark.parametrize(
    "argv, why",
    [
        (["bogus"], "unknown subcommand: bogus"),
        (["archive"], "needs at least one session id"),
        (["restore"], "needs at least one session id"),
        (["prune"], "needs --older-than DAYS and --archive or --remove"),
        (["prune", "--older-than", "30"], "needs --older-than DAYS and --archive or --remove"),
        (["prune", "--older-than", "x", "--archive"], "takes a number of days"),
        (["prune", "--older-than", "0", "--archive"], "above 0"),
        (["prune", "--older-than", "nan", "--archive"], "above 0"),
        (["prune", "--archive", "--older-than"], "--older-than needs a value"),
        (["list", "--yes"], "unexpected argument for `aelix sessions list`: --yes"),
        (["list", "abc"], "unexpected argument for `aelix sessions list`: abc"),
        (["archive", "--dry-run", "abc"], "unexpected argument"),
        (["empty-trash", "--archived"], "unexpected argument"),
        (["list", "--archive"], "unexpected argument for `aelix sessions list`: --archive"),
        (["archive", "--remove", "abc"], "unexpected argument for `aelix sessions archive`: --remove"),
    ],
)
async def test_a_usage_error_exits_2_and_moves_nothing(
    here: _Here, capsys: pytest.CaptureFixture[str], argv: list[str], why: str
) -> None:
    await here.add("keep me", days_ago=90)
    before = await here.listed()
    assert await here.run(*argv) == 2
    err = capsys.readouterr().err
    assert why in err and "usage: aelix sessions" in err, err
    assert await here.listed() == before


# === list =====================================================================


async def test_list_shows_this_folders_sessions_newest_used_first(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    old = await here.add("the older question", days_ago=3)
    new = await here.add("the newer question", days_ago=0)
    assert await here.run("list") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Sessions (2) in ") and out[0].endswith("--"), out
    assert _id(new)[:8] in out[1] and "the newer question" in out[1], out
    assert _id(old)[:8] in out[2] and "the older question" in out[2], out


async def test_list_shows_a_session_with_no_messages_and_prune_takes_it(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    """``/resume`` leaves out a launch quit before its first prompt (#754); this lists it."""

    session = await here.repo.create(JsonlSessionCreateOptions(cwd=str(here.cwd.resolve())))
    await session.append_model_change("scripted", "s-1")
    empty = (await session.get_metadata()).path
    _stamp(empty, 40)
    assert await here.run("list") == 0
    out = capsys.readouterr().out
    assert "(no messages)" in out and _id(empty)[:8] in out, out
    assert await here.run("prune", "--older-than", "30", "--remove", "--yes") == 0
    assert here.files(".trash") == [Path(empty).name]


async def test_list_archived_and_all(here: _Here, capsys: pytest.CaptureFixture[str]) -> None:
    kept = await here.add("kept")
    shelved = await here.add("shelved")
    assert await here.run("archive", _id(shelved)) == 0
    capsys.readouterr()
    assert await here.run("list", "--archived") == 0
    out = capsys.readouterr().out
    assert out.startswith("Archived (1) in ") and "shelved" in out and "kept" not in out, out
    assert await here.run("list", "--all") == 0
    lines = capsys.readouterr().out.splitlines()
    headings = [line.split(" (")[0] for line in lines if not line.startswith(" ")]
    assert headings == ["Sessions", "Archived", "Trash"], lines
    assert _id(kept)[:8] in lines[1]


# === archive / remove / restore ===============================================


async def test_archive_by_id_prefix_then_restore(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = await here.add("kept")
    shelved = await here.add("shelved")
    assert await here.run("archive", _id(shelved)[:8]) == 0
    assert capsys.readouterr().out.startswith("Archived: ")
    assert await here.listed() == [Path(kept).name]
    assert here.files(".archive") == [Path(shelved).name]

    assert await here.run("restore", _id(shelved)[:8]) == 0
    assert capsys.readouterr().out.startswith("Restored: ")
    assert await here.listed() == sorted([Path(kept).name, Path(shelved).name])


async def test_remove_moves_to_the_trash_and_keeps_the_bytes(here: _Here) -> None:
    gone = await here.add("to the trash")
    before = Path(gone).read_bytes()
    assert await here.run("remove", _id(gone)) == 0
    assert await here.listed() == []
    trashed = next((here.root / ".trash").glob("--*--/*.jsonl"))
    assert trashed.read_bytes() == before


async def test_restore_takes_a_session_from_the_trash_by_id(here: _Here) -> None:
    gone = await here.add("gone")
    assert await here.run("remove", _id(gone)) == 0
    assert await here.run("restore", _id(gone)[:8]) == 0
    assert await here.listed() == [Path(gone).name] and here.files(".trash") == []


async def test_remove_takes_an_archived_session_and_restore_takes_a_path(here: _Here) -> None:
    shelved = await here.add("shelved")
    assert await here.run("archive", _id(shelved)) == 0
    assert await here.run("remove", _id(shelved)) == 0
    assert here.files(".archive") == [] and here.files(".trash") == [Path(shelved).name]
    trashed = next((here.root / ".trash").glob("--*--/*.jsonl"))
    assert await here.run("restore", str(trashed)) == 0
    assert await here.listed() == [Path(shelved).name]


async def test_an_unknown_id_fails_and_the_rest_still_move(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    one = await here.add("one")
    assert await here.run("archive", "no-such-id", _id(one)) == 1
    assert "Error: no session 'no-such-id' here" in capsys.readouterr().err
    assert here.files(".archive") == [Path(one).name]


async def test_archive_does_not_reach_another_folders_session(
    here: _Here, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    theirs = await _session(here.repo, str(other.resolve()), "theirs", 0)
    assert await here.run("archive", _id(theirs)) == 1
    assert "no session" in capsys.readouterr().err
    assert Path(theirs).is_file()


def test_a_prefix_that_names_two_sessions_is_refused() -> None:
    found = [SimpleNamespace(id="abc1", path="/x/a.jsonl"), SimpleNamespace(id="abc2", path="/x/b.jsonl")]
    with pytest.raises(SessionMoveError, match="names 2 sessions: abc1, abc2"):
        sessions_command._resolve("abc", found, Path("/x"))
    assert sessions_command._resolve("abc1", found, Path("/x")) == Path("/x/a.jsonl")


# === prune ====================================================================


async def _aged(here: _Here) -> tuple[str, str, str]:
    return (
        await here.add("ninety days", days_ago=90),
        await here.add("forty days", days_ago=40),
        await here.add("today", days_ago=0),
    )


async def test_prune_dry_run_lists_and_moves_nothing(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    ninety, forty, _today = await _aged(here)
    before = await here.listed()
    assert await here.run("prune", "--older-than", "30", "--archive", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "Would archive 2 session(s) last used more than 30 days ago:" in out, out
    assert _id(ninety)[:8] in out and _id(forty)[:8] in out and "today" not in out, out
    assert await here.listed() == before


async def test_prune_with_nobody_to_ask_and_no_yes_moves_nothing(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    await _aged(here)
    before = await here.listed()
    assert await here.run("prune", "--older-than", "30", "--remove") == 2
    assert "pass --yes" in capsys.readouterr().err
    assert await here.listed() == before and here.files(".trash") == []


@pytest.mark.parametrize(
    "answer, moved", [("n", False), ("", False), ("y", True), ("yes", True), (" Y ", True), ("YES", True)]
)
async def test_prune_asks_on_a_terminal(
    here: _Here, monkeypatch: pytest.MonkeyPatch, answer: str, moved: bool
) -> None:
    ninety, forty, today = await _aged(here)
    asked: list[str] = []
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda q: asked.append(q) or answer)
    assert await here.run("prune", "--older-than", "30", "--archive") == 0
    assert asked == ["Archive these 2 session(s)? [y/N] "]
    expected = [Path(today).name] if moved else sorted(Path(p).name for p in (ninety, forty, today))
    assert await here.listed() == expected


async def test_prune_moves_nothing_when_the_terminal_ends_before_an_answer(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    await _aged(here)
    before = await here.listed()

    def eof(_question: str) -> str:
        raise EOFError

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", eof)
    assert await here.run("prune", "--older-than", "30", "--remove") == 0
    assert "Nothing was moved." in capsys.readouterr().out
    assert await here.listed() == before and here.files(".trash") == []


async def test_prune_yes_archives_only_the_old_ones(here: _Here) -> None:
    ninety, forty, today = await _aged(here)
    assert await here.run("prune", "--older-than", "30", "--archive", "--yes") == 0
    assert await here.listed() == [Path(today).name]
    assert here.files(".archive") == sorted([Path(ninety).name, Path(forty).name])
    assert await here.run("prune", "--older-than", "60", "--remove", "-y") == 0  # only "today" left
    assert await here.listed() == [Path(today).name]


async def test_prune_remove_moves_to_the_trash(here: _Here) -> None:
    ninety, _forty, _today = await _aged(here)
    before = Path(ninety).read_bytes()
    assert await here.run("prune", "--older-than", "60", "--remove", "--yes") == 0
    assert here.files(".trash") == [Path(ninety).name]
    assert next((here.root / ".trash").glob("--*--/*.jsonl")).read_bytes() == before


async def test_prune_with_nothing_old_says_so(here: _Here, capsys: pytest.CaptureFixture[str]) -> None:
    await here.add("today")
    assert await here.run("prune", "--older-than", "7", "--remove", "--yes") == 0
    assert "No session here was last used more than 7 days ago." in capsys.readouterr().out


# === empty-trash ==============================================================


async def test_empty_trash_asks_and_only_then_deletes(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = await here.add("kept")
    gone = await here.add("gone")
    shelved = await here.add("shelved")
    assert await here.run("remove", _id(gone)) == 0
    assert await here.run("archive", _id(shelved)) == 0
    capsys.readouterr()

    assert await here.run("empty-trash") == 2  # nobody to ask
    assert "pass --yes" in capsys.readouterr().err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _q: "n")
    assert await here.run("empty-trash") == 0
    assert "Nothing was deleted." in capsys.readouterr().out
    assert here.files(".trash") == [Path(gone).name]

    monkeypatch.setattr(builtins, "input", lambda q: "y" if "cannot be undone" in q else "n")
    assert await here.run("empty-trash") == 0
    assert "Deleted 1 session(s), " in capsys.readouterr().out
    assert here.files(".trash") == []
    assert here.files(".archive") == [Path(shelved).name]
    assert await here.listed() == [Path(kept).name]
    assert await here.run("empty-trash", "--yes") == 0
    assert "The trash is empty" in capsys.readouterr().out


async def test_empty_trash_says_what_it_could_not_delete(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    from aelix_agent_core.session.session_lock import SessionWriterLock

    held = await here.add("held")
    gone = await here.add("gone")
    assert await here.run("remove", _id(held), _id(gone)) == 0
    trashed = {p.name: p for p in (here.root / ".trash").glob("--*--/*.jsonl")}
    holder = SessionWriterLock(str(trashed[Path(held).name]))
    assert holder.try_acquire()
    capsys.readouterr()
    try:
        assert await here.run("empty-trash", "--yes") == 1
    finally:
        holder.release()
    captured = capsys.readouterr()
    assert "Deleted 1 session(s), " in captured.out
    held_path = trashed[Path(held).name]
    assert f"Error: not deleted: {held_path}: it is open in another aelix process" in captured.err
    assert here.files(".trash") == [Path(held).name]


@pytest.mark.parametrize(
    "count, shown", [(0, "0.0 KB"), (900, "0.9 KB"), (999_999, "1000.0 KB"), (1_000_000, "1.0 MB"), (2_460_000, "2.5 MB")]
)
def test_sizes_are_written_in_kb_below_a_megabyte(count: int, shown: str) -> None:
    assert sessions_command._size(count) == shown


# === no tui extra =============================================================


def test_the_command_runs_on_an_install_without_the_tui_extra(tmp_path: Path) -> None:
    """``list``, ``archive``, ``prune`` and ``restore`` with prompt-toolkit, rich and wcwidth unimportable."""

    root = tmp_path / "sessions"
    proj = tmp_path / "proj"
    proj.mkdir()
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "sitecustomize.py").write_text(
        textwrap.dedent("""
        import importlib.abc, sys
        class NoTui(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path, target=None):
                if fullname.split('.')[0] in ('rich', 'prompt_toolkit', 'wcwidth', 'term_image'):
                    raise ImportError('optional TUI dependency was imported: ' + fullname)
        sys.meta_path.insert(0, NoTui())
        """),
        encoding="utf-8",
    )
    import asyncio

    async def seed() -> str:
        repo = JsonlSessionRepo(sessions_root=str(root))
        return await _session(repo, str(proj.resolve()), "한국어 question about wide cells", 45)

    path = asyncio.run(seed())
    roots = [str(probe), *[str(Path(m.__file__).resolve().parents[2]) for m in (sessions_command,)]]
    env = child_env(tmp_path / "home", PYTHONPATH=os.pathsep.join(roots))

    def aelix(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "aelix_coding_agent", "sessions", *argv, "--session-dir", str(root)],
            cwd=proj, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=120, check=False,
        )

    listed = aelix("list")
    assert listed.returncode == 0, listed.stderr
    assert "한국어 question" in listed.stdout and _id(path)[:8] in listed.stdout, listed.stdout
    pruned = aelix("prune", "--older-than", "30", "--archive", "--yes")
    assert pruned.returncode == 0, pruned.stderr
    assert not Path(path).exists()
    restored = aelix("restore", _id(path)[:8])
    assert restored.returncode == 0, restored.stderr
    assert Path(path).is_file()
    assert "optional TUI dependency" not in listed.stderr + pruned.stderr + restored.stderr


@pytest.mark.parametrize(
    "text",
    ["plain ascii", "한국어 질문", "日本語テキスト", "été", "👍 ok", "a‍b",
     "x️y", "Ω≈ç√", " nbsp", "ｆｕｌｌ", "　ideo", "½ ¼", "Ⅻ roman", "กิ thai"],
)
def test_the_width_without_the_tui_extra_is_prompt_toolkits(text: str) -> None:
    """The fallback the labels use with no tui extra counts as ``get_cwidth`` does."""

    from aelix_coding_agent.cli.session_labels import _plain_cells
    from prompt_toolkit.utils import get_cwidth

    assert _plain_cells(text) == get_cwidth(text)


# === fix round 1 ==============================================================


def _stamp_at(path: str, when: float) -> None:
    """Every ``timestamp`` in ``path`` at epoch ``when``, and its mtime too."""

    iso = datetime.fromtimestamp(when, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    out = [json.dumps({**json.loads(line), "timestamp": iso}) for line in lines]
    Path(path).write_bytes(("\n".join(out) + "\n").encode("utf-8"))
    os.utime(path, (when, when))


def test_an_exact_id_is_taken_over_a_longer_one_it_starts() -> None:
    """Kills cmd-12: ``abc`` is a whole id here, not an ambiguous prefix."""

    found = [SimpleNamespace(id="abcdef", path="/x/b.jsonl"), SimpleNamespace(id="abc", path="/x/a.jsonl")]
    assert sessions_command._resolve("abc", found, Path("/x")) == Path("/x/a.jsonl")


async def test_an_id_is_not_read_as_a_path_unless_it_names_a_session_file(here: _Here) -> None:
    """Kills cmd-11: a file in the working folder named like the id is not the session."""

    path = await here.add("named like a file")
    token = _id(path)[:8]
    (here.cwd / token).write_bytes(b"not a session\n")
    assert await here.run("archive", token) == 0
    assert here.files(".archive") == [Path(path).name]
    assert (here.cwd / token).read_bytes() == b"not a session\n"


async def test_prune_takes_a_session_a_day_past_the_cutoff_and_not_one_a_day_short(
    here: _Here,
) -> None:
    """Kills cmd-19: 29.5 days is not "more than 30 days"."""

    short = await here.add("twenty-nine and a half", days_ago=29.5)
    past = await here.add("thirty and a half", days_ago=30.5)
    assert await here.run("prune", "--older-than", "30", "--archive", "--yes") == 0
    assert here.files(".archive") == [Path(past).name]
    assert await here.listed() == [Path(short).name]


async def test_prune_takes_a_session_last_used_at_epoch_zero(here: _Here) -> None:
    """FAILS on 94906c35 (cmd-18): ``activity or now`` read the epoch 0 as "now"."""

    zero = await here.add("used at the epoch")
    _stamp_at(zero, 0.0)
    assert await here.run("prune", "--older-than", "30", "--remove", "--yes") == 0
    assert here.files(".trash") == [Path(zero).name]


async def test_prune_keeps_a_session_written_since_its_last_recorded_activity(
    here: _Here, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the recorded activity alone said 90 days.

    The mtime is now (a torn or unparsed last record keeps the newest time out
    of the recorded activity): the later of the two is when it was last used.
    """

    written = await here.add("written today", days_ago=90)
    os.utime(written, None)
    assert await here.run("prune", "--older-than", "30", "--archive", "--yes") == 0
    assert "No session here was last used more than 30 days ago." in capsys.readouterr().out
    assert await here.listed() == [Path(written).name]


async def test_prune_skips_a_session_used_while_it_asked(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the list taken before the question was moved as it was."""

    ninety, forty, today = await _aged(here)

    def used_meanwhile(_question: str, _req: object) -> bool:
        os.utime(forty, None)  # another aelix appended to it while the question was up
        return True

    monkeypatch.setattr(sessions_command, "_confirm", used_meanwhile)
    assert await here.run("prune", "--older-than", "30", "--archive") == 0
    out = capsys.readouterr().out
    assert f"Skipped, used since it was listed: {forty}" in out, out
    assert here.files(".archive") == [Path(ninety).name]
    assert await here.listed() == sorted([Path(forty).name, Path(today).name])


async def test_empty_trash_deletes_only_what_it_asked_about(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the trash was read again after the answer."""

    gone = await here.add("asked about")
    late = await here.add("trashed while it asked")
    assert await here.run("remove", _id(gone)) == 0
    questions: list[str] = []

    def trashed_meanwhile(question: str, _req: object) -> bool:
        questions.append(question)
        assert here.files(".trash") == [Path(gone).name]
        from aelix_coding_agent.cli import session_archive

        session_archive.move(Path(late), "trash", root=here.root)
        return True

    monkeypatch.setattr(sessions_command, "_confirm", trashed_meanwhile)
    capsys.readouterr()
    assert await here.run("empty-trash") == 0
    assert questions and questions[0].startswith("Delete the 1 session(s) in the trash")
    assert "Deleted 1 session(s), " in capsys.readouterr().out
    assert here.files(".trash") == [Path(late).name]


async def test_empty_trash_exits_1_and_names_a_folder_it_could_not_remove(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the folder's removal errors were ignored and it exited 0."""

    import errno

    from aelix_coding_agent.cli import session_archive

    gone = await here.add("with an agent")
    assert await here.run("remove", _id(gone)) == 0
    children = next((here.root / ".trash").glob("--*--/*.jsonl")).with_suffix("")
    children.mkdir()
    (children / "child.jsonl").write_bytes(b"{}\n")

    def refusing_rmtree(path: object, ignore_errors: bool = False, **handlers: object) -> None:
        if ignore_errors:
            return
        why = PermissionError(errno.EACCES, "in use")
        handler = handlers.get("onexc") or handlers["onerror"]
        info = why if "onexc" in handlers else (PermissionError, why, None)
        handler(os.unlink, str(children / "child.jsonl"), info)  # type: ignore[operator]

    monkeypatch.setattr(session_archive.shutil, "rmtree", refusing_rmtree)
    capsys.readouterr()
    assert await here.run("empty-trash", "--yes") == 1
    captured = capsys.readouterr()
    assert "Deleted 1 session(s), " in captured.out
    assert f"Error: not deleted: {children}: " in captured.err and "in use" in captured.err


async def test_empty_trash_does_not_follow_a_trash_folder_that_is_a_link(
    here: _Here, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the session behind the link was deleted."""

    path = await here.add("a project's session")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    precious = elsewhere / "2026-01-01T00-00-00-000Z_precious.jsonl"
    precious.write_bytes(b"precious\n")
    (here.root / ".trash").mkdir()
    try:
        (here.root / ".trash" / Path(path).parent.name).symlink_to(elsewhere, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"no symbolic links here: {exc}")
    capsys.readouterr()
    assert await here.run("empty-trash", "--yes") == 0
    assert "The trash is empty" in capsys.readouterr().out
    assert precious.read_bytes() == b"precious\n"


async def test_a_split_move_exits_1_and_says_where_each_part_is(
    here: _Here, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 94906c35: the put-back's PermissionError came out of the command."""

    import errno

    from aelix_coding_agent.cli import session_archive

    path = Path(await here.add("split")).resolve()
    children = path.with_suffix("")
    children.mkdir()
    real_rename = os.rename

    def refuse_after_the_file(src: object, dst: object) -> None:
        if Path(str(src)) == path:
            real_rename(src, dst)  # type: ignore[arg-type]
            return
        raise PermissionError(errno.EACCES, "in use")

    monkeypatch.setattr(session_archive.os, "rename", refuse_after_the_file)
    capsys.readouterr()
    assert await here.run("archive", _id(str(path))) == 1
    err = capsys.readouterr().err
    target = here.root.resolve() / ".archive" / path.parent.name / path.name
    assert f"was moved to {target}" in err and f"the folder is still at {children}" in err, err
