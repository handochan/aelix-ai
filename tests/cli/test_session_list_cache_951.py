"""#951 — the resume pickers' row facts come from a per-folder cache.

Measured on 45a7753e (``.omc/specs/release-013/951-952/``, ``time_picker2.py``):
listing a folder of 300 sessions of 1.2 MB took 1.67 s, 1.64 s of it the
labels, because every file over 1 MiB was decoded whole for its saved name, and
a folder of 200 sessions of 249 KB took 0.27 s, 0.22 s of it ``-c``'s
conversation check, on every listing. Now each file's four row facts are kept in
``.aelix-list-cache.json`` in its folder, by name, under the file's
``(inode, size, mtime_ns)``; an unchanged file is not read again, and a file
over 1 MiB is named from its ``"session_info"`` lines alone (ADR-0328).

The session files are written by the real ``Session`` API under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.session import jsonl_repo as jsonl_repo_module
from aelix_agent_core.session.fs import LocalFileSystem
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
)
from aelix_ai.messages import AssistantMessage, TextContent, UserMessage
from aelix_coding_agent.cli import session_labels as labels_mod

CACHE = ".aelix-list-cache.json"
_BIG = 1_100_000  # over jsonl_repo._CONVERSATION_SCAN_MAX_BYTES (1 MiB)


def _user(text: str) -> UserMessage:
    return UserMessage(content=[TextContent(text=text)])


async def _folder(tmp_path: Path, n: int = 3) -> tuple[JsonlSessionRepo, str, list[Any]]:
    repo = JsonlSessionRepo(fs=LocalFileSystem(), sessions_root=str(tmp_path / "sroot"))
    cwd = str(tmp_path / "proj")
    Path(cwd).mkdir(parents=True, exist_ok=True)
    for i in range(n):
        session = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
        await session.append_message(_user(f"task-{i}"))
        await session.append_message(AssistantMessage(content=[TextContent(text="ok")]))
    return repo, cwd, await _list(repo, cwd)


async def _list(repo: JsonlSessionRepo, cwd: str) -> list[Any]:
    return await repo.list(JsonlSessionListOptions(cwd=cwd))


def _labels(metas: list[Any]) -> list[str]:
    return [
        labels_mod.session_choice_label(m, 1e9)
        for m in labels_mod.by_recent_activity(labels_mod.with_conversation(metas))
    ]


def _count_reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Every way the label code reads a session file, counted."""

    counts: dict[str, int] = {}

    def wrap(owner: Any, name: str, *, static: bool = False) -> None:
        real = getattr(owner, name, None)
        if real is None:
            return

        def counting(*a: Any, **k: Any) -> Any:
            counts[name] = counts.get(name, 0) + 1
            return real(*a, **k)

        monkeypatch.setattr(owner, name, staticmethod(counting) if static else counting)

    wrap(jsonl_repo_module.JsonlSessionRepo, "_read_conversation", static=True)
    wrap(jsonl_repo_module, "_parse_jsonl_content")
    for name in ("_parse_jsonl_content", "_read_head", "_read_tail", "_scan_name"):
        wrap(labels_mod, name)
    return counts


def _forget() -> None:
    """What a new aelix process starts with: no in-memory facts."""

    labels_mod._FACTS.clear() if hasattr(labels_mod, "_FACTS") else None


# === an unchanged file is not read again ======================================


