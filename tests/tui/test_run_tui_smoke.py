"""Sprint 6h₁₀b (ADR-0105) — run_tui (chrome-driven) headless smoke tests.

Drives the reworked ``run_tui`` with a headless ``AelixChrome`` (pipe input +
DummyOutput under create_app_session) and a fake runtime/harness that records
the lifecycle calls (bootstrap, bind_ui, subscribe, prompt, dispose).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _polling import QUIT_CEILING, WAIT_CEILING, describe, quit_within, wait_until
from aelix_coding_agent.cli.repl import UserBashRun
from aelix_coding_agent.extensions import HEADLESS_UI_CONTEXT
from aelix_coding_agent.tui import shell as tui_shell
from aelix_coding_agent.tui import shell_lane
from aelix_coding_agent.tui.chrome import AelixChrome
from aelix_coding_agent.tui.context import AelixTUIContext
from aelix_coding_agent.tui.shell import run_tui
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input.base import PipeInput
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.output import DummyOutput


class _FakeHooks:
    async def emit(self, event: object) -> None:
        return None


class _FakeExtRuntime:
    def __init__(self) -> None:
        self.bound: list[object] = []

    def bind_ui(self, ui: object) -> None:
        self.bound.append(ui)


class FakeHarness:
    def __init__(self) -> None:
        self.bootstrapped = 0
        self.prompts: list[tuple[str, str]] = []
        self.reloads = 0
        self.aborts = 0
        self.subscribers: list[object] = []
        self.unsubscribed = 0
        self.runtime = _FakeExtRuntime()
        self.hooks = _FakeHooks()
        self.session = None

    async def bootstrap(self) -> None:
        self.bootstrapped += 1

    def subscribe(self, listener: object):
        self.subscribers.append(listener)

        def _unsub() -> None:
            self.unsubscribed += 1

        return _unsub

    async def prompt(self, text: str, *, source: str = "interactive", images=None):
        self.prompts.append((text, source))
        return []

    async def reload_resources(self) -> None:
        self.reloads += 1

    async def abort(self, *, withdraw_unanswered: bool = False) -> None:
        self.aborts += 1

    async def abort_until_idle(self) -> None:
        await self.abort()


class FakeRuntime:
    def __init__(self, harness: FakeHarness) -> None:
        self._harness = harness
        self.rebind_cb = None
        self.disposed = 0
        self.reloads = 0

    @property
    def harness(self) -> FakeHarness:
        return self._harness

    def set_rebind_session(self, cb) -> None:
        self.rebind_cb = cb

    async def reload(self) -> None:
        # Issue #24 — /reload routes here by default (go-live); the cheap
        # harness.reload_resources() path is the AELIX_RELOAD_REBUILD=0 kill-switch.
        self.reloads += 1

    async def dispose(self) -> None:
        self.disposed += 1


# === #303 — the wall-clock bounds in this file ===============================
#
# Two of them flaked on the windows-latest leg and passed on re-run
# (runs 35435149407 and 35435949615). That leg takes ~15 min and starves the
# event loop, and a 2-3 s bound does not survive it.
#
# The distinction that decides what a bound may be raised to: **is it a gate, or
# an anti-hang bound?**
#
#   * Every ``_wait`` here asserts PRESENCE — the app came up, a widget
#     appeared, a counter moved. Load cannot manufacture any of those, and the
#     regression each one guards against ("it never happens") is UNBOUNDED, so
#     the number is not what makes the test a test. Raising it can only remove
#     false failures. ``_wait_slow`` below has made this argument since the
#     Sprint 6h flakes; #303 promotes it to the default.
#   * The same reading covers ``_quit_within``: "run_tui never returns after
#     /quit" is unbounded too.
#   * A bound that DOES decide a verdict — "this finished fast, so the thing we
#     care about was cancelled rather than awaited" — is a gate, and raising it
#     hollows the test out. There was exactly one of those in this file
#     (``test_run_tui_auto_retry_shutdown_cancels_ticker_mid_backoff``); its
#     verdict no longer comes from a clock at all. See its docstring.
#
# Measured on this tree, idle, before any of this changed: the statusline smoke
# test spent 1.05 s of its 3 s budget on prompt_toolkit's ~1 s ``timeoutlen``
# flush for a bare Esc, leaving under 2 s for everything else. The margin
# probe (.omc/specs/303-wallclock-margin-probe.py) reproduces both failures by
# injecting loop starvation, the way ADR-0225 measured the retry handover.

_WAIT_CEILING = WAIT_CEILING
"""Anti-hang bound for ``_wait`` (not a gate — see the note above)."""

_QUIT_CEILING = QUIT_CEILING
"""Anti-hang bound for awaiting a ``run_tui`` task after /quit or Ctrl+D."""

_SHUTDOWN_CEILING = 20.0
"""Anti-hang bound for the mid-backoff /quit test. Must stay ABOVE the 10 s
backoff that test arms, so a regressed shutdown REACHES the causal assertion
instead of being cut short by a timeout that says nothing."""

# #315: ``_wait`` and ``_describe`` moved to ``tests/tui/_polling.py`` so the
# files that had grown private copies (3 s / 5 s bounds, "condition not met
# within timeout") share this one. The names stay importable from here because
# half of tests/tui imports them from this module.
_describe = describe
_wait = wait_until
_quit_within = quit_within


def _input_loop_is_idle(chrome: AelixChrome) -> bool:
    """True while ``run_tui``'s input loop is parked in ``chrome.get_input()``.

    ``asyncio.Queue`` keeps one pending future per blocked ``get()`` in
    ``_getters`` (CPython 3.11-3.13). The input loop is the only reader of
    ``_input_queue``, so a pending getter means no command handler — /settings
    included — is still running. Asserted to exist so a rename in a future
    CPython fails here, loudly, instead of reading as "never idle".
    """

    getters = getattr(chrome._input_queue, "_getters", None)
    assert getters is not None, "asyncio.Queue no longer exposes _getters; rewrite this probe"
    return any(not f.done() for f in getters)


async def _esc_until_settings_closed(
    chrome: AelixChrome, pipe: PipeInput, *, tries: int = 6
) -> None:
    """Close the looping /settings menu deterministically.

    The driver re-opens ``context.select`` after each applied change (and, for the
    async delegate rows, only after the action's awaits settle). A single Esc can
    land in the unmount gap, so this presses Esc until the driver has RETURNED —
    not merely until no modal happens to be mounted.

    #315: that "has returned" used to be a clock — closed, then still closed
    0.1 s later, with a 0.5 s step per Esc. Measured with every modal mount
    delayed 0.3 s (``SLOW_MOUNT_S``), the re-open landed after the 0.1 s look,
    the helper returned with the menu about to come back, and three settings
    tests hung until ``_quit_within``'s 20 s bound. It now waits for one of two
    EVENTS: a modal to press Esc on, or the input loop parked in ``get_input``
    again (:func:`_input_loop_is_idle`), which is the driver having returned.
    Each Esc then waits for the modal it was aimed at to go away — closed or
    replaced — so an Esc that lands in the unmount gap costs one more round,
    not a hang.
    """

    for _ in range(tries):
        await _wait(
            lambda: chrome.is_modal_open() or _input_loop_is_idle(chrome),
            what="a /settings modal to press Esc on, or the driver to return",
        )
        if not chrome.is_modal_open():
            return
        aimed_at = chrome._modal
        pipe.send_text("\x1b")
        await _wait(
            lambda aimed_at=aimed_at: chrome._modal is not aimed_at,
            what="Esc to close (or the driver to replace) the /settings modal",
        )
    raise AssertionError(f"settings menu did not close after {tries} Esc presses")


@asynccontextmanager
async def _harness_chrome(
    *, harness: FakeHarness | None = None
) -> AsyncGenerator[tuple[FakeRuntime, AelixChrome, PipeInput]]:
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness or FakeHarness())
        chrome = AelixChrome()
        yield runtime, chrome, pipe


def _launch(
    runtime: FakeRuntime,
    chrome: AelixChrome,
    *,
    settings_manager: object | None = None,
) -> asyncio.Task[int]:
    return asyncio.ensure_future(
        run_tui(
            runtime,  # type: ignore[arg-type]
            cwd=".",
            chrome=chrome,
            install_signal_handlers=False,
            settings_manager=settings_manager,  # type: ignore[arg-type]
        )
    )


async def test_run_tui_drives_prompt_and_quits() -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("hello world\n")
        await _wait(lambda: runtime.harness.prompts == [("hello world", "interactive")])
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert runtime.harness.bootstrapped == 1
    assert runtime.harness.subscribers, "renderer must subscribe"
    assert runtime.rebind_cb is not None
    assert runtime.disposed == 1


async def test_run_tui_binds_then_unbinds_ui() -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/quit\n")
        await _quit_within(task)

    bound = runtime.harness.runtime.bound
    assert isinstance(bound[0], AelixTUIContext)  # real UI bound first
    assert bound[-1] is HEADLESS_UI_CONTEXT  # reverted to headless on teardown


async def test_run_tui_reload_command() -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/reload\n")
        # Issue #24 go-live: /reload routes through runtime.reload() (the full
        # factory rebuild) by default, not harness.reload_resources().
        await _wait(lambda: runtime.reloads == 1)
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.reloads == 1
    assert runtime.harness.reloads == 0  # the kill-switch path was NOT taken
    assert runtime.harness.prompts == []


async def test_run_tui_paints_manifest_widgets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #21 (ADR-0182) — the startup ``_rebind`` paints a loaded
    extension's manifest-declared ``contributes.tui_widgets`` through the
    real run_tui wiring, and a rebind onto a harness WITHOUT the plugin
    un-paints them (reconcile)."""
    import textwrap
    from types import SimpleNamespace

    from aelix_agent_core.contracts import parse_manifest_toml
    from aelix_coding_agent.extensions.api import Extension

    (tmp_path / "smoke_widget_mod.py").write_text(
        textwrap.dedent("""
            class _W:
                def render(self, width):
                    return ["manifest-widget-line"]

                def handle_input(self, data):
                    pass

                def invalidate(self):
                    pass


            def make(tui, theme):
                return _W()
        """),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    manifest = parse_manifest_toml(
        textwrap.dedent("""
            [plugin]
            id = "smoke-plug"
            name = "Smoke Plugin"
            version = "0.1.0"
            description = "Declares a TUI widget"
            authors = ["Test <test@example.com>"]
            repository = "https://github.com/example/smoke-plug"
            license = "MIT"

            [plugin.api]
            level = 1
            min_level = 1

            [plugin.entry]
            python = "smoke_widget_mod:make"

            [capabilities]
            ui_tui_trusted = true

            [activation]
            on_startup_finished = true

            [contributes]
            tui_widgets = [{ slot = "above_editor", factory = "smoke_widget_mod:make" }]
        """).strip()
    )
    harness = FakeHarness()
    harness.extension_runner = SimpleNamespace(  # type: ignore[attr-defined]
        extensions=[Extension(name="smoke-plug", manifest=manifest)]
    )
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(
            lambda: "manifest-widget-line" in str(chrome._render_widgets_above())
        )
        # A reason=="reload" rebind onto a harness without the plugin still
        # reconciles (un-paints): _apply_ext_widgets runs BEFORE _rebind's
        # reload early-return — this pins that ordering (review MEDIUM).
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(FakeHarness(), "reload")
        assert "manifest-widget-line" not in str(chrome._render_widgets_above())
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_eof_exits() -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("\x04")  # Ctrl+D on an empty buffer → EOF
        code = await _quit_within(task)
    assert code == 0
    assert runtime.disposed == 1
    assert runtime.harness.prompts == []


async def test_run_tui_survives_turn_exception() -> None:
    class ExplodingHarness(FakeHarness):
        async def prompt(self, text: str, *, source: str = "interactive", images=None):
            self.prompts.append((text, source))
            raise RuntimeError("turn blew up")

    async with _harness_chrome(harness=ExplodingHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("boom\n")
        await _wait(lambda: runtime.harness.prompts == [("boom", "interactive")])
        pipe.send_text("/quit\n")
        code = await _quit_within(task)
    assert code == 0  # a failed turn did not kill the REPL
    assert runtime.disposed == 1


async def test_run_tui_ctrl_c_during_turn_aborts_and_survives() -> None:
    class BlockingHarness(FakeHarness):
        def __init__(self) -> None:
            super().__init__()
            self._unblock = asyncio.Event()

        async def prompt(self, text: str, *, source: str = "interactive", images=None):
            self.prompts.append((text, source))
            await self._unblock.wait()  # block until aborted
            return []

        async def abort(self, *, withdraw_unanswered: bool = False) -> None:
            self.aborts += 1
            self._unblock.set()  # the in-flight turn returns (harness contract)

    async with _harness_chrome(harness=BlockingHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("long turn\n")
        await _wait(lambda: runtime.harness.prompts == [("long turn", "interactive")])
        pipe.send_text("\x03")  # Ctrl+C mid-turn → on_interrupt → abort
        await _wait(lambda: runtime.harness.aborts == 1)
        pipe.send_text("/quit\n")  # REPL must still accept input
        code = await _quit_within(task)
    assert code == 0
    assert runtime.harness.aborts == 1


# === §C — management-modal command-trigger ==================================


def _modal_module() -> dict[str, object]:
    return {
        "kind": "management-modal",
        "namespace": "ext",
        "id": "m",
        "payload": {
            "kind": "management-modal",
            # A non-built-in command name: built-ins (e.g. /settings) win on a
            # name clash (ADR-0110), so the descriptor-modal example must use a
            # name with no built-in (here /deploy).
            "command": "deploy",
            "title": "Deploy",
            "view": "form",
        },
    }


class _BusExtRuntime(_FakeExtRuntime):
    """A fake ext-runtime exposing a real EventBus that yields one modal."""

    def __init__(self) -> None:
        super().__init__()
        from aelix_coding_agent.extensions.api import EventBus

        self.event_bus = EventBus()
        self.event_bus.on(
            "ui:list-modules", lambda probe: probe.modules.append(_modal_module())
        )


class _ModalHarness(FakeHarness):
    def __init__(self) -> None:
        super().__init__()
        self.runtime = _BusExtRuntime()


async def test_run_tui_management_modal_command_opens_not_prompts() -> None:
    from aelix_coding_agent.tui.descriptors import DescriptorRenderer

    opened: list[object] = []
    orig = DescriptorRenderer.open_modal

    def _spy(self: DescriptorRenderer, env: object) -> None:
        opened.append(env)

    DescriptorRenderer.open_modal = _spy  # type: ignore[method-assign]
    try:
        async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
            task = _launch(runtime, chrome)
            await _wait(lambda: chrome.app.is_running)
            pipe.send_text("/deploy\n")  # matches the stored management-modal
            await _wait(lambda: len(opened) == 1)
            pipe.send_text("/quit\n")
            await _quit_within(task)
    finally:
        DescriptorRenderer.open_modal = orig  # type: ignore[method-assign]

    assert len(opened) == 1
    assert runtime.harness.prompts == []  # routed to modal, never sent to model


async def test_run_tui_unknown_slash_is_not_sent_to_model() -> None:
    # Sprint 6h₁₂a: a `/x` matching no built-in + no modal commits an unknown-
    # command hint and is NOT sent to the model (previously it prompted).
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/unknown thing\n")  # no built-in, no matching modal
        pipe.send_text("real prompt\n")  # a real prompt DOES reach the model
        await _wait(lambda: runtime.harness.prompts == [("real prompt", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    # The unknown /x was never forwarded to the harness.
    assert runtime.harness.prompts == [("real prompt", "interactive")]


async def test_run_tui_help_command_runs_handler_not_prompt() -> None:
    # /help dispatches the built-in handler (commits the command table) and is
    # NOT sent to the model.
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/help\n")
        # No deterministic commit hook here; instead assert it never reached the
        # model and the REPL keeps running, then drive a real prompt as a barrier.
        pipe.send_text("hi\n")
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


# === Sprint 6h₁₂d — model / context command dispatch (handler args) =========


class _ModeFakeHarness(FakeHarness):
    """A FakeHarness that records /mode switches through set_steering_mode."""

    def __init__(self) -> None:
        super().__init__()
        self.steering_mode = "one-at-a-time"
        self.mode_calls: list[str] = []
        self.runtime = _BusExtRuntime()  # so descriptor wiring (and footer) is live

    def set_steering_mode(self, mode: str) -> None:
        self.mode_calls.append(mode)
        self.steering_mode = mode


async def test_run_tui_mode_command_sets_and_reflects_footer() -> None:
    # /mode all → set_steering_mode("all") + the footer ⏵⏵ segment reflects it.
    # The footer is the chrome's footer line (set via context._refresh_footer).
    harness = _ModeFakeHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/mode all\n")
        await _wait(lambda: runtime.harness.mode_calls == ["all"])  # type: ignore[attr-defined]
        await _wait(lambda: "⏵⏵ all" in chrome._footer_line)
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert harness.mode_calls == ["all"]
    assert harness.prompts == []  # never sent to the model


async def test_run_tui_clear_command_runs_handler_not_prompt() -> None:
    # /clear dispatches the built-in handler (chrome.clear) and is NOT prompted.
    async with _harness_chrome() as (runtime, chrome, pipe):
        cleared: list[int] = []
        orig = chrome.clear

        def _spy() -> None:
            cleared.append(1)
            orig()

        chrome.clear = _spy  # type: ignore[method-assign]
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/clear\n")
        await _wait(lambda: cleared == [1])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == []


def _patch_bash(monkeypatch: pytest.MonkeyPatch, fake: Callable[..., Any]) -> list[str]:
    """Run ``!`` lines through *fake* (``run_user_bash``'s shape, returning the
    output text); the records the lane writes are listed, not written (#596:
    every ``!`` goes through ``tui.shell_lane``)."""

    recorded: list[str] = []

    async def _run(harness, command, *, exclude_from_context, cwd):
        output = await fake(harness, command, exclude_from_context=exclude_from_context, cwd=cwd)
        return UserBashRun(command, output, 0, exclude_from_context)

    async def _record(harness, run):
        recorded.append(run.command)

    # Patch on the module object (not a dotted string) — robust against other
    # tests in the full suite that perturb the aelix_coding_agent.tui attr.
    monkeypatch.setattr(shell_lane, "run_user_bash", _run)
    monkeypatch.setattr(shell_lane, "record_user_bash", _record)
    return recorded


async def test_run_tui_bash_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bool, str]] = []

    async def _fake_bash(harness, command, *, exclude_from_context, cwd):
        calls.append((command, exclude_from_context, cwd))
        return "bash output\n"

    recorded = _patch_bash(monkeypatch, _fake_bash)
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = asyncio.ensure_future(
            run_tui(runtime, cwd="/work", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("!ls\n")
        await _wait(lambda: calls == [("ls", False, "/work")])
        await _wait(lambda: recorded == ["ls"], what="the idle ! record")
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert calls == [("ls", False, "/work")]
    assert recorded == ["ls"]


# === Sprint 6h₁₂b — user-message echo =======================================


def _spy_commits(chrome: AelixChrome) -> list[str]:
    """Record the plain text of every renderable committed to scrollback.

    Sprint 6h₂₄ — the pump now drives chrome.print_above_many for the batch
    case (the flicker fix); print_above stays as a public API and is still
    spied as a belt-and-braces in case any caller routes around the pump.
    """
    commits: list[str] = []
    orig_single = chrome.print_above
    orig_many = chrome.print_above_many

    def _plain(renderable: object) -> str:
        # Sprint 6h₂₅ (ADR-0153) — the user echo is a Rich Group (blank line +
        # echo via render_user_message). Flatten a Group into its rows' plain
        # text and drop the leading/trailing blank rows so the echo reads as the
        # bare ``» text`` line (the capture shape these tests assert on).
        rows = getattr(renderable, "renderables", None)
        if rows is not None:
            return "\n".join(_plain(r) for r in rows).strip("\n")
        # #48 — that echo row is now a ``Padding`` (the full-width bar), which
        # wraps ONE child under ``.renderable``, not a list under
        # ``.renderables``. Without this hop the spy fell through to ``str()``
        # and recorded a repr, so every assertion on ``» text`` failed while the
        # TUI was in fact rendering correctly.
        inner = getattr(renderable, "renderable", None)
        if inner is not None:
            return _plain(inner)
        text = getattr(renderable, "plain", None)
        return text if isinstance(text, str) else str(renderable)

    def _record(renderable: object) -> None:
        commits.append(_plain(renderable))

    async def _capture_single(renderable: object) -> None:
        _record(renderable)
        await orig_single(renderable)

    async def _capture_many(renderables: list[object], **kwargs: object) -> None:
        # Flicker fix round 3: the pump may pass ``apply_before_redraw`` —
        # forward it so the spy stays signature-transparent (a TypeError here
        # would be swallowed by the pump's never-die handler and the commits
        # would silently vanish from the assertions).
        for r in renderables:
            _record(r)
        await orig_many(renderables, **kwargs)  # type: ignore[arg-type]

    chrome.print_above = _capture_single  # type: ignore[method-assign]
    chrome.print_above_many = _capture_many  # type: ignore[method-assign]
    return commits


async def test_run_tui_echoes_user_prompt_into_transcript() -> None:
    async with _harness_chrome() as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("what is 2+2\n")
        await _wait(lambda: runtime.harness.prompts == [("what is 2+2", "interactive")])
        await _wait(lambda: any("» what is 2+2" in c for c in commits))
        pipe.send_text("/quit\n")
        await _quit_within(task)
    # The user's own line is echoed (role-marked) before the assistant reply.
    assert any(c == "» what is 2+2" for c in commits)


def _plain_of(renderable: object) -> str:
    """The same Group / Constrain / Padding unwrap ``_spy_commits`` performs."""

    rows = getattr(renderable, "renderables", None)
    if rows is not None:
        return "\n".join(_plain_of(r) for r in rows).strip("\n")
    inner = getattr(renderable, "renderable", None)
    if inner is not None:
        return _plain_of(inner)
    text = getattr(renderable, "plain", None)
    return text if isinstance(text, str) else str(renderable)


async def test_run_tui_echo_bar_is_capped_at_the_render_width() -> None:
    """The live echo path passes a width — measured on what it COMMITS.

    ``render_user_message`` takes ``width=None`` to mean unbounded, which the
    unit tests in ``test_event_renderer.py`` rely on. A production caller that
    silently kept that default would leave the bar painting the full terminal
    under 120-cell prose — the defect the parameter exists for — and no unit test
    would notice, because the helper would be doing exactly what it was asked.

    So this asserts on the renderable that reached ``print_above``, rendered to a
    200-column console. It cannot be satisfied by the presence of a keyword.
    """

    from tests.tui.test_event_renderer import _bar_rows

    captured: list[object] = []
    async with _harness_chrome() as (runtime, chrome, pipe):
        # BOTH entry points. The output pump batches through
        # ``print_above_many`` (the flicker fix), so a spy on ``print_above``
        # alone captured nothing and this test timed out rather than failing —
        # which is the same near-miss ``_spy_commits`` documents above.
        orig_single = chrome.print_above
        orig_many = chrome.print_above_many

        def _spy_one(renderable: object, *a: object, **k: object) -> None:
            captured.append(renderable)
            return orig_single(renderable, *a, **k)  # type: ignore[arg-type]

        def _spy_many(renderables: object, *a: object, **k: object) -> None:
            captured.extend(list(renderables))  # type: ignore[call-overload]
            return orig_many(renderables, *a, **k)  # type: ignore[arg-type]

        chrome.print_above = _spy_one  # type: ignore[method-assign]
        chrome.print_above_many = _spy_many  # type: ignore[method-assign]
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        # ``.strip()`` is load-bearing: ``parse_input_line`` strips the line, so a
        # fixture with a trailing space never equals what lands in ``prompts``
        # and the wait below times out on the WRONG condition — the bar was in
        # fact rendering correctly the whole time.
        long_turn = ("please refactor the width helper so it stops baking a fixed 80 " * 3).strip()
        pipe.send_text(long_turn + "\n")
        await _wait(lambda: runtime.harness.prompts == [(long_turn, "interactive")])
        await _wait(lambda: any(_plain_of(c).startswith("» please") for c in captured))
        pipe.send_text("/quit\n")
        await _quit_within(task)

    echoes = [c for c in captured if _plain_of(c).startswith("» please")]
    assert echoes, "the echo never reached the chrome"
    rows = _bar_rows(echoes[0], 200)
    assert rows, "the committed echo painted nothing"
    for text, cells in rows:
        assert cells <= 120, f"committed bar painted {cells} cells: {text!r}"


async def test_run_tui_does_not_echo_bash_command_or_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_bash(harness, command, *, exclude_from_context, cwd):
        return ""  # no output → nothing committed for the bash path either

    _patch_bash(monkeypatch, _fake_bash)
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        commits = _spy_commits(chrome)
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("!ls\n")  # bash → no echo
        pipe.send_text("/help\n")  # command → no echo
        pipe.send_text("\n")  # empty → no echo
        pipe.send_text("real\n")  # prompt → DOES echo (barrier)
        await _wait(lambda: runtime.harness.prompts == [("real", "interactive")])
        await _wait(lambda: any(c == "» real" for c in commits))
        pipe.send_text("/quit\n")
        await _quit_within(task)
    # Only the prompt path echoed; no `» !ls`, `» /help`, or `» ` blank echo.
    # The barrier prompt "real" is the only model-bound line, hence the only echo.
    echoed = [c for c in commits if c.startswith("» ")]
    assert echoed == ["» real"]
    assert runtime.harness.prompts == [("real", "interactive")]


# === Sprint 6h₁₄b (ADR-0122) — /resume wiring ==============================


async def test_run_tui_resume_command_degrades_without_repo() -> None:
    # /resume is wired into the command context; with the fake runtime (no
    # session repo) it degrades gracefully and the REPL keeps running (barrier).
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/resume\n")  # no _repo → degrade, must not crash
        pipe.send_text("hi\n")  # barrier: REPL still alive and reaching the model
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


# === Sprint 6h₂₇ (ADR-0155) — /thinking + /mcp + /hooks + /context wiring ===


async def test_run_tui_wp7_commands_degrade_and_survive() -> None:
    # The WP-7 commands are wired into the command context; with the bare fake
    # harness (no current_model / set_thinking_level / get_session_stats; a
    # _FakeHooks without _handlers) + no mcp_manager threaded, each degrades
    # gracefully and the REPL keeps running (barrier proves it never crashed).
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/thinking\n")  # picker wired → degrade (no current_model)
        pipe.send_text("/mcp\n")  # mcp_status wired → "No MCP servers configured."
        pipe.send_text("/hooks\n")  # hooks bus has no _handlers → degrade
        pipe.send_text("/context\n")  # no get_session_stats → degrade
        pipe.send_text("hi\n")  # barrier: REPL still alive and reaching the model
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


# --- orchestration fakes: a runtime with a session repo + switch_session -----


class _ResumeMeta:
    def __init__(self, sid: str, path: str, created_at: str) -> None:
        self.id = sid
        self.path = path
        self.created_at = created_at
        self.cwd = "."


def _conversation_file(
    directory: Path, name: str, text: str = "hi there", at: str = "2026-05-27T14:05:00Z"
) -> str:
    """A session file whose branch holds a user message, so ``/resume`` lists it (#754).

    ``at`` is the turn's timestamp, which is the session's last activity: the
    picker's order (#27).
    """

    import json

    path = directory / name
    header = {"type": "session", "version": 3, "id": name, "timestamp": "2026-05-27T14:00:00Z"}
    turn = {
        "type": "message",
        "id": "u1",
        "parentId": None,
        "timestamp": at,
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }
    path.write_text(
        json.dumps({**header, "cwd": "/r"}) + "\n" + json.dumps(turn) + "\n", encoding="utf-8"
    )
    return str(path)


class _ResumeRepo:
    def __init__(self, metas: list[_ResumeMeta]) -> None:
        self._metas = metas
        self.list_cwds: list[str | None] = []

    async def list(self, options: object = None) -> list[_ResumeMeta]:
        self.list_cwds.append(getattr(options, "cwd", None))
        return list(self._metas)


class _ResumeSession:
    def __init__(self, session_file: str, messages: list[object]) -> None:
        self.session_file = session_file
        self._messages = messages

    async def build_context(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(messages=list(self._messages))


class _ResumeRuntime(FakeRuntime):
    def __init__(
        self,
        harness: FakeHarness,
        repo: _ResumeRepo,
        session: _ResumeSession,
        *,
        target: _ResumeSession | None = None,
        cancelled: bool = False,
    ) -> None:
        super().__init__(harness)
        self._repo = repo
        self.session = session  # the ACTIVE session (excluded from the picker)
        self._target = target
        self._cancelled = cancelled
        self.switch_calls: list[str] = []

    async def switch_session(self, path: str, **_kw: object) -> object:
        from types import SimpleNamespace

        self.switch_calls.append(path)
        if not self._cancelled and self._target is not None:
            self.session = self._target  # hot-swap the live session
            if self.rebind_cb is not None:
                await self.rebind_cb(self._harness)  # re-subscribe + refresh ctx
        return SimpleNamespace(cancelled=self._cancelled)


async def test_run_tui_resume_picker_excludes_active_switches_and_replays(
    tmp_path: Path,
) -> None:
    # W-review M1: cover the _resume_session orchestration — list (cwd-scoped) →
    # exclude the active session → picker select #1 → switch_session(path).
    # #754: the listed sessions are files with a conversation; ``/resume`` lists
    # only what ``-c`` would open, and a path with no file has none. The active
    # session is one too, and the newest, so only the exclusion keeps it off #1.
    from aelix_ai.messages import AssistantMessage, TextContent, UserMessage

    # Last activity decides the order (#27).
    active_path = _conversation_file(tmp_path, "active.jsonl", at="2026-05-27T15:05:00Z")
    new_path = _conversation_file(tmp_path, "new.jsonl")
    old_path = _conversation_file(tmp_path, "old.jsonl", at="2026-05-27T13:05:00Z")
    metas = [
        _ResumeMeta("aaaaaaaa", active_path, "2026-05-27T15:00"),  # active → excluded
        _ResumeMeta("bbbbbbbb", new_path, "2026-05-27T14:00"),  # picker #1
        _ResumeMeta("cccccccc", old_path, "2026-05-27T13:00"),  # picker #2
    ]
    repo = _ResumeRepo(metas)
    active = _ResumeSession(active_path, [])
    target = _ResumeSession(
        new_path,
        [
            UserMessage(content=[TextContent(text="hi there")]),
            AssistantMessage(content=[TextContent(text="hello back")]),
        ],
    )
    runtime = _ResumeRuntime(FakeHarness(), repo, active, target=target)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/resume\n")
        await _wait(lambda: bool(repo.list_cwds))  # list happened → picker shown
        # #315: was ``sleep(0.1)``. An Enter that lands before the picker mounts
        # goes to the editor instead and the switch below never happens.
        await _wait(lambda: chrome.is_modal_open(), what="the /resume picker to mount")
        # Sprint 6h₂₄: arrow-key select — Enter picks the cursor row (idx 0 =
        # the first non-active session, "new.jsonl" — matches the prior intent).
        pipe.send_text("\r")
        await _wait(lambda: bool(runtime.switch_calls))
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert repo.list_cwds == ["."]  # listed cwd-scoped
    # active.jsonl excluded; #1 = the newest remaining (new.jsonl), not active.
    assert runtime.switch_calls == [new_path]


async def test_run_tui_resume_rows_describe_the_session_and_carry_a_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/resume`` rows say what the session was about, and the cursor row says more.

    The picker used to offer ``{created} · {short-id}`` — an identifier, not a
    description — and that label function had no test at all. This drives the real
    command against real session files and reads the arguments ``select`` was
    actually handed, including invoking the ``detail`` callback the way the modal
    does, because the two failure modes worth catching are a label built from the
    wrong source and a ``detail`` indexed against the wrong list (it receives an
    index into the FILTERED options, which here is ``choices`` minus the active
    session — off by one if it were indexed against the repo's list).
    """

    import json

    from aelix_coding_agent.tui.context import AelixTUIContext

    def _write(name: str, first: str, last: str) -> str:
        path = tmp_path / name
        lines = [
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": name,
                    "timestamp": "2026-05-27T14:00:00Z",
                    "cwd": "/r",
                }
            )
        ]
        for text in (first, last):
            lines.append(
                json.dumps(
                    {
                        "id": text[:4],
                        "timestamp": "2026-05-27T14:05:00Z",
                        "type": "message",
                        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
                    }
                )
            )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    active_path = _write("active", "active first", "active last")
    newer_path = _write("newer", "port the retry backoff", "ship it")
    older_path = _write("older", "draw a coloured rule", "looks good")
    metas = [
        _ResumeMeta("aaaaaaaa", active_path, "2026-05-27T15:00"),  # active → excluded
        _ResumeMeta("bbbbbbbb", newer_path, "2026-05-27T14:00"),
        _ResumeMeta("cccccccc", older_path, "2026-05-27T13:00"),
    ]
    repo = _ResumeRepo(metas)
    active = _ResumeSession(active_path, [])
    target = _ResumeSession(newer_path, [])
    runtime = _ResumeRuntime(FakeHarness(), repo, active, target=target)

    seen: dict[str, object] = {}
    real_select = AelixTUIContext.select

    async def _spy_select(self, title, options, opts=None, detail=None, initial_index=0, own=False, **_kw):  # type: ignore[no-untyped-def]
        seen["title"] = title
        seen["options"] = list(options)
        seen["detail"] = [detail(i) if detail else None for i in range(len(options))]
        seen["own"] = own
        return options[0]

    monkeypatch.setattr(AelixTUIContext, "select", _spy_select)
    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            chrome = AelixChrome()
            task = asyncio.ensure_future(
                run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
            )
            await _wait(lambda: chrome.app.is_running)
            pipe.send_text("/resume\n")
            await _wait(lambda: bool(runtime.switch_calls))
            pipe.send_text("/quit\n")
            await _quit_within(task)
    finally:
        monkeypatch.setattr(AelixTUIContext, "select", real_select)

    options = seen["options"]
    assert isinstance(options, list) and len(options) == 2  # active one excluded
    # The row describes the session; the id it used to show is not in it.
    assert "port the retry backoff" in options[0]
    assert "draw a coloured rule" in options[1]
    assert "bbbbbbbb" not in options[0]
    # The detail is indexed against the SAME list the labels were built from.
    details = seen["detail"]
    assert isinstance(details, list)
    assert any("ship it" in line for line in details[0])  # type: ignore[union-attr]
    assert any("looks good" in line for line in details[1])  # type: ignore[union-attr]
    assert runtime.switch_calls == [newer_path]
    # #399: /resume is aelix's own picker, so it says so - a key typed before its
    # first paint is taken, as it always was. An extension's select drops it.
    assert seen["own"] is True


async def test_run_tui_resume_rows_fit_inside_the_picker_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row wider than the frame's rule makes the panel read as broken.

    ``_picker_frame`` clamps its rule to ``_PICK_MAX_WIDTH``; the label width was
    read from the TERMINAL. Measured, a 120-column terminal produced 114-cell rows
    inside a 78-cell rule, so the session list hung 36 columns past the coloured
    boundary this same branch added in order to make that boundary visible.
    """

    import json

    from aelix_coding_agent.tui.context import _PICK_MAX_WIDTH, AelixTUIContext
    from prompt_toolkit.utils import get_cwidth

    path = tmp_path / "s.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "session",
                "version": 3,
                "id": "s",
                "timestamp": "2026-05-27T14:00:00Z",
                "cwd": "/r",
            }
        )
        + "\n"
        + json.dumps(
            {
                "id": "e0",
                "timestamp": "2026-05-27T14:05:00Z",
                "type": "message",
                "message": {
                    "role": "user",
                    "content": [{"type": "text", "text": "port the retry backoff " * 20}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    metas = [
        _ResumeMeta("aaaaaaaa", str(tmp_path / "active.jsonl"), "2026-05-27T15:00"),
        _ResumeMeta("bbbbbbbb", str(path), "2026-05-27T14:00"),
    ]
    runtime = _ResumeRuntime(
        FakeHarness(), _ResumeRepo(metas),
        _ResumeSession(str(tmp_path / "active.jsonl"), []),
        target=_ResumeSession(str(path), []),
    )

    seen: dict[str, object] = {}
    real_select = AelixTUIContext.select

    async def _spy(self, title, options, opts=None, detail=None, initial_index=0, own=False, **_kw):  # type: ignore[no-untyped-def]
        seen["options"] = list(options)
        seen["detail"] = detail(0) if detail else []
        return options[0]

    monkeypatch.setattr(AelixTUIContext, "select", _spy)
    # A WIDE terminal, forced at the seam. ``DummyOutput`` reports the 80-column
    # fallback, and at 80 the cap and the bug give the same answer — the first
    # version of this test set ``COLUMNS`` instead and a sabotage removing the
    # prefix allowance stayed green, because ``min(74, 78)`` and ``min(74, 76)``
    # are both 74. The overhang only exists above ~84 columns.
    monkeypatch.setattr(tui_shell, "terminal_columns", lambda *a, **k: 200)
    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            chrome = AelixChrome()
            task = asyncio.ensure_future(
                run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
            )
            await _wait(lambda: chrome.app.is_running)
            pipe.send_text("/resume\n")
            await _wait(lambda: bool(runtime.switch_calls))
            pipe.send_text("/quit\n")
            await _quit_within(task)
    finally:
        monkeypatch.setattr(AelixTUIContext, "select", real_select)

    # THE ROW, NOT THE LABEL. ``select`` renders each option as ``▸ <label>`` or
    # two spaces plus the label and sizes the frame from ``_visible_len + 2``,
    # then ``_picker_frame`` clamps the rule to ``_PICK_MAX_WIDTH``. Measuring the
    # label alone let a 2-cell overhang through — the first version of this test
    # did exactly that, and a sabotage removing the prefix allowance stayed green.
    _SELECT_ROW_PREFIX = 2
    for row in seen["options"]:  # type: ignore[union-attr]
        width = get_cwidth(row) + _SELECT_ROW_PREFIX
        assert width <= _PICK_MAX_WIDTH, (width, row)
    for row in seen["detail"]:  # type: ignore[union-attr]
        assert get_cwidth(row) <= _PICK_MAX_WIDTH, (get_cwidth(row), row)


async def test_run_tui_resume_disambiguates_without_leaving_the_rule_or_the_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions that start the same way get an id, and the id is a field too.

    The collision branch is the ONE place a row grows after being sized, and it was
    the one place a header-derived field went in raw. Both halves matter and only
    this fixture reaches either: the labels must actually collide, which needs two
    sessions with the same age AND the same opening message.

    ``\\x9b`` IS a CSI — the one-byte spelling of ``\\x1b[`` — and the picker BODY
    is deliberately not sanitised by ``_picker_frame``, because those rows are
    normally the module's own styling. A session folder can arrive with a
    repository, so the id is not the module's own.
    """

    import json

    from aelix_coding_agent.tui.context import _PICK_MAX_WIDTH, AelixTUIContext
    from prompt_toolkit.utils import get_cwidth

    def _session(name: str) -> str:
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": "s",
                    "timestamp": "2026-05-27T14:00:00Z",
                    "cwd": "/r",
                }
            )
            + "\n"
            + json.dumps(
                {
                    "id": "e0",
                    "timestamp": "2026-05-27T14:05:00Z",
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "port the retry backoff " * 20}],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        return str(path)

    first, second = _session("one.jsonl"), _session("two.jsonl")
    metas = [
        _ResumeMeta("aaaaaaaa", str(tmp_path / "active.jsonl"), "2026-05-27T15:00"),
        _ResumeMeta("be\x9b31mfore", first, "2026-05-27T14:00"),
        _ResumeMeta("af\x9b0mter", second, "2026-05-27T14:00"),
    ]
    runtime = _ResumeRuntime(
        FakeHarness(), _ResumeRepo(metas),
        _ResumeSession(str(tmp_path / "active.jsonl"), []),
        target=_ResumeSession(first, []),
    )

    seen: dict[str, object] = {}
    real_select = AelixTUIContext.select

    async def _spy(self, title, options, opts=None, detail=None, initial_index=0, own=False, **_kw):  # type: ignore[no-untyped-def]
        seen["options"] = list(options)
        return options[0]

    monkeypatch.setattr(AelixTUIContext, "select", _spy)
    monkeypatch.setattr(tui_shell, "terminal_columns", lambda *a, **k: 200)
    try:
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            chrome = AelixChrome()
            task = asyncio.ensure_future(
                run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
            )
            await _wait(lambda: chrome.app.is_running)
            pipe.send_text("/resume\n")
            await _wait(lambda: bool(runtime.switch_calls))
            pipe.send_text("/quit\n")
            await _quit_within(task)
    finally:
        monkeypatch.setattr(AelixTUIContext, "select", real_select)

    rows = seen["options"]
    # Positive control: without a collision this test would assert nothing, and
    # two identical labels are exactly what the fixture is built to produce.
    assert any("(" in row and ")" in row for row in rows), rows  # type: ignore[union-attr]
    for row in rows:  # type: ignore[union-attr]
        assert "\x9b" not in row, repr(row)
        assert get_cwidth(row) + 2 <= _PICK_MAX_WIDTH, (get_cwidth(row), row)


async def test_run_tui_resume_disambiguates_duplicate_ids_inside_the_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two shapes the first disambiguation fix left open, both inside the budget.

    IDENTICAL IDS ARE ORDINARY. ``short_field`` caps the id at eight cells, so two
    ids sharing a prefix collide again — and ``cp session.jsonl
    session.backup.jsonl``, or any sync tool, produces ids that are simply equal.
    ``jsonl_repo`` validates an id only as a non-empty ``str`` and never rejects a
    duplicate. The old fallback appended ``" ·"`` in a loop nothing budgeted:
    MEASURED through the real ``/resume``, four same-id sessions drew an 82-cell
    row inside the 78-cell rule and forty drew 154. That loop is main's, but
    main's label was ~29 cells, so it took ~26 duplicates to overrun there; this
    branch's fuller label is what made the first extra duplicate do it.

    A WIDE ID COSTS MORE CELLS THAN CHARACTERS. The budget was reduced by
    ``len(suffix)`` while ``short_field`` caps in CELLS, so four Hangul characters
    reserved 4 against a cost of 8 and TWO sessions drew an 82-cell row.

    Six sessions, so the ordinal runs past ``#1`` and the loop's own growth is
    measured rather than assumed.
    """

    import json

    from aelix_coding_agent.tui.context import _PICK_MAX_WIDTH, AelixTUIContext
    from prompt_toolkit.utils import get_cwidth

    def _session(name: str) -> str:
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": "s",
                    "timestamp": "2026-05-27T14:00:00Z",
                    "cwd": "/r",
                }
            )
            + "\n"
            + json.dumps(
                {
                    "id": "e0",
                    "timestamp": "2026-05-27T14:05:00Z",
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "port the retry backoff " * 20}],
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        return str(path)

    for label, session_id in (("identical", "0f3ab9c1-7e22-4d0a"), ("wide", "한국어한국어한국어")):
        paths = [_session(f"{label}-{index}.jsonl") for index in range(6)]
        # #754: the active session holds a conversation too, so only the
        # exclusion keeps it out of the count below.
        active_path = _session(f"{label}-active.jsonl")
        metas = [
            _ResumeMeta("aaaaaaaa", active_path, "2026-05-27T15:00"),
            *(_ResumeMeta(session_id, path, "2026-05-27T14:00") for path in paths),
        ]
        runtime = _ResumeRuntime(
            FakeHarness(), _ResumeRepo(metas),
            _ResumeSession(active_path, []),
            target=_ResumeSession(paths[0], []),
        )

        seen: dict[str, object] = {}
        real_select = AelixTUIContext.select

        async def _spy(  # type: ignore[no-untyped-def]
            self, title, options, opts=None, detail=None, initial_index=0, own=False, _seen=seen,
            **_kw,
        ):
            _seen["options"] = list(options)
            return options[0]

        monkeypatch.setattr(AelixTUIContext, "select", _spy)
        monkeypatch.setattr(tui_shell, "terminal_columns", lambda *a, **k: 200)
        try:
            with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
                chrome = AelixChrome()
                task = asyncio.ensure_future(
                    run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
                )
                await _wait(lambda c=chrome: c.app.is_running)
                pipe.send_text("/resume\n")
                await _wait(lambda r=runtime: bool(r.switch_calls))
                pipe.send_text("/quit\n")
                await _quit_within(task)
        finally:
            monkeypatch.setattr(AelixTUIContext, "select", real_select)

        rows = seen["options"]
        # ``choices`` excludes the ACTIVE session, so one fewer than ``metas``.
        expected = len(metas) - 1
        assert len(rows) == expected, (label, len(rows))  # type: ignore[arg-type]
        assert len(set(rows)) == expected, (label, rows)  # type: ignore[arg-type]
        for row in rows:  # type: ignore[union-attr]
            assert get_cwidth(row) + 2 <= _PICK_MAX_WIDTH, (label, get_cwidth(row), row)
        # The ordinal, not trailing punctuation: the rows must differ by something
        # a user can read, and the old fallback differed only by ``" ·"``.
        assert any("#" in row for row in rows), (label, rows)  # type: ignore[union-attr]
        assert not any(row.endswith(" ·") for row in rows), (label, rows)  # type: ignore[union-attr]


async def test_run_tui_resume_empty_choices_does_not_switch(tmp_path: Path) -> None:
    # Only the active session exists → no other sessions → no switch; REPL lives.
    # #754: it holds a conversation, so the exclusion, not the filter, empties
    # the list.
    active_path = _conversation_file(tmp_path, "active.jsonl")
    metas = [_ResumeMeta("aaaaaaaa", active_path, "2026-05-27T15:00")]
    repo = _ResumeRepo(metas)
    active = _ResumeSession(active_path, [])
    runtime = _ResumeRuntime(FakeHarness(), repo, active)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/resume\n")
        await _wait(lambda: bool(repo.list_cwds))
        pipe.send_text("hi\n")  # barrier: REPL still reaches the model
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.switch_calls == []  # nothing to switch to


# === Sprint 6h₁₅ (ADR-0123) — /new + Alt+Up dequeue =======================


class _NewRuntime(FakeRuntime):
    def __init__(self, harness: FakeHarness) -> None:
        super().__init__(harness)
        self.new_calls = 0
        self.session = _ResumeSession("/s/active.jsonl", [])

    async def new_session(self, **_kw: object) -> object:
        from types import SimpleNamespace

        self.new_calls += 1
        if self.rebind_cb is not None:
            await self.rebind_cb(self._harness)
        return SimpleNamespace(cancelled=False)


async def test_run_tui_new_command_starts_fresh_session() -> None:
    runtime = _NewRuntime(FakeHarness())
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/new\n")
        await _wait(lambda: runtime.new_calls == 1)
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.new_calls == 1


class _FakeQ:
    def __init__(self, texts: list[str]) -> None:
        from aelix_ai.messages import TextContent, UserMessage

        self._messages: list[object] = [
            UserMessage(content=[TextContent(text=t)]) for t in texts
        ]

    def clear(self) -> None:
        self._messages = []


class _QueueHarness(FakeHarness):
    def __init__(self, steer: list[str], follow: list[str]) -> None:
        super().__init__()
        self._steering_queue = _FakeQ(steer)
        self._follow_up_queue = _FakeQ(follow)


class _SettingsHarness(FakeHarness):
    def __init__(self) -> None:
        super().__init__()
        from types import SimpleNamespace

        self.steering_mode = "one-at-a-time"
        self.follow_up_mode = "one-at-a-time"
        self.steer_set: list[str] = []
        self.follow_set: list[str] = []
        self.level_set: list[str] = []
        self._state = SimpleNamespace(thinking_level=None)

    def set_steering_mode(self, mode: str) -> None:
        self.steer_set.append(mode)
        self.steering_mode = mode

    def set_follow_up_mode(self, mode: str) -> None:
        self.follow_set.append(mode)
        self.follow_up_mode = mode

    async def set_thinking_level(self, level: str) -> None:
        self.level_set.append(level)
        self._state.thinking_level = level

    async def cycle_thinking_level(self) -> str | None:
        # Fake the canonical model-aware cycle: off → low (records via set).
        await self.set_thinking_level("low")
        return "low"


async def test_run_tui_settings_toggles_steering_mode() -> None:
    # ImplConsumers (ADR-0161) — /settings is SettingsManager-backed; the
    # "Steering mode" row dual-writes the live harness AND the persisted
    # SettingsManager. Type-to-filter "Steering" narrows to the single row, Enter
    # cycles one-at-a-time → all (chars + Enter sent atomically so the select's
    # <any> filter handlers drain before the accept).
    from aelix_ai.settings import SettingsManager

    sm = SettingsManager.in_memory({})
    harness = _SettingsHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/settings\n")
        await _wait(lambda: chrome.is_modal_open())
        pipe.send_text("Steering\n")  # filter → Enter cycles the row
        await _wait(lambda: harness.steer_set == ["all"])  # live half
        await _wait(lambda: sm.get_steering_mode() == "all")  # persisted half
        # The menu loops (re-opens after each change). Esc until closed (the loop
        # then fully exits), then terminate via the EOF path the signal handler
        # uses (typed /quit would land in a re-opened filter and race the unmount).
        await _esc_until_settings_closed(chrome, pipe)
        chrome.request_eof()
        chrome.exit()
        await _quit_within(task)
    assert harness.steer_set == ["all"]  # live dual-write
    assert sm.get_steering_mode() == "all"  # persisted dual-write


async def test_run_tui_settings_cycles_thinking_level() -> None:
    # ImplConsumers (ADR-0161) — the "Thinking level" row delegates to the
    # model-aware cycle (live) AND persists the new level as the default. Filter
    # to "Thinking level" then Enter triggers the delegated action.
    from aelix_ai.settings import SettingsManager

    sm = SettingsManager.in_memory({})
    harness = _SettingsHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/settings\n")
        await _wait(lambda: chrome.is_modal_open())
        pipe.send_text("Thinking level\n")  # filter → Enter delegates the cycle
        await _wait(lambda: harness.level_set == ["low"])  # live cycle ran
        await _wait(lambda: sm.get_default_thinking_level() == "low")  # persisted
        # The thinking row delegates to an ASYNC action (cycle + flush); the menu
        # re-opens only after those awaits settle. Esc once the menu is showing
        # again, then wait for it to close (loop fully exited), then EOF-exit.
        await _esc_until_settings_closed(chrome, pipe)
        chrome.request_eof()
        chrome.exit()
        await _quit_within(task)
    assert harness.level_set == ["low"]  # live half
    assert sm.get_default_thinking_level() == "low"  # persisted default


async def test_run_tui_seeds_theme_from_persisted_setting() -> None:
    # WP-2 (ADR-0160): the live theme is seeded from the persisted ``theme``
    # setting at startup so the /settings → Theme choice applies on the NEXT
    # launch (not only the session that set it). Without the seed the context
    # starts on DEFAULT_THEME and the persisted theme is write-only.
    from aelix_ai.settings import SettingsManager

    sm = SettingsManager.in_memory({"theme": "dark"})
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        # The real UI context is bound onto the ext-runtime first (see
        # test_run_tui_binds_then_unbinds_ui); read its live theme.
        await _wait(lambda: bool(runtime.harness.runtime.bound))
        context = runtime.harness.runtime.bound[0]
        await _wait(lambda: getattr(context._theme, "name", None) == "dark")
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert getattr(context._theme, "name", None) == "dark"


async def test_run_tui_unknown_persisted_theme_falls_back_to_default() -> None:
    # A stale/removed theme name in settings must NOT break startup: the seed
    # is guarded (set_theme no-ops on an unknown name) and the context keeps the
    # default theme.
    from aelix_ai.settings import SettingsManager
    from aelix_coding_agent.tui import themes as _themes

    sm = SettingsManager.in_memory({"theme": "no-such-theme"})
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.runtime.bound))
        context = runtime.harness.runtime.bound[0]
        # Settle so any (no-op) seed attempt has run.
        await asyncio.sleep(0.05)
        assert context._theme is _themes.DEFAULT_THEME
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_restores_persisted_manifest_theme(tmp_path: Path) -> None:
    # Issue #21 (ADR-0184) review HIGH regression: a persisted PLUGIN theme must
    # survive relaunch. The WP-2 seed runs BEFORE the startup _rebind registers
    # manifest themes, so WITHOUT the post-_rebind re-seed the context would fall
    # back to DEFAULT_THEME every launch even though the plugin theme is present.
    import textwrap
    from types import SimpleNamespace

    from aelix_agent_core.contracts import parse_manifest_toml
    from aelix_ai.settings import SettingsManager
    from aelix_coding_agent.extensions.api import Extension
    from aelix_coding_agent.tui import themes as _themes

    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "solar.toml").write_text(
        'name = "solarized"\n[roles]\naccent = "green"\n', encoding="utf-8"
    )
    manifest = parse_manifest_toml(
        textwrap.dedent("""
            [plugin]
            id = "theme-plug"
            name = "Theme Plugin"
            version = "0.1.0"
            description = "Ships a theme"
            authors = ["Test <test@example.com>"]
            repository = "https://github.com/example/theme-plug"
            license = "MIT"

            [plugin.api]
            level = 1
            min_level = 1

            [plugin.entry]
            python = "theme_plug_mod:setup"

            [activation]
            on_startup_finished = true

            [contributes]
            themes = [{ path = "themes/solar.toml" }]
        """).strip()
    )
    ext = Extension(name="theme-plug", manifest=manifest)
    ext.resolved_path = str(tmp_path)
    harness = FakeHarness()
    harness.extension_runner = SimpleNamespace(  # type: ignore[attr-defined]
        extensions=[ext]
    )
    sm = SettingsManager.in_memory({"theme": "solarized"})
    try:
        async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
            task = _launch(runtime, chrome, settings_manager=sm)
            await _wait(lambda: chrome.app.is_running)
            await _wait(lambda: bool(runtime.harness.runtime.bound))
            context = runtime.harness.runtime.bound[0]
            # The plugin theme is registered by _apply_ext_themes AND re-applied
            # (not left on default) — this is what the re-seed fixes.
            await _wait(
                lambda: getattr(context._theme, "name", None) == "solarized"
            )
            pipe.send_text("/quit\n")
            await _quit_within(task)
        assert getattr(context._theme, "name", None) == "solarized"
    finally:
        _themes.register_themes([])  # keep the process-global registry clean


# === Issue #50 — startup seed of persisted thinking settings ================


def _capture_renderer(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Patch the module-level ``EventRenderer`` so the test can read the live
    instance run_tui builds (it is otherwise wrapped in a closure subscriber)."""

    from aelix_coding_agent.tui.render import EventRenderer as _RealRenderer

    captured: list[object] = []

    def _factory(*args: object, **kwargs: object) -> object:
        r = _RealRenderer(*args, **kwargs)  # type: ignore[arg-type]
        captured.append(r)
        return r

    monkeypatch.setattr(tui_shell, "EventRenderer", _factory)
    return captured


async def test_run_tui_seeds_visible_thinking_from_persisted_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Issue #50 (a): hideThinkingBlock=False (visible) saved → after startup the
    # renderer's hide_thinking is False, so reasoning renders in full this run.
    from aelix_ai.settings import SettingsManager

    captured = _capture_renderer(monkeypatch)
    sm = SettingsManager.in_memory({"hideThinkingBlock": False})
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(captured))
        await _wait(lambda: captured[0].hide_thinking is False)  # type: ignore[attr-defined]
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert captured[0].hide_thinking is False  # type: ignore[attr-defined]


async def test_run_tui_seeds_hidden_thinking_from_persisted_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Issue #50 (a) — the discriminating direction: hideThinkingBlock=True saved
    # → the renderer hides even though the hardcoded default is now visible.
    from aelix_ai.settings import SettingsManager

    captured = _capture_renderer(monkeypatch)
    sm = SettingsManager.in_memory({"hideThinkingBlock": True})
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(captured))
        await _wait(lambda: captured[0].hide_thinking is True)  # type: ignore[attr-defined]
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert captured[0].hide_thinking is True  # type: ignore[attr-defined]


async def test_run_tui_seeds_and_applies_completed_thinking_display(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aelix_ai.settings import SettingsManager

    captured = _capture_renderer(monkeypatch)
    sm = SettingsManager.in_memory({"completedThinkingDisplay": "collapsed"})
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running and bool(captured))
        renderer = captured[0]
        try:
            assert getattr(renderer, "collapse_completed_thinking", None) is True
            pipe.send_text("/settings\n")
            await _wait(chrome.is_modal_open)
            pipe.send_text("Completed thinking\n")
            await _wait(lambda: getattr(renderer, "collapse_completed_thinking", None) is False)
            assert sm.get_completed_thinking_display() == "full"
            await _esc_until_settings_closed(chrome, pipe)
        finally:
            chrome.request_eof()
            chrome.exit()
            await _quit_within(task)


class _ThinkingSeedHarness(FakeHarness):
    """FakeHarness exposing a fixed ``current_model`` + recording
    ``set_thinking_level`` so any thinking-level write ``run_tui`` makes at
    startup is observable."""

    def __init__(self, model: object) -> None:
        super().__init__()
        from types import SimpleNamespace

        self._model = model
        self.level_set: list[str] = []
        self._state = SimpleNamespace(thinking_level="off")

    @property
    def current_model(self) -> object:
        return self._model

    async def set_thinking_level(self, level: str) -> None:
        self.level_set.append(level)
        self._state.thinking_level = level


@pytest.mark.parametrize("default", ["medium", "high"])
async def test_run_tui_leaves_the_thinking_level_to_the_launch(default: str) -> None:
    """#286 — ``run_tui`` no longer seeds ``defaultThinkingLevel``.

    Issue #50 (b) put that seed here, after the harness build, so it reached the
    TUI only: ``-p``, ``--mode json``, ``--mode rpc`` and every delegated child
    asked for ``off`` whatever the setting said, and it SKIPPED a level the model
    did not list (``high`` on a non-reasoning model, ``xhigh`` on a ``high``-max
    one) instead of clamping it. ``cli/entry.py``'s launch ladder applies it now,
    for every mode, before ``session_start``, and entry.py also makes the record
    this seed made (``_record_tui_default_level``, right before ``run_tui``)
    (``tests/cli/test_default_thinking_every_mode_286.py``). A second seed here
    would write the default over a level a ``session_start`` handler set to
    ``off``, and over a session's recorded ``off`` — the #198 overwrite the
    removed ``thinking_level_restored`` signal existed to stop. The harness sits
    at ``off`` on a model that supports the default: the old seed's exact
    trigger.
    """

    from aelix_ai.models import Model
    from aelix_ai.settings import SettingsManager

    model = Model(
        id="m",
        api="anthropic",
        reasoning=True,
        thinking_level_map={"low": 2048, "medium": 8192, "high": 16384},
    )
    harness = _ThinkingSeedHarness(model)
    sm = SettingsManager.in_memory({"defaultThinkingLevel": default})
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome, settings_manager=sm)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("hi\n")  # barrier: the startup seeds already ran before this
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert harness.level_set == []
    assert harness._state.thinking_level == "off"


def test_run_tui_takes_no_thinking_level_signal() -> None:
    """#286 — the #198 ``thinking_level_restored`` keyword is gone with the seed it
    guarded; entry.py passes nothing in its place."""

    import inspect

    assert "thinking_level_restored" not in inspect.signature(run_tui).parameters


async def test_run_tui_ctrl_v_pastes_clipboard_image_path_to_editor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sprint 6h₁₉ (ADR-0127): Ctrl+V → ImageGrab.grabclipboard() → temp PNG →
    # insert bare absolute path at the cursor (pi parity
    # ``interactive-mode.ts:2430-2450``). Stub the clipboard with a real tiny
    # PIL Image (PIL is already a dep) — the real save() writes a valid PNG.
    # W-review M2: ``monkeypatch.setattr`` auto-restores even if the test body
    # raises before reaching teardown (vs a hand-rolled try/finally that can
    # leak a global mutation).
    import os

    from PIL import Image, ImageGrab

    img = Image.new("RGB", (4, 4), color=(255, 0, 0))
    monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: img)
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("\x16")  # Ctrl+V
        await _wait(lambda: chrome.get_editor_text() != "")
        text = chrome.get_editor_text()
        assert text.endswith(".png")
        assert "aelix-clipboard-" in text
        assert os.path.exists(text)  # real PNG written to disk by PIL.save
        with Image.open(text) as pasted:
            assert pasted.mode == "RGB"
            assert pasted.getpixel((0, 0)) == (255, 0, 0)
        os.unlink(text)
        pipe.send_text("\x03")  # Ctrl+C clears the editor
        await _wait(lambda: chrome.get_editor_text() == "")
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_ctrl_v_pastes_signed_grayscale_as_16_bit_png(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import tempfile

    from PIL import Image, ImageGrab

    image = Image.new("I", (5, 1))
    image.putdata([-1, 0, 4097, 65535, 65536])
    monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: image)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("\x16!")  # Wait for the following character even if Ctrl+V drops the image.
        await _wait(lambda: chrome.get_editor_text().endswith("!"))
        pasted = chrome.get_editor_text().removesuffix("!")
        pipe.send_text("\x03")
        await _wait(lambda: chrome.get_editor_text() == "")
        pipe.send_text("/quit\n")
        await _quit_within(task)

    assert pasted, "Ctrl+V dropped the signed grayscale image"
    path = Path(pasted)
    assert path.parent == tmp_path
    assert path.name.startswith("aelix-clipboard-")
    with Image.open(path) as result:
        assert result.format == "PNG"
        assert result.mode == "I;16"
        assert [result.getpixel((x, 0)) for x in range(5)] == [0, 0, 4097, 65535, 65535]


async def test_run_tui_ctrl_v_silent_noop_when_clipboard_has_no_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pi parity ``interactive-mode.ts:2433-2435``: if grabclipboard returns None,
    # silent no-op (no error, no editor change). W-review M2: monkeypatch.
    from PIL import ImageGrab

    monkeypatch.setattr(ImageGrab, "grabclipboard", lambda: None)
    async with _harness_chrome(harness=_ModalHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("\x16")  # Ctrl+V on an empty-image clipboard
        await asyncio.sleep(0.1)
        assert chrome.get_editor_text() == ""  # no insertion, no error
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_alt_up_restores_queued_messages_to_editor() -> None:
    # Alt+Up drains steer + follow-up queues back into the editor (steer first,
    # blank-line joined), and clears the queues.
    harness = _QueueHarness(["steer one"], ["follow two"])
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("\x1b\x1b[A")  # Alt+Up
        await _wait(lambda: chrome.get_editor_text().strip() != "")
        assert chrome.get_editor_text() == "steer one\n\nfollow two"
        assert harness._steering_queue._messages == []
        assert harness._follow_up_queue._messages == []
        pipe.send_text("\x03")  # Ctrl+C clears the editor (idle)
        await _wait(lambda: chrome.get_editor_text() == "")
        pipe.send_text("/quit\n")
        await _quit_within(task)


# === Sprint 6h₂₁ (ADR-0129) — /fork shell smoke test =======================
# The /fork closure is the logic-dense one (newest-first walk for the most
# recent user-role ``message`` entry). Other 6h₂₁ closures (/import, /clone,
# /tree) are thin glue and covered by the handler-level dispatch tests.


class _FakeMessage:
    def __init__(self, role: str) -> None:
        self.role = role


class _FakeEntry:
    def __init__(self, entry_id: str, kind: str, role: str | None = None) -> None:
        self.id = entry_id
        self.type = kind
        self.message = _FakeMessage(role) if role is not None else None


class _FakeForkSession:
    """Minimal Session shape for ``_fork_session`` — only needs
    ``get_entries`` + ``build_context`` (post-swap replay)."""

    def __init__(self, entries: list[_FakeEntry]) -> None:
        self._entries = entries

    async def get_entries(self) -> list[_FakeEntry]:
        return self._entries

    async def build_context(self) -> object:
        class _Ctx:
            messages: list[object] = []

        return _Ctx()


class _ForkRuntime(FakeRuntime):
    """Records ``runtime.fork`` args; returns a non-cancelled result so the
    closure proceeds to the replay branch."""

    def __init__(self, harness: FakeHarness, entries: list[_FakeEntry]) -> None:
        super().__init__(harness)
        self._session = _FakeForkSession(entries)
        self.fork_calls: list[tuple[str, str]] = []

    @property
    def session(self) -> _FakeForkSession:
        return self._session

    async def fork(self, entry_id: str, *, position: str = "before") -> object:
        self.fork_calls.append((entry_id, position))

        class _Result:
            cancelled = False

        return _Result()


async def test_run_tui_fork_picks_most_recent_user_message() -> None:
    # Entries in append order (oldest → newest): u1, a1, u2, a2. Reversed walk
    # in ``_fork_session`` must select ``u2`` (the most recent user-role
    # ``message`` entry) and call ``runtime.fork("u2", position="before")``.
    entries = [
        _FakeEntry("u1", "message", role="user"),
        _FakeEntry("a1", "message", role="assistant"),
        _FakeEntry("u2", "message", role="user"),
        _FakeEntry("a2", "message", role="assistant"),
    ]
    harness = FakeHarness()
    async with _harness_chrome(harness=harness) as (_runtime, chrome, pipe):
        runtime = _ForkRuntime(harness, entries)
        task = asyncio.ensure_future(
            run_tui(
                runtime,  # type: ignore[arg-type]
                cwd=".",
                chrome=chrome,
                install_signal_handlers=False,
            )
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/fork\n")
        await _wait(lambda: runtime.fork_calls == [("u2", "before")])
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_fork_with_no_user_message_degrades_gracefully() -> None:
    # Entries with no user-role ``message``: the closure must emit
    # "No user message to fork before." and NOT call ``runtime.fork``.
    entries = [
        _FakeEntry("a1", "message", role="assistant"),
        _FakeEntry("t1", "thinking_level_change", role=None),
    ]
    harness = FakeHarness()
    async with _harness_chrome(harness=harness) as (_runtime, chrome, pipe):
        runtime = _ForkRuntime(harness, entries)
        task = asyncio.ensure_future(
            run_tui(
                runtime,  # type: ignore[arg-type]
                cwd=".",
                chrome=chrome,
                install_signal_handlers=False,
            )
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/fork\n")
        # The closure commits a yellow Text; we don't easily read scrollback in
        # this smoke test, so the assertion is the negative: ``fork`` MUST NOT
        # be called. A small post-submit settle keeps the assertion robust.
        await asyncio.sleep(0.05)
        assert runtime.fork_calls == []
        pipe.send_text("/quit\n")
        await _quit_within(task)


# === Sprint 6h₂₂ (ADR-0130) — auto-retry UI countdown subscriber ============
# Closes the 6h₂₀ v2 deferral. Drives synthetic AutoRetryStart/End events into
# the harness subscriber and asserts the chrome ``__auto_retry__`` widget +
# the interrupt-handler swap (Esc during countdown calls abort_retry, not
# abort).


class _RetryHarness(FakeHarness):
    """FakeHarness + ``abort_retry`` recording for the Esc-during-countdown
    handler swap test."""

    def __init__(self) -> None:
        super().__init__()
        self.retry_aborts = 0

    def abort_retry(self, *, withdraw_unanswered: bool = False) -> None:
        self.retry_aborts += 1


async def test_run_tui_auto_retry_countdown_shows_and_clears_widget() -> None:
    from aelix_agent_core.types import (
        AutoRetryEndEvent,
        AutoRetryStartEvent,
    )

    async with _harness_chrome(harness=_RetryHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        # Renderer subscribed → there's exactly one subscriber wired by run_tui.
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        # Emit start (delay 1s so the tick task gets a real cycle but the test
        # doesn't sit too long).
        subscriber(
            AutoRetryStartEvent(
                attempt=2,
                max_attempts=3,
                delay_ms=1000,
                error_message="overloaded",
            )
        )
        # The widget shows up on the very first tick (set_widget is called
        # before the first sleep). Poll the chrome widget slot.
        await _wait(lambda: "__auto_retry__" in chrome._widgets_above)
        widget_lines = chrome._widgets_above["__auto_retry__"]
        text = " ".join(widget_lines)
        assert "Retrying (2/3)" in text
        assert "Esc to cancel" in text

        # End event clears the widget + commits a transcript line.
        subscriber(AutoRetryEndEvent(success=True, attempt=2, final_error=None))
        await _wait(lambda: "__auto_retry__" not in chrome._widgets_above)

        pipe.send_text("/quit\n")
        await _quit_within(task)


@pytest.mark.parametrize(
    ("delay_ms", "label"),
    [(500, "in 1s"), (1000, "in 1s"), (1500, "in 2s")],
    ids=["500ms", "1000ms", "1500ms"],
)
async def test_run_tui_auto_retry_countdown_rounds_seconds_up(delay_ms: int, label: str) -> None:
    """#408 review round 3: settings.json ``retry.baseDelayMs`` can ask for a
    sub-second wait, which ``int(remaining)`` showed as "in 0s" (and 1.5 s as
    "in 1s"). pi's countdown rounds up (``countdown-timer.ts:18``, Math.ceil)."""

    from aelix_agent_core.types import AutoRetryEndEvent, AutoRetryStartEvent

    async with _harness_chrome(harness=_RetryHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        subscriber(
            AutoRetryStartEvent(
                attempt=1, max_attempts=3, delay_ms=delay_ms, error_message="overloaded"
            )
        )
        await _wait(lambda: "__auto_retry__" in chrome._widgets_above)
        assert chrome._widgets_above["__auto_retry__"] == [
            f"⟳ Retrying (1/3) {label}… Esc to cancel"
        ]
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="Retry cancelled"))
        await _wait(lambda: "__auto_retry__" not in chrome._widgets_above)
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_auto_retry_esc_calls_abort_retry_not_abort() -> None:
    # Sprint 6h₂₂ — during the countdown, ``out_chrome.on_interrupt`` is
    # swapped to call ``harness.abort_retry()`` (Pi parity). ``abort()`` (which
    # tears down the whole turn) must NOT be invoked.
    from aelix_agent_core.types import (
        AutoRetryEndEvent,
        AutoRetryStartEvent,
    )

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        subscriber(
            AutoRetryStartEvent(
                attempt=1, max_attempts=3, delay_ms=2000, error_message="429"
            )
        )
        await _wait(lambda: "__auto_retry__" in chrome._widgets_above)

        # Fire the swapped handler (chrome.on_interrupt is what Esc binds to).
        assert chrome.on_interrupt is not None
        chrome.on_interrupt()
        # The swap routed Esc to ``abort_retry`` — NOT ``abort``.
        assert harness.retry_aborts == 1
        assert harness.aborts == 0

        # Cleanly end so the test doesn't hang on the ticker.
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="cancelled"))
        await _wait(lambda: "__auto_retry__" not in chrome._widgets_above)

        # After end, the interrupt handler is restored → Esc calls ``abort``.
        chrome.on_interrupt()
        await _wait(lambda: harness.aborts == 1)
        assert harness.retry_aborts == 1  # unchanged

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_auto_retry_end_without_prior_start_is_idempotent() -> None:
    # W-review HIGH (Sprint 6h₂₂): a stray ``auto_retry_end`` arriving without
    # an active retry must NOT commit a misleading "✖ Retry failed" transcript
    # line — chrome invariants (widget cleared, handler restored) are still
    # applied idempotently, but the commit is skipped.
    from aelix_agent_core.types import AutoRetryEndEvent

    async with _harness_chrome(harness=_RetryHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        # No prior start. Send a stray end.
        subscriber(AutoRetryEndEvent(success=False, attempt=0, final_error="stray"))
        # A short settle so the test doesn't pass on async-not-yet-scheduled.
        await asyncio.sleep(0.05)
        # Widget never appeared.
        assert "__auto_retry__" not in chrome._widgets_above
        # No retry-related transcript line was committed. The smoke test
        # doesn't read scrollback directly, but the subscriber returning
        # without raising is the actual contract.

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_auto_retry_shutdown_cancels_ticker_mid_backoff() -> None:
    """/quit mid-backoff CANCELS the countdown ticker instead of awaiting it out.

    W-review LOW-3 (Sprint 6h₂₂): the ``finally`` in ``run_tui`` must cancel
    ``retry_countdown_ref["task"]``; without the cancel it falls through to the
    ``await countdown_task`` on the next line and the shutdown sits out the
    whole auto-retry backoff.

    #303 — THIS TEST USED TO BE DECIDED BY A CLOCK, AND THE CLOCK FLAKED.
    It armed a 10 s backoff and asserted ``asyncio.wait_for(task, timeout=2)``,
    i.e. "cancelled" was inferred from "finished in under 2 s". On the
    windows-latest leg (run 35435149407, py3.11, commit 8aaede2) that inference
    lost its margin and the test failed; it passed on a re-run.

    The gate is now CAUSAL, in ADR-0225's sense ("caused, not timed"): a ticker
    that reaches the END of its backoff runs ``_hand_back_retry_interrupt`` —
    which swaps ``chrome.on_interrupt`` back to the full-turn handler and paints
    "⟳ Retrying (1/3) now… Esc to interrupt" (shell.py ``_tick_retry_countdown``
    / ``_hand_back_retry_interrupt``). A ticker cancelled mid-backoff does
    neither, so the test reads those two facts instead of a stopwatch.

    That buys a 10 s margin where there was a 2 s one, plus a regression that
    names itself — NOT immunity to a slow box. The cause being read is still
    produced by the product's own 10 s backoff, so a box slow enough to sit that
    backoff out before /quit is processed still turns a correct build red.
    MEASURED here on a correct build, /quit delayed after the widget is up:
    9.5 s → GREEN, 10.5 s → RED (handler swapped, "now…" painted). Loop
    starvation — the windows shape — is weaker than a plain delay: a 12 s block
    across the /quit window let ``run_tui`` take 12.02 s to return and still came
    back GREEN, because the expired ticker timer and the queued /quit become
    runnable in the same turn and the teardown gets there first.

    The surviving bound (``_SHUTDOWN_CEILING``) is an anti-hang bound and must
    stay ABOVE the 10 s backoff: a regressed shutdown has to be allowed to
    finish so it reaches the assertions below, rather than being cut off by a
    timeout that would only say "timed out".

    SABOTAGE THAT TURNS THIS RED (measured, see the #303 commit body): delete
    ``countdown_task.cancel()`` from ``run_tui``'s ``finally`` and leave the
    ``await countdown_task`` — the handover fires and both assertions below
    report it by name.
    """

    from aelix_agent_core.types import AutoRetryStartEvent

    async with _harness_chrome(harness=_RetryHarness()) as (runtime, chrome, pipe):
        # Record every line the retry widget is ever given. Installed BEFORE
        # run_tui so nothing can be missed, and it delegates, so the widget
        # dict the waits below read stays real.
        retry_paints: list[list[str] | None] = []
        _real_set_widget = chrome.set_widget

        def _spy_set_widget(key: str, lines: list[str] | None, *, above: bool = True) -> None:
            if key == "__auto_retry__":
                retry_paints.append(None if lines is None else list(lines))
            _real_set_widget(key, lines, above=above)

        chrome.set_widget = _spy_set_widget  # type: ignore[method-assign]

        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        subscriber(
            AutoRetryStartEvent(
                attempt=1, max_attempts=3, delay_ms=10_000, error_message="overloaded"
            )
        )
        await _wait(lambda: "__auto_retry__" in chrome._widgets_above)
        # Mid-backoff the interrupt is wired to ``_on_retry_interrupt``. Capture
        # it by identity: the end-of-backoff handover is the only thing that can
        # replace it from here, and it does so under any wording.
        interrupt_mid_backoff = chrome.on_interrupt

        # The orphan check below matches a coroutine name as a STRING, and a
        # string that nothing gates is an assertion that can stop asserting.
        # MEASURED (#303 review): orphan the ticker for real — delete BOTH the
        # ``cancel()`` and the ``await`` from ``run_tui``'s ``finally`` — AND
        # rename ``_tick_retry_countdown`` in shell.py, and this test went back
        # to ``1 passed in 0.17s``. So the same list is built HERE, where the
        # ticker is provably alive mid-backoff, and asserted to hold exactly one
        # task. A rename now fails loudly on this line instead of quietly
        # hollowing out the one after /quit.
        def _live_tickers() -> list[asyncio.Task[Any]]:
            return [
                t
                for t in asyncio.all_tasks()
                if getattr(t.get_coro(), "__qualname__", "").endswith("_tick_retry_countdown")
            ]

        armed = _live_tickers()
        assert len(armed) == 1, (
            "expected exactly one live _tick_retry_countdown task while the 10 s "
            f"backoff runs, found {armed}. If shell.py renamed the ticker "
            "coroutine, the orphan assertion below matches nothing and asserts "
            "nothing — rename it in BOTH places."
        )

        pipe.send_text("/quit\n")
        await _quit_within(task, ceiling=_SHUTDOWN_CEILING)

        # The other half of the stated intent — "no orphan task" — had no gate
        # at all: deleting BOTH the cancel and the await leaves the ticker
        # running and the OLD test passed, because run_tui still returned
        # promptly. Clock-free, so it costs nothing to keep.
        orphans = _live_tickers()
        assert not orphans, f"/quit left the countdown ticker running: {orphans}"

    painted = [line for lines in retry_paints if lines for line in lines]
    assert painted, (
        "the countdown never painted, so this test never reached the state it "
        "gates — the set_widget spy or the auto-retry wiring is broken"
    )
    assert chrome.on_interrupt is interrupt_mid_backoff, (
        "/quit sat out the 10 s auto-retry backoff instead of cancelling the "
        "ticker: the ticker reached its end-of-backoff handover and swapped the "
        f"interrupt handler back. painted={painted}"
    )
    assert not any("now…" in line for line in painted), (
        "/quit sat out the 10 s auto-retry backoff instead of cancelling the "
        f"ticker: the end-of-backoff widget was painted. painted={painted}"
    )


async def test_run_tui_ctrl_g_external_editor_round_trips_through_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sprint 6h₂₃ (ADR-0131): Ctrl+G snapshots the current editor text into a
    # temp file, suspends prompt-toolkit via ``in_terminal``, spawns $EDITOR,
    # then replaces the editor text with the saved content. The smoke test:
    #   - patches ``subprocess.run`` to rewrite the temp file in place
    #     (simulating the user editing + :wq);
    #   - patches ``in_terminal`` to a no-op async context manager so the
    #     headless ``DummyOutput`` chrome doesn't deadlock on the TTY suspend.
    import subprocess as _subprocess
    from contextlib import asynccontextmanager as _ctxmgr

    from aelix_coding_agent.tui import shell as _shell

    captured_paths: list[str] = []

    def _fake_run(argv: list[str], **_kw: object) -> object:
        # ``argv = [editor, path]``. Rewrite the temp file as if the user
        # edited it, then return a CompletedProcess so caller code is happy.
        path = argv[-1]
        captured_paths.append(path)
        with open(path, "w", encoding="utf-8") as f:
            f.write("edited prompt body\n")

        class _CP:
            returncode = 0

        return _CP()

    @_ctxmgr
    async def _fake_in_terminal() -> AsyncGenerator[None, None]:
        yield None

    monkeypatch.setattr(_subprocess, "run", _fake_run)
    # ``shell.py`` hoists ``in_terminal`` to module-level; patch the binding
    # the closure actually resolves through. W-review LOW-2 simplification
    # over the prior ``importlib`` dance.
    monkeypatch.setattr(_shell, "in_terminal", _fake_in_terminal)

    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        try:
            await _wait(lambda: chrome.app.is_running)
            chrome.set_editor_text("draft prompt")
            pipe.send_text("\x07")  # Ctrl+G
            await _wait(lambda: chrome.get_editor_text() == "edited prompt body")
            assert len(captured_paths) == 1
            import os as _os

            assert not _os.path.exists(captured_paths[0])
        finally:
            # The test's success condition is the editor-text round-trip, NOT
            # graceful run_tui shutdown — cancel the task to release the
            # context manager regardless of test outcome.
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def test_run_tui_ctrl_g_input_loop_gates_during_editor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # W-review HIGH-1 (Sprint 6h₂₃, ADR-0131): while $EDITOR is open, any
    # input that lands on the parent TTY (buffered Enter, pasted /quit, …)
    # MUST be dropped by the input loop — the editor's set_editor_text will
    # overwrite the buffer in a moment and a turn must not start.
    import subprocess as _subprocess
    from contextlib import asynccontextmanager as _ctxmgr

    from aelix_coding_agent.tui import shell as _shell

    release = asyncio.Event()

    def _slow_fake_run(argv: list[str], **_kw: object) -> object:
        # The mock blocks in a worker thread (asyncio.to_thread) until the
        # test releases it — simulating the user editing for a while.
        # ``asyncio.run`` from a non-loop thread won't work, so poll instead.
        import time

        while not release.is_set():
            time.sleep(0.01)
        path = argv[-1]
        with open(path, "w", encoding="utf-8") as f:
            f.write("done\n")

        class _CP:
            returncode = 0

        return _CP()

    @_ctxmgr
    async def _fake_in_terminal() -> AsyncGenerator[None, None]:
        yield None

    monkeypatch.setattr(_subprocess, "run", _slow_fake_run)
    monkeypatch.setattr(_shell, "in_terminal", _fake_in_terminal)

    harness = FakeHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        try:
            await _wait(lambda: chrome.app.is_running)
            chrome.set_editor_text("draft")
            pipe.send_text("\x07")  # Ctrl+G — opens the (slow) editor
            # Let the input loop pick up the Ctrl+G + start the editor task.
            await asyncio.sleep(0.05)
            # Now the editor is mid-flight. A pasted-Enter scenario:
            pipe.send_text("this would have been a turn\n")
            pipe.send_text("/quit\n")
            # Settle so the input loop processes both lines.
            await asyncio.sleep(0.1)
            # The gate dropped both lines — no turn fired, no quit-return.
            assert harness.prompts == []
            assert chrome.app.is_running, "input loop must not have exited"
        finally:
            # Release the editor so the task can complete; then cancel.
            release.set()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def test_run_tui_ctrl_g_blocked_while_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The Ctrl+G handler refuses to spawn the editor while a turn is running
    # (the editor would compete for the TTY with the live model output).
    import subprocess as _subprocess

    called: list[int] = []

    def _fake_run(_argv: list[str], **_kw: object) -> object:
        called.append(1)

        class _CP:
            returncode = 0

        return _CP()

    monkeypatch.setattr(_subprocess, "run", _fake_run)

    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        try:
            await _wait(lambda: chrome.app.is_running)
            chrome.set_running(True)  # simulate an in-flight turn
            pipe.send_text("\x07")  # Ctrl+G
            await asyncio.sleep(0.1)
            assert called == []
            chrome.set_running(False)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def test_run_tui_auto_retry_back_to_back_starts_cancel_prior_ticker() -> None:
    # A second ``auto_retry_start`` (attempt 2) arriving while attempt 1 is
    # still ticking must cancel the prior task + refresh the widget label to
    # the new attempt count.
    from aelix_agent_core.types import (
        AutoRetryEndEvent,
        AutoRetryStartEvent,
    )

    async with _harness_chrome(harness=_RetryHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        subscriber(
            AutoRetryStartEvent(
                attempt=1, max_attempts=3, delay_ms=5000, error_message="429"
            )
        )
        await _wait(lambda: "__auto_retry__" in chrome._widgets_above)
        assert "(1/3)" in " ".join(chrome._widgets_above["__auto_retry__"])

        subscriber(
            AutoRetryStartEvent(
                attempt=2, max_attempts=3, delay_ms=5000, error_message="429"
            )
        )
        # The new ticker overwrites the widget label.
        await _wait(lambda: "(2/3)" in " ".join(chrome._widgets_above["__auto_retry__"]))

        subscriber(AutoRetryEndEvent(success=True, attempt=2, final_error=None))
        await _wait(lambda: "__auto_retry__" not in chrome._widgets_above)

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def _wait_slow(predicate) -> None:  # type: ignore[no-untyped-def]
    """``_wait`` with a bound sized for a loaded box.

    Every use of this asserts PRESENCE (a widget appeared, an abort landed), so a
    longer bound can only remove false failures. Two of these gates flaked at the
    3 s default during a full-suite run that shared the box with a seven-agent
    workflow, which is the shape of load CI actually has.

    #303 took that argument and applied it to ``_wait`` itself, whose default is
    now ``_WAIT_CEILING`` (10 s). This wrapper survives for the handful of waits
    that were singled out as the slowest, and keeps the wider 20 s bound.
    """

    await _wait(predicate, timeout=20.0)


# === #147 — the interrupt handover, once the backoff is over ==================
#
# ADR-0215 closed #147 by handing the interrupt key back to the full-turn abort
# once the backoff ends, so Ctrl+C is not inert for the whole retry REQUEST.
# NOTHING PINNED IT. Measured on 7815cc6: deleting the handover line left
# ``tests/tui/ tests/test_auto_retry.py tests/rpc/`` at 1710 passed / 1 skipped
# — the fix for a shipped bug could be removed in silence. These four tests are
# that gate, and each one below names the sabotage it is the answer to.


async def _armed_retry(
    chrome: AelixChrome, subscriber: Callable[[object], None], *, delay_ms: int
) -> None:
    """Put the chrome in the mid-backoff state: Esc wired to ``abort_retry``."""

    from aelix_agent_core.types import AutoRetryStartEvent

    subscriber(
        AutoRetryStartEvent(
            attempt=1, max_attempts=3, delay_ms=delay_ms, error_message="429"
        )
    )
    await _wait_slow(lambda: "__auto_retry__" in chrome._widgets_above)


async def test_run_tui_retry_agent_start_hands_the_interrupt_back_at_once() -> None:
    """#147 round 2 — the handover is driven by ``agent_start``, not a timer.

    SABOTAGE: delete the ``_hand_back_retry_interrupt()`` call from the
    ``agent_start`` arm of ``_on_agent_event``. The backoff here is 30 s, so a
    handover that still waits for the ticker's own clock cannot arrive and the
    final assertion reads ``aborts == 0`` instead.

    WHY A TIMER IS THE WRONG SIGNAL. The ticker's ``asyncio.sleep`` is a SECOND
    clock for the same nominal delay, started a scheduling hop after the
    harness started its first, and it shares the prompt-toolkit loop with a
    renderer measured at up to 226 ms of synchronous work per frame (ADR-0221).
    Measured against the real harness: idle, the ticker wins by 2 ms; under
    150 ms of loop pressure the retry turn's ``turn_start`` lands 336 ms before
    the handover and at 400 ms it lands 1237 ms before — a window where the turn
    is visibly running and the interrupt is still the documented no-op.
    """

    from aelix_agent_core.types import AgentStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        # A backoff far longer than this test can wait for. If the handover is
        # timed rather than caused, it does not happen inside this test at all.
        await _armed_retry(chrome, subscriber, delay_ms=30_000)
        assert chrome.on_interrupt is not None
        chrome.on_interrupt()
        assert harness.retry_aborts == 1, "mid-backoff Esc must still cancel the retry"
        assert harness.aborts == 0

        # The retry attempt begins — the request is going out NOW. A turn's retry
        # runs inside the turn wrapper (#409 review round 2: the "Esc to interrupt"
        # promise is made only while a turn runs, ``_retry_now_label``).
        chrome.set_running(True)
        subscriber(AgentStartEvent())

        await _wait_slow(lambda: "now…" in " ".join(chrome._widgets_above["__auto_retry__"]))
        label = " ".join(chrome._widgets_above["__auto_retry__"])
        assert "Esc to interrupt" in label, label
        assert "Esc to cancel" not in label, "the label must stop advertising the no-op"

        chrome.on_interrupt()
        await _wait_slow(lambda: harness.aborts == 1)
        assert harness.retry_aborts == 1, "the turn abort must not be a second abort_retry"

        chrome.set_running(False)
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_retry_countdown_expiry_still_hands_the_interrupt_back() -> None:
    """ADR-0215's own guarantee, pinned for the first time.

    SABOTAGE: delete the ``_hand_back_retry_interrupt()`` call at the end of
    ``_tick_retry_countdown``. No ``turn_start`` is emitted here, so the causal
    path cannot cover for it and Esc stays wired to ``abort_retry``.

    This is the backstop for a backoff that expires with no turn behind it.
    """

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        await _armed_retry(chrome, subscriber, delay_ms=50)
        # Let the ticker's own clock run out. No turn_start is sent.
        await _wait_slow(lambda: "now…" in " ".join(chrome._widgets_above["__auto_retry__"]))

        assert chrome.on_interrupt is not None
        chrome.on_interrupt()
        await _wait_slow(lambda: harness.aborts == 1)
        assert harness.retry_aborts == 0, "after the backoff Esc must abort the TURN"

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_agent_start_outside_a_retry_leaves_the_chrome_alone() -> None:
    """SABOTAGE: drop the ``pending is None`` guard in
    ``_hand_back_retry_interrupt``. Every ordinary turn would then paint a
    "Retrying (…)" widget over a session that never retried anything.
    """

    from aelix_agent_core.types import AgentStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        subscriber(AgentStartEvent())
        await asyncio.sleep(0.05)
        assert "__auto_retry__" not in chrome._widgets_above

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_a_finished_retry_is_not_repainted_by_the_next_turn() -> None:
    """SABOTAGE: delete ``retry_handover_ref["pending"] = None`` from
    ``_end_retry_countdown``. The next prompt's ``turn_start`` then repaints the
    finished sequence's "Retrying (1/3) now…" widget over a healthy turn — a
    stale banner claiming the provider is still failing.
    """

    from aelix_agent_core.types import AgentStartEvent, AutoRetryEndEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )

        await _armed_retry(chrome, subscriber, delay_ms=30_000)
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="cancelled"))
        await _wait_slow(lambda: "__auto_retry__" not in chrome._widgets_above)

        # A later, perfectly ordinary turn.
        subscriber(AgentStartEvent())
        await asyncio.sleep(0.05)
        assert "__auto_retry__" not in chrome._widgets_above

        pipe.send_text("/quit\n")
        await _quit_within(task)


# === WP-8 — /login + /logout + /stats + /extension wiring ===================


async def test_run_tui_wp8_commands_resolve_and_survive() -> None:
    # The four WP-8 commands are wired into the command context. With the bare
    # fake harness (no auth_storage / no get_session_stats threaded) /login,
    # /logout, and /stats each degrade gracefully and the REPL keeps running
    # (the barrier prompt proves nothing crashed and none were sent to the model).
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/login\n")  # no auth_storage → red "no auth storage"
        pipe.send_text("/logout\n")  # no auth_storage → red "no auth storage"
        pipe.send_text("/stats\n")  # no get_session_stats → degrade
        pipe.send_text("hi\n")  # barrier: REPL still alive and reaching the model
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


async def test_run_tui_extension_command_opens_tabbed_viewer_and_closes() -> None:
    # /extension is wired to context.tabbed (Stage A primitive). With no
    # extensions threaded + no mcp_manager the Installed tab is the empty-state
    # text; the modal opens and Esc closes it, then the REPL keeps running.
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/extension\n")
        await _wait(lambda: chrome.is_modal_open())  # the tabbed viewer opened
        pipe.send_text("\x1b")  # Esc closes the viewer
        await _wait(lambda: not chrome.is_modal_open())
        pipe.send_text("hi\n")  # barrier: REPL still alive
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


class _FakePluginIdentity:
    def __init__(self, name: str, version: str) -> None:
        self.name = name
        self.version = version


class _FakePluginManifest:
    def __init__(self, name: str, version: str) -> None:
        self.plugin = _FakePluginIdentity(name, version)


class _FakeExtension:
    def __init__(self, name: str, manifest: object | None) -> None:
        self.name = name
        self.manifest = manifest


class _FakeMcpConn:
    def __init__(self, name: str, transport: str, *, connected: bool) -> None:
        self.name = name
        self.transport = transport
        self.connected = connected


class _FakeMcpManager:
    def __init__(self, conns: list[_FakeMcpConn]) -> None:
        self.connections = {c.name: c for c in conns}


async def test_run_tui_extension_command_renders_populated_installed_tab() -> None:
    # End-to-end: a discovered extension list + a live mcp_manager threaded into
    # run_tui must reach the /extension Installed tab. Spy on context.tabbed to
    # capture the tabs the wired _open_extension passes, then drive the Installed
    # render closure and assert it shows the plugin + MCP rows (not just the
    # empty-state path the other smoke test covers).
    captured: dict[str, object] = {}

    async def _spy_tabbed(self, title, tabs, *, initial=0, filter_tabs=None):  # type: ignore[no-untyped-def]
        captured["title"] = title
        captured["tabs"] = list(tabs)
        # Do not actually mount a modal — just record the wiring + return.
        return None

    ext = _FakeExtension("my-plugin", _FakePluginManifest("My Plugin", "3.1.4"))
    mcp = _FakeMcpManager([_FakeMcpConn("srv", "stdio", connected=True)])

    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = FakeRuntime(FakeHarness())
        chrome = AelixChrome()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(AelixTUIContext, "tabbed", _spy_tabbed, raising=True)
            task = asyncio.ensure_future(
                run_tui(
                    runtime,  # type: ignore[arg-type]
                    cwd=".",
                    chrome=chrome,
                    install_signal_handlers=False,
                    extensions=[ext],  # type: ignore[list-item]
                    mcp_manager=mcp,  # type: ignore[arg-type]
                )
            )
            await _wait(lambda: chrome.app.is_running)
            pipe.send_text("/extension\n")
            await _wait(lambda: "tabs" in captured)
            pipe.send_text("/quit\n")
            await _quit_within(task)

    assert captured["title"] == "Extensions"
    tabs = dict(captured["tabs"])  # type: ignore[arg-type]
    assert list(tabs.keys()) == ["Installed", "Discover", "Sources"]
    installed_body = "\n".join(tabs["Installed"]())  # type: ignore[operator]
    # The threaded extension (manifest name + version) and the live MCP server
    # row both render — proving the discovered list + mcp_manager reached here.
    assert "✓ My Plugin 3.1.4" in installed_body
    assert "srv — stdio — connected" in installed_body


class _StatsTrackerHarness(FakeHarness):
    """FakeHarness exposing ``get_session_stats`` so /stats opens its dashboard."""

    async def get_session_stats(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(
            tokens=SimpleNamespace(
                input=100, output=50, cache_read=10, cache_write=5, total=160
            ),
            cost=0.0123,
            total_messages=4,
            user_messages=2,
            assistant_messages=2,
        )


async def test_run_tui_stats_command_opens_dashboard_and_closes() -> None:
    # With a harness exposing get_session_stats, /stats opens the framed tabbed
    # dashboard (Session/Activity/Efficiency); Esc closes it; REPL survives.
    async with _harness_chrome(harness=_StatsTrackerHarness()) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/stats\n")
        await _wait(lambda: chrome.is_modal_open())  # dashboard opened
        pipe.send_text("\t")  # Tab switches Session → Activity (no crash)
        await asyncio.sleep(0.05)
        pipe.send_text("\x1b")  # Esc closes
        await _wait(lambda: not chrome.is_modal_open())
        pipe.send_text("hi\n")  # barrier
        await _wait(lambda: runtime.harness.prompts == [("hi", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)
    assert runtime.harness.prompts == [("hi", "interactive")]


# === Issue #9 — extension /commands execute in the TUI ======================


def _ext_harness(handler, name: str = "hello") -> FakeHarness:
    from aelix_agent_core.harness._extension_runner import ExtensionRunner
    from aelix_coding_agent.extensions.api import Extension, RegisteredCommand

    class _ExtHarness(FakeHarness):
        def __init__(self) -> None:
            super().__init__()
            ext = Extension(name="demo")
            ext.commands[name] = RegisteredCommand(
                name=name, handler=handler, description="greet", source="demo"
            )
            self.extension_runner = ExtensionRunner(extensions=[ext])

        def make_command_context(self, *, repo=None, session_runtime=None):
            return object()  # the handlers in these tests ignore ctx

    return _ExtHarness()


async def test_run_tui_extension_command_runs_not_prompts() -> None:
    ran: list[str] = []

    def _hello(args, ctx):
        ran.append(args)
        return "hi from ext"

    async with _harness_chrome(harness=_ext_harness(_hello)) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/hello world\n")
        await _wait(lambda: ran == ["world"])
        pipe.send_text("/quit\n")
        await _quit_within(task)

    # The extension command ran with raw args and was NOT sent to the model.
    assert ran == ["world"]
    assert runtime.harness.prompts == []


async def test_run_tui_builtin_wins_over_extension_command() -> None:
    ran: list[str] = []

    # An extension also registers "help" — the built-in /help must win, so this
    # handler must NEVER run.
    harness = _ext_harness(lambda args, ctx: ran.append(args), name="help")
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/help\n")
        # barrier: a real prompt proves the input loop processed past /help.
        pipe.send_text("ping\n")
        await _wait(lambda: runtime.harness.prompts == [("ping", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)

    assert ran == []  # the built-in won; the extension's /help never ran


async def test_run_tui_rebind_rebinds_ui_to_new_harness() -> None:
    """Review MEDIUM-1: a session swap builds a fresh harness whose runtime
    defaults to the headless UI — the rebind must re-bind the live TUI ui so an
    extension command's ctx.ui (and hook/descriptor ui) keep working post-swap."""
    async with _harness_chrome() as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        assert runtime.rebind_cb is not None
        new_harness = FakeHarness()
        await runtime.rebind_cb(new_harness)
        # bind_ui was called on the NEW harness's runtime with the real TUI ui.
        assert new_harness.runtime.bound, "new harness runtime was not re-bound"
        assert isinstance(new_harness.runtime.bound[-1], AelixTUIContext)
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_extension_command_throw_survives() -> None:
    def _boom(args, ctx):
        raise RuntimeError("kaboom")

    async with _harness_chrome(harness=_ext_harness(_boom)) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/hello\n")  # handler raises — REPL must survive
        # barrier proves the loop survived the throw and is NOT stuck.
        pipe.send_text("ping\n")
        await _wait(lambda: runtime.harness.prompts == [("ping", "interactive")])
        pipe.send_text("/quit\n")
        await _quit_within(task)

    # The thrown command did not fall through to the model.
    assert runtime.harness.prompts == [("ping", "interactive")]


async def test_run_tui_resume_replays_custom_message_via_extension_renderer(
    tmp_path: Path,
) -> None:
    """Issue #62 (ADR-0183) — /resume takes the DISPLAY tier when the session
    exposes ``get_branch`` and dispatches the extension MessageRenderer
    (first-wins by custom_type; display=False gated before lookup)."""
    from aelix_agent_core.harness._extension_runner import ExtensionRunner
    from aelix_agent_core.session.entries import CustomMessageEntry, MessageEntry
    from aelix_ai.messages import TextContent, UserMessage
    from aelix_coding_agent.extensions.api import Extension

    calls: list[tuple[str, bool]] = []

    class _Comp:
        def render(self, width: int) -> list[str]:
            return ["CUSTOM-RENDERED"]

        def handle_input(self, data: str) -> None:
            pass

        def invalidate(self) -> None:
            pass

    def _ext_renderer(msg: object, options: object, theme: object) -> object:
        assert theme is not None  # the live TUI theme is threaded through
        calls.append(
            (getattr(msg, "custom_type", ""), bool(getattr(options, "expanded", False)))
        )
        return _Comp()

    ext = Extension(name="rplug")
    ext.message_renderers["status"] = _ext_renderer

    class _BranchSession(_ResumeSession):
        """A resume target that ALSO exposes get_branch (display tier)."""

        def __init__(self, session_file: str, entries: list[object]) -> None:
            super().__init__(session_file, [])
            self._entries = entries
            self.get_branch_calls = 0

        async def get_branch(self) -> list[object]:
            self.get_branch_calls += 1
            return list(self._entries)

    ts = "2026-07-04T00:00:00Z"
    entries: list[object] = [
        MessageEntry(
            id="1",
            parent_id=None,
            timestamp=ts,
            message=UserMessage(content=[TextContent(text="hi there")]),
        ),
        CustomMessageEntry(
            id="2",
            parent_id="1",
            timestamp=ts,
            custom_type="status",
            content="deploy green",
            display=True,
        ),
        CustomMessageEntry(
            id="3",
            parent_id="2",
            timestamp=ts,
            custom_type="status",
            content="hidden",
            display=False,
        ),
    ]
    new_path = _conversation_file(tmp_path, "new.jsonl")  # #754: /resume lists it
    metas = [
        _ResumeMeta("aaaaaaaa", "/s/active.jsonl", "2026-05-27T15:00"),
        _ResumeMeta("bbbbbbbb", new_path, "2026-05-27T14:00"),
    ]
    repo = _ResumeRepo(metas)
    active = _ResumeSession("/s/active.jsonl", [])
    target = _BranchSession(new_path, entries)
    harness = FakeHarness()
    harness.extension_runner = ExtensionRunner(  # type: ignore[attr-defined]
        extensions=[ext]
    )
    runtime = _ResumeRuntime(harness, repo, active, target=target)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        chrome = AelixChrome()
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/resume\n")
        await _wait(lambda: bool(repo.list_cwds))
        # #315: was ``sleep(0.1)`` — the Enter must reach the picker, not the editor.
        await _wait(lambda: chrome.is_modal_open(), what="the /resume picker to mount")
        pipe.send_text("\r")
        await _wait(lambda: bool(runtime.switch_calls))
        await _wait(lambda: bool(calls))  # renderer dispatched during replay
        pipe.send_text("/quit\n")
        await _quit_within(task)
    # DISPLAY tier taken, not build_context (which would leave this at 0). Two
    # readers now: the replay itself, plus the /stats baseline the swap seeds
    # from the arriving branch so Turns / Active time aren't 0 after a resume.
    assert target.get_branch_calls == 2
    assert calls == [("status", False)]  # display=False custom never dispatched


async def test_run_tui_fork_replays_custom_via_renderer_second_callsite() -> None:
    """Issue #62 review (NIT): the display-tier renderer dispatch is wired on
    the SECOND replay callsite too (_replay_after_swap: /fork·/clone·/import),
    not only /resume. /fork picks the recent user message, forks, then
    _replay_after_swap → _display_messages → get_branch → renderer.

    Issue #165 added a THIRD callsite — the startup paint — and this runtime
    exposes a ``session`` with history, so the custom renderer is now dispatched
    once at startup and once again on the fork. The wait was
    ``calls == ["status"]``, an exact equality that a second CORRECT dispatch
    cannot survive; it is widened rather than narrowed, because narrowing it
    (e.g. suppressing the startup replay for this fixture) would hide the very
    behaviour #165 adds. The point of the test is unchanged: the fork callsite
    dispatches. That is now the SECOND entry, so it is asserted positionally.
    """
    from aelix_agent_core.harness._extension_runner import ExtensionRunner
    from aelix_agent_core.session.entries import CustomMessageEntry, MessageEntry
    from aelix_ai.messages import TextContent, UserMessage
    from aelix_coding_agent.extensions.api import Extension

    calls: list[str] = []

    class _Comp:
        def render(self, width: int) -> list[str]:
            return ["FORK-CUSTOM-RENDERED"]

        def handle_input(self, data: str) -> None:
            pass

        def invalidate(self) -> None:
            pass

    def _ext_renderer(msg: object, options: object, theme: object) -> object:
        calls.append(getattr(msg, "custom_type", ""))
        return _Comp()

    ext = Extension(name="fplug")
    ext.message_renderers["status"] = _ext_renderer

    ts = "2026-07-04T00:00:00Z"
    branch: list[object] = [
        MessageEntry(id="u1", parent_id=None, timestamp=ts,
                     message=UserMessage(content=[TextContent(text="hi")])),
        CustomMessageEntry(id="c1", parent_id="u1", timestamp=ts,
                           custom_type="status", content="deploy green", display=True),
    ]

    class _ForkBranchSession(_FakeForkSession):
        async def get_branch(self, from_id: str | None = None) -> list[object]:
            return list(branch)

    class _ForkBranchRuntime(_ForkRuntime):
        def __init__(self, harness: FakeHarness, entries: list[_FakeEntry]) -> None:
            super().__init__(harness, entries)
            self._session = _ForkBranchSession(entries)  # type: ignore[assignment]

    entries = [_FakeEntry("u1", "message", role="user")]
    harness = FakeHarness()
    harness.extension_runner = ExtensionRunner(extensions=[ext])  # type: ignore[attr-defined]
    async with _harness_chrome(harness=harness) as (_r, chrome, pipe):
        runtime = _ForkBranchRuntime(harness, entries)
        task = asyncio.ensure_future(
            run_tui(runtime, cwd=".", chrome=chrome, install_signal_handlers=False)  # type: ignore[arg-type]
        )
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/fork\n")
        await _wait(lambda: runtime.fork_calls == [("u1", "before")])
        # [0] = the #165 startup paint, [1] = the fork's _replay_after_swap.
        await _wait(lambda: len(calls) == 2)
        assert calls == ["status", "status"]
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_registers_manifest_theme_on_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #21 themes (ADR-0184) — the startup _rebind runs _apply_ext_themes,
    registering a loaded extension's manifest theme so /settings can pick it;
    a rebind onto a harness WITHOUT the plugin un-registers it (reconcile)."""
    import textwrap

    from aelix_agent_core.contracts import parse_manifest_toml
    from aelix_agent_core.harness._extension_runner import ExtensionRunner
    from aelix_coding_agent.extensions.api import Extension
    from aelix_coding_agent.tui import themes as theme_registry

    pkg = tmp_path / "pkg"
    (pkg / "themes").mkdir(parents=True)
    (pkg / "themes" / "solar.toml").write_text(
        'name = "smoke-solar"\n[roles]\naccent = "green"\n', encoding="utf-8"
    )
    manifest = parse_manifest_toml(
        textwrap.dedent("""
            [plugin]
            id = "smoke-theme-plug"
            name = "Smoke Theme Plugin"
            version = "0.1.0"
            description = "Ships a theme"
            authors = ["Test <test@example.com>"]
            repository = "https://github.com/example/smoke-theme-plug"
            license = "MIT"

            [plugin.api]
            level = 1
            min_level = 1

            [plugin.entry]
            python = "x:setup"

            [activation]
            on_startup_finished = true

            [contributes]
            themes = [{ path = "themes/solar.toml" }]
        """).strip()
    )
    ext = Extension(name="smoke-theme-plug", manifest=manifest)
    ext.resolved_path = str(pkg)
    harness = FakeHarness()
    harness.extension_runner = ExtensionRunner(extensions=[ext])  # type: ignore[attr-defined]
    try:
        async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
            task = _launch(runtime, chrome)
            await _wait(lambda: theme_registry.get_theme("smoke-solar") is not None)
            assert "smoke-solar" in theme_registry.all_theme_names()
            # Reconcile: rebind onto a plugin-less harness un-registers it.
            assert runtime.rebind_cb is not None
            await runtime.rebind_cb(FakeHarness(), "reload")
            assert theme_registry.get_theme("smoke-solar") is None
            pipe.send_text("/quit\n")
            await _quit_within(task)
    finally:
        theme_registry.register_themes([])  # module-global cleanup


async def test_run_tui_settings_theme_picker_selects_manifest_theme(
    tmp_path: Path,
) -> None:
    """Issue #21 (ADR-0184) review MEDIUM: the /settings → Theme picker READS
    theme_registry.all_theme_names() (shell.py) — a revert to THEMES.keys()
    would silently drop manifest themes yet pass every unit test. Drive the
    real picker and select a plugin theme: it can only be chosen if the picker
    actually enumerated it."""
    import textwrap
    from types import SimpleNamespace

    from aelix_agent_core.contracts import parse_manifest_toml
    from aelix_ai.settings import SettingsManager
    from aelix_coding_agent.extensions.api import Extension
    from aelix_coding_agent.tui import themes as _themes

    (tmp_path / "themes").mkdir()
    (tmp_path / "themes" / "solar.toml").write_text(
        'name = "solarized"\n[roles]\naccent = "green"\n', encoding="utf-8"
    )
    manifest = parse_manifest_toml(
        textwrap.dedent("""
            [plugin]
            id = "theme-plug"
            name = "Theme Plugin"
            version = "0.1.0"
            description = "Ships a theme"
            authors = ["Test <test@example.com>"]
            repository = "https://github.com/example/theme-plug"
            license = "MIT"

            [plugin.api]
            level = 1
            min_level = 1

            [plugin.entry]
            python = "theme_plug_mod:setup"

            [activation]
            on_startup_finished = true

            [contributes]
            themes = [{ path = "themes/solar.toml" }]
        """).strip()
    )
    ext = Extension(name="theme-plug", manifest=manifest)
    ext.resolved_path = str(tmp_path)
    harness = _SettingsHarness()
    harness.extension_runner = SimpleNamespace(  # type: ignore[attr-defined]
        extensions=[ext]
    )
    sm = SettingsManager.in_memory({"theme": "default"})
    try:
        async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
            task = _launch(runtime, chrome, settings_manager=sm)
            await _wait(lambda: chrome.app.is_running)
            # Wait until the plugin theme has been registered (startup _rebind).
            await _wait(lambda: _themes.get_theme("solarized") is not None)
            pipe.send_text("/settings\n")
            await _wait(lambda: chrome.is_modal_open())
            menu = chrome._modal
            pipe.send_text("Theme\n")  # filter+select the Theme row → sub-picker
            # #315: was ``sleep(0.1)``. Typed before the sub-picker mounts,
            # "solarized" filters the settings MENU to nothing and the theme is
            # never persisted — so wait for a different modal in the slot.
            await _wait(
                lambda: chrome._modal is not None and chrome._modal is not menu,
                what="the theme sub-picker to replace the /settings menu",
            )
            pipe.send_text("solarized\n")  # filter to the plugin theme + Enter
            # It can only be persisted if the picker's list included it.
            await _wait(lambda: sm.get_theme() == "solarized")
            await _esc_until_settings_closed(chrome, pipe)
            chrome.request_eof()
            chrome.exit()
            await _quit_within(task)
        assert sm.get_theme() == "solarized"  # picker enumerated the manifest theme
    finally:
        _themes.register_themes([])  # module-global cleanup


# === resumed /stats baseline (Defect B) ======================================


class _BranchSession:
    """A session whose branch carries two prompts spanning 11 seconds."""

    def __init__(self) -> None:
        self.branch_reads = 0

    async def get_branch(self, from_id: str | None = None) -> list[object]:
        from types import SimpleNamespace

        self.branch_reads += 1

        def _msg(ts: str, role: str) -> SimpleNamespace:
            return SimpleNamespace(
                type="message", timestamp=ts, message=SimpleNamespace(role=role)
            )

        return [
            SimpleNamespace(type="session", timestamp="2026-08-07T10:00:00.000Z"),
            _msg("2026-08-07T10:00:40.000Z", "user"),
            _msg("2026-08-07T10:00:45.000Z", "assistant"),
            _msg("2026-08-07T10:00:48.000Z", "user"),
            _msg("2026-08-07T10:00:51.000Z", "assistant"),
        ]


class _ResumedRuntime(FakeRuntime):
    """A runtime host that exposes a resumed session, as the real one does."""

    def __init__(self, harness: FakeHarness, session: _BranchSession) -> None:
        super().__init__(harness)
        self._session = session

    @property
    def session(self) -> _BranchSession:
        return self._session


async def test_run_tui_seeds_stats_baseline_from_the_resumed_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Startup must seed /stats from the resumed branch, not leave it at 0.

    Asserts the tracker is actually seeded rather than that ``get_branch`` was
    called — ``build_context`` reads the branch too, so a call count would pass
    without the baseline ever reaching the tracker.
    """

    seeded: list[Any] = []
    real_seed = tui_shell.SessionActivityTracker.seed_resumed

    def _record(self: Any, prior: Any) -> None:
        seeded.append(prior)
        real_seed(self, prior)

    monkeypatch.setattr(
        tui_shell.SessionActivityTracker, "seed_resumed", _record, raising=True
    )

    session = _BranchSession()
    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = _ResumedRuntime(FakeHarness(), session)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert len(seeded) == 1, "startup must seed the /stats baseline exactly once"
    # Two prompts on the branch, spanning 10:00:40 → 10:00:51.
    assert seeded[0].turns == 2
    assert seeded[0].seconds == 11.0


async def test_run_tui_startup_survives_a_session_without_a_branch() -> None:
    """A runtime host with no ``session`` seam must not break the launch."""

    async with _harness_chrome() as (runtime, chrome, pipe):
        # FakeRuntime deliberately exposes no ``.session`` at all.
        assert not hasattr(runtime, "session")
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0


# === footer context meter freshness (Defect D) ===============================
#
# The footer paints CACHED scalars refreshed only by ``_refresh_context_usage``.
# That ran on ``turn_end`` alone, which is too early AND too rare:
#
#  - historically too EARLY on success: state was appended only after the loop
#    returned, while turn_end fired inside it. #320 now commits messages at
#    message_end. These doubles retain the old stale shape as an adversarial
#    guard on settlement refreshes and asynchronous stats completion order.
#  - too RARE at compaction: ``/compact`` changes the real context with no
#    following ``turn_end``, so the meter kept painting the pre-compaction
#    number and made a working compaction look like a no-op.


class _ContextMeterHarness(FakeHarness):
    """Reports a context that SHRINKS on the second read, as compaction does.

    Carries a REAL :class:`HookBus`, deliberately. An earlier version of these
    tests used a hand-rolled double exposing a public ``handlers`` dict (the real
    bus keeps ``_handlers`` private) and invoked the handler with ONE argument.
    That pinned the double instead of the seam and passed against a handler the
    real bus could never call — the registration was dead in production. Emitting
    through the real bus is what makes the ``handler(event, ctx)`` arity contract
    an actual assertion.
    """

    def __init__(self) -> None:
        super().__init__()
        self.stats_calls = 0
        from aelix_agent_core.harness.hooks import HookBus

        self.hooks = HookBus(lambda: None)  # type: ignore[assignment]

    async def get_session_stats(self) -> object:
        from types import SimpleNamespace

        self.stats_calls += 1
        # First read = pre-compaction 32.3K; every later read = post 19.0K.
        tokens = 32300 if self.stats_calls <= 1 else 19000
        return SimpleNamespace(
            tokens=SimpleNamespace(
                input=tokens, output=0, cache_read=0, cache_write=0, total=tokens
            ),
            cost=0.0,
            total_messages=4,
            context_usage=SimpleNamespace(
                tokens=tokens, context_window=200000, percent=tokens / 2000.0
            ),
        )


async def test_compaction_end_refreshes_the_footer_context_meter() -> None:
    """A /compact with no following turn must still update the meter."""

    harness = _ContextMeterHarness()
    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        listener = harness.subscribers[0]
        before = harness.stats_calls

        from types import SimpleNamespace

        listener(SimpleNamespace(type="compaction_end"))
        await _wait(lambda: harness.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.stats_calls > before, "compaction_end must refresh the meter"


async def test_shell_refreshes_the_meter_on_settled_not_only_turn_end() -> None:
    """``settled`` is the first point the finished turn is in ``state.messages``.

    Emits through the REAL :class:`HookBus`, so the handler's ``(event, ctx)``
    arity is genuinely exercised: the bus calls ``handler(event, ctx)``
    (``hooks.py:1458``), and a one-parameter handler raises ``TypeError`` here
    instead of being swallowed at DEBUG the way ``core.py:6358-6359`` swallows it in
    production.
    """

    from aelix_agent_core.harness.hooks import SettledHookEvent

    harness = _ContextMeterHarness()
    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        before = harness.stats_calls

        # Real emit — this is the production call shape, not a hand-rolled one.
        await harness.hooks.emit(SettledHookEvent(next_turn_count=0))
        await _wait(lambda: harness.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.stats_calls > before, "settled must refresh the meter"


async def test_settled_handler_survives_a_real_bus_emit_arity() -> None:
    """Pin the arity contract directly: the registered handler must be callable
    by the real bus. A 1-arg handler raises TypeError inside ``emit``."""

    from aelix_agent_core.harness.hooks import HookBus, SettledHookEvent

    ran: list[int] = []
    bus = HookBus(lambda: None)

    async def _one_arg(_event: Any) -> None:  # the shape that was shipped broken
        ran.append(1)

    bus.on("settled", _one_arg, source="arity-probe")
    with pytest.raises(TypeError, match="positional argument"):
        await bus.emit(SettledHookEvent(next_turn_count=0))
    assert ran == [], "a 1-arg handler never runs on the real bus"

    # The shape the shell now registers.
    ran2: list[int] = []
    bus2 = HookBus(lambda: None)

    async def _two_arg(_event: Any, _ctx: Any = None) -> None:
        ran2.append(1)

    bus2.on("settled", _two_arg, source="arity-probe")
    await bus2.emit(SettledHookEvent(next_turn_count=0))
    assert ran2 == [1]


async def test_settled_hook_moves_to_the_new_harness_on_a_session_swap() -> None:
    """A swap builds a NEW bus; without re-registration the meter goes silent."""

    from aelix_agent_core.harness.hooks import SettledHookEvent

    first = _ContextMeterHarness()
    second = _ContextMeterHarness()
    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = FakeRuntime(first)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)

        # Drive the swap through the rebind callback run_tui registered.
        runtime._harness = second
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(second, "resume")

        before = second.stats_calls
        await second.hooks.emit(SettledHookEvent(next_turn_count=0))
        await _wait(lambda: second.stats_calls > before)

        # …and the OLD bus must no longer drive the meter.
        stale = second.stats_calls
        await first.hooks.emit(SettledHookEvent(next_turn_count=0))
        await asyncio.sleep(0.05)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert second.stats_calls > before, "the resumed harness must refresh the meter"
    assert second.stats_calls == stale, "the old bus must be unsubscribed"


class _OutOfOrderStatsHarness(FakeHarness):
    """First stats read is SLOW and STALE; every later read is fast and fresh.

    Reproduces the historical pre-#320 state delay plus asynchronous completion
    ordering: the first read can still FINISH last because each stats read
    awaits ``get_branch`` file I/O.
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        # Armed EXPLICITLY by the test rather than keyed off a call count:
        # startup already performs its own refresh, so "the first read" is not
        # the read under test and keying on it made this assert nothing.
        self.slow_stale_next = False
        # #315: the stale read used to dawdle a fixed 0.25 s and the tests
        # slept 0.45 s on the bet that it had finished. On a starved loop that
        # bet fails both ways — the read has not finished (and the guard is
        # never exercised), or the "later" event has not landed yet (and the
        # read is not stale at all). Now the read parks until the test
        # releases it, and says when it has returned: ``_refresh_context_usage``
        # awaits this coroutine directly and does not suspend again before it
        # paints or drops, so once ``stale_returned`` is observable from
        # another task the paint-or-drop decision has already been made.
        self.release_stale = asyncio.Event()
        self.stale_returned = False
        from aelix_agent_core.harness.hooks import HookBus

        self.hooks = HookBus(lambda: None)  # type: ignore[assignment]

    async def get_session_stats(self) -> object:
        from types import SimpleNamespace

        self.calls += 1
        if self.slow_stale_next:
            self.slow_stale_next = False
            await self.release_stale.wait()  # the stale reader dawdles
            tokens = 32300
            self.stale_returned = True
        else:
            tokens = 19000
        return SimpleNamespace(
            tokens=SimpleNamespace(
                input=tokens, output=0, cache_read=0, cache_write=0, total=tokens
            ),
            cost=0.0,
            total_messages=4,
            context_usage=SimpleNamespace(
                tokens=tokens, context_window=200000, percent=tokens / 2000.0
            ),
        )


async def _release_stale_read(harness: _OutOfOrderStatsHarness) -> None:
    """Let the parked stale read finish, and wait until it has."""

    assert not harness.stale_returned, "the stale read finished before it was released"
    harness.release_stale.set()
    await _wait(lambda: harness.stale_returned, what="the released stale stats read to return")


async def test_a_slow_stale_refresh_cannot_paint_over_a_newer_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Last-SCHEDULED-wins, not last-to-finish-wins.

    Without the generation guard the turn_end refresh — started first, finished
    last — repaints its pre-extend snapshot on top of the settled refresh,
    turning a deterministic one-turn lag into a nondeterministic one.
    """

    from aelix_agent_core.harness.hooks import SettledHookEvent

    painted: list[str | None] = []
    real_set = AelixTUIContext.set_context_label

    def _record(self: Any, label: str | None) -> None:
        painted.append(label)
        real_set(self, label)

    monkeypatch.setattr(AelixTUIContext, "set_context_label", _record)

    harness = _OutOfOrderStatsHarness()
    with create_pipe_input() as pipe, create_app_session(
        input=pipe, output=DummyOutput()
    ):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        # Let the startup refresh finish so it cannot consume the armed read.
        await asyncio.sleep(0.05)
        painted.clear()
        calls_before = harness.calls

        from types import SimpleNamespace

        # turn_end schedules the SLOW/STALE refresh…
        harness.slow_stale_next = True
        harness.subscribers[0](SimpleNamespace(type="turn_end"))
        await asyncio.sleep(0)  # let the task start and reach its await
        # …then settled schedules the FAST/FRESH one, which finishes first.
        await harness.hooks.emit(SettledHookEvent(next_turn_count=0))
        # The fresh read finishes first, by construction rather than by 0.25 s…
        await _wait(
            lambda: any(p and "19K" in p for p in painted),
            what="the fresh settled refresh to paint 19K",
        )
        # …and only then does the stale one come back.
        await _release_stale_read(harness)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.calls - calls_before >= 2, "both refreshes must have run"
    labels = [p for p in painted if p]
    assert labels, "the meter must paint at least once"
    # The stale 32.3K reader finished LAST and must have been dropped.
    assert "19K" in labels[-1], f"final label was stale: {labels[-1]!r}"
    assert "32" not in labels[-1]


async def test_run_tui_echo_bar_reaches_the_glass_in_the_colour_it_pins() -> None:
    """#48 round two, read off a terminal emulator rather than off a string.

    Everything else that guards this colour measures the escape stream. That
    catches a wrong style; it cannot catch the stream being right and the glass
    being wrong, and the whole complaint that reopened #48 was about glass. So
    this one drives ``run_tui`` for real, hands the chrome a console whose bytes
    we keep, and replays those bytes through ``pyte`` to read the CELLS back.

    ``pyte`` is a faithful parser, which bounds what this can prove: it will not
    reproduce a terminal that substitutes the bright slot for a bold basic
    colour, nor tmux re-picking the nearest of sixteen on the way out. Those are
    the two things that broke the old style and NEITHER is visible from here — a
    green run of this test is evidence that the pinned pair arrives, not that
    every terminal can render it. The unit gates alongside it are what pin the
    reduction behaviour.
    """

    import io

    import pyte
    from aelix_coding_agent.tui.render import _USER_ECHO_STYLE
    from rich.console import Console

    buf = io.StringIO()
    turn = "refactor the retry backoff so the abort path closes the socket"
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        # INSIDE the session, like ``_harness_chrome``: the constructor builds the
        # prompt_toolkit Application, which binds to whichever app session is
        # ambient at that moment. Built outside, the chrome listens to the real
        # one and the pipe's keystrokes never arrive — measured, the PROMPT wait
        # timed out and it read as an echo failure.
        chrome = AelixChrome(
            console=Console(file=buf, force_terminal=True, color_system="truecolor", width=80)
        )
        runtime = FakeRuntime(FakeHarness())
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text(turn + "\n")
        await _wait(lambda: runtime.harness.prompts == [(turn, "interactive")])
        await _wait(lambda: "» refactor" in buf.getvalue())
        pipe.send_text("/quit\n")
        await _quit_within(task)

    screen = pyte.Screen(80, 24)
    pyte.Stream(screen).feed(buf.getvalue())

    # The style is the source of the expectation, so this test does not have to
    # be edited when the colour is; what it pins is that the glass agrees with
    # the constant, and that the bar covers whole rows.
    fg, bg = (
        part.strip().removeprefix("bold ").lstrip("#")
        for part in _USER_ECHO_STYLE.split(" on ")
    )

    rows = [y for y in range(24) if any(c.bg == bg for c in screen.buffer[y].values())]
    assert rows, (
        "no cell on the glass carries the echo ground — which is the defect this "
        "test exists for, and also what a broken detector looks like:\n"
        + "\n".join(f"{y:>2} {screen.display[y]!r}" for y in range(12))
    )
    painted = [c for y in rows for c in screen.buffer[y].values() if c.bg == bg]
    assert len(painted) >= 80, f"only {len(painted)} cells carry the ground"
    for cell in painted:
        assert cell.fg == fg, (cell.data, cell.fg)
    assert any("» refactor" in screen.display[y] for y in rows), screen.display[rows[0]]

    # WHAT THIS DELIBERATELY DOES NOT ASSERT: that each row paints all 80 cells.
    # The bar is committed to SCROLLBACK while the chrome repaints below it, so
    # what pyte holds is a screen the two writers share and the bar's rows are
    # offset by whatever the chrome left on them — measured, the last row of a
    # wrapped bar starts at column 45. Edge-to-edge coverage is a property of the
    # emitted stream and ``_painted_rows`` in test_event_renderer.py measures it
    # there, off the bytes, for exactly this reason. Asserting it here would be
    # asserting the scroll position, not the bar.


# === the meter DURING a turn, and after /model (#249) =========================
#
# The refresh above is the turn-BOUNDARY story. It cannot serve a mid-turn read
# at all: ``turn_end`` already fires once per provider round-trip
# (``loop.py:308``, inside the ``loop.py:251`` tool-call loop),
# yet before #320 the harness only extended state after the loop returned,
# so a thirty-tool turn ran thirty stats walks
# that every time estimated over the SAME unchanged list and repainted the
# pre-turn number. The mid-turn figure therefore comes from the ``message_end``
# payload, and the stats walk is SKIPPED while such a figure is held.
#
# Every double here sets ``current_model``: ``_live_context_usage`` short-circuits
# on a missing or zero ``context_window`` (the same probe
# ``_get_context_usage_safe`` opens with), so a double without one paints
# nothing and the assertions would pass against a dead code path.

_LIVE_MODEL = SimpleNamespace(id="anthropic/claude-x", context_window=200_000)
_LIVE_MODEL_1M = SimpleNamespace(id="anthropic/claude-xl", context_window=1_000_000)


def _assistant_with(tokens: int) -> Any:
    """A finished assistant response reporting ``tokens`` of context."""

    from aelix_ai.messages import AssistantMessage, TextContent

    return AssistantMessage(
        content=[TextContent(text="ok")],
        stop_reason="end_turn",
        usage={"input_tokens": tokens},
    )


def _message_end(tokens: int) -> Any:
    from aelix_agent_core.types import MessageEndEvent

    return MessageEndEvent(message=_assistant_with(tokens))


def _record_paints(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Record EVERY ``set_context_label`` call, not just the ones that repaint.

    The unchanged-label short-circuit lives inside the method, so recording the
    calls is what makes a paint SEQUENCE visible — which is the only shape in
    which "the meter never steps down" can be asserted.
    """

    painted: list[str | None] = []
    real_set = AelixTUIContext.set_context_label

    def _record(self: Any, label: str | None) -> None:
        painted.append(label)
        real_set(self, label)

    monkeypatch.setattr(AelixTUIContext, "set_context_label", _record)
    return painted


class _TurnStalenessHarness(FakeHarness):
    """``get_session_stats`` reports the PRE-turn figure until the turn settles.

    This preserves the historical pre-#320 stale shape as an adversarial
    double, keeping the regression guard against a per-round-trip refresh
    replacing direct usage with an older stats value.
    """

    def __init__(self) -> None:
        super().__init__()
        self.stats_calls = 0
        self.settled_tokens: int | None = None
        self.current_model = _LIVE_MODEL
        from aelix_agent_core.harness.hooks import HookBus

        self.hooks = HookBus(lambda: None)  # type: ignore[assignment]

    async def get_session_stats(self) -> object:
        self.stats_calls += 1
        tokens = self.settled_tokens if self.settled_tokens is not None else 10_100
        return SimpleNamespace(
            tokens=SimpleNamespace(
                input=tokens, output=0, cache_read=0, cache_write=0, total=tokens
            ),
            cost=0.0,
            total_messages=4,
            context_usage=SimpleNamespace(
                tokens=tokens, context_window=200_000, percent=tokens / 2000.0
            ),
        )


async def test_a_mid_turn_message_end_moves_the_meter_without_a_stats_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T4 — the number is in the event, so nothing is awaited to paint it."""

    painted = _record_paints(monkeypatch)
    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)  # let the startup refresh finish
        painted.clear()
        before = harness.stats_calls

        harness.subscribers[0](_message_end(96_900))

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert painted and painted[0] == "◔ 48% · 96.9K/200K", painted
    assert harness.stats_calls == before, "the live paint must not walk the messages"


async def test_a_slow_stale_refresh_cannot_paint_over_a_live_mid_turn_paint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T5 — the live paint claims a NEWER generation, so the guard drops the
    in-flight stats read exactly as it drops a superseded one."""

    painted = _record_paints(monkeypatch)
    harness = _OutOfOrderStatsHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        harness.slow_stale_next = True
        harness.subscribers[0](SimpleNamespace(type="compaction_end"))
        await asyncio.sleep(0)  # let the refresh task reach its await
        harness.subscribers[0](_message_end(96_900))
        await _release_stale_read(harness)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    labels = [p for p in painted if p]
    assert labels[-1] == "◔ 48% · 96.9K/200K", labels


async def test_a_model_switch_at_idle_refreshes_the_meter() -> None:
    """T6 — ``/model``, the picker, the post-``/login`` pick and an extension's
    ``ctx.set_model`` all funnel into ``harness.set_model``, which emits this
    one event (``core.py:3200``). Nothing in the TUI used to listen, so the
    denominator changed and the percentage did not."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await asyncio.sleep(0.05)
        before = harness.stats_calls

        await harness.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _wait(lambda: harness.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.stats_calls > before, "model_select must refresh the meter"


class _RecordingHooks:
    """Records ``on()`` registrations, the handlers themselves and the
    unsubscribes; ``emit`` is a no-op.

    Holding the handler is what lets a test invoke it OFF the bus — the only way
    to isolate the handler's own ``contextlib.suppress`` from the registration's
    ``error_mode="continue"``, since through the bus either one alone suffices.
    """

    def __init__(self) -> None:
        self.registrations: list[tuple[str, dict[str, Any]]] = []
        self.handlers: dict[str, Any] = {}
        self.unsub_calls: list[str] = []

    def on(self, event_type: str, handler: Any, **kwargs: Any) -> Callable[[], None]:
        self.registrations.append((event_type, kwargs))
        self.handlers[event_type] = handler

        def _unsub() -> None:
            self.unsub_calls.append(event_type)

        return _unsub

    async def emit(self, _event: object) -> None:
        return None


async def test_the_model_select_registration_is_error_isolated() -> None:
    """T7a — ``error_mode="continue"``, because the bus default is ``"throw"``
    and ``set_model`` re-raises a handler error as ``AgentHarnessError`` AFTER
    ``_state.model`` has already been replaced (``core.py:3226``)."""

    harness = FakeHarness()
    harness.hooks = _RecordingHooks()  # type: ignore[assignment]
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    model_select = [kw for name, kw in harness.hooks.registrations if name == "model_select"]
    assert model_select, harness.hooks.registrations
    assert model_select[0]["error_mode"] == "continue"
    assert model_select[0]["source"] == "tui-context-meter"


async def test_a_raising_meter_repaint_cannot_fail_the_model_switch() -> None:
    """T7b — the behavioural half. A kwarg assertion only mirrors the
    implementation back at itself; what must hold is that ``emit`` RETURNS.
    Otherwise a footer bug prints ``✖ model switch failed`` for a switch that
    worked, on a model the harness has already adopted."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        # A live value is held, so the hook takes its repaint branch…
        harness.subscribers[0](_message_end(96_900))

        exploded: list[int] = []

        def _boom(_usage: object) -> str | None:
            exploded.append(1)
            raise RuntimeError("footer formatter exploded")

        # #497: a scoped patch, not ``monkeypatch.undo()``. That undo also took
        # back tests/tui/conftest.py's AELIX_CODING_AGENT_DIR (and every other
        # pin) while this TUI still ran, and its update check writes
        # ``<agent dir>/update_check.json`` when the feed answers.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tui_shell, "_format_context_label", _boom)
            # …which now raises. The emit must still complete.
            await harness.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    # Without the registration this test is vacuous — emit would return for the
    # trivial reason that nothing listened. The raise is the evidence the
    # handler ran and reached the formatter.
    assert exploded, "the model_select handler never ran"


async def test_the_model_select_hook_moves_to_the_new_harness_on_a_swap() -> None:
    """T8 — a swap builds a new bus; without re-registration ``/model`` stops
    moving the meter after the first ``/resume``."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    first = _ContextMeterHarness()
    first.current_model = _LIVE_MODEL
    second = _ContextMeterHarness()
    second.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(first)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)

        runtime._harness = second
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(second, "resume")

        before = second.stats_calls
        await second.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _wait(lambda: second.stats_calls > before)

        stale = second.stats_calls
        await first.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await asyncio.sleep(0.05)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert second.stats_calls > before, "the resumed harness must drive the meter"
    assert second.stats_calls == stale, "the old bus must be unsubscribed"


async def test_a_mid_turn_model_change_reuses_the_cached_live_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T9 — the tokens are already known, so only the denominator moves. A
    stats walk here would repaint the PRE-turn number against the new window."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    painted = _record_paints(monkeypatch)
    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        harness.subscribers[0](_message_end(96_900))
        before = harness.stats_calls
        harness.current_model = _LIVE_MODEL_1M
        await harness.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await asyncio.sleep(0.05)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert painted[:2] == ["◔ 48% · 96.9K/200K", "◔ 10% · 96.9K/1M"], painted
    assert harness.stats_calls == before, "the cached tokens make this O(1)"


async def test_the_meter_never_steps_down_inside_a_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T10 🔴 — the sequence, not the final value.

    ``settled`` corrects the label at the end of the turn whatever happens in
    between, so a final-label assertion is worthless: it stays green through
    ``40.1K → 10.1K → 60.1K → 10.1K → 70.1K``, which is precisely the flicker
    #249 is about and which an unconditional per-round-trip refresh produces.
    """

    from aelix_agent_core.harness.hooks import SettledHookEvent

    painted = _record_paints(monkeypatch)
    harness = _TurnStalenessHarness()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()
        listener = harness.subscribers[0]

        # One provider round-trip: the response, then its tool results.
        listener(_message_end(40_100))
        listener(SimpleNamespace(type="turn_end"))
        await asyncio.sleep(0.05)
        # The second round-trip of the SAME turn.
        listener(_message_end(60_100))
        listener(SimpleNamespace(type="turn_end"))
        await asyncio.sleep(0.05)
        # The turn ends: now — and only now — the stats read is authoritative.
        harness.settled_tokens = 70_100
        listener(SimpleNamespace(type="agent_end"))
        await harness.hooks.emit(SettledHookEvent(next_turn_count=0))
        await _wait(lambda: any("70.1K" in (p or "") for p in painted))

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    labels = [p for p in painted if p]
    assert labels == [
        "◔ 20% · 40.1K/200K",
        "◔ 30% · 60.1K/200K",
        "◔ 35% · 70.1K/200K",
    ], labels
    assert "10.1K" not in " ".join(labels), (
        "the pre-turn figure was repainted mid-turn — the meter stepped DOWN"
    )


async def test_a_session_swap_drops_the_cached_live_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T11 — otherwise ``/resume`` then ``/model`` repaints the PRIOR session's
    token count against the new window; the same leak ``_rebind`` already
    resets ``_context_label`` for."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    painted = _record_paints(monkeypatch)
    first = _ContextMeterHarness()
    first.current_model = _LIVE_MODEL
    second = _ContextMeterHarness()
    second.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(first)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(first.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        first.subscribers[0](_message_end(96_900))
        assert painted[-1] == "◔ 48% · 96.9K/200K", painted

        runtime._harness = second
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(second, "resume")

        before = second.stats_calls
        await second.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _wait(lambda: second.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert second.stats_calls > before, "the swap must drop the cache and re-read"
    labels = [p for p in painted if p]
    assert "96.9K" not in labels[-1], labels


async def test_compaction_end_drops_the_cached_live_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T12 — compaction REBUILDS ``_state.messages`` (``core.py:2452``), so the
    refresh it schedules is authoritative and the pre-compaction live figure is
    now the stale one."""

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    painted = _record_paints(monkeypatch)
    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        harness.subscribers[0](_message_end(96_900))
        harness.subscribers[0](SimpleNamespace(type="compaction_end"))
        await asyncio.sleep(0.05)
        before = harness.stats_calls

        await harness.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _wait(lambda: harness.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.stats_calls > before, "the else branch must have run"
    labels = [p for p in painted if p]
    assert "96.9K" not in labels[-1], labels


async def test_agent_end_releases_the_cache_so_the_next_turn_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T13 — the clear itself, which T10/T12 only exercise incidentally.

    If the cache outlived the turn, the FOLLOWING turn's ``turn_end`` would keep
    skipping the stats walk, and on a provider that stopped reporting usage the
    meter would freeze on the last figure it ever saw. ``agent_end`` is the
    right boundary because it is emitted on EVERY exit — including the abort
    (``core.py:6290``) and hook-failure (``core.py:6341``) close-outs, neither
    of which reaches ``settled`` at all.

    Asserted on the PAINTS rather than on ``get_session_stats`` calls: the
    turn_end branch also drives ``/stats`` history, which reads the stats
    unconditionally, so the call count says nothing about the meter.
    """

    painted = _record_paints(monkeypatch)
    harness = _TurnStalenessHarness()
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()
        listener = harness.subscribers[0]

        listener(_message_end(40_100))
        listener(SimpleNamespace(type="turn_end"))
        await asyncio.sleep(0.05)

        listener(SimpleNamespace(type="agent_end"))
        # A new turn whose provider reports no usage: the meter must go back to
        # the stats read rather than holding the previous turn's live figure.
        listener(SimpleNamespace(type="turn_end"))
        await _wait(lambda: any("10.1K" in (p or "") for p in painted))

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert painted[0] == "\u25d4 20% \u00b7 40.1K/200K", painted
    assert any("10.1K" in (p or "") for p in painted), (
        "agent_end must release the cached figure so turn_end walks again"
    )


async def test_a_reload_moves_the_model_select_hook_to_the_rebuilt_bus() -> None:
    """T8b — the ``/reload`` half of T8, and the reason the registration sits
    ABOVE ``_rebind``'s ``reason == "reload"`` early return.

    A reload keeps the Session but rebuilds the harness and its hook bus (issue
    #24, same P-302 factory), so a registration gated on ``reason != "reload"``
    would leave this handler on the dead bus and ``/model`` would stop moving the
    meter after the first ``/reload`` — the exact defect T8 pins for ``/resume``.
    Nothing pinned it in that direction: the mutation `if reason != "reload":`
    left all of ``tests/tui`` green.
    """

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    first = _ContextMeterHarness()
    first.current_model = _LIVE_MODEL
    second = _ContextMeterHarness()
    second.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(first)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)

        runtime._harness = second
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(second, "reload")

        before = second.stats_calls
        await second.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _wait(lambda: second.stats_calls > before)

        stale = second.stats_calls
        await first.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await asyncio.sleep(0.05)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert second.stats_calls > before, "the reloaded harness must drive the meter"
    assert second.stats_calls == stale, "the pre-reload bus must be unsubscribed"


async def test_a_reload_keeps_the_cached_live_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T14 — the other side of T11, and the reason ``live_tokens["n"] = None``
    sits BELOW the ``reason == "reload"`` return rather than above it.

    A reload keeps the same Session and the same visible transcript, so the live
    figure is still that session's; dropping it would cost a stats read for a
    number that has not changed. A swap (T11) must drop it. Moving the reset
    above the return left ``tests/tui`` green, so neither half was pinned.
    """

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    painted = _record_paints(monkeypatch)
    first = _ContextMeterHarness()
    first.current_model = _LIVE_MODEL
    second = _ContextMeterHarness()
    second.current_model = _LIVE_MODEL_1M
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(first)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(first.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        first.subscribers[0](_message_end(96_900))
        assert painted[-1] == "◔ 48% · 96.9K/200K", painted

        runtime._harness = second
        assert runtime.rebind_cb is not None
        await runtime.rebind_cb(second, "reload")

        before = second.stats_calls
        await second.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await asyncio.sleep(0.05)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert painted[-1] == "◔ 10% · 96.9K/1M", painted
    assert second.stats_calls == before, "a reload keeps the figure, so no walk"


async def test_the_model_select_handler_swallows_its_own_failure_off_the_bus() -> None:
    """T7c — the ``contextlib.suppress(Exception)`` in the handler body, isolated
    from the registration's ``error_mode="continue"``.

    Through the bus either mechanism alone satisfies T7b, so neither was pinned:
    deleting the suppress left every meter test green. Both catch exactly
    ``Exception`` (``hooks.py:1458-1463``), so the suppress is deliberate
    redundancy — a local guard that survives a registration which loses the
    kwarg. Invoking the handler directly is the only way to assert it.
    """

    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    harness.hooks = _RecordingHooks()  # type: ignore[assignment]
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        # A live figure is held, so the handler takes its repaint branch…
        harness.subscribers[0](_message_end(96_900))

        exploded: list[int] = []

        def _boom(_usage: object) -> str | None:
            exploded.append(1)
            raise RuntimeError("footer formatter exploded")

        # #497: scoped, as in T7b, not ``monkeypatch.undo()``.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tui_shell, "_format_context_label", _boom)
            handler = harness.hooks.handlers["model_select"]
            # …and raises. Called OFF the bus, so nothing else can swallow it.
            await handler(SimpleNamespace(model=_LIVE_MODEL_1M), None)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert exploded, "the handler never reached the formatter"


async def test_the_model_select_hook_is_unsubscribed_at_teardown() -> None:
    """T15 — shutdown releases the meter's ``model_select`` subscription.

    The handler closes over the whole TUI (``context``, ``runtime_host``,
    ``live_tokens``); leaving it on a harness that outlives the shell keeps all
    of that alive and lets a later ``set_model`` paint into a dead chrome. The
    teardown block was unpinned — deleting it left the full suite green.
    """

    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    harness.hooks = _RecordingHooks()  # type: ignore[assignment]
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        assert "model_select" in harness.hooks.handlers
        assert harness.hooks.unsub_calls == []

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert "model_select" in harness.hooks.unsub_calls, harness.hooks.unsub_calls


async def test_a_model_with_no_window_falls_back_to_the_stats_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T17 — the ``and window > 0`` half of the hook's repaint condition.

    A model whose ``context_window`` the registry does not know reports 0. Without
    that clause the cached-token branch divides by it, the ``ZeroDivisionError``
    disappears into the handler's suppress, and BOTH the repaint and the fallback
    refresh are skipped — the meter silently freezes on the old denominator. No
    test held a live figure across a switch to a windowless model, so deleting the
    clause left the suite green.
    """

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent

    painted = _record_paints(monkeypatch)
    harness = _ContextMeterHarness()
    harness.current_model = _LIVE_MODEL
    windowless = SimpleNamespace(id="anthropic/claude-unknown", context_window=0)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        harness.subscribers[0](_message_end(96_900))
        assert painted[-1] == "◔ 48% · 96.9K/200K", painted
        before = harness.stats_calls

        harness.current_model = windowless
        await harness.hooks.emit(ModelSelectHookEvent(model=windowless))
        await _wait(lambda: harness.stats_calls > before)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    assert harness.stats_calls > before, (
        "a windowless model must fall through to the authoritative read"
    )


async def test_a_mid_turn_model_repaint_claims_a_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T18 — the ``_next_context_usage_seq()`` inside the hook's cached-repaint
    branch, which T5 pins only for ``_paint_live_context_usage``.

    ``/model`` can land while a ``settled`` refresh is still awaiting its
    ``get_branch`` file I/O. Without claiming a generation the repaint leaves the
    in-flight read's generation current, so that read paints the OLD window's
    figure over the new one when it finally lands. Deleting the call left all 99
    meter tests green.
    """

    from aelix_agent_core.harness.hooks import ModelSelectHookEvent, SettledHookEvent

    painted = _record_paints(monkeypatch)
    harness = _OutOfOrderStatsHarness()
    harness.current_model = _LIVE_MODEL
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        runtime = FakeRuntime(harness)
        chrome = AelixChrome()
        task = _launch(runtime, chrome)
        await _wait(lambda: chrome.app.is_running)
        await _wait(lambda: bool(harness.subscribers))
        await asyncio.sleep(0.05)
        painted.clear()

        harness.subscribers[0](_message_end(96_900))
        # ``settled`` schedules a read that dawdles in its file I/O…
        harness.slow_stale_next = True
        await harness.hooks.emit(SettledHookEvent(next_turn_count=0))
        await asyncio.sleep(0)  # let it reach its await
        # …and the user switches model while it is still in flight.
        harness.current_model = _LIVE_MODEL_1M
        await harness.hooks.emit(ModelSelectHookEvent(model=_LIVE_MODEL_1M))
        await _release_stale_read(harness)

        pipe.send_text("/quit\n")
        code = await _quit_within(task)

    assert code == 0
    labels = [p for p in painted if p]
    assert labels[-1] == "◔ 10% · 96.9K/1M", labels


# === #409 — a compaction's summary retry counts down like the turn's ===========
#
# A manual ``/compact`` runs outside the ``set_running`` turn wrapper, so Esc was
# inert and Ctrl+C armed the exit window there - while the countdown said "Esc to
# cancel". The keys now reach the swapped handler for the length of a countdown,
# running or not, and a compaction's retry first shows the error it retries.


async def test_run_tui_a_retry_countdown_arms_the_interrupt_keys_while_no_turn_runs() -> None:
    """SABOTAGE: drop ``or self.interrupt_armed`` from the Ctrl+C binding, or set
    ``interrupt_armed`` to ``False`` in ``_start_retry_countdown``."""

    from aelix_agent_core.types import AutoRetryEndEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        assert chrome._running is False and chrome.interrupt_armed is False

        await _armed_retry(chrome, subscriber, delay_ms=60_000)
        assert chrome.interrupt_armed is True
        pipe.send_text("\x03")  # Ctrl+C while idle, during the countdown
        await _wait_slow(lambda: harness.retry_aborts == 1)
        assert harness.aborts == 0
        assert chrome._last_ctrl_c is None, "the exit window must not be armed"

        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="Retry cancelled"))
        await _wait_slow(lambda: "__auto_retry__" not in chrome._widgets_above)
        assert chrome.interrupt_armed is False
        pipe.send_text("\x03")  # idle again: the first press arms the exit window
        await _wait_slow(lambda: chrome._last_ctrl_c is not None)
        assert harness.retry_aborts == 1 and harness.aborts == 0

        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_a_retry_countdown_arms_esc_while_no_turn_runs() -> None:
    """SABOTAGE: drop ``or self.interrupt_armed`` from the Esc binding's filter."""

    from aelix_agent_core.types import AutoRetryEndEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        await _armed_retry(chrome, subscriber, delay_ms=60_000)
        pipe.send_text("\x1b")
        await _wait_slow(lambda: harness.retry_aborts == 1)
        assert harness.aborts == 0
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="Retry cancelled"))
        await _wait_slow(lambda: "__auto_retry__" not in chrome._widgets_above)
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_the_countdowns_expiry_disarms_the_keys() -> None:
    """After the backoff the request is in flight and a manual compaction cannot be
    interrupted: the keys go back to their idle meaning (SABOTAGE: keep
    ``interrupt_armed`` set in ``_hand_back_retry_interrupt``)."""

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        await _armed_retry(chrome, subscriber, delay_ms=50)
        await _wait_slow(lambda: "now…" in " ".join(chrome._widgets_above["__auto_retry__"]))
        assert chrome.interrupt_armed is False
        pipe.send_text("/quit\n")
        await _quit_within(task)


def test_a_compactions_retry_shows_the_error_it_retries_and_a_turns_does_not() -> None:
    """A turn's failed message already drew ``✖ <error>``; a summary request leaves
    none, so a retry that starts while "Compacting context…" is up draws it (pi:
    ``summarization_retry_scheduled`` -> ``showError``). The text is bounded the
    way every error line is (``safe_error_for_terminal``)."""

    from aelix_agent_core.types import AutoRetryStartEvent

    event = AutoRetryStartEvent(
        attempt=1, max_attempts=3, delay_ms=10, error_message="Error code: 502 \x1b[2J- Bad Gateway"
    )
    committed: list[object] = []
    assert tui_shell._show_summary_retry_error(event, {"active": False}, committed.append) is event
    assert committed == []
    assert tui_shell._show_summary_retry_error(event, {"active": True}, committed.append) is event
    assert len(committed) == 1
    line = committed[0]
    assert str(line).startswith("✖ Error code: 502")
    assert "\x1b" not in str(line)


# === #409 review round 2 — what the widget promises, and a split turn's two sequences


@pytest.mark.parametrize(
    ("running", "compacting", "promise"),
    [(False, True, False), (False, False, False), (True, True, True), (True, False, True)],
    ids=["extension-compact", "branch-summary", "turn-or-manual-compaction", "turn"],
)
async def test_run_tui_the_in_flight_label_promises_esc_only_when_esc_interrupts(
    running: bool, compacting: bool, promise: bool
) -> None:
    """After the countdown the retried request is in flight. Esc interrupts it only
    while the TUI runs something: a turn's own request and, since #347, a summary
    request under a turn or a ``/compact``, which ``abort()`` cancels. An extension's
    ``compact`` or ``navigate_tree`` runs outside that, so Esc is inert there. Round 1
    showed "Esc to interrupt" over all four (SABOTAGE: always pass ``True`` to
    ``_retry_now_label``)."""

    from aelix_agent_core.types import AutoRetryEndEvent, CompactionStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        if compacting:
            subscriber(CompactionStartEvent(reason="manual"))
        chrome.set_running(running)
        await _armed_retry(chrome, subscriber, delay_ms=50)
        await _wait_slow(lambda: "now…" in " ".join(chrome._widgets_above["__auto_retry__"]))
        expected = "⟳ Retrying (1/3) now…" + (" Esc to interrupt" if promise else "")
        assert chrome._widgets_above["__auto_retry__"] == [expected]
        assert chrome.interrupt_armed is False
        subscriber(AutoRetryEndEvent(success=True, attempt=1, final_error=None))
        chrome.set_running(False)
        pipe.send_text("/quit\n")
        await _quit_within(task)


def test_retry_now_label_reads_as_it_did_for_a_turn() -> None:
    assert tui_shell._retry_now_label(2, 3, True) == "⟳ Retrying (2/3) now… Esc to interrupt"
    assert tui_shell._retry_now_label(2, 3, False) == "⟳ Retrying (2/3) now…"


async def test_run_tui_a_split_turns_other_summary_keeps_its_countdown_and_esc() -> None:
    """A split turn's two summaries retry concurrently, each its own sequence on the
    turn's untagged events. When one sequence's ``auto_retry_end`` lands while the
    other is in its wait, that wait keeps its countdown and Esc still cancels it.
    Round 1 cleared the widget and disarmed Esc on the first end: in a real
    ``/compact`` the Esc pressed then cancelled nothing and the next request went
    out (SABOTAGE: ``_RetryWaits.end`` always returning False)."""

    from aelix_agent_core.types import AutoRetryEndEvent, AutoRetryStartEvent, CompactionStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        subscriber(CompactionStartEvent(reason="manual"))
        # Both summaries' first requests fail: two sequences open at attempt 1 ...
        for _ in range(2):
            subscriber(AutoRetryStartEvent(attempt=1, max_attempts=3, delay_ms=50, error_message="502"))
        await _wait_slow(lambda: "now…" in " ".join(chrome._widgets_above.get("__auto_retry__", [])))
        # ... both are sent again; the prefix summary's fails again and waits a minute ...
        subscriber(AutoRetryStartEvent(attempt=2, max_attempts=3, delay_ms=60_000, error_message="502"))
        await _wait_slow(lambda: "(2/3) in" in " ".join(chrome._widgets_above.get("__auto_retry__", [])))
        # ... and then the history summary's succeeds.
        subscriber(AutoRetryEndEvent(success=True, attempt=1, final_error=None))
        label = " ".join(chrome._widgets_above.get("__auto_retry__", []))
        assert "Retrying (2/3) in" in label and "Esc to cancel" in label, label
        assert chrome.interrupt_armed is True
        pipe.send_text("\x1b")
        await _wait_slow(lambda: harness.retry_aborts == 1)
        assert harness.aborts == 0
        subscriber(AutoRetryEndEvent(success=False, attempt=2, final_error="Retry cancelled"))
        assert "__auto_retry__" not in chrome._widgets_above
        assert chrome.interrupt_armed is False
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_a_countdown_that_runs_out_hands_over_to_a_wait_still_running() -> None:
    """The countdown shows the latest ``auto_retry_start``. When it runs out while an
    earlier, longer wait of the other sequence is still running, that wait's
    countdown takes over and Esc stays armed (round 1 handed the keys back and
    showed "now…" for a wait that was still running; SABOTAGE: drop the
    ``resume_other`` call from ``_hand_back_retry_interrupt``)."""

    from aelix_agent_core.types import AutoRetryEndEvent, AutoRetryStartEvent, CompactionStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        subscriber(CompactionStartEvent(reason="manual"))
        # The history summary is in its second wait (a minute); the prefix summary's
        # slow first request fails and starts a short wait - it becomes the countdown.
        subscriber(AutoRetryStartEvent(attempt=2, max_attempts=3, delay_ms=60_000, error_message="502"))
        subscriber(AutoRetryStartEvent(attempt=1, max_attempts=3, delay_ms=50, error_message="502"))
        def _label() -> str:
            return " ".join(chrome._widgets_above.get("__auto_retry__", []))

        # The short countdown runs out: either the longer wait's countdown or "now…".
        await _wait_slow(lambda: "(2/3) in" in _label() or "now…" in _label())
        label = _label()
        assert "Retrying (2/3) in" in label and "Esc to cancel" in label, label
        assert chrome.interrupt_armed is True
        pipe.send_text("\x1b")
        await _wait_slow(lambda: harness.retry_aborts == 1)
        for attempt in (2, 1):  # the abort ends every wait; each sequence closes
            subscriber(AutoRetryEndEvent(success=False, attempt=attempt, final_error="Retry cancelled"))
        assert "__auto_retry__" not in chrome._widgets_above
        assert chrome.interrupt_armed is False
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_a_failed_sequence_closes_the_countdown_at_once() -> None:
    """A summary sequence fails only when its compaction does (the other summary is
    cancelled and ends at once), and an abort ends every wait: a failed
    ``auto_retry_end`` clears the countdown and disarms the keys although another
    start's wait is still ahead (SABOTAGE: a failed end closing one sequence only)."""

    from aelix_agent_core.types import AutoRetryEndEvent, AutoRetryStartEvent, CompactionStartEvent

    harness = _RetryHarness()
    async with _harness_chrome(harness=harness) as (runtime, chrome, pipe):
        task = _launch(runtime, chrome)
        await _wait_slow(lambda: chrome.app.is_running)
        await _wait_slow(lambda: bool(runtime.harness.subscribers))
        subscriber: Callable[[object], None] = (
            runtime.harness.subscribers[0]  # type: ignore[assignment]
        )
        subscriber(CompactionStartEvent(reason="manual"))
        for _ in range(2):
            subscriber(AutoRetryStartEvent(attempt=1, max_attempts=3, delay_ms=60_000, error_message="502"))
        await _wait_slow(lambda: "__auto_retry__" in chrome._widgets_above)
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="Error code: 401"))
        assert "__auto_retry__" not in chrome._widgets_above
        assert chrome.interrupt_armed is False
        subscriber(AutoRetryEndEvent(success=False, attempt=1, final_error="CancelledError"))
        pipe.send_text("/quit\n")
        await _quit_within(task)


async def test_run_tui_shares_the_live_agent_profile_with_session_and_footer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aelix_coding_agent.tui.commands import match_command
    from prompt_toolkit.data_structures import Size
    from rich.console import Console

    service = SimpleNamespace(active=SimpleNamespace(name="reviewer"), list=list, delegation=dict)

    async def use(name: str | None, *, harness: object) -> str:
        service.active = SimpleNamespace(name=name) if name else None
        return "Profile switched"

    service.use = use

    async def exercise(runtime, chrome, _queue, _renderer, _descriptors, ctx, **_kwargs):
        console = Console(width=100)
        session = match_command("/session", ctx.commands)
        agents = match_command("/agents", ctx.commands)
        assert session is not None and session.handler is not None
        assert agents is not None and agents.handler is not None
        ctx.commit = console.print

        for profile in ("reviewer", "planner"):
            with console.capture() as capture:
                await session.handler(ctx, "")
            assert "agent profile" in capture.get() and profile in capture.get()
            assert f"agent: {profile}" in chrome._render_footer()
            if profile == "reviewer":
                await agents.handler(ctx, "use planner")
                runtime._harness = FakeHarness()
                await runtime.rebind_cb(runtime.harness)

        await agents.handler(ctx, "use --none")
        with console.capture() as capture:
            await session.handler(ctx, "")
        assert "agent profile" not in capture.get()
        assert "agent:" not in chrome._render_footer()

    monkeypatch.setattr(tui_shell, "_input_loop", exercise)
    async with _harness_chrome() as (runtime, chrome, _pipe):
        monkeypatch.setattr(chrome.app.output, "get_size", lambda: Size(rows=40, columns=120))
        assert await run_tui(
            runtime,  # type: ignore[arg-type]
            cwd=".",
            chrome=chrome,
            install_signal_handlers=False,
            agent_service=service,  # type: ignore[arg-type]
        ) == 0
