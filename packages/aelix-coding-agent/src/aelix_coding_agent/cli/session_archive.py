"""Archive, trash and restore saved sessions, and empty the trash (#952, ADR-0329).

The owner (2026-12-16) asked to consider "백업 혹은 삭제 기능" (a backup or delete
feature) beside the resume speed-up. Sessions live at
``<root>/<encoded cwd>/<file>.jsonl`` (``JsonlSessionRepo``). This module moves a
session file between three places under the same root:

* ``<root>/<encoded cwd>/`` — the sessions every "pick a recent session" path
  reads (``/resume``, ``aelix -r``, ``aelix -c``, ``--resume <id>``);
* ``<root>/.archive/<encoded cwd>/`` — kept, out of those paths;
* ``<root>/.trash/<encoded cwd>/`` — removed, still recoverable.

``JsonlSessionRepo.list`` reads ``*.jsonl`` files directly inside each folder
directly under the root, so a session one folder deeper (``.archive/<cwd>/``) is
in no listing, and ``--session <path>`` still opens it. A delegated agent's
sessions (``<file stem>/`` beside the file) move with it.

Two directories can share a folder (``/a/b-c`` and ``/a-b/c``), so what is listed
or deleted here is one directory's: :func:`trash_contents` and :func:`empty_trash`
take the directory and leave a neighbour's sessions
(``jsonl_repo.is_neighbour_session``, #957, ADR-0330).

NOTHING HERE DELETES A SESSION BUT :func:`empty_trash`, which a caller runs only
after a confirmation of its own; no listing, launch or setting calls it. A move
also deletes the writer-lock sidecar it leaves in the archive or the trash with no
session beside it (:func:`_let_go`), and :func:`empty_trash` the trash folder left
with nothing but its list cache (:func:`_tidy_folder`), #962.

REFUSALS, each a :class:`SessionMoveError` with a sentence for the user:

* a file that is not a session in one of those three places of ``root``;
* a session another aelix process is writing (its writer lock is held,
  ``SessionWriterLock``), as for the TUI's own session, or one of whose
  delegated agents' sessions is (fix round 1, Codex r1);
* a target where any part already is: the file, its delegated agents' folder,
  or a symbolic link of either name, even a dangling one (``os.path.lexists``).
  Where the filesystem can lock files, the target's writer lock is held from that
  check to the end of the move, so two moves to one name (a restore from the
  archive and one from the trash) cannot both pass it, and nothing is overwritten;
* a target folder that cannot be made, or that ``empty-trash`` in another process
  took away each time it was made (:func:`_hold_target`);
* a move the OS refuses — on Windows, a file another program holds open.

A move is two renames when the session has a delegated agents' folder. When the
second is refused the first is undone; when that is refused too, the error says
where each part is now (:class:`SessionSplitError`).

NOT SEEN: an aelix that writes a session without a writer lock. ``aelix-server``
takes none, and on a filesystem with no file locking the lock degrades and says
it holds (``SessionWriterLock.degraded``); a session open there can be moved.
A delegated agent's session is checked, not held, during the move (Windows will
not rename a folder with a file open in it), so one opened in that moment can be
moved under its writer.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Literal

from aelix_agent_core.session.jsonl_repo import (
    _encode_cwd,
    is_neighbour_session,
    session_file_cwd,
)
from aelix_agent_core.session.session_lock import LOCK_SUFFIX, SessionWriterLock

from aelix_coding_agent.cli.session_index import CACHE_NAME

#: The archive and the trash, directly under the sessions root. A dot name never
#: collides with an encoded working directory, which starts with ``--``.
ARCHIVE_DIR = ".archive"
TRASH_DIR = ".trash"

Place = Literal["sessions", "archive", "trash"]

_PLACE_DIRS: dict[Place, str | None] = {
    "sessions": None,
    "archive": ARCHIVE_DIR,
    "trash": TRASH_DIR,
}


class SessionMoveError(Exception):
    """A move that did not happen, with the sentence that says why.

    ``short`` says it without the file's name, for a picker row that already
    names the session (a status line one terminal row long).
    """

    def __init__(self, message: str, short: str | None = None) -> None:
        super().__init__(message)
        self.short = short or message


class SessionSplitError(SessionMoveError):
    """The file moved and its delegated agents' folder did not, and could not be put back.

    ``moved`` is where the session file is now and ``left`` where its folder
    still is; the message names both and where the folder belongs.
    """

    def __init__(self, moved: Path, left: Path, belongs: Path, why: str) -> None:
        super().__init__(
            f"{moved.name} was moved to {moved}, but its delegated agents' folder could not"
            f" follow ({why}) and the file could not be put back; the folder is still at"
            f" {left}. Move it to {belongs} to join them.",
            f"the file moved, its agents' folder did not ({why}); see the transcript",
        )
        self.moved = moved
        self.left = left


@dataclass(frozen=True)
class Located:
    """Where a session file sits under ``root``."""

    root: Path
    place: Place
    folder: str  # the encoded working directory
    name: str  # the file name

    def path(self, place: Place | None = None) -> Path:
        return place_dir(self.root, place or self.place, self.folder) / self.name


def default_root() -> Path:
    """The sessions root a launch with no ``--session-dir`` uses."""

    from aelix_coding_agent.cli.config import get_session_dir

    return Path(get_session_dir() or os.path.expanduser("~/.aelix/sessions"))


def place_dir(root: Path, place: Place, folder: str) -> Path:
    """``root``'s folder for ``folder`` (an encoded working directory) in ``place``."""

    sub = _PLACE_DIRS[place]
    return (root / sub / folder) if sub else (root / folder)


