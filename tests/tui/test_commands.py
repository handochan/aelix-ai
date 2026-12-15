"""Sprint 6h₁₂a (ADR-0110) — built-in command core unit tests.

Pure: no Application/TTY. The registry + ``match_command`` + ``build_help_renderable``
are pure; ``/help`` dispatch is exercised through a fake ``CommandContext`` whose
``commit`` records the committed renderable. The startup banner content is asserted
by rendering ``_build_banner`` to plain text.
"""

from __future__ import annotations

import io
from typing import Any

import pytest
from aelix_coding_agent.tui.commands import (
    BUILTIN_COMMANDS,
    BuiltinCommand,
    CommandContext,
    build_help_renderable,
    match_command,
)
from rich.console import Console


def _render(renderable: object) -> str:
    buffer = io.StringIO()
    Console(file=buffer, width=80, no_color=True).print(renderable)
    return buffer.getvalue()


# === match_command (PURE) ===================================================


def test_match_command_resolves_help() -> None:
    cmd = match_command("/help", BUILTIN_COMMANDS)
    assert cmd is not None
    assert cmd.name == "help"
    assert cmd.handler is not None


def test_match_command_resolves_with_trailing_args() -> None:
    # "/help me" → the leading word "help".
    cmd = match_command("/help me", BUILTIN_COMMANDS)
    assert cmd is not None
    assert cmd.name == "help"


def test_match_command_unknown_returns_none() -> None:
    assert match_command("/nope", BUILTIN_COMMANDS) is None


def test_match_command_non_slash_returns_none() -> None:
    assert match_command("help", BUILTIN_COMMANDS) is None
    assert match_command("do /help later", BUILTIN_COMMANDS) is None


def test_match_command_bare_slash_returns_none() -> None:
    assert match_command("/", BUILTIN_COMMANDS) is None
    assert match_command("/ ", BUILTIN_COMMANDS) is None


def test_match_command_is_case_sensitive() -> None:
    assert match_command("/HELP", BUILTIN_COMMANDS) is None


def test_match_command_metadata_only_entries_resolve() -> None:
    # quit/reload are handler=None metadata entries (parse_input_line owns their
    # behavior); match_command still resolves them for completeness.
    for name in ("quit", "reload"):
        cmd = match_command(f"/{name}", BUILTIN_COMMANDS)
        assert cmd is not None
        assert cmd.name == name
        assert cmd.handler is None


def test_match_command_resolves_exit_alias_to_quit() -> None:
    # #66 item 1 — /exit is now an ALIAS of /quit (unified listing), so it
    # resolves to the single "quit" command rather than a separate "exit" entry.
    cmd = match_command("/exit", BUILTIN_COMMANDS)
    assert cmd is not None
    assert cmd.name == "quit"
    assert cmd.aliases == ("exit",)
    assert cmd.handler is None
    # The registry lists it exactly ONCE — there is no standalone "exit" entry.
    assert [c.name for c in BUILTIN_COMMANDS].count("exit") == 0
    assert [c.name for c in BUILTIN_COMMANDS].count("quit") == 1


# === build_help_renderable ==================================================


def test_help_renderable_lists_every_command() -> None:
    out = _render(build_help_renderable(BUILTIN_COMMANDS))
    for command in BUILTIN_COMMANDS:
        assert f"/{command.name}" in out
        assert command.description in out


# === /help dispatch (fake ctx) ==============================================


class _FakeChrome:
    pass


class _FakeHarness:
    current_model = None


async def test_help_handler_commits_table() -> None:
    committed: list[object] = []
    commands = list(BUILTIN_COMMANDS)
    ctx = CommandContext(
        chrome=_FakeChrome(),  # type: ignore[arg-type]
        harness=_FakeHarness(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=commands,
    )
    help_cmd = match_command("/help", commands)
    assert help_cmd is not None and help_cmd.handler is not None
    await help_cmd.handler(ctx, "")  # Sprint 6h₁₂d — handler takes (ctx, args)

    assert len(committed) == 1
    rendered = _render(committed[0])
    assert "/help" in rendered
    assert "/quit" in rendered  # the table lists the whole registry


# === startup banner =========================================================


class _Model:
    id = "anthropic/claude-opus-4-7"
    base_url = "https://api.anthropic.com"


class _Hooks:
    # HookBus shape: ``_handlers`` maps event-name → list of handlers (Feature A
    # counts the event types that have at least one handler).
    _handlers = {"before_tool_call": [lambda: None]}


class _Ext:
    def __init__(self, name: str) -> None:
        self.name = name


class _Runner:
    extensions = [_Ext("guardrail"), _Ext("permission")]


class _Tool:
    def __init__(self, name: str) -> None:
        self.name = name


class _BannerHarness:
    current_model = _Model()
    skills: list[Any] = []
    hooks = _Hooks()
    extension_runner = _Runner()

    def _action_get_all_tools(self) -> list[Any]:
        return [_Tool(n) for n in ("bash", "read", "write", "edit", "grep")]


def test_banner_contains_model_id_cwd_and_help_hint() -> None:
    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_BannerHarness(), "/home/me/project"))  # type: ignore[arg-type]
    assert "anthropic/claude-opus-4-7" in out
    assert "/home/me/project" in out
    assert "/help" in out
    assert "Aelix" in out


def test_banner_shows_version_and_all_sections() -> None:
    """Feature A (WP-5): the panel surfaces version + base url + the compact
    [Context]/[Tools]/[Skills]/[Hooks]/[Extensions] sections."""

    from aelix_coding_agent.cli.config import VERSION
    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_BannerHarness(), "/home/me/project"))  # type: ignore[arg-type]
    # Aligned layout (Sprint 6h₃₂): the summary label is dim + left-padded so its
    # value lines up with the section values below, so assert the label and value
    # share a line rather than pinning the exact (now multi-space) spacing.
    assert any("version:" in ln and VERSION in ln for ln in out.splitlines())
    assert "https://api.anthropic.com" in out  # base url rendered when non-empty
    assert "[Context]" in out
    assert "[Tools]" in out
    assert "5 active" in out  # tool count from _action_get_all_tools
    assert "[Skills]" in out
    assert "[Hooks]" in out
    assert "[Extensions]" in out
    assert "guardrail" in out and "permission" in out  # active extension names
    # #66 item 2 — the hint advertises interrupt AND the idle double-Ctrl+C exit.
    assert "Ctrl+C to interrupt" in out
    assert "Ctrl+C twice to exit" in out


def test_banner_hides_base_url_when_empty() -> None:
    """base url renders ONLY when non-empty (Feature A)."""

    class _NoBaseUrl:
        id = "local/model"
        base_url = ""

    class _Harness:
        current_model = _NoBaseUrl()

    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_Harness(), "/work"))  # type: ignore[arg-type]
    assert "baseurl:" not in out
    assert "local/model" in out


def test_banner_minimal_harness_does_not_raise() -> None:
    """A minimal/fake harness lacking skills/hooks/extension_runner/tools must
    render the sections as 'none' rather than raise (Feature A getattr-guards)."""

    class _Bare:
        current_model = None  # also exercises the 'unknown' model degrade

    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_Bare(), "/x"))  # type: ignore[arg-type]
    assert "unknown" in out
    assert "[Extensions]" in out
    assert "none" in out  # empty sections degrade to a dim 'none'


def test_banner_degrades_when_no_model() -> None:
    class _NoModel:
        current_model = None

    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_NoModel(), "/work"))  # type: ignore[arg-type]
    assert "unknown" in out
    assert "/work" in out


def test_banner_includes_terminal_logo_header() -> None:
    """The startup banner renders the Aelix terminal logo as a header — the
    block art, the title, and the tagline (B: TUI logo header)."""

    from aelix_coding_agent.tui._logo import LOGO_TAGLINE
    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_BannerHarness(), "/home/me/project"))  # type: ignore[arg-type]
    assert "█" in out  # block-art glyph rendered
    assert "Aelix Agent Runtime" in out  # title
    assert LOGO_TAGLINE in out  # positioning tagline


# === registry shape =========================================================


def test_builtin_command_is_frozen() -> None:
    cmd = BuiltinCommand("x", "desc")
    try:
        cmd.name = "y"  # type: ignore[misc]
    except Exception as exc:  # noqa: BLE001
        assert exc.__class__.__name__ == "FrozenInstanceError"
    else:  # pragma: no cover - frozen dataclass must raise
        raise AssertionError("BuiltinCommand must be frozen")


