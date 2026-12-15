"""One-line session labels for the two resume pickers.

There are two pickers and they cannot share a widget: ``--resume`` prints a
numbered list to stderr before the TUI exists, while ``/resume`` opens a
prompt-toolkit modal. They had, however, drifted into two copies of the same
LABEL function — ``cli/entry.py`` ``_resume_choice_label`` and
``tui/shell.py`` ``_format_session_choice``, the latter with no tests at all —
and both rendered ``{created} · {short-id}``, which says nothing about what the
session contains. This module is the single format for both.

pi builds its row from ``session.name ?? session.firstMessage`` plus a relative
age (``modes/interactive/components/session-selector.js:368-373``), where
``modified`` is the newest MESSAGE timestamp in the file and the file's mtime is
only the last-resort fallback (``core/session-manager.js:412-418``). Aelix also
uses the latest saved session name, falling back to the first user message.

WHY THE FIRST MESSAGE, when the last one is what was asked for: measured across
the 224 real sessions in this repo's session folder, the last user turn is
usually not what the session was about, because a session ends on a short
follow-up. Of the twenty most recently active, EIGHTEEN end in a bare shell line,
a one-line follow-up like "이어서 진행하세요", or no user text at all; the two
that do not are synthetic benchmark prompts. The first user turn states the task.
The last message is not dropped: :func:`session_detail_lines` shows it for the
row the cursor is on, which ``select(detail=...)`` evaluates lazily per render.

COST, measured over those same 224 sessions (0.70 / 0.12 / 0.09 ms per file):

===========================================================  ========
first user message — head scan, stops at the first hit         156 ms
last user message — 128 KB tail window                          27 ms
newest entry timestamp — 128 KB tail window                     20 ms
===========================================================  ========

Those figures describe message previews. Saved names (#417) use the core's
complete-file decoder and corruption recovery, so a rename pruned on reopening
cannot label the picker. This reads the complete file; the preview timings above
do not measure name lookup. Older names survive later messages of any size.

#951 — a file over 1 MiB (``_CONVERSATION_SCAN_MAX_BYTES``) is not decoded for
its name any more: :func:`_scan_name` decodes only the lines that hold the
writer's ``"session_info"``, newest first (ADR-0328). And the four facts a row is
made of — a conversation on the branch, the saved name, the first user message,
the last activity — are kept per folder in ``cli/session_index``'s cache, so a
file unchanged since the last listing is not opened again.

LAYOUT DEVIATION FROM pi: pi right-aligns the age against a known component
width. aelix's :meth:`AelixTUIContext.select` sizes its frame to the widest row
and has no width to align against, so the age leads the row instead — which
aligns for free (it is padded to a fixed cell count) and keeps the message
starting at one column. The information is identical.
"""

from __future__ import annotations

import json
import logging
import os
import unicodedata
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from aelix_agent_core.session.entries import SessionInfoEntry, SessionTreeEntry
from aelix_agent_core.session.jsonl_repo import (
    _CONVERSATION_SCAN_MAX_BYTES,
    JsonlSessionRepo,
)
from aelix_agent_core.session.jsonl_storage import _parse_entry_line, _parse_jsonl_content
from aelix_agent_core.session.session_lock import WriterKind
from aelix_agent_core.session.storage import SessionError
from aelix_ai.messages import TextContent, UserMessage

from aelix_coding_agent.cli import session_index
from aelix_coding_agent.cli.session_index import SessionFacts

logger = logging.getLogger(__name__)

#: The row facts of each file :func:`with_conversation` looked at, by path, with
#: the file's ``(inode, size, mtime_ns)`` taken BEFORE they were read (#754,
#: #951). The label, the ordering and the detail of a listed row ask
#: :func:`session_display_name`, :func:`first_user_message` and
#: :func:`last_activity`, which take the answer from here, so a picker reads each
#: file at most once and an unchanged file not at all (the folder's cache). A
#: file that changed after that stat no longer matches and is read again.
#: Replaced on every filter call, so it holds one listing at most.
_FACTS: dict[str, tuple[tuple[int, int, int], SessionFacts]] = {}

#: The bytes the writer puts in a saved name's record (``json.dumps`` of
#: ``"type": "session_info"``): what :func:`_scan_name` looks for in a file over
#: 1 MiB instead of decoding all of it (#951).
_NAME_TYPE = b'"session_info"'