async def test_a_second_listing_reads_no_session_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 45a7753e: every listing decodes every file again (3 decodes, 3 heads, ...)."""

    repo, cwd, metas = await _folder(tmp_path)
    first = _labels(metas)
    assert len(first) == 3 and all("task-" in label for label in first), first
    _forget()
    counts = _count_reads(monkeypatch)
    again = _labels(await _list(repo, cwd))
    assert again == first
    assert counts == {}, counts


async def test_a_changed_file_is_read_again(tmp_path: Path) -> None:
    repo, cwd, metas = await _folder(tmp_path, 1)
    assert "task-0" in _labels(metas)[0]
    session = await repo.open(metas[0])
    await session.append_session_name("renamed-after-listing")
    _forget()
    assert "renamed-after-listing" in _labels(await _list(repo, cwd))[0]


async def test_the_cache_is_one_file_beside_the_sessions_and_is_not_a_session(
    tmp_path: Path,
) -> None:
    """FAILS on 45a7753e: no cache file is written."""

    repo, cwd, metas = await _folder(tmp_path)
    _labels(metas)
    folder = Path(metas[0].path).parent
    cache = folder / CACHE
    assert cache.is_file()
    assert sorted(p.name for p in folder.iterdir() if not p.name.endswith(".jsonl")) == [CACHE]
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert sorted(data["files"]) == sorted(Path(m.path).name for m in metas)
    stat = os.stat(metas[0].path)
    entry = data["files"][Path(metas[0].path).name]
    assert entry["id"] == [stat.st_ino, stat.st_size, stat.st_mtime_ns]
    assert entry["conversation"] is True
    # Every "pick a recent session" path reads *.jsonl only.
    assert [m.path for m in await _list(repo, cwd)] == [m.path for m in metas]
    newest = await repo.find_most_recent(cwd)
    assert newest is not None and newest.path.endswith(".jsonl")


# === never trusted for more than a hint =======================================


def _spoof(cache: Path, **override: Any) -> None:
    data = json.loads(cache.read_text(encoding="utf-8"))
    for entry in data["files"].values():
        entry.update(name="SPOOFED")
    data.update(override)
    cache.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize(
    "broken",
    [
        "not json",
        "[]",
        "null",
        "other-version",
        "files-a-list",
        "bad-entry",
        "bad-id",
        "bad-text",
        "long-id",
        "too-deep",
    ],
)
async def test_a_corrupt_or_foreign_cache_is_ignored_and_replaced(
    tmp_path: Path, broken: str
) -> None:
    repo, cwd, metas = await _folder(tmp_path, 1)
    _labels(metas)
    cache = Path(metas[0].path).parent / CACHE
    name = Path(metas[0].path).name
    if broken == "other-version":
        _spoof(cache, version=99)
    elif broken == "files-a-list":
        cache.write_text(json.dumps({"version": 1, "files": []}), encoding="utf-8")
    elif broken in ("bad-entry", "bad-id", "bad-text", "long-id"):
        _spoof(cache)
        data = json.loads(cache.read_text(encoding="utf-8"))
        if broken == "bad-entry":
            data["files"][name]["conversation"] = "yes"
        elif broken == "bad-text":
            data["files"][name]["name"] = 5  # a name that is not text
        elif broken == "long-id":  # the file's identity and one number more
            data["files"][name]["id"] = [*data["files"][name]["id"], 0]
        else:
            data["files"][name]["id"] = [True, *data["files"][name]["id"][1:]]
        cache.write_text(json.dumps(data), encoding="utf-8")
    elif broken == "too-deep":  # RecursionError out of json.loads, not ValueError
        cache.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    else:
        cache.write_text(broken, encoding="utf-8")
    _forget()
    labels = _labels(await _list(repo, cwd))
    assert len(labels) == 1 and "task-0" in labels[0] and "SPOOFED" not in labels[0]
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["version"] == 1 and data["files"][name]["first"] == "task-0"


def test_the_cache_keeps_at_most_text_cap_characters_of_a_text(tmp_path: Path) -> None:
    from aelix_coding_agent.cli import session_index

    long = "x" * (session_index.TEXT_CAP + 500)
    facts = session_index.SessionFacts(True, long, long, long)
    assert session_index.save(tmp_path, {"a.jsonl": ((1, 2, 3), facts)})
    ident, loaded = session_index.load(tmp_path)["a.jsonl"]
    assert ident == (1, 2, 3)
    assert {len(loaded.name or ""), len(loaded.first or ""), len(loaded.activity or "")} == {
        session_index.TEXT_CAP
    }


async def test_a_listed_row_still_answers_what_its_facts_did_not_keep(tmp_path: Path) -> None:
    """A named session's first message, and a session with no conversation's last activity."""

    repo, cwd, metas = await _folder(tmp_path, 1)
    session = await repo.open(metas[0])
    await session.append_session_name("named")
    empty = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    await empty.append_model_change("scripted", "s-1")
    listed = await _list(repo, cwd)
    named = next(m for m in listed if m.path == metas[0].path)
    bare = next(m for m in listed if m.path != metas[0].path)
    _forget()
    labels_mod.with_conversation(listed)
    assert labels_mod.session_display_name(named.path) == "named"
    assert labels_mod.first_user_message(named.path) == "task-0"
    assert labels_mod.last_activity(bare.path) is not None


async def test_an_entry_of_a_gone_file_is_pruned_and_one_left_out_is_kept(
    tmp_path: Path,
) -> None:
    repo, cwd, metas = await _folder(tmp_path)
    _labels(metas)
    cache = Path(metas[0].path).parent / CACHE
    Path(metas[0].path).unlink()
    remaining = await _list(repo, cwd)
    _forget()
    # /resume leaves out the session that is open: its entry stays.
    _labels([m for m in remaining if m.path != metas[1].path])
    names = sorted(json.loads(cache.read_text(encoding="utf-8"))["files"])
    assert names == sorted(Path(m.path).name for m in metas[1:])


async def test_a_cache_write_that_fails_keeps_the_listing_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to replace a file another process holds open; simulated here."""

    from aelix_coding_agent.cli import session_index

    repo, cwd, metas = await _folder(tmp_path, 2)
    _labels(metas)
    folder = Path(metas[0].path).parent
    before = (folder / CACHE).read_bytes()
    session = await repo.open(metas[0])
    await session.append_session_name("renamed")

    def refuse(src: Any, dst: Any) -> None:
        raise PermissionError(13, "The process cannot access the file", str(dst))

    monkeypatch.setattr(session_index.os, "replace", refuse)
    _forget()
    labels = _labels(await _list(repo, cwd))
    assert any("renamed" in label for label in labels), labels
    assert (folder / CACHE).read_bytes() == before
    assert sorted(p.name for p in folder.iterdir() if not p.name.endswith(".jsonl")) == [CACHE]