def locate(path: Path, root: Path) -> Located:
    """Where ``path`` sits under ``root``; :class:`SessionMoveError` when it is not a session there."""

    resolved = path.resolve()
    real_root = root.resolve()
    parent = resolved.parent
    try:
        is_session = resolved.suffix == ".jsonl" and resolved.is_file()
    except OSError as exc:  # a folder this user may not look into
        raise SessionMoveError(f"{path}: {exc.strerror or exc}") from exc
    if not is_session:
        raise SessionMoveError(f"{path} is not a session file.")
    for place, sub in _PLACE_DIRS.items():
        base = real_root / sub if sub else real_root
        if parent.parent == base and not (sub is None and parent.name in (ARCHIVE_DIR, TRASH_DIR)):
            return Located(real_root, place, parent.name, resolved.name)
    raise SessionMoveError(f"{path} is not a session in {root}.")


# === whose session it is ======================================================


def _owner(path: Path) -> str | None:
    """The directory the header of the session at ``path`` names; None when unreadable."""

    try:
        return session_file_cwd(path)
    except OSError:
        return None


def shown_directory(cwd: str) -> str:
    """A directory read from a session's header, safe to print."""

    from aelix_coding_agent.cli.session_labels import short_field

    return short_field(cwd, 400)


def neighbours(root: Path, place: Place, cwd: str) -> Counter[str]:
    """The other directories with sessions in ``cwd``'s folder of ``place``, and how many each."""

    folder = place_dir(root, place, _encode_cwd(cwd))
    owners = (_owner(path) for path in folder.glob("*.jsonl") if os.path.isfile(path))  # a pipe waits
    return Counter(o for o in owners if o and is_neighbour_session(o, cwd, folder))


def _refuse_if_neighbours(path: Path, cwd: str) -> None:
    """:class:`SessionMoveError` unless the session at ``path`` is ``cwd``'s, asked now.

    A caller lists, asks the user and then acts; this reads the header again, with
    the session's writer lock held. A file that cannot be read is refused too: it
    may be a neighbour's, and :func:`empty_trash` cannot be undone.
    """

    try:
        owner = session_file_cwd(path)
    except OSError as exc:
        why = f"its first line cannot be read: {exc.strerror or exc}"
        raise SessionMoveError(f"{path.name}: {why}", why) from exc
    if is_neighbour_session(owner, cwd, path.parent):
        why = f"it is a session of {shown_directory(owner or '')}, which shares this folder"
        raise SessionMoveError(f"{path.name}: {why}", why)


# === writer locks =============================================================