#: The head window that :func:`first_user_message` scans. The first user turn is
#: the second or third line of a session file (the header is line one), so this
#: is enormous headroom; it exists only to bound a pathological first line.
_HEAD_WINDOW = 64 * 1024

#: The tail window for :func:`last_user_message`. MEASURED: a 32 KB window missed
#: the last user turn in 34 of 224 real sessions (a long assistant turn plus its
#: tool results can easily exceed it), 128 KB missed 6. The miss degrades to no
#: preview, never to a wrong one.
_TAIL_WINDOW = 128 * 1024

#: The tail window for :func:`last_activity`. Only the final line is wanted — but
#: "the final line" is not small. An assistant turn carrying a tool result is one
#: JSONL record, and a ``read`` of a large file puts the whole file in it, so an
#: 8 KB window lands mid-record and finds no timestamp at all. That miss is
#: SILENT and it degrades in the stale direction: the age falls back to
#: ``created_at``, so a session worked in four hours ago is listed as ``12h`` with
#: nothing to say it was guessed. Sized to match :data:`_TAIL_WINDOW`, which was
#: itself measured against the real record sizes in this repo's session folder.
_ACTIVITY_WINDOW = 128 * 1024

#: Cell width of the age COLUMN ALONE. The two-space separator that follows it is
#: added by :func:`session_choice_label` on top of this, not counted inside it —
#: four cells holds ``59m`` and ``12mo`` right-aligned.
_AGE_CELLS = 4

#: How many codepoints per cell :func:`truncate_cells` will carry before it stops
#: measuring and starts slicing. Only zero-width input can reach it — one visible
#: codepoint is at least one cell — so it bounds the pathological case without
#: taking the ellipsis away from the ordinary one.
_ZERO_WIDTH_SLACK = 4

_NO_MESSAGES = "(no messages)"


def _text_of(message: dict[str, Any]) -> str:
    """The joined ``text`` blocks of a message payload (pi ``extractTextContent``).

    THE ``text`` VALUE IS CHECKED, not assumed. Every other shape here is guarded —
    the record, the message, the block — and this one field was taken on trust, so
    a block of ``{"type": "text", "text": 123}`` reached ``str.join`` and raised
    ``TypeError``. That is not a local failure: it propagates out of
    :func:`first_user_message` and :func:`session_choice_label`, whose docstring
    promises it "degrades … never raises", and out through BOTH resume pickers —
    so ONE malformed record in ONE session file took away the user's whole list of
    sessions, including the good ones. A session file is written by an agent
    process that can be killed mid-write and can arrive with a cloned repository;
    "the writer is us, so the shape is ours" is exactly the assumption this module
    is not allowed to make.
    """

    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, (list, tuple)):
        return ""
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    return " ".join(p for p in parts if p).strip()


def _user_text(raw: bytes) -> str | None:
    """The user text of one JSONL line, or :data:`None` if it is not a user message.

    The caller pre-filters on the ``"user"`` substring, which is a cheap way to
    skip the assistant/tool lines that dominate a session file. That prefilter
    admits false positives (an assistant turn that merely mentions the word), so
    the role is re-checked structurally here — the substring decides what to
    PARSE, never what to return.
    """

    try:
        record = json.loads(raw)
    except Exception:
        return None  # a window edge cuts a line in half; that is expected
    if not isinstance(record, dict):
        return None
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    return _text_of(message) or None


def _read_head(path: str, window: int) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(window)


def _read_last_line(path: str) -> bytes:
    """The file's final non-empty line, whatever its size.

    THE ESCAPE HATCH FOR A RECORD BIGGER THAN THE WINDOW. :func:`_read_tail` drops
    everything before its first newline so it never parses half a record — and
    when the last record is LARGER than the window, the only newline in the blob
    is the file's own trailing one, so the slice is empty and the caller gets
    nothing. MEASURED, the cliff is one byte wide: a final record of 131 070 bytes
    still yields its timestamp and 131 071 yields none, against a 131 072-byte
    window. One ``read`` of a large file inside an assistant turn puts a session
    over it easily.

    Nothing is unbounded here — the walk doubles backwards until it finds a line
    boundary and then reads ONE line, so the cost is the size of that record and
    it is paid only when the window already failed.
    """

    step = 64 * 1024
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        while step < size * 2:
            handle.seek(max(0, size - step))
            blob = handle.read()
            head = 0 if step >= size else blob.find(b"\n") + 1
            if head or step >= size:
                lines = [line for line in blob[head:].split(b"\n") if line.strip()]
                if lines:
                    return lines[-1]
            step *= 2
    return b""