@pytest.mark.parametrize("where", ["first", "name"])
async def test_a_lone_surrogate_in_a_row_lists_and_is_cached(tmp_path: Path, where: str) -> None:
    """FAILS on 94906c35: ``save`` raised UnicodeEncodeError out of every listing.

    ``aelix -p`` with a byte that is not UTF-8 in its argument on POSIX gets a
    lone surrogate from Python's argv decoding, and the session file keeps it
    as a JSON escape (verify r1 F2, ``probe_surrogate_cache.py``; base 45a7753e
    lists the row).
    """

    from aelix_coding_agent.cli import session_index

    repo, cwd, metas = await _folder(tmp_path, 1)
    path = Path(metas[0].path)
    text = "caf\udce9 list"
    if where == "first":
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [line.replace("task-0", "caf\\udce9 list") for line in lines]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        with open(path, "ab") as handle:
            handle.write(_name_record(path, text) + b"\n")
    _forget()
    first = _labels(await _list(repo, cwd))
    assert len(first) == 1 and text in first[0], first
    cache = path.parent / CACHE
    assert cache.read_bytes().isascii()
    assert session_index.load(path.parent)[path.name][1].__getattribute__(where) == text
    _forget()
    assert _labels(await _list(repo, cwd)) == first


def test_save_writes_every_text_back_as_it_was(tmp_path: Path) -> None:
    from aelix_coding_agent.cli import session_index

    odd = "\udce9 \ud800 \u00e9 \U0001f600 \x00"
    facts = session_index.SessionFacts(True, odd, odd, odd)
    assert session_index.save(tmp_path, {"a.jsonl": ((1, 2, 3), facts)})
    assert session_index.load(tmp_path) == {"a.jsonl": ((1, 2, 3), facts)}


