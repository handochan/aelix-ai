"""Keys that act on the highlighted row of one of aelix's own pickers (#952, ADR-0329).

``AelixTUIContext.select(..., actions=RowActions(...))`` binds each
:class:`RowAction`'s key. The key asks first: the picker's help line becomes the
action's question, Enter does it and Esc or Ctrl+C keeps the row; every other
key is ignored until one of those (pi's session selector asks the same way
before its delete). A done action takes its row out of the list in place and
the cursor moves to the row that followed it; the picker closes when no row is
left. A refused action leaves the row and says why on the picker's status line.
What an action puts on the status line is about one row: it goes when the
cursor leaves that row or the next question asks (fix round 1, V-F9).

The rows, and whatever the caller keeps beside them, change here and only here:
``labels`` is the caller's own list, and ``removed(index)`` is how a caller with
a parallel list (``/resume``'s session metadata, which its ``detail`` panel
indexes) keeps it in step.

:func:`session_row_actions` is ``/resume``'s pair: Ctrl+X archives the
highlighted session and Ctrl+D moves it to the trash (pi's delete key), both
through ``cli/session_archive``, which refuses a session another aelix process
has open.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.utils import get_cwidth
from rich.text import Text


class RowActionRefused(Exception):
    """An action that did not happen; its text goes on the picker's status line."""


@dataclass(frozen=True)
class RowAction:
    """One key on one row: what the help line calls it, what it asks, what it does."""

    key: str  # a prompt_toolkit key name, "c-x"
    shown: str  # how the help line writes the key, "^X"
    word: str  # the help line's word for it, "archive"
    question: str  # the help line while it waits for Enter, "Archive this session?"
    run: Callable[[int], str]  # act on row ``index``; the text that says what was done


#: What the help line says while an action waits for its answer.
ANSWER_HINT = "Enter yes · Esc no"


