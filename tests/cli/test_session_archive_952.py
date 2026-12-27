"""#952 — archive, trash and restore a saved session; empty the trash (ADR-0329).

An archived or trashed session is out of every "pick a recent session" path
(``/resume`` and ``aelix -r`` list the folder ``repo.list(cwd)`` reads, ``-c`` is
``find_most_recent``, ``--resume <id>`` and ``--session <id>`` search
``repo.list`` here and then everywhere), and ``--session <path>`` still opens it.
Only ``empty_trash`` deletes.
"""

from __future__ import annotations

import ast
import errno
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.session.fs import LocalFileSystem
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
)
from aelix_agent_core.session.session_lock import SessionWriterLock, lock_path_for
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import entry, session_archive
from aelix_coding_agent.cli.session_archive import SessionMoveError

_PRODUCT = Path(session_archive.__file__).parent.parent


async def _session(repo: JsonlSessionRepo, cwd: str, text: str) -> str:
    session = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    await session.append_model_change("scripted", "s-1")
    await session.append_message(UserMessage(content=[TextContent(text=text)]))
    await session.append_message(AssistantMessage(content=[TextContent(text="REPLY")]))
    return (await session.get_metadata()).path


async def _setup(tmp_path: Path) -> tuple[JsonlSessionRepo, Path, str, str, str]:
    """A root with two conversations in one folder: ``old`` then ``new``."""

    root = tmp_path / "sessions"
    repo = JsonlSessionRepo(sessions_root=str(root))
    cwd = str(tmp_path / "proj")
    Path(cwd).mkdir()
    old = await _session(repo, cwd, "the older one")
    new = await _session(repo, cwd, "the newer one")
    os.utime(old, (1_700_000_000, 1_700_000_000))  # -c reads mtime: make the order certain
    return repo, root, cwd, old, new


async def _paths(repo: JsonlSessionRepo, cwd: str | None) -> list[str]:
    return [m.path for m in await repo.list(JsonlSessionListOptions(cwd=cwd))]


def _id_of(path: str) -> str:
    return Path(path).stem.split("_", 1)[1]


@pytest.mark.parametrize("place", ["archive", "trash"])
async def test_a_moved_session_is_out_of_every_recent_session_path(
    tmp_path: Path, place: session_archive.Place
) -> None:
    repo, root, cwd, old, new = await _setup(tmp_path)
    fs = LocalFileSystem()
    assert (await repo.find_most_recent(cwd)).path == new  # positive control

    moved = session_archive.move(Path(new), place, root=root)

    folder = Path(new).parent.name
    assert moved == root / f".{place}" / folder / Path(new).name
    assert moved.read_text(encoding="utf-8").count("the newer one") == 1
    assert not Path(new).exists()
    assert await _paths(repo, cwd) == [old]  # /resume and aelix -r
    assert await _paths(repo, None) == [old]  # --resume <id> after this folder
    assert (await repo.find_most_recent(cwd)).path == old  # -c
    assert await entry._resolve_session_metadata(repo, fs, _id_of(new), cwd) is None
    # --session <path> still opens it, and what it opens is the conversation.
    meta = await entry._resolve_session_metadata(repo, fs, str(moved), cwd)
    assert meta is not None and meta.path == str(moved)
    reopened = await repo.open(meta)
    texts = [getattr(e, "message", None) for e in await reopened.get_branch()]
    assert any(m is not None and "the newer one" in str(m.content) for m in texts)


@pytest.mark.parametrize("place", ["archive", "trash"])
async def test_restore_puts_it_back_in_every_path(
    tmp_path: Path, place: session_archive.Place
) -> None:
    repo, root, cwd, old, new = await _setup(tmp_path)
    before = Path(new).read_bytes()
    moved = session_archive.move(Path(new), place, root=root)

    back = session_archive.move(moved, "sessions", root=root)

    assert back == Path(new).resolve()
    assert back.read_bytes() == before
    assert sorted(await _paths(repo, cwd)) == sorted([old, new])
    assert (await repo.find_most_recent(cwd)).path == new


async def test_an_archived_session_moves_on_to_the_trash(tmp_path: Path) -> None:
    repo, root, cwd, _old, new = await _setup(tmp_path)
    archived = session_archive.move(Path(new), "archive", root=root)
    trashed = session_archive.move(archived, "trash", root=root)
    assert trashed.parent.parent == root.resolve() / ".trash"
    assert not archived.exists()