def test_sprint_a_registry_set() -> None:
    # Sprint 6h₁₂d added model/clear/compact/cost/tools/mode; the P0 consumer
    # batch added thinking + export; 6h₁₄a (ADR-0121) /expand; 6h₁₄b (ADR-0122)
    # /resume; 6h₁₅ (ADR-0123) /hotkeys + /new; 6h₂₁ (ADR-0129) /import + /fork
    # + /clone + /tree; 6h₂₇ (ADR-0155) /hooks + /mcp + /context; WP-0 (ADR-0157)
    # /permissions; WP-2 (ADR-0160) /statusline; ImplConsumers (ADR-0161)
    # /scoped-models; WP-8 /login + /logout (after model), /stats (after cost),
    # /extension (after mcp); issue #12 /skills (after tools; #511 renamed it
    # /skill, the on/off panel, with /skills its alias); ADR-0196 /agents
    # (after skills — the same shape of markdown resource, carrying identity
    # rather than a capability); #112 /trust (after login — both answer a
    # "who do I let act here" question, and pi groups them the same way); #510
    # renamed /tools to /tool, the on/off panel, with /tools its alias.
    names = [c.name for c in BUILTIN_COMMANDS]
    assert names == [
        "help",
        "hotkeys",
        "model",
        "login",
        "trust",
        "logout",
        "clear",
        "compact",
        "cost",
        "stats",
        "session",
        "name",
        "thinking",
        "tool",
        "skill",
        "agents",
        "hooks",
        "mcp",
        "extension",
        "context",
        "mode",
        "permissions",
        "settings",
        "scoped-models",
        "statusline",
        "expand",
        "export",
        "copy",
        "resume",
        "history",
        "new",
        "import",
        "fork",
        "clone",
        "tree",
        "quit",
        "reload",
    ]
    by_name: dict[str, Any] = {c.name: c for c in BUILTIN_COMMANDS}
    for required in (
        "help", "thinking", "expand", "export", "resume", "hotkeys", "new",
        "session", "name", "copy", "settings", "scoped-models", "statusline",
        "import", "fork", "clone", "tree", "hooks", "mcp", "context", "history",
        "login", "logout", "stats", "extension",
    ):
        assert by_name[required].handler is not None
    assert by_name["quit"].handler is None
    assert by_name["reload"].handler is None
    # #66 item 1 — /exit is an ALIAS of /quit, not a standalone registry entry.
    assert "exit" not in by_name
    assert by_name["quit"].aliases == ("exit",)


# === Sprint 6h₁₂d — model / context command handlers ========================


class _FakeModel:
    def __init__(self, id: str) -> None:
        self.id = id


class _SwitchHarness:
    """Records set_model calls + exposes a current_model for /model show."""

    def __init__(self, current: str | None = "anthropic/claude-opus-4-7") -> None:
        self.current_model = _FakeModel(current) if current is not None else None
        self.set_calls: list[object] = []

    async def set_model(self, model: object) -> None:
        self.set_calls.append(model)
        self.current_model = model  # type: ignore[assignment]


class _FakeTokens:
    input = 10
    output = 5
    total = 15


class _StatsHarness:
    total_messages = 4
    cost = 0.1234
    tokens = _FakeTokens()

    def __init__(self) -> None:
        self.called = 0

    async def get_session_stats(self) -> object:
        self.called += 1
        return self


class _CompactResult:
    summary = "did the thing"
    tokens_before = 999


class _CompactHarness:
    def __init__(self) -> None:
        self.compact_args: list[str | None] = []

    async def compact(self, instructions: str | None = None) -> object:
        self.compact_args.append(instructions)
        return _CompactResult()


class _ToolView:
    def __init__(self, name: str, description: str) -> None:
        self.name = name
        self.description = description


class _ToolsHarness:
    def _action_get_all_tools(self) -> list[object]:
        return [_ToolView("read_file", "Read a file"), _ToolView("bash", "Run bash")]


class _ModeHarness:
    def __init__(self) -> None:
        self.steering_mode = "one-at-a-time"
        self.mode_calls: list[str] = []

    def set_steering_mode(self, mode: str) -> None:
        if mode not in ("all", "one-at-a-time"):
            raise ValueError(f"bad mode {mode!r}")
        self.mode_calls.append(mode)
        self.steering_mode = mode


def _ctx(
    harness: object,
    committed: list[object],
    *,
    chrome: object | None = None,
    set_mode: Any | None = None,
    refresh_footer: Any | None = None,
    expand_lookup: Any | None = None,
    model_picker: Any | None = None,
    thinking_picker: Any | None = None,
    mcp_status: Any | None = None,
) -> CommandContext:
    return CommandContext(
        chrome=chrome if chrome is not None else _FakeChrome(),  # type: ignore[arg-type]
        harness=harness,  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
        set_mode=set_mode,
        refresh_footer=refresh_footer,
        expand_lookup=expand_lookup,
        model_picker=model_picker,
        thinking_picker=thinking_picker,
        mcp_status=mcp_status,
    )


def _run(cmd_name: str, ctx: CommandContext, args: str) -> None:
    import asyncio
    from collections.abc import Coroutine
    from typing import Any, cast

    command = match_command(f"/{cmd_name}", ctx.commands)
    assert command is not None and command.handler is not None
    # The handler is annotated Awaitable[None]; an async def returns a Coroutine
    # at runtime, which is what asyncio.run requires — cast to satisfy the type.
    asyncio.run(cast(Coroutine[Any, Any, None], command.handler(ctx, args)))


def test_model_no_arg_shows_current() -> None:
    committed: list[object] = []
    _run("model", _ctx(_SwitchHarness(), committed), "")
    assert any("anthropic/claude-opus-4-7" in _render(c) for c in committed)


def test_model_no_arg_opens_picker_when_wired() -> None:
    # Sprint 6h₂₆ (ADR-0154): no-arg /model opens the rich picker when the host
    # wired one, instead of printing the one-line status. The picker owns its own
    # output, so the handler commits nothing on this path.
    committed: list[object] = []
    calls: list[int] = []

    async def picker() -> None:
        calls.append(1)

    _run("model", _ctx(_SwitchHarness(), committed, model_picker=picker), "")
    assert calls == [1]
    assert committed == []


def test_model_with_id_skips_picker() -> None:
    # An explicit id switches directly even when a picker is wired (the picker is
    # the no-arg affordance only).
    harness = _SwitchHarness()
    committed: list[object] = []
    calls: list[int] = []

    async def picker() -> None:
        calls.append(1)

    _run("model", _ctx(harness, committed, model_picker=picker), "gpt-4o")
    assert calls == []
    assert len(harness.set_calls) == 1


def test_model_with_id_calls_set_model() -> None:
    harness = _SwitchHarness()
    committed: list[object] = []
    _run("model", _ctx(harness, committed), "gpt-4o")
    assert len(harness.set_calls) == 1
    assert getattr(harness.set_calls[0], "id", None) == "gpt-4o"
    assert any("gpt-4o" in _render(c) for c in committed)


def test_model_switch_refreshes_footer() -> None:
    # The footer ✱ segment is a cached string — /model must trigger a refresh
    # so the new model shows live (regression: it didn't, qa PARTIAL).
    harness = _SwitchHarness()
    committed: list[object] = []
    refreshed: list[int] = []
    _run("model", _ctx(harness, committed, refresh_footer=lambda: refreshed.append(1)), "gpt-4o")
    assert refreshed == [1]


def test_model_with_id_persists_default(monkeypatch: Any) -> None:
    # pi parity (setModel → setDefaultModelAndProvider): an explicit /model <id>
    # persists default_model + default_provider so the switch survives restart /
    # /new — previously only /settings → Default model persisted.
    import aelix_coding_agent.cli.runtime_bootstrap as rb
    import aelix_coding_agent.core.runnable_models as rm

    resolved = _FakeModel("gpt-4o")
    resolved.provider = "openai"  # type: ignore[attr-defined]
    # ``*_rest``: the UNDECIDED fallback also hands over the session's registry
    # (#344, S5) — a stub signature, not part of what this test asserts. It asks
    # ``resolve_route`` since ADR-0250 (#362), for the route's refusal text.
    monkeypatch.setattr(
        rb, "resolve_route", lambda _a, _p, *_rest, **_kw: rb.ResolvedRoute(resolved, "exact")
    )
    monkeypatch.setattr(rm, "is_runnable", lambda _m: True)

    class _PersistSM:
        def __init__(self) -> None:
            self.persisted: list[tuple[str, str]] = []
            self.flushes = 0

        def set_default_model_and_provider(self, provider: str, model_id: str) -> None:
            self.persisted.append((provider, model_id))

        async def flush(self) -> None:
            self.flushes += 1

    sm = _PersistSM()
    harness = _SwitchHarness()
    committed: list[object] = []
    ctx = CommandContext(
        chrome=_FakeChrome(),  # type: ignore[arg-type]
        harness=harness,  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
        settings_manager=sm,  # type: ignore[arg-type]
    )
    _run("model", ctx, "gpt-4o")
    assert sm.persisted == [("openai", "gpt-4o")]  # provider-qualified identity
    assert sm.flushes == 1
    assert any("model → gpt-4o" in _render(c) for c in committed)