def _read_tail(path: str, window: int) -> bytes:
    """The final ``window`` bytes, with a partial leading line dropped.

    An empty result means "the window held no complete record"; callers that need
    one anyway fall back to :func:`_read_last_line`.
    """

    with open(path, "rb") as handle:
        if os.fstat(handle.fileno()).st_size <= window:
            return handle.read()
        handle.seek(-window, os.SEEK_END)
        blob = handle.read()
    newline = blob.find(b"\n")
    return blob[newline + 1 :] if newline >= 0 else b""


def first_user_message(path: str) -> str | None:
    """The first user message in ``path``, or :data:`None`.

    Never raises: a missing, unreadable, or malformed session file yields
    :data:`None` so a picker still lists the session by its age.

    A RECORD THAT STRADDLES THE WINDOW EDGE IS RE-READ IN FULL, not abandoned.
    Giving up made a long first turn indistinguishable from an EMPTY session:
    both rendered ``(no messages)``, byte for byte, so the row said "nothing was
    asked here" about the session with the longest question in the folder.
    MEASURED, the cliff is at 65 259 bytes of message text against a 65 536-byte
    window — a pasted file or a stack trace in the opening prompt reaches it. The
    re-read is one ``readline`` and it is only paid when the window failed.

    A file :func:`with_conversation` looked at, unchanged since, answers from
    what it read (#951).
    """

    facts = _remembered(path)
    if facts is not None and (facts.first is not None or facts.name is None):
        return facts.first
    return _read_first_user_message(path)


def _read_first_user_message(path: str) -> str | None:
    try:
        blob = _read_head(path, _HEAD_WINDOW)
    except OSError:
        return None
    lines = blob.split(b"\n")
    for line in lines:
        if b'"user"' not in line:
            continue
        text = _user_text(line)
        if text:
            return text
    # The window was full AND its final fragment is an unterminated line: that
    # fragment is a record the scan above could not parse, not the end of the file.
    if len(blob) < _HEAD_WINDOW or not lines[-1]:
        return None
    try:
        with open(path, "rb") as handle:
            handle.seek(len(blob) - len(lines[-1]))
            straddling = handle.readline()
    except OSError:
        return None
    return _user_text(straddling) if b'"user"' in straddling else None


def last_user_message(path: str) -> str | None:
    """The last user message within the tail window, or :data:`None`. Never raises."""

    try:
        blob = _read_tail(path, _TAIL_WINDOW)
    except OSError:
        return None
    for line in reversed(blob.split(b"\n")):
        if b'"user"' not in line:
            continue
        text = _user_text(line)
        if text:
            return text
    return None


def _identity(path: str) -> tuple[int, int, int] | None:
    """``(inode, size, mtime_ns)`` of ``path``, or :data:`None` if it cannot be read."""

    try:
        stat = os.stat(path)
    except (OSError, ValueError):
        return None
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _remembered(path: str) -> SessionFacts | None:
    """The facts :func:`with_conversation` read for ``path``, while it is unchanged."""

    known = _FACTS.get(path)
    if known is not None and known[0] == _identity(path):
        return known[1]
    return None


def _name_of(entry: SessionTreeEntry) -> str | None:
    name = getattr(entry, "name", None)
    return (name.strip() or None) if isinstance(name, str) else None


def _latest_name(entries: Sequence[SessionTreeEntry]) -> str | None:
    for entry in reversed(entries):
        if isinstance(entry, SessionInfoEntry):
            return _name_of(entry)
    return None


