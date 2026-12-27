"""#956 — ``-r <id>``, ``--session <id>`` and ``--fork <id>`` resolve like ``aelix sessions``.

On b0e5f241 (0.1.3) the launch flags took the newest session whose id was, or merely
started with, what was typed: a longer id made later won over the exact one, and a
prefix of several opened the newest of them unasked. ``aelix sessions`` already took
the exact id first and refused a prefix of several. Both now ask
``cli/session_lookup`` (ADR-0330): the exact id in this directory, then anywhere, then
the start of one here, then anywhere; the first list with a match decides, and more
than one match there is refused, before any session is opened or made.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aelix_agent_core.session import jsonl_repo
from aelix_agent_core.session.fs import FileInfo, LocalFileSystem
from aelix_agent_core.session.jsonl_repo import JsonlSessionCreateOptions, JsonlSessionRepo
from aelix_agent_core.session.storage import SessionError
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import entry
from aelix_coding_agent.cli.args import Args
from aelix_coding_agent.cli.session_lookup import AmbiguousSessionId, find_by_id
from aelix_coding_agent.cli.sessions_command import run_sessions_command

from tests.env_sandbox import sandbox_home

A = "1111aaaa-0000-4000-8000-000000000001"
B = "1111bbbb-0000-4000-8000-000000000002"


class _PipedStdin:
    def isatty(self) -> bool:
        return False

    def read(self) -> str:
        return ""


class _Sessions:
    """A root whose sessions are made in order, each a day newer than the last."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "sroot"
        self.repo = JsonlSessionRepo(fs=LocalFileSystem(), sessions_root=str(self.root))
        self.here = tmp_path / "here"
        self.there = tmp_path / "there"
        self.here.mkdir()
        self.there.mkdir()
        self._day = 0

    async def add(self, session_id: str, cwd: Path) -> Path:
        session = await self.repo.create(JsonlSessionCreateOptions(cwd=str(cwd), id=session_id))
        await session.append_message(UserMessage(content=[TextContent(text=f"in {cwd.name}")]))
        await session.append_message(AssistantMessage(content=[TextContent(text="ok")]))
        path = Path((await session.get_metadata()).path)
        self._day += 1
        header, _, rest = path.read_text(encoding="utf-8").partition("\n")
        record = json.loads(header) | {"timestamp": f"2026-12-{self._day:02d}T00:00:00.000Z"}
        path.write_bytes((json.dumps(record) + "\n" + rest).encode("utf-8"))
        return path

    async def resolve(self, arg: str) -> str | None:
        meta = await entry._resolve_session_metadata(
            self.repo, LocalFileSystem(), arg, str(self.here)
        )
        return meta.path if meta is not None else None

    def on(self, disk: _Disk) -> _Disk:
        self.repo = JsonlSessionRepo(fs=disk, sessions_root=str(self.root))
        return disk

    def files(self) -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(self.root.rglob("*.jsonl"))}


@pytest.fixture
def sessions(tmp_path: Path) -> _Sessions:
    return _Sessions(tmp_path)


# === the order ================================================================


async def test_the_exact_id_is_taken_over_a_newer_longer_one(sessions: _Sessions) -> None:
    """FAILS on b0e5f241: ``abc`` opened ``abcdef``, made a day later."""

    exact = await sessions.add("abc", sessions.here)
    await sessions.add("abcdef", sessions.here)
    assert await sessions.resolve("abc") == str(exact)


async def test_the_exact_id_elsewhere_is_taken_over_a_longer_one_here(sessions: _Sessions) -> None:
    """FAILS on b0e5f241: this directory's ``abcdef`` hid the exact ``abc`` elsewhere."""

    exact = await sessions.add("abc", sessions.there)
    await sessions.add("abcdef", sessions.here)
    assert await sessions.resolve("abc") == str(exact)


async def test_the_exact_id_here_is_taken_over_its_copy_elsewhere(sessions: _Sessions) -> None:
    mine = await sessions.add("abc", sessions.here)
    await sessions.add("abc", sessions.there)
    assert await sessions.resolve("abc") == str(mine)