def test_model_empty_provider_does_not_persist(monkeypatch: Any) -> None:
    # A bare, providerless model (no adapter resolvable) is a soft-fail we must
    # NOT pin as the default — persisting it would make turns fail on next launch.
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_DEFAULT_MODEL", raising=False)

    class _PersistSM:
        def __init__(self) -> None:
            self.persisted: list[tuple[str, str]] = []

        def set_default_model_and_provider(self, provider: str, model_id: str) -> None:
            self.persisted.append((provider, model_id))

        async def flush(self) -> None:
            pass

    sm = _PersistSM()
    committed: list[object] = []
    ctx = CommandContext(
        chrome=_FakeChrome(),  # type: ignore[arg-type]
        harness=_SwitchHarness(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
        settings_manager=sm,  # type: ignore[arg-type]
    )
    _run("model", ctx, "gpt-4o")
    assert sm.persisted == []  # providerless → never pinned
    assert any("no provider resolved" in _render(c) for c in committed)


def test_model_empty_provider_warns(monkeypatch: Any) -> None:
    # No OpenRouter env → resolve_model yields a bare empty-provider model; the
    # switch "succeeds" but turns would fail, so caution (not green success).
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_DEFAULT_MODEL", raising=False)
    harness = _SwitchHarness()
    committed: list[object] = []
    _run("model", _ctx(harness, committed), "gpt-4o")
    assert any("no provider resolved" in _render(c) for c in committed)


def test_model_show_degrades_with_no_model() -> None:
    committed: list[object] = []
    _run("model", _ctx(_SwitchHarness(current=None), committed), "")
    assert any("No model set" in _render(c) for c in committed)


def test_compact_calls_compact_and_reports() -> None:
    harness = _CompactHarness()
    committed: list[object] = []
    _run("compact", _ctx(harness, committed), "focus on tests")
    assert harness.compact_args == ["focus on tests"]
    rendered = "".join(_render(c) for c in committed)
    assert "999" in rendered
    assert "did the thing" in rendered


def test_compact_no_arg_passes_none() -> None:
    harness = _CompactHarness()
    committed: list[object] = []
    _run("compact", _ctx(harness, committed), "")
    assert harness.compact_args == [None]


class _NothingToCompactHarness:
    """Harness whose ``compact`` raises the real "Nothing to compact" signal.

    Mirrors the production contract: ``AgentHarness.compact`` RAISES
    ``AgentHarnessError("invalid_state", "Nothing to compact")`` (it never
    returns ``None``) — see ``core.py``.
    """

    async def compact(self, instructions: str | None = None) -> object:
        from aelix_agent_core.harness.core import AgentHarnessError

        raise AgentHarnessError("invalid_state", "Nothing to compact")


class _CompactFailureHarness:
    """Harness whose ``compact`` raises a GENUINE failure (must stay red)."""

    async def compact(self, instructions: str | None = None) -> object:
        from aelix_agent_core.harness.core import AgentHarnessError

        raise AgentHarnessError("session", "session backend exploded")


def test_compact_nothing_to_compact_is_neutral_not_error() -> None:
    """#10: the "Nothing to compact" raise renders neutral yellow, not red."""
    committed: list[object] = []
    _run("compact", _ctx(_NothingToCompactHarness(), committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "Nothing to compact" in rendered
    # The bug was rendering this as a bold-red "✖ compact failed" error.
    assert "compact failed" not in rendered
    assert "✖" not in rendered


def test_compact_genuine_failure_still_red() -> None:
    """#10: a real compaction failure must still surface as a red error."""
    committed: list[object] = []
    _run("compact", _ctx(_CompactFailureHarness(), committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "compact failed" in rendered
    assert "session backend exploded" in rendered


def test_cost_renders_stats() -> None:
    harness = _StatsHarness()
    committed: list[object] = []
    _run("cost", _ctx(harness, committed), "")
    assert harness.called == 1
    rendered = "".join(_render(c) for c in committed)
    assert "15" in rendered  # total tokens
    assert "0.1234" in rendered  # cost
    assert "4" in rendered  # total messages


def test_clear_calls_chrome_clear() -> None:
    class _ClearChrome:
        def __init__(self) -> None:
            self.cleared = 0

        def clear(self) -> None:
            self.cleared += 1

    chrome = _ClearChrome()
    committed: list[object] = []
    _run("clear", _ctx(_SwitchHarness(), committed, chrome=chrome), "")
    assert chrome.cleared == 1


def test_a_failed_clear_does_not_mark_the_screen_empty() -> None:
    """#951 verify r2 F3 (cm2): a ``/clear`` whose chrome raised leaves the
    transcript as it was on screen, so ``/history`` does not paint it again."""

    class _FailingChrome:
        def clear(self) -> None:
            raise OSError("terminal gone")

    cleared: list[bool] = []

    async def transcript_cleared() -> None:
        cleared.append(True)

    committed: list[object] = []
    ctx = _ctx(_SwitchHarness(), committed, chrome=_FailingChrome())
    ctx.transcript_cleared = transcript_cleared
    _run("clear", ctx, "")
    assert any("clear failed: terminal gone" in _render(c) for c in committed)
    assert cleared == []


def test_clear_degrades_when_unavailable() -> None:
    committed: list[object] = []
    _run("clear", _ctx(_SwitchHarness(), committed, chrome=_FakeChrome()), "")
    assert any("unavailable" in _render(c) for c in committed)


def test_tools_lists_tools() -> None:
    harness = _ToolsHarness()
    committed: list[object] = []
    _run("tools", _ctx(harness, committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "read_file" in rendered
    assert "bash" in rendered


def test_tools_degrades_when_empty() -> None:
    class _EmptyTools:
        def _action_get_all_tools(self) -> list[object]:
            return []

    committed: list[object] = []
    _run("tools", _ctx(_EmptyTools(), committed), "")
    assert any("No tools" in _render(c) for c in committed)


# === registered vs ACTIVE (display truth) ===================================
#
# ``--no-tools`` leaves every tool REGISTERED (``_state.tools``) but sets the
# active filter to ``[]``, and the turn sends only the active set to the model
# (``harness/core.py:5979-5985``). Reporting the registered list therefore claimed
# tools the model provably did not have. Both readouts report the ACTIVE set.


class _GatedToolsHarness:
    """Everything registered, nothing active — the ``--no-tools`` shape."""

    def _action_get_all_tools(self) -> list[object]:
        return [_ToolView("read_file", "Read a file"), _ToolView("bash", "Run bash")]

    def _action_get_active_tools(self) -> list[str]:
        return []


class _PartiallyGatedToolsHarness:
    """``--tools read_file`` — a subset of the registered tools is active."""

    def _action_get_all_tools(self) -> list[object]:
        return [_ToolView("read_file", "Read a file"), _ToolView("bash", "Run bash")]

    def _action_get_active_tools(self) -> list[str]:
        return ["read_file"]


def test_tools_reports_none_when_all_gated_off() -> None:
    committed: list[object] = []
    _run("tools", _ctx(_GatedToolsHarness(), committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "No tools" in rendered
    # The gated-off names must not be advertised as available.
    assert "read_file" not in rendered
    assert "bash" not in rendered


def test_tools_lists_only_the_active_subset() -> None:
    committed: list[object] = []
    _run("tools", _ctx(_PartiallyGatedToolsHarness(), committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "read_file" in rendered
    assert "bash" not in rendered


class _GatedBannerHarness(_BannerHarness):
    """A banner harness whose registered tools are all gated off."""

    def _action_get_active_tools(self) -> list[str]:
        return []


def test_banner_reports_none_when_all_tools_gated_off() -> None:
    from aelix_coding_agent.tui.shell import _build_banner

    out = _render(_build_banner(_GatedBannerHarness(), "/home/me/project"))  # type: ignore[arg-type]
    assert "[Tools]" in out
    assert "5 active" not in out
    # No tool name may appear in the preview when none are active.
    for name in ("bash", "read", "write", "edit", "grep"):
        assert name not in out


class _SkillView:
    def __init__(
        self,
        name: str,
        description: str,
        disable_model_invocation: bool = False,
    ) -> None:
        self.name = name
        self.description = description
        self.disable_model_invocation = disable_model_invocation


class _SkillsHarness:
    def __init__(self, skills: list[object]) -> None:
        self.skills = skills


def test_skills_lists_loaded_skills() -> None:
    harness = _SkillsHarness(
        [
            _SkillView("py-helper", "Python utilities"),
            _SkillView("internal", "Hidden one", disable_model_invocation=True),
        ]
    )
    committed: list[object] = []
    _run("skills", _ctx(harness, committed), "")
    rendered = "".join(_render(c) for c in committed)
    assert "py-helper" in rendered
    assert "Python utilities" in rendered
    # disable-model-invocation skills are still listed, but flagged.
    assert "model-invocation disabled" in rendered


def test_skills_degrades_when_empty() -> None:
    committed: list[object] = []
    _run("skills", _ctx(_SkillsHarness([]), committed), "")
    assert any("No skills loaded" in _render(c) for c in committed)


def test_skills_degrades_when_harness_lacks_skills() -> None:
    class _NoSkills:
        pass

    committed: list[object] = []
    _run("skills", _ctx(_NoSkills(), committed), "")
    assert any("No skills loaded" in _render(c) for c in committed)


def test_mode_no_arg_shows_mode() -> None:
    committed: list[object] = []
    _run("mode", _ctx(_ModeHarness(), committed), "")
    assert any("one-at-a-time" in _render(c) for c in committed)


def test_mode_with_name_sets_and_reflects_footer() -> None:
    harness = _ModeHarness()
    committed: list[object] = []
    reflected: list[str] = []
    _run("mode", _ctx(harness, committed, set_mode=reflected.append), "all")
    assert harness.mode_calls == ["all"]
    assert reflected == ["all"]  # footer reflection wired


def test_mode_invalid_degrades_not_crashes() -> None:
    harness = _ModeHarness()
    committed: list[object] = []
    _run("mode", _ctx(harness, committed), "bogus")
    assert harness.mode_calls == []  # set_steering_mode raised, contained
    assert any("failed" in _render(c) for c in committed)


def test_handlers_degrade_on_bare_fake_harness() -> None:
    # The Sprint A FakeHarness exposes only current_model — every other handler
    # must degrade with a committed message, never raise.
    for name in ("model", "compact", "cost", "tools", "mode"):
        committed: list[object] = []
        ctx = _ctx(_FakeHarness(), committed)
        if name == "model":
            _run(name, ctx, "gpt-4o")  # switch path needs set_model → degrade
        else:
            _run(name, ctx, "")
        assert committed, f"/{name} committed nothing on a bare harness"


def test_help_lists_new_commands() -> None:
    out = _render(build_help_renderable(BUILTIN_COMMANDS))
    for name in ("model", "clear", "compact", "cost", "tool", "mode"):
        assert f"/{name}" in out


# === Sprint 6h₁₄a (ADR-0121) — /expand handler =============================


def test_expand_shows_full_stored_body() -> None:
    committed: list[object] = []
    store = {3: "FULL BODY LINE\n" * 5}
    _run("expand", _ctx(_FakeHarness(), committed, expand_lookup=store.get), "3")
    assert any("FULL BODY LINE" in _render(c) for c in committed)


def test_expand_unknown_id_degrades() -> None:
    committed: list[object] = []
    _run("expand", _ctx(_FakeHarness(), committed, expand_lookup=lambda _n: None), "9")
    assert any("No expandable result #9" in _render(c) for c in committed)


def test_expand_non_numeric_arg_shows_usage() -> None:
    committed: list[object] = []
    _run("expand", _ctx(_FakeHarness(), committed, expand_lookup=lambda _n: "x"), "abc")
    assert any("Usage: /expand" in _render(c) for c in committed)


def test_expand_no_arg_shows_usage() -> None:
    committed: list[object] = []
    _run("expand", _ctx(_FakeHarness(), committed, expand_lookup=lambda _n: "x"), "")
    assert any("Usage: /expand" in _render(c) for c in committed)


def test_expand_unavailable_degrades_when_no_lookup() -> None:
    committed: list[object] = []
    _run("expand", _ctx(_FakeHarness(), committed, expand_lookup=None), "1")
    assert any("Expand is unavailable" in _render(c) for c in committed)


# === Sprint 6h₁₄b (ADR-0122) — /resume handler ============================


def test_resume_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)  # resume_session defaults to None
    _run("resume", ctx, "")
    assert any("Resume is unavailable" in _render(c) for c in committed)


def test_resume_invokes_wired_callback() -> None:
    committed: list[object] = []
    calls: list[int] = []

    async def _resume() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), committed)
    ctx.resume_session = _resume
    _run("resume", ctx, "")
    assert calls == [1]


def test_resume_callback_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("disk gone")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.resume_session = _boom
    _run("resume", ctx, "")
    assert any("resume failed" in _render(c) for c in committed)


# === Sprint 6h₁₅ (ADR-0123) — /new + /hotkeys handlers ====================


def test_new_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _new() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), [])
    ctx.new_session = _new
    _run("new", ctx, "")
    assert calls == [1]


def test_new_unavailable_degrades() -> None:
    committed: list[object] = []
    _run("new", _ctx(_FakeHarness(), committed), "")  # new_session defaults None
    assert any("New session is unavailable" in _render(c) for c in committed)


def test_new_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("storage full")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.new_session = _boom
    _run("new", ctx, "")
    assert any("new session failed" in _render(c) for c in committed)


def test_hotkeys_lists_shortcuts() -> None:
    committed: list[object] = []
    _run("hotkeys", _ctx(_FakeHarness(), committed), "")
    out = "".join(_render(c) for c in committed)
    assert "Enter" in out and "Ctrl+T" in out and "Alt+↑" in out and "Ctrl+V" in out


# === Sprint 6h₁₆ (ADR-0124) — /copy + /session + /name ====================


class _CopyChrome:
    def __init__(self) -> None:
        self.copied: str | None = None

    def copy_to_clipboard(self, text: str) -> bool:
        self.copied = text
        return True


class _MsgHarness:
    current_model = None

    def __init__(self, messages: list[object]) -> None:
        self.messages = messages


def test_copy_copies_last_assistant_message() -> None:
    from aelix_ai.messages import AssistantMessage, TextContent, UserMessage

    msgs = [
        UserMessage(content=[TextContent(text="question")]),
        AssistantMessage(content=[TextContent(text="the answer")]),
    ]
    chrome = _CopyChrome()
    committed: list[object] = []
    _run("copy", _ctx(_MsgHarness(msgs), committed, chrome=chrome), "")
    assert chrome.copied == "the answer"
    assert any("Copied" in _render(c) for c in committed)


def test_copy_nothing_to_copy_degrades() -> None:
    committed: list[object] = []
    _run("copy", _ctx(_MsgHarness([]), committed, chrome=_CopyChrome()), "")
    assert any("Nothing to copy" in _render(c) for c in committed)


class _FakeMeta2:
    id = "sess123"
    cwd = "/work"


class _FakeSession2:
    session_file = "/work/.sessions/sess123.jsonl"

    def __init__(self, name: str | None = None) -> None:
        self._name = name
        self.set_name: str | None = None

    async def get_metadata(self) -> object:
        return _FakeMeta2()

    async def get_session_name(self) -> str | None:
        return self._name

    async def append_session_name(self, name: str) -> str:
        self.set_name = name
        self._name = name
        return name


class _SessionHarness:
    current_model = None

    def __init__(self, name: str | None = None) -> None:
        self.session = _FakeSession2(name)

    async def get_session_stats(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(total_messages=3, cost=0.05, tokens=SimpleNamespace(total=42))


def test_session_shows_info_and_stats() -> None:
    committed: list[object] = []
    _run("session", _ctx(_SessionHarness(name="my session"), committed), "")
    out = "".join(_render(c) for c in committed)
    assert "sess123" in out and "my session" in out and "messages" in out


def test_name_shows_current() -> None:
    committed: list[object] = []
    _run("name", _ctx(_SessionHarness(name="current name"), committed), "")
    assert any("current name" in _render(c) for c in committed)


def test_name_sets_via_append() -> None:
    harness = _SessionHarness()
    committed: list[object] = []
    _run("name", _ctx(harness, committed), "new title")
    assert harness.session.set_name == "new title"
    assert any("session name → new title" in _render(c) for c in committed)


async def test_unnamed_session_exposes_first_prompt_as_a_preview() -> None:
    from aelix_agent_core.session import MemorySessionStorage, Session
    from aelix_ai.messages import TextContent, UserMessage

    session = Session(MemorySessionStorage())
    await session.append_message(UserMessage(content=[TextContent(text="First\nquestion")]))
    await session.append_message(UserMessage(content=[TextContent(text="Later question")]))
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)
    ctx.harness.session = session

    for word in ("name", "session"):
        command = match_command(f"/{word}", BUILTIN_COMMANDS)
        assert command is not None and command.handler is not None
        await command.handler(ctx, "")
        rendered = _render(committed.pop())
        assert "First question" in rendered and "first prompt preview" in rendered
        assert "Later question" not in rendered

    assert await session.get_session_name() is None


@pytest.mark.parametrize("word", ["name", "session"])
@pytest.mark.parametrize(
    "invisible",
    [("\u200b",), ("\u200d",), ("\u0301\u0327",), ("\u200b \u200b",), ("\u200b", "\u200b")],
    ids=["zwsp", "zwj", "marks", "zwsp-space-zwsp", "two-zwsp-blocks"],
)
@pytest.mark.parametrize("next_prompt", [None, "x"], ids=["unset", "visible"])
async def test_unnamed_session_preview_skips_zero_width_messages(
    word: str, invisible: tuple[str, ...], next_prompt: str | None
) -> None:
    from aelix_agent_core.session import MemorySessionStorage, Session
    from aelix_ai.messages import TextContent, UserMessage

    session = Session(MemorySessionStorage())
    await session.append_message(
        UserMessage(content=[TextContent(text=part) for part in invisible])
    )
    if next_prompt is not None:
        await session.append_message(UserMessage(content=[TextContent(text=next_prompt)]))

    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)
    ctx.harness.session = session
    command = match_command(f"/{word}", BUILTIN_COMMANDS)
    assert command is not None and command.handler is not None
    await command.handler(ctx, "")

    rendered = _render(committed[0])
    expected = next_prompt if next_prompt is not None else "(unset)"
    rows = [line.rstrip(" │") for line in rendered.splitlines()]
    assert any(row.endswith(f" {expected}") for row in rows), rendered
    assert ("first prompt preview" in rendered) == (next_prompt is not None)


@pytest.mark.parametrize("leading_entry", ["none", "control", "large-extension"])
async def test_unnamed_session_preview_follows_the_resumed_branch(
    tmp_path, leading_entry: str
) -> None:
    from aelix_agent_core.session import JsonlSessionCreateOptions, JsonlSessionRepo
    from aelix_ai.messages import TextContent, UserMessage

    repo = JsonlSessionRepo(sessions_root=str(tmp_path / "sessions"))
    session = await repo.create(JsonlSessionCreateOptions(cwd=str(tmp_path)))
    branch_point = await session.append_model_change("local", "test")
    await session.append_message(UserMessage(content=[TextContent(text="Sibling question")]))
    await session.move_to(branch_point)
    if leading_entry == "control":
        await session.append_message(UserMessage(content=[TextContent(text="\x07")]))
    if leading_entry == "large-extension":
        await session.append_custom_entry("notes", "x" * 70_000)
    await session.append_message(UserMessage(content=[TextContent(text="Active question")]))
    resumed = await repo.open(await session.get_metadata())

    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)
    ctx.harness.session = resumed
    for word in ("name", "session"):
        command = match_command(f"/{word}", BUILTIN_COMMANDS)
        assert command is not None and command.handler is not None
        await command.handler(ctx, "")
        rendered = _render(committed.pop())
        assert "Sibling question" not in rendered
        assert "first prompt preview" in rendered and "Active question" in rendered
        assert "\x07" not in rendered


def test_session_exposes_name_lookup_error_alongside_stats() -> None:
    class BrokenNameSession(_FakeSession2):
        async def get_session_name(self) -> str | None:
            raise RuntimeError("name store unavailable")

    harness = _SessionHarness()
    harness.session = BrokenNameSession()
    committed: list[object] = []
    _run("session", _ctx(harness, committed), "")
    out = _render(committed[0])
    assert "name lookup failed" in out and "name store unavailable" in out
    assert "sess123" in out and "messages" in out


def test_session_shows_the_live_main_agent_profile() -> None:
    committed: list[object] = []
    ctx = _ctx(_SessionHarness(name="my session"), committed)
    active = "reviewer"
    ctx.active_agent_profile = lambda: active
    _run("session", ctx, "")
    assert "agent profile" in _render(committed[-1])
    assert "reviewer" in _render(committed[-1])

    active = ""
    _run("session", ctx, "")
    assert "agent profile" not in _render(committed[-1])


# === Sprint 6h₁₇ (ADR-0125) — /settings handler ===========================


def test_settings_unavailable_degrades() -> None:
    committed: list[object] = []
    _run("settings", _ctx(_FakeHarness(), committed), "")  # settings_action None
    assert any("Settings are unavailable" in _render(c) for c in committed)


def test_settings_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _action() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), [])
    ctx.settings_action = _action
    _run("settings", ctx, "")
    assert calls == [1]


def test_settings_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("settings store broke")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.settings_action = _boom
    _run("settings", ctx, "")
    assert any("settings failed" in _render(c) for c in committed)


# === Sprint 6h₂₁ (ADR-0129) — /import + /fork + /clone + /tree =============


def test_import_no_path_shows_usage() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)
    # Even with a wired callback, a missing path arg short-circuits before
    # dispatch — the handler emits a usage hint.
    calls: list[str] = []

    async def _imp(path: str) -> None:
        calls.append(path)

    ctx.import_session = _imp
    _run("import", ctx, "")
    assert calls == []
    assert any("Usage: /import" in _render(c) for c in committed)


def test_import_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)  # import_session defaults to None
    _run("import", ctx, "/tmp/whatever.jsonl")
    assert any("Import is unavailable" in _render(c) for c in committed)


