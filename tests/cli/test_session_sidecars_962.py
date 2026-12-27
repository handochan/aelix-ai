"""#962 — no writer-lock sidecar is left in ``.archive/`` or ``.trash/`` without its session.

A move holds the target's writer lock while it checks, and the lock is a file beside
the session, ``<name>.jsonl.lock``. On b0e5f241 (0.1.3) a refused move left that file
for a session that never arrived; ``restore`` left one for the session that had gone;
and ``empty-trash`` said "The trash is empty" over them. The folder itself is
``empty-trash``'s to remove, never a move's: another process may have made it a moment
ago and not have its lock file in it yet (fix round 1).

A sidecar goes while its lock is HELD, never after the release: a process that takes
the lock in between would hold a file no later one finds
(``test_the_sidecar_goes_before_the_release``). That is safe with filelock 3.30.0 on,
measured; an older one is left to do as it did in 0.1.3
(``session_archive._sidecars_removable``). In the sessions' own folder a sidecar is
never removed (ADR-0330).
"""

from __future__ import annotations

import errno
import os
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.session.jsonl_repo import JsonlSessionCreateOptions, JsonlSessionRepo
from aelix_agent_core.session.session_lock import SessionWriterLock, lock_path_for
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import session_archive, sessions_command
from aelix_coding_agent.cli.session_archive import Emptied, Place, SessionMoveError
from aelix_coding_agent.cli.session_index import CACHE_NAME
from aelix_coding_agent.cli.sessions_command import run_sessions_command

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="filelock removes the lock file on release on Windows"
)


class _Project:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path.resolve() / "sroot"
        self.cwd = tmp_path.resolve() / "proj"
        self.cwd.mkdir()
        self.repo = JsonlSessionRepo(sessions_root=str(self.root))

    async def add(self, text: str = "a prompt") -> Path:
        session = await self.repo.create(JsonlSessionCreateOptions(cwd=str(self.cwd)))
        await session.append_message(UserMessage(content=[TextContent(text=text)]))
        await session.append_message(AssistantMessage(content=[TextContent(text="ok")]))
        return Path((await session.get_metadata()).path)

    def left(self, place: str) -> list[str]:
        """Everything under ``.archive`` or ``.trash``, the project's folder included."""

        base = self.root / f".{place}"
        return sorted(str(p.relative_to(base).as_posix()) for p in base.rglob("*"))

    def folder(self, place: str) -> Path:
        """The project's folder under ``.archive`` or ``.trash``."""

        return self.root / f".{place}" / session_archive._encode_cwd(str(self.cwd))

    def move(self, path: Path, to: Place) -> Path:
        return session_archive.move(path, to, root=self.root)

    def empty(self) -> Emptied:
        listed = session_archive.trash_contents(self.root, str(self.cwd))
        return session_archive.empty_trash(self.root, str(self.cwd), listed)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Project:
    made = _Project(tmp_path)
    monkeypatch.chdir(made.cwd)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    return made