async def test_a_prefix_here_is_taken_over_one_elsewhere(sessions: _Sessions) -> None:
    mine = await sessions.add(A, sessions.here)
    await sessions.add(B, sessions.there)
    assert await sessions.resolve("1111") == str(mine)


async def test_a_prefix_only_another_directory_has_is_found_there(sessions: _Sessions) -> None:
    await sessions.add("9999", sessions.here)
    other = await sessions.add(A, sessions.there)
    assert await sessions.resolve("1111") == str(other)


@pytest.mark.parametrize("arg", ["2222", "", "111-", "1111A", "aaaa-0000"])
async def test_an_id_that_names_nothing_is_none(sessions: _Sessions, arg: str) -> None:
    """The empty id FAILS on b0e5f241: it starts every id, and opened the newest session."""

    await sessions.add(A, sessions.here)
    assert await sessions.resolve(arg) is None


async def test_the_exact_id_here_reads_no_other_folder(
    sessions: _Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = await sessions.add(A, sessions.here)
    await sessions.add(B, sessions.there)
    read: list[str] = []
    real = LocalFileSystem.list_dir

    async def spy(self: LocalFileSystem, path: str) -> list[FileInfo]:
        read.append(path)
        return await real(self, path)

    monkeypatch.setattr(LocalFileSystem, "list_dir", spy)
    assert await sessions.resolve(A) == str(mine)
    assert read == [str(mine.parent)]


# === what cannot be read ======================================================


class _Disk(LocalFileSystem):
    """Refuses ``denied``; ``lost`` goes between the listing of its folder and its read.

    Lists by name, or ``backwards``: a real disk's order is its own.
    """

    denied: Path | None = None
    lost: Path | None = None
    backwards = False

    def _ask(self, path: str) -> None:
        if self.denied is not None and Path(path) == self.denied:
            raise PermissionError(errno.EACCES, "Permission denied", path)

    async def list_dir(self, path: str) -> list[FileInfo]:
        self._ask(path)
        listed = await super().list_dir(path)
        return sorted(listed, key=lambda child: child.name, reverse=self.backwards)

    async def read_text_lines(self, path: str, **kw: Any) -> list[str]:
        self._ask(path)
        if self.lost is not None and Path(path) == self.lost:
            self.lost.unlink()
        return await super().read_text_lines(path, **kw)


_UNREADABLE = [
    "a folder without permission", "a file without permission", "a dangling link",
    "a header that is not UTF-8", "a file that vanished", "a folder that vanished",
    "the sessions root without permission",
]


async def _unreadable(sessions: _Sessions, what: str, cwd: Path) -> _Disk:
    """Put one thing that cannot be read among ``cwd``'s sessions."""

    path = await sessions.add("9999", cwd)
    disk = sessions.on(_Disk())
    if what == "a folder without permission":
        disk.denied = path.parent
    elif what == "a file without permission":
        disk.denied = path
    elif what == "the sessions root without permission":
        disk.denied = sessions.root
    elif what == "a dangling link":
        path.unlink()
        try:
            path.symlink_to(sessions.root / "nowhere.jsonl")
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"no symbolic links here: {exc}")
    elif what == "a header that is not UTF-8":
        path.write_bytes(path.read_bytes().replace(b'"cwd"', b'"caf\xe9"', 1))
    elif what == "a file that vanished":
        disk.lost = path
    else:
        real = disk.list_dir

        async def gone(folder: str) -> list[FileInfo]:
            if Path(folder) == path.parent:
                shutil.rmtree(folder)
            return await real(folder)

        disk.list_dir = gone  # type: ignore[method-assign]
    return disk


@pytest.mark.parametrize("what", _UNREADABLE)
async def test_a_prefix_here_opens_whatever_cannot_be_read_elsewhere(
    sessions: _Sessions, what: str
) -> None:
    """FAILS on 49bf0d4a: the listing of every folder raised; 0.1.3 opened the session."""

    mine = await sessions.add(A, sessions.here)
    await _unreadable(sessions, what, sessions.there)
    assert await sessions.resolve("1111") == str(mine)