def test_import_invokes_wired_callback_with_path() -> None:
    paths: list[str] = []

    async def _imp(path: str) -> None:
        paths.append(path)

    ctx = _ctx(_FakeHarness(), [])
    ctx.import_session = _imp
    _run("import", ctx, "/tmp/abc.jsonl")
    assert paths == ["/tmp/abc.jsonl"]


def test_import_strips_arg_whitespace() -> None:
    # ``parsed.text[len("/" + slash_word):]`` is then .strip()'d before
    # reaching the handler (see shell.py), but the handler also defends
    # against whitespace-only "args" by treating them as no-arg.
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)
    ctx.import_session = lambda path: (_ for _ in ()).throw(  # never called
        AssertionError("should not dispatch on whitespace-only path"),
    )
    _run("import", ctx, "   ")
    assert any("Usage: /import" in _render(c) for c in committed)


def test_import_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom(_path: str) -> None:
        raise RuntimeError("not a session")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.import_session = _boom
    _run("import", ctx, "/tmp/bad.jsonl")
    assert any("import failed" in _render(c) for c in committed)


def test_fork_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)  # fork_session defaults to None
    _run("fork", ctx, "")
    assert any("Fork is unavailable" in _render(c) for c in committed)


def test_fork_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _fork() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), [])
    ctx.fork_session = _fork
    _run("fork", ctx, "")
    assert calls == [1]