def _scan_name(path: str) -> str | None:
    """The newest saved name in a file over 1 MiB, without decoding the file (#951).

    Only the lines holding :data:`_NAME_TYPE` are decoded, each on its own with
    the storage's line decoder (``_parse_entry_line``), newest first; the first
    that decodes as a name record answers. What this cannot see, and the whole
    decode below the bound does (ADR-0328): a name record orphaned by a corrupt
    line before it still names the row, and a record whose type is spelled with
    JSON escapes (aelix never writes one) does not. Never raises.
    """

    try:
        with open(path, "rb") as handle:
            blob = handle.read()
    except OSError:
        return None
    end = len(blob)
    while end > 0:
        hit = blob.rfind(_NAME_TYPE, 0, end)
        if hit < 0:
            return None
        start = blob.rfind(b"\n", 0, hit) + 1
        stop = blob.find(b"\n", hit)
        line = blob[start : len(blob) if stop < 0 else stop]
        end = start
        try:
            entry = _parse_entry_line(line.decode("utf-8"), path, 0)
        except (UnicodeDecodeError, SessionError):
            continue
        if isinstance(entry, SessionInfoEntry):
            return _name_of(entry)
    return None


def _read_name(path: str) -> str | None:
    try:
        if os.stat(path).st_size > _CONVERSATION_SCAN_MAX_BYTES:
            return _scan_name(path)
        with open(path, encoding="utf-8") as handle:
            loaded = _parse_jsonl_content(handle.read(), path)
        return _latest_name(loaded.entries)
    except (OSError, UnicodeError, SessionError):
        return None


def session_display_name(path: str) -> str | None:
    """The latest retained name, matching ``Session.get_session_name`` on reopen.

    Use the actual storage decoder rather than a separate metadata validator:
    malformed entries and their orphaned descendants must be skipped by both.
    Inspection does not log recovery warnings or change the saved bytes.

    A file :func:`with_conversation` just looked at, unchanged since, answers from
    what it read (#754, #951). A file over 1 MiB is not decoded for its name at
    all (:func:`_scan_name`, #951).
    """

    facts = _remembered(path)
    if facts is not None:
        return facts.name
    return _read_name(path)


def with_conversation(sessions: Sequence[Any]) -> list[Any]:
    """The sessions ``aelix -c`` would continue, in their order — what both pickers list.

    #754: since #709 ``--continue`` skips a session whose branch carries no
    conversation, and the ``/resume`` list and the ``aelix -r`` menu did not, so
    a launch quit without a prompt, an unused ``/new``, a launch whose only
    prompt was withdrawn with Esc, and one that only ran ``/name`` sat above the
    last conversation (newest-used first) and opened with no transcript. The
    judgment is ``--continue``'s own, :meth:`JsonlSessionRepo._has_conversation`
    (through :meth:`~JsonlSessionRepo._read_conversation`): a user or assistant
    message on the branch, or a summary with text. A label cannot stand in for
    it: a withdrawn prompt still labels its row, and a branch holding only a
    summary has a conversation to continue. So a file over 1 MiB is kept
    unread, and one of at most 1 MiB that is not UTF-8 is dropped, as ``-c``
    does.

    Both pickers call this on what ``repo.list`` returned, BEFORE ordering and
    cutting, so the ``-r`` footer (``… and N older``) counts only sessions the
    menu could list; filtering inside :func:`by_recent_activity` would leave the
    hidden ones in that count. ``repo.list`` itself is unchanged: ``--resume
    <id>`` and ``--session`` still open such a session.

    One read per file: the saved name the decode yields is kept for the row's
    label (:data:`_FACTS`). A file whose check raises something the loader
    does not turn into an answer is kept, as before #754; one bad file must not
    take the list away (see :func:`session_choice_label`).

    #951 — and no read for a file unchanged since the last listing of its folder:
    the row facts come from the folder's cache (``cli/session_index``) when the
    file's ``(inode, size, mtime_ns)`` matches what was cached, and what was read
    goes back into it. The cache is written once per folder per call, only when
    something was read or a cached file is gone.
    """

    _FACTS.clear()
    caches: dict[Path, dict[str, tuple[tuple[int, int, int], SessionFacts]]] = {}
    listed: dict[Path, set[str]] = {}
    dirty: set[Path] = set()
    kept: list[Any] = []
    for meta in sessions:
        path = getattr(meta, "path", "") or ""
        identity = _identity(path)
        folder, file_name = Path(path).parent, Path(path).name
        cache = caches.get(folder)
        if cache is None and identity is not None:
            cache = caches[folder] = session_index.load(folder)
        listed.setdefault(folder, set()).add(file_name)
        cached = cache.get(file_name) if cache is not None else None
        if cached is not None and cached[0] == identity:
            facts: SessionFacts | None = cached[1]
        else:
            try:
                facts = _read_facts(path)
            except Exception:  # noqa: BLE001 — one bad file, one row as before #754
                logger.debug("conversation check failed for %r", meta, exc_info=True)
                facts = None
            if facts is not None and identity is not None and cache is not None:
                cache[file_name] = (identity, facts)
                dirty.add(folder)
        if facts is not None and identity is not None:
            _FACTS[path] = (identity, facts)
        if facts is None or facts.conversation:
            kept.append(meta)
    for folder, cache in caches.items():
        if session_index.prune(folder, cache, listed.get(folder, set())) or folder in dirty:
            session_index.save(folder, cache)
    return kept


