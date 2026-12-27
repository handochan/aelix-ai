"""#957 — the commands in a directory whose session folder another directory shares.

``<tmp>/a/b-c`` and ``<tmp>/a-b/c`` are two projects saved in one folder. On b0e5f241
(0.1.3) ``aelix sessions list`` and ``prune`` in one took both projects' sessions, and
``empty-trash`` deleted both projects' trash. Each now takes its own
(``jsonl_repo.is_neighbour_session``, ADR-0330), says what it left out, and asks whose
a session is again under its writer lock before it is moved or deleted.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from aelix_agent_core.session.fs import LocalFileSystem
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
)
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import entry, session_archive, session_labels, sessions_command
from aelix_coding_agent.cli.args import Args
from aelix_coding_agent.cli.session_archive import Emptied, SessionMoveError
from aelix_coding_agent.cli.sessions_command import run_sessions_command

from tests.env_sandbox import sandbox_home

_DAY = 86400.0


class _Twins:
    """The two projects, ``one`` and ``two``, and the root they share a folder in."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        base = tmp_path.resolve()
        self.root = base / "sroot"
        self.one, self.two = base / "a" / "b-c", base / "a-b" / "c"
        self.one.mkdir(parents=True)
        self.two.mkdir(parents=True)
        self.repo = JsonlSessionRepo(fs=LocalFileSystem(), sessions_root=str(self.root))
        self._monkeypatch = monkeypatch

    async def add(self, cwd: Path, text: str, *, days_ago: float = 0.0, id: str | None = None) -> Path:
        session = await self.repo.create(JsonlSessionCreateOptions(cwd=str(cwd), id=id))
        await session.append_message(UserMessage(content=[TextContent(text=text)]))
        await session.append_message(AssistantMessage(content=[TextContent(text="ok")]))
        path = Path((await session.get_metadata()).path)
        when = time.time() - days_ago * _DAY
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(when))
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        lines = [json.dumps(record | {"timestamp": stamp}) for record in records]
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        os.utime(path, (when, when))
        return path

    async def run(self, cwd: Path, *argv: str) -> int:
        self._monkeypatch.chdir(cwd)
        return await run_sessions_command([*argv, "--session-dir", str(self.root)])

    def place(self, name: str) -> Path:
        [folder] = [p for p in self.root.iterdir() if not p.name.startswith(".")]
        return self.root / f".{name}" / folder.name


@pytest.fixture
def twins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Twins:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    return _Twins(tmp_path, monkeypatch)


def _owned_by(path: Path, cwd: Path) -> None:
    """Rewrite ``path``'s header as a session of ``cwd``."""

    header, _, rest = path.read_text(encoding="utf-8").partition("\n")
    path.write_bytes((json.dumps(json.loads(header) | {"cwd": str(cwd)}) + "\n" + rest).encode())


def _short(path: Path) -> str:
    return path.stem.split("_", 1)[1][:8]


# === aelix sessions ===========================================================


async def test_list_shows_this_directorys_and_counts_the_others(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: "Sessions (2)" with both projects' rows."""

    await twins.add(twins.one, "from one")
    await twins.add(twins.two, "from two")
    await twins.add(twins.two, "from two again")
    assert await twins.run(twins.one, "list") == 0
    out = capsys.readouterr().out
    assert "Sessions (1) in " in out and "from one" in out, out
    assert "from two" not in out, out
    assert out.endswith(f"  Not listed: 2 session(s) of {twins.two} that share this folder.\n"), out

    assert await twins.run(twins.two, "list", "--all") == 0
    out = capsys.readouterr().out
    assert "Sessions (2) in " in out and "from one" not in out, out
    assert out.count("Not listed: ") == 1, out  # the archive and the trash hold no neighbour's
    assert f"Not listed: 1 session(s) of {twins.one} that share this folder." in out, out


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o400, 0o600])
async def test_list_of_a_folder_whose_files_cannot_be_looked_at_is_empty(
    twins: _Twins, capsys: pytest.CaptureFixture[str], mode: int
) -> None:
    """FAILS on 11c98189 with Python 3.11 to 3.13: counting the neighbour's sessions let
    ``PermissionError`` out, a traceback and exit 1. 0.1.3 lists none, as this does."""

    folder = (await twins.add(twins.one, "mine")).parent
    folder.chmod(mode)
    try:
        assert await twins.run(twins.one, "list") == 0
    finally:
        folder.chmod(0o700)
    assert "Sessions (0)" in capsys.readouterr().out