def test_fork_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("invalid entry")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.fork_session = _boom
    _run("fork", ctx, "")
    assert any("fork failed" in _render(c) for c in committed)


def test_clone_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)  # clone_session defaults to None
    _run("clone", ctx, "")
    assert any("Clone is unavailable" in _render(c) for c in committed)


def test_clone_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _clone() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), [])
    ctx.clone_session = _clone
    _run("clone", ctx, "")
    assert calls == [1]


def test_clone_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("disk full")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.clone_session = _boom
    _run("clone", ctx, "")
    assert any("clone failed" in _render(c) for c in committed)


def test_tree_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    ctx = _ctx(_FakeHarness(), committed)  # tree_action defaults to None
    _run("tree", ctx, "")
    assert any("Tree is unavailable" in _render(c) for c in committed)


def test_tree_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _tree() -> None:
        calls.append(1)

    ctx = _ctx(_FakeHarness(), [])
    ctx.tree_action = _tree
    _run("tree", ctx, "")
    assert calls == [1]


def test_tree_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("repo unavailable")

    ctx = _ctx(_FakeHarness(), committed)
    ctx.tree_action = _boom
    _run("tree", ctx, "")
    assert any("tree failed" in _render(c) for c in committed)


def test_new_commands_listed_in_help_table() -> None:
    committed: list[object] = []
    _run("help", _ctx(_FakeHarness(), committed), "")
    out = "".join(_render(c) for c in committed)
    assert "/import" in out
    assert "/fork" in out
    assert "/clone" in out
    assert "/tree" in out


# === Sprint 6h₂₇ (ADR-0155) — /thinking picker routing ====================


class _ThinkingHarness:
    """A harness exposing the typed-set path (set_thinking_level + _state)."""

    def __init__(self) -> None:
        from types import SimpleNamespace

        self._state = SimpleNamespace(thinking_level=None)
        self.set_calls: list[str] = []

    async def set_thinking_level(self, level: str) -> None:
        self.set_calls.append(level)
        self._state.thinking_level = level


def test_thinking_no_arg_opens_picker() -> None:
    calls: list[int] = []

    async def picker() -> None:
        calls.append(1)

    committed: list[object] = []
    _run("thinking", _ctx(_FakeHarness(), committed, thinking_picker=picker), "")
    assert calls == [1]
    # The picker owns its own output → the handler commits nothing on this path.
    assert committed == []


def test_thinking_no_arg_headless_falls_back() -> None:
    committed: list[object] = []
    # thinking_picker defaults to None → the status-print path still runs.
    _run("thinking", _ctx(_ThinkingHarness(), committed), "")
    assert any("thinking" in _render(c) for c in committed)


def test_thinking_with_arg_still_sets() -> None:
    harness = _ThinkingHarness()
    committed: list[object] = []
    # An explicit level skips the picker even when one is wired (no regression).
    _run(
        "thinking",
        _ctx(harness, committed, thinking_picker=_unreachable_picker),
        "high",
    )
    assert harness.set_calls == ["high"]
    assert any("thinking → high" in _render(c) for c in committed)


def test_thinking_picker_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("picker blew up")

    _run("thinking", _ctx(_FakeHarness(), committed, thinking_picker=_boom), "")
    assert any("thinking picker failed" in _render(c) for c in committed)


async def _unreachable_picker() -> None:
    raise AssertionError("picker must not be opened on the arg path")


class _TieredThinkingHarness(_ThinkingHarness):
    """gpt-5.1's shape: no ``xhigh`` key, so the adapters clamp xhigh to high."""

    def __init__(self, thinking_level_map: dict | None = None) -> None:
        from types import SimpleNamespace

        super().__init__()
        self.current_model = SimpleNamespace(
            id="gpt-5.1",
            reasoning=True,
            thinking_level_map=thinking_level_map if thinking_level_map is not None else {},
        )


