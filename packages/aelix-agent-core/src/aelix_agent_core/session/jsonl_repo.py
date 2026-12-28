"""``JsonlSessionRepo`` (Sprint 4a / Phase 2.2.1 + Sprint 4b §E).

Pi source: ``packages/agent/src/harness/session/jsonl-repo.ts``. Sprint 4a
shipped **create / open / list / delete**; Sprint 4b adds **fork** backed
by :func:`get_entries_to_fork` from :mod:`repo_utils` (Pi
``repo-utils.ts:32-50``).

Default sessions root: ``~/.aelix/sessions/``. ``cwd`` is encoded via Pi
``encodeCwd``: strip leading ``/`` or ``\\``, replace ``/\\:`` with ``-``,
wrap in ``--...--``.
"""

from __future__ import annotations

import json
import ntpath
import os
import posixpath
import re
import stat
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aelix_agent_core.session.entries import SessionTreeEntry
from aelix_agent_core.session.fs import FileSystem, LocalFileSystem
from aelix_agent_core.session.jsonl_storage import (
    JsonlSessionStorage,
    _load_jsonl_storage,
    _parse_jsonl_content,
    load_jsonl_session_metadata,
)
from aelix_agent_core.session.repo_utils import ForkOptions, get_entries_to_fork
from aelix_agent_core.session.session import Session
from aelix_agent_core.session.storage import (
    JsonlSessionMetadata,
    SessionError,
)

#: Byte cap on the header line read by
#: :meth:`JsonlSessionRepo._is_valid_session_file`. Derived, not picked: the
#: header's two unbounded fields are ``cwd`` (``PATH_MAX`` is 4096 on Linux)
#: and ``parentSession`` — an absolute path whose directory component is the
#: encoded cwd, so roughly 2×4096 — plus fixed keys and JSON escaping. 64 KiB
#: is an order of magnitude over that worst case and still bounds the read on a
#: file that is not a session at all (a multi-gigabyte newline-free blob that
#: happens to be named ``*.jsonl``).
_HEADER_LINE_MAX_BYTES = 65536

#: The largest session file :meth:`JsonlSessionRepo._has_conversation` reads
#: (#709). What it looks for is a file with no conversation on its branch: one a
#: launch quit without a prompt or an unused ``/new`` leaves is a few hundred
#: bytes (header and starting model), and one whose only prompt was withdrawn
#: with Esc is that plus the prompt. A larger file counts as a conversation
#: without being read (its size alone), so ``--continue`` never reads a long
#: session to decide.
_CONVERSATION_SCAN_MAX_BYTES = 1024 * 1024

#: The roles that make a conversation: pi's ``_hasConversation``
#: (``session-manager.ts``), as ``rpc_mode._has_conversation`` reads them.
_CONVERSATION_ROLES = frozenset({"user", "assistant"})


def _carries_conversation(entry: SessionTreeEntry) -> bool:
    """Whether a branch entry is a turn the model gets back when the session opens.

    A user or assistant ``message`` (pi's rule), and — fix round 1 of #709 — a
    ``compaction`` or a ``branch_summary`` whose summary has text:
    ``build_session_context`` turns each into a user message, so a branch
    holding only a summary (a fork made at it, ``navigate_tree`` back to the
    start) is a conversation to continue. Fix round 2: a summary that is empty
    or only whitespace does not count. Opening still sends its template (a
    compaction always, a branch summary when the text is not empty), but the
    template holds ``<summary>`` and nothing of the earlier conversation. A
    ``custom_message`` becomes a user message too, but pi's
    ``_hasConversation`` does not count it, and neither does this.
    """

    if entry.type == "message":
        return getattr(getattr(entry, "message", None), "role", None) in _CONVERSATION_ROLES
    if entry.type in ("compaction", "branch_summary"):
        summary = getattr(entry, "summary", None)
        return isinstance(summary, str) and bool(summary.strip())
    return False


