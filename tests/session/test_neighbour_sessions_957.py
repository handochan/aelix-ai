"""#957 — two directories can share one session folder; the header says whose a session is.

``/a/b-c`` and ``/a-b/c`` both encode to ``--a-b-c--``. On b0e5f241 (0.1.3)
``JsonlSessionRepo.list(cwd)`` and ``find_most_recent(cwd)`` (``aelix -c``) returned
whatever that folder held. Both now leave out a session whose header names a DIFFERENT
directory saved in the SAME folder (``is_neighbour_session``, ADR-0330), and nothing
else: a session with no readable directory, or one whose own folder was moved or
copied here by hand, stays as it was.

Windows is judged here by the shape of its paths, on every platform: no test needs a
Windows machine, and none was run on one by hand.
"""

from __future__ import annotations

import json
import os
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from aelix_agent_core.session import jsonl_repo
from aelix_agent_core.session.jsonl_repo import (
    _HEADER_LINE_MAX_BYTES,
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
    _encode_cwd,
    is_neighbour_session,
    session_file_cwd,
)
from aelix_ai.messages import TextContent, UserMessage

HERE = "/x/a/b-c"
WIN = "C:\\x\\a\\b-c"


def _neighbour(theirs: str | None, mine: str, root: Path) -> bool:
    return is_neighbour_session(theirs, mine, root / _encode_cwd(mine))


# === the rule =================================================================


@pytest.mark.parametrize(
    "theirs, mine",
    [
        ("/x/a-b/c", HERE),
        ("/x/a/b/c", HERE),
        ("/x-a/b-c", HERE),
        ("/x/a:b-c", HERE),
        ("/x/a\\b-c", HERE),  # a POSIX name may hold a backslash: /x/a\b-c is not /x/a/b-c
        ("C:\\x\\a-b\\c", WIN),
        ("C:/x/a-b/c", WIN),
        ("\\\\srv\\share\\a-b\\c", "\\\\srv\\share\\a\\b-c"),
    ],
)
def test_another_directory_saved_in_this_folder_is_a_neighbour(
    tmp_path: Path, theirs: str, mine: str
) -> None:
    assert _encode_cwd(theirs) == _encode_cwd(mine)  # or the row tests nothing
    assert _neighbour(theirs, mine, tmp_path)
    assert _neighbour(mine, theirs, tmp_path)


@pytest.mark.parametrize(
    "theirs, mine",
    [
        (HERE, HERE),
        (WIN, WIN),
        ("C:/x/a/b-c", WIN),  # one directory, spelled with either separator
        ("C:\\x/a\\b-c", WIN),
        ("//srv/share/a/b-c", "\\\\srv\\share\\a\\b-c"),
    ],
)
def test_this_directory_however_it_is_spelled_is_not(
    tmp_path: Path, theirs: str, mine: str
) -> None:
    assert _encode_cwd(theirs) == _encode_cwd(mine)
    assert not _neighbour(theirs, mine, tmp_path)


@pytest.mark.parametrize("theirs", [None, "", "/old/place", "/x/a/b-c/", "proj"])
def test_no_directory_or_one_saved_in_another_folder_is_not(
    tmp_path: Path, theirs: str | None
) -> None:
    """A folder moved, renamed or copied here by hand keeps its sessions."""

    assert not _neighbour(theirs, HERE, tmp_path)


# --- letter case --------------------------------------------------------------