def test_thinking_typed_level_echo_names_the_tier() -> None:
    # C12b (#251) — ``/thinking xhigh`` neither validates nor clamps, so without
    # the shared helper the green echo said "xhigh" in the same instant the footer
    # said "xhigh (high)". One action, two surfaces, two tiers.
    harness = _TieredThinkingHarness({"off": "none"})
    committed: list[object] = []
    _run("thinking", _ctx(harness, committed), "xhigh")
    assert harness.set_calls == ["xhigh"]  # the LEVEL still reaches the setter
    assert [_render(c).strip() for c in committed] == ["thinking → xhigh (high)"]


def test_thinking_typed_level_echo_is_bare_when_the_names_agree() -> None:
    # The other half: the suffix is not decoration.
    harness = _TieredThinkingHarness({"off": "none"})
    committed: list[object] = []
    _run("thinking", _ctx(harness, committed), "high")
    assert [_render(c).strip() for c in committed] == ["thinking → high"]


def test_thinking_status_print_names_the_tier() -> None:
    # The no-picker fallback (headless / RPC / FakeHarness) reads the SAME state
    # the footer does, so it says the same thing.
    harness = _TieredThinkingHarness({"xhigh": "max"})
    harness._state.thinking_level = "xhigh"
    committed: list[object] = []
    _run("thinking", _ctx(harness, committed), "")
    assert [_render(c).strip() for c in committed] == ["thinking: xhigh (max)"]


# === Sprint 6h₂₇ (ADR-0155) — /hooks viewer ===============================


class _HookBus:
    def __init__(self, handlers: dict[str, list[object]]) -> None:
        self._handlers = handlers


class _HooksHarness:
    def __init__(self, handlers: dict[str, list[object]]) -> None:
        self.hooks = _HookBus(handlers)


def test_hooks_lists_registered_events() -> None:
    committed: list[object] = []
    harness = _HooksHarness(
        {"tool_call": [lambda: None, lambda: None], "context": [lambda: None]}
    )
    _run("hooks", _ctx(harness, committed), "")
    out = "".join(_render(c) for c in committed)
    assert "tool_call" in out and "2" in out
    assert "context" in out and "1" in out


def test_hooks_skips_empty_event_buckets() -> None:
    committed: list[object] = []
    harness = _HooksHarness({"tool_call": [lambda: None], "abort": []})
    _run("hooks", _ctx(harness, committed), "")
    out = "".join(_render(c) for c in committed)
    assert "tool_call" in out
    assert "abort" not in out  # zero-handler buckets are not rendered


def test_hooks_no_handlers_degrades() -> None:
    committed: list[object] = []
    _run("hooks", _ctx(_HooksHarness({}), committed), "")
    assert any("No hook handlers registered" in _render(c) for c in committed)


def test_hooks_unavailable_on_bare_fake_harness() -> None:
    committed: list[object] = []
    _run("hooks", _ctx(_FakeHarness(), committed), "")  # no hooks attr
    assert any("Hooks are unavailable" in _render(c) for c in committed)


# === Sprint 6h₂₇ (ADR-0155) — /mcp viewer routing =========================


def test_mcp_unavailable_degrades_when_no_callback() -> None:
    committed: list[object] = []
    _run("mcp", _ctx(_FakeHarness(), committed), "")  # mcp_status defaults None
    assert any("MCP is unavailable" in _render(c) for c in committed)


def test_mcp_invokes_wired_callback() -> None:
    calls: list[int] = []

    async def _status() -> None:
        calls.append(1)

    _run("mcp", _ctx(_FakeHarness(), [], mcp_status=_status), "")
    assert calls == [1]


def test_mcp_failure_surfaces_not_crashes() -> None:
    committed: list[object] = []

    async def _boom() -> None:
        raise RuntimeError("mcp blew up")

    _run("mcp", _ctx(_FakeHarness(), committed, mcp_status=_boom), "")
    assert any("mcp failed" in _render(c) for c in committed)


# === Sprint 6h₂₇ (ADR-0155) — /context panel ==============================


class _Usage:
    def __init__(
        self, tokens: int | None, context_window: int, percent: float | None
    ) -> None:
        self.tokens = tokens
        self.context_window = context_window
        self.percent = percent


class _ContextHarness:
    def __init__(self, usage: object) -> None:
        self._usage = usage

    async def get_session_stats(self) -> object:
        from types import SimpleNamespace

        return SimpleNamespace(context_usage=self._usage)


def test_context_shows_bar_and_thresholds() -> None:
    committed: list[object] = []
    harness = _ContextHarness(_Usage(tokens=84000, context_window=200000, percent=42.0))
    _run("context", _ctx(harness, committed), "")
    out = "".join(_render(c) for c in committed)
    assert "42%" in out
    assert "compacts at" in out
    assert "200K" in out  # format_token_count of the window


def test_context_degrades_when_usage_none() -> None:
    committed: list[object] = []
    _run("context", _ctx(_ContextHarness(None), committed), "")
    assert any("unavailable" in _render(c) for c in committed)


def test_context_handles_tokens_none_sentinel() -> None:
    committed: list[object] = []
    harness = _ContextHarness(
        _Usage(tokens=None, context_window=200000, percent=None)
    )
    _run("context", _ctx(harness, committed), "")
    out = "".join(_render(c) for c in committed)
    assert "n/a" in out
    assert "compacts at" in out  # threshold still shown


def test_context_no_get_session_stats() -> None:
    committed: list[object] = []
    _run("context", _ctx(_FakeHarness(), committed), "")  # no get_session_stats
    assert any("Context usage is unavailable" in _render(c) for c in committed)


def test_context_bar_pure() -> None:
    from aelix_coding_agent.tui.commands import _context_bar

    bar = _context_bar(used=50, window=100, threshold=80, width=10)
    # 3 colored segments always sum to the requested width (buffer absorbs round).
    assert len(bar.plain) == 10
    # used = 50/100 of 10 = 5 cells.
    assert bar.plain.count("█") == 10


def test_context_bar_zero_window_is_empty() -> None:
    from aelix_coding_agent.tui.commands import _context_bar

    assert _context_bar(used=0, window=0, threshold=0).plain == ""


# === Sprint 6h₂₇ (ADR-0155) — help + bare-harness degradation =============


def test_help_lists_wp7_commands() -> None:
    out = _render(build_help_renderable(BUILTIN_COMMANDS))
    for name in ("hooks", "mcp", "context"):
        assert f"/{name}" in out


def test_wp7_handlers_degrade_on_bare_fake_harness() -> None:
    # /hooks + /mcp + /context must degrade with a committed message (never raise)
    # on a bare harness that exposes only current_model.
    for name in ("hooks", "mcp", "context"):
        committed: list[object] = []
        _run(name, _ctx(_FakeHarness(), committed), "")
        assert committed, f"/{name} committed nothing on a bare harness"


# === ImplConsumers (ADR-0161) — /scoped-models command wiring ==============


async def test_scoped_models_degrades_when_action_none() -> None:
    committed: list[object] = []
    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=object(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd=".",
        commands=list(BUILTIN_COMMANDS),
        scoped_models_action=None,
    )
    cmd = match_command("/scoped-models", ctx.commands)
    assert cmd is not None and cmd.handler is not None
    await cmd.handler(ctx, "")
    assert committed and "unavailable" in _render(committed[0]).lower()


async def test_scoped_models_invokes_action_when_wired() -> None:
    calls = {"n": 0}

    async def _action() -> None:
        calls["n"] += 1

    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=object(),  # type: ignore[arg-type]
        commit=lambda r: None,
        cwd=".",
        commands=list(BUILTIN_COMMANDS),
        scoped_models_action=_action,
    )
    cmd = match_command("/scoped-models", ctx.commands)
    assert cmd is not None and cmd.handler is not None
    await cmd.handler(ctx, "")
    assert calls["n"] == 1


async def test_scoped_models_handler_surfaces_action_failure() -> None:
    committed: list[object] = []

    async def _action() -> None:
        raise RuntimeError("boom")

    ctx = CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=object(),  # type: ignore[arg-type]
        commit=committed.append,
        cwd=".",
        commands=list(BUILTIN_COMMANDS),
        scoped_models_action=_action,
    )
    cmd = match_command("/scoped-models", ctx.commands)
    assert cmd is not None and cmd.handler is not None
    await cmd.handler(ctx, "")
    assert any("scoped-models failed" in _render(c) for c in committed)


# === WP-8 — /login /logout /stats /extension handlers =======================


class _FakeStatsHarnessWithSources:
    """A harness exposing the Feature-4 /context sources + get_session_stats."""

    current_model = None

    def __init__(self, *, window: int = 200000, tokens: int | None = 5000) -> None:
        self._window = window
        self._tokens = tokens

    async def get_session_stats(self) -> Any:
        class _Usage:
            pass

        u = _Usage()
        u.context_window = self._window  # type: ignore[attr-defined]
        u.tokens = self._tokens  # type: ignore[attr-defined]
        u.percent = None  # type: ignore[attr-defined]

        class _Stats:
            pass

        s = _Stats()
        s.context_usage = u  # type: ignore[attr-defined]
        return s

    def _action_get_system_prompt(self) -> str:
        return "You are Aelix. " * 100

    def _action_get_all_tools(self) -> list[Any]:
        class _T:
            def __init__(self, n: str) -> None:
                self.name = n
                self.description = "does a thing " * 8

        return [_T("bash"), _T("read"), _T("write")]

    messages = [
        {"role": "user", "content": "hello world " * 40},
        {"role": "assistant", "content": [{"type": "text", "text": "hi there " * 40}]},
    ]


