"""The update notice on the real launch path.

Everything here goes through the production ``run_tui``. The decision logic has
its own 38 unit tests; what these measure is the part a unit test cannot — that
the check is actually started, actually gated, actually committed to scrollback
where it survives the chrome's repaint, and that no failure of it can keep a
user out of their REPL.

WHY NOT stderr. ``cli/entry.py`` records the measurement: a line written to
stderr before ``run_tui`` paints is erased by the chrome's repaint. That is why
the #98 unrunnable-model warning is suppressed for first-run users, and it is
why this notice is a scrollback commit instead.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from aelix_coding_agent.tui.chrome import AelixChrome
from aelix_coding_agent.tui.shell import run_tui

from tests.tui.test_run_tui_smoke import (
    FakeHarness,
    FakeRuntime,
    _harness_chrome,
    _quit_within,
    _spy_commits,
    _wait,
)


def _feed(version: str, prerelease: bool = True) -> dict[str, Any]:
    tag = "v" + version.replace("b", "-beta.")
    return {
        "schemaVersion": 1,
        "latest": {
            "version": version,
            "tag": tag,
            "prerelease": prerelease,
            "url": f"https://example.invalid/releases/tag/{tag}",
        },
        "latestStable": None,
    }


class _Settings:
    """The one method the launch path asks about."""

    def __init__(self, enabled: bool = True) -> None:
        self._enabled = enabled

    def get_check_for_updates(self) -> bool:
        return self._enabled


@pytest.fixture
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the agent dir at a temp dir and force a known running version.

    Without the first, the check writes its cache into the real ``~/.aelix``.
    Without the second, the test's verdict depends on whatever version the
    working copy happens to declare.
    """

    import aelix_coding_agent.cli.config as config

    monkeypatch.setenv("AELIX_CODING_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(config, "VERSION", "0.1.0b1")
    monkeypatch.delenv("PI_OFFLINE", raising=False)
    monkeypatch.delenv("AELIX_OFFLINE", raising=False)
    return tmp_path


def _launch(
    runtime: FakeRuntime, chrome: AelixChrome, settings: object | None
) -> asyncio.Task[int]:
    return asyncio.ensure_future(
        run_tui(
            runtime,  # type: ignore[arg-type]
            cwd=".",
            chrome=chrome,
            install_signal_handlers=False,
            settings_manager=settings,  # type: ignore[arg-type]
        )
    )


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fetch: Any,
    settings: object | None = None,
) -> list[str]:
    import aelix_coding_agent.update_check as uc

    monkeypatch.setattr(uc, "default_fetch", fetch)
    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome, _Settings() if settings is None else settings)
        await _wait(lambda: chrome.app.is_running)
        # #315: this waited for the banner and then slept 0.3 s, betting the
        # notice would be committed by then — and the teardown CANCELS the
        # output pump, so a notice still queued at /quit was dropped and the
        # "announced" cases went red on a slow loop (while the "says nothing"
        # cases passed for the wrong reason). A barrier line replaces the bet:
        # ``run_tui`` commits the notice before its input loop starts, the
        # loop echoes this line into the SAME queue behind it, and the pump
        # prints in order — so once the echo is on the glass, the notice
        # either is too or was never sent.
        pipe.send_text(f"{_BARRIER}\n")
        await _wait(
            lambda: any(_BARRIER in c for c in commits),
            what="the barrier line's echo, queued behind any update notice",
        )
        pipe.send_text("/quit\n")
        await _quit_within(task)
    return commits


_BARRIER = "update_notice_barrier"


async def test_a_newer_release_is_announced_once_with_a_command(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = await _run(monkeypatch, fetch=lambda: _feed("0.1.0b2"))
    shown = "\n".join(commits)
    assert "0.1.0b2 is available" in shown, shown[-800:]
    assert shown.count("is available") == 1
    assert "https://example.invalid/releases/tag/v0.1.0-beta.2" in shown


@pytest.mark.parametrize(
    ("method_name", "which", "command"),
    [
        ("UV_TOOL", None, "   uv tool upgrade aelix"),
        ("PIPX", None, "   pipx upgrade aelix"),
        ("INSTALL_SH" if sys.platform != "win32" else "INSTALL_PS1", "deferred", "   aelix --update"),
    ],
    ids=["uv-not-on-path", "pipx-not-on-path", "deferred"],
)
async def test_the_line_names_the_command_to_run(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, method_name: str, which: str | None, command: str
) -> None:
    """#124 (ADR-0323; R14, X14): the command on the notice line, asserted. The
    install's own command where "Update now" cannot run here (R7: ``uv`` or
    ``pipx`` not on PATH), ``aelix --update`` where it can but "Not now" was
    answered within a day. With either line removed this file stayed green in
    the first implementation, and there a uv install without ``uv`` was asked, not told."""

    import aelix_coding_agent.self_update as su
    import aelix_coding_agent.update_check as uc

    monkeypatch.setattr(uc, "detect_install_method", lambda **_: uc.InstallMethod[method_name])
    empty = _isolated / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))  # no uv, no pipx
    if which == "deferred":
        su.defer_version("0.1.0b2", time.time())
    commits = await _run(monkeypatch, fetch=lambda: _feed("0.1.0b2"))
    shown = "\n".join(commits)
    assert "0.1.0b2 is available" in shown, shown[-800:]
    assert command in shown.splitlines(), shown[-800:]


