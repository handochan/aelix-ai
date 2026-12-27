"""#957 — ``/resume`` offers this directory's sessions, not those of one that shares its folder.

``<tmp>/a/b-c`` and ``<tmp>/a-b/c`` are saved in one session folder. On b0e5f241 (0.1.3)
the picker listed both projects' sessions and opened on the newest, the neighbour's.
The real ``run_tui`` against the real repository; the picker's answer is Enter.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aelix_agent_core.session.jsonl_repo import JsonlSessionRepo

from tests.tui.test_resume_pickers_skip_empty_754 import _drive_resume, _write


async def _twins(tmp_path: Path) -> tuple[JsonlSessionRepo, str, str]:
    one, two = tmp_path / "a" / "b-c", tmp_path / "a-b" / "c"
    one.mkdir(parents=True)
    two.mkdir(parents=True)
    return JsonlSessionRepo(sessions_root=str(tmp_path / "sroot")), str(one), str(two)


async def test_resume_offers_this_directorys_sessions_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on b0e5f241: two rows, "from-two" first, and Enter opened it."""

    repo, one, two = await _twins(tmp_path)
    mine = await _write(repo, one, "conversation", "from-one", 0)
    theirs = await _write(repo, two, "conversation", "from-two", 1)
    active = await _write(repo, one, "empty", "", 2)
    assert Path(mine).parent == Path(theirs).parent  # one folder, or this tests nothing
    seen, runtime, _ = await _drive_resume(monkeypatch, repo, one, active)
    assert len(seen["options"]) == 1 and "from-one" in seen["options"][0], seen
    assert runtime.switch_calls == [mine]


async def test_resume_with_only_a_neighbours_sessions_says_there_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAILS on b0e5f241: the picker opened with the neighbour's row."""

    repo, one, two = await _twins(tmp_path)
    await _write(repo, two, "conversation", "from-two", 0)
    active = await _write(repo, one, "empty", "", 1)
    seen, runtime, commits = await _drive_resume(monkeypatch, repo, one, active)
    assert "options" not in seen and runtime.switch_calls == []
    assert any("No other sessions to resume in this folder." in c for c in commits), commits