@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("what", ["a header that is not UTF-8", "a folder without permission"])
async def test_an_id_elsewhere_is_found_beside_what_cannot_be_read(
    sessions: _Sessions, what: str, backwards: bool
) -> None:
    """In another folder, and in the same one beside a file; whichever is listed first."""

    beside = await sessions.add(A, sessions.there)
    (third := sessions.here.with_name("third")).mkdir()
    other = await sessions.add("7777", third)
    (await _unreadable(sessions, what, sessions.there)).backwards = backwards
    assert await sessions.resolve("77") == str(other)
    if what == "a header that is not UTF-8":
        for arg in (A, "1111"):
            assert await sessions.resolve(arg) == str(beside)


@pytest.mark.parametrize("what", _UNREADABLE)
@pytest.mark.parametrize("flag", ["session", "fork"])
async def test_an_id_that_names_nothing_says_how_much_was_not_read(
    sessions: _Sessions, what: str, flag: str
) -> None:
    """FAILS on 49bf0d4a: the error was the one unreadable thing's, whatever was asked for."""

    await sessions.add(A, sessions.here)
    await _unreadable(sessions, what, sessions.there)
    args = Args(session="2222") if flag == "session" else Args(fork="2222")
    with pytest.raises(SessionError) as refused:
        await entry._build_session(args, sessions.repo, LocalFileSystem(), str(sessions.here))
    assert str(refused.value) == (
        f"No session matching --{flag} '2222';"
        " 1 session file(s) or folder(s) could not be read"
    )
    assert refused.value.code == "not_found"


@pytest.mark.skipif(sys.platform == "win32", reason="named pipes in a folder are POSIX")
@pytest.mark.parametrize("linked", [False, True])
async def test_a_pipe_elsewhere_is_passed_over_and_counted(
    sessions: _Sessions, linked: bool
) -> None:
    """FAILS on b20e9a46: opening a pipe waits until something writes to it, so ``aelix -r
    <prefix>`` said nothing and never came back. On 0.1.3 only an id that named nothing here did."""

    mine = await sessions.add(A, sessions.here)
    path = await sessions.add("9999", sessions.there)
    path.unlink()
    pipe = path.with_name("pipe") if linked else path
    if sys.platform != "win32":
        os.mkfifo(pipe)
    if linked:
        path.symlink_to(pipe)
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
        opened = await sessions.resolve("1111")
        with pytest.raises(SessionError) as refused:
            await entry._build_session(
                Args(session="2222"), sessions.repo, LocalFileSystem(), str(sessions.here)
            )
    finally:
        over.set()
        writer.join()
    assert not waited.is_set(), "the lookup opened the pipe and waited for a writer"
    assert opened == str(mine)
    assert str(refused.value).endswith("; 1 session file(s) or folder(s) could not be read")


async def test_a_session_file_that_is_a_link_is_still_found_elsewhere(sessions: _Sessions) -> None:
    """What a link leads to decides whether it is read, as before."""

    path = await sessions.add("7777", sessions.there)
    kept = path.rename(sessions.root.with_name("kept.jsonl"))
    try:
        path.symlink_to(kept)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"no symbolic links here: {exc}")
    assert await sessions.resolve("77") == str(path)


@pytest.mark.skipif(sys.platform == "win32", reason="devices in a folder are POSIX")
async def test_a_link_to_a_device_elsewhere_is_counted(sessions: _Sessions) -> None:
    """Not only pipes: ``/dev/zero`` would be read for ever, and the null device says nothing."""

    mine = await sessions.add(A, sessions.here)
    path = await sessions.add("9999", sessions.there)
    path.unlink()
    path.symlink_to(os.devnull)
    unreadable: list[str] = []
    assert await sessions.resolve("1111") == str(mine)
    await sessions.repo.list_readable(unreadable)
    assert unreadable == [str(path)]


def test_a_name_this_disk_cannot_have_is_the_file_systems_to_read() -> None:
    assert not jsonl_repo._is_no_regular_file("a\0b.jsonl")


class _Mapped(LocalFileSystem):
    """A host's file system: ``/virtual/...``, which this disk does not have, is ``real``."""

    def __init__(self, real: Path) -> None:
        super().__init__()
        self.real = str(real)

    def _at(self, path: str) -> str:
        return path.replace("/virtual", self.real, 1)

    async def exists(self, path: str) -> bool:
        return await super().exists(self._at(path))

    async def list_dir(self, path: str) -> list[FileInfo]:
        listed = await super().list_dir(self._at(path))
        return [replace(child, path=child.path.replace(self.real, "/virtual", 1)) for child in listed]

    async def read_text_lines(self, path: str, **kw: Any) -> list[str]:
        return await super().read_text_lines(self._at(path), **kw)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")