def _refuse_if_open(
    path: Path,
    *,
    open_short: str = "it is open in another aelix process",
    open_long: str = "{name} is open in another aelix process; close it there first.",
) -> SessionWriterLock:
    """The session's writer lock, held, or :class:`SessionMoveError` when it is not ours.

    Held across the move so an aelix that opens the session meanwhile waits and
    is told it is open elsewhere, rather than writing to a path that is about to
    go. Let go with :func:`_let_go`, which says what becomes of the sidecar.
    """

    lock = SessionWriterLock(str(path))
    if lock.try_acquire():
        return lock
    if lock.error is not None:
        raise SessionMoveError(
            f"could not take {path.name}'s writer lock: {lock.error}",
            f"its writer lock: {lock.error.strerror or lock.error}",
        ) from lock.error
    raise SessionMoveError(open_long.format(name=path.name), open_short)


def _refuse_if_children_open(children: Path) -> None:
    """:class:`SessionMoveError` when a session in a delegated agents' folder is open.

    Each one's writer lock is taken and let go at once, not held: Windows will
    not rename a folder while a file in it is open, and the lock is a file.
    """

    if children.is_symlink() or not children.is_dir():  # a link is not followed, nor asked about
        return
    for folder, _dirs, files in os.walk(children):
        for name in sorted(files):
            if name.endswith(".jsonl"):
                _refuse_if_open(
                    Path(folder) / name, open_short="one of its delegated agents is open elsewhere"
                ).release()


@functools.cache
def _sidecars_removable() -> bool:
    """Whether a writer-lock sidecar can be unlinked while its lock is held.

    Two processes must never hold one name, and the declared filelock range lets
    them in two ways (measured, #962, ADR-0330). 3.12.0 to 3.20.3 do not look
    whether the file they locked is still there, so a process that had opened it
    before the unlink keeps a lock nobody else sees. 3.20.4 to 3.29.0 look, but
    unlink the path themselves on release: after an unlink here that is the file
    the next process has locked by then. They leave no sidecar anyway. 3.30.0 to
    4.7.0 do neither. Windows removes the file itself on release.
    """

    if sys.platform == "win32":
        return False
    try:
        major, minor = metadata.version("filelock").split(".")[:2]
        return (int(major), int(minor)) >= (3, 30)
    except (metadata.PackageNotFoundError, ValueError):
        return False


def _drop_sidecar(lock: SessionWriterLock) -> None:
    """Unlink the sidecar of ``lock`` while it is held; never after the release.

    Unlinked after it, two processes could hold one session's lock with every
    filelock measured: the one that took it in between, and the next to ask.
    """

    if lock.held and _sidecars_removable():
        with contextlib.suppress(OSError):
            os.unlink(lock.lock_path)


def _tidy_folder(folder: Path) -> None:
    """Remove a trash folder that holds nothing, or only its list cache.

    :func:`empty_trash` alone asks for it. A move does not: another one may have made
    the folder a moment ago and not have its lock file in it yet.
    """

    with contextlib.suppress(OSError):
        if folder.is_symlink() or not set(os.listdir(folder)) <= {CACHE_NAME}:
            return
        (folder / CACHE_NAME).unlink(missing_ok=True)
        folder.rmdir()


def _let_go(lock: SessionWriterLock, path: Path, place: Place) -> None:
    """Release ``path``'s writer lock, leaving no sidecar beside a session that is not there.

    Only in the archive and the trash (#962). In the sessions' own folder the
    sidecar stays, as every writer's does: an aelix opens sessions there all the
    time, and it is how they see each other (``session_lock``).
    """

    try:
        if place != "sessions" and not os.path.lexists(path):
            _drop_sidecar(lock)
    finally:
        lock.release()


# === moving ===================================================================


def _rename(source: Path, target: Path) -> None:
    try:
        os.rename(source, target)
    except OSError as exc:
        raise SessionMoveError(
            f"could not move {source.name}: {exc.strerror or exc} (is it open in another program?)",
            f"{exc.strerror or exc} (is it open in another program?)",
        ) from exc


#: How many times a move makes its target's folder before it gives up.
_FOLDER_TRIES = 5