def _read_facts(path: str) -> SessionFacts:
    """Read one file's row facts: ``-c``'s answer, then the label's three (#951).

    The answer and, for a file of at most 1 MiB, the saved name come from one
    decode (:meth:`JsonlSessionRepo._read_conversation`); a larger file is kept
    unread and named by :func:`_scan_name`. The first user message and the last
    activity are read only for a session the pickers will list, and the first
    message only when there is no name to show instead.
    """

    answer, entries = JsonlSessionRepo._read_conversation(Path(path))
    if not answer:
        return SessionFacts(conversation=False, name=None, first=None, activity=None)
    name = _latest_name(entries) if entries is not None else _scan_name(path)
    return SessionFacts(
        conversation=True,
        name=_for_row(name),
        first=None if name is not None else _for_row(_read_first_user_message(path)),
        activity=_read_last_activity(path),
    )


def _for_row(text: str | None) -> str | None:
    """What a row can show of ``text``: cleaned, capped, and exactly as truthy.

    The name and the first message only ever reach a row through :func:`_clean`
    and :func:`truncate_cells` (:func:`session_choice_label`), and ``_clean`` gives
    the same text twice over, so cleaning before the cap keeps every row as it
    was while a 300 KB first prompt stays out of the cache. A text that cleans to
    nothing is kept as one space: the row's ``name or first message`` choice
    turns on whether it is empty.
    """

    if not text:
        return text
    return _clean(text)[: session_index.TEXT_CAP] or " "


def last_activity(path: str) -> str | None:
    """The newest entry ``timestamp`` in ``path`` (pi ``modified``). Never raises.

    Read from the tail rather than computed from every message, because entries
    are appended in time order — pi takes a ``Math.max`` over all of them only
    because it is already streaming the file for the message count.

    AND A FINAL RECORD BIGGER THAN THE WINDOW IS STILL READ. Returning
    :data:`None` here is not a neutral failure: :func:`session_activity_epoch`
    then falls back to ``created_at``, which is BIASED STALE and silent about it.
    MEASURED on a session created 300 days ago and used four minutes ago, the row
    read ``10mo`` — not ``?``, which is the value :func:`format_age` reserves for
    an age it does not know. One large ``read`` result inside the last assistant
    turn is enough, and the cliff is one byte wide.

    A file :func:`with_conversation` listed, unchanged since, answers from what
    it read (#951).
    """

    facts = _remembered(path)
    if facts is not None and facts.conversation:
        return facts.activity
    return _read_last_activity(path)


def _read_last_activity(path: str) -> str | None:
    try:
        blob = _read_tail(path, _ACTIVITY_WINDOW)
        if not blob.strip():
            blob = _read_last_line(path)
    except OSError:
        return None
    for line in reversed(blob.split(b"\n")):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except Exception:
            continue
        if not isinstance(record, dict):
            continue
        stamp = record.get("timestamp")
        if isinstance(stamp, str) and stamp:
            return stamp
    return None


def _parse_iso(stamp: str | None) -> float | None:
    """Epoch seconds for an ISO-8601 stamp, or :data:`None` if it will not parse."""

    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def format_age(when: float | None, now: float) -> str:
    """``now`` / ``5m`` / ``3h`` / ``2d`` / ``1w`` / ``4mo`` / ``1y``.

    A verbatim port of pi ``formatSessionDate``
    (``modes/interactive/components/session-selector.js:22-40``), thresholds
    included.

    A FUTURE ``when`` renders ``now`` rather than a negative age — a clock skew
    must not produce ``-3m``. An UNKNOWN one renders ``?``, which is a different
    thing and deliberately so: a session whose age could not be read must not be
    indistinguishable from one touched a second ago.
    """

    if when is None:
        return "?"
    minutes = int(max(0.0, now - when) // 60)
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}h"
    days = hours // 24
    if days < 7:
        return f"{days}d"
    if days < 30:
        return f"{days // 7}w"
    if days < 365:
        return f"{days // 30}mo"
    return f"{days // 365}y"