async def test_a_file_this_disk_does_not_have_is_the_file_systems_to_read(sessions: _Sessions) -> None:
    """The look at what kind of file it is asks this disk, and a host's need not be on it."""

    await sessions.add(A, sessions.there)
    unreadable: list[str] = []
    repo = JsonlSessionRepo(fs=_Mapped(sessions.root), sessions_root="/virtual")
    assert [meta.id for meta in await repo.list_readable(unreadable)] == [A]
    assert unreadable == []


async def test_what_can_be_read_and_is_no_session_is_not_counted(sessions: _Sessions) -> None:
    path = await sessions.add(A, sessions.there)
    path.with_name("note.jsonl").write_bytes(b"not a session\n")
    path.with_name("note.txt").write_bytes(b"\xff\n")
    path.with_name("folder.jsonl").mkdir()
    with pytest.raises(SessionError) as refused:
        await entry._build_session(
            Args(fork="2222"), sessions.repo, LocalFileSystem(), str(sessions.here)
        )
    assert str(refused.value) == "No session matching --fork '2222'"


async def test_this_directorys_own_listing_still_says_what_it_cannot_read(
    sessions: _Sessions,
) -> None:
    """As on b0e5f241; and so does a listing of every folder, for whoever else asks for one."""

    await sessions.add(A, sessions.here)
    await _unreadable(sessions, "a file without permission", sessions.here)
    with pytest.raises(SessionError, match="Failed to read session header"):
        await sessions.resolve("1111")
    with pytest.raises(SessionError, match="Failed to read session header"):
        await sessions.repo.list()