@pytest.fixture
def one_folder_for_any_case(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A disk that keeps one entry for names differing in case or normalization.

    NTFS and the default APFS do. Only folders under ``tmp_path`` exist on it.
    """

    def samefile(a: object, b: object) -> bool:
        if not str(a).startswith(str(tmp_path)):
            raise FileNotFoundError(a)
        return jsonl_repo._fold(str(a)) == jsonl_repo._fold(str(b))

    monkeypatch.setattr(jsonl_repo.os.path, "samefile", samefile)


@pytest.mark.usefixtures("one_folder_for_any_case")
@pytest.mark.parametrize(
    "theirs, mine, neighbour",
    [
        ("c:\\X\\A\\b-c", WIN, False),  # the same directory: cd keeps the case that was typed
        ("c:/x/a/B-C", WIN, False),
        ("c:\\X\\A-b\\c", WIN, True),
        ("/X/A-b/c", HERE, True),
        ("/x/A/b-c", HERE, False),
        (unicodedata.normalize("NFD", "/x/é/b-c"), "/x/é/b-c", False),
        (unicodedata.normalize("NFD", "/x/é-b/c"), "/x/é/b-c", True),
        ("/y/a/b-c", HERE, False),  # not the same name in any case: another folder
    ],
)
def test_case_on_a_disk_that_ignores_it(
    tmp_path: Path, theirs: str, mine: str, neighbour: bool
) -> None:
    assert _neighbour(theirs, mine, tmp_path) is neighbour


def test_case_on_a_disk_that_keeps_it_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/X/A-b/c`` is saved in a folder of its own there, so its session was put here by hand."""

    monkeypatch.setattr(jsonl_repo.os.path, "samefile", lambda a, b: str(a) == str(b))
    assert not _neighbour("/X/A-b/c", HERE, tmp_path)


def test_two_directories_that_exist_are_told_apart_by_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Proj`` and ``proj`` on a case-sensitive volume, the sessions on one that is not."""

    monkeypatch.setattr(
        jsonl_repo.os.path, "samefile", lambda a, b: str(a).startswith(str(tmp_path))
    )
    assert _neighbour("/vol/Proj", "/vol/proj", tmp_path)


def _link_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"no symbolic links here: {exc}")


def test_a_link_to_this_directory_is_this_directory(tmp_path: Path) -> None:
    (tmp_path / "a-b" / "c").mkdir(parents=True)
    (tmp_path / "a").mkdir()
    _link_or_skip(tmp_path / "a" / "b-c", tmp_path / "a-b" / "c")
    theirs, mine = str(tmp_path / "a" / "b-c"), str(tmp_path / "a-b" / "c")
    assert _encode_cwd(theirs) == _encode_cwd(mine)
    assert not _neighbour(theirs, mine, tmp_path / "root")


def test_a_folder_linked_to_another_by_hand_keeps_its_sessions(tmp_path: Path) -> None:
    """A renamed project whose new folder is a link to the old one still sees its past."""

    (tmp_path / _encode_cwd("/old/name")).mkdir()
    _link_or_skip(tmp_path / _encode_cwd("/new/name"), tmp_path / _encode_cwd("/old/name"))
    assert not _neighbour("/old/name", "/new/name", tmp_path)


def test_a_directory_no_disk_can_hold_is_judged_by_its_spelling(tmp_path: Path) -> None:
    """A NUL in a header makes ``stat`` raise ``ValueError``, not ``OSError``."""

    assert _neighbour("/x/a\0/b", "/x/a\0-b", tmp_path)
    assert not _neighbour("/x/A\0/b", "/x/a\0-b", tmp_path)


# === the header ===============================================================


@pytest.mark.parametrize(
    "first_line, cwd",
    [
        (b'{"type": "session", "cwd": "/x/y"}\n', "/x/y"),
        (b'{"type": "session", "cwd": "/x/y"}\r\nmore\n', "/x/y"),
        (b'{"type": "session", "cwd": "/x/y"}', "/x/y"),
        (b'{"type": "session", "cwd": ""}\n', None),
        (b'{"type": "session", "cwd": 7}\n', None),
        (b'{"type": "session"}\n', None),
        (b'["cwd"]\n', None),
        (b"not json\n", None),
        (b"\n", None),
        (b"", None),
    ],
    ids=[
        "lf", "crlf", "no-newline", "empty-cwd", "number", "no-cwd",
        "array", "not-json", "blank", "empty-file",
    ],
)
def test_the_directory_a_header_names(tmp_path: Path, first_line: bytes, cwd: str | None) -> None:
    path = tmp_path / "s.jsonl"
    path.write_bytes(first_line)
    assert session_file_cwd(path) == cwd


def test_a_header_nested_too_deep_names_no_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Forced: how deep is too deep differs by Python version and platform."""

    def too_deep(_text: str) -> object:
        raise RecursionError

    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"cwd": "/x/y"}\n')
    monkeypatch.setattr(jsonl_repo.json, "loads", too_deep)
    assert session_file_cwd(path) is None