def test_a_cache_that_cannot_be_written_for_any_reason_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aelix_coding_agent.cli import session_index

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError("not an OSError")

    monkeypatch.setattr(session_index.json, "dumps", boom)
    facts = session_index.SessionFacts(True, "n", None, None)
    assert session_index.save(tmp_path, {"a.jsonl": ((1, 2, 3), facts)}) is False
    assert list(tmp_path.iterdir()) == []


def _name_record(path: Path, name: str) -> bytes:
    """A ``session_info`` record naming the session, on the end of its branch (JSON-escaped)."""

    last = json.loads(path.read_bytes().splitlines()[-1])
    record = {
        "type": "session_info",
        "id": "n1",
        "parentId": last["id"],
        "timestamp": "2026-12-16T00:00:00.000Z",
        "name": name,
    }
    return json.dumps(record).encode()


def _same_length_edit(path: Path) -> bytes:
    data = path.read_bytes()
    assert data.count(b"task-0") == 1
    return data.replace(b"task-0", b"task-9")


@pytest.mark.parametrize("what", ["inode", "mtime", "size"])
async def test_each_part_of_the_identity_alone_makes_the_file_read_again(
    tmp_path: Path, what: str
) -> None:
    """Codex r1: the append in ``test_a_changed_file_is_read_again`` changes the size too.

    Each row changes one of ``(inode, size, mtime_ns)`` and keeps the other two,
    so a cache that ignored that one would show the old label.
    """

    repo, cwd, metas = await _folder(tmp_path, 1)
    path = Path(metas[0].path)
    assert "task-0" in _labels(metas)[0]
    before = os.stat(path)
    if what == "inode":  # new bytes of the same length, moved over it, mtime put back
        spare = path.with_name("spare.tmp")
        spare.write_bytes(_same_length_edit(path))
        os.utime(spare, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(spare, path)
    elif what == "mtime":  # the same file and length, written in place, a later mtime
        edited = _same_length_edit(path)
        with open(path, "r+b") as handle:
            handle.write(edited)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    else:  # in place, one record longer, mtime put back
        record = _name_record(path, "task-9")
        with open(path, "ab") as handle:
            handle.write(record + b"\n")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(path)
    changed = {
        "inode": after.st_ino != before.st_ino,
        "size": after.st_size != before.st_size,
        "mtime": after.st_mtime_ns != before.st_mtime_ns,
    }
    assert changed == {key: key == what for key in changed}, changed
    _forget()
    label = _labels(await _list(repo, cwd))[0]
    assert "task-9" in label and "task-0" not in label, label


async def test_prune_looks_on_disk_only_for_entries_this_listing_did_not_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listed file is known to be there: no stat for it (idx-10 survived without this)."""

    from aelix_coding_agent.cli import session_index

    repo, cwd, metas = await _folder(tmp_path, 3)
    _labels(metas)
    asked: list[str] = []
    real = session_index._present

    def spy(folder: Path, name: str) -> bool:
        asked.append(name)
        return real(folder, name)

    monkeypatch.setattr(session_index, "_present", spy)
    _forget()
    _labels([m for m in metas if m.path != metas[0].path])
    assert asked == [Path(metas[0].path).name]


# === a file over 1 MiB ========================================================


async def _big(tmp_path: Path, *tail: bytes) -> tuple[JsonlSessionRepo, str, Any]:
    repo, cwd, metas = await _folder(tmp_path, 1)
    session = await repo.open(metas[0])
    await session.append_session_name("early-name")
    await session.append_message(_user("x" * _BIG))
    await session.append_session_name("late-name")
    if tail:
        with open(metas[0].path, "ab") as handle:
            for line in tail:
                handle.write(line + b"\n")
    assert os.stat(metas[0].path).st_size > jsonl_repo_module._CONVERSATION_SCAN_MAX_BYTES
    return repo, cwd, metas[0]


async def test_a_file_over_1_mib_is_not_decoded_whole_for_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on 45a7753e: the label decodes the 1.1 MB file to find ``late-name``."""

    repo, cwd, meta = await _big(tmp_path)
    _forget()
    (Path(meta.path).parent / CACHE).unlink(missing_ok=True)
    counts = _count_reads(monkeypatch)
    labels = _labels([meta])
    assert len(labels) == 1 and "late-name" in labels[0], labels
    assert counts.get("_parse_jsonl_content", 0) == 0, counts


def _record(**fields: Any) -> bytes:
    base = {"id": f"raw-{len(fields)}", "parentId": None, "timestamp": "2026-12-16T00:00:00Z"}
    return json.dumps({**base, **fields}).encode()


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(b'{"type": "session_info", "name": "broken', id="cut-json"),
        pytest.param(_record(type="session_info", name=17), id="name-not-text"),
        pytest.param(b'{"type": "session_info", "name": "no-id"}', id="no-id"),
        pytest.param(
            _record(
                type="message",
                message={"role": "user", "content": [{"type": "text", "text": "session_info"}]},
            ),
            id="message-text",
        ),
        pytest.param(b"\xff\xfe" + b'"session_info"', id="not-utf8"),
    ],
)
async def test_a_line_that_is_not_a_name_record_does_not_name_a_big_file(
    tmp_path: Path, line: bytes
) -> None:
    """The newest line holding ``"session_info"`` that the storage decodes as a name wins."""

    repo, cwd, meta = await _big(tmp_path, line)
    _forget()
    (Path(meta.path).parent / CACHE).unlink(missing_ok=True)
    assert labels_mod.session_display_name(meta.path) == "late-name"
    assert "late-name" in _labels([meta])[0]