def _make_folder(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        why = exc.strerror or exc
        raise SessionMoveError(
            f"could not make {folder}: {why}; nothing was moved.", f"could not make its folder: {why}"
        ) from exc


def _folder_went(refused: SessionMoveError) -> bool:
    """Whether ``refused`` is of a folder that was removed while it was being made or locked.

    ``mkdir`` says "file exists" of a folder that is gone when it looks again, and of
    a file in its place, which making it again does not help.
    """

    why = refused.__cause__
    if not isinstance(why, OSError):
        return False
    if why.errno == errno.EEXIST:
        return not os.path.lexists(why.filename) or os.path.isdir(why.filename)
    return why.errno == errno.ENOENT


def _hold_target(target: Path, to: Place, source: SessionWriterLock) -> SessionWriterLock:
    """The target's writer lock, held: no other move to this name and no opener meanwhile.

    ``empty-trash`` in another process can remove the folder before the lock file is
    in it (it does not remove one with a lock file). It is made again then,
    :data:`_FOLDER_TRIES` times in all; anything else is refused at once. macOS can say
    EINVAL of a lock file in a folder just removed, which :class:`SessionWriterLock`
    reads as a filesystem that cannot lock. ``source`` is on the same one, or the rename
    would be refused, so while ``source`` is held such an answer is no lock.
    """

    for tries_left in reversed(range(_FOLDER_TRIES)):
        try:
            _make_folder(target.parent)
            lock = _refuse_if_open(
                target,
                open_short=f"a session of that name in the {to} is open or being moved",
                open_long=(
                    f"{{name}} in the {to} is open in another aelix process or being moved"
                    " by one; nothing was moved."
                ),
            )
        except SessionMoveError as refused:
            if not (tries_left and _folder_went(refused)):
                raise
            continue
        if not (lock.degraded and source.held):
            return lock
        lock.release()
    raise SessionMoveError(
        f"could not hold {target.name}'s writer lock in {target.parent}; nothing was moved.",
        f"its writer lock could not be held in the {to}",
    )


def move(path: Path, to: Place, *, root: Path, cwd: str | None = None) -> Path:
    """Move the session at ``path`` (and its delegated agents' folder) to ``to``.

    Returns the new path. Raises :class:`SessionMoveError` and moves nothing when
    the move is refused; a folder move that fails after the file moved puts the
    file back, and :class:`SessionSplitError` says where each part is when that
    is refused too. Both writer locks, the source's and the target's, are held
    from the checks to the last rename. With ``cwd``, a session of another
    directory in the same folder is refused, judged under the lock; without it
    ``path`` is one the user named or a listing just read.
    """

    where = locate(path, root)
    if where.place == to:
        raise SessionMoveError(f"{where.name} is already in the {to}.")
    source = where.path()
    target = where.path(to)
    children = source.with_suffix("")
    target_children = target.with_suffix("")
    lock = _refuse_if_open(source)
    try:
        if cwd is not None:
            _refuse_if_neighbours(source, cwd)
        _refuse_if_children_open(children)
        target_lock = _hold_target(target, to, lock)
        try:
            taken = next((p for p in (target, target_children) if os.path.lexists(p)), None)
            if taken is not None:
                raise SessionMoveError(
                    f"{taken} already exists; nothing was moved.",
                    f"{target.name} is in the {to} already",
                )
            _rename(source, target)
            if os.path.lexists(children):
                _move_children(source, target, children, target_children)
        finally:
            _let_go(target_lock, target, to)
    finally:
        _let_go(lock, source, where.place)
    return target


def _move_children(source: Path, target: Path, children: Path, target_children: Path) -> None:
    """The second rename of :func:`move`; the first is undone when it is refused."""

    try:
        _rename(children, target_children)
    except SessionMoveError as refused:
        try:
            os.rename(target, source)
        except OSError as stuck:
            why = f"{refused.short}; putting the file back: {stuck.strerror or stuck}"
            raise SessionSplitError(target, children, target_children, why) from stuck
        raise


@dataclass(frozen=True)
class Emptied:
    sessions: int
    bytes: int
    #: What was not deleted, whole or in part, and why: a session open in another
    #: aelix process, a path outside the trash, or a delete the OS refused.
    left: tuple[tuple[Path, str], ...] = ()


def _in_trash(root: Path, folder: str, path: Path) -> bool:
    """Whether ``path`` is ``<root>/.trash/<folder>/<its name>`` with no link on the way.

    Its real path must be that one: a ``.trash``, a bucket or a file that is a
    symbolic link (or a Windows junction) resolves somewhere else and is not
    touched.
    """

    expected = Path(os.path.realpath(root)) / TRASH_DIR / folder / path.name
    return Path(os.path.realpath(path)) == expected


def trash_contents(root: Path, cwd: str) -> list[Path]:
    """``cwd``'s session files in the trash, by name; none through a symbolic link.

    A neighbour's is left out (:func:`neighbours` counts them). A file whose first
    line names no directory is ``cwd``'s, as before #957.
    """

    folder = _encode_cwd(cwd)
    trash = place_dir(root, "trash", folder)
    if not trash.is_dir():
        return []
    files = (p for p in trash.glob("*.jsonl") if p.is_file() and _in_trash(root, folder, p))
    return sorted(p for p in files if not is_neighbour_session(_owner(p), cwd, trash))


def _noted(errors: list[str], error: Callable[[Any], object]) -> Callable[..., None]:
    """An ``rmtree`` error handler that writes each failure into ``errors``."""

    def note(_function: object, path: object, info: Any) -> None:
        errors.append(f"{path}: {error(info)}")

    return note


def empty_trash(root: Path, cwd: str, files: Sequence[Path]) -> Emptied:
    """Delete ``files``, the sessions in ``cwd``'s trash a caller listed and confirmed.

    The only deletion of a session here. A file trashed after the listing is not
    among ``files`` and stays. Each goes with its delegated agents' folder and its
    lock sidecar. Left, and named in :attr:`Emptied.left` with the reason: a
    file not in ``<root>/.trash/<folder>`` itself (:func:`_in_trash`; a folder
    that resolves elsewhere is never entered), a session of another directory
    that shares the folder, judged again under its lock
    (:func:`_refuse_if_neighbours`), a session another aelix process has open or
    one of whose delegated agents' sessions is (``--session`` opens one in the
    trash), and a file or folder the OS will not delete.

    Then the sidecars no session is beside go, and the folder when nothing is left
    in it (#962), with ``files`` empty too.
    """

    removed = size = 0
    left: list[tuple[Path, str]] = []
    folder = _encode_cwd(cwd)
    for path in files:
        children = path.with_suffix("")
        if not _in_trash(root, folder, path) or (
            os.path.lexists(children) and not _in_trash(root, folder, children)
        ):
            left.append((path, "not in this trash folder itself (a link?); left as it is"))
            continue
        try:
            lock = _refuse_if_open(path)
        except SessionMoveError as exc:
            left.append((path, exc.short))
            continue
        errors: list[str] = []
        try:
            _refuse_if_neighbours(path, cwd)
            _refuse_if_children_open(children)
            bytes_ = path.stat().st_size
            path.unlink()
            removed += 1
            size += bytes_
            if not os.path.lexists(children):
                pass
            elif sys.version_info >= (3, 12):
                shutil.rmtree(children, onexc=_noted(errors, lambda e: e))
            else:  # 3.11 has only onerror
                shutil.rmtree(children, onerror=_noted(errors, lambda e: e[1]))
        except SessionMoveError as exc:
            left.append((path, exc.short))
        except OSError as exc:
            left.append((path, str(exc.strerror or exc)))
        finally:
            lock.release()  # the sidecar goes in the sweep below, under a lock of its own
        if errors:
            left.append((children, errors[0]))
    _sweep_sidecars(root, folder)
    return Emptied(removed, size, tuple(left))


def _sweep_sidecars(root: Path, folder: str) -> None:
    """Remove the empty writer-lock sidecars in ``folder``'s trash that no session is beside.

    What a refused move or a crash left. One another process holds is left: a move
    to that name is under way. One beside a session, this directory's or a
    neighbour's, is that session's.
    """

    trash = place_dir(root, "trash", folder)
    for sidecar in sorted(trash.glob(f"*.jsonl{LOCK_SUFFIX}")):
        session = sidecar.with_name(sidecar.name.removesuffix(LOCK_SUFFIX))
        if os.path.lexists(session) or not _in_trash(root, folder, sidecar):
            continue
        with contextlib.suppress(OSError, SessionMoveError):
            if sidecar.lstat().st_size == 0:
                _let_go(_refuse_if_open(session), session, "trash")
    _tidy_folder(trash)


__all__ = [
    "ARCHIVE_DIR",
    "TRASH_DIR",
    "Emptied",
    "Located",
    "Place",
    "SessionMoveError",
    "SessionSplitError",
    "default_root",
    "empty_trash",
    "locate",
    "move",
    "neighbours",
    "place_dir",
    "shown_directory",
    "trash_contents",
]