@dataclass
class RowActions:
    """The actions of one picker, and what they did while it was open."""

    labels: list[str]
    actions: Sequence[RowAction] = ()
    removed: Callable[[int], None] = lambda _index: None
    #: The action waiting for Enter, and the label of the row it is for.
    pending: tuple[RowAction, str] | None = None
    #: ``(label, text)`` for each action done, in order.
    done: list[tuple[str, str]] = field(default_factory=list)
    #: Lines the transcript gets after the done ones (a move left half done).
    notes: list[str] = field(default_factory=list)
    #: The row the status line is about, while an action's text is on it.
    said: str | None = None

    def kept(self, status: list[str], highlighted: str | None) -> list[str]:
        """The status line's ``status`` while it may stay, and none once it may not.

        It stays while it is about ``highlighted`` or is not an action's; once
        the cursor is on another row it goes, and ``said`` is forgotten.
        """

        if self.said is None or self.said == highlighted:
            return status
        self.said = None
        return []

    def hint(self, default: str) -> str:
        """The help line: ``default`` with the action keys before its last item.

        While an action waits, its question, padded to the width of the keys'
        line: the picker sizes its rules by the help line, and a shorter line
        made the whole frame narrow while it asked and widen again after
        (measured in the pty, 78 to 44 cells and back).
        """

        keys = self._keys_hint(default)
        if self.pending is None:
            return keys
        question = f"{self.pending[0].question} {ANSWER_HINT}"
        return question + " " * max(0, get_cwidth(keys) - get_cwidth(question))

    def _keys_hint(self, default: str) -> str:
        head, _sep, last = default.rpartition(" · ")
        if not self.actions or not head:
            return default
        return " · ".join([head, *(f"{a.shown} {a.word}" for a in self.actions), last])

    def bind(
        self,
        kb: KeyBindings,
        *,
        highlighted: Callable[[], str | None],
        update: Callable[..., None],
        close: Callable[[], None],
        invalidate: Callable[[], None],
    ) -> None:
        """Add the action keys to ``kb``, after the picker's own bindings.

        Added last on purpose: prompt_toolkit runs the binding added last among
        those that match, so while an action waits these take Enter, Esc, Ctrl+C
        and every other key from the picker's own.
        """

        if not self.actions:
            return
        waiting = Condition(lambda: self.pending is not None)
        for action in self.actions:
            kb.add(action.key, filter=~waiting)(
                lambda _e, action=action: self._ask(action, highlighted(), update)
            )
        for key in ("enter", "c-j"):
            kb.add(key, filter=waiting)(lambda _e: self._answer(update, close))
        for key in ("escape", "c-c"):
            kb.add(key, filter=waiting)(lambda _e: self._keep(invalidate))
        for key in ("up", "down", "space", "backspace", "<any>"):
            kb.add(key, filter=waiting)(lambda _e: None)

    def _ask(self, action: RowAction, label: str | None, update: Callable[..., None]) -> None:
        if label is None:
            return
        self.pending = (action, label)
        self.said = None
        update([], status=None)  # the last answer's text is not about this question

    def _keep(self, invalidate: Callable[[], None]) -> None:
        self.pending = None
        invalidate()

    def _answer(self, update: Callable[..., None], close: Callable[[], None]) -> None:
        assert self.pending is not None  # the binding's filter
        (action, label), self.pending = self.pending, None
        index = self.labels.index(label)
        try:
            text = action.run(index)
        except RowActionRefused as exc:
            update(list(self.labels), status=str(exc))
            self.said = label
            return
        rows = self.labels
        following = rows[index + 1] if index + 1 < len(rows) else rows[index - 1] if index else None
        del rows[index]
        self.removed(index)
        self.done.append((label, text))
        if not rows:
            close()
            return
        # The cursor was on the row that went: keep it where it was, on the row
        # that followed (``update`` keeps it on the label ``identity`` names).
        update(list(rows), status=text, identity=lambda row: following if row == label else row)
        self.said = following

    def report(self, commit: Callable[[Any], None]) -> None:
        """Commit a transcript line for each action done while the picker was open.

        Then each note, in yellow: what a move left half done, with its paths.
        """

        for label, text in self.done:
            commit(Text.assemble((text, "dim"), (" · ", "dim"), label.lstrip()))
        for note in self.notes:
            commit(Text(note, style="yellow"))


def session_row_actions(choices: list[Any], labels: list[str]) -> RowActions:
    """``/resume``'s actions on ``choices`` (session metadata) drawn as ``labels``."""

    from aelix_coding_agent.cli import session_archive
    from aelix_coding_agent.cli.session_labels import short_field

    notes: list[str] = []

    def mover(to: session_archive.Place, done: str) -> Callable[[int], str]:
        def run(index: int) -> str:
            meta = choices[index]
            path = Path(meta.path)
            try:
                session_archive.move(path, to, root=path.parent.parent)
            except session_archive.SessionSplitError as exc:
                # The file is gone from this folder, so its row goes too; the
                # transcript says where each part is (fix round 1).
                notes.append(str(exc))
                return f"{done.capitalize()}, its agents' folder left behind: see the transcript"
            except session_archive.SessionMoveError as exc:
                raise RowActionRefused(f"Not {done}: {exc.short}") from None
            short = short_field(getattr(meta, "id", "") or "", 8)
            return f"{done.capitalize()} · aelix sessions restore {short}"

        return run

    return RowActions(
        labels,
        (
            RowAction("c-x", "^X", "archive", "Archive this session?", mover("archive", "archived")),
            RowAction(
                "c-d", "^D", "remove", "Move this session to the trash?",
                mover("trash", "moved to the trash"),
            ),
        ),
        removed=choices.__delitem__,
        notes=notes,
    )


#: The picker's actions when it has none.
NO_ROW_ACTIONS = RowActions([])

__all__ = [
    "ANSWER_HINT",
    "NO_ROW_ACTIONS",
    "RowAction",
    "RowActionRefused",
    "RowActions",
    "session_row_actions",
]
