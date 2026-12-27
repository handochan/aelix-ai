"""Which saved session an id names: one rule for every command that takes one (#956, ADR-0330).

``aelix -r <id>``, ``--session <id>``, ``--fork <id>`` and ``aelix sessions
archive|remove|restore <id>`` ask here. An exact id is taken before the start of
one, each looked for in the nearest list first, and an id that names more than one
session is refused with the candidates: before #956 the launch flags opened the
newest one whose id merely started with what was typed, an exact match or not.

pi looks for the exact id first too, but opens the first of several that start
with it (``resolveSessionPath``, ``main.ts``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from aelix_agent_core.session.storage import SessionError

#: How many candidates a refusal names.
_SHOWN = 5


class AmbiguousSessionId(SessionError):
    """An id that names more than one session; the message lists them."""

    def __init__(self, token: str, matches: Sequence[Any]) -> None:
        super().__init__("not_found", _refusal(token, matches))


def _refusal(token: str, matches: Sequence[Any]) -> str:
    from aelix_coding_agent.cli.session_labels import short_field

    ids = [m.id for m in matches]
    # Copies of one file share its id, so more of the id would not tell them apart.
    copies = len(set(ids)) < len(ids)
    names = [m.path for m in matches] if copies else ids
    shown = ", ".join(short_field(name, 400) for name in names[:_SHOWN])
    more = ", …" if len(names) > _SHOWN else ""
    advice = "give the path of the one you mean" if copies else "give more of the id"
    return f"{token!r} names {len(names)} sessions: {shown}{more}; {advice}"


def no_session(flag: str, token: str, unreadable: Sequence[str]) -> SessionError:
    """The refusal of ``flag token`` when it names nothing in what could be read."""

    said = f"No session matching {flag} {token!r}"
    if unreadable:
        said += f"; {len(unreadable)} session file(s) or folder(s) could not be read"
    return SessionError("not_found", said)


def _only(token: str, matches: Sequence[Any]) -> Any | None:
    if len(matches) > 1:
        raise AmbiguousSessionId(token, matches)
    return matches[0] if matches else None


def find_exact_id(token: str, sessions: Sequence[Any]) -> Any | None:
    """The one session of ``sessions`` whose id is ``token``."""

    return _only(token, [m for m in sessions if m.id == token])


def find_by_id(token: str, *nearest_first: Sequence[Any]) -> Any | None:
    """The session ``token`` names, or :data:`None` when it names none.

    The exact id in each list in turn, then the id that starts with ``token`` in
    each in turn. The first list with a match decides: more than one there raises
    :class:`AmbiguousSessionId` and the lists after it are not asked. An empty
    ``token`` starts every id and names no session.
    """

    if not token:
        return None
    for sessions in nearest_first:
        if (found := find_exact_id(token, sessions)) is not None:
            return found
    for sessions in nearest_first:
        if (found := _only(token, [m for m in sessions if m.id.startswith(token)])) is not None:
            return found
    return None


__all__ = ["AmbiguousSessionId", "find_by_id", "find_exact_id", "no_session"]
