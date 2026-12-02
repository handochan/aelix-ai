"""#124 (ADR-0323) — the TUI's launch-time update dialog, on the production ``run_tui``.

The maintainer, 2026-08-06 (#124): "aelix 실행할 때, 신규 버전 나오면 감지해서 업데이트
할껀지 물어보고 업데이트"; 2026-12-02: "지금 업데이트하면 재시작해야 적용된다고
재시작할까요? 예하면 재시작하게하면어떨까요".

What is pinned: the dialog opens by itself after startup and takes no key in its
first half second on screen (a key typed through is dropped, the real trigger:
keys arriving through the chrome's input while it opens), "Not now" and "Skip
this version" are remembered, "Update now" runs the install line in the
background with a status line and a log, then asks to restart, a failure is one
line with the log's path, and "Restart now" ends ``run_tui`` only once a running
answer has ended, with the session to reopen recorded for ``main_sync``.

Fails on ``127b5ff1``: no dialog opens there (the notice is one line), and
``aelix_coding_agent.self_update`` / ``tui.update_offer`` do not exist.

Fix round 1 (tests marked ``R<n>``) pins what round 1's verify and Codex review
found in the first implementation; each says how it fails there.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aelix_coding_agent import self_update as su
from aelix_coding_agent import update_check as uc
from aelix_coding_agent.tui.approval_dialog import run_choice_dialog
from aelix_coding_agent.tui.chrome import AelixChrome
from aelix_coding_agent.tui.shell import run_tui

from tests.tui.test_interrupt_reaches_long_work_604 import _capture_signal_handlers
from tests.tui.test_run_tui_smoke import (
    FakeHarness,
    FakeRuntime,
    _harness_chrome,
    _quit_within,
    _spy_commits,
    _wait,
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in installer is an sh script")
METHOD = uc.InstallMethod.INSTALL_PS1 if sys.platform == "win32" else uc.InstallMethod.INSTALL_SH


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    import aelix_coding_agent.tui.approval_dialog as approval_mod

    fake = _Clock()
    monkeypatch.setattr(approval_mod, "_clock", fake)
    return fake


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import aelix_coding_agent.cli.config as config

    path = tmp_path / "agent"
    path.mkdir()
    monkeypatch.setenv("AELIX_CODING_AGENT_DIR", str(path))
    monkeypatch.setattr(config, "VERSION", "0.1.0")
    for name in ("PI_OFFLINE", "AELIX_OFFLINE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(uc, "default_fetch", lambda *_a, **_k: _feed())
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: METHOD)
    monkeypatch.setattr(su, "_launch", {"argv": None, "env": None, "cwd": None})
    monkeypatch.setattr(su, "_state", {"restart": None, "in_flight": None, "signalled": False})
    monkeypatch.setattr(su, "_is_tty", lambda _fd: True)  # a pipe here; a terminal for aelix
    return path


def _feed() -> dict[str, Any]:
    entry = {"version": "9.9.9", "tag": "v9.9.9", "prerelease": False, "url": "https://example.invalid/r/v9.9.9"}
    return {"schemaVersion": 1, "latest": entry, "latestStable": entry}


class _Settings:
    def get_check_for_updates(self) -> bool:
        return True


def _launch(runtime: FakeRuntime, chrome: AelixChrome, *, signals: bool = False) -> asyncio.Task[int]:
    return asyncio.ensure_future(
        run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=signals, settings_manager=_Settings())  # type: ignore[arg-type]
    )


async def _dialog_on_screen(chrome: AelixChrome, words: str) -> None:
    await _wait(lambda: chrome.is_modal_open(), what=f"the dialog {words!r} to open")
    painted = chrome.app.render_counter
    chrome.invalidate()
    await _wait(lambda: chrome.app.render_counter > painted, what="a paint of the dialog")


def _installer(monkeypatch: pytest.MonkeyPatch, body: str) -> list[str]:
    urls: list[str] = []

    def fetch(url: str, dest: Path, **_kw: Any) -> Path:
        urls.append(url)
        dest.write_text(body, encoding="utf-8")
        return dest

    monkeypatch.setattr(su, "fetch_installer", fetch)
    return urls


def _launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    state = tmp_path / "installed"
    state.write_text("0.1.0", encoding="utf-8")
    exe = tmp_path / "bin" / "aelix"
    exe.parent.mkdir()
    exe.write_text(f'#!/bin/sh\ncat "{state}"\n', encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(sys, "argv", [str(exe)])
    return exe, state


# === the dialog's hold, alone ================================================


async def test_the_dialog_takes_no_answer_in_its_first_half_second_on_screen(clock: _Clock) -> None:
    from test_approval_dialog import _build_runner_modal, _paint, _press

    class _Chrome:
        generation = 0

        def invalidate(self) -> None:
            return None

        def modal_generation(self) -> int:
            return self.generation

    chrome = _Chrome()
    captured: dict[str, Any] = {}
    rows = (("now", "u", "Update now"), ("later", "n", "Not now"), ("skip", "s", "Skip this version"))
    task = asyncio.ensure_future(
        run_choice_dialog(
            title="Update aelix?", body=[("aelix 9.9.9 is available.", "bold")], rows=rows, cancel="later",
            show_modal=_build_runner_modal(captured), chrome=chrome, width=100,
        )
    )
    await _wait(lambda: "kb" in captured)
    for key in ("enter", "1", "u", "U", "2", "n", "3", "s", "S"):
        _press(captured, key)
        assert not captured["result"].done(), f"{key!r} answered before the dialog was drawn"
    screen = _paint(captured, 100, 12)
    assert "Update aelix?" in screen and "→ 1. [u] Update now" in screen and "Esc: Not now" in screen
    clock.now += 0.49
    _press(captured, "u")
    assert not captured["result"].done(), "a key 0.49 s after the first paint answered"
    chrome.generation += 1  # a modal opened over it and closed: on top again, not yet drawn
    clock.now += 0.5
    _press(captured, "u")
    assert not captured["result"].done(), "a key before its repaint on top answered"
    _paint(captured, 100, 12)
    # R14 (X14): the hold counts again from that repaint. Reusing the first
    # paint's time took this key in the first implementation's mutant and the test stayed green.
    clock.now += 0.49
    _press(captured, "u")
    assert not captured["result"].done(), "a key 0.49 s after the repaint on top answered"
    clock.now += 0.01
    _press(captured, "s")
    assert await asyncio.wait_for(task, 2) == "skip"


async def test_ctrl_c_answers_not_now_at_once_while_held(clock: _Clock) -> None:
    """F5 M84: Ctrl+C, like Esc, is the answer that changes nothing, taken at once."""

    from test_approval_dialog import _build_runner_modal, _press

    captured: dict[str, Any] = {}

    class _Chrome:
        def invalidate(self) -> None:
            return None

    task = asyncio.ensure_future(
        run_choice_dialog(
            title="t", body=[("b", "")], rows=(("now", "u", "Update now"), ("later", "n", "Not now")),
            cancel="later", show_modal=_build_runner_modal(captured), chrome=_Chrome(),
        )
    )
    await _wait(lambda: "kb" in captured)
    _press(captured, "c-c")
    assert await asyncio.wait_for(task, 2) == "later"


async def test_no_answer_while_part_of_the_body_was_never_drawn(clock: _Clock) -> None:
    """F5 M81: past the half second, a body taller than the dialog holds answers
    until every line has been on screen (PgDn, then a paint)."""

    from test_approval_dialog import _build_runner_modal, _paint, _press

    class _Chrome:
        def invalidate(self) -> None:
            return None

    captured: dict[str, Any] = {}
    body = [(f"line {i}", "") for i in range(30)]
    task = asyncio.ensure_future(
        run_choice_dialog(
            title="Update aelix?", body=body, rows=(("now", "u", "Update now"), ("later", "n", "Not now")),
            cancel="later", show_modal=_build_runner_modal(captured), chrome=_Chrome(), width=80,
        )
    )
    await _wait(lambda: "kb" in captured)
    _paint(captured, 80, 14)
    clock.now += 5
    _press(captured, "u")
    assert not captured["result"].done(), "an answer with part of the body never drawn"
    for _ in range(6):
        _press(captured, "pagedown")
        _paint(captured, 80, 14)
    _press(captured, "u")
    assert await asyncio.wait_for(task, 2) == "now"


async def test_esc_answers_not_now_at_once(clock: _Clock) -> None:
    from test_approval_dialog import _build_runner_modal

    captured: dict[str, Any] = {}

    class _Chrome:
        def invalidate(self) -> None:
            return None

    task = asyncio.ensure_future(
        run_choice_dialog(
            title="t", body=[("b", "")], rows=(("now", "u", "Update now"), ("later", "n", "Not now")),
            cancel="later", show_modal=_build_runner_modal(captured), chrome=_Chrome(),
        )
    )
    await _wait(lambda: "kb" in captured)
    from test_approval_dialog import _press

    _press(captured, "escape")
    assert await asyncio.wait_for(task, 2) == "later"


async def test_the_body_is_never_taller_than_its_lines() -> None:
    """R15 (verify F8): the body window took the rows the inline layout had to spare,
    3 blank rows under the panel at 120x40 (live). Its height is its lines now."""

    from prompt_toolkit.layout import HSplit

    built: list[HSplit] = []

    class _Chrome:
        def invalidate(self) -> None:
            return None

    async def show_modal(_chrome: Any, build: Any) -> Any:
        built.append(build(asyncio.get_running_loop().create_future()))
        return None

    rows = (("now", "u", "Update now"), ("later", "n", "Not now"), ("skip", "s", "Skip this version"))
    body = [("aelix 9.9.9 is available (you have 0.1.0).", "bold"), ("It installs in the background.", "")]
    await run_choice_dialog(title="Update aelix?", body=body, rows=rows, cancel="later", show_modal=show_modal, chrome=_Chrome(), width=100)
    (layout,) = built
    height = layout.preferred_height(100, 40)
    # 4 panel rows (top, two lines, bottom), the footer row, 3 options and the hint.
    assert (height.preferred, height.max) == (9, 9), height


def test_later_says_when_windows_starts_the_pending_version() -> None:
    """R13 (X13): Windows with the switch pending (ADR-0322 D3)."""

    from aelix_coding_agent.tui.update_offer import _later_line

    assert str(_later_line("9.9.9", "0.1.0", pending=True)) == (
        "Later: aelix 9.9.9 is installed, and `aelix` starts it once every aelix 0.1.0 has ended; this one keeps 0.1.0."
    )
    assert str(_later_line("9.9.9", "0.1.0")) == "Later: the next aelix you start runs 9.9.9; this one keeps 0.1.0."


# === on run_tui =============================================================


async def test_keys_typed_as_it_opens_are_dropped_and_not_now_is_remembered(
    agent: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls = _installer(monkeypatch, "exit 0\n")
    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _dialog_on_screen(chrome, "Update aelix?")
        pipe.send_text("u\r1\r")  # typed through: the user was writing a message
        await asyncio.sleep(0.2)
        assert chrome.is_modal_open(), "a key typed as the dialog opened answered it"
        assert urls == [], "a typed-through key started the update"
        clock.now += 0.5
        pipe.send_text("n")
        await _wait(lambda: not chrome.is_modal_open(), what="Not now to close the dialog")
        await _wait(lambda: any("Not now" in c for c in commits), what="the Not now line")
        pipe.send_text("/quit\n")
        assert await _quit_within(task) == 0
    assert urls == []
    deferred = uc.read_cache()["deferred"]
    assert deferred["version"] == "9.9.9"
    assert not any("is available" in c for c in commits), "the dialog asked AND the line said it"


async def test_skip_this_version_is_never_asked_again(agent: Path, clock: _Clock) -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _dialog_on_screen(chrome, "Update aelix?")
        clock.now += 0.5
        pipe.send_text("s")
        await _wait(lambda: not chrome.is_modal_open())
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert uc.read_cache()["skipped_version"] == "9.9.9"

    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        pipe.send_text("barrier_124\n")
        await _wait(lambda: any("barrier_124" in c for c in commits))
        await asyncio.sleep(0.2)
        assert not chrome.is_modal_open(), "a skipped version asked again"
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert not any("is available" in c for c in commits)


@posix_only
async def test_update_now_installs_in_the_background_then_restart_reopens_the_session(
    agent: Path, clock: _Clock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe, state = _launcher(tmp_path, monkeypatch)
    gate = tmp_path / "gate"
    urls = _installer(
        monkeypatch,
        f'echo "installing $AELIX_VERSION"\nwhile [ ! -e "{gate}" ]; do sleep 0.05; done\nprintf 9.9.9 > "{state}"\n',
    )
    session = tmp_path / "s.jsonl"
    session.write_text("{}\n", encoding="utf-8")
    su.note_launch(["--approve", "-c", "hello"])
    harness = FakeHarness()
    harness.session_file = str(session)  # type: ignore[attr-defined]
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _dialog_on_screen(chrome, "Update aelix?")
        clock.now += 0.5
        pipe.send_text("u")
        await _wait(lambda: "Updating aelix to 9.9.9" in (chrome._status.get("aelix-update") or ""), what="the working line")
        assert not chrome.is_modal_open() and not task.done(), "the session is not usable while it installs"
        pipe.send_text("still here\n")
        await _wait(lambda: ("still here", "interactive") in harness.prompts, what="a turn while it installs")
        gate.write_text("", encoding="utf-8")
        await _dialog_on_screen(chrome, "aelix 9.9.9 is installed")
        assert "aelix-update" not in chrome._status
        clock.now += 0.5
        pipe.send_text("r")
        assert await asyncio.wait_for(task, 20) == 0
    assert urls == [uc._INSTALL_SH_URL]
    assert any("✓ aelix 9.9.9 is installed" in c for c in commits)
    log = (agent / "update.log").read_text(encoding="utf-8")
    assert "installing v9.9.9" in log
    # R13 (F7): the log names what ran, the downloaded file run by sh with the pin.
    assert log.startswith("aelix update to 9.9.9: AELIX_VERSION=v9.9.9 sh ")
    request = su.take_restart()
    assert request is not None
    assert request.launcher == str(exe)
    assert request.args == ("--approve", "--session", str(session))
    assert request.plan is None and request.version == "9.9.9"


@posix_only
async def test_a_failed_update_is_one_line_with_the_log_and_asks_nothing(
    agent: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _launcher(tmp_path, monkeypatch)
    _installer(monkeypatch, 'echo "aelix-install: ERROR: the checksum did not match"\nexit 1\n')
    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _dialog_on_screen(chrome, "Update aelix?")
        clock.now += 0.5
        pipe.send_text("u")
        await _wait(lambda: any("✖ The update to aelix 9.9.9 failed" in c for c in commits), what="the failure line")
        await asyncio.sleep(0.2)
        assert not chrome.is_modal_open(), "a failed update asked to restart"
        pipe.send_text("/quit\n")
        await _quit_within(task)
    (line,) = [c for c in commits if "✖ The update" in c]
    assert "aelix-install: ERROR: the checksum did not match" in line
    assert str(agent / "update.log") in line
    assert su.take_restart() is None
    # R13 (T12): a failed "Update now" counts as "Not now" for a day. In
    # the first implementation the next launch asked again at once.
    assert uc.read_cache()["deferred"]["version"] == "9.9.9"
    assert su.offer_kind(_notice(), uc.read_cache(), time.time()) == "line"


async def test_a_failed_update_does_not_look_for_its_launcher(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F5's M68: an installer that failed is a failure even if the launcher already
    prints the new version (a switch, then a failing last step)."""

    from aelix_coding_agent.tui.update_offer import _update_in_background

    async def failed(_plan: Any, _log: Path, **_k: Any) -> su.Outcome:
        return su.Outcome(1, "aelix-install: ERROR: step 6", wrote_log=True)

    monkeypatch.setattr(su, "run_plan_background", failed)
    monkeypatch.setattr(su, "launcher_for", lambda version, **_k: "/bin/aelix")
    commits: list[object] = []
    plan = su.plan_update(METHOD, _notice().release)
    await _update_in_background(_notice(), plan, chrome=_AskChrome(), commit=commits.append, runtime_host=None, ask=_never)
    assert [str(c) for c in commits] == [f"✖ The update to aelix 9.9.9 failed: aelix-install: ERROR: step 6 · log: {agent / 'update.log'}"]


