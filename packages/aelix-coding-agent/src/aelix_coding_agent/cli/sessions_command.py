"""``aelix sessions`` — list, archive, remove, restore and prune saved sessions (#952).

The owner (2026-12-16) asked to consider "백업 혹은 삭제 기능 등의 추가" (adding a
backup or delete feature) with the resume speed-up. ADR-0329 records the design;
the moves themselves are ``cli/session_archive``'s.

Built as ``aelix status`` is: dispatched before the agent's flag parser, its own
hand-rolled arguments, ``-h``/``--help``, exit 2 for a usage error, diagnostics on
stderr, and no import of the TUI. It acts on the sessions of the directory it runs
in, as ``aelix -r`` lists them: those of another directory whose folder has the same
name are left out, and ``list`` and ``empty-trash`` say so (#957, ADR-0330).

Nothing is deleted unless asked: ``remove`` and ``prune --remove`` move sessions
to the trash, and only ``empty-trash`` deletes, after a question (or ``--yes``).
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aelix_coding_agent.cli import session_archive
from aelix_coding_agent.cli.session_archive import Place, SessionMoveError
from aelix_coding_agent.cli.session_lookup import AmbiguousSessionId, find_by_id

#: Same value and meaning as ``status._EXIT_USAGE``: the user got it wrong and
#: nothing was done.
_EXIT_USAGE = 2

_USAGE = (
    "usage: aelix sessions [list|archive|remove|restore|prune|empty-trash] [options]\n"
    "  aelix sessions [list] [--archived | --trash | --all]\n"
    "                                    this directory's sessions, newest used first\n"
    "  aelix sessions archive <id>...    move sessions to the archive (out of /resume, -c, -r)\n"
    "  aelix sessions remove <id>...     move sessions (or archived ones) to the trash\n"
    "  aelix sessions restore <id>...    move archived or trashed sessions back\n"
    "  aelix sessions prune --older-than DAYS (--archive | --remove) [--dry-run] [--yes]\n"
    "                                    archive or remove the sessions last used DAYS ago\n"
    "  aelix sessions empty-trash [--yes]\n"
    "                                    delete this directory's trash for good\n"
    "  --session-dir DIR                 the sessions root (default: the one aelix uses)\n"
    "  <id> is a session id, the start of one, or the path of a session file.\n"
)

_VERBS = ("list", "archive", "remove", "restore", "prune", "empty-trash")

#: Where each verb looks for the sessions it is given, in order.
_SEARCH: dict[str, tuple[Place, ...]] = {
    "archive": ("sessions",),
    "remove": ("sessions", "archive"),
    "restore": ("archive", "trash"),
}
_TARGET: dict[str, Place] = {"archive": "archive", "remove": "trash", "restore": "sessions"}
_DONE: dict[str, str] = {
    "archive": "Archived",
    "remove": "Moved to the trash",
    "restore": "Restored",
}
_HEADINGS: dict[Place, str] = {"sessions": "Sessions", "archive": "Archived", "trash": "Trash"}


class _UsageError(Exception):
    pass


@dataclass
class _Request:
    verb: str = "list"
    targets: list[str] = field(default_factory=list)
    places: tuple[Place, ...] = ("sessions",)
    older_than: float | None = None
    prune_to: Place | None = None
    dry_run: bool = False
    yes: bool = False
    root: Path | None = None


def _take_value(argv: list[str], i: int, flag: str) -> str:
    if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
        raise _UsageError(f"{flag} needs a value")
    return argv[i + 1]


_FLAG_PLACES: dict[str, tuple[Place, ...]] = {
    "--archived": ("archive",),
    "--trash": ("trash",),
    "--all": ("sessions", "archive", "trash"),
}


def _parse(argv: list[str]) -> _Request:
    req = _Request()
    i = 0
    if argv and not argv[0].startswith("-"):
        if argv[0] not in _VERBS:
            raise _UsageError(f"unknown subcommand: {argv[0]}")
        req.verb = argv[0]
        i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--session-dir":
            req.root = Path(_take_value(argv, i, arg)).expanduser()
            i += 1
        elif arg == "--older-than":
            req.older_than = _days(_take_value(argv, i, arg))
            i += 1
        elif arg in _FLAG_PLACES and req.verb == "list":
            req.places = _FLAG_PLACES[arg]
        elif arg in ("--archive", "--remove") and req.verb == "prune":
            req.prune_to = "archive" if arg == "--archive" else "trash"
        elif arg in ("--yes", "-y") and req.verb in ("prune", "empty-trash"):
            req.yes = True
        elif arg == "--dry-run" and req.verb == "prune":
            req.dry_run = True
        elif arg.startswith("-") or req.verb not in _SEARCH:
            raise _UsageError(f"unexpected argument for `aelix sessions {req.verb}`: {arg}")
        else:
            req.targets.append(arg)
        i += 1
    _check(req)
    return req


def _days(text: str) -> float:
    try:
        days = float(text)
    except ValueError:
        raise _UsageError(f"--older-than takes a number of days, not {text!r}") from None
    if not days > 0:
        raise _UsageError("--older-than takes a number of days above 0")
    return days


def _check(req: _Request) -> None:
    if req.verb in _SEARCH and not req.targets:
        raise _UsageError(f"`aelix sessions {req.verb}` needs at least one session id or path")
    if req.verb == "prune" and (req.older_than is None or req.prune_to is None):
        raise _UsageError(
            "`aelix sessions prune` needs --older-than DAYS and --archive or --remove"
        )


# === reading the folders ======================================================


async def _sessions_in(root: Path, place: Place, cwd: str) -> list[Any]:
    """Every session file of ``cwd`` in ``place``, newest used first.

    Every one, unlike ``/resume`` and ``aelix -r``: a launch quit before its
    first prompt leaves a file they do not list (#754), and this is the command
    that finds what takes room. Such a row reads ``(no messages)``.
    """

    from aelix_agent_core.session.jsonl_repo import JsonlSessionListOptions, JsonlSessionRepo

    from aelix_coding_agent.cli.session_labels import by_recent_activity, with_conversation

    sub = {
        "sessions": None,
        "archive": session_archive.ARCHIVE_DIR,
        "trash": session_archive.TRASH_DIR,
    }[place]
    repo = JsonlSessionRepo(sessions_root=str(root / sub if sub else root))
    metas = await repo.list(JsonlSessionListOptions(cwd=cwd))
    with_conversation(metas)  # each row's facts, read once (or from the list cache)
    return by_recent_activity(metas)


def _row(meta: Any, now: float) -> str:
    from aelix_coding_agent.cli.session_labels import session_choice_label, short_field

    return (
        f"  {short_field(getattr(meta, 'id', '') or '', 8):<8}  {session_choice_label(meta, now)}"
    )


def _resolve(token: str, found: list[Any], root: Path) -> Path:
    candidate = Path(token).expanduser()
    if candidate.suffix == ".jsonl" and candidate.exists():
        return candidate
    try:
        match = find_by_id(token, found)
    except AmbiguousSessionId as exc:
        raise SessionMoveError(str(exc)) from None
    if match is None:
        raise SessionMoveError(f"no session {token!r} here")
    return Path(match.path)


# === the verbs ================================================================


async def _list(req: _Request, root: Path, cwd: str, out: Callable[[str], None]) -> int:
    now = time.time()
    for place in req.places:
        rows = await _sessions_in(root, place, cwd)
        folder = session_archive.place_dir(root, place, _encoded(cwd))
        out(f"{_HEADINGS[place]} ({len(rows)}) in {folder}")
        for meta in rows:
            out(_row(meta, now))
        if others := _others(root, place, cwd):
            out(f"  Not listed: {others}")
    return 0


def _others(root: Path, place: Place, cwd: str) -> str:
    """How many sessions of other directories share ``cwd``'s folder, and whose; "" for none."""

    found = session_archive.neighbours(root, place, cwd)
    if not found:
        return ""
    names = [session_archive.shown_directory(name) for name in sorted(found)[:3]]
    more = ", …" if len(found) > len(names) else ""
    return f"{found.total()} session(s) of {', '.join(names)}{more} that share this folder."


def _encoded(cwd: str) -> str:
    from aelix_agent_core.session.jsonl_repo import _encode_cwd

    return _encode_cwd(cwd)


async def _move_each(req: _Request, root: Path, cwd: str, out: Callable[[str], None]) -> int:
    found = [m for place in _SEARCH[req.verb] for m in await _sessions_in(root, place, cwd)]
    failed = 0
    for token in req.targets:
        try:
            moved = session_archive.move(_resolve(token, found, root), _TARGET[req.verb], root=root)
        except SessionMoveError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            failed += 1
            continue
        out(f"{_DONE[req.verb]}: {moved}")
    return 1 if failed else 0


def _confirm(question: str, req: _Request) -> bool | None:
    """True to go on, False when declined, None when nobody can be asked."""

    if req.yes:
        return True
    if not sys.stdin.isatty():
        return None
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _last_used(meta: Any) -> float | None:
    """When ``meta`` was last used: the later of its recorded activity and its file's mtime.

    The recorded activity alone can be older than the truth (Codex r1): a final
    record torn by a crash or too long for the tail window hides the newest
    timestamp, and a line that is valid JSON but not a valid entry can carry an
    old one. Every append moves the mtime, so the later of the two never makes
    a session look older than its last write. An epoch of 0 is a time, not
    "unknown". :data:`None` when neither can be read.
    """

    from aelix_coding_agent.cli.session_labels import session_activity_epoch

    times = [t for t in (session_activity_epoch(meta),) if t is not None]
    with contextlib.suppress(OSError, ValueError, AttributeError):
        times.append(os.stat(meta.path).st_mtime)
    return max(times) if times else None


def _older(meta: Any, cutoff: float) -> bool:
    used = _last_used(meta)
    return used is not None and used < cutoff


async def _prune(req: _Request, root: Path, cwd: str, out: Callable[[str], None]) -> int:
    assert req.older_than is not None and req.prune_to is not None  # _check
    now = time.time()
    cutoff = now - req.older_than * 86400
    old = [m for m in await _sessions_in(root, "sessions", cwd) if _older(m, cutoff)]
    verb = "archive" if req.prune_to == "archive" else "move to the trash"
    if not old:
        out(f"No session here was last used more than {req.older_than:g} days ago.")
        return 0
    out(f"Would {verb} {len(old)} session(s) last used more than {req.older_than:g} days ago:")
    for meta in old:
        out(_row(meta, now))
    if req.dry_run:
        return 0
    go = _confirm(f"{verb.capitalize()} these {len(old)} session(s)?", req)
    if go is None:
        print("Error: nobody to ask; pass --yes to go ahead without a question.", file=sys.stderr)
        return _EXIT_USAGE
    if not go:
        out("Nothing was moved.")
        return 0
    failed = 0
    for meta in old:
        # Again now: it may have been used while the question was up.
        if not _older(meta, cutoff):
            out(f"Skipped, used since it was listed: {meta.path}")
            continue
        try:
            moved = session_archive.move(Path(meta.path), req.prune_to, root=root, cwd=cwd)
        except SessionMoveError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            failed += 1
            continue
        out(f"{'Archived' if req.prune_to == 'archive' else 'Moved to the trash'}: {moved}")
    return 1 if failed else 0


async def _empty_trash(req: _Request, root: Path, cwd: str, out: Callable[[str], None]) -> int:
    files = session_archive.trash_contents(root, cwd)
    others = _others(root, "trash", cwd)
    if not files:
        session_archive.empty_trash(root, cwd, [])  # writer locks left with no session (#962)
        folder = session_archive.place_dir(root, "trash", _encoded(cwd))
        if others:
            out(f"No session of this directory is in the trash ({folder}). Not deleted: {others}")
        else:
            out(f"The trash is empty ({folder}).")
        return 0
    size = sum(p.stat().st_size for p in files if p.exists())
    go = _confirm(
        f"Delete the {len(files)} session(s) in the trash ({_size(size)}) for good?"
        " This cannot be undone.",
        req,
    )
    if go is None:
        print("Error: nobody to ask; pass --yes to delete without a question.", file=sys.stderr)
        return _EXIT_USAGE
    if not go:
        out("Nothing was deleted.")
        return 0
    # The files listed in the question, and no other: one trashed while it was
    # up was not shown, so it is not deleted.
    result = session_archive.empty_trash(root, cwd, files)
    out(f"Deleted {result.sessions} session(s), {_size(result.bytes)}.")
    if others:
        out(f"Not deleted: {others}")
    for path, why in result.left:
        print(f"Error: not deleted: {path}: {why}", file=sys.stderr)
    return 1 if result.left else 0


def _size(count: int) -> str:
    return f"{count / 1000:.1f} KB" if count < 1_000_000 else f"{count / 1_000_000:.1f} MB"


_RUN = {
    "list": _list,
    "archive": _move_each,
    "remove": _move_each,
    "restore": _move_each,
    "prune": _prune,
    "empty-trash": _empty_trash,
}


async def run_sessions_command(args: list[str]) -> int:
    """``aelix sessions`` — see the module docstring."""

    if any(a in ("-h", "--help") for a in args):
        print(_USAGE, end="")
        return 0
    try:
        req = _parse(args)
    except _UsageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print(_USAGE, end="", file=sys.stderr)
        return _EXIT_USAGE
    root = (req.root or session_archive.default_root()).resolve()
    return await _RUN[req.verb](req, root, str(Path.cwd()), print)


__all__ = ["run_sessions_command"]