def _encode_cwd(cwd: str) -> str:
    """Pi ``encodeCwd`` (``jsonl-repo.ts:34-36``).

    ``--{path-with-leading-slash-stripped-and-slashes-colons-replaced}--``.
    """

    stripped = re.sub(r"^[/\\]", "", cwd)
    replaced = re.sub(r"[/\\:]", "-", stripped)
    return f"--{replaced}--"


# === Whose session is it (#957, ADR-0330) =====================================
# ``/a/b-c`` and ``/a-b/c`` both encode to ``--a-b-c--``. The encoding stays, since
# another one would strand every saved session, and the header's ``cwd`` tells the
# two projects apart.


def is_neighbour_session(session_cwd: str | None, cwd: str, folder: str | Path) -> bool:
    """Whether a session in ``folder``, ``cwd``'s session folder, is another directory's.

    True only when the header names a DIFFERENT directory that is saved in the
    SAME folder. A session whose header names no directory, or one saved in some
    other folder (its folder was moved, renamed or copied here by hand), is not a
    neighbour's: it stays listed, as before #957, because losing sight of one's
    own session is worse than seeing somebody else's.

    pi compares the header's cwd too (``filterCwd``, ``session-manager.ts``), but
    only in a session directory the user configured, not in the shared default.
    """

    if not session_cwd or session_cwd == cwd:
        return False
    theirs, mine = _encode_cwd(session_cwd), _encode_cwd(cwd)
    if theirs != mine and not _is_one_folder(theirs, mine, Path(folder).parent):
        return False
    return not _is_one_directory(session_cwd, cwd)


def _is_one_folder(theirs: str, mine: str, parent: Path) -> bool:
    """Whether two folder names that differ in letter case only are one folder on this disk.

    ``C:\\A\\b-c`` and ``c:\\a-b\\c`` differ in case too, and NTFS and the default
    APFS keep one folder for both names. Asked only for names that differ in
    nothing else, so a folder linked to another by hand keeps its sessions.
    """

    if _fold(theirs) != _fold(mine):
        return False
    try:
        return os.path.samefile(parent / theirs, parent / mine)
    except (OSError, ValueError):
        return False


def _is_one_directory(a: str, b: str) -> bool:
    """Whether two spellings name one directory: the disk's answer, else the spelling's.

    The spelling decides when either is gone. A Windows path (a drive or a
    ``\\\\server\\share``) reads ``/`` as ``\\``; on POSIX ``\\`` is a character of a
    name, so there ``/a\\b`` is not ``/a/b``.
    """

    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return _directory_key(a) == _directory_key(b)