def session_activity_epoch(meta: object) -> float | None:
    """When ``meta`` was last USED, as an epoch, or :data:`None` if unknowable.

    Last activity, then ``created_at``, then mtime — pi's fallback order
    (``core/session-manager.js:412-418``), with mtime last because it moves for
    reasons that are not conversation activity.

    SEPARATED FROM :func:`session_age` SO A CALLER CAN SORT BY IT. A picker that
    LABELS its rows with this number and ORDERS them by another is telling the
    user two different things at once, and the startup menu did exactly that: it
    printed activity ages over a list the repository had sorted by ``created_at``,
    then cut it to twenty. MEASURED over 25 sessions where one was created 300
    days ago and used five minutes ago — it sat at position 25 of 25, was cut, and
    the footer described it as "older".
    """

    path = getattr(meta, "path", "") or ""
    when = _parse_iso(last_activity(path)) if path else None
    if when is None:
        when = _parse_iso(getattr(meta, "created_at", "") or "")
    if when is None and path:
        try:
            when = os.stat(path).st_mtime
        except OSError:
            when = None
    return when


def session_age(meta: object, now: float) -> str:
    """The relative age of ``meta``: last activity, then created_at, then mtime."""

    return format_age(session_activity_epoch(meta), now)


def by_recent_activity(sessions: Sequence[Any]) -> list[Any]:
    """``sessions`` newest-USED first — the order the labels claim.

    ``JsonlSessionRepo.list`` sorts by ``created_at``, which is a different fact
    and the one the rows do not show. Sorting here rather than in the repository
    keeps the kernel's contract untouched; both pickers call this.

    STABLE, and ties keep the repository's order. Sessions whose age is unknowable
    sort last rather than first, because a row that cannot say when it was used is
    the weakest candidate for the top of the list, not the strongest.
    """

    return sorted(sessions, key=lambda meta: session_activity_epoch(meta) or 0.0, reverse=True)


def _clean(text: str) -> str:
    """Collapse C0, DEL **and C1** to spaces; then collapse whitespace runs.

    pi's own filter is ``/[\\x00-\\x1f\\x7f]/g``, which is where this started, and
    it is not enough here. **U+009B IS A CSI** — the one-byte spelling of
    ``\\x1b[`` — and prompt-toolkit's ANSI parser honours it, so a session file
    carrying it paints colour into the ``/resume`` picker and into the stderr
    startup menu on any terminal that decodes 8-bit controls. The set is the same
    one ``consent._CONTROL_CHARS`` uses, and that constant's docstring already
    spells out why C1 belongs in it; this module was written without it.

    A session JSONL is attacker-influenceable — a user can be handed a repository
    whose sessions folder came with it — so the label is untrusted text, not the
    user's own prose.

    The whitespace collapse is what keeps the one-row-per-session contract both
    pickers depend on: a pasted multi-line prompt would otherwise be many rows.
    """

    cleaned = "".join(
        " " if ch < " " or ch == "\x7f" or "\x80" <= ch <= "\x9f" else ch
        for ch in text
    )
    return " ".join(cleaned.split())


def _plain_cells(text: str) -> int:
    """Terminal cells of ``text`` by Unicode's own tables, with no tui extra installed.

    #952: ``aelix sessions`` lists and prunes sessions on an install without
    ``aelix-coding-agent[tui]`` (a headless ``-p`` or RPC host is where sessions
    pile up), so the labels it shares with the pickers cannot need prompt-toolkit
    or rich. Two cells for East Asian Wide and Fullwidth, none for a combining
    mark or a format character, one for the rest: the count both libraries make
    for the text a label holds once ``_clean`` has taken its controls out.
    """

    return sum(
        0
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf")
        else 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        for ch in text
    )


def _prompt_toolkit_cells() -> Callable[[str], int]:
    try:
        from prompt_toolkit.utils import get_cwidth
    except ImportError:  # no tui extra: ``aelix sessions`` (#952)
        return _plain_cells
    return get_cwidth


def _rich_cells() -> Callable[[str], int]:
    try:
        from rich.cells import cell_len
    except ImportError:  # no tui extra: ``aelix sessions`` (#952)
        return _plain_cells
    return cell_len