def test_a_header_that_cannot_be_read_is_not_a_header_without_one(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        session_file_cwd(tmp_path / "gone.jsonl")


@pytest.mark.parametrize("end", [b'"}\n', b""], ids=["ended", "never-ended"])
def test_a_first_line_past_the_cap_is_one_that_cannot_be_read(tmp_path: Path, end: bytes) -> None:
    """FAILS on 49bf0d4a: it named nobody, where ``repo.list`` reads all of it."""

    path = tmp_path / "s.jsonl"
    path.write_bytes(b'{"cwd": "/x/y", "pad": "' + b"p" * _HEADER_LINE_MAX_BYTES + end)
    with pytest.raises(OSError, match="^it is longer than 64 KiB$"):
        session_file_cwd(path)
    assert not JsonlSessionRepo._is_valid_session_file(path)  # as before: ``-c`` skips it


# === the repository ===========================================================


async def _session(repo: JsonlSessionRepo, cwd: str, mtime: int) -> str:
    session = await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    await session.append_message(UserMessage(content=[TextContent(text=f"in {cwd}")]))
    path = (await session.get_metadata()).path
    os.utime(path, (mtime, mtime))
    return path


async def _twins(tmp_path: Path) -> tuple[JsonlSessionRepo, str, str, str, str]:
    """Two projects, one folder, a session each; the second project's is newer."""

    one, two = str(tmp_path / "a" / "b-c"), str(tmp_path / "a-b" / "c")
    repo = JsonlSessionRepo(sessions_root=str(tmp_path / "root"))
    first = await _session(repo, one, 1_700_000_000)
    second = await _session(repo, two, 1_700_000_100)
    assert Path(first).parent == Path(second).parent  # or nothing here tests anything
    return repo, one, two, first, second


async def _paths(repo: JsonlSessionRepo, cwd: str | None) -> list[str]:
    return sorted(m.path for m in await repo.list(JsonlSessionListOptions(cwd=cwd)))


async def test_a_directory_lists_its_own_sessions_only(tmp_path: Path) -> None:
    """FAILS on b0e5f241: each project listed both."""

    repo, one, two, first, second = await _twins(tmp_path)
    assert await _paths(repo, one) == [first]
    assert await _paths(repo, two) == [second]
    assert await _paths(repo, None) == sorted([first, second])  # ``--session <id>`` anywhere


async def test_a_session_copied_in_from_another_folder_stays_listed(tmp_path: Path) -> None:
    repo, one, _two, first, _second = await _twins(tmp_path)
    moved = Path(first).with_name("moved.jsonl")
    lines = Path(first).read_text(encoding="utf-8").splitlines()
    header = json.loads(lines[0]) | {"cwd": str(tmp_path / "somewhere" / "else")}
    moved.write_bytes(("\n".join([json.dumps(header), *lines[1:]]) + "\n").encode("utf-8"))
    os.utime(moved, (1_700_000_200, 1_700_000_200))
    assert await _paths(repo, one) == sorted([first, str(moved)])
    most_recent = await repo.find_most_recent(one)
    assert most_recent is not None and most_recent.path == str(moved)


async def test_continue_takes_this_directorys_newest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on b0e5f241: ``-c`` in the first project opened the second's, which is newer.

    And the neighbour's file is judged by its first line, not read for a conversation.
    """

    repo, one, two, first, second = await _twins(tmp_path)
    read: list[Path] = []
    real = JsonlSessionRepo._has_conversation

    def spy(path: Path) -> bool:
        read.append(path)
        return real(path)

    monkeypatch.setattr(JsonlSessionRepo, "_has_conversation", staticmethod(spy))
    mine = await repo.find_most_recent(one)
    assert mine is not None and mine.path == first
    assert read == [Path(first)]
    theirs = await repo.find_most_recent(two)
    assert theirs is not None and theirs.path == second
    # On a disk that ignores letter case (macOS, Windows) /A-B/c is saved in this folder too.
    await _session(repo, str(tmp_path / "A-B" / "c"), 1_700_000_200)
    mine = await repo.find_most_recent(one)
    assert mine is not None and mine.path == first


async def test_continue_finds_nothing_when_only_a_neighbour_has_sessions(tmp_path: Path) -> None:
    """FAILS on b0e5f241: it returned the neighbour's."""

    repo, one, _two, first, _second = await _twins(tmp_path)
    Path(first).unlink()
    assert await repo.find_most_recent(one) is None


async def test_continue_reads_each_header_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on bea497e5: whose a session is was asked of the file again after the first look
    had read its header, up to another 128 KiB from the disk on Python 3.14."""

    repo, _one, two, first, second = await _twins(tmp_path)
    opened: list[tuple[str, str]] = []

    def spy(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened.append((str(file), mode))
        return open(file, mode, *args, **kwargs)

    monkeypatch.setattr(jsonl_repo, "open", spy, raising=False)
    found = await repo.find_most_recent(two)
    assert found is not None and found.path == second
    # Both headers, then the conversation of the newest.
    assert sorted(opened) == sorted([(first, "rb"), (second, "rb"), (second, "r")])
