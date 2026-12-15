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

NOTHING HERE DELETES A SESSION BUT :func:`empty_trash`, which a caller runs only
after a confirmation of its own; no listing, launch or setting calls it.

REFUSALS, each a :class:`SessionMoveError` with a sentence for the user:

* a file that is not a session in one of those three places of ``root``;
* a session another aelix process is writing (its writer lock is held,
  ``SessionWriterLock``), as for the TUI's own session, or one of whose
  delegated agents' sessions is (fix round 1, Codex r1);
* a target where any part already is: the file, its delegated agents' folder,
  or a symbolic link of either name, even a dangling one (``os.path.lexists``).
  The target's writer lock is held from that check to the end of the move, so
  two moves to one name (a restore from the archive and one from the trash)
  cannot both pass it; nothing is ever overwritten;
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
import os
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from aelix_agent_core.session.session_lock import SessionWriterLock, lock_path_for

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
    if resolved.suffix != ".jsonl" or not resolved.is_file():
        raise SessionMoveError(f"{path} is not a session file.")
    for place, sub in _PLACE_DIRS.items():
        base = real_root / sub if sub else real_root
        if parent.parent == base and not (sub is None and parent.name in (ARCHIVE_DIR, TRASH_DIR)):
            return Located(real_root, place, parent.name, resolved.name)
    raise SessionMoveError(f"{path} is not a session in {root}.")


def _refuse_if_open(
    path: Path,
    *,
    open_short: str = "it is open in another aelix process",
    open_long: str = "{name} is open in another aelix process; close it there first.",
) -> SessionWriterLock:
    """The session's writer lock, held, or :class:`SessionMoveError` when it is not ours.

    Held across the move so an aelix that opens the session meanwhile waits and
    is told it is open elsewhere, rather than writing to a path that is about to
    go. Like every writer's, the ``<file>.lock`` sidecar stays where it is.
    """

    lock = SessionWriterLock(str(path))
    if lock.try_acquire():
        return lock
    if lock.error is not None:
        raise SessionMoveError(
            f"could not take {path.name}'s writer lock: {lock.error}",
            f"its writer lock: {lock.error.strerror or lock.error}",
        )
    raise SessionMoveError(open_long.format(name=path.name), open_short)


def _refuse_if_children_open(children: Path) -> None:
    """:class:`SessionMoveError` when a session in a delegated agents' folder is open.

    Each one's writer lock is taken and let go at once, not held: Windows will
    not rename a folder while a file in it is open, and the lock is a file.
    """

    if not children.is_dir() or children.is_symlink():
        return
    for folder, _dirs, files in os.walk(children):
        for name in sorted(files):
            if name.endswith(".jsonl"):
                _refuse_if_open(
                    Path(folder) / name, open_short="one of its delegated agents is open elsewhere"
                ).release()


def _rename(source: Path, target: Path) -> None:
    try:
        os.rename(source, target)
    except OSError as exc:
        raise SessionMoveError(
            f"could not move {source.name}: {exc.strerror or exc} (is it open in another program?)",
            f"{exc.strerror or exc} (is it open in another program?)",
        ) from exc


def _hold_target(target: Path, to: Place) -> SessionWriterLock:
    """The target's writer lock, held: no other move to this name and no opener meanwhile."""

    return _refuse_if_open(
        target,
        open_short=f"a session of that name in the {to} is open or being moved",
        open_long=(
            f"{{name}} in the {to} is open in another aelix process or being moved"
            " by one; nothing was moved."
        ),
    )


def move(path: Path, to: Place, *, root: Path) -> Path:
    """Move the session at ``path`` (and its delegated agents' folder) to ``to``.

    Returns the new path. Raises :class:`SessionMoveError` and moves nothing when
    the move is refused; a folder move that fails after the file moved puts the
    file back, and :class:`SessionSplitError` says where each part is when that
    is refused too. Both writer locks, the source's and the target's, are held
    from the checks to the last rename.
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
        _refuse_if_children_open(children)
        target.parent.mkdir(parents=True, exist_ok=True)
        target_lock = _hold_target(target, to)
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
            target_lock.release()
    finally:
        lock.release()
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


def trash_contents(root: Path, folder: str) -> list[Path]:
    """The session files in ``folder``'s trash, by name; none through a symbolic link."""

    trash = place_dir(root, "trash", folder)
    if not trash.is_dir():
        return []
    return sorted(p for p in trash.glob("*.jsonl") if p.is_file() and _in_trash(root, folder, p))


def _noted(errors: list[str], error: Callable[[Any], object]) -> Callable[..., None]:
    """An ``rmtree`` error handler that writes each failure into ``errors``."""

    def note(_function: object, path: object, info: Any) -> None:
        errors.append(f"{path}: {error(info)}")

    return note


def empty_trash(root: Path, folder: str, files: Sequence[Path]) -> Emptied:
    """Delete ``files``, the sessions in ``folder``'s trash a caller listed and confirmed.

    The only deletion here. A file trashed after the listing is not among
    ``files`` and stays. Each goes with its delegated agents' folder and its
    lock sidecar. Left, and named in :attr:`Emptied.left` with the reason: a
    file not in ``<root>/.trash/<folder>`` itself (:func:`_in_trash`; a folder
    that resolves elsewhere is never entered), a session another aelix process
    has open or one of whose delegated agents' sessions is (``--session`` opens
    one in the trash), and a file or folder the OS will not delete.
    """

    removed = size = 0
    left: list[tuple[Path, str]] = []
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
        try:
            _refuse_if_children_open(children)
            bytes_ = path.stat().st_size
            path.unlink()
        except SessionMoveError as exc:
            lock.release()
            left.append((path, exc.short))
            continue
        except OSError as exc:
            lock.release()
            left.append((path, str(exc.strerror or exc)))
            continue
        removed += 1
        size += bytes_
        errors: list[str] = []
        try:
            if not os.path.lexists(children):
                pass
            elif sys.version_info >= (3, 12):
                shutil.rmtree(children, onexc=_noted(errors, lambda e: e))
            else:  # 3.11 has only onerror
                shutil.rmtree(children, onerror=_noted(errors, lambda e: e[1]))
        finally:
            lock.release()
        if errors:
            left.append((children, errors[0]))
        with contextlib.suppress(OSError):
            os.unlink(lock_path_for(str(path)))
    return Emptied(removed, size, tuple(left))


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
    "place_dir",
    "trash_contents",
]