async def test_a_failed_download_names_no_log_it_did_not_write(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R13 (X13): in the first implementation a download failure named ``update.log``, which this
    run had not written (missing, or an earlier run's)."""

    from aelix_coding_agent.tui.update_offer import _update_in_background

    async def fail(_plan: Any, _log: Path, **_k: Any) -> su.Outcome:
        return su.Outcome(1, "the installer could not be downloaded: no route")

    monkeypatch.setattr(su, "run_plan_background", fail)
    commits: list[object] = []
    plan = su.plan_update(METHOD, _notice().release)
    await _update_in_background(_notice(), plan, chrome=_AskChrome(), commit=commits.append, runtime_host=None, ask=_never)
    (line,) = [str(c) for c in commits]
    assert line == "✖ The update to aelix 9.9.9 failed: the installer could not be downloaded: no route"


class _Slow(FakeHarness):
    """A turn that runs until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.session_file: str | None = None

    async def prompt(self, text: str, *, source: str = "interactive", images: Any = None) -> list[Any]:
        self.prompts.append((text, source))
        await self.release.wait()
        return []


async def test_restart_waits_for_the_answer_in_progress(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aelix_coding_agent.tui.update_offer import _restart

    monkeypatch.setattr(uc, "detect_install_method", lambda **_: uc.InstallMethod.CHECKOUT)
    harness = _Slow()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("a long answer\n")
        await _wait(lambda: chrome.running, what="the turn to start")
        said: list[object] = []
        flow = asyncio.ensure_future(_restart(chrome, said.append, runtime, launcher="/bin/aelix"))
        await asyncio.sleep(0.3)
        assert not task.done(), "the restart cut the answer in progress"
        assert any("once the answer in progress ends" in str(c) for c in said)
        harness.release.set()
        assert await asyncio.wait_for(task, 20) == 0
        await flow
    request = su.take_restart()
    assert request is not None and request.launcher == "/bin/aelix" and request.args == ()


async def test_restart_waits_for_a_turn_an_extension_started(agent: Path) -> None:
    """R2 (X4): an extension's ``send_message(trigger_turn=True)`` runs its turn in a
    task of its own, not under the input loop. In the first implementation the EOF went in at
    once and the teardown aborted that turn."""

    from aelix_coding_agent.tui.update_offer import _restart

    class _Busy(FakeHarness):
        is_idle = False

    harness = _Busy()
    async with _harness_chrome(harness=harness) as (runtime, chrome, _pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        said: list[object] = []
        flow = asyncio.ensure_future(_restart(chrome, said.append, runtime, launcher="/bin/aelix"))
        await asyncio.sleep(0.4)
        assert not task.done(), "the restart ended aelix under an extension's turn"
        assert [str(c) for c in said] == ["Restarting aelix once the answer in progress ends…"]
        harness.is_idle = True  # type: ignore[misc]
        assert await asyncio.wait_for(task, 20) == 0
        await flow
    assert su.take_restart() is not None


async def test_restart_looks_twice_for_an_idle_session(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R2 (X4): a turn an extension triggers is a task created idle that starts on the
    loop's next pass; one idle look in between is not enough."""

    import aelix_coding_agent.tui.update_offer as offer

    script = [False, False, True]  # the "after" text, an idle look, then the turn has started
    busy = {"now": True}
    monkeypatch.setattr(offer, "_busy", lambda _chrome, _host: script.pop(0) if script else busy["now"])
    async with _harness_chrome() as (runtime, chrome, _pipe):
        monkeypatch.setattr(uc, "detect_install_method", lambda **_: uc.InstallMethod.CHECKOUT)
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        flow = asyncio.ensure_future(offer._restart(chrome, [].append, runtime, launcher="/bin/aelix"))
        await asyncio.sleep(0.4)
        assert not task.done(), "the restart ended aelix on one idle look"
        busy["now"] = False
        assert await asyncio.wait_for(task, 20) == 0
        await flow


async def test_no_restart_is_announced_once_a_signal_is_ending_aelix(agent: Path) -> None:
    from aelix_coding_agent.tui.update_offer import _restart

    su.note_signal_exit()
    chrome = _AskChrome()
    said: list[object] = []
    await _restart(chrome, said.append, None, launcher="/bin/aelix", version="9.9.9", current="0.1.0")
    assert said == [] and chrome.eof == 0


@pytest.mark.skipif(sys.platform == "win32", reason="the TUI installs no SIGTERM handler on Windows")
async def test_a_sigterm_after_restart_now_ends_aelix_and_restarts_nothing(
    agent: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R2 (F2): in the first implementation the SIGTERM ended the TUI with 0 and ``after_run``
    started the new aelix (live T8: a fresh banner, ``version: 0.1.1``)."""

    from aelix_coding_agent.tui.update_offer import _restart

    handlers = _capture_signal_handlers(monkeypatch)
    monkeypatch.setattr(uc, "detect_install_method", lambda **_: uc.InstallMethod.CHECKOUT)  # no launch dialog
    harness = _Slow()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, signals=True)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("a long answer\n")
        await _wait(lambda: chrome.running, what="the turn to start")
        flow = asyncio.ensure_future(_restart(chrome, [].append, runtime, launcher="/bin/aelix", version="9.9.9"))
        await _wait(lambda: su.pending_restart() is not None, what="the restart to be recorded")
        handlers[signal.SIGTERM]()
        harness.release.set()
        assert await asyncio.wait_for(task, 20) == 0
        with contextlib.suppress(asyncio.CancelledError):
            await flow
    ran: list[Any] = []
    monkeypatch.setattr(su, "restart", lambda request: ran.append(request) or 7)
    assert su.after_run(0) == 0 and ran == []


async def test_the_restart_reopens_the_session_and_model_the_tui_ended_on(
    agent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R4 and R3 (X3, X5): read after the input loop ended. In the first implementation the
    session was taken when "Restart now" was chosen (a ``/new`` after it reopened
    the old one) and the model was left to a restore that a new session lacks."""

    from aelix_coding_agent.tui.update_offer import _restart

    monkeypatch.setattr(uc, "detect_install_method", lambda **_: uc.InstallMethod.CHECKOUT)  # no launch dialog
    first, second = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    for path in (first, second):
        path.write_text("{}\n", encoding="utf-8")
    su.note_launch(["--approve", "--model", "launch/model"])
    harness = _Slow()
    harness.session_file = str(first)
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("a long answer\n")
        await _wait(lambda: chrome.running, what="the turn to start")
        flow = asyncio.ensure_future(_restart(chrome, [].append, runtime, launcher="/bin/aelix"))
        await asyncio.sleep(0.1)
        harness.session_file = str(second)  # what a /new queued behind the turn leaves
        runtime.cwd = str(tmp_path)  # type: ignore[attr-defined]  # and a /resume into another cwd
        harness.current_model = SimpleNamespace(provider="openrouter", id="openai/gpt-y")  # type: ignore[attr-defined]
        harness.state = SimpleNamespace(thinking_level="high")  # type: ignore[attr-defined]
        harness.release.set()
        assert await asyncio.wait_for(task, 20) == 0
        await flow
    request = su.take_restart()
    assert request is not None
    assert request.args == (
        "--approve", "--provider", "openrouter", "--model", "openai/gpt-y", "--thinking", "high",
        "--session", str(second),
    )
    assert request.cwd == str(tmp_path)  # F16 O19


async def test_text_in_the_editor_holds_the_restart_back_and_is_kept(agent: Path) -> None:
    """R4 (X3): Ctrl+D does not quit with text in the editor; in the first implementation the
    restart did, and the text was gone."""

    from aelix_coding_agent.tui.update_offer import _restart

    async with _harness_chrome() as (runtime, chrome, _pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        chrome.buffer.text = "a message I am writing"
        said: list[object] = []
        await _restart(chrome, said.append, runtime, launcher="/bin/aelix", version="9.9.9", current="0.1.0")
        await asyncio.sleep(0.2)
        assert not task.done(), "aelix ended with text in the editor"
        assert chrome.buffer.text == "a message I am writing"
        assert [str(c) for c in said][-1] == "Later: the next aelix you start runs 9.9.9; this one keeps 0.1.0."
        assert su.pending_restart() is None
        chrome.buffer.reset()
        chrome.request_eof()
        assert await asyncio.wait_for(task, 20) == 0
    assert su.take_restart() is None


async def test_no_launcher_records_nothing(agent: Path) -> None:
    """F5 M75: with no launcher found the restart says so and ends nothing."""

    from aelix_coding_agent.tui.update_offer import _restart

    class _Chrome:
        running = False

        def request_eof(self) -> None:
            raise AssertionError("ended aelix with no launcher to restart")

    said: list[object] = []
    await _restart(_Chrome(), said.append, None, launcher=None, version="9.9.9", current="0.1.0")
    assert [str(c) for c in said] == ["✖ aelix cannot find its own launcher to restart; quit and start aelix again."]
    assert su.pending_restart() is None


# === in-place installs: one more question (R6) ================================


class _AskChrome:
    """A chrome stand-in for :func:`offer_update`: no modal, a terminal, idle."""

    running = False

    def __init__(self) -> None:
        self.eof = 0
        self.buffer = SimpleNamespace(text="")

    async def until_no_modal(self) -> None:
        return None

    def request_eof(self) -> None:
        self.eof += 1

    def set_status(self, _key: str, _text: str | None) -> None:
        return None


def _in_place_plan() -> su.UpdatePlan:
    release = uc.Release(version="9.9.9", tag="v9.9.9", prerelease=False, url="https://example.invalid/r")
    # Harmless on purpose: a mutant that runs it in the background runs this.
    return su.UpdatePlan(uc.InstallMethod.UV_TOOL, release, argv=(sys.executable, "-c", "pass"), display="uv tool upgrade aelix")


@pytest.mark.parametrize(("second", "closes"), [("update", True), ("later", False), ("", False)])
async def test_an_in_place_update_asks_once_more_before_it_closes(
    agent: Path, monkeypatch: pytest.MonkeyPatch, second: str, closes: bool
) -> None:
    """R6 (F4, the lead's call): "Update now" on a uv tool, pipx or pip install asks
    "Update and restart" / "Not now" before the session closes. In the first implementation
    it closed at once (F5 M66: the in-place branch had no test)."""

    from aelix_coding_agent.tui.update_offer import offer_update

    monkeypatch.setattr(su, "find_launcher", lambda *_a, **_k: "/bin/aelix")
    asked: list[dict[str, Any]] = []
    answers = iter(["now", second])

    async def ask(_chrome: Any, **question: Any) -> str:
        asked.append(question)
        return next(answers)

    chrome = _AskChrome()
    said: list[object] = []
    notice = uc.UpdateNotice(current="0.1.0", release=_in_place_plan().release, method=uc.InstallMethod.UV_TOOL, command="uv tool upgrade aelix")
    await offer_update(notice, chrome=chrome, commit=said.append, runtime_host=None, ask=ask, plan=_in_place_plan())
    assert [q["title"] for q in asked] == ["Update aelix?", "Close aelix to update it?"]
    assert [row[2] for row in asked[1]["rows"]] == ["Update and restart", "Not now"]
    assert "runs `uv tool upgrade aelix` in this terminal" in asked[1]["body"][1][0]
    request = su.pending_restart()
    assert (chrome.eof == 1) is closes and (request is not None) is closes
    if closes:
        assert request is not None and request.plan == _in_place_plan() and request.version is None
    elif second == "later":
        assert [str(c) for c in said] == ["Not now: aelix --update installs 9.9.9 any time; aelix asks again in a day."]
    else:
        assert said == []  # F16 O11: closed unanswered, nothing is said
    assert uc.read_cache()["deferred"]["version"] == "9.9.9"


async def test_an_in_place_update_does_not_close_without_a_terminal(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R6 (X7): stdout redirected or not a terminal: nothing closes, the command is said."""

    from aelix_coding_agent.tui.update_offer import offer_update

    monkeypatch.setattr(su, "_is_tty", lambda fd: fd == 0)
    monkeypatch.setattr(su, "find_launcher", lambda *_a, **_k: "/bin/aelix")
    answers = iter(["now", "update"])

    async def ask(_chrome: Any, **_question: Any) -> str:
        return next(answers)

    chrome = _AskChrome()
    said: list[object] = []
    notice = uc.UpdateNotice(current="0.1.0", release=_in_place_plan().release, method=uc.InstallMethod.UV_TOOL, command="uv tool upgrade aelix")
    await offer_update(notice, chrome=chrome, commit=said.append, runtime_host=None, ask=ask, plan=_in_place_plan())
    assert chrome.eof == 0 and su.pending_restart() is None
    assert [str(c) for c in said] == [
        "✖ aelix did not close: this is not a terminal it can reopen in. Quit, then run: uv tool upgrade aelix"
    ]


def test_the_questions_say_what_happens(tmp_path: Path) -> None:
    """F5's M73, M74, M77: the first question says how this install updates, the
    restart question whether the session opens again (only a session file on
    disk does) and whether it waits for an answer."""

    from aelix_coding_agent.tui.update_offer import _restart_line, _update_question

    side = _update_question(_notice(), su.plan_update(METHOD, _notice().release))
    in_place = _update_question(_notice(), _in_place_plan())
    assert "installs in the background while this session keeps running" in side["body"][1][0]
    assert "asks once more, then closes this session" in in_place["body"][1][0]
    saved = tmp_path / "s.jsonl"
    saved.write_text("{}\n", encoding="utf-8")
    host = SimpleNamespace(harness=SimpleNamespace(session_file=str(saved), is_idle=True))
    assert _restart_line(host, SimpleNamespace(running=False)) == "This session opens again where it is."
    assert _restart_line(host, SimpleNamespace(running=True)) == "This session opens again where it is, once the answer in progress ends."
    gone = SimpleNamespace(harness=SimpleNamespace(session_file=str(tmp_path / "never-written.jsonl"), is_idle=True))
    assert _restart_line(gone, SimpleNamespace(running=False)) == "This session is not saved, so a new one starts."


@pytest.mark.parametrize(
    ("answers", "pending", "said"),
    [
        (["later"], False, "Not now:"),
        (["now", ""], False, None),
        (["now", "later"], False, "Later: the next aelix you start runs 9.9.9"),
        (["now", "later"], True, "Later: aelix 9.9.9 is installed, and `aelix` starts it once every aelix 0.1.0"),
    ],
)
async def test_each_answer_does_what_it_says(
    agent: Path, monkeypatch: pytest.MonkeyPatch, answers: list[str], pending: bool, said: str | None
) -> None:
    """F5's M64, M71, M72: "Not now" installs nothing; no answer to the restart
    question says nothing; "Later" restarts nothing, and says when Windows starts
    a pending version (F16 O14)."""

    from aelix_coding_agent.tui.update_offer import offer_update

    ran: list[Any] = []

    async def installed(plan: Any, _log: Path, **_k: Any) -> su.Outcome:
        ran.append(plan)
        return su.Outcome(0, None, wrote_log=True)

    monkeypatch.setattr(su, "run_plan_background", installed)
    monkeypatch.setattr(su, "launcher_for", lambda version, **_k: "/bin/aelix")
    monkeypatch.setattr(su, "is_pending", lambda launcher, **_k: pending)
    replies = iter(answers)

    async def ask(_chrome: Any, **_question: Any) -> str:
        return next(replies)

    commits: list[object] = []
    chrome = _AskChrome()
    await offer_update(_notice(), chrome=chrome, commit=commits.append, runtime_host=None, ask=ask)
    lines = [str(c) for c in commits]
    assert (ran != []) is (answers[0] == "now")
    assert chrome.eof == 0 and su.pending_restart() is None
    if said is None:
        assert lines == ["✓ aelix 9.9.9 is installed · log: " + str(agent / "update.log")]
    else:
        assert lines[-1].startswith(said)


async def test_a_plan_that_cannot_run_is_said_not_run(agent: Path) -> None:
    """F5 M65: a refused plan handed to the dialog is one line, and nothing runs."""

    from aelix_coding_agent.tui.update_offer import offer_update

    async def ask(_chrome: Any, **_question: Any) -> str:
        return "now"

    refused = su.plan_update(uc.InstallMethod.UV_TOOL, _in_place_plan().release, platform="linux", which=lambda _n: None)
    said: list[object] = []
    chrome = _AskChrome()
    await offer_update(_notice(), chrome=chrome, commit=said.append, runtime_host=None, ask=ask, plan=refused)
    assert [str(c) for c in said] == ["✖ aelix 9.9.9 was not installed: uv is not on PATH; run: uv tool upgrade aelix"]
    assert chrome.eof == 0 and su.pending_restart() is None


async def _never(_chrome: Any, **_question: Any) -> str:
    raise AssertionError("asked after a failed update")


async def test_the_restart_question_waits_behind_a_dialog_already_open(agent: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F5 M70: the second question, like the first, opens only once no dialog is open."""

    from aelix_coding_agent.tui.update_offer import _update_in_background

    async def installed(_plan: Any, _log: Path, **_k: Any) -> su.Outcome:
        return su.Outcome(0, None, wrote_log=True)

    monkeypatch.setattr(su, "run_plan_background", installed)
    monkeypatch.setattr(su, "launcher_for", lambda version, **_k: "/bin/aelix")
    gate: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    asked: list[str] = []

    class _Gated(_AskChrome):
        async def until_no_modal(self) -> None:
            await gate

    async def ask(_chrome: Any, **question: Any) -> str:
        asked.append(question["title"])
        return "later"

    plan = su.plan_update(METHOD, _notice().release)
    flow = asyncio.ensure_future(
        _update_in_background(_notice(), plan, chrome=_Gated(), commit=[].append, runtime_host=None, ask=ask)
    )
    await asyncio.sleep(0.05)
    assert asked == [], "the restart question opened over a dialog that was open"
    gate.set_result(None)
    await asyncio.wait_for(flow, 2)
    assert asked == ["aelix 9.9.9 is installed"]


async def test_the_notice_is_not_committed_when_the_dialog_asks(agent: Path) -> None:
    """F5 M88: the shell commits nothing for a release the dialog asks about."""

    from aelix_coding_agent.tui.shell import _commit_update_notice

    async def check() -> uc.UpdateNotice:
        return _notice()

    task = asyncio.ensure_future(check())
    await task
    commits: list[object] = []
    await _commit_update_notice(task, commits.append)
    assert commits == []


async def test_a_dialog_the_tui_closed_unanswered_keeps_nothing(agent: Path, clock: _Clock) -> None:
    """A SIGTERM or SIGHUP ends the TUI with the dialog open (the signal handler's
    ``request_eof`` + ``exit``): that is no answer, so no "Not now" is recorded."""

    async with _harness_chrome() as (runtime, chrome, _pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _dialog_on_screen(chrome, "Update aelix?")
        chrome.request_eof()
        chrome.exit()
        assert await asyncio.wait_for(task, 20) == 0
    cache = uc.read_cache()
    assert "deferred" not in cache and "skipped_version" not in cache, cache
    assert not any("Not now" in c for c in commits)


def _notice() -> uc.UpdateNotice:
    rel = uc.Release(version="9.9.9", tag="v9.9.9", prerelease=False, url="https://example.invalid/r")
    return uc.UpdateNotice(current="0.1.0", release=rel, method=METHOD, command="x")


async def test_the_dialog_waits_behind_a_dialog_already_open(agent: Path) -> None:
    from aelix_coding_agent.tui.update_offer import offer_update

    gate: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    asked: list[str] = []

    class _Chrome:
        running = False

        async def until_no_modal(self) -> None:
            await gate

    async def ask(_chrome: Any, **question: Any) -> str:
        asked.append(question["title"])
        return "later"

    flow = asyncio.ensure_future(offer_update(_notice(), chrome=_Chrome(), commit=[].append, runtime_host=None, ask=ask))
    await asyncio.sleep(0.05)
    assert asked == [], "the dialog opened over a dialog that was open"
    gate.set_result(None)
    await asyncio.wait_for(flow, 2)
    assert asked == ["Update aelix?"]


async def test_no_answer_keeps_nothing_and_says_nothing(agent: Path) -> None:
    from aelix_coding_agent.tui.update_offer import offer_update

    class _Chrome:
        running = False

        async def until_no_modal(self) -> None:
            return None

    async def ask(_chrome: Any, **_question: Any) -> str:
        return ""

    commits: list[object] = []
    await offer_update(_notice(), chrome=_Chrome(), commit=commits.append, runtime_host=None, ask=ask)
    assert commits == []
    assert "deferred" not in uc.read_cache() and "skipped_version" not in uc.read_cache()


async def test_a_dialog_the_tuis_exit_dismissed_is_no_answer() -> None:
    class _Chrome:
        def invalidate(self) -> None:
            return None

    async def show_modal(_chrome: Any, build: Any) -> Any:
        build(asyncio.get_running_loop().create_future())
        return None  # show_modal's dismiss_on_exit

    answer = await run_choice_dialog(
        title="t", body=[("b", "")], rows=(("now", "u", "Update now"), ("later", "n", "Not now")),
        cancel="later", show_modal=show_modal, chrome=_Chrome(),
    )
    assert answer == ""