async def test_a_launch_opens_a_prefix_here_and_counts_what_it_could_not_read(
    sessions: _Sessions,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """FAILS on 49bf0d4a: ``UnicodeDecodeError`` out of the launch, for both ids."""

    mine = await sessions.add(A, sessions.here)
    for name in ("9999", "8888"):
        bad = await sessions.add(name, sessions.there)
        bad.write_bytes(b"\xff\xfe\n")
    opened: list[str] = []
    real = JsonlSessionRepo.open

    async def spy(self: JsonlSessionRepo, metadata: Any, **kw: Any) -> Any:
        opened.append(metadata.path)
        return await real(self, metadata, **kw)

    monkeypatch.setattr(JsonlSessionRepo, "open", spy)
    monkeypatch.setattr(sys, "stdin", _PipedStdin())
    sandbox_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(sessions.here)
    argv = ["--print", "--offline", "--session-dir", str(sessions.root)]

    assert await entry._async_main(["-r", "1111", *argv]) in (0, 1)  # no model to answer with
    said = capsys.readouterr().err
    assert set(opened) == {str(mine)} and "could not be read" not in said, said
    assert await entry._async_main(["-r", "2222", *argv]) == 1
    assert capsys.readouterr().err == (
        "Error: No session matching --resume '2222';"
        " 2 session file(s) or folder(s) could not be read\n"
    )


# === refused ==================================================================


async def test_a_prefix_of_several_here_is_refused_and_not_looked_for_elsewhere(
    sessions: _Sessions,
) -> None:
    """FAILS on b0e5f241: ``1111`` opened ``1111bbbb…``, the newest."""

    await sessions.add(A, sessions.here)
    await sessions.add(B, sessions.here)
    await sessions.add("1111cccc", sessions.there)
    with pytest.raises(AmbiguousSessionId) as refused:
        await sessions.resolve("1111")
    assert str(refused.value) == f"'1111' names 2 sessions: {B}, {A}; give more of the id"
    assert isinstance(refused.value, SessionError)  # what a launch reports and exits 1 on


@pytest.mark.parametrize("backwards", [False, True])
async def test_a_prefix_of_several_elsewhere_is_refused(
    sessions: _Sessions, backwards: bool
) -> None:
    """The newest is named first, whatever order the disk lists them in."""

    await sessions.add(A, sessions.there)
    await sessions.add(B, sessions.there)
    sessions.on(_Disk()).backwards = backwards
    with pytest.raises(AmbiguousSessionId, match=f"names 2 sessions: {B}, {A};"):
        await sessions.resolve("1111")


async def test_two_copies_of_one_session_are_refused_by_path(sessions: _Sessions) -> None:
    """More of the id cannot tell copies apart; ``--session <path>`` can."""

    first = await sessions.add(A, sessions.here)
    copy = first.with_name("backup.jsonl")
    shutil.copy(first, copy)
    for token in (A, "1111"):
        with pytest.raises(AmbiguousSessionId) as refused:
            await sessions.resolve(token)
        said = str(refused.value)
        assert str(first) in said and str(copy) in said, said
        assert said.endswith("; give the path of the one you mean"), said
    assert await sessions.resolve(str(copy)) == str(copy)


def test_a_refusal_names_five_and_says_there_are_more() -> None:
    many = [SimpleNamespace(id=f"ab{i}\x1b[31m", path=f"/s/{i}.jsonl") for i in range(6)]
    with pytest.raises(AmbiguousSessionId) as refused:
        find_by_id("ab", many)
    said = str(refused.value)
    assert said.startswith("'ab' names 6 sessions: ab0") and "ab4" in said, said
    assert "ab5" not in said and ", …; give more of the id" in said, said
    assert "\x1b" not in said  # an id is text from a file's first line
    with pytest.raises(AmbiguousSessionId) as refused:
        find_by_id("ab", many[:5])
    assert "…" not in str(refused.value)


@pytest.mark.parametrize("flag", ["--session", "--resume", "-r", "--fork"])
async def test_an_ambiguous_launch_exits_1_and_opens_or_makes_nothing(
    sessions: _Sessions,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    """FAILS on b0e5f241: the newest was opened (forked, for ``--fork``)."""

    await sessions.add(A, sessions.here)
    await sessions.add(B, sessions.here)
    before = sessions.files()
    touched: list[str] = []
    for name in ("open", "create", "fork_from"):
        real = getattr(JsonlSessionRepo, name)

        def spy(self, *a, _real=real, _name=name, **k):  # type: ignore[no-untyped-def]
            touched.append(_name)
            return _real(self, *a, **k)

        monkeypatch.setattr(JsonlSessionRepo, name, spy)
    monkeypatch.setattr(sys, "stdin", _PipedStdin())
    sandbox_home(monkeypatch, tmp_path / "home")
    monkeypatch.chdir(sessions.here)

    code = await entry._async_main(
        [flag, "1111", "--print", "--offline", "--session-dir", str(sessions.root)]
    )

    err = capsys.readouterr().err
    assert code == 1, err
    assert f"Error: '1111' names 2 sessions: {B}, {A}; give more of the id" in err
    assert touched == []
    assert sessions.files() == before


async def test_fork_takes_the_exact_id(sessions: _Sessions) -> None:
    """FAILS on b0e5f241: the fork's parent was ``abcdef``."""

    exact = await sessions.add("abc", sessions.here)
    await sessions.add("abcdef", sessions.here)
    fork = await entry._build_session(
        Args(fork="abc"), sessions.repo, LocalFileSystem(), str(sessions.here)
    )
    assert (await fork.get_metadata()).parent_session_path == str(exact)


# === aelix sessions asks the same function ====================================


async def test_aelix_sessions_refuses_with_the_same_words(
    sessions: _Sessions, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first = await sessions.add(A, sessions.here)
    await sessions.add(B, sessions.here)
    shutil.copy(first, first.with_name("backup.jsonl"))
    monkeypatch.chdir(sessions.here)
    root = ["--session-dir", str(sessions.root)]

    assert await run_sessions_command(["archive", "1111b", *root]) == 0
    capsys.readouterr()
    assert await run_sessions_command(["archive", A, *root]) == 1
    said = capsys.readouterr().err
    assert f"'{A}' names 2 sessions: " in said, said
    assert "backup.jsonl" in said and "give the path of the one you mean" in said, said
    assert await run_sessions_command(["archive", "", *root]) == 1
    assert "no session '' here" in capsys.readouterr().err