async def test_a_delegated_agents_folder_moves_with_its_session(tmp_path: Path) -> None:
    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    children = Path(new).with_suffix("")
    children.mkdir()
    (children / "child.jsonl").write_bytes(b"{}\n")

    moved = session_archive.move(Path(new), "trash", root=root)

    assert not children.exists()
    assert (moved.with_suffix("") / "child.jsonl").read_bytes() == b"{}\n"
    back = session_archive.move(moved, "sessions", root=root)
    assert (back.with_suffix("") / "child.jsonl").is_file()


async def test_a_session_open_in_another_aelix_is_not_moved(tmp_path: Path) -> None:
    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    holder = SessionWriterLock(new)
    assert holder.try_acquire()
    try:
        with pytest.raises(SessionMoveError, match="open in another aelix process"):
            session_archive.move(Path(new), "archive", root=root)
        assert Path(new).is_file()
        assert not (root / ".archive").exists()
    finally:
        holder.release()
    session_archive.move(Path(new), "archive", root=root)  # and once it is closed, it is


async def test_a_file_already_in_the_target_is_never_overwritten(tmp_path: Path) -> None:
    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    target = root / ".archive" / Path(new).parent.name / Path(new).name
    target.parent.mkdir(parents=True)
    target.write_bytes(b"older copy\n")
    before = Path(new).read_bytes()

    with pytest.raises(SessionMoveError, match="already exists"):
        session_archive.move(Path(new), "archive", root=root)

    assert target.read_bytes() == b"older copy\n"
    assert Path(new).read_bytes() == before