def truncate_cells(text: str, cells: int, *, marker: str = "…") -> str:
    """Truncate ``text`` to ``cells`` TERMINAL COLUMNS, appending ``…`` if cut.

    Columns, not codepoints: a Hangul or CJK character occupies two cells, so
    slicing by length would overrun a picker frame by roughly half its width on
    a Korean prompt — the same measure ``tui/context.py`` sizes its dividers by.
    Imported lazily because this module is reachable from the headless CLI path,
    which has no other reason to load prompt-toolkit.

    BOTH UNITS, BECAUSE A CELL COUNT IS NOT A BOUND. ``get_cwidth`` returns 0 for
    a combining mark, so a string made of them has no width and the early return
    hands it straight back. MEASURED on the cells-only version: 200 000 combining
    acutes in, 200 000 out, against a budget of 74. That label reaches a picker
    row and a stderr menu line; the repaint it causes is measured in tens of
    seconds and the key handler cannot run to cancel it. The codepoint cap runs
    first and the cell loop narrows what survives it.
    """

    get_cwidth = _prompt_toolkit_cells()

    if cells <= 0:
        return ""
    # Zero-width backstop, deliberately SLACK rather than equal to ``cells``. A
    # slice at exactly the budget made every over-long ASCII label return without
    # its ``…`` — the cell loop below never ran, because the sliced text already
    # measured inside the budget. Slack keeps the cut marked while still bounding
    # a string that is all combining marks. A codepoint slice never splits a
    # codepoint; it can orphan a mark from its base, which is cosmetic, and this
    # arm is only reached by input no session legitimately contains.
    clipped = len(text) > cells * _ZERO_WIDTH_SLACK
    if clipped:
        text = text[: cells * _ZERO_WIDTH_SLACK]
    budget = cells - get_cwidth(marker)  # room for the marker, if there is one
    # THE MARKER IS INSIDE THE BUDGET ON BOTH ARMS. Returning ``text + marker``
    # against ``cells`` rather than against ``budget`` was one cell over whenever
    # the codepoint slice happened to land exactly on the budget — reachable with
    # four codepoints per cell, i.e. a base character carrying three combining
    # marks. MEASURED end to end: a session whose first user message has that
    # shape produced a 79-cell row inside the 78-cell picker rule, which is
    # verbatim the overhang the caller sizes this to prevent.
    if get_cwidth(text) <= (budget if clipped else cells):
        return text + marker if clipped else text
    out: list[str] = []
    used = 0
    for ch in text:
        width = get_cwidth(ch)
        if used + width > budget:
            break
        out.append(ch)
        used += width
    return "".join(out) + marker


def first_prompt_label(branch: Sequence[SessionTreeEntry]) -> str | None:
    """Preview the first nonempty displayable user text on the active branch."""

    cell_len = _rich_cells()

    for entry in branch:
        if entry.type == "message" and isinstance(entry.message, UserMessage):
            text = " ".join(
                block.text for block in entry.message.content if isinstance(block, TextContent)
            )
            label = _clean(text)
            # Displayable means at least one non-space character that takes a
            # cell: a join of zero-width blocks, or zero-width characters around
            # a space, measures one cell yet shows nothing (#911 verify r3).
            if any(not ch.isspace() and cell_len(ch) > 0 for ch in label):
                return truncate_cells(label.strip(), 72)
    return None


def session_choice_label(meta: object, now: float, *, width: int = 78) -> str:
    """``  2h  <saved name or first user message>`` — one row per session.

    ``width`` is the total cell budget for the row; the message is truncated to
    what is left after the age column. Fully defensive: an odd metadata shape or
    an unreadable file degrades to the age and ``(no messages)``, never raises.

    AND THE BLANKET IS THE POINT, not belt-and-braces. Every guard inside is
    type-by-type — this shape, then that shape — which means the promise above
    only holds for the shapes someone thought of. It did not hold: a text block
    carrying a NUMBER reached ``str.join`` and raised ``TypeError``, and because
    this function is called in a loop over every session, one malformed record in
    one file took the user's entire session list away, good sessions included.
    That is the failure mode worth spending a bare ``except`` on. The blast radius
    of a wrong label is one row reading ``(no messages)``; the blast radius of an
    escaped exception is the whole feature, at exactly the moment the user is
    trying to recover work.
    """

    age = "?"
    try:
        age = session_age(meta, now)
        path = getattr(meta, "path", "") or ""
        message = (
            (session_display_name(path) or first_user_message(path)) if path else None
        ) or _NO_MESSAGES
        room = max(10, width - _AGE_CELLS - 2)
        return f"{age:>{_AGE_CELLS}}  {truncate_cells(_clean(message), room)}"
    except Exception:  # noqa: BLE001 — see the docstring: one bad file, one bad row
        logger.debug("session label failed for %r", meta, exc_info=True)
        return f"{age:>{_AGE_CELLS}}  {_NO_MESSAGES}"


