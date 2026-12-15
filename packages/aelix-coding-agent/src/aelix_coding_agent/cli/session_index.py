"""The resume pickers' per-folder cache of what each session file's row needs (#951).

``/resume`` and the ``aelix -r`` menu label every session in a folder with four
facts: whether ``-c`` would continue it (a conversation on its branch), its saved
name, its first user message and its last activity. Reading them costs a decode
of every file of at most 1 MiB and, before #951, of every larger one too (its
saved name): measured on 45a7753e, 1.64 s for a folder of 300 files of 1.2 MB
each and 0.22 s for 200 files of 249 KB, on every listing
(``.omc/specs/release-013/951-952/``, ``time_picker2.py``).

This file keeps those facts by file name, each with the file's identity
``(inode, size, mtime_ns)`` taken before the facts were read, so a file that is
unchanged since is not opened again, and one that changed in any of the three
is read again (``cli/session_labels.with_conversation``).

WHERE. ``.aelix-list-cache.json`` inside the session folder it describes. Its
name does not end in ``.jsonl``, so ``JsonlSessionRepo.list``,
``find_most_recent`` and the id lookup of ``--resume <id>`` never take it for a
session (they read ``*.jsonl`` files only), and it goes wherever the folder goes
(a custom ``sessions_root``, a test's ``tmp_path``).

SAFE WITH TWO PROCESSES. It is written whole to a temporary file in the same
folder and moved over the old one with ``os.replace``, so a reader sees the old
file or the new one, never a part. Two listings at once each write a complete
file and the later one wins; what the other learned is read again next time.

NEVER TRUSTED FOR MORE THAN A HINT, AND NEVER A FAILURE. A file that is not
JSON, not an object, of another version, or whose entries have the wrong shape
is ignored entry by entry or whole, and the facts are read from the session
files as if there were no cache; so is one whose read raises anything at all
(JSON nested deeper than the decoder recurses raises ``RecursionError``, not a
``ValueError``). A write that fails for any reason (a read-only folder, Windows
refusing to replace a file another process has open) is dropped silently: the
listing is right either way, only slower next time. It is written with JSON
escapes for every non-ASCII character, so a name or first message holding a
lone surrogate (what ``aelix -p`` makes of a byte that is not UTF-8 in its
argument on POSIX) is written and read back as it was, where a UTF-8 write of it
raised ``UnicodeEncodeError`` and took ``/resume``, ``aelix -r`` and every
``aelix sessions`` verb with it (``test_session_list_cache_951.py``).

WHAT IT DOES NOT SAVE. ``JsonlSessionRepo.list`` still opens every session file
of the folder for its header line before this cache is consulted, so an
unchanged file is opened for that line only (and ``/resume`` reads the
highlighted row's tail for its detail lines). A file rewritten in place to the
same size within the same ``mtime_ns`` keeps its old facts until one of the
three changes. A listing that finds no session file does not read or prune its
folder's cache.

PRUNED ON EVERY WRITE. An entry is kept only for a file listed in this call or
still present on disk, so a removed, archived or trashed session's entry goes at
the next listing of its folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The cache's file name inside a session folder. Not ``*.jsonl``.
CACHE_NAME = ".aelix-list-cache.json"

#: Bumped when an entry's shape changes; a cache of another version is ignored.
CACHE_VERSION = 1

#: The longest text a cached name or first message keeps, after the label's own
#: cleaning (``session_labels._for_row``). A row is about as wide as the terminal
#: (``/resume`` and the ``aelix -r`` menu size it from the columns), and every
#: codepoint but a zero-width one takes a cell, so 1,024 fills a row on a
#: terminal up to about 1,000 columns while a 300 KB first prompt stays out of
#: the cache.
TEXT_CAP = 1024

Identity = tuple[int, int, int]


@dataclass(frozen=True)
class SessionFacts:
    """What one picker row is built from."""

    conversation: bool
    name: str | None
    first: str | None
    activity: str | None


def _cap(text: object) -> str | None:
    return text[:TEXT_CAP] if isinstance(text, str) else None


def _decode_entry(raw: object) -> tuple[Identity, SessionFacts] | None:
    if not isinstance(raw, dict):
        return None
    ident = raw.get("id")
    if (
        not isinstance(ident, list)
        or len(ident) != 3
        or not all(isinstance(n, int) and not isinstance(n, bool) for n in ident)
    ):
        return None
    conversation = raw.get("conversation")
    if not isinstance(conversation, bool):
        return None
    texts = [raw.get(key) for key in ("name", "first", "activity")]
    if any(t is not None and not isinstance(t, str) for t in texts):
        return None
    name, first, activity = texts
    return (ident[0], ident[1], ident[2]), SessionFacts(conversation, name, first, activity)


def load(folder: Path) -> dict[str, tuple[Identity, SessionFacts]]:
    """The cached facts of ``folder``'s files by file name; empty when there are none."""

    try:
        return _load(folder)
    except Exception:  # noqa: BLE001 — a hint only: a cache that will not read is no cache
        return {}


def _load(folder: Path) -> dict[str, tuple[Identity, SessionFacts]]:
    raw = json.loads((folder / CACHE_NAME).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
        return {}
    files = raw.get("files")
    if not isinstance(files, dict):
        return {}
    out: dict[str, tuple[Identity, SessionFacts]] = {}
    for name, entry in files.items():
        decoded = _decode_entry(entry)
        if isinstance(name, str) and decoded is not None:
            out[name] = decoded
    return out


def prune(
    folder: Path, entries: dict[str, tuple[Identity, SessionFacts]], listed: set[str]
) -> bool:
    """Drop, in place, the entries of files neither ``listed`` nor on disk.

    Returns whether any was dropped. A file left out of a listing on purpose
    (``/resume`` leaves out the session that is open) keeps its entry.
    """

    gone = [name for name in entries if name not in listed and not _present(folder, name)]
    for name in gone:
        del entries[name]
    return bool(gone)


def _present(folder: Path, name: str) -> bool:
    try:
        return (folder / name).is_file()
    except Exception:  # noqa: BLE001 — a name no file can have is not on disk
        return False


def save(folder: Path, entries: dict[str, tuple[Identity, SessionFacts]]) -> bool:
    """Replace ``folder``'s cache with ``entries`` in one ``os.replace``.

    Returns whether the cache was written; a failure of any kind leaves the old
    cache (or none) in place and raises nothing.
    """

    tmp: str | None = None
    try:
        files: dict[str, Any] = {}
        for name, (ident, facts) in sorted(entries.items()):
            files[name] = {
                "id": list(ident),
                "conversation": facts.conversation,
                "name": _cap(facts.name),
                "first": _cap(facts.first),
                "activity": _cap(facts.activity),
            }
        # ASCII with escapes: a lone surrogate is written as ``\udcXX`` and read
        # back as it was; written as UTF-8 it raised UnicodeEncodeError.
        payload = json.dumps({"version": CACHE_VERSION, "files": files}, ensure_ascii=True)
        fd, tmp = tempfile.mkstemp(prefix=CACHE_NAME + ".", suffix=".tmp", dir=folder)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(payload)
        os.replace(tmp, folder / CACHE_NAME)
        tmp = None
        return True
    except Exception:  # noqa: BLE001 — a cache that cannot be written is no cache
        return False
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


__all__ = ["CACHE_NAME", "CACHE_VERSION", "TEXT_CAP", "SessionFacts", "load", "prune", "save"]