async def test_a_delegated_agents_folder_in_the_target_is_never_overwritten(tmp_path: Path) -> None:
    """The file's name is free in the archive, its delegated agents' folder's is not."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    children = Path(new).with_suffix("")
    children.mkdir()
    (children / "child.jsonl").write_bytes(b"ours\n")
    taken = root / ".archive" / Path(new).parent.name / children.name
    taken.mkdir(parents=True)
    (taken / "child.jsonl").write_bytes(b"theirs\n")

    with pytest.raises(SessionMoveError, match="already exists"):
        session_archive.move(Path(new), "archive", root=root)

    assert Path(new).is_file() and (children / "child.jsonl").read_bytes() == b"ours\n"
    assert (taken / "child.jsonl").read_bytes() == b"theirs\n"
    assert not list((root / ".archive").glob("*/*.jsonl"))


async def test_a_move_the_os_refuses_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to rename a file another program holds open (simulated)."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)

    def refuse(_src: object, _dst: object) -> None:
        raise PermissionError(errno.EACCES, "The process cannot access the file")

    monkeypatch.setattr(session_archive.os, "rename", refuse)
    with pytest.raises(SessionMoveError, match="cannot access the file"):
        session_archive.move(Path(new), "trash", root=root)
    assert Path(new).is_file()
    assert not list((root / ".trash").rglob("*.jsonl"))


async def test_a_refused_folder_move_puts_the_file_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    children = Path(new).with_suffix("")
    children.mkdir()
    real_rename = os.rename

    def refuse_folders(src: object, dst: object) -> None:
        if Path(str(src)).is_dir():
            raise PermissionError(errno.EACCES, "folder in use")
        real_rename(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(session_archive.os, "rename", refuse_folders)
    with pytest.raises(SessionMoveError, match="folder in use"):
        session_archive.move(Path(new), "archive", root=root)
    assert Path(new).is_file() and children.is_dir()
    assert not list((root / ".archive").rglob("*.jsonl"))


async def test_only_a_session_under_the_root_is_moved(tmp_path: Path) -> None:
    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    outside = tmp_path / "elsewhere" / "x.jsonl"
    outside.parent.mkdir()
    outside.write_bytes(b"{}\n")
    loose = root / "loose.jsonl"
    loose.write_bytes(b"{}\n")
    notes = Path(new).with_name("notes.txt")
    notes.write_bytes(b"x")
    stray = root / ".archive" / "stray.jsonl"  # in the archive, but in no project folder
    stray.parent.mkdir()
    stray.write_bytes(b"{}\n")
    for path, why in (
        (outside, "not a session in"),
        (loose, "not a session in"),
        (stray, "not a session in"),
        (notes, "not a session file"),
        (Path(new).parent, "not a session file"),
        (Path(new).with_name("missing.jsonl"), "not a session file"),
    ):
        with pytest.raises(SessionMoveError, match=why):
            session_archive.move(path, "archive", root=root)
    with pytest.raises(SessionMoveError, match="already in the sessions"):
        session_archive.move(Path(new), "sessions", root=root)
    assert outside.is_file() and loose.is_file() and stray.is_file() and Path(new).is_file()


async def test_empty_trash_deletes_the_trash_and_nothing_else(tmp_path: Path) -> None:
    repo, root, cwd, old, new = await _setup(tmp_path)
    third = await _session(repo, cwd, "a third one")
    archived = session_archive.move(Path(old), "archive", root=root)
    trashed = session_archive.move(Path(new), "trash", root=root)
    trashed.with_suffix("").mkdir()
    (trashed.with_suffix("") / "child.jsonl").write_bytes(b"{}\n")
    size = trashed.stat().st_size

    listed = session_archive.trash_contents(root.resolve(), cwd)
    assert listed == [trashed]
    result = session_archive.empty_trash(root.resolve(), cwd, listed)

    assert result == session_archive.Emptied(1, size)
    assert not trashed.exists() and not trashed.with_suffix("").exists()
    assert not Path(lock_path_for(str(trashed))).exists()  # its writer-lock sidecar went too
    assert archived.is_file() and Path(third).is_file()
    assert session_archive.trash_contents(root.resolve(), cwd) == []
    assert session_archive.empty_trash(root.resolve(), cwd, []) == session_archive.Emptied(0, 0)


async def test_empty_trash_leaves_a_session_open_elsewhere(tmp_path: Path) -> None:
    _repo, root, cwd, old, new = await _setup(tmp_path)
    kept = session_archive.move(Path(old), "trash", root=root)
    gone = session_archive.move(Path(new), "trash", root=root)
    holder = SessionWriterLock(str(kept))
    assert holder.try_acquire()
    try:
        result = session_archive.empty_trash(
            root.resolve(), cwd, session_archive.trash_contents(root.resolve(), cwd)
        )
    finally:
        holder.release()
    assert result.sessions == 1
    assert result.left == ((kept, "it is open in another aelix process"),)
    assert kept.is_file() and not gone.exists()


async def test_empty_trash_leaves_a_file_the_os_will_not_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to delete a file another program holds open (simulated)."""

    _repo, root, cwd, old, new = await _setup(tmp_path)
    kept = session_archive.move(Path(old), "trash", root=root)
    gone = session_archive.move(Path(new), "trash", root=root)
    gone_size = gone.stat().st_size
    real_unlink = Path.unlink

    def refuse_kept(self: Path, missing_ok: bool = False) -> None:
        if self == kept:
            raise PermissionError(errno.EACCES, "The process cannot access the file")
        real_unlink(self, missing_ok=missing_ok)

    listed = session_archive.trash_contents(root.resolve(), cwd)
    monkeypatch.setattr(Path, "unlink", refuse_kept)
    result = session_archive.empty_trash(root.resolve(), cwd, listed)
    monkeypatch.undo()

    assert result == session_archive.Emptied(
        1, gone_size, ((kept, "The process cannot access the file"),)
    )
    assert kept.is_file() and not gone.exists()


def _deleting_calls(tree: ast.AST) -> list[tuple[str, int]]:
    names = {"unlink", "rmtree", "remove", "rmdir", "removedirs"}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in names:
                found.append((name, node.lineno))
    return found


def test_only_empty_trash_deletes() -> None:
    """Nothing is deleted automatically: every delete call of #952's code is in ``empty_trash``.

    The two others take no session (#962): a writer-lock sidecar, by its lock's own
    path, and a folder that holds nothing but its list cache.
    """

    deletes = {}
    for relative in ("cli/session_archive.py", "cli/sessions_command.py", "tui/picker_actions.py"):
        tree = ast.parse((_PRODUCT / relative).read_text(encoding="utf-8"))
        deletes[relative] = {
            node.name: sorted(name for name, _line in calls)
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and (calls := _deleting_calls(node))
        }
    assert deletes == {
        "cli/session_archive.py": {
            "empty_trash": ["rmtree", "rmtree", "unlink"],
            "_drop_sidecar": ["unlink"],
            "_tidy_folder": ["rmdir", "unlink"],
        },
        "cli/sessions_command.py": {},
        "tui/picker_actions.py": {},
    }


# === fix round 1 ==============================================================


def _link_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"no symbolic links here: {exc}")


def _held_elsewhere(path: Path) -> bool:
    """Whether ``path``'s writer lock is held: a second lock on it is refused."""

    probe = SessionWriterLock(str(path))
    if probe.try_acquire():
        probe.release()
        return False
    return True