def short_field(value: str, cells: int) -> str:
    """A header-derived identifier, cleaned and capped, for display.

    ``created_at`` and ``id`` come off the session file's first line, so they are
    the same untrusted text the message body is — and the ``--resume`` startup
    menu prints to STDERR, which has no ANSI parser in front of it and hands the
    bytes straight to the terminal.

    NO ELLIPSIS. These are identifiers, not prose: the eight characters are a
    usable prefix for ``--resume <id>``, and spending one of them on a ``…`` makes
    them seven. Cleaning this by routing it through the prose truncator turned
    ``abcdef12`` into ``abcdef1…``, which two existing tests caught immediately.
    """

    return truncate_cells(_clean(value), cells, marker="")


def session_detail_lines(meta: object, *, width: int = 78) -> list[str]:
    """The per-highlight detail rows for ``/resume`` (``select(detail=...)``).

    Where the label answers "what was this session about", these answer "where
    did it get to" — the last user turn, plus the identity needed to correlate
    the session with a file on disk. Only ever built for the highlighted row.

    Takes no ``now``: the age already leads the label, and repeating it here as
    an absolute timestamp is the point — ``created_at`` is what a user greps the
    session folder by.
    """

    lines: list[str] = []
    path = getattr(meta, "path", "") or ""
    last = last_user_message(path) if path else None
    if last:
        lines.append(f"  last: {truncate_cells(_clean(last), max(10, width - 8))}")
    # THE TRAILER IS HEADER-DERIVED AND THEREFORE UNTRUSTED TOO. ``created_at``
    # and ``id`` are read straight out of the session file's first line, so a
    # supplied sessions folder controls them exactly as it controls the message
    # text above — and the first version of this cleaned the message halves and
    # not these. Measured: an ``id`` of ``\x1b[31mID\x1b[0m`` reached the picker
    # and the stderr menu with the ESC intact.
    started = short_field((getattr(meta, "created_at", "") or "").replace("T", " "), 16)
    short_id = short_field(getattr(meta, "id", "") or "", 8)
    trailer = "  ·  ".join(part for part in (started, short_id) if part)
    if trailer:
        lines.append(f"  {trailer}")
    return lines


__all__ = [
    "by_recent_activity",
    "first_user_message",
    "format_age",
    "last_activity",
    "last_user_message",
    "session_activity_epoch",
    "session_age",
    "session_choice_label",
    "session_display_name",
    "session_detail_lines",
    "short_field",
    "truncate_cells",
    "with_conversation",
    "without_file",
]


def session_lock_heading(holder: WriterKind, *, unknown: str) -> str:
    if holder == "studio":
        return "This session is open in Aelix Studio."
    if holder == "cli":
        return "This session is open in the Aelix CLI."
    return unknown


def without_file(sessions: Sequence[Any], path: str | None) -> list[Any]:
    """``sessions`` without the one at ``path``, judged by the file, not by its spelling.

    #952 fix round 1 (Codex r1): ``/resume`` left out the session it has open by
    comparing path strings, so the same file reached through a symbolic link or
    a relative path was listed, and could be picked. Two paths name the same
    session when ``os.path.samestat`` says so; one that cannot be read is kept
    unless its string is ``path``'s. One ``stat`` per listed session.
    """

    if not path:
        return list(sessions)
    try:
        here = os.stat(path)
    except (OSError, ValueError):
        return [m for m in sessions if getattr(m, "path", None) != path]
    kept = []
    for meta in sessions:
        other = getattr(meta, "path", None)
        try:
            same = other == path or (bool(other) and os.path.samestat(os.stat(other), here))
        except (OSError, TypeError, ValueError):
            same = False
        if not same:
            kept.append(meta)
    return kept