async def test_the_same_version_says_nothing(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = await _run(monkeypatch, fetch=lambda: _feed("0.1.0b1"))
    assert "is available" not in "\n".join(commits)


async def test_the_setting_turns_it_off_and_no_fetch_happens(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#84's rule made concrete: the row has a production consumer, and this is
    the test that the consumer is real rather than declared."""

    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return _feed("0.1.0b2")

    commits = await _run(monkeypatch, fetch=fetch, settings=_Settings(enabled=False))
    assert calls == [], "the check ran despite checkForUpdates being off"
    assert "is available" not in "\n".join(commits)


@pytest.mark.parametrize("var", ["PI_OFFLINE", "AELIX_OFFLINE"])
async def test_offline_suppresses_the_check_entirely(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, var: str
) -> None:
    """README.ko.md promises ``--offline`` blocks the requests aelix makes for
    itself. This is that promise, asserted."""

    monkeypatch.setenv(var, "1")
    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return _feed("0.1.0b2")

    commits = await _run(monkeypatch, fetch=fetch)
    assert calls == []
    assert "is available" not in "\n".join(commits)


async def test_a_failing_check_is_invisible_and_the_repl_still_works(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A startup complaint about a failed CHECK is worse than no check."""

    def boom() -> dict[str, Any]:
        raise OSError("no network")

    async with _harness_chrome() as (runtime, chrome, pipe):
        import aelix_coding_agent.update_check as uc

        monkeypatch.setattr(uc, "default_fetch", boom)
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome, _Settings())
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("hello there\n")
        await _wait(
            lambda: runtime.harness.prompts == [("hello there", "interactive")]
        )
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    shown = "\n".join(commits)
    for noise in ("is available", "update", "Update", "no network", "Traceback"):
        assert noise not in shown, f"the failed check leaked {noise!r}"


async def test_the_answer_is_cached_so_the_next_launch_is_free(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 24h cadence is what makes this safe behind a shared NAT — and the
    cached ANSWER is what keeps the notice visible without a second fetch."""

    calls: list[int] = []

    def fetch() -> dict[str, Any]:
        calls.append(1)
        return _feed("0.1.0b2")

    first = await _run(monkeypatch, fetch=fetch)
    assert "0.1.0b2 is available" in "\n".join(first)
    second = await _run(monkeypatch, fetch=fetch)
    assert calls == [1], f"the network was consulted {len(calls)} times"
    assert "0.1.0b2 is available" in "\n".join(second)

    cache = json.loads((_isolated / "update_check.json").read_text(encoding="utf-8"))
    assert "last_checked_at" in cache


async def test_the_launch_path_survives_a_check_that_RAISES(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SECOND layer, sabotaged on its own.

    ``check_for_update`` promises never to raise and
    ``_commit_update_notice`` promises to swallow anything that does. Two
    promises, and the test above only ever exercised the first: with the
    launch path's ``except`` turned into ``raise``, all seven tests here stayed
    green, because the failure never got that far. A layered defence has to be
    broken one layer at a time or the outer layer is measuring the inner one.

    So this test makes the TASK ITSELF fail — the shape that reaches the
    launch path when a future edit to the check stops swallowing something.
    """

    import aelix_coding_agent.update_check as uc

    def explode(**_kwargs: Any) -> Any:
        raise RuntimeError("the check itself blew up")

    monkeypatch.setattr(uc, "check_for_update", explode)

    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome, _Settings())
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("still here\n")
        await _wait(lambda: runtime.harness.prompts == [("still here", "interactive")])
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    shown = "\n".join(commits)
    for noise in ("blew up", "RuntimeError", "Traceback", "is available"):
        assert noise not in shown, f"a raising check leaked {noise!r} to the user"


@pytest.mark.parametrize("method_name", ["INSTALL_SH", "INSTALL_PS1"])
async def test_the_install_line_reaches_the_terminal_whole_at_80_columns(
    _isolated: Path, monkeypatch: pytest.MonkeyPatch, method_name: str
) -> None:
    """#386: Rich hard-wraps a line wider than the console with real newlines.
    At 80 columns (macOS Terminal's default; the PowerShell line also broke at
    Windows' 120) the notice printed the install line in pieces, and a copy of
    what was on screen was not the command — pasted, a ``… | env`` piece just
    prints the environment. The notice is committed soft-wrapped, so the line
    is written whole and the terminal wraps it."""

    import io

    import aelix_coding_agent.update_check as uc
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from rich.console import Console

    method = uc.InstallMethod[method_name]
    monkeypatch.setattr(uc, "default_fetch", lambda: _feed("0.1.0b2"))
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: method)
    command = uc.upgrade_command(method, "v0.1.0-beta.2")
    assert command is not None and len(command) > 80
    # #124 (ADR-0323): where this install can update from inside aelix, the
    # launch dialog asks instead of the line, unless "Not now" was answered
    # within a day; and the line then names ``aelix --update`` rather than the
    # install line. The install line is shown whole where it cannot run here.
    from aelix_coding_agent.self_update import defer_version, plan_update

    defer_version("0.1.0b2", time.time())
    release = uc.Release(version="0.1.0b2", tag="v0.1.0-beta.2", prerelease=True, url="https://example.invalid/r")
    if plan_update(method, release).refusal is None:
        command = "aelix --update"

    buf = io.StringIO()
    console = Console(file=buf, width=80, force_terminal=False, color_system=None)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(FakeHarness())
        chrome = AelixChrome(console=console)
        task = _launch(runtime, chrome, _Settings())
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text(f"{_BARRIER}\n")
        await _wait(lambda: _BARRIER in buf.getvalue(), what="the barrier echo")
        pipe.send_text("/quit\n")
        await _quit_within(task)

    lines = buf.getvalue().splitlines()
    assert f"   {command}" in lines, "\n".join(lines[-12:])