def _refuse_renames(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(_src: object, _dst: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(session_archive.os, "rename", refused)


# === moves ====================================================================


@pytest.mark.parametrize("place", ["archive", "trash"])
async def test_a_refused_move_leaves_no_lock_file(
    project: _Project, monkeypatch: pytest.MonkeyPatch, place: Place
) -> None:
    """FAILS on b0e5f241: an empty ``<name>.jsonl.lock`` in the folder."""

    path = await project.add()
    with monkeypatch.context() as patched:
        _refuse_renames(patched)
        with pytest.raises(SessionMoveError, match="Permission denied"):
            project.move(path, place)
    assert project.left(place) == [project.folder(place).name]
    assert path.is_file()
    assert project.move(path, place).is_file()  # and nothing is in the way of the next


@pytest.mark.parametrize("place", ["archive", "trash"])
async def test_a_restore_leaves_no_lock_file(project: _Project, place: Place) -> None:
    """FAILS on b0e5f241: the sidecar of the session that had gone."""

    path = await project.add()
    moved = project.move(path, place)
    (moved.parent / CACHE_NAME).write_bytes(b"{}")
    assert project.move(moved, "sessions") == path
    folder = project.folder(place).name
    assert project.left(place) == [folder, f"{folder}/{CACHE_NAME}"]


async def test_archived_to_the_trash_leaves_no_lock_file_in_the_archive(project: _Project) -> None:
    archived = project.move(await project.add(), "archive")
    trashed = project.move(archived, "trash")
    assert project.left("archive") == [project.folder("archive").name]
    assert trashed.is_file()


async def test_a_restore_leaves_the_other_sessions_alone(project: _Project) -> None:
    first = project.move(await project.add(), "archive")
    second = project.move(await project.add(), "archive")
    project.move(first, "sessions")
    kept = {second.parent.name, f"{second.parent.name}/{second.name}"}
    lock = {f"{second.parent.name}/{second.name}.lock"}
    assert set(project.left("archive")) - lock == kept


async def test_a_move_refused_by_a_folder_of_that_name_leaves_the_folder(project: _Project) -> None:
    path = await project.add()
    folder = project.root / ".archive" / path.parent.name
    (folder / path.stem).mkdir(parents=True)
    (folder / path.stem / "child.jsonl").write_bytes(b"{}\n")
    with pytest.raises(SessionMoveError, match="already exists"):
        project.move(path, "archive")
    assert project.left("archive") == [
        folder.name,
        f"{folder.name}/{path.stem}",
        f"{folder.name}/{path.stem}/child.jsonl",
    ]


async def test_a_file_left_behind_by_a_split_move_keeps_no_sidecar(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session went, its delegated agents' folder did not: no session is at the old path."""

    archived = project.move(await project.add(), "archive")
    archived.with_suffix("").mkdir()
    (archived.with_suffix("") / "note.txt").write_bytes(b"x")
    real = os.rename
    calls: list[object] = []

    def only_the_first(src: object, dst: object) -> None:
        calls.append(src)
        if len(calls) > 1:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)  # type: ignore[arg-type]

    with monkeypatch.context() as patched:
        patched.setattr(session_archive.os, "rename", only_the_first)
        with pytest.raises(session_archive.SessionSplitError):
            project.move(archived, "sessions")
    assert not Path(lock_path_for(str(archived))).exists()
    assert (archived.with_suffix("") / "note.txt").is_file()


async def test_no_sidecar_in_the_sessions_own_folder_is_removed(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked of this module, not of the disk: whether filelock leaves the file has changed
    twice (ADR-0244), so no test here says it is there after a release."""

    dropped: list[Path] = []
    real = session_archive._drop_sidecar

    def spy(lock: SessionWriterLock) -> None:
        dropped.append(Path(lock.lock_path))
        real(lock)

    monkeypatch.setattr(session_archive, "_drop_sidecar", spy)
    path = await project.add()
    archived = project.move(path, "archive")
    assert dropped == []  # its session has gone from there, and the sidecar is left
    project.move(archived, "sessions")
    assert dropped == [Path(lock_path_for(str(archived)))]


async def test_a_sidecar_another_process_holds_is_not_taken_away(project: _Project) -> None:
    path = await project.add()
    target = project.root / ".archive" / path.parent.name / path.name
    target.parent.mkdir(parents=True)
    holder = SessionWriterLock(str(target))
    assert holder.try_acquire()
    try:
        with pytest.raises(SessionMoveError, match="open in another aelix process"):
            project.move(path, "archive")
        assert not SessionWriterLock(str(target)).try_acquire()  # still the holder's
        assert Path(holder.lock_path).is_file()
    finally:
        holder.release()


# --- the target's folder, and empty-trash in another process ------------------
# ``empty-trash`` removes the trash folder when nothing is in it, and a move there has
# to make the folder and then put its lock file in it. Each test takes the folder away
# at one of the points in between, where a second process can (fix round 1).


class _Away:
    """Takes ``folder`` away as another process would, the first ``times`` it is asked to.

    With ``back``, a third process has made it again before anybody looks.
    """

    def __init__(self, folder: Path, times: int, back: bool = False) -> None:
        self.folder = folder
        self.times = times
        self.back = back
        self.done = 0

    def __call__(self) -> bool:
        if self.done == self.times:
            return False
        self.done += 1
        if not self.back:
            self.folder.rmdir()
        return True


def _gone_in_mkdir(monkeypatch: pytest.MonkeyPatch, away: _Away) -> None:
    """``mkdir`` finds the folder, and it is gone when ``pathlib`` looks what is there."""

    real = os.mkdir

    def mkdir(path: Any, *args: Any, **kw: Any) -> None:
        try:
            real(path, *args, **kw)
        except FileExistsError:
            if Path(path) == away.folder:
                away()
            raise

    monkeypatch.setattr(os, "mkdir", mkdir)


def _gone_before_the_lock_file(
    monkeypatch: pytest.MonkeyPatch, away: _Away, answer: int | None
) -> None:
    """filelock has seen the folder, and it is gone when it opens the lock file there.

    ``answer`` is the errno the open gives, or :data:`None` for the disk's own, ENOENT.
    Where the two happen at once macOS gives EINVAL (measured, ``p3_race.py``), which
    no sequence of calls in one process does.
    """

    real = os.open

    def opened(path: Any, *args: Any, **kw: Any) -> int:
        inside = isinstance(path, str) and Path(path).parent == away.folder
        if inside and path.endswith(".lock") and away() and answer is not None:
            raise OSError(answer, os.strerror(answer), path)
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "open", opened)


_POINTS = [
    pytest.param("mkdir", id="mkdir"),
    pytest.param(None, id="lock-file", marks=posix_only),
    pytest.param(errno.EINVAL, id="lock-file-einval", marks=posix_only),
]


def _take_away(
    monkeypatch: pytest.MonkeyPatch,
    folder: Path,
    times: int,
    point: str | int | None,
    back: bool = False,
) -> _Away:
    folder.mkdir(parents=True)
    away = _Away(folder, times, back)
    if point == "mkdir":
        _gone_in_mkdir(monkeypatch, away)
    else:
        assert not isinstance(point, str)
        _gone_before_the_lock_file(monkeypatch, away, point)
    return away


def _held_at_the_rename(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the target's writer lock is held, for each rename of a move."""

    held: list[bool] = []
    real = os.rename

    def rename(src: Any, dst: Any) -> None:
        held.append(not SessionWriterLock(str(dst)).try_acquire())
        real(src, dst)

    monkeypatch.setattr(session_archive.os, "rename", rename)
    return held


@pytest.mark.parametrize("point", _POINTS)
@pytest.mark.parametrize("times", [1, 2])
async def test_a_folder_taken_away_under_a_move_is_made_again(
    project: _Project, monkeypatch: pytest.MonkeyPatch, times: int, point: str | int | None
) -> None:
    """FAILS on 49bf0d4a: ``FileExistsError`` out of ``move``, or a refused move."""

    path = await project.add()
    folder = project.folder("trash")
    with monkeypatch.context() as patched:
        away = _take_away(patched, folder, times, point)
        held = _held_at_the_rename(patched)
        assert project.move(path, "trash") == folder / path.name
    assert away.done == times
    assert held == [True]  # the lock it moved under is a lock


@posix_only
async def test_a_lock_that_is_none_is_not_taken_for_one(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder went and another move made it again: EINVAL, and a folder that is there.

    FAILS on 49bf0d4a: the session was moved with nobody holding the target's lock.
    """

    path = await project.add()
    with monkeypatch.context() as patched:
        away = _take_away(patched, project.folder("trash"), 1, errno.EINVAL, back=True)
        held = _held_at_the_rename(patched)
        assert project.move(path, "trash").is_file()
    assert away.done == 1 and held == [True]


async def test_a_folder_that_went_and_came_back_is_asked_for_again(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gone when ``pathlib`` looks, and made again by another move before this one asks why."""

    path = await project.add()
    folder = project.folder("trash")
    real = Path.is_dir

    def is_dir(self: Path, **kw: Any) -> bool:
        there = real(self, **kw)
        if self == folder and not there:
            os.makedirs(folder)
        return there

    with monkeypatch.context() as patched:
        away = _take_away(patched, folder, 1, "mkdir")
        patched.setattr(Path, "is_dir", is_dir)
        assert project.move(path, "trash").is_file()
    assert away.done == 1


@pytest.mark.parametrize("point", _POINTS)
async def test_a_folder_taken_away_every_time_is_a_refusal(
    project: _Project, monkeypatch: pytest.MonkeyPatch, point: str | int | None
) -> None:
    """FAILS on 49bf0d4a for ``mkdir``: a ``FileExistsError``, which no caller expects."""

    path = await project.add()
    with monkeypatch.context() as patched:
        away = _take_away(patched, project.folder("trash"), 10**6, point)
        with pytest.raises(SessionMoveError) as refused:
            project.move(path, "trash")
    assert away.done == session_archive._FOLDER_TRIES
    cause = refused.value.__cause__  # said with its reason, where the disk gave one
    said = cause.errno if isinstance(cause, OSError) else None
    assert said == {"mkdir": errno.EEXIST, None: errno.ENOENT, errno.EINVAL: None}[point]
    assert path.is_file() and project.left("trash") in ([], [project.folder("trash").name])
    assert str(project.root) not in refused.value.short, refused.value.short


def _tries(monkeypatch: pytest.MonkeyPatch, folder: Path) -> list[Path]:
    """Each time ``folder`` is made; the folder above it is there already."""

    folder.parent.mkdir(exist_ok=True)
    made: list[Path] = []
    real = os.mkdir

    def mkdir(path: Any, *args: Any, **kw: Any) -> None:
        if Path(path) == folder:
            made.append(folder)
        real(path, *args, **kw)

    monkeypatch.setattr(os, "mkdir", mkdir)
    return made


@pytest.mark.parametrize("what", ["a file", "a file above it", "a dangling link", "no permission"])
async def test_a_folder_that_cannot_be_made_is_refused_at_once(
    project: _Project, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """FAILS on 49bf0d4a: an ``OSError`` left ``move``."""

    path = await project.add()
    folder = project.folder("trash")
    if what == "no permission":

        def refused(path: Any, *_args: Any, **_kw: Any) -> None:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), path)

        folder.parent.mkdir()
        monkeypatch.setattr(os, "mkdir", refused)
    made = _tries(monkeypatch, folder)
    if what == "a file above it":
        folder.parent.rmdir()
        folder.parent.write_bytes(b"")
    elif what == "a file":
        folder.write_bytes(b"")
    elif what == "a dangling link":
        try:
            folder.symlink_to(project.root / "nowhere", target_is_directory=True)
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"no symbolic links here: {exc}")
    with pytest.raises(SessionMoveError, match="could not make .*; nothing was moved") as refused:
        project.move(path, "trash")
    assert refused.value.short.startswith("could not make its folder: ")
    assert str(project.root) not in refused.value.short
    assert made == [folder] and path.is_file()


@pytest.mark.parametrize("why", ["permission", "contention"])
async def test_a_target_that_cannot_be_locked_is_refused_at_once(
    project: _Project, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    path = await project.add()
    made = _tries(monkeypatch, project.folder("archive"))

    class _Broken(SessionWriterLock):
        def try_acquire(self) -> bool:
            if ".archive" in self.session_path:
                if why == "permission":
                    self._error = PermissionError(errno.EACCES, "Permission denied")
                return False
            return super().try_acquire()

    monkeypatch.setattr(session_archive, "SessionWriterLock", _Broken)
    said = {
        "permission": "could not take .* writer lock: .*Permission denied",
        "contention": "is open in another aelix process or being moved",
    }
    with pytest.raises(SessionMoveError, match=said[why]):
        project.move(path, "archive")
    assert project.left("archive") == [project.folder("archive").name]
    assert made == [project.folder("archive")]


async def test_where_nothing_can_be_locked_a_move_goes_on(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A filesystem with no file locking says so of the source too (ADR-0244)."""

    path = await project.add()
    made = _tries(monkeypatch, project.folder("trash"))

    class _NoLocking(SessionWriterLock):
        def try_acquire(self) -> bool:
            self._degraded = True
            return True

    monkeypatch.setattr(session_archive, "SessionWriterLock", _NoLocking)
    assert project.move(path, "trash").is_file()
    assert made == [project.folder("trash")]


async def test_a_session_in_a_folder_it_may_not_look_into_is_a_refusal(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 49bf0d4a: ``PermissionError`` out of ``move`` (Python 3.11 to 3.13)."""

    path = await project.add()

    def is_file(self: Path, **_kw: Any) -> bool:
        raise PermissionError(errno.EACCES, "Permission denied", str(self))

    with monkeypatch.context() as patched:
        patched.setattr(Path, "is_file", is_file)
        with pytest.raises(SessionMoveError, match="Permission denied"):
            project.move(path, "archive")
    assert path.is_file()


@pytest.mark.parametrize("how", ["move", "empty-trash"])
async def test_whose_a_session_is_is_asked_with_its_writer_lock_held(
    project: _Project, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Asked before the lock, the file could become a neighbour's in between (#957)."""

    path = await project.add()
    if how == "empty-trash":
        path = project.move(path, "trash")
    held: list[bool] = []
    real = session_archive._refuse_if_neighbours

    def asked(asked_of: Path, cwd: str) -> None:
        held.append(not SessionWriterLock(str(asked_of)).try_acquire())
        real(asked_of, cwd)

    monkeypatch.setattr(session_archive, "_refuse_if_neighbours", asked)
    if how == "move":
        session_archive.move(path, "archive", root=project.root, cwd=str(project.cwd))
    else:
        assert project.empty().sessions == 1
    assert held == [True]


# === the lock =================================================================


@posix_only
@pytest.mark.parametrize("how", ["restore", "empty-trash"])
async def test_the_sidecar_goes_before_the_release(
    project: _Project, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Whoever takes the lock at the release must hold the file the next one finds.

    FAILS on b0e5f241 for ``empty-trash``, which let go and then unlinked: two held it.
    """

    trashed = project.move(await project.add(), "trash")
    waiters: list[SessionWriterLock] = []

    class _Watched(SessionWriterLock):
        def release(self) -> None:
            mine = self.held and self.session_path == str(trashed)
            super().release()
            if mine:
                waiters.append(SessionWriterLock(str(trashed)))
                assert waiters[-1].try_acquire()

    listed = session_archive.trash_contents(project.root, str(project.cwd))
    monkeypatch.setattr(session_archive, "SessionWriterLock", _Watched)
    if how == "restore":
        project.move(trashed, "sessions")
    else:
        session_archive.empty_trash(project.root, str(project.cwd), listed)
    [waiter] = waiters
    third = SessionWriterLock(str(trashed))
    try:
        assert waiter.held
        if session_archive._sidecars_removable():
            assert not third.try_acquire()
    finally:
        third.release()
        waiter.release()


@posix_only
async def test_a_waiter_that_had_opened_the_old_sidecar_does_not_keep_it(
    project: _Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The installed filelock starts over when the file it locked is gone, or nothing is unlinked.

    The waiter opens the sidecar, and only then does the holder remove it and let go;
    a third process must not be able to hold the name beside the waiter.
    """

    import fcntl

    gone = project.root / ".archive" / "f" / "gone.jsonl"
    gone.parent.mkdir(parents=True)
    holder = SessionWriterLock(str(gone))
    assert holder.try_acquire()
    real = fcntl.flock
    pending = [True]

    def between_open_and_lock(fd: int, operation: int) -> None:
        if pending and operation & fcntl.LOCK_EX:
            pending.clear()
            session_archive._drop_sidecar(holder)
            holder.release()
        real(fd, operation)

    monkeypatch.setattr(fcntl, "flock", between_open_and_lock)
    waiter, third = SessionWriterLock(str(gone)), SessionWriterLock(str(gone))
    try:
        assert waiter.try_acquire() and not pending
        assert not third.try_acquire()
    finally:
        third.release()
        waiter.release()


@posix_only
def test_a_process_that_locks_the_new_sidecar_before_the_release_keeps_it(tmp_path: Path) -> None:
    """The installed filelock's release does not unlink the path, or nothing is unlinked here.

    3.20.4 to 3.29.0 did. A later one that does again fails this, and
    ``_sidecars_removable`` then needs an upper bound.
    """

    path = str(tmp_path / "s.jsonl")
    holder, waiter, third = (SessionWriterLock(path) for _ in range(3))
    assert holder.try_acquire()
    session_archive._drop_sidecar(holder)
    try:
        if not session_archive._sidecars_removable():
            assert not waiter.try_acquire()  # the file is there still, and held
            return
        assert waiter.try_acquire()
        holder.release()
        assert not third.try_acquire()
    finally:
        third.release()
        waiter.release()


@pytest.mark.parametrize(
    "version, removable",
    [
        ("3.12.0", False),  # locks a file that is gone
        ("3.20.4", False),  # unlinks the path itself on release
        ("3.29.7", False),
        ("3.30.0", True),
        ("3.100.0", True),
        ("4.0.1", True),
        ("4", False),  # cannot say
        (None, False),
    ],
)
def test_which_filelock_lets_a_sidecar_go(
    monkeypatch: pytest.MonkeyPatch, version: str | None, removable: bool
) -> None:
    def installed(name: str) -> str:
        assert name == "filelock"
        if version is None:
            raise metadata.PackageNotFoundError(name)
        return version

    monkeypatch.setattr(session_archive.metadata, "version", installed)
    ask = session_archive._sidecars_removable.__wrapped__
    monkeypatch.setattr(session_archive.sys, "platform", "linux")
    assert ask() is removable
    monkeypatch.setattr(session_archive.sys, "platform", "win32")
    assert ask() is False


@posix_only
def test_with_an_older_filelock_no_sidecar_is_unlinked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = SessionWriterLock(str(tmp_path / "s.jsonl"))
    assert lock.try_acquire()
    try:
        monkeypatch.setattr(session_archive, "_sidecars_removable", lambda: False)
        session_archive._drop_sidecar(lock)
        assert Path(lock.lock_path).is_file()
        monkeypatch.setattr(session_archive, "_sidecars_removable", lambda: True)
        session_archive._drop_sidecar(lock)
        assert not Path(lock.lock_path).exists()
    finally:
        lock.release()


@posix_only
def test_a_lock_that_holds_nothing_removes_nothing(tmp_path: Path) -> None:
    """A filesystem with no locking: the file there may be another process's marker."""

    lock = SessionWriterLock(str(tmp_path / "s.jsonl"))
    lock._degraded = True
    Path(lock.lock_path).write_bytes(b"")
    session_archive._let_go(lock, tmp_path / "s.jsonl", "archive")
    assert Path(lock.lock_path).is_file()


# === empty-trash ==============================================================


def _orphan(folder: Path, name: str = "2026-12-01T00-00-00-000Z_dead.jsonl.lock") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"")
    return path


async def test_empty_trash_takes_the_sidecars_left_with_no_session(
    project: _Project, capsys: pytest.CaptureFixture[str]
) -> None:
    """FAILS on b0e5f241: "The trash is empty" and the file stayed, with no command to take it."""

    path = await project.add()
    folder = project.root / ".trash" / path.parent.name
    _orphan(folder)
    (folder / CACHE_NAME).write_bytes(b"{}")
    args = ["empty-trash", "--yes", "--session-dir", str(project.root)]
    assert await run_sessions_command(args) == 0
    assert capsys.readouterr().out == f"The trash is empty ({folder}).\n"
    assert project.left("trash") == []

    _orphan(folder)
    trashed = project.move(path, "trash")
    assert await run_sessions_command(args) == 0
    assert capsys.readouterr().out.startswith("Deleted 1 session(s), ")
    assert not trashed.exists() and project.left("trash") == []


async def test_empty_trash_takes_a_folder_with_only_its_list_cache(project: _Project) -> None:
    """What ``sessions list --trash`` leaves once every session there was restored."""

    folder = project.root / ".trash" / (await project.add()).parent.name
    folder.mkdir(parents=True)
    (folder / CACHE_NAME).write_bytes(b"{}")
    assert project.empty() == Emptied(0, 0)
    assert project.left("trash") == []


async def test_empty_trash_leaves_what_is_not_a_left_over_sidecar(project: _Project) -> None:
    path = await project.add()
    folder = project.root / ".trash" / path.parent.name
    held = _orphan(folder, "held.jsonl.lock")
    written = folder / "written.jsonl.lock"
    written.write_bytes(b"not an empty lock file")
    (folder / "a-folder.jsonl.lock").mkdir()
    other = _orphan(folder, "other.lock")
    holder = SessionWriterLock(str(folder / "held.jsonl"))
    assert holder.try_acquire()
    try:
        assert project.empty() == Emptied(0, 0)
        assert held.is_file()
    finally:
        holder.release()
    assert written.is_file() and other.is_file() and (folder / "a-folder.jsonl.lock").is_dir()


async def test_empty_trash_leaves_the_sidecar_of_a_neighbours_session(tmp_path: Path) -> None:
    """Not an orphan: its session is there, only not this directory's (#957)."""

    root = tmp_path.resolve() / "sroot"
    one, two = str(tmp_path.resolve() / "a" / "b-c"), str(tmp_path.resolve() / "a-b" / "c")
    repo = JsonlSessionRepo(sessions_root=str(root))
    session = await repo.create(JsonlSessionCreateOptions(cwd=two))
    theirs = session_archive.move(Path((await session.get_metadata()).path), "trash", root=root)
    sidecar = _orphan(theirs.parent, theirs.name + ".lock")
    orphan = _orphan(theirs.parent)
    assert session_archive.trash_contents(root, one) == []
    assert session_archive.empty_trash(root, one, []) == Emptied(0, 0)
    assert theirs.is_file() and sidecar.is_file() and not orphan.exists()


async def test_empty_trash_takes_no_sidecar_through_a_link(
    project: _Project, tmp_path: Path
) -> None:
    path = await project.add()
    elsewhere = tmp_path / "elsewhere"
    outside = _orphan(elsewhere)
    folder = project.root / ".trash" / path.parent.name
    folder.parent.mkdir(parents=True)
    try:
        folder.symlink_to(elsewhere, target_is_directory=True)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"no symbolic links here: {exc}")
    assert project.empty() == Emptied(0, 0)
    assert outside.is_file() and folder.is_symlink()
    outside.unlink()
    (elsewhere / CACHE_NAME).write_bytes(b"{}")
    assert project.empty() == Emptied(0, 0)
    assert (elsewhere / CACHE_NAME).is_file() and folder.is_symlink()  # nor tidies it


async def test_a_declined_question_takes_nothing(
    project: _Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    trashed = project.move(await project.add(), "trash")
    orphan = _orphan(trashed.parent)
    monkeypatch.setattr(sessions_command, "_confirm", lambda _question, _req: False)
    assert await run_sessions_command(["empty-trash", "--session-dir", str(project.root)]) == 0
    assert "Nothing was deleted." in capsys.readouterr().out
    assert trashed.is_file() and orphan.is_file()


def test_a_folder_with_anything_else_in_it_stays(tmp_path: Path) -> None:
    folder = tmp_path / "f"
    folder.mkdir()
    (folder / CACHE_NAME).write_bytes(b"{}")
    (folder / "note.txt").write_bytes(b"x")
    session_archive._tidy_folder(folder)
    assert sorted(p.name for p in folder.iterdir()) == [CACHE_NAME, "note.txt"]
    (folder / "note.txt").unlink()
    session_archive._tidy_folder(folder)
    assert not folder.exists()
    session_archive._tidy_folder(folder)  # and one that is gone is no error