def _ctx_with(**kwargs: Any) -> CommandContext:
    return CommandContext(
        chrome=object(),  # type: ignore[arg-type]
        harness=kwargs.pop("harness", _FakeHarness()),  # type: ignore[arg-type]
        commit=kwargs.pop("commit", lambda r: None),
        cwd=kwargs.pop("cwd", "."),
        commands=list(BUILTIN_COMMANDS),
        **kwargs,
    )


async def test_wp8_handlers_degrade_when_unwired() -> None:
    # No *_action wired → each commits a yellow "unavailable" line, no crash.
    for name, needle in (
        ("login", "Login is unavailable"),
        ("logout", "Logout is unavailable"),
        ("stats", "Stats are unavailable"),
        ("extension", "Extension manager is unavailable"),
    ):
        committed: list[object] = []
        ctx = _ctx_with(commit=committed.append)
        cmd = match_command(f"/{name}", ctx.commands)
        assert cmd is not None and cmd.handler is not None
        await cmd.handler(ctx, "")
        assert any(needle in _render(c) for c in committed), (name, committed)


async def test_wp8_handlers_invoke_action_when_wired() -> None:
    for name, field in (
        ("login", "login_action"),
        ("logout", "logout_action"),
        ("stats", "stats_action"),
        ("extension", "extension_action"),
    ):
        calls = {"n": 0}

        async def _action(_c: dict[str, int] = calls) -> None:
            _c["n"] += 1

        ctx = _ctx_with(**{field: _action})
        cmd = match_command(f"/{name}", ctx.commands)
        assert cmd is not None and cmd.handler is not None
        await cmd.handler(ctx, "")
        assert calls["n"] == 1, name


async def test_wp8_handlers_surface_action_failure() -> None:
    for name, field, needle in (
        ("login", "login_action", "login failed"),
        ("logout", "logout_action", "logout failed"),
        ("stats", "stats_action", "stats failed"),
        ("extension", "extension_action", "extension manager failed"),
    ):

        async def _boom() -> None:
            raise RuntimeError("kaboom")

        committed: list[object] = []
        ctx = _ctx_with(commit=committed.append, **{field: _boom})
        cmd = match_command(f"/{name}", ctx.commands)
        assert cmd is not None and cmd.handler is not None
        await cmd.handler(ctx, "")
        rendered = "\n".join(_render(c) for c in committed)
        assert needle in rendered and "kaboom" in rendered, (name, rendered)


# === WP-8 Feature 4 — /context estimated-composition enrichment =============


async def test_context_handler_appends_composition_when_sources_reachable() -> None:
    committed: list[object] = []
    ctx = _ctx_with(
        harness=_FakeStatsHarnessWithSources(),
        commit=committed.append,
        cwd="/no/such/dir/for/memory",  # memory omitted (unreachable)
    )
    cmd = match_command("/context", ctx.commands)
    assert cmd is not None and cmd.handler is not None
    await cmd.handler(ctx, "")
    full = "\n".join(_render(c) for c in committed)
    # The measured table AND the estimated composition section both render.
    assert "context window" in full
    assert "Estimated composition" in full
    assert "may not sum to the measured total" in full
    assert "System prompt" in full
    assert "Built-in tools" in full
    assert "Messages" in full
    # Memory source unreachable (bad cwd) → its category is omitted, not faked.
    assert "Memory files" not in full


async def test_context_handler_omits_composition_for_bare_harness() -> None:
    # A harness with get_session_stats but NO sources → only the measured panel,
    # no composition section (no source means no fabricated 0-token rows).
    class _Bare:
        current_model = None

        async def get_session_stats(self) -> Any:
            class _Usage:
                context_window = 200000
                tokens = None
                percent = None

            class _Stats:
                context_usage = _Usage()

            return _Stats()

    committed: list[object] = []
    ctx = _ctx_with(harness=_Bare(), commit=committed.append, cwd="/no/such/dir")
    cmd = match_command("/context", ctx.commands)
    assert cmd is not None and cmd.handler is not None
    await cmd.handler(ctx, "")
    full = "\n".join(_render(c) for c in committed)
    assert "Estimated composition" not in full


# === Issue #134 — /model <bare-id> must resolve a SCOPED (provider, id) ======
#
# Repro (live terminal): a session on an OpenRouter-scoped model, ``/model
# claude-haiku-4-5``. ``resolve_model(args, None)`` takes its OpenRouter-from-env
# branch (``OPENROUTER_API_KEY`` set + no explicit provider), finds no such id in
# the OpenRouter catalog, and returns a BARE ``openrouter/claude-haiku-4-5`` on
# the OpenRouter base_url. The provider is non-empty so every downstream gate
# passes: the switch reports success, the footer updates, the id is PERSISTED as
# the default — and only the next send fails with the provider's
# ``400 … is not a valid model ID``.


class _RegistryStub:
    """Duck-typed ``ModelRegistry`` — ``get_all`` / ``get_available`` / ``find``.

    ``available`` is the auth-filtered subset the ``/model`` picker offers
    (``ModelRegistry.get_available``); ``models`` is everything the registry
    knows (``get_all``), including providers with no configured credentials.
    """

    def __init__(
        self, models: list[Any], available: list[Any] | None = None
    ) -> None:
        self._models = models
        self._available = models if available is None else available

    def get_all(self) -> list[Any]:
        return list(self._models)

    def get_available(self) -> list[Any]:
        return list(self._available)

    def find(self, provider: str, model_id: str) -> Any | None:
        return next(
            (
                m
                for m in self._models
                if m.provider == provider and m.id == model_id
            ),
            None,
        )


def _model(provider: str, id: str, base_url: str, api: str = "anthropic-messages") -> Any:
    from aelix_ai.streaming import Model

    return Model(id=id, name=id, api=api, provider=provider, base_url=base_url)


_ANTHROPIC_HAIKU = _model(
    "anthropic", "claude-haiku-4-5", "https://api.anthropic.com"
)
_OPENROUTER_SONNET = _model(
    # A REAL OpenRouter id: OpenRouter's Anthropic models are DOT-versioned
    # (``anthropic/claude-sonnet-4.5``). A dash-versioned ``…-4-6`` is NOT in the
    # OpenRouter catalog — an earlier revision of this file invented one, which
    # made the slash-form test pass only via resolve_model's bare fallback and so
    # green-lit the very misroute #134 is about.
    "openrouter",
    "anthropic/claude-sonnet-4.5",
    "https://openrouter.ai/api/v1",
    api="openai-completions",
)
_COPILOT_HAIKU = _model(
    "github-copilot",
    "claude-haiku-4-5",
    "https://api.individual.githubcopilot.com",
)


def _model_ctx(
    harness: object,
    committed: list[object],
    *,
    registry: Any = None,
    settings_manager: Any = None,
    refresh_footer: Any = None,
) -> CommandContext:
    return CommandContext(
        chrome=_FakeChrome(),  # type: ignore[arg-type]
        harness=harness,  # type: ignore[arg-type]
        commit=committed.append,
        cwd="/work",
        commands=list(BUILTIN_COMMANDS),
        model_registry=registry,
        settings_manager=settings_manager,
        refresh_footer=refresh_footer,
    )


def test_model_bare_id_switches_to_the_correct_scoped_provider(
    monkeypatch: Any,
) -> None:
    # (a) The reported bug. On an OpenRouter session, ``/model claude-haiku-4-5``
    # must land on the ANTHROPIC model that actually serves that id — the
    # provider AND the base_url must change, not merely the displayed label.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run("model", _model_ctx(harness, committed, registry=registry), "claude-haiku-4-5")

    assert len(harness.set_calls) == 1
    switched = harness.set_calls[0]
    assert getattr(switched, "provider", None) == "anthropic"
    assert getattr(switched, "id", None) == "claude-haiku-4-5"
    assert getattr(switched, "base_url", None) == "https://api.anthropic.com"


def test_model_unknown_bare_id_refuses_without_switching(monkeypatch: Any) -> None:
    # (b) An id no provider serves must be refused IMMEDIATELY — no set_model, no
    # success line, no footer refresh. Previously it "succeeded" onto whichever
    # provider the environment implied and failed at the next send.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    refreshed: list[int] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(
            harness,
            committed,
            registry=registry,
            refresh_footer=lambda: refreshed.append(1),
        ),
        "no-such-model-9x",
    )

    assert harness.set_calls == []
    assert refreshed == []
    out = "\n".join(_render(c) for c in committed)
    assert "no-such-model-9x" in out
    assert "model →" not in out  # never a success line
    assert "/model" in out  # actionable: points at the picker