async def test_list_says_nothing_when_nobody_shares_the_folder(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    await twins.add(twins.one, "from one")
    assert await twins.run(twins.one, "list", "--all") == 0
    assert "Not listed" not in capsys.readouterr().out


async def test_the_others_are_named_up_to_three_and_cleaned(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    await twins.add(twins.one, "from one")
    base = str(twins.one.parent.parent)
    for spelled in ("a-b/c", "a/b/c", "a:b-c", "a:b:c"):
        path = await twins.add(twins.two, "x")
        _owned_by(path, Path(f"{base}/{spelled}"))
    assert await twins.run(twins.one, "list") == 0
    [line] = [x for x in capsys.readouterr().out.splitlines() if "Not listed" in x]
    assert line.startswith("  Not listed: 4 session(s) of ") and line.count(base) == 3, line
    assert line.endswith(", … that share this folder."), line
    assert session_archive.shown_directory("/x/a\x1b[31m-b") == "/x/a [31m-b"


@pytest.mark.skipif(sys.platform == "win32", reason="no file name holds an escape there")
def test_a_directory_name_with_an_escape_is_printed_without_it(tmp_path: Path) -> None:
    """A header is text anybody can write; these sentences go to a terminal as they are."""

    mine, theirs = "/x/\x1b[31ma/b-c", "/x/\x1b[31ma-b/c"
    folder = tmp_path.resolve() / session_archive._encode_cwd(mine)
    folder.mkdir()
    path = folder / "s.jsonl"
    path.write_bytes((json.dumps({"type": "session", "cwd": theirs}) + "\n").encode())
    said = sessions_command._others(folder.parent, "sessions", mine)
    assert said == "1 session(s) of /x/ [31ma-b/c that share this folder."
    with pytest.raises(SessionMoveError) as refused:
        session_archive.move(path, "archive", root=folder.parent, cwd=mine)
    assert refused.value.short == (
        "it is a session of /x/ [31ma-b/c, which shares this folder"
    )


async def test_an_id_of_the_neighbours_is_not_one_of_this_directorys(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: it was archived from the other project."""

    mine = await twins.add(twins.one, "from one", id="1111aaaa")
    theirs = await twins.add(twins.two, "from two", id="1111bbbb")
    assert await twins.run(twins.one, "archive", "1111bbbb") == 1
    assert "no session '1111bbbb' here" in capsys.readouterr().err
    assert await twins.run(twins.one, "remove", "1111") == 0  # one here, so it names one
    assert theirs.is_file() and not mine.exists()
    assert await twins.run(twins.two, "restore", "1111aaaa") == 1  # nor from the other side
    assert await twins.run(twins.one, "restore", "1111aaaa") == 0
    assert await twins.run(twins.one, "archive", str(theirs)) == 0  # a path is what it says


async def test_prune_takes_this_directorys_only(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: both projects' old sessions were archived."""

    mine = await twins.add(twins.one, "old one", days_ago=90)
    theirs = await twins.add(twins.two, "old two", days_ago=90)
    assert await twins.run(twins.one, "prune", "--older-than", "30", "--archive", "--yes") == 0
    assert "Would archive 1 session(s)" in capsys.readouterr().out
    assert theirs.is_file() and not mine.exists()


async def test_prune_asks_whose_a_session_is_again_before_it_moves_it(
    twins: _Twins, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file at a listed path became the neighbour's while the question was up."""

    mine = await twins.add(twins.one, "old one", days_ago=90)

    def answer(_question: str, _req: object) -> bool:
        _owned_by(mine, twins.two)
        os.utime(mine, (1_700_000_000, 1_700_000_000))
        return True

    monkeypatch.setattr(sessions_command, "_confirm", answer)
    assert await twins.run(twins.one, "prune", "--older-than", "30", "--remove") == 1
    said = capsys.readouterr().err
    assert f"it is a session of {twins.two}, which shares this folder" in said, said
    assert mine.is_file()


async def test_empty_trash_deletes_this_directorys_only(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: "Deleted 2 session(s)", the neighbour's among them, for good."""

    mine = await twins.add(twins.one, "from one")
    theirs = await twins.add(twins.two, "from two")
    assert await twins.run(twins.one, "remove", _short(mine)) == 0
    assert await twins.run(twins.two, "remove", _short(theirs)) == 0
    trash = twins.place("trash")
    kept = trash / theirs.name
    before = kept.read_bytes()
    capsys.readouterr()

    assert await twins.run(twins.one, "empty-trash", "--yes") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Deleted 1 session(s), "), out
    assert out[1:] == [f"Not deleted: 1 session(s) of {twins.two} that share this folder."]
    assert not (trash / mine.name).exists() and kept.read_bytes() == before

    # And again, with none of its own left: not "The trash is empty" over that file.
    assert await twins.run(twins.one, "empty-trash", "--yes") == 0
    assert capsys.readouterr().out == (
        f"No session of this directory is in the trash ({trash})."
        f" Not deleted: 1 session(s) of {twins.two} that share this folder.\n"
    )
    assert kept.read_bytes() == before

    assert await twins.run(twins.two, "empty-trash", "--yes") == 0
    assert capsys.readouterr().out.startswith("Deleted 1 session(s), ")
    assert not kept.exists()
    assert await twins.run(twins.two, "empty-trash", "--yes") == 0
    assert capsys.readouterr().out == f"The trash is empty ({trash}).\n"


async def test_empty_trash_asks_whose_a_session_is_again_before_it_deletes_it(
    twins: _Twins,
) -> None:
    """Listed as this directory's, the neighbour's by the time it is deleted."""

    mine = await twins.add(twins.one, "from one")
    trashed = session_archive.move(mine, "trash", root=twins.root)
    listed = session_archive.trash_contents(twins.root, str(twins.one))
    assert listed == [trashed]
    _owned_by(trashed, twins.two)
    result = session_archive.empty_trash(twins.root, str(twins.one), listed)
    why = f"it is a session of {twins.two}, which shares this folder"
    assert result == Emptied(0, 0, ((trashed, why),))
    assert trashed.is_file()


async def test_empty_trash_keeps_a_file_whose_owner_it_cannot_read(
    twins: _Twins, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = await twins.add(twins.one, "from one")
    trashed = session_archive.move(mine, "trash", root=twins.root)

    def refused(path: object) -> str | None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(session_archive, "session_file_cwd", refused)
    listed = session_archive.trash_contents(twins.root, str(twins.one))
    assert listed == [trashed]  # listed, as before: nobody can say it is a neighbour's
    result = session_archive.empty_trash(twins.root, str(twins.one), listed)
    why = "its first line cannot be read: Permission denied"
    assert result == Emptied(0, 0, ((trashed, why),))
    assert trashed.is_file()


async def test_empty_trash_keeps_a_neighbours_session_with_a_very_long_first_line(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 49bf0d4a: deleted, though ``repo.list`` gives it to the other directory."""

    theirs = await twins.add(twins.two, "from two")
    header, _, rest = theirs.read_text(encoding="utf-8").partition("\n")
    record = json.loads(header) | {"note": "p" * 70_000}
    theirs.write_bytes((json.dumps(record) + "\n" + rest).encode("utf-8"))
    trashed = session_archive.move(theirs, "trash", root=twins.root)
    assert await twins.run(twins.one, "empty-trash", "--yes") == 1
    said = capsys.readouterr()
    assert said.out.startswith("Deleted 0 session(s), "), said.out
    why = "its first line cannot be read: it is longer than 64 KiB"
    assert said.err == f"Error: not deleted: {trashed}: {why}\n"
    assert trashed.is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes in a folder are POSIX")
async def test_empty_trash_does_not_wait_on_a_pipe_in_the_trash(
    twins: _Twins, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on 42c7d9ac: counting the neighbour's sessions opened it, and opening a pipe waits
    until something writes to it. 0.1.3 returned at once."""

    mine = await twins.add(twins.one, "mine")
    assert await twins.run(twins.one, "remove", str(mine)) == 0
    pipe = twins.place("trash") / "x.jsonl"
    if sys.platform != "win32":
        os.mkfifo(pipe)
    waited, over = threading.Event(), threading.Event()

    def end_every_wait() -> None:
        while not over.wait(1):
            if sys.platform != "win32":
                with contextlib.suppress(OSError):  # ENXIO: nobody has it open to read
                    os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
                    waited.set()

    writer = threading.Thread(target=end_every_wait)
    writer.start()
    try:
        assert await twins.run(twins.one, "empty-trash", "--yes") == 0
    finally:
        over.set()
        writer.join()
    assert not waited.is_set(), "the command opened the pipe and waited for a writer"
    assert "Deleted 1 session(s)" in capsys.readouterr().out
    assert os.path.lexists(pipe)  # no session, and nothing of aelix's


async def test_empty_trash_deletes_a_file_that_names_no_directory(twins: _Twins) -> None:
    """As before #957: a damaged first line is nobody else's."""

    mine = await twins.add(twins.one, "from one")
    trashed = session_archive.move(mine, "trash", root=twins.root)
    trashed.write_bytes(b"not a header\n")
    listed = session_archive.trash_contents(twins.root, str(twins.one))
    assert session_archive.empty_trash(twins.root, str(twins.one), listed).sessions == 1
    assert not trashed.exists()


async def test_a_move_without_a_directory_moves_what_it_is_given(twins: _Twins) -> None:
    theirs = await twins.add(twins.two, "from two")
    with pytest.raises(SessionMoveError, match="which shares this folder"):
        session_archive.move(theirs, "archive", root=twins.root, cwd=str(twins.one))
    assert theirs.is_file()
    assert session_archive.move(theirs, "archive", root=twins.root).is_file()


# === launching ================================================================


async def test_the_resume_menu_lists_this_directorys_only(
    twins: _Twins, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: ``[1]`` was the neighbour's, newer session."""

    mine = await twins.add(twins.one, "from one", days_ago=1)
    await twins.add(twins.two, "from two")
    monkeypatch.setattr(entry, "_read_resume_line", lambda: "1")
    session = await entry._resume_session_startup(
        Args(resume=True), twins.repo, LocalFileSystem(), str(twins.one)
    )
    menu = capsys.readouterr().err
    assert "from one" in menu and "from two" not in menu, menu
    assert (await session.get_metadata()).path == str(mine)


async def test_a_prefix_is_this_directorys_before_the_neighbours(twins: _Twins) -> None:
    """The neighbour's is "anywhere", though its file is in this directory's folder."""

    mine = await twins.add(twins.one, "from one", id="1111aaaa", days_ago=1)
    theirs = await twins.add(twins.two, "from two", id="1111bbbb")

    async def named(arg: str) -> str:
        meta = await entry._resolve_session_metadata(
            twins.repo, LocalFileSystem(), arg, str(twins.one)
        )
        assert meta is not None
        return meta.path

    assert await named("1111") == str(mine)  # FAILS on b0e5f241: the neighbour's, newer
    assert await named("1111b") == str(theirs)


@pytest.mark.parametrize("own", [True, False], ids=["with-one-of-its-own", "with-none"])
async def test_continue_never_opens_the_neighbours(
    twins: _Twins, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """FAILS on b0e5f241 both ways: ``-c`` opened the neighbour's newer session.

    With none of its own, ``-c`` starts a new one, as in a directory with no sessions.
    """

    mine = await twins.add(twins.one, "from one", days_ago=1) if own else None
    theirs = await twins.add(twins.two, "from two")
    opened: list[str] = []
    real = JsonlSessionRepo.open

    async def spy(self, metadata, **kw):  # type: ignore[no-untyped-def]
        opened.append(metadata.path)
        return await real(self, metadata, **kw)

    monkeypatch.setattr(JsonlSessionRepo, "open", spy)
    monkeypatch.setattr(sys.stdin, "read", lambda: "", raising=False)
    sandbox_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(twins.one)
    code = await entry._async_main(["-c", "-p", "--offline", "--session-dir", str(twins.root)])
    assert code in (0, 1)  # no model: the session is chosen before that is known
    files = {str(p) for p in twins.root.rglob("*.jsonl")}
    if mine is not None:
        assert set(opened) == {str(mine)}
        assert files == {str(mine), str(theirs)}
    else:
        assert str(theirs) not in opened
        [new] = files - {str(theirs)}
        assert json.loads(Path(new).read_text(encoding="utf-8").splitlines()[0])["cwd"] == str(
            twins.one
        )


# === the list cache ===========================================================


async def test_the_list_cache_brings_no_neighbours_row_back(twins: _Twins) -> None:
    """One cache file serves the folder (ADR-0328): each directory reads its own rows of it."""

    mine = await twins.add(twins.one, "from one")
    theirs = await twins.add(twins.two, "from two")
    cache = mine.parent / ".aelix-list-cache.json"

    async def rows(cwd: Path) -> list[str]:
        session_labels._FACTS.clear()  # what a new process starts with
        listed = await twins.repo.list(JsonlSessionListOptions(cwd=str(cwd)))
        kept = session_labels.by_recent_activity(session_labels.with_conversation(listed))
        return [session_labels.session_choice_label(m, time.time()).split()[-1] for m in kept]

    assert await rows(twins.one) == ["one"]
    assert await rows(twins.two) == ["two"]
    both = cache.read_bytes()
    assert set(json.loads(both)["files"]) == {mine.name, theirs.name}
    assert await rows(twins.one) == ["one"]  # FAILS on b0e5f241: both rows, from the cache
    assert await rows(twins.two) == ["two"]
    assert cache.read_bytes() == both  # and neither listing drops the other's entry