async def test_both_writer_locks_are_held_through_every_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: the target's lock is free during the renames (no target lock)."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    source = Path(new)
    source.with_suffix("").mkdir()
    target = root.resolve() / ".archive" / source.parent.name / source.name
    real_rename = os.rename
    seen: list[tuple[str, bool, bool]] = []

    def spy(src: object, dst: object) -> None:
        seen.append((Path(str(src)).name, _held_elsewhere(source), _held_elsewhere(target)))
        real_rename(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(session_archive.os, "rename", spy)
    session_archive.move(source, "archive", root=root)
    monkeypatch.undo()

    assert seen == [(source.name, True, True), (source.stem, True, True)]
    assert not _held_elsewhere(source) and not _held_elsewhere(target)  # and let go after


async def test_every_lock_a_move_takes_is_let_go_before_it_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills arch-16: a lock left to the garbage collector is still held when ``move`` returns."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    Path(new).with_suffix("").mkdir()
    (Path(new).with_suffix("") / "child.jsonl").write_bytes(b"{}\n")
    taken: list[SessionWriterLock] = []

    class Kept(SessionWriterLock):
        def try_acquire(self) -> bool:
            taken.append(self)  # a reference, so ``__del__`` cannot let it go
            return super().try_acquire()

    monkeypatch.setattr(session_archive, "SessionWriterLock", Kept)
    session_archive.move(Path(new), "trash", root=root)
    assert len(taken) == 3  # the source, its delegated agent, the target
    assert [lock.held for lock in taken] == [False, False, False]


async def test_a_writer_lock_that_cannot_be_taken_says_so(tmp_path: Path) -> None:
    """Kills arch-7: a lock that fails is not "open in another aelix process"."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    Path(lock_path_for(new)).mkdir()  # the sidecar cannot be opened as a file
    with pytest.raises(SessionMoveError, match="could not take .*writer lock") as refused:
        session_archive.move(Path(new), "archive", root=root)
    assert refused.value.short.startswith("its writer lock: ")
    assert Path(new).is_file()


async def test_two_restores_to_one_name_move_only_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: the second restore passes the check and the first overwrites it.

    The same session in the archive and in the trash (a copy), both restored at
    once: the second starts while the first renames.
    """

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    archived = session_archive.move(Path(new), "archive", root=root)
    trashed = root.resolve() / ".trash" / archived.parent.name / archived.name
    trashed.parent.mkdir(parents=True)
    trashed.write_bytes(b'{"the trash copy": 1}\n')
    archived_bytes = archived.read_bytes()
    real_rename = os.rename
    second: list[BaseException | Path] = []

    def racing(src: object, dst: object) -> None:
        if not second:
            try:
                second.append(session_archive.move(trashed, "sessions", root=root))
            except SessionMoveError as exc:
                second.append(exc)
        real_rename(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(session_archive.os, "rename", racing)
    back = session_archive.move(archived, "sessions", root=root)
    monkeypatch.undo()

    assert isinstance(second[0], SessionMoveError), second
    assert second[0].short == "a session of that name in the sessions is open or being moved"
    assert str(second[0]) == (  # verify r2 F4: not "open in another aelix process" alone
        f"{archived.name} in the sessions is open in another aelix process or being moved"
        " by one; nothing was moved."
    )
    assert back.read_bytes() == archived_bytes
    assert trashed.read_bytes() == b'{"the trash copy": 1}\n'


async def test_a_dangling_link_at_the_target_is_never_replaced(tmp_path: Path) -> None:
    """FAILS on 94906c35: ``exists()`` is False for a dangling link, and the rename replaced it."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    target = root / ".archive" / Path(new).parent.name / Path(new).name
    target.parent.mkdir(parents=True)
    _link_or_skip(target, tmp_path / "nowhere.jsonl")

    with pytest.raises(SessionMoveError, match="already exists"):
        session_archive.move(Path(new), "archive", root=root)
    assert target.is_symlink() and Path(new).is_file()


async def test_a_folder_in_the_target_is_refused_when_the_session_has_none(
    tmp_path: Path,
) -> None:
    """FAILS on 94906c35: the file moved next to a folder that is not its own."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    taken = root / ".archive" / Path(new).parent.name / Path(new).stem
    taken.mkdir(parents=True)
    (taken / "child.jsonl").write_bytes(b"theirs\n")

    with pytest.raises(SessionMoveError, match="already exists"):
        session_archive.move(Path(new), "archive", root=root)
    assert Path(new).is_file()
    assert not (taken.parent / Path(new).name).exists()


async def test_a_session_whose_delegated_agent_is_open_is_not_moved(tmp_path: Path) -> None:
    """FAILS on 94906c35: only the parent's own lock was asked."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    child = Path(new).with_suffix("") / "agents" / "child.jsonl"
    child.parent.mkdir(parents=True)
    child.write_bytes(b"{}\n")
    holder = SessionWriterLock(str(child))
    assert holder.try_acquire()
    try:
        with pytest.raises(SessionMoveError) as refused:
            session_archive.move(Path(new), "trash", root=root)
    finally:
        holder.release()
    assert refused.value.short == "one of its delegated agents is open elsewhere"
    assert Path(new).is_file() and child.is_file()
    assert not (root / ".trash").exists()


async def test_a_split_move_says_where_each_part_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: the put-back's own OSError came out raw, naming neither part.

    The folder's rename is refused, and so is putting the file back.
    """

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    source = Path(new).resolve()
    children = source.with_suffix("")
    children.mkdir()
    real_rename = os.rename

    def refuse_after_the_file(src: object, dst: object) -> None:
        if Path(str(src)) == source:
            real_rename(src, dst)  # type: ignore[arg-type]
            return
        raise PermissionError(errno.EACCES, "in use")

    monkeypatch.setattr(session_archive.os, "rename", refuse_after_the_file)
    with pytest.raises(session_archive.SessionSplitError) as split:
        session_archive.move(source, "archive", root=root)
    monkeypatch.undo()

    target = root.resolve() / ".archive" / source.parent.name / source.name
    assert (split.value.moved, split.value.left) == (target, children)
    message = str(split.value)
    assert str(target) in message and str(children) in message
    assert str(target.with_suffix("")) in message  # where the folder belongs
    assert target.is_file() and children.is_dir() and not source.exists()


async def test_empty_trash_never_enters_a_trash_folder_that_is_a_link(tmp_path: Path) -> None:
    """FAILS on 94906c35: the files behind the link were listed and deleted."""

    _repo, root, cwd, _old, new = await _setup(tmp_path)
    folder = Path(new).parent.name
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    precious = elsewhere / "2026-01-01T00-00-00-000Z_precious.jsonl"
    precious.write_bytes(b"precious\n")
    (root / ".trash").mkdir()
    _link_or_skip(root / ".trash" / folder, elsewhere)

    assert session_archive.trash_contents(root.resolve(), cwd) == []
    through = root.resolve() / ".trash" / folder / precious.name
    result = session_archive.empty_trash(root.resolve(), cwd, [through])
    assert result.sessions == 0 and [p for p, _why in result.left] == [through]
    assert precious.read_bytes() == b"precious\n"


async def test_empty_trash_names_a_delegated_agents_folder_it_could_not_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 94906c35: ``rmtree(..., ignore_errors=True)`` said nothing."""

    _repo, root, cwd, _old, new = await _setup(tmp_path)
    trashed = session_archive.move(Path(new), "trash", root=root)
    children = trashed.with_suffix("")
    children.mkdir()
    (children / "child.jsonl").write_bytes(b"{}\n")

    def refusing_rmtree(path: object, ignore_errors: bool = False, **handlers: Any) -> None:
        if ignore_errors:
            return
        why = PermissionError(errno.EACCES, "in use")
        if "onexc" in handlers:
            handlers["onexc"](os.unlink, str(children / "child.jsonl"), why)
        else:
            handlers["onerror"](os.unlink, str(children / "child.jsonl"), (PermissionError, why, None))

    monkeypatch.setattr(session_archive.shutil, "rmtree", refusing_rmtree)
    result = session_archive.empty_trash(
        root.resolve(), cwd, session_archive.trash_contents(root.resolve(), cwd)
    )
    assert result.sessions == 1 and not trashed.exists()
    assert len(result.left) == 1 and result.left[0][0] == children
    assert "child.jsonl" in result.left[0][1] and "in use" in result.left[0][1]


async def test_empty_trash_leaves_a_session_whose_delegated_agent_is_open(tmp_path: Path) -> None:
    _repo, root, cwd, _old, new = await _setup(tmp_path)
    trashed = session_archive.move(Path(new), "trash", root=root)
    child = trashed.with_suffix("") / "child.jsonl"
    child.parent.mkdir()
    child.write_bytes(b"{}\n")
    holder = SessionWriterLock(str(child))
    assert holder.try_acquire()
    try:
        result = session_archive.empty_trash(
            root.resolve(), cwd, session_archive.trash_contents(root.resolve(), cwd)
        )
    finally:
        holder.release()
    assert result == session_archive.Emptied(
        0, 0, ((trashed, "one of its delegated agents is open elsewhere"),)
    )
    assert trashed.is_file() and child.is_file()


@pytest.mark.parametrize("agent_open", [False, True], ids=["deleted", "agent-open"])
async def test_empty_trash_lets_go_of_every_lock_it_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent_open: bool
) -> None:
    """#952 verify r2 F3 (ar18, ar20): the session's writer lock is let go after
    the delete and when a delegated agent is open. On POSIX a lock left held is
    closed when it is collected; on Windows the sidecar's unlink would fail."""

    taken: list[Any] = []

    class _Spy(SessionWriterLock):
        def try_acquire(self) -> bool:
            got = super().try_acquire()
            if got:
                taken.append(self)
                self.spy_held = True
            return got

        def release(self) -> None:
            self.spy_held = False
            super().release()

    _repo, root, cwd, _old, new = await _setup(tmp_path)
    trashed = session_archive.move(Path(new), "trash", root=root)
    child = trashed.with_suffix("") / "child.jsonl"
    child.parent.mkdir()
    child.write_bytes(b"{}\n")
    holder = SessionWriterLock(str(child))
    if agent_open:
        assert holder.try_acquire()
    monkeypatch.setattr(session_archive, "SessionWriterLock", _Spy)
    try:
        result = session_archive.empty_trash(
            root.resolve(), cwd, session_archive.trash_contents(root.resolve(), cwd)
        )
    finally:
        monkeypatch.undo()
        holder.release()
    assert result.sessions == (0 if agent_open else 1)
    assert taken and not [lock for lock in taken if lock.spy_held]


async def test_a_delegated_agents_folder_that_is_a_link_moves_as_a_link(tmp_path: Path) -> None:
    """Kills ar1-6: the link is the session's folder; it goes with the file, not left behind."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    elsewhere = tmp_path / "agents-elsewhere"
    elsewhere.mkdir()
    (elsewhere / "child.jsonl").write_bytes(b"{}\n")
    children = Path(new).with_suffix("")
    _link_or_skip(children, elsewhere)

    moved = session_archive.move(Path(new), "archive", root=root)

    assert not os.path.lexists(children)
    assert moved.with_suffix("").is_symlink()
    assert (moved.with_suffix("") / "child.jsonl").read_bytes() == b"{}\n"
    assert (elsewhere / "child.jsonl").is_file()  # what the link points at is not moved


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX permissions")
async def test_an_agents_folder_that_is_a_link_nobody_may_follow_moves_as_a_link(
    tmp_path: Path,
) -> None:
    """FAILS on b20e9a46, as on 0.1.3, with Python 3.11 to 3.13: ``PermissionError`` left the
    move. What the link points at is never looked into, so it is not asked for."""

    _repo, root, _cwd, _old, new = await _setup(tmp_path)
    locked = tmp_path / "locked"
    (locked / "agents").mkdir(parents=True)
    children = Path(new).with_suffix("")
    _link_or_skip(children, locked / "agents")
    locked.chmod(0)
    try:
        moved = session_archive.move(Path(new), "archive", root=root)
    finally:
        locked.chmod(0o700)
    assert moved.is_file() and moved.with_suffix("").is_symlink()
    assert not os.path.lexists(children) and not Path(new).exists()


async def test_empty_trash_leaves_a_session_whose_agents_folder_is_a_link(tmp_path: Path) -> None:
    """Kills ar1-13: the file is not deleted when its folder resolves outside the trash."""

    _repo, root, cwd, _old, new = await _setup(tmp_path)
    trashed = session_archive.move(Path(new), "trash", root=root)
    elsewhere = tmp_path / "agents-elsewhere"
    elsewhere.mkdir()
    (elsewhere / "child.jsonl").write_bytes(b"precious\n")
    _link_or_skip(trashed.with_suffix(""), elsewhere)

    result = session_archive.empty_trash(
        root.resolve(), cwd, session_archive.trash_contents(root.resolve(), cwd)
    )

    assert result.sessions == 0
    assert result.left == ((trashed, "not in this trash folder itself (a link?); left as it is"),)
    assert trashed.is_file() and trashed.with_suffix("").is_symlink()
    assert (elsewhere / "child.jsonl").read_bytes() == b"precious\n"