def test_model_ambiguous_bare_id_lists_candidates(monkeypatch: Any) -> None:
    # (c) An id served by several providers is NOT guessed: both candidates are
    # listed in canonical provider/id form so the user can disambiguate.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub(
        [_ANTHROPIC_HAIKU, _COPILOT_HAIKU, _OPENROUTER_SONNET]
    )

    _run("model", _model_ctx(harness, committed, registry=registry), "claude-haiku-4-5")

    assert harness.set_calls == []
    out = "\n".join(_render(c) for c in committed)
    assert "anthropic/claude-haiku-4-5" in out
    assert "github-copilot/claude-haiku-4-5" in out


def test_model_ambiguous_bare_id_prefers_the_current_provider(
    monkeypatch: Any,
) -> None:
    # (c') …unless the session's CURRENT provider is one of the candidates: then
    # "switch model" means "switch within the provider I am already on", which is
    # unambiguous and needs no prompt.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _COPILOT_HAIKU  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _COPILOT_HAIKU])

    _run("model", _model_ctx(harness, committed, registry=registry), "claude-haiku-4-5")

    assert len(harness.set_calls) == 1
    assert getattr(harness.set_calls[0], "provider", None) == "github-copilot"


def test_model_bare_id_known_but_unauthed_names_the_provider(
    monkeypatch: Any,
) -> None:
    # An id the registry knows but has NO credentials for is refused with the
    # provider named — "unknown id" would misdescribe a login problem.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub(
        [_ANTHROPIC_HAIKU, _OPENROUTER_SONNET], available=[_OPENROUTER_SONNET]
    )

    _run("model", _model_ctx(harness, committed, registry=registry), "claude-haiku-4-5")

    assert harness.set_calls == []
    out = "\n".join(_render(c) for c in committed)
    assert "anthropic" in out
    assert "/login" in out


def test_model_openrouter_vendor_slashed_id_stays_on_openrouter(
    monkeypatch: Any,
) -> None:
    # (d) OpenRouter's own vendor-slashed canonical id still resolves as an
    # OpenRouter model on the OpenRouter host: no other available provider claims
    # ``anthropic/claude-sonnet-4.5`` as a provider/id split, so pi's resolver
    # falls through to the whole-string id match.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(harness, committed, registry=registry),
        "anthropic/claude-sonnet-4.5",
    )

    assert len(harness.set_calls) == 1
    switched = harness.set_calls[0]
    assert getattr(switched, "provider", None) == "openrouter"
    assert getattr(switched, "id", None) == "anthropic/claude-sonnet-4.5"
    assert getattr(switched, "base_url", None) == "https://openrouter.ai/api/v1"


def test_model_qualified_id_does_not_move_vendors(monkeypatch: Any) -> None:
    # (d′) THE REGRESSION THE SLASH CARVE-OUT LEFT LIVE. A dash-versioned
    # ``anthropic/claude-haiku-4-5`` is NOT an OpenRouter id (OpenRouter's are
    # dot-versioned), so resolve_model's OpenRouter-from-env branch used to
    # return a fully-formed ``openrouter/anthropic/claude-haiku-4-5`` — moving a
    # session that was ALREADY on Anthropic, typing its OWN fully-qualified id,
    # onto OpenRouter's host and credentials, then persisting it (#134).
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _ANTHROPIC_HAIKU  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(harness, committed, registry=registry),
        "anthropic/claude-haiku-4-5",
    )

    assert len(harness.set_calls) == 1
    switched = harness.set_calls[0]
    assert getattr(switched, "provider", None) == "anthropic"
    assert getattr(switched, "base_url", None) == "https://api.anthropic.com"


def test_model_uncatalogued_qualified_id_switches_with_a_caution(
    monkeypatch: Any,
) -> None:
    # (F2, REWRITTEN for #136) ``openrouter/gpt-4o`` is not in the build's
    # OpenRouter catalog. Refusing it made every model OpenRouter shipped after
    # this build unreachable by name (measured: 179 of 400 live ids). The prefix
    # names a provider this session is credentialled for, which is what licenses
    # the id, so the switch happens — but it is a CAUTION, not the green line.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    refreshed: list[int] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(
            harness,
            committed,
            registry=registry,
            refresh_footer=lambda: refreshed.append(1),
        ),
        "openrouter/gpt-4o",
    )

    assert len(harness.set_calls) == 1
    switched = harness.set_calls[0]
    assert getattr(switched, "provider", None) == "openrouter"
    assert getattr(switched, "id", None) == "gpt-4o"
    assert getattr(switched, "base_url", None) == "https://openrouter.ai/api/v1"
    assert getattr(switched, "api", None) == "openai-completions"
    # No invented numbers: /cost and the context meter read zero rather than
    # confidently reporting the sibling's 256k window and $2/$8 pricing.
    assert getattr(switched, "context_window", None) == 0
    out = "\n".join(_render(c) for c in committed)
    # THE POINT. ``model →`` is the green-success discriminator every other
    # /model test asserts on; an unverified id must not be able to wear it.
    assert "model →" not in out
    assert "switched to openrouter/gpt-4o" in out
    assert "not in this build's catalog" in out
    assert refreshed == [1]  # the footer still tracks the real current model


def test_model_uncatalogued_qualified_id_still_persists_the_pair(
    monkeypatch: Any,
) -> None:
    # A caution is not a half-switch. The persisted pair round-trips through
    # entry.py → runtime_bootstrap.resolve_model on the next launch and comes
    # back as the SAME bare shape, so suppressing the persist would make /model
    # behave differently from every other switch for no benefit.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

    class _PersistSM:
        def __init__(self) -> None:
            self.persisted: list[tuple[str, str]] = []

        def set_default_model_and_provider(self, provider: str, model_id: str) -> None:
            self.persisted.append((provider, model_id))

        async def flush(self) -> None:
            return None

    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    settings = _PersistSM()
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(harness, [], settings_manager=settings, registry=registry),
        "openrouter/brand-new-id",
    )

    assert settings.persisted == [("openrouter", "brand-new-id")]


def test_model_uncatalogued_id_under_an_unauthed_provider_is_still_refused(
    monkeypatch: Any,
) -> None:
    # #134's fence, at the handler level. Only OpenRouter is authed, and a
    # dash-versioned ``anthropic/claude-haiku-4-5`` is NOT an OpenRouter id — the
    # exact string that used to come back as openrouter/anthropic/claude-haiku-4-5
    # and move the session's vendor AND credentials. The #136 hatch must not be a
    # back door to it: no switch, no persist, no success line.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    refreshed: list[int] = []
    registry = _RegistryStub(
        [_ANTHROPIC_HAIKU, _OPENROUTER_SONNET], available=[_OPENROUTER_SONNET]
    )

    _run(
        "model",
        _model_ctx(
            harness,
            committed,
            registry=registry,
            refresh_footer=lambda: refreshed.append(1),
        ),
        "anthropic/claude-haiku-4-5",
    )

    assert harness.set_calls == []
    assert refreshed == []
    out = "\n".join(_render(c) for c in committed)
    assert "model →" not in out
    assert "switched to" not in out
    assert "anthropic" in out
    assert "/login" in out
    # The refusal must not hand the user the misroute string to paste back.
    assert "openrouter/anthropic/claude-haiku-4-5" not in out


def test_model_bare_uncatalogued_id_is_still_refused(monkeypatch: Any) -> None:
    # #134's repro verbatim, re-pinned against #136. No slash means no provider
    # was named, so the one configured gateway must NOT volunteer itself — that
    # "whatever I am logged in to wins" rule IS the bug.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(harness, committed, registry=registry),
        "kimi-k3-brand-new",
    )

    assert harness.set_calls == []
    out = "\n".join(_render(c) for c in committed)
    assert "model →" not in out
    assert "switched to" not in out


def test_model_no_arg_picker_path_unchanged() -> None:
    # (e) A wired picker still owns the no-arg path even with a registry present.
    committed: list[object] = []
    calls: list[int] = []

    async def picker() -> None:
        calls.append(1)

    ctx = _model_ctx(
        _SwitchHarness(), committed, registry=_RegistryStub([_ANTHROPIC_HAIKU])
    )
    ctx.model_picker = picker
    _run("model", ctx, "")
    assert calls == [1]
    assert committed == []


def test_model_bare_id_persists_the_resolved_provider(monkeypatch: Any) -> None:
    # The persisted default must be the RESOLVED pair, not the env-implied one:
    # persisting ``openrouter/claude-haiku-4-5`` made the bug survive a restart.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")

    class _PersistSM:
        def __init__(self) -> None:
            self.persisted: list[tuple[str, str]] = []

        def set_default_model_and_provider(self, provider: str, model_id: str) -> None:
            self.persisted.append((provider, model_id))

        async def flush(self) -> None:
            return None

        def get_enabled_models(self) -> None:
            return None

    sm = _PersistSM()
    harness = _SwitchHarness()
    harness.current_model = _OPENROUTER_SONNET  # type: ignore[assignment]
    committed: list[object] = []
    registry = _RegistryStub([_ANTHROPIC_HAIKU, _OPENROUTER_SONNET])

    _run(
        "model",
        _model_ctx(harness, committed, registry=registry, settings_manager=sm),
        "claude-haiku-4-5",
    )

    assert sm.persisted == [("anthropic", "claude-haiku-4-5")]