def _directory_key(path: str) -> str:
    flavour = ntpath if ntpath.splitdrive(path)[0] else posixpath
    return _fold(flavour.normpath(path))


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _read_header(path: str | Path) -> dict[str, Any] | None:
    """The JSON object on ``path``'s whole first line, up to :data:`_HEADER_LINE_MAX_BYTES`.

    :data:`None` when that line is not one. A file that cannot be read raises
    ``OSError``, and so does a longer line: :meth:`JsonlSessionRepo.list` reads all
    of it, so it can be a header, and what it names is not known here.
    """

    with open(path, "rb") as f:
        buf = f.readline(_HEADER_LINE_MAX_BYTES)
    if len(buf) >= _HEADER_LINE_MAX_BYTES and not buf.endswith(b"\n"):
        raise OSError(f"it is longer than {_HEADER_LINE_MAX_BYTES // 1024} KiB")
    try:
        header = json.loads(buf.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    return header if isinstance(header, dict) else None


def session_file_cwd(path: str | Path) -> str | None:
    """The working directory ``path``'s header names, or :data:`None` when it names none.

    A first line that cannot be read, or not whole (:func:`_read_header`), raises
    ``OSError``: a caller about to delete the file has to know that nobody could say
    whose it is.
    """

    return _header_cwd(_read_header(path))


def _header_cwd(header: dict[str, Any] | None) -> str | None:
    cwd = (header or {}).get("cwd")
    return cwd if isinstance(cwd, str) and cwd else None


def _is_no_regular_file(path: str) -> bool:
    """Whether ``path`` leads to something on this disk that is not a regular file.

    A named pipe is one, and opening it waits until something writes to it.
    """

    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


def _create_session_id() -> str:
    """Aelix-additive divergence: ``uuid4()`` instead of Pi ``uuidv7()``.

    Documented in ADR-0022 §"Aelix-additive divergences". ``uuidv7()`` port
    deferred to Phase 4 (entry IDs are local to the file so cross-runtime
    parse is unaffected).
    """

    return str(uuid.uuid4())


def _create_timestamp() -> str:
    return (
        datetime.now(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class JsonlSessionCreateOptions:
    """Pi ``JsonlSessionCreateOptions`` (``types.ts:478-481``)."""

    cwd: str
    parent_session_path: str | None = None
    id: str | None = None


@dataclass(frozen=True)
class JsonlSessionListOptions:
    """Pi ``JsonlSessionListOptions`` (``types.ts:483-485``)."""

    cwd: str | None = None


class JsonlSessionRepo:
    """Pi ``JsonlSessionRepo`` ported (``jsonl-repo.ts:38-177``).

    Sprint 4a shipped ``create`` / ``open`` / ``list`` / ``delete``. Sprint
    4b §E added ``fork`` per Pi ``jsonl-repo.ts:133-159`` via
    :func:`get_entries_to_fork` from :mod:`repo_utils`.
    """

    def __init__(
        self, *, fs: FileSystem | None = None, sessions_root: str | None = None
    ) -> None:
        self._fs = fs or LocalFileSystem()
        self._sessions_root_input = sessions_root or "~/.aelix/sessions"
        self._sessions_root: str | None = None

    async def _get_sessions_root(self) -> str:
        if self._sessions_root is None:
            try:
                self._sessions_root = await self._fs.absolute_path(
                    self._sessions_root_input
                )
            except OSError as exc:
                raise SessionError(
                    "storage",
                    f"Failed to resolve sessions root "
                    f"{self._sessions_root_input}: {exc}",
                    cause=exc,
                ) from exc
        return self._sessions_root

    async def _get_session_dir(self, cwd: str) -> str:
        root = await self._get_sessions_root()
        try:
            return await self._fs.join_path([root, _encode_cwd(cwd)])
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to resolve session directory for {cwd}: {exc}",
                cause=exc,
            ) from exc

    async def _create_session_file_path(
        self, cwd: str, session_id: str, timestamp: str
    ) -> str:
        encoded_ts = re.sub(r"[:.]", "-", timestamp)
        session_dir = await self._get_session_dir(cwd)
        try:
            return await self._fs.join_path(
                [session_dir, f"{encoded_ts}_{session_id}.jsonl"]
            )
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to resolve session file path for {session_id}: {exc}",
                cause=exc,
            ) from exc

    async def create(
        self, options: JsonlSessionCreateOptions
    ) -> Session:
        """Pi `create` (``jsonl-repo.ts:75-90``)."""

        session_id = options.id or _create_session_id()
        created_at = _create_timestamp()
        session_dir = await self._get_session_dir(options.cwd)
        try:
            await self._fs.create_dir(session_dir, recursive=True)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to create session directory {session_dir}: {exc}",
                cause=exc,
            ) from exc
        file_path = await self._create_session_file_path(
            options.cwd, session_id, created_at
        )
        storage = await JsonlSessionStorage.create(
            self._fs,
            file_path,
            cwd=options.cwd,
            session_id=session_id,
            parent_session_path=options.parent_session_path,
        )
        return Session(storage)

    async def open(
        self,
        metadata: JsonlSessionMetadata,
        *,
        cwd_override: str | None = None,
    ) -> Session:
        """Pi `open` (``jsonl-repo.ts:92-100``).

        Sprint 6h₅b W6 (P-367 W5 MINOR fix) — adds optional
        ``cwd_override`` keyword argument so callers like
        :meth:`AgentSessionRuntime.import_from_jsonl` can apply a cwd
        rewrite cleanly at the repo seam instead of mutating
        ``storage._metadata`` directly. Pi parity:
        ``SessionManager.open(path, dir, cwdOverride)`` (Pi threads the
        override into the loaded session's ``cwd`` field).

        When supplied, the override is written back onto the storage's
        metadata via :func:`dataclasses.replace` AFTER the storage opens,
        so a subsequent ``Session.get_metadata()`` sees the overridden
        cwd. The on-disk file is NOT rewritten — the override is
        in-memory only, mirroring Pi where ``cwdOverride`` is a
        session-lifetime field separate from the persisted header.
        """

        try:
            present = await self._fs.exists(metadata.path)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to check session {metadata.path}: {exc}",
                cause=exc,
            ) from exc
        if not present:
            raise SessionError(
                "not_found", f"Session not found: {metadata.path}"
            )
        storage = await JsonlSessionStorage.open(self._fs, metadata.path)
        if cwd_override is not None:
            # Sprint 6h₅b W6 (P-367 W5 MINOR fix) — clean repo seam for
            # the Pi ``cwdOverride`` parameter. The previous Sprint 6h₅b
            # W2 implementation mutated ``storage._metadata`` from
            # outside the repo; centralising the writeback here keeps
            # the private-attribute touch on a single owner.
            from dataclasses import replace as _dc_replace

            storage._metadata = _dc_replace(
                storage._metadata, cwd=cwd_override
            )
        return Session(storage)

    async def list(
        self, options: JsonlSessionListOptions | None = None
    ) -> list[JsonlSessionMetadata]:
        """Pi `list` (``jsonl-repo.ts:102-124``).

        With a ``cwd``, that directory's sessions: one of another directory that
        shares its folder is left out (:func:`is_neighbour_session`, #957).
        Without one, every session of every folder.
        """

        opts = options or JsonlSessionListOptions()
        if opts.cwd is not None:
            dirs = [await self._get_session_dir(opts.cwd)]
        else:
            dirs = await self._list_session_dirs()
        sessions: list[JsonlSessionMetadata] = []
        for directory in dirs:
            try:
                present = await self._fs.exists(directory)
            except OSError as exc:
                raise SessionError(
                    "storage",
                    f"Failed to check session directory {directory}: {exc}",
                    cause=exc,
                ) from exc
            if not present:
                continue
            try:
                children = await self._fs.list_dir(directory)
            except OSError as exc:
                raise SessionError(
                    "storage",
                    f"Failed to list sessions in {directory}: {exc}",
                    cause=exc,
                ) from exc
            for child in children:
                if child.kind == "directory" or not child.name.endswith(".jsonl"):
                    continue
                try:
                    meta = await load_jsonl_session_metadata(self._fs, child.path)
                    if opts.cwd is None or not is_neighbour_session(meta.cwd, opts.cwd, directory):
                        sessions.append(meta)
                except SessionError as exc:
                    if exc.code != "invalid_session":
                        raise
        # Sort newest-first by created_at (Pi parity).
        sessions.sort(key=lambda m: m.created_at, reverse=True)
        return sessions

    async def list_readable(
        self, unreadable: list[str] | None = None
    ) -> list[JsonlSessionMetadata]:
        """Every session of every folder that can be read; the paths that cannot
        are added to ``unreadable``.

        :meth:`list` without a ``cwd`` raises on the first folder or file it cannot
        read. Whoever looks for one session by its id must not fail on another
        project's (ADR-0330 D2): no permission, a dangling link, a header that is
        not UTF-8, a named pipe, a file gone since its folder was listed. A file that
        can be read and is no session is not one of them. A folder whose names can be
        listed but whose files cannot be looked at (mode 0400) reads as an empty one
        (``LocalFileSystem.list_dir``), and is not counted.
        """

        sessions: list[JsonlSessionMetadata] = []
        unreadable = unreadable if unreadable is not None else []
        try:
            dirs = await self._list_session_dirs()
        except SessionError:
            unreadable.append(await self._get_sessions_root())
            return sessions
        for directory in dirs:
            try:
                children = await self._fs.list_dir(directory)
            except OSError:
                unreadable.append(directory)
                continue
            for child in children:
                if child.kind == "directory" or not child.name.endswith(".jsonl"):
                    continue
                if _is_no_regular_file(child.path):
                    unreadable.append(child.path)
                    continue
                try:
                    sessions.append(await load_jsonl_session_metadata(self._fs, child.path))
                except UnicodeDecodeError:
                    unreadable.append(child.path)
                except SessionError as exc:
                    if exc.code != "invalid_session":
                        unreadable.append(child.path)
        sessions.sort(key=lambda m: m.created_at, reverse=True)
        return sessions

    async def find_most_recent(
        self, cwd: str
    ) -> JsonlSessionMetadata | None:
        """Pi parity: ``findMostRecentSession`` (``session-manager.ts:480-493``).

        Returns metadata for the most-recently-modified valid session
        file in ``cwd``'s session directory, or :data:`None` when no
        valid sessions exist.

        Sort key is **mtime DESC** (Pi parity — Pi calls
        ``statSync(path).mtime`` and sorts via
        ``b.mtime.getTime() - a.mtime.getTime()``). Note this diverges
        from :meth:`list` which sorts by ``created_at`` (header
        timestamp); the divergence is documented in ADR-0092 §B and
        kept as-is — :meth:`list` semantics are unchanged.

        Each ``.jsonl`` candidate is filtered through
        :meth:`_is_valid_session_file` (Pi parity
        ``session-manager.ts:464-478`` — header line must parse, have
        ``type == "session"`` and non-empty ``id``).

        #709: a candidate whose branch carries no conversation
        (:func:`_carries_conversation`) is skipped (:meth:`_has_conversation`).
        aelix writes the file when a session starts (ADR-0239 decision 6), so
        a launch quit without a prompt, a ``/new`` or RPC ``new_session``
        never used, or one whose only
        prompt was withdrawn with Esc left the newest file in the folder, and
        ``aelix -c`` opened it instead of the last conversation. pi never
        writes such a file, so its ``--continue`` never picks one. The check
        runs in mtime order and stops at the first candidate that has a
        conversation, so files older than the one returned are not scanned
        (the sniff above still reads the start of every candidate's header).

        #957: so is one of another directory that shares ``cwd``'s folder
        (:func:`is_neighbour_session`). The sniff asks that of the header it
        reads, so a neighbour's newer conversations are not read.

        Returns
        -------
        JsonlSessionMetadata | None
            Metadata for the most recent valid session, or :data:`None`
            when none exist.
        """

        try:
            session_dir = await self._get_session_dir(cwd)
        except SessionError:
            return None

        try:
            present = await self._fs.exists(session_dir)
        except OSError:
            return None
        if not present:
            return None

        try:
            children = await self._fs.list_dir(session_dir)
        except OSError:
            return None

        # Pi parity: `f.endsWith(".jsonl")` + `isValidSessionFile` + sort
        # by mtime DESC + take the first.
        candidates: list[tuple[float, str]] = []
        for child in children:
            if child.kind == "directory" or not child.name.endswith(".jsonl"):
                continue
            if not self._is_valid_session_file(Path(child.path), cwd):
                continue
            candidates.append((child.mtime_ms, child.path))

        if not candidates:
            return None

        # Sort by mtime DESC (Pi parity).
        candidates.sort(key=lambda pair: pair[0], reverse=True)

        # Iterate candidates in sort order, taking the first whose
        # full metadata parse succeeds. Sprint 6h₈ W5 MAJOR-1 fold-in:
        # previously the loader only tried the single most-recent file
        # and silently fell back to "no session" if its metadata parse
        # failed, losing access to older valid sessions. The
        # ``_is_valid_session_file`` sniff and the full header parse in
        # ``load_jsonl_session_metadata`` now read the SAME bytes — the
        # whole first line — so a file the sniff admits is a file the
        # loader can parse, except on content the header itself is
        # missing fields for (the case this loop exists for). Until
        # #297 the sniff stopped at 512 bytes and the loader did not,
        # so the two disagreed on any header longer than that.
        for _, candidate_path in candidates:
            if not self._has_conversation(Path(candidate_path)):
                continue
            try:
                return await load_jsonl_session_metadata(
                    self._fs, candidate_path
                )
            except SessionError:
                continue
        return None

    @staticmethod
    def _is_valid_session_file(path: Path, cwd: str | None = None) -> bool:
        """Pi parity: ``isValidSessionFile`` (``session-manager.ts:464-478``).

        Reads the file's **whole first line** — capped at
        :data:`_HEADER_LINE_MAX_BYTES` (64 KiB) — parses it as JSON, and
        validates ``type == "session"`` AND ``id`` is a non-empty string.
        With a ``cwd``, a session of another directory that shares its folder
        is refused too (:func:`is_neighbour_session`, #957).
        Any exception returns :data:`False`.

        #297: this used to read a fixed ``f.read(512)`` and take what came
        before the first newline. A fork's header carries ``cwd`` **and**
        ``parentSession``, and ``parentSession`` embeds the encoded cwd a
        second time, so under a deep directory it runs past 512 bytes —
        measured 557 bytes live against a 143-character cwd. The truncated
        first line then failed ``json.loads`` and the fork was dropped as
        "not a session", so the next ``--continue`` skipped it and resumed
        the **original**. ``load_jsonl_session_metadata``
        (``jsonl_storage.py``) has never had such a cap — it reads a whole
        line through ``FileSystem.read_text_lines(max_lines=1)`` — so the
        two readers of the same line disagreed, and the sniff was the wrong
        one. Raising the constant would only move the cliff; reading the
        line removes it.

        The cap is a bound on a file that is not a session at all, not on a
        header: a line that reaches it **without** a terminating newline is
        refused. A complete but unterminated final line is still accepted
        (ADR-0208), and a CRLF header written by pre-ADR-0242 Windows Aelix
        still parses, because the trailing ``\\r`` is whitespace to
        ``json.loads``.
        """

        try:
            header = _read_header(path)
            return (
                header is not None
                and header.get("type") == "session"
                and isinstance(header.get("id"), str)
                and bool(header["id"])
                and (cwd is None or not is_neighbour_session(_header_cwd(header), cwd, path.parent))
            )
        except Exception:
            return False

    @staticmethod
    def _has_conversation(path: Path) -> bool:
        """Whether ``path``'s branch holds a turn the model would get back — #709.

        The question ``/clone`` and RPC ``clone`` ask (ADR-0239 #413 decision 8)
        and the one #654 moved onto the BRANCH (ADR-0286): a prompt withdrawn
        with Esc stays in the file on a branch left behind, and a session whose
        only prompt was withdrawn opens with nothing on its branch, so it is no
        conversation to continue. pi's ``_hasConversation`` reads every entry
        instead; it writes no file before one, so its ``--continue`` never meets
        an empty one. What counts is :func:`_carries_conversation`; a model or
        thinking-level change, a custom record, a custom message, a label or a
        name does not.

        The answer is what opening the file restores: it is read as
        ``LocalFileSystem.read_text_file`` reads it (strict UTF-8, universal
        newlines, so a ``\\r`` ends a line here as it does on open) and decoded
        by the loader's own reader, so a torn line, a record the loader cannot
        decode (a ``message`` whose ``content`` is a plain string, #709 fix
        round 1) and what hangs off them are dropped here as they are on open.
        A file the loader cannot read (not UTF-8), or one whose header it
        refuses, has none.

        The file is read only up to :data:`_CONVERSATION_SCAN_MAX_BYTES`: a
        larger one counts as a conversation unread. The wrong answer there is
        the behaviour before #709, never a conversation ``--continue`` cannot
        reach.
        """

        return JsonlSessionRepo._read_conversation(path)[0]

    @staticmethod
    def _read_conversation(
        path: Path,
    ) -> tuple[bool, list[SessionTreeEntry] | None]:
        """:meth:`_has_conversation`'s answer and the entries it decoded — #754.

        The entries are :data:`None` when the answer came without decoding the
        file: larger than the bound, unreadable, or refused by the loader. The
        resume pickers ask ``--continue``'s question and also show a session's
        saved name, which those entries hold, so one read answers both
        (``cli/session_labels.with_conversation``).
        """

        try:
            with open(path, encoding="utf-8") as f:
                if os.fstat(f.fileno()).st_size > _CONVERSATION_SCAN_MAX_BYTES:
                    return True, None
                content = f.read(_CONVERSATION_SCAN_MAX_BYTES + 1)
        except (OSError, UnicodeDecodeError):
            return False, None
        if len(content) > _CONVERSATION_SCAN_MAX_BYTES:
            return True, None  # it grew past the bound after the size was read
        try:
            loaded = _parse_jsonl_content(content, str(path))
        except SessionError:
            return False, None
        by_id = {entry.id: entry for entry in loaded.entries}
        current = by_id.get(loaded.leaf_id) if loaded.leaf_id else None
        seen: set[str] = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            if _carries_conversation(current):
                return True, loaded.entries
            current = by_id.get(current.parent_id) if current.parent_id else None
        return False, loaded.entries

    async def delete(self, metadata: JsonlSessionMetadata) -> None:
        """Pi `delete` (``jsonl-repo.ts:126-131``)."""

        try:
            await self._fs.remove(metadata.path, force=True)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to delete session {metadata.path}: {exc}",
                cause=exc,
            ) from exc

    async def fork(
        self,
        source: JsonlSessionMetadata,
        options: ForkOptions,
    ) -> Session:
        """Pi `fork` (``jsonl-repo.ts:133-159``) — Sprint 4b §E.

        Opens ``source``, computes the fork-cut entry list via
        :func:`get_entries_to_fork`, and publishes a NEW JSONL session under
        ``options.cwd`` holding those entries. The
        ``parent_session_path`` defaults to the source path (Pi parity).

        ``options.entry_id=FORK_FROM_ROOT`` is the empty branch: the new file
        is a header with a ``parentSession`` link and nothing else. That is a
        different request from ``entry_id=None``, which copies the whole
        source session, and the two used to be spelled the same way (#300).

        The fork appears whole or not at all (ADR-0242): header and entries
        go out in ONE publish (:meth:`JsonlSessionStorage.create` with
        ``entries``), staged in a temp file and renamed into place. It used
        to be the header followed by one append per entry, so a write that
        failed part-way left a truncated session that ``--continue`` then
        resumed (#294). A failed write or rename still raises
        ``SessionError("storage")``; what changed is that no file is left
        behind. An interrupt that lands just after the rename leaves the
        complete fork in place, never a partial one.

        Raises :class:`SessionError("invalid_fork_target")` when
        ``options.entry_id`` is set but does not resolve to a valid target
        per the position rules.
        """

        source_session = await self.open(source)
        forked_entries = await get_entries_to_fork(
            source_session.get_storage(), options.entry_id, options.position
        )
        session_id = options.id or _create_session_id()
        created_at = _create_timestamp()
        session_dir = await self._get_session_dir(options.cwd)
        try:
            await self._fs.create_dir(session_dir, recursive=True)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to create session directory {session_dir}: {exc}",
                cause=exc,
            ) from exc
        file_path = await self._create_session_file_path(
            options.cwd, session_id, created_at
        )
        storage = await JsonlSessionStorage.create(
            self._fs,
            file_path,
            cwd=options.cwd,
            session_id=session_id,
            parent_session_path=options.parent_session_path or source.path,
            entries=forked_entries,
        )
        return Session(storage)

    async def fork_from(
        self,
        source: JsonlSessionMetadata,
        target_cwd: str,
        *,
        session_dir: str | None = None,
    ) -> Session:
        """Pi parity: ``SessionManager.forkFrom`` (``session-manager.ts:1353-1394``).

        Sprint 6h₅b (Phase 4.15, ADR-0083, P-361). Cross-cwd import:
        loads ALL source entries (no leaf truncation, unlike
        :meth:`fork`), creates a NEW JSONL file under ``target_cwd``,
        rewrites the cwd header, and stamps ``parent_session_path`` to
        the source path so lineage round-trips.

        Sprint 6h₅b ships the surface only — there is no internal
        consumer in this sprint. The CLI ``/branch-from`` command lands
        in Phase 5 and will be the first caller. The method is exposed
        now so the wire surface stays Pi-shaped without a follow-up
        breaking-change sprint.

        Sprint 6h₅b W6 (P-368 W5 MINOR fix) — adds optional
        ``session_dir`` keyword argument mirroring Pi's 3rd parameter
        (``forkFrom(source, targetCwd, sessionDir?)``). When supplied,
        the override replaces the default ``_get_session_dir(target_cwd)``
        resolution; useful for callers that already own a resolved
        directory (e.g. tests pinning a tmp_path, or future TUI work
        that pre-computes per-workspace dirs).

        Like :meth:`fork`, the new session appears whole or not at all: one
        atomic publish of header plus entries, never a header followed by a
        per-entry append loop (#294, ADR-0242).
        """

        session_id = _create_session_id()
        created_at = _create_timestamp()
        target_session_dir = (
            session_dir
            if session_dir is not None
            else await self._get_session_dir(target_cwd)
        )
        try:
            await self._fs.create_dir(target_session_dir, recursive=True)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to create session directory {target_session_dir}: {exc}",
                cause=exc,
            ) from exc
        if session_dir is not None:
            # Caller-supplied directory: build the file path inside it
            # directly (skip the per-cwd ``_get_session_dir`` resolve).
            encoded_ts = re.sub(r"[:.]", "-", created_at)
            try:
                target_path = await self._fs.join_path(
                    [target_session_dir, f"{encoded_ts}_{session_id}.jsonl"]
                )
            except OSError as exc:
                raise SessionError(
                    "storage",
                    f"Failed to resolve session file path for {session_id}: {exc}",
                    cause=exc,
                ) from exc
        else:
            target_path = await self._create_session_file_path(
                target_cwd, session_id, created_at
            )
        # Load ALL source entries (no leaf truncation — Pi parity vs `fork`).
        all_entries = (
            await _load_jsonl_storage(self._fs, source.path)
        ).entries
        storage = await JsonlSessionStorage.create(
            self._fs,
            target_path,
            cwd=target_cwd,
            session_id=session_id,
            parent_session_path=source.path,
            entries=all_entries,
        )
        return Session(storage)

    async def _list_session_dirs(self) -> list[str]:
        root = await self._get_sessions_root()
        try:
            present = await self._fs.exists(root)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to check sessions root {root}: {exc}",
                cause=exc,
            ) from exc
        if not present:
            return []
        try:
            entries = await self._fs.list_dir(root)
        except OSError as exc:
            raise SessionError(
                "storage",
                f"Failed to list sessions root {root}: {exc}",
                cause=exc,
            ) from exc
        return [e.path for e in entries if e.kind == "directory"]


__all__ = [
    "ForkOptions",
    "JsonlSessionCreateOptions",
    "JsonlSessionListOptions",
    "JsonlSessionRepo",
    "is_neighbour_session",
    "session_file_cwd",
]