async def test_a_big_file_with_no_name_is_labelled_by_its_first_message(tmp_path: Path) -> None:
    repo, cwd, metas = await _folder(tmp_path, 1)
    session = await repo.open(metas[0])
    await session.append_message(_user("y" * _BIG))
    _forget()
    assert labels_mod.session_display_name(metas[0].path) is None
    assert "task-0" in _labels(metas)[0]


# === what a row keeps =========================================================


async def test_a_long_first_message_is_cached_cut_and_labels_the_row_as_before(
    tmp_path: Path,
) -> None:
    repo = JsonlSessionRepo(fs=LocalFileSystem(), sessions_root=str(tmp_path / "sroot"))
    cwd = str(tmp_path / "proj")
    session = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    await session.append_message(_user("opening\n\n" + "z" * 300_000))
    await session.append_message(AssistantMessage(content=[TextContent(text="ok")]))
    metas = await _list(repo, cwd)
    _forget()
    uncached = labels_mod.session_choice_label(metas[0], 1e9, width=200)
    labels_mod.with_conversation(metas)
    cached = labels_mod.session_choice_label(metas[0], 1e9, width=200)
    assert cached == uncached and "opening zzz" in cached
    entry = json.loads((Path(metas[0].path).parent / CACHE).read_text(encoding="utf-8"))
    first = next(iter(entry["files"].values()))["first"]
    assert first.startswith("opening zzz") and len(first) == 1024


def test_row_text_is_cleaned_capped_and_as_truthy_as_it_was() -> None:
    for_row = labels_mod._for_row
    assert for_row(None) is None
    assert for_row("") == ""
    assert for_row("a\n\tb\x9bc") == "a b c"
    assert for_row("\x01\x02") == " "
    assert len(for_row("w " * 5000) or "") == 1024
