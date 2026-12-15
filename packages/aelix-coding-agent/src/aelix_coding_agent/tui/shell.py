"""Sprint 6h₁₀a (ADR-0104) / 6h₁₀b (ADR-0105) — ``run_tui`` interactive shell.

Sprint 6h₁₀b rework: ``run_tui`` drives a single long-running
:class:`~aelix_coding_agent.tui.chrome.AelixChrome` ``Application`` (persistent
status / footer / spinner / input) instead of per-turn ``PromptSession.
prompt_async``. It binds a concrete :class:`~aelix_coding_agent.tui.context.
AelixTUIContext` via ``harness.runtime.bind_ui`` so loaded extensions can drive
the UI, subscribes an :class:`~aelix_coding_agent.tui.render.EventRenderer`, and
runs an **output pump** that flushes committed Rich renderables above the chrome
via ``chrome.print_above`` (``in_terminal``) in order. The in-progress streamed
window rides in the chrome's stream widget.

Lifecycle parity with ``run_print_mode``: signal handlers → ``set_rebind_session``
→ ``bootstrap`` → drive turns → dispose in ``finally`` (also unbinds the UI back
to headless). A failed turn does not kill the REPL. Input parsing reuses
``cli/repl.py`` precedent (``handle_user_bash`` + ``parse_input_line``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from aelix_agent_core.session.compaction import calculate_context_tokens
from aelix_agent_core.session.context import build_display_messages, select_display_entries
from aelix_agent_core.session.jsonl_storage import load_jsonl_session_metadata
from aelix_agent_core.session.read_only import ReadOnlySessionStorage
from aelix_agent_core.session.session_lock import WriterKind
from prompt_toolkit.application.run_in_terminal import in_terminal
from prompt_toolkit.utils import get_cwidth
from rich.box import ROUNDED
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from aelix_coding_agent.cli.resource_commands import expand_resource_command
from aelix_coding_agent.cli.session_labels import (
    by_recent_activity,
    session_choice_label,
    session_detail_lines,
    session_lock_heading,
    short_field,
    with_conversation,
    without_file,
)
from aelix_coding_agent.core.extension_selection import (
    failure_lines,
    reload_failure_text,
    reload_lines,
    reload_outcome,
)
from aelix_coding_agent.extensions import HEADLESS_UI_CONTEXT
from aelix_coding_agent.extensions.api import ContextUsage, MessageRenderOptions
from aelix_coding_agent.extensions.command_dispatch import (
    CommandDispatchService,
    CommandSurfaceBindings,
    DispatchOutcome,
)
from aelix_coding_agent.model_registry import clear_command_value_cache
from aelix_coding_agent.tui import transcript_view as transcript_view_mod
from aelix_coding_agent.tui.activity_tracker import (
    SessionActivityTracker,
    derive_resumed_activity,
)
from aelix_coding_agent.tui.chrome import AelixChrome, BlankRowAbove
from aelix_coding_agent.tui.commands import (
    BUILTIN_COMMANDS,
    BuiltinCommand,
    CommandContext,
    CommandInterrupted,
    active_tool_views,
    match_command,
    mid_turn_refusal,
    sanitize_for_terminal,
    slash_word,
)
from aelix_coding_agent.tui.completion import (
    DescriptorCommandCompleter,
    FileMentionCompleter,
    ResourceCommands,
    resource_commands,
)
from aelix_coding_agent.tui.context import (
    _PICK_MAX_WIDTH,
    AelixTUIContext,
    _own_title_rows,
)
from aelix_coding_agent.tui.descriptors import (
    DescriptorRegistry,
    DescriptorRenderer,
    ListModulesProbe,
)
from aelix_coding_agent.tui.ext_widgets import apply_manifest_widgets
from aelix_coding_agent.tui.footer_data import AelixFooterData
from aelix_coding_agent.tui.input import ParsedInput
from aelix_coding_agent.tui.input_marks import SubmittedLine, classify_submitted
from aelix_coding_agent.tui.mcp_viewer import run_mcp_viewer
from aelix_coding_agent.tui.mid_turn import MID_TURN, setter_line
from aelix_coding_agent.tui.model_picker import run_model_picker
from aelix_coding_agent.tui.overlay import show_modal
from aelix_coding_agent.tui.picker_actions import session_row_actions
from aelix_coding_agent.tui.queued_messages import QueuedKind, QueuedMessages
from aelix_coding_agent.tui.render import (
    EventRenderer,
    _render_diff,
    component_to_text,
    render_user_message,
)
from aelix_coding_agent.tui.shell_lane import ShellLane
from aelix_coding_agent.tui.thinking_picker import run_thinking_picker
from aelix_coding_agent.tui.width import terminal_columns, wrap_cells

if TYPE_CHECKING:
    from aelix_agent_core.contracts.descriptor import DescriptorEnvelope
    from aelix_agent_core.harness.core import AgentHarness
    from aelix_agent_core.runtime.agent_session_runtime import (
        AgentSessionRuntime,
        SessionContendedChoice,
    )
    from aelix_ai.oauth import AuthStorage
    from aelix_ai.settings import SettingsManager
    from aelix_ai.settings.types import ThinkingLevel
    from prompt_toolkit.completion import Completer

    from aelix_coding_agent.agents.service import AgentProfileService
    from aelix_coding_agent.builtin.permission import PermissionExtension
    from aelix_coding_agent.builtin.permission_mode import PermissionPosture
    from aelix_coding_agent.cli.runtime_bootstrap import LateRoute
    from aelix_coding_agent.core.agent_selection import AgentControl
    from aelix_coding_agent.core.extension_selection import ExtensionControl
    from aelix_coding_agent.core.skill_selection import SkillControl
    from aelix_coding_agent.core.tool_selection import ToolControl
    from aelix_coding_agent.extensions.api import Extension
    from aelix_coding_agent.mcp import McpClientManager
    from aelix_coding_agent.model_registry import ModelRegistry

_log = logging.getLogger(__name__)

_RENDER_WIDTH = 80
# Sprint 6h₃₃ (ADR-0168, WP-8 D3) — cap on retained /stats history rows. Pruned
# once at startup so stats-history.jsonl can't grow without bound across sessions.
_HISTORY_MAX_RECORDS = 5000
# Sprint 6h₂₂ (ADR-0130) — chrome widget key for the auto-retry countdown.
# W-review LOW-4: keep this module-level so tests + future docs reference one
# canonical name; ``__dunder__`` convention signals private-to-shell.
_RETRY_WIDGET_KEY = "__auto_retry__"
#: #25 (Codex F08) — ``AgentSessionRuntime.reload_phase`` in the words a reload
#: failure line names the step with.
_RELOAD_PHASE_WORDS = {
    "teardown": "the old session's shutdown",
    "settings": "re-reading the settings",
    "build": "the rebuild",
    "tools": "restoring the tool set",
    "rebind": "re-attaching the screen",
    "session_start": "session_start",
    "resources": "re-discovering resources",
}


def _reload_text(lines: list[tuple[str, str]], width: int = 80) -> Text:
    """#25 — the ``/reload`` extensions entry: one transcript commit, its lines flattened.

    An extension's error text is its own (a name, a message): control
    characters are shown by name, as every panel row is (#179). Each line is
    wrapped at *width* under its own indent, as the panels' summaries are: the
    first line's continuation at 2, every later line at 4 and its continuation
    at 6, so a wrapped first line never reads as the next line (verify V9).
    """

    from aelix_coding_agent.tui.selection_panel import flat, wrap  # noqa: PLC0415

    out = Text()
    for index, (style, line) in enumerate(lines):
        lead = "" if index == 0 else "    "
        hang = " " * (len(lead) + 2)
        rows = wrap(flat(line), max(10, width - len(hang)), 1_000) or [""]
        for row_index, row in enumerate(rows):
            if out:
                out.append("\n")
            out.append((lead if row_index == 0 else hang) + row, style=style or None)
    return out


#: #704 — what a successful ``/reload`` re-read, as its line names it. pi's
#: ``handleReloadCommand`` says "Reloaded keybindings, extensions, skills,
#: prompts, themes, and context files"; aelix has no keybindings file and reads
#: the theme at launch, and it re-reads both settings files (ADR-0177).
_RELOADED_WHAT = "settings, extensions, skills, prompt templates and context files"

#: The most names a bucket lists before "N more".
_RELOAD_NAMES_SHOWN = 4


def _reload_buckets(harness: object) -> dict[str, list[str] | None]:
    """#704 — the names a ``/reload`` can change for the model, by bucket.

    Skills and prompt templates as the harness holds them, tools as a turn
    sends them (``active_tool_views``, the startup ``[Tools]`` row's source).
    A bucket that cannot be read is ``None``: :func:`reload_success_line` says
    it was not compared, rather than counting it as unchanged.
    """

    def _names(items: object) -> list[str]:
        return [str(getattr(item, "name", item)) for item in cast("Iterable[object]", items or ())]

    readers: tuple[tuple[str, Callable[[], object]], ...] = (
        ("skills", lambda: getattr(harness, "skills", None)),
        ("prompt templates", lambda: getattr(harness, "prompt_templates", None)),
        ("tools", lambda: active_tool_views(harness)),
    )
    out: dict[str, list[str] | None] = {}
    for bucket, read in readers:
        try:
            out[bucket] = _names(read())
        except Exception:  # noqa: BLE001 — said on the line, never raised into the loop
            out[bucket] = None
    return out


def skill_effect_note(harness: object) -> str:
    """What a ``/skill`` save does for the model, as the panel's summary says it.

    #704 (Codex 704-skill-overclaim) — the skill list reaches the model only
    while it has the ``read`` tool (``skills_catalog_visible``, pi's gate: the
    list tells the model to read a skill's file). With ``--no-tools``, or
    ``read`` off, a save changes what the session holds and nothing the model
    is shown, so the note says that instead of "from your next message". A
    harness whose active tools cannot be read gets the usual note.
    """

    getter = getattr(harness, "_action_get_active_tools", None)
    if callable(getter):
        try:
            active = {str(name) for name in cast("Iterable[object]", getter() or ())}
        except Exception:  # noqa: BLE001 — the usual note
            active = None
        if active is not None and "read" not in active:
            return "The model is not shown the skill list in this session: the read tool is off."
    return (
        "The model gets the new list from your next message; skill text it "
        "already read stays in this conversation."
    )


def agents_effect_note(harness: object) -> str:
    """What an ``/agents`` save does for the model, as the panel's summary says it (ADR-0304 D10).

    Keyed on whether ``agent`` is among the live harness's active tools: with
    no ``agent`` tool this session (``features.agents`` off, ``--no-agents``,
    ``/tool``), a save changes nothing the model is offered here.
    """

    getter = getattr(harness, "_action_get_active_tools", None)
    if callable(getter):
        try:
            active = {str(name) for name in cast("Iterable[object]", getter() or ())}
        except Exception:  # noqa: BLE001 — the usual note
            active = None
        if active is not None and "agent" not in active:
            return (
                "The model has no agent tool in this session; the choice applies where it has one."
            )
    return (
        "The model gets the new agent list from your next message; delegations already "
        "running keep running."
    )


def agents_panel_opener(
    ctx: Callable[[], Any],
    control: AgentControl,
    harness: Callable[[], Any],
    width_cap: Callable[[], int | None],
) -> Callable[[], Awaitable[None]]:
    """The ``/agents`` panel (#795, ADR-0304 D10), as ``CommandContext.agent_panel``.

    Module level, not nested in ``run_tui``: ``run_tui`` passes lambdas for the
    command context, the live harness and the render ceiling, so it gains no
    branch (its C901 score is listed in ``complexity-baseline.json``).
    """

    async def _open() -> None:
        from aelix_coding_agent.tui.selection_panel import run_selection_panel

        await run_selection_panel(
            ctx(),
            control.selection,
            control.kind,
            title="Agents",
            noun=("profile", "profiles"),
            effect_note=lambda: agents_effect_note(harness()),
            render_width_cap=width_cap,
        )

    return _open


def agent_picker_opener(
    service: AgentProfileService,
    select: Callable[..., Awaitable[str | None]],
    use: Callable[[str | None], Awaitable[str]],
    commit: Callable[[Any], None],
    width: Callable[[], int],
) -> Callable[[], Awaitable[None]]:
    """The identity picker of a bare ``/agents use``, as ``CommandContext.agent_picker``.

    Module level for the reason :func:`agents_panel_opener` is: ``run_tui``
    gains no branch. ``use`` is ``run_tui``'s own bridge, which reads the live
    harness when it fires.
    """

    async def _open() -> None:
        from aelix_coding_agent.tui.agent_picker import run_agent_picker

        await run_agent_picker(
            profiles=service.list,
            active=functools.partial(_active_agent_profile_name, service),
            select=select,
            use=use,
            commit=commit,
            width=width,
        )

    return _open


@dataclass(frozen=True)
class _ReloadBefore:
    """#704 — what a rebuild ``/reload`` is compared with, read before it starts."""

    #: The extensions (ADR-0284 D6), ``None`` with no extension control.
    inventory: Any
    #: What the model had (:func:`_reload_buckets`).
    buckets: dict[str, list[str] | None]
    #: A failed rebuild had stopped aelix (#663).
    was_stopped: bool


def _reload_before(runtime_host: Any, extension_control: ExtensionControl | None) -> _ReloadBefore:
    return _ReloadBefore(
        inventory=extension_control.inventory() if extension_control is not None else None,
        buckets=_reload_buckets(runtime_host.harness),
        was_stopped=isinstance(getattr(runtime_host, "stopped", None), str),
    )


def reload_success_commits(
    runtime_host: Any,
    before: _ReloadBefore,
    *,
    extension_control: ExtensionControl | None,
    bound_shortcuts: frozenset[str] | None,
    width: int,
) -> list[Text]:
    """#704 — what a rebuild that worked leaves in the transcript, in order.

    "✓ /reload succeeded — aelix is running again" when it ended a stop (#663);
    the ``✓ Reloaded …`` line every success leaves; the extensions entry when
    an extension changed, failed or waits (ADR-0284 D6); the model fallback
    warning (#376). The typed ``/reload`` and an extension command's
    ``ctx.reload()`` (:class:`_ReportedReloadRuntime`) both commit these.
    """

    out: list[Text] = []
    if before.was_stopped:
        # #663 — the stop the last failure announced is over.
        out.append(Text("✓ /reload succeeded — aelix is running again", style="green"))
    extension_note = (
        reload_lines(
            before.inventory,
            extension_control.inventory(),
            launch=extension_control.launch,
            bound_shortcuts=bound_shortcuts,
        )
        if extension_control is not None
        else []
    )
    # A success always says so (pi ``handleReloadCommand``'s "Reloaded …");
    # before #704 it left nothing unless an extension changed, and a /reload
    # after /skill read as ignored.
    success = reload_success_line(
        before.buckets,
        _reload_buckets(runtime_host.harness),
        more_below=bool(extension_note),
    )
    out.append(_reload_text([("green", success)], width))
    if extension_note:
        out.append(_reload_text(extension_note, width))
    # #376 — the rebuild restores the session's model from its record, and
    # says so when it cannot, as /resume, /fork, /clone and /import do
    # (``_commit_model_fallback``).
    fallback = getattr(runtime_host, "model_fallback_message", None)
    if isinstance(fallback, str) and fallback:
        out.append(Text(f"Warning: {fallback}", style="yellow"))
    return out


def _after_reload_commits(
    command_ctx: Any, save_implicit_trust_after_reload: Callable[[], bool] | None
) -> list[Text]:
    """What every ``/reload`` that ran does after it, and the line that may say so.

    #240 — after both arms, because NEITHER reaches ``_load_models``: the
    rebuild arm calls ``AgentSessionRuntime.reload`` (not
    ``AgentHarness.reload``, whose ``reset()`` leg is dead code — nothing ever
    assigns ``_model_registry`` on an AgentHarness) and re-binds the SAME
    registry object. So a user reaching for /reload to pick up a rotated
    ``models.json`` credential gets nothing unless the cached ``!command``
    values are dropped here. The registry arrives on ``command_ctx``.

    #112 (pi parity, ``interactive-mode.ts:5756``) — AFTER the reload, not
    before. A session that was trusted without ever being asked (nothing to
    gate at startup) records that trust once resources have actually appeared
    and been loaded, so the next launch does not re-ask about a directory the
    user has been working in. Deliberately NOT a gate: by this line the new
    resources are already loaded. Making it one was measured to work and was
    declined in favour of pi parity — see ADR-0216 and #112. Both families are
    named (#509 verify V2): the predicate counts a ``.agents/skills`` here or
    in a parent too, and one that arrived alone was announced as ``.aelix``
    resources the folder never had.
    """

    clear_command_value_cache(getattr(command_ctx, "model_registry", None))
    out: list[Text] = []
    if save_implicit_trust_after_reload is not None:
        with contextlib.suppress(Exception):
            if save_implicit_trust_after_reload():
                out.append(
                    Text(
                        "Saved project trust for this folder (it gained .aelix "
                        "resources or .agents/skills during this session).",
                        style="yellow",
                    )
                )
    return out


class _ReportedReloadRuntime:
    """#704 (Codex 704-other-entries) — the session runtime an extension command's ``ctx`` gets.

    Everything goes to the runtime itself but ``reload()``: pi routes an
    extension's ``ctx.reload()`` through ``handleReloadCommand``
    (``interactive-mode.ts:2145-2146``), so it says what it reloaded as the
    typed ``/reload`` does. *report* runs the reload between its before and
    after reads; a reload that fails still raises into the command
    (``RebuildFailedError``, ADR-0289), whose error line the dispatcher prints,
    as before.
    """

    def __init__(
        self,
        runtime: Any,
        report: Callable[[Callable[[], Awaitable[None]]], Awaitable[None]],
    ) -> None:
        self._runtime = runtime
        self._report = report

    def __getattr__(self, name: str) -> Any:
        return getattr(self._runtime, name)

    async def reload(self) -> None:
        await self._report(self._runtime.reload)


def reload_success_line(
    before: Mapping[str, list[str] | None],
    after: Mapping[str, list[str] | None],
    *,
    more_below: bool = False,
    what: str = _RELOADED_WHAT,
) -> str:
    """#704 — the line every successful ``/reload`` leaves: what it re-read and what moved.

    ``skills: +deploy, -lint`` for a name the harness gained or lost — turned
    on or off in a settings file, or a file added or removed; aelix cannot
    tell those apart here, so neither word is used. ``· no changes`` when no
    bucket moved and *more_below* is false; *more_below* is the extensions
    entry (ADR-0284 D6) committed under this line, which says what changed.
    *what* names what was re-read: the kill-switch arm only asks the
    extensions' ``resources_discover`` again. A bucket that could not be read
    on either side (``None``) is named as not compared (Codex 704-getter-raises),
    and the line then never says "no changes": that it found none would be a
    claim about a list it did not see.
    """

    parts: list[str] = []
    unread: list[str] = []
    for bucket in ("skills", "prompt templates", "tools"):
        if bucket not in before and bucket not in after:
            continue
        old, new = before.get(bucket), after.get(bucket)
        if old is None or new is None:
            unread.append(bucket)
            continue
        names = [f"+{n}" for n in new if n not in old] + [f"-{n}" for n in old if n not in new]
        if not names:
            continue
        shown = names[:_RELOAD_NAMES_SHOWN]
        if len(names) > len(shown):
            shown.append(f"{len(names) - len(shown)} more")
        parts.append(f"{bucket}: {', '.join(shown)}")
    if unread:
        parts.append(f"{' and '.join(unread)}: not compared (could not be read)")
    head = f"✓ Reloaded {what}"
    if parts:
        return f"{head} · {' · '.join(parts)}"
    return head if more_below else f"{head} · no changes"


def _child_approver(
    run_dialog: Callable[[Any], Awaitable[Any]],
    *,
    until_no_modal: Callable[[], Awaitable[None]] | None = None,
) -> Callable[[Any], Awaitable[tuple[str, str | None]]]:
    """The TUI's answer to a delegated child's approval request (#612, ADR-0308; owner Q-B).

    The same dialog this process's own calls get (``run_dialog``, the bound
    ``approval_runner``), with the child named in a header row and "Yes, for
    this agent" for the grant the child keeps. Called by the arbiter under the
    gate's lock, so it waits behind this process's own approval prompt; and it
    opens only when no modal at all is open (``until_no_modal``, the chrome's:
    any dialog, panel or consent prompt), otherwise it waits behind it (fix
    round 1, V-F3; the lead's call) — while it waits, this process's own
    prompts wait behind it on the lock. With none open it opens at once, starts
    no turn and wakes no model. Esc answers ``cancel`` for that child only.
    """

    from aelix_coding_agent.tui.approval_dialog import ApprovalDecision, ApprovalRequest

    words = {
        ApprovalDecision.YES: "yes",
        ApprovalDecision.YES_SESSION: "yes_session",
        ApprovalDecision.NO: "no",
        ApprovalDecision.NO_REASON: "no",
        ApprovalDecision.REDIRECT: "redirect",
    }

    async def ask(request: Any) -> tuple[str, str | None]:
        if until_no_modal is not None:
            await until_no_modal()
        decision = await run_dialog(
            ApprovalRequest(
                tool_name=request.tool_name,
                args=request.args,
                kind=request.kind,
                yes_label=request.yes_label,
                redirect_label=request.redirect_label,
                requester=request.requester,
            )
        )
        return (words.get(decision, "cancel"), None)

    return ask


def turn_end_line(outcome: str, seconds: float, ended_at: float) -> BlankRowAbove:
    """#702 — the dim line a typed turn leaves when it is over, a blank row above it (#732).

    ``✓ done · 4.2s · 14:05`` for a turn that ended normally; ``stopped · …``
    for Esc, Ctrl+C or a signal, under the yellow "Operation aborted" line;
    the time alone (``4.2s · 14:05``) for a failure, under its red ``✖`` line,
    which says what went wrong. *seconds* from ``set_running(True)`` to
    ``(False)`` (:func:`~aelix_coding_agent.tui.durations.turn_duration`);
    *ended_at* an epoch, shown as local ``HH:MM``.
    """

    from aelix_coding_agent.tui.durations import turn_duration  # noqa: PLC0415

    when = time.strftime("%H:%M", time.localtime(ended_at))
    tail = f"{turn_duration(seconds)} · {when}"
    if outcome == "done":
        text = f"✓ done · {tail}"
    elif outcome == "stopped":
        text = f"stopped · {tail}"
    else:
        text = tail
    return BlankRowAbove(Text(text, style="dim"))


def _reload_rebuild_enabled() -> bool:
    """Issue #24 / #53 — full factory-rebuild ``/reload`` (go-live default, ADR-0177).

    ``/reload`` routes through :meth:`AgentSessionRuntime.reload` — re-discovers
    on-disk extensions + rebuilds the runtime via the P-302 factory, so an
    agent-written extension goes live WITHOUT a process restart (the #53 moat).
    DEFAULT-ON after the multi-lens adversarial review. Set ``AELIX_RELOAD_REBUILD``
    to a falsy value (``0``/``false``/``no``/``off``) as a kill-switch to fall back
    to the cheap resources-discover refresh (``harness.reload_resources()``).
    """

    return os.environ.get("AELIX_RELOAD_REBUILD", "").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _format_context_label(usage: object) -> str | None:
    """Format a harness ``ContextUsage`` into a footer segment.

    ``"◔ 42% · 84K/200K"`` when both percent and token counts are known;
    degrades to whichever part is available; ``None`` when usage is missing
    (e.g. model registry not wired — Pi returns undefined there too).
    """
    if usage is None:
        return None
    from aelix_coding_agent.cli.list_models import format_token_count

    percent = getattr(usage, "percent", None)
    tokens = getattr(usage, "tokens", None)
    window = getattr(usage, "context_window", None)
    parts: list[str] = []
    if isinstance(percent, int | float):
        parts.append(f"{percent:.0f}%")
    if isinstance(tokens, int) and isinstance(window, int) and window > 0:
        parts.append(f"{format_token_count(tokens)}/{format_token_count(window)}")
    return f"◔ {' · '.join(parts)}" if parts else None


def _live_context_usage(message: object, model: object) -> ContextUsage | None:
    """#249 — the meter's MID-TURN figure, read straight off a finished message.

    The fresh number is in the ``message_end`` payload, and reading it avoids
    a stats walk for every provider round-trip (``loop.py:308``). Before #320,
    state was appended only after the whole loop returned, so those walks also
    repainted the pre-turn number. State now commits at each message_end, while
    reading this payload remains O(1): measured
    **1.13 µs** including :func:`_format_context_label`, against **0.035 ms**
    for the in-memory half of a 200-message stats read. That 0.035 ms is almost
    entirely ``aggregate_session_stats``; ``estimate_context_tokens`` itself is
    0.001 ms, because its reverse scan hits the last valid assistant
    immediately. It also excludes the ``Session.get_branch()`` disk read a
    persisted session adds on top, which was not measured.

    The validity rule is the estimator's own, verbatim:
    ``_valid_assistant_usage`` (``session/compaction.py:1104``, pi #5526) — an
    assistant message, ``stop_reason`` neither ``"aborted"`` nor ``"error"``,
    usage present and summing POSITIVE. That matters because
    ``estimate_context_tokens`` (``compaction.py:1132``) is exactly *this* term
    plus a heuristic for the trailing messages, so the live paint is the
    turn-end estimate's anchor and the meter does not jump at the boundary. The
    helper is private (an aborted or all-zero-usage response would otherwise
    repaint a smaller, wrong figure), so the five lines are duplicated rather
    than imported across the package boundary and
    ``tests/tui/test_context_meter_live.py`` pins the two in agreement.

    ``None`` — leaving the meter on its existing turn-boundary path — for any
    non-scoring message, and for a model with no positive ``context_window``,
    which is the short-circuit ``_get_context_usage_safe`` itself opens with.
    """

    from aelix_ai.messages import AssistantMessage

    if not isinstance(message, AssistantMessage):
        return None
    if getattr(message, "stop_reason", None) in ("aborted", "error"):
        return None
    usage = getattr(message, "usage", None)
    if not usage:
        return None
    tokens = calculate_context_tokens(usage)
    if tokens <= 0:
        return None
    window = int(getattr(model, "context_window", 0) or 0)
    if window <= 0:
        return None
    return ContextUsage(
        tokens=tokens, context_window=window, percent=(tokens / window) * 100
    )


# #66 item 6 — the permission mode drives BOTH the footer badge colour and the
# ❯ prompt colour, from ONE source (``MODE_META[...].badge_style``). Extracted to
# module level (not run_tui closures) so both are unit-testable with a plain
# ``PermissionPosture``.
_DEFAULT_PROMPT_STYLE = "class:aelix.prompt bold fg:cyan"


def _mode_badge_ansi(posture: PermissionPosture | None) -> str | None:
    """The footer permission badge, SGR-coloured by the mode's ``badge_style``.

    #66 item 6a. ``None`` on DEFAULT / no posture — the footer producer then
    substitutes the neutral (uncoloured) ``DEFAULT_BADGE``. Reads the SAME
    posture object shift+tab mutates.
    """

    if posture is None:
        return None
    from aelix_coding_agent.builtin.permission_mode import MODE_META
    from aelix_coding_agent.tui.footer_segments import sgr_wrap

    meta = MODE_META[posture.get()]
    if not meta.badge_text:
        return None
    return sgr_wrap(meta.badge_text, meta.badge_style)


def _mode_prompt_style(posture: PermissionPosture | None) -> str:
    """The ❯ input-prefix style following the mode (single source: ``badge_style``).

    #66 item 6b. DEFAULT / no posture / an empty style → the neutral bold cyan.
    """

    if posture is None:
        return _DEFAULT_PROMPT_STYLE
    from aelix_coding_agent.builtin.permission_mode import MODE_META, PermissionMode

    mode = posture.get()
    style = MODE_META[mode].badge_style
    if mode == PermissionMode.DEFAULT or not style:
        return _DEFAULT_PROMPT_STYLE
    # The ❯ prompt is always bold; fold in the badge_style colour token(s)
    # without duplicating a "bold" already present in it (e.g. yolo="bold red").
    colour = " ".join(t for t in style.split() if t.lower() != "bold")
    return f"class:aelix.prompt bold {colour}".rstrip()


def _format_session_choice(meta: object, now: float, *, width: int = 78) -> str:
    """A one-line picker label for a session (``/resume``).

    Delegates to :func:`~aelix_coding_agent.cli.session_labels.session_choice_label`,
    which the startup ``--resume`` menu renders from as well. Both used to carry
    their own copy of a ``{created} · {short-id}`` label that named the session
    without describing it; see that module for why the FIRST user message is the
    one shown and where the last one went.

    ``now`` is passed in rather than read here so every row of one picker is aged
    against the same instant — rows built across a second boundary would otherwise
    disagree by a minute for no reason the user can see.
    """

    return session_choice_label(meta, now, width=width)


def _message_text(message: object) -> str:
    """Join the ``TextContent`` of a queued message (``/dequeue`` restore).

    Defensive — a non-list content / odd payload yields ``""`` (the dequeue path
    filters empties)."""

    content = getattr(message, "content", None)
    if not isinstance(content, (list, tuple)):
        return ""
    return "\n".join(
        getattr(b, "text", "") or "" for b in content if getattr(b, "type", None) == "text"
    )


def _drive_compaction_indicator(chrome: AelixChrome, state: dict[str, Any], etype: object) -> None:
    """Toggle the working-row "Compacting context…" indicator on compaction.

    A manual ``/compact`` dispatches OUTSIDE the ``set_running`` turn wrapper, so
    its multi-second summarizer LLM call would otherwise leave the prompt looking
    frozen (#347: it runs through ``run_cancellable`` now, whose row alone would
    read ``Working…``). Driven from the harness ``compaction_start`` / ``compaction_end``
    subscriber events (manual + threshold + overflow), this shows a live spinner
    with a "Compacting context…" label in the same row as "Working…".

    ``state`` persists across calls (a closure dict in ``run_tui``). On the rising
    edge it captures the prior working row (message + visibility) so the matched
    end restores it — an auto-compaction fires mid-turn where the row is already
    visible via ``set_running`` and must be left intact. ``core`` emits a matched
    ``compaction_end`` on EVERY exit (success, "Nothing to compact", cancelled
    hook, summarizer failure), so the transient indicator always clears.

    ``turn_start`` is a SELF-HEAL trigger, handled identically to
    ``compaction_end``: a compaction whose task is cancelled from outside (the
    keys go through ``abort()``, #347) never emits ``compaction_end`` (core re-raises before the
    emit), which would strand the indicator; the next turn means any compaction
    is long done, so the stale row is restored. It is a no-op when no indicator
    is active (the ``state["active"]`` guard), so it is safe to call on EVERY
    ``turn_start``.
    """

    if etype == "compaction_start":
        if not state.get("active"):
            state["prev_msg"] = chrome.get_working_message()
            state["prev_visible"] = chrome.get_working_visible()
            state["active"] = True
        chrome.set_working_message("Compacting context…")
        chrome.set_working_visible(True)
    elif etype in ("compaction_end", "turn_start"):
        if state.get("active"):
            chrome.set_working_message(state.get("prev_msg"))
            chrome.set_working_visible(bool(state.get("prev_visible")))
            state["active"] = False


def _start_update_check(settings_manager: SettingsManager | None) -> asyncio.Task[Any] | None:
    """Kick off the launch-time update check, or return ``None`` to skip it.

    Three gates, in the order that costs least: the setting (an explicit off),
    ``--offline``/``PI_OFFLINE`` (the posture the READMEs promise blocks every
    request aelix makes for itself), and a source-tree run, which has no release
    to be behind. Never raises — a check that cannot start is simply no check.
    """

    try:
        from aelix_coding_agent.cli.config import VERSION
        from aelix_coding_agent.update_check import (
            check_for_update,
            default_fetch,
            is_offline,
        )

        if settings_manager is not None and not settings_manager.get_check_for_updates():
            return None
        if is_offline():
            return None
        return asyncio.create_task(
            asyncio.to_thread(
                check_for_update,
                current_version=VERSION,
                fetch=default_fetch,
                now=time.time(),
            )
        )
    except Exception:  # noqa: BLE001 — never let this keep a user out of the REPL
        return None


async def _commit_update_notice(
    task: asyncio.Task[Any] | None, commit: Callable[[object], None]
) -> None:
    """Say one line if a newer release exists. Say nothing otherwise.

    #124: nothing either when the launch dialog will ask about that release
    (``tui/update_offer.py``) or the user skipped it in that dialog.

    SILENT ON EVERY FAILURE — offline, DNS, timeout, a 404, malformed JSON, an
    unparseable version. Each of those is "no information", and a startup
    complaint about a failed *check* is worse than no check at all. It is also
    silent when the check simply has not finished: the answer is cached for the
    next launch, and holding the REPL for a version number is not a trade worth
    making.
    """

    if task is None:
        return
    try:
        from aelix_coding_agent.update_check import FETCH_TIMEOUT_S

        notice = await _update_check_answer(task, FETCH_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return
    if notice is None:
        return
    try:
        # #124 (ADR-0323): ``None`` when the launch dialog asks about this release
        # instead (``tui/update_offer.start_update_offer``, after the onboarding)
        # or the user skipped it; otherwise the notice line, naming ``aelix --update``
        # where this install can run it, soft-wrapped so a copied command is whole (#386).
        from aelix_coding_agent.tui.update_offer import notice_renderable

        shown = notice_renderable(notice)
        if shown is None:
            return
        commit(shown)
    except Exception:  # noqa: BLE001
        return


def _thinking_display(harness: Any, level: str) -> str:
    """Render ``level`` as the tier ``harness``'s current model receives (#251).

    ``"high"``, or ``"xhigh (max)"`` when the model calls that level something
    else — see :func:`aelix_coding_agent.tui.thinking_picker.thinking_level_display`
    for the rule and what it deliberately leaves bare. Module level, not a
    ``run_tui`` closure, for one reason: every footer test injects its own
    ``thinking_provider``, so a closure would be unreachable from a unit test and
    could be reverted with the suite green.
    """

    from aelix_coding_agent.tui.thinking_picker import thinking_level_display

    return thinking_level_display(getattr(harness, "current_model", None), level)


def _compose_thinking_level(harness: Any) -> str | None:
    """The 🧠 footer segment's provider value: the level plus its tier (#251).

    ``None`` when no level is resolved (headless / partial harness), which the
    producer degrades to ``🧠 off`` — that is the contract, so this must never
    return ``""``.

    FIELD-NAME TRAP: it reads ``harness.state``. ``thinking_picker.py`` reads
    ``harness._state`` for the same value; ``AgentHarness`` carries both.
    """

    state = getattr(harness, "state", None)  # ``getattr(None, …)`` yields None,
    level = getattr(state, "thinking_level", None)  # so ``state`` needs no guard.
    if not level:
        return None
    return _thinking_display(harness, level)


def _active_agent_profile_name(service: AgentProfileService | None) -> str | None:
    profile = service.active if service is not None else None
    return profile.name if profile is not None else None


def _session_refuses_writes(runtime_host: Any, *, at_startup: bool) -> bool:
    """Whether the session this terminal is on **right now** refuses writes.

    #137 — asked once per line, not remembered from startup. ``at_startup`` is
    what ``run_tui`` was told when the process came up; it describes the
    session it *launched* on. ``/fork``, ``/new`` and ``/resume`` each move the
    process onto a different file and take that file's writer lock
    (``agent_session_runtime`` acquires one for every newly published file),
    so the startup answer expires the moment any of them runs.

    Review found ``_input_loop`` refusing on the startup flag, which made the
    refusal's own text a lie: "/fork makes a writable copy of it; /resume and
    /new switch to another session" — all three ran, all three really did hand
    this process a writable, locked file, ``⎇ Forked session`` was printed, and
    the very next prompt was still refused, about a file nobody else had. The
    only way out was to kill aelix and relaunch.

    Read off the STORAGE rather than off the lock, because the storage is what
    refuses: :class:`ReadOnlySessionStorage` *is* the read-only state, and the
    kernel hands one back from ``_resolve_contended_target`` as well, so an
    in-session swap that lands read-only is covered by the same line.

    ``getattr`` for the reason every other optional runtime surface in this
    module is read that way: ``tests/tui/`` drives the loop with duck-typed
    ``FakeRuntime`` doubles that have no session at all. Those keep the answer
    they were given rather than being silently promoted to writable.
    """

    try:
        # Inside the ``try`` from the first read, not just around the call:
        # ``AgentSessionRuntime.session`` is a property that reaches through
        # the harness, and a double's can raise on attribute access alone.
        session = getattr(runtime_host, "session", None)
        get_storage = getattr(session, "get_storage", None)
        if not callable(get_storage):
            return at_startup
        return isinstance(get_storage(), ReadOnlySessionStorage)
    except Exception:  # noqa: BLE001 — a double that raises is not a verdict
        return at_startup


#: #137 — what a ``!`` line or a prompt gets on a read-only session.
_READ_ONLY_REFUSAL = "This session is read-only. Use /fork to make a writable copy."


def _seed_renderer_settings(
    renderer: EventRenderer,
    settings_manager: SettingsManager | None,
    render_width_cap: dict[str, int | None],
) -> None:
    """Load persisted display preferences before the initial transcript replay."""

    if settings_manager is None:
        return
    # Keep the renderer defaults for any unavailable value without losing the
    # other preferences. Model reasoning effort is seeded by cli/entry.py (#286).
    with contextlib.suppress(Exception):
        renderer.hide_thinking = settings_manager.get_hide_thinking_block()
    with contextlib.suppress(Exception):
        renderer.collapse_completed_thinking = (
            settings_manager.get_completed_thinking_display() == "collapsed"
        )
    with contextlib.suppress(Exception):
        renderer.hide_compaction_summary = settings_manager.get_hide_compaction_summary()
    with contextlib.suppress(Exception):
        renderer.tool_card_max_lines = settings_manager.get_tool_card_max_lines()
    with contextlib.suppress(Exception):
        render_width_cap["value"] = settings_manager.get_render_max_width()


def _renderer_has_view(renderer: EventRenderer, tool_name: str) -> bool:
    """#951 verify r2 F1: whether the replay draws an extension's view of
    *tool_name*'s result, which it does before it skips an empty one."""

    lookup = renderer.get_tool_renderer_desc
    if lookup is None or renderer.descriptor_renderer is None:
        return False
    return lookup(tool_name) is not None


async def run_tui(
    runtime_host: AgentSessionRuntime,
    *,
    cwd: str,
    prompt_file_paths: Callable[[], list[str]] | None = None,
    model_registry: ModelRegistry | None = None,
    mcp_manager: McpClientManager | None = None,
    permission_ext: PermissionExtension | None = None,
    permission_posture: PermissionPosture | None = None,
    settings_manager: SettingsManager | None = None,
    save_implicit_trust_after_reload: Callable[[], bool] | None = None,
    auth_storage: AuthStorage | None = None,
    extensions: list[Extension] | None = None,
    extension_errors: list[Any] | None = None,
    agent_service: AgentProfileService | None = None,
    late_route: LateRoute | None = None,
    first_run_login: bool = False,
    chrome: AelixChrome | None = None,
    install_signal_handlers: bool = True,
    read_only: bool = False,
    skill_control: SkillControl | None = None,
    tool_control: ToolControl | None = None,
    extension_control: ExtensionControl | None = None,
    jobs: Any = None,
    agent_control: AgentControl | None = None,
    mcp_control: Any = None,
) -> int:
    """Run the interactive TUI (persistent chrome) until ``/quit`` or EOF.

    :param model_registry: the live :class:`ModelRegistry` (entry.py builds it
        once and threads it here) so ``/model`` can list ``get_available()``.
        ``None`` (e.g. tests) makes ``/model`` fall back to its status print.
        NOTE: it is threaded explicitly because the harness does NOT expose the
        registry — ``AgentHarness`` never sets ``_model_registry`` (W-review 6h₂₆
        CRITICAL: reading it off the harness made the picker always unavailable).
    :param mcp_manager: the live :class:`McpClientManager` (entry.py builds it
        once and threads it here) so ``/mcp`` can report server status. ``None``
        (no servers / tests) makes ``/mcp`` degrade with a committed message.
        Threaded explicitly for the same reason as ``model_registry``: the
        harness does NOT expose the manager (Sprint 6h₂₇, ADR-0155).
    :param permission_ext: the held :class:`PermissionExtension` (entry.py builds
        it once and threads it here) so the TUI can wire the purpose-built
        approval dialog onto it (``approval_runner``). ``None`` (tests) leaves the
        extension on its generic ``ctx.ui.select`` prompt fallback.
    :param permission_posture: the held :class:`PermissionPosture` (entry.py
        builds it once) so shift+tab cycling + the footer badge read/write the
        SAME object the gate consults. ``None`` (tests) disables the badge +
        cycle (no posture to mutate).
    :param settings_manager: the held :class:`SettingsManager` (entry.py
        constructs it once via ``SettingsManager.create``) so ``/settings`` +
        ``/scoped-models`` read/persist the pi-parity settings. ``None`` (tests)
        leaves those commands on their degraded fallback. WP-2 (ADR-0160).
    :param auth_storage: the held :class:`~aelix_ai.oauth.AuthStorage` (entry.py
        builds it once, line ~680, and the ``ModelRegistry`` is created over the
        SAME object) so WP-8 ``/login`` storing a key is visible to model
        resolution immediately. ``None`` (tests) leaves ``/login`` / ``/logout``
        on their degraded fallback. WP-8 (Feature 1).
    :param extensions: the list of :class:`~aelix_coding_agent.extensions.api.
        Extension` objects discovered on the first harness build (entry.py
        threads it; empty when nothing loaded) so WP-8 ``/extension`` can list
        them. ``None`` → an empty list. WP-8 (Feature 3).
    :param extension_errors: the ``LoadExtensionsResult.errors`` from that same
        first discovery pass — the packs that were found and refused (untrusted
        provenance, a capability gate, a manifest that would not bind). Threaded
        so ``/extension`` can show them instead of leaving a rejected pack
        looking uninstalled. ``None`` → an empty list. Issue #126.
    :param agent_service: the held
        :class:`~aelix_coding_agent.agents.service.AgentProfileService` (entry.py
        constructs it over the SAME ``Args`` the harness factory closes over) so
        ``/agents`` can list, render and hot-swap the agent identity. ``None``
        (tests / a host that built no service) leaves ``/agents`` on its
        degraded committed message. Threaded explicitly for the same reason as
        ``model_registry``: the harness does not — and must not — hold it.
        ADR-0196.
    :param late_route: #367 — the process's late-provider rule (entry.py's
        ``late_rule``, ``runtime_bootstrap.LateRoute``). The post-login pick
        below is an automatic model choice: it never lands on a provider an
        extension registered in ``session_start`` after the launch route was
        chosen (the saved settings default can be the refused launch input).
        ``/model`` still can. A prompt on a hold's placeholder is refused with
        the hold's reason rather than the generic unknown-protocol text.
    :param first_run_login: issue #23 — ``True`` when entry.py measured that NO
        provider credential resolves from any auth layer on an interactive,
        real-terminal, non-resuming launch (see
        ``entry.should_offer_first_run_login``, which owns the whole decision).
        Opens the ``/login`` wizard once, right after the banner, before the
        input loop. The verdict is passed in rather than recomputed here because
        it can only be judged after the harness build (extension-registered
        providers land on the registry there) — and because the stdout-TTY arm
        of that predicate is False under a headless test output.
    :param chrome: injectable for tests (headless pipe input + DummyOutput).
    :param install_signal_handlers: pass ``False`` when embedding (tests / a host
        that owns process signals) — mirrors ``run_rpc_mode``.
    :param skill_control: #511 — the session's skill selection (entry.py builds
        it over the skills holder and the held SettingsManager). Wires ``/skill``
        to the on/off panel and lets ``/skill:<name>`` say a skill is off rather
        than "Unknown command". ``None`` (tests) keeps ``/skill`` read-only.
    :param tool_control: #510 — the session's tool selection (entry.py builds it
        over the live harness and the held SettingsManager). Wires ``/tool`` and
        ``/tools`` to the on/off panel; ``None`` (tests) keeps the read-only list.
    :param extension_control: #25 — the session's extension selection (entry.py
        builds it over the latest build's inventory). Makes ``/extension``'s
        Installed tab an on/off panel and ``/reload`` say what changed; ``None``
        (tests) keeps the read-only tab.
    """

    # WP-8 — normalize the optional extensions list to a stable value so the
    # stage-B /extension flow (wired later) reads it without re-guarding None.
    # ``auth_storage`` is a parameter and threads straight into the stage-B
    # /login + /logout flows.
    #
    # #25 (the design's M3): the SAME list objects entry.py's factory refills
    # on every committed build, never a copy — a copy taken here kept showing
    # the launch's set after ``/reload`` loaded another (a broken extension
    # read ``✓`` in /extension).
    extensions = extensions if isinstance(extensions, list) else list(extensions or [])
    extension_errors = (
        extension_errors if isinstance(extension_errors, list) else list(extension_errors or [])
    )

    def _live_extension_shortcuts() -> dict[str, Any]:
        # Issue #20 — LIVE read through the runtime host (never the stale
        # run_tui ``extensions`` snapshot) so a #24 reload's handler swaps
        # reach the chrome's fire-time lookup — the same live-read idiom as
        # CommandDispatchService (``lambda: runtime_host.harness``).
        runner = getattr(runtime_host.harness, "extension_runner", None)
        get = getattr(runner, "get_shortcuts", None) if runner else None
        try:
            # ``callable()`` narrows to a callable returning ``object``, so the
            # result needs naming. The cast states the contract this lookup
            # expects; the except below is what actually handles a pack that
            # does not honour it.
            return cast("dict[str, Any]", get()) if callable(get) else {}
        except Exception:  # noqa: BLE001 — a faulty extension must not break keys
            return {}

    # #25 (Codex F10) — the shortcut keys the chrome binds at its build, once:
    # an extension turned on by ``/reload`` whose keys are not among them is
    # told they bind at the next launch.
    bound_shortcut_keys = frozenset(_live_extension_shortcuts())

    if chrome is not None:
        out_chrome = chrome
    else:
        # Persist input history across sessions (↑/↓ + Ctrl+R) — the chrome
        # already supports it; run_tui just never passed a path before.
        from pathlib import Path as _Path

        from aelix_coding_agent.cli.config import get_agent_dir

        out_chrome = AelixChrome(
            history_path=str(_Path(get_agent_dir()) / "tui_input_history"),
            # Issue #20 — extension keyboard shortcuts join the key bindings
            # (built at chrome construction; built-ins win collisions).
            extension_shortcuts=_live_extension_shortcuts,
            # #775 — Ctrl+B moves a running delegation into a job: bound only
            # while background jobs are on (an extension's ``ctrl+b`` is then
            # skipped, as any built-in collision is).
            detach_key=jobs is not None,
        )
    footer = AelixFooterData(cwd=cwd)

    def _model_id() -> str | None:
        model = getattr(runtime_host.harness, "current_model", None)
        return getattr(model, "id", None) if model is not None else None

    active_agent_profile = functools.partial(_active_agent_profile_name, agent_service)

    def _thinking_level() -> str | None:
        # Live reasoning effort for the 🧠 thinking-level footer segment. Reads
        # ``harness.state.thinking_level`` (the SAME field the /thinking picker,
        # the /settings row, and RPC mutate) live post-hot-swap, same as
        # ``_model_id``, and since #251 pairs it with the tier the CURRENT model
        # receives — the level alone was a lie whenever the model renames it or
        # the adapters clamp it. The composition is module level so a unit test
        # can reach it; see :func:`_compose_thinking_level`.
        return _compose_thinking_level(runtime_host.harness)

    def _steering_mode() -> str | None:
        # Live steering mode from the harness ("one-at-a-time"/"all") so the
        # footer ⏵⏵ segment reflects reality, not a hardcoded placeholder. Falls
        # back to the "one-at-a-time" sentinel (NOT None) when the harness lacks
        # the attribute, so the footer hides the ⏵⏵ segment instead of surfacing
        # a stray "⏵⏵ default" (ADR-0159, review MEDIUM).
        from aelix_coding_agent.tui.context import _DEFAULT_STEERING_MODE

        return getattr(runtime_host.harness, "steering_mode", _DEFAULT_STEERING_MODE)

    def _permission_badge() -> str | None:
        # Live permission posture badge (WP-0, ADR-0157): the held posture's
        # distinct glyph (✎/⏸/⚠/🤖), SGR-coloured by the mode's badge_style
        # (#66 item 6a), or None on DEFAULT so the footer substitutes the neutral
        # ● default. Reads the SAME object shift+tab mutates.
        return _mode_badge_ansi(permission_posture)

    # #66 item 6b — the ❯ prompt colour follows the same posture (single source:
    # MODE_META badge_style; DEFAULT → neutral bold cyan). Wired onto the chrome
    # so ``_ModePrompt`` re-reads it live on every render + shift+tab repaint.
    out_chrome.prompt_style_provider = lambda: _mode_prompt_style(permission_posture)

    # WP-2 (ADR-0160) — the coding-agent-owned statusline store gates which footer
    # segments render. Its defaults are the registry default-enabled ids, so a
    # fresh install is seeded from that set — drop the kwarg and the footer is blank.
    # Built here so the context + the /statusline picker share one store.
    from aelix_coding_agent.tui.footer_segments import default_enabled_ids_from_spec
    from aelix_coding_agent.tui.statusline_store import StatuslineStore

    statusline_store = StatuslineStore(
        default_enabled=default_enabled_ids_from_spec(),
    )

    context = AelixTUIContext(
        out_chrome,
        footer,
        model_provider=_model_id,
        agent_profile_provider=active_agent_profile,
        thinking_provider=_thinking_level,
        mode_provider=_steering_mode,
        pending_provider=lambda: getattr(runtime_host.harness, "pending_message_count", 0),
        permission_badge_provider=_permission_badge,
        cwd=cwd,
        mode="default",
        statusline_store=statusline_store,
    )
    # #596 (ADR-0287) — the input's ``@`` references and shell mode take the live
    # theme's colours, and the footer its ``statusline`` colour, so ``/settings``
    # → Theme recolours them too.
    out_chrome.input_theme = lambda: context.theme
    out_chrome.footer_style_provider = context.footer_style

    # Issue #21 tui_widgets (ADR-0182) — paint manifest-declared widgets through
    # the same ctx.ui path imperative extensions use. Re-applied on every
    # ``_rebind`` (startup, /resume·/fork swaps, #24 /reload — each rebuilds the
    # extension set); ``applied_widgets`` tracks painted keys → placement so a
    # removed plugin's widgets un-paint. Reads the PASSED harness (not
    # ``runtime_host.harness``) so a rebind mid-swap can't read the stale one;
    # never raises — a faulty widget contrib must not break the TUI.
    applied_widgets: dict[str, str] = {}

    def _apply_ext_widgets(harness: AgentHarness) -> None:
        runner = getattr(harness, "extension_runner", None)
        runtime = getattr(harness, "runtime", None)
        pending = tuple(getattr(runtime, "pending_activations", None) or ())
        with contextlib.suppress(Exception):
            apply_manifest_widgets(runner, context, applied_widgets, pending=pending)

    def _apply_ext_themes(harness: AgentHarness) -> None:
        # Issue #21 themes (ADR-0184) — reconcile manifest-contributed themes
        # into the registry so the /settings picker sees them. Registers only
        # (never auto-selects — the user's persisted theme is untouched);
        # wholesale-replaces the registered set so a removed plugin's themes
        # vanish. Never raises (a faulty theme must not break the TUI).
        from aelix_coding_agent.tui.ext_themes import apply_manifest_themes

        runner = getattr(harness, "extension_runner", None)
        runtime = getattr(harness, "runtime", None)
        pending = tuple(getattr(runtime, "pending_activations", None) or ())
        with contextlib.suppress(Exception):
            apply_manifest_themes(runner, pending=pending)

    # WP-2 (ADR-0160) — seed the live theme from the persisted setting so the
    # /settings → Theme choice actually applies on the NEXT launch (not only the
    # session that set it). Without this the context starts on DEFAULT_THEME and
    # the persisted ``theme`` field is write-only across launches. Guarded: an
    # unknown/stale theme name (theme since removed) leaves the default in place.
    if settings_manager is not None:
        with contextlib.suppress(Exception):
            persisted_theme = settings_manager.get_theme()
            if persisted_theme:
                context.set_theme(persisted_theme)  # no-op SetThemeResult on miss

    # Output pump seam: the synchronous renderer queues TAGGED commands; the
    # pump applies them above the chrome in order. Routing the live-tail update
    # through the same queue as committed lines keeps them ordered — otherwise a
    # synchronous tail-clear would race the async (in_terminal) commit flush and
    # the just-finalized text could vanish before it reaches scrollback.
    output_queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
    # #722 (ADR-0293) — background jobs' waker, footer segment and restored
    # line; built below only when the CLI handed over a job service.
    jobs_ui: Any = None

    # #701 (ADR-0292) — while a command Entered mid-turn is open (its task, and
    # the picker or panel it awaits), what it commits goes under the answer
    # being written instead of above it (``_output_pump``'s ``after_stream``).
    mid_turn_state: dict[str, int] = {"open": 0}
    mid_turn_tasks: set[asyncio.Task[None]] = set()

    def _commit(renderable: object) -> None:
        kind = "after_stream" if mid_turn_state["open"] else "commit"
        output_queue.put_nowait((kind, renderable))

    def _stream_commit(renderable: object) -> None:
        output_queue.put_nowait(("commit", renderable))

    def _commit_extension_failures() -> None:
        # #25 (verify V11) — a ``/new``, ``/fork`` or ``/resume`` build that
        # failed to load an extension no longer prints over the input; what
        # failed is said below the new session's banner instead.
        if extension_control is None:
            return
        lines = failure_lines(extension_control.inventory())
        if lines:
            width = terminal_columns(out_chrome, max_width=render_width_cap["value"])
            _commit(_reload_text([("", "Extensions in this session:"), *lines], width))

    def _commit_model_fallback() -> None:
        # #376 — the runtime's ``model_fallback_message`` (pi parity), refreshed
        # by entry.py's harness factory on every build: set when the session
        # just opened could not get back the model it last ran on. ``getattr``:
        # the smokes drive runtimes without the member.
        message = getattr(runtime_host, "model_fallback_message", None)
        if isinstance(message, str) and message:
            _commit(Text(f"Warning: {message}", style="yellow"))

    def _set_tail(ansi: str) -> None:
        output_queue.put_nowait(("tail", ansi))

    # Issue #166 step 4 — the user's ``render_max_width`` CEILING, held in one
    # mutable cell so both width consumers (the streamed text and the approval
    # dialog) read the same live value. ``None`` means "use tui.width's built-in
    # default", which is why the setting can sit unset instead of storing a
    # second copy of that number. Seeded from settings below and re-pushed by
    # ``_apply_live_setting``.
    render_width_cap: dict[str, int | None] = {"value": None}
    # #596 — the input frame stops at the same ceiling as the transcript.
    out_chrome.render_width = lambda: terminal_columns(
        out_chrome, max_width=render_width_cap["value"]
    )

    # Issue #166 — the READER, not a number. ``EventRenderer`` resolves it in
    # ``_new_stream``, which already ran once per assistant message before this
    # change, so the re-measure point existed and was reading an immutable field.
    # A resize therefore takes effect from the next message; scrollback already
    # written is never reflowed, because those bytes belong to the host terminal
    # (``full_screen=False``) — the same guarantee any terminal program gives.
    renderer = EventRenderer(
        commit=_stream_commit,
        set_tail=_set_tail,
        width=lambda: terminal_columns(out_chrome, max_width=render_width_cap["value"]),
    )

    # #596 (ADR-0287) — every ``!`` command, from Enter to the transcript and the
    # model. Its pending area goes through the output queue like the stream
    # tail, so a block leaves it in the same frame it lands in the transcript.
    # #668 — the queued steering and follow-up lines share the area, above the
    # blocks: they reach the transcript first, at the turn's next boundary. The
    # lines draw the whole area (``QueuedMessages.compose``), so a block that
    # changes redraws it through them.
    shell_lane = ShellLane(
        busy=lambda: out_chrome.running,
        current_harness=lambda: runtime_host.harness,
        commit=_commit,
        show=lambda _rows: queued_lines.redraw(),
        theme=lambda: context.theme,
        width=lambda: terminal_columns(out_chrome, max_width=render_width_cap["value"]),
        output_text=renderer.user_bash_output,
    )
    queued_lines = QueuedMessages(
        current_harness=lambda: runtime_host.harness,
        commit_echo=lambda kind, text: _commit(
            render_user_message(text, kind=kind, width=renderer.render_width())
        ),
        show=lambda rows, spacer, hint: output_queue.put_nowait(("pending", (rows, spacer, hint))),
        width=lambda: terminal_columns(out_chrome, max_width=render_width_cap["value"]),
        blocks=shell_lane,
        text_above=getattr(out_chrome, "text_above_pending", None),
    )
    out_chrome.busy_provider = shell_lane.busy
    out_chrome.shell_running = shell_lane.running
    out_chrome.stopped_provider = lambda: isinstance(getattr(runtime_host, "stopped", None), str)
    shell_tasks: set[asyncio.Task[None]] = set()

    def _render_custom_message(msg: Any) -> object | None:
        # Issue #62 (ADR-0183) — pi CustomMessageComponent parity: look up the
        # first-wins extension renderer by custom_type LIVE through the
        # runtime host (reload-safe, the get_shortcuts idiom), call it
        # ``(message, MessageRenderOptions, theme)``, and snapshot the
        # returned Component to lines. None / a raise → None → the
        # EventRenderer's default rendering (pi swallows renderer errors the
        # same way, custom-message.ts:68-70).
        try:
            runner = getattr(runtime_host.harness, "extension_runner", None)
            get = getattr(runner, "get_message_renderer", None) if runner else None
            renderer_fn = (
                cast("Callable[..., Any] | None", get(getattr(msg, "custom_type", "") or ""))
                if callable(get)
                else None
            )
            if renderer_fn is None:
                return None
            options = MessageRenderOptions(expanded=context.get_tools_expanded())
            component = renderer_fn(msg, options, context.theme)
            if component is None:
                return None
            return component_to_text(component, _RENDER_WIDTH)
        except Exception:  # noqa: BLE001 — a faulty extension renderer must not
            # break replay; fall through to the default rendering. This is
            # where the REAL extension exception is caught (the EventRenderer
            # hook then just sees None), so the ADR-0181 log-on-skip diagnostic
            # must fire HERE at DEBUG, not in render.py's dead except (issue #62
            # review: the render-layer log never runs for the wired path).
            _log.debug(
                "custom-message renderer failed for %r; using default rendering",
                getattr(msg, "custom_type", None),
                exc_info=True,
            )
            return None

    renderer.render_custom_message = _render_custom_message

    async def _display_branch(session: Any) -> transcript_view_mod.Branch:
        # Issue #62 (ADR-0183) — replay reads the DISPLAY tier (rich custom
        # messages, custom_type intact) when the session exposes get_branch.
        # The real ``Session`` ALWAYS defines get_branch (session.py), so every
        # production resume/fork/reload takes this branch; the degrade below
        # only fires for the test-fake sessions that stub build_context alone.
        # Degrade caveat (issue #62 review): build_context has already
        # flattened custom_message entries to UserMessages, so the degrade path
        # loses BOTH the custom-renderer dispatch AND the display gate — a
        # display=False custom would re-echo as a user line. This cannot happen
        # for a real session (always the display tier) and the fakes carry no
        # custom messages, so it is a latent-only gap, documented not guarded.
        # #951: only the messages the replay draws, and which branch they are.
        get_branch = getattr(session, "get_branch", None)
        if callable(get_branch):
            entries = await cast("Awaitable[Any]", get_branch())
            messages = build_display_messages(entries)
            ids = tuple(getattr(e, "id", None) for e in select_display_entries(entries))
        else:
            messages, ids = (await session.build_context()).messages, ()
        has_view = functools.partial(_renderer_has_view, renderer)
        drawn = [m for m in messages if transcript_view_mod.draws(m, has_view)]
        return transcript_view_mod.Branch(drawn, transcript_view_mod.session_key(session), ids)

    # #951 (ADR-0328) — every repaint of a loaded session goes through
    # ``transcript.show``: the newest messages (as many as ``resumeTranscript``
    # asks for), under one line naming the earlier ones, one commit per chunk.
    # ``transcript.view`` is what the last one put on screen, which ``/history``
    # reads to know how many earlier messages it can add.
    transcript = transcript_view_mod.Transcript(
        renderer=renderer, commit=_commit, load=_display_branch, settings=settings_manager
    )

    _seed_renderer_settings(renderer, settings_manager, render_width_cap)

    # WP-8 (Feature 2) — the TUI-side session activity tracker. The harness
    # SessionStats carries no per-tool success/failure split, no per-model
    # breakdown, and no wall-clock timing, so the tracker observes the agent event
    # stream to fill that gap for the /stats dashboard. ``model_provider=_model_id``
    # supplies the live model id for message_end events that omit it. Fed at the
    # TOP of _on_agent_event (before the renderer) and reset on _rebind.
    tracker = SessionActivityTracker(model_provider=_model_id)

    async def _seed_tracker_from_session() -> None:
        """Carry a resumed session's turns + active time into the live tracker.

        The tracker only ever counted THIS process, so a ``--continue`` (or an
        in-session ``/resume``) read Turns 0 / Active time 0s while the tokens and
        message counts #122 restored read correctly. ``get_branch`` is the same
        source ``build_context`` reads, so the baseline describes exactly the
        transcript the user is looking at.

        Called only from ``_rebind``, which covers BOTH insertion points: startup
        runs an initial ``_rebind`` once the harness is bootstrapped, and every
        later swap goes through the same callback. Seeding here as well would be
        undone anyway — ``_rebind`` resets the tracker before it seeds.

        Best-effort: a session that cannot be read leaves the baseline at zero
        rather than breaking the launch.
        """

        try:
            session = runtime_host.session
            if session is None:  # --no-session, or an embedder without one
                return
            tracker.seed_resumed(derive_resumed_activity(await session.get_branch()))
        except Exception:  # noqa: BLE001 — /stats must never block a launch
            return

    # WP-8 D3 (ADR-0168) — cross-session /stats history. The tracker above is
    # live-only (reset on swap, lost on exit); this store persists a cumulative
    # snapshot row per turn under get_agent_dir()/stats-history.jsonl so the
    # /stats History tab renders per-project / token-trend / hour-heatmap views
    # across sessions. Pruned ONCE here so the file can't grow without bound.
    from aelix_coding_agent.tui.stats_history import StatsHistoryStore

    history_store = StatsHistoryStore()
    history_store.prune(_HISTORY_MAX_RECORDS)

    # Sprint 6h₁₂a (ADR-0110) — first-party command core. The registry is static
    # for the session; the context carries the live chrome/harness/commit/cwd so
    # handlers (e.g. /help) can act on the running TUI.
    commands = list(BUILTIN_COMMANDS)

    def _set_mode(mode: str) -> None:
        # Reflect a /mode switch in the live footer ⏵⏵ segment (Sprint 6h₁₂d).
        context._mode = mode
        context._refresh_footer()

    async def _resume_session() -> None:
        # Sprint 6h₁₄b (ADR-0122) — /resume: list cwd sessions → picker →
        # in-process switch_session hot-swap → transcript replay. The runtime's
        # rebind callback (set_rebind_session → _rebind) re-subscribes the
        # EventRenderer to the new harness automatically, so we only drive the
        # picker + the repaint here.
        from aelix_agent_core.session.jsonl_repo import JsonlSessionListOptions

        # Guard: never swap a live harness mid-generation. /resume is dispatched
        # from the serialized _input_loop (blocked at ``await harness.prompt()``
        # during a turn, so it can't reach here mid-turn) and a "/resume" typed
        # while running is routed to steer() as a message, not a command — so this
        # is belt-and-braces, but explicit (W-review M3).
        if out_chrome.running:
            _commit(Text("Can't resume while a turn is running.", style="yellow"))
            return
        # ``_repo`` is a private attr of the runtime host (no public accessor on
        # AgentSessionRuntime, which is protected core); same-codebase coupling,
        # degrades to a message if it's ever renamed/absent (W-review L1).
        repo = getattr(runtime_host, "_repo", None)
        if repo is None:
            _commit(Text("Resume is unavailable (no session repo).", style="yellow"))
            return
        try:
            sessions = await repo.list(JsonlSessionListOptions(cwd=cwd))
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ could not list sessions: {exc}", style="bold red"))
            return
        current_file = getattr(runtime_host.session, "session_file", None)
        # NEWEST-USED FIRST, matching the age each row displays. ``repo.list``
        # orders by ``created_at``, a different fact from the one the label states,
        # and shared with the startup menu so the two pickers cannot disagree about
        # which session is the most recent. #754: and only those ``-c`` would open.
        choices = by_recent_activity(with_conversation(without_file(sessions, current_file)))
        if not choices:
            _commit(Text("No other sessions to resume in this folder.", style="yellow"))
            return
        # Build a label→metadata map. ``select`` returns the chosen LABEL, not its
        # index, so the labels have to be unique. They collide far more often now
        # that they carry the first user message — four of this repo's sessions
        # open with the same sentence on the same day — so a collision is broken
        # with the session's short id, which is the thing that actually
        # distinguishes them, rather than the old repeated " ·" padding.
        now = time.time()
        # BOUNDED BY THE FRAME THAT WILL DRAW IT, not by the terminal. The first
        # version read ``terminal_columns(...) - 6`` alone, and ``_picker_frame``
        # clamps its rule to ``_PICK_MAX_WIDTH``: measured, a 120-column terminal
        # produced 114-cell rows inside a 78-cell rule, so the session list hung
        # 36 columns past the coloured boundary this same branch added to make
        # that boundary visible. The row must never be wider than the rule.
        label_width = min(
            terminal_columns(out_chrome, max_width=render_width_cap["value"]) - 6,
            # MINUS THE ROW PREFIX. ``select`` renders each option as ``▸ <label>``
            # or two spaces plus the label, and sizes the frame from
            # ``_visible_len(option) + 2`` — then ``_picker_frame`` clamps the rule
            # to ``_PICK_MAX_WIDTH``. A label AT that cap therefore produces an
            # 80-cell body row inside a 78-cell rule. Measured: 2 cells of
            # overhang, which is what was left after the first fix took 36 off.
            _PICK_MAX_WIDTH - 2,
        )
        labels: list[str] = []
        by_label: dict[str, object] = {}
        for meta in choices:
            # THE DISAMBIGUATOR IS BUDGETED AND SANITISED, like the label it joins.
            # ``short_field`` is what ``session_labels`` puts every header-derived
            # field through; a raw ``[:8]`` here would have been the one term on
            # this row that keeps its control bytes — and the picker BODY is not
            # sanitised, because those rows are normally this module's own styling.
            # What it costs comes out of the LABEL rather than off the end, since
            # the row is already sized to sit exactly inside the rule.
            #
            # IN CELLS ON BOTH SIDES. Reserving ``len(suffix)`` against a budget
            # measured in cells came up four short for a CJK id — ``short_field``
            # caps at 8 CELLS, and four wide characters are 8 cells but four
            # characters — so two sessions with Hangul ids drew an 82-cell row
            # inside the 78-cell rule. ``jsonl_repo`` validates an id only as a
            # non-empty ``str``, so its shape is the same untrusted input
            # ``short_field`` exists for.
            #
            # AND THE LAST RESORT IS NUMBERED, NOT PADDED. Eight cells of id are
            # not unique: two ids sharing a prefix collide again, and IDENTICAL
            # ids are what ``cp session.jsonl session.backup.jsonl`` and every sync
            # tool produce — ``jsonl_repo`` does not reject them. The old fallback
            # appended ``" ·"`` in an UNBUDGETED loop, so the row grew straight
            # past the rule (MEASURED: four same-id sessions gave 82 cells against
            # 78, forty gave 154), and the rows it produced differed only by
            # trailing punctuation — the very padding the label format replaced.
            # That loop is main's, and it took ~26 duplicates to overrun there;
            # this branch's fuller label is what made the FIRST extra duplicate do
            # it. An ordinal is bounded by the same budget as every other attempt,
            # and it says which copy it is.
            short = short_field(getattr(meta, "id", "") or "", 8)
            attempt = 1
            while True:
                if attempt == 1:
                    suffix = ""
                elif attempt == 2:
                    suffix = f"  ({short})"
                else:
                    suffix = f"  ({short} #{attempt - 1})"
                room = max(20, label_width - get_cwidth(suffix))
                label = f"{_format_session_choice(meta, now, width=room)}{suffix}"
                if label not in by_label:
                    break
                attempt += 1
            labels.append(label)
            by_label[label] = meta
        # #952 (ADR-0329): ^X archives the highlighted session and ^D moves it to
        # the trash, each after a question; the row leaves ``labels`` and
        # ``choices`` together, so ``detail`` below keeps indexing the right one.
        row_actions = session_row_actions(choices, labels)
        # ``detail`` is evaluated per RENDER for the highlighted row only, so the
        # last-message tail read costs nothing for the rows the user scrolls past.
        chosen = await context.select(
            "Resume session",
            labels,
            detail=lambda index: session_detail_lines(
                choices[index], width=max(20, label_width)
            ),
            own=True,  # aelix's own picker: #399's pre-paint hold is not for it
            actions=row_actions,
        )
        row_actions.report(_commit)
        if not chosen:
            return  # Esc / cancelled
        meta = by_label.get(chosen)
        if meta is None:
            return
        try:
            result = await runtime_host.switch_session(getattr(meta, "path", ""))
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ resume failed: {exc}", style="bold red"))
            return
        if getattr(result, "cancelled", False):
            _commit(Text("Resume cancelled by an extension.", style="yellow"))
            return
        # Repaint (pi renderCurrentSessionState parity): clear scrollback, then
        # replay the loaded session's transcript above the chrome. Build from the
        # PERSISTED branch via ``Session.build_context()`` (the in-memory
        # harness._state.messages is empty right after a switch — rebuilt lazily
        # on the next turn); this is the same path /compact reuses.
        out_chrome.clear()
        await transcript.show(runtime_host.session)
        _commit(transcript_view_mod.resumed_line(transcript.view))
        _commit_model_fallback()
        _commit_extension_failures()
        context._refresh_footer()

    async def _new_session() -> None:
        # Sprint 6h₁₅ (ADR-0123) — /new: start a fresh session in-process. Mirror
        # of _resume_session's swap (the rebind seam re-subscribes the renderer +
        # refreshes command_ctx.harness), but with no picker and no replay (the
        # new session is empty) — just clear + a fresh banner.
        if out_chrome.running:
            _commit(Text("Can't start a new session while a turn is running.", style="yellow"))
            return
        try:
            result = await runtime_host.new_session()
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ new session failed: {exc}", style="bold red"))
            return
        if getattr(result, "cancelled", False):
            _commit(Text("New session cancelled by an extension.", style="yellow"))
            return
        out_chrome.clear()
        await transcript.cleared(runtime_host.session)
        _commit(
            _build_banner(
                runtime_host.harness,
                cwd,
                prompt_file_paths=prompt_file_paths() if prompt_file_paths is not None else None,
            )
        )
        _commit_extension_failures()
        context._refresh_footer()

    async def _replay_after_swap(banner: str) -> None:
        """Common post-swap repaint (Sprint 6h₂₁): clear + replay persisted
        transcript + status + footer. The runtime's rebind seam already
        re-subscribed the renderer + refreshed ``command_ctx.harness``."""

        out_chrome.clear()
        await transcript.show(runtime_host.session)
        _commit(Text(banner, style="green"))
        _commit_model_fallback()
        _commit_extension_failures()
        context._refresh_footer()

    async def _import_session(path: str) -> None:
        # Sprint 6h₂₁ (ADR-0129) — /import: copy a JSONL file into the local
        # sessions root and swap to it. Pi parity:
        # ``AgentSessionRuntime.import_from_jsonl`` (``agent-session-runtime.ts:329-364``)
        # which Aelix already exposes; this is the TUI consumer.
        if out_chrome.running:
            _commit(Text("Can't import while a turn is running.", style="yellow"))
            return
        # W-review MEDIUM-1: ``import_from_jsonl`` requires a cwd (either the
        # explicit override or the current session's). With no session bound,
        # the runtime raises ``RuntimeError("import_from_jsonl requires a cwd …")``
        # — gate here so the user sees the same friendly yellow degrade as the
        # other three closures instead of a raw runtime-internals string.
        if runtime_host.session is None:
            _commit(Text("Import is unavailable (no session).", style="yellow"))
            return
        try:
            result = await runtime_host.import_from_jsonl(path)
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ import failed: {exc}", style="bold red"))
            return
        if getattr(result, "cancelled", False):
            _commit(Text("Import cancelled by an extension.", style="yellow"))
            return
        await _replay_after_swap(f"↻ Imported session from {path}")

    async def _fork_session() -> None:
        # Sprint 6h₂₁ (ADR-0129) — /fork: cut the session before the most
        # recent user message. Pi parity:
        # ``AgentSessionRuntime.fork(entry_id, position="before")`` (``:262-280``)
        # — Aelix already exposes the user-message walk + ``position="before"``
        # branch + the ``Invalid entry ID for forking`` raise.
        if out_chrome.running:
            _commit(Text("Can't fork while a turn is running.", style="yellow"))
            return
        session = runtime_host.session
        if session is None:
            _commit(Text("Fork is unavailable (no session).", style="yellow"))
            return
        try:
            entries = await session.get_entries()
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ fork failed: {exc}", style="bold red"))
            return
        # Walk newest-first; find the most recent ``message`` entry with a
        # user-role message — the only entry shape ``runtime.fork`` accepts on
        # ``position="before"`` (Pi parity ``:268-273``).
        target_id: str | None = None
        for entry in reversed(entries):
            if getattr(entry, "type", None) != "message":
                continue
            message = getattr(entry, "message", None)
            if message is None or getattr(message, "role", None) != "user":
                continue
            target_id = getattr(entry, "id", None)
            if target_id:
                break
        if target_id is None:
            _commit(Text("No user message to fork before.", style="yellow"))
            return
        try:
            result = await runtime_host.fork(target_id, position="before")
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ fork failed: {exc}", style="bold red"))
            return
        if getattr(result, "cancelled", False):
            _commit(Text("Fork cancelled by an extension.", style="yellow"))
            return
        await _replay_after_swap("⎇ Forked session (cut before last user message)")

    async def _clone_session() -> None:
        # Sprint 6h₂₁ (ADR-0129) — /clone: copy the entire session into a new
        # file (no truncation). Pi parity: ``runtime.fork(leaf_id, position="at")``
        # — ``position="at"`` keeps the leaf itself and every ancestor entry in
        # the new session (``agent-session-runtime.ts:255-261, 282-296``).
        if out_chrome.running:
            _commit(Text("Can't clone while a turn is running.", style="yellow"))
            return
        session = runtime_host.session
        if session is None:
            _commit(Text("Clone is unavailable (no session).", style="yellow"))
            return
        # ``Session.get_leaf_id`` is the public accessor for the session tip
        # (Pi parity ``Session.get_leaf_id`` ``session.py:158``); degrades
        # silently when the session has no entries yet.
        # #413 — a session with no user or assistant message yet is refused
        # too, as before #413, when such a session had no entry and so no leaf:
        # its start record now gives it one. pi refuses it on disk ("This
        # session has not been saved yet", ``agent-session-runtime.ts:312-313``;
        # its file waits for ``_hasConversation``); the RPC twin is
        # ``rpc_mode._has_conversation``.
        try:
            leaf_id = await session.get_leaf_id()
            has_conversation = any(
                entry.type == "message"
                and getattr(entry.message, "role", None) in ("user", "assistant")
                for entry in await session.get_branch()  # #654: what a clone would hold
            )
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ clone failed: {exc}", style="bold red"))
            return
        if not leaf_id or not has_conversation:
            _commit(Text("Nothing to clone (session is empty).", style="yellow"))
            return
        try:
            result = await runtime_host.fork(leaf_id, position="at")
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ clone failed: {exc}", style="bold red"))
            return
        if getattr(result, "cancelled", False):
            _commit(Text("Clone cancelled by an extension.", style="yellow"))
            return
        await _replay_after_swap("⎇ Cloned session (full transcript)")

    async def _tree_action() -> None:
        # Sprint 6h₂₁ (ADR-0129) — /tree: render the session lineage by walking
        # ``parent_session_path`` recursively. Each ancestor is loaded via the
        # repo seam so per-cwd lineage with cross-cwd ``parent_session_path``
        # round-trips. Defensive: a broken ancestor breaks the chain at that
        # row (no recurse-into-missing-file), never the REPL.
        session = runtime_host.session
        if session is None:
            _commit(Text("Tree is unavailable (no session).", style="yellow"))
            return
        fs = getattr(runtime_host, "_fs", None)
        if fs is None:
            _commit(Text("Tree is unavailable (no fs).", style="yellow"))
            return
        try:
            meta = await session.get_metadata()
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(Text(f"✖ tree failed: {exc}", style="bold red"))
            return
        # Build the ancestor chain (current → root). Cap the walk so a circular
        # ``parent_session_path`` (corrupted file) can't loop forever.
        chain: list[object] = [meta]
        seen_paths: set[str] = {str(getattr(meta, "path", ""))}
        cursor: object = meta
        for _ in range(64):
            parent_path = getattr(cursor, "parent_session_path", None)
            if not parent_path or parent_path in seen_paths:
                break
            seen_paths.add(parent_path)
            try:
                parent_meta = await load_jsonl_session_metadata(fs, parent_path)
            except Exception:
                # Broken / missing ancestor: stop the walk, record nothing more.
                break
            chain.append(parent_meta)
            cursor = parent_meta
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold cyan", no_wrap=True)
        table.add_column(style="white", overflow="fold")
        for depth, ancestor in enumerate(chain):
            marker = "●" if depth == 0 else "↳"
            short_id = (getattr(ancestor, "id", "") or "")[:8]
            created = (getattr(ancestor, "created_at", "") or "").replace("T", " ")[:16]
            path = str(getattr(ancestor, "path", ""))
            label = " · ".join(p for p in (created, short_id) if p) or short_id or "session"
            table.add_row(f"{marker} {label}", path)
        _commit(Panel(table, title="Session lineage", box=ROUNDED, border_style="cyan"))

    async def _settings_theme_action() -> None:
        # /settings → Theme: sub-select over the registered theme names → apply
        # live (context.set_theme repaints the footer + chrome) AND persist
        # (sm.set_theme). The select round-trips losslessly (names are unique).
        if settings_manager is None:
            return
        from aelix_coding_agent.tui import themes as theme_registry

        # Issue #21 themes (ADR-0184) — include manifest-contributed themes,
        # not only the built-in THEMES dict, so a plugin theme is selectable.
        names = theme_registry.all_theme_names()
        if not names:
            return
        current = settings_manager.get_theme() or "default"
        labels = [f"✱ {n}" if n == current else f"  {n}" for n in names]
        chosen = await context.select("Theme", labels, own=True)
        if not chosen:
            return
        try:
            idx = labels.index(chosen)
        except ValueError:
            return
        name = names[idx]
        result = context.set_theme(name)  # live repaint
        if not getattr(result, "success", True):
            _commit(Text(f"✖ {getattr(result, 'error', 'theme')}", style="bold red"))
            return
        settings_manager.set_theme(name)  # persist (global scope)
        await settings_manager.flush()
        _commit(Text(f"theme → {name}", style="green"))
        context._refresh_footer()

    async def _settings_default_model_action() -> None:
        # /settings → Default model: reuse the rich /model picker to switch the
        # live session, then persist the new (provider, model) as the default.
        if settings_manager is None:
            return
        # Capture the (provider, id) BEFORE the picker so we only persist when the
        # user actually CHOSE a different model. Opening the picker and Esc'ing
        # must NOT silently pin the current model as the persisted default
        # (W-review LOW): the picker no-ops on Esc, leaving current_model
        # unchanged, so an unconditional write would mislead the user.
        before = getattr(runtime_host.harness, "current_model", None)
        before_key = (getattr(before, "provider", None), getattr(before, "id", None))
        await _open_model_picker()  # live: switches harness.current_model
        model = getattr(runtime_host.harness, "current_model", None)
        model_id = getattr(model, "id", None)
        provider = getattr(model, "provider", None)
        if not (model_id and provider):
            return
        if (provider, model_id) == before_key:
            return  # picker cancelled / same model — nothing to persist
        # ``run_model_picker`` (reached via ``_open_model_picker`` above, which
        # threads ``settings_manager``) ALREADY persisted (provider, model_id) +
        # flushed as the default — so do NOT write/flush a second time here. Just
        # confirm it in the /settings context (the picker's own "model → X" line
        # doesn't say it was pinned as the default).
        _commit(Text(f"default model → {model_id} (persisted)", style="green"))

    async def _settings_thinking_action() -> None:
        # /settings → Thinking level: cycle the live model's supported levels
        # (model-aware, session) AND persist the new level as the default.
        if settings_manager is None:
            return
        try:
            new_level = await runtime_host.harness.cycle_thinking_level()  # live
        except Exception:
            # #559 — a ``thinking_level_select`` handler that raises does so after
            # the level was replaced, and stops the bus before this TUI's own
            # repaint (an extension's handler precedes it). Measured: a refused
            # second cycle left ``🧠 minimal`` above a request sent at ``low``.
            # Repaint, then let ``/settings`` report the failure as before.
            _repaint_footer_for_model_in_force()
            raise
        if new_level is None:
            _commit(Text("This model has no thinking levels to cycle.", style="yellow"))
            return
        # ``cycle_thinking_level`` returns ``str``; it rotates through
        # ``get_supported_thinking_levels`` for the current model, whose values
        # are a SUBSET of the settings ``ThinkingLevel`` literal, so the cast is
        # sound at every call site that can reach here.
        settings_manager.set_default_thinking_level(
            cast("ThinkingLevel", new_level)
        )  # persist default
        await settings_manager.flush()
        _commit(
            # #701 — from ``/settings`` opened mid-turn, it says when it applies.
            setter_line(
                # #251 — same helper as the footer: this line is printed and the
                # footer repainted inside one action, so naming different tiers
                # here would contradict the row below it. The ROW's own value
                # (``get_default_thinking_level``) stays bare — it is the stored
                # default, which no model owns (ADR-0125).
                f"thinking level → {_thinking_display(runtime_host.harness, new_level)}"
                " (persisted as default)",
            )
        )
        # Repaint so the OPTIONAL 🧠 thinking-level footer segment reflects the
        # cycled level immediately (same freshness reason as _open_thinking_picker).
        context._refresh_footer()

    async def _apply_live_setting(key: str, value: object) -> None:
        # Mirror a persisted dual-write row onto the LIVE session — except the
        # four PULL rows, ``respect_gitignore``, ``enable_skill_commands``,
        # ``check_model_catalog`` and ``resume_transcript``, whose branches are
        # documented no-ops; see below.
        # The persist half already ran in apply_setting; this is the in-session
        # half so the change takes effect this run (not only next launch). Steering/follow-up
        # write the harness (no persist of their own); hide-thinking writes the
        # renderer flag (live, not persisted by the renderer).
        harness = runtime_host.harness
        with contextlib.suppress(Exception):
            if key == "steering_mode":
                harness.set_steering_mode(str(value))
                context._refresh_footer()  # footer ⏵⏵ reads the live value
            elif key == "follow_up_mode":
                harness.set_follow_up_mode(str(value))
            elif key == "hide_thinking_block":
                renderer.hide_thinking = bool(value)
            elif key == "completed_thinking_display":
                renderer.collapse_completed_thinking = value == "collapsed"
            elif key == "hide_compaction_summary":
                renderer.hide_compaction_summary = bool(value)
            elif key == "tool_card_max_lines":
                # render.py reads ``renderer.tool_card_max_lines`` fresh on every
                # card, so mirroring the persisted value here makes the new cap
                # take effect on the NEXT tool card this session (not only next
                # launch). ``value`` is the clamped string apply_setting re-read.
                renderer.tool_card_max_lines = int(str(value))
            elif key == "render_max_width":
                # Both width readers resolve this cell per render / per message,
                # so a new ceiling applies to the next assistant message and the
                # next approval prompt without a restart.
                render_width_cap["value"] = int(str(value))
            elif key == "respect_gitignore":
                # Nothing to mirror: the completer re-reads the setting through
                # ``_respect_gitignore`` on every enumeration and its tree cache
                # is keyed by the flag, so the flip is already live. The branch
                # exists so the absence is a decision, not an omission.
                pass
            elif key == "enable_skill_commands":
                # Same shape (#244): ``_input_loop`` reads the gate inside its
                # per-turn ``while`` body and hands it to
                # ``expand_resource_command``, off THIS SettingsManager, so the
                # flip is already live at the next line typed. Nothing is bound
                # to a name that could be mirrored. Pass-only for the same
                # reason as above — the absence would otherwise read as an
                # omission, and until #244 the classifier in
                # tests/tui/test_settings_rows.py could not tell the two apart.
                pass
            elif key == "check_model_catalog":
                # #609 — PULL as well: each automatic catalog trigger asks
                # ``auto_refresh_allowed`` off this SettingsManager when it fires.
                pass
            elif key == "resume_transcript":
                # #951 — PULL: every transcript repaint (``transcript.show``)
                # reads ``get_resume_transcript`` off this SettingsManager.
                pass

    async def _open_settings() -> None:
        # ImplConsumers (ADR-0161) — /settings: an expanded select over the
        # SettingsManager-backed rows (build_settings_rows). Picking a row
        # toggles (bool) / cycles (enum) / inputs (int) / delegates (action) the
        # setting via the held SettingsManager (persist) + the live session
        # (dual-write) where supported. Loops until Esc so several settings can be
        # changed in one open (pi parity). Sprint 6h₁₇ (ADR-0125) shipped a 4-row
        # subset; this grows it to ~16 via the SettingsManager seam.
        from aelix_coding_agent.tui.extension_settings import (
            apply_extension_setting,
            extension_settings_rows,
        )
        from aelix_coding_agent.tui.settings_rows import (
            apply_setting,
            build_settings_rows,
        )

        if settings_manager is None:
            # Degraded fallback: no SettingsManager threaded (older entrypoint /
            # tests). Surface honestly rather than presenting an inert menu.
            # run_tui always threads it, so this is belt-and-braces.
            _commit(
                Text(
                    "Settings are unavailable (no settings manager wired).",
                    style="yellow",
                )
            )
            return

        # Delegated live flows keyed by the action row key.
        actions: dict[str, Callable[[], object]] = {
            "theme": _settings_theme_action,
            "default_model": _settings_default_model_action,
            "thinking_level": _settings_thinking_action,
        }

        # Sprint 6h₃₀ (ADR-0163) — remember the highlighted row across re-opens so
        # returning from a sub-flow (e.g. the /model picker launched by the
        # "Default model" row) keeps the cursor on that row instead of snapping
        # back to the top. ``select(initial_index=...)`` restores it each pass.
        cursor_idx = 0
        while True:
            rows = build_settings_rows(settings_manager)
            # Read the current runner on every pass; reload must not retain old callbacks.
            runner = getattr(runtime_host.harness, "extension_runner", None)
            get_settings = getattr(runner, "get_settings", None)
            try:
                contributions = (
                    cast("dict[str, Any]", get_settings()) if callable(get_settings) else {}
                )
            except Exception:
                contributions = {}
            rows.extend(extension_settings_rows(contributions, rows))
            # Pi screenshot parity: pad the label column so values line up.
            width = max(len(r.label) for r in rows) + 2
            displayed_values = [r.read(settings_manager) for r in rows]
            labels = [
                f"{r.label.ljust(width)}{value}"
                for r, value in zip(rows, displayed_values, strict=True)
            ]
            cursor_idx = max(0, min(cursor_idx, len(labels) - 1))
            # Bind ``rows`` via a default arg so the per-highlight detail closure
            # references THIS iteration's rows (ruff B023 — the loop rebuilds rows
            # each pass; the lambda is consumed synchronously within the same pass
            # but the explicit bind documents + guarantees it).
            choice = await context.select(
                "Settings — select to change (Esc to close)",
                labels,
                # #946 — the help wrapped to the picker, not one row the
                # terminal's edge cuts: a setting's description is a sentence
                # or three, and its last words say when the change applies.
                detail=lambda i, _rows=rows: wrap_cells(
                    _rows[i].help,
                    terminal_columns(context.chrome, max_width=render_width_cap["value"]) - 4,
                ),
                initial_index=cursor_idx,
                own=True,
            )
            if not choice:
                return  # Esc closes the menu
            # Lossless exact-label index recovery (the label list IS the option
            # set we passed in) — no startswith prefix scan (W-review 6h₂₄ M-1).
            try:
                row_idx = labels.index(choice)
            except ValueError:
                _commit(Text(f"✖ settings: unknown row {choice!r}", style="bold red"))
                continue
            cursor_idx = row_idx  # keep the cursor here on the next re-open
            row = rows[row_idx]

            # int rows: collect the new value via an input dialog first.
            int_value: int | None = None
            if row.kind == "int":
                lo, hi = row.int_range or (0, 0)
                raw = await context.input(f"{row.label} ({lo}-{hi})")
                if raw is None or not raw.strip():
                    continue  # cancelled / empty — no change
                try:
                    int_value = int(raw.strip())
                except ValueError:
                    _commit(
                        Text(
                            f"✖ {row.label}: not a number ({raw!r})",
                            style="bold red",
                        )
                    )
                    continue

            if row.extension_setting is not None:
                result = await apply_extension_setting(
                    row, displayed_value=displayed_values[row_idx], int_value=int_value
                )
            else:
                result = apply_setting(row, settings_manager, int_value=int_value)
            if result.kind == "delegate":
                action = actions.get(row.key)
                if action is not None:
                    await action()  # type: ignore[misc]
                continue
            # Flush BEFORE the error branch (#244 review): a bool row whose
            # project file overrides the key still WROTE the global cell, and
            # ``_save()`` only ENQUEUES — the setter docstrings
            # (``set_respect_gitignore``, ``set_features_agents``) say the caller
            # must await ``flush()``. Skipping it on the red path left a real
            # write pending behind a line that says nothing changed.
            await settings_manager.flush()
            if result.kind == "error":
                _commit(Text(f"✖ {result.message}", style="bold red"))
                continue
            # ok: persisted — mirror live (dual-write) + commit.
            if result.live is not None:
                live_key, live_value = result.live
                await _apply_live_setting(live_key, live_value)
            _commit(Text(result.message, style="green"))

    async def _open_scoped_models() -> None:
        # ImplConsumers (ADR-0161) — /scoped-models: a multi-checkbox picker over
        # the auth-filtered catalog (ModelRegistry.get_available) that reads/writes
        # the enabled_models allow-list via the held SettingsManager (global scope,
        # pi parity). The flow lives in scoped_models.run_scoped_models (DI so it
        # is unit-testable without the prompt-toolkit app); this wires the live
        # registry + settings manager + multiselect + commit into it.
        from aelix_coding_agent.tui.scoped_models import run_scoped_models

        await run_scoped_models(
            registry=model_registry,
            settings_manager=settings_manager,
            multiselect=context.multiselect,
            commit=_commit,
            # #434 (ADR-0264 §4.6) — pi's selector refreshes the catalog behind it.
            refresh=_picker_catalog_refresh("scoped-models-picker"),
            request_render=context.chrome.invalidate,
        )

    async def _open_model_picker() -> None:
        # Sprint 6h₂₆ (ADR-0154, WP-7) — /model: a searchable picker over the
        # auth-filtered catalog (ModelRegistry.get_available) with a per-highlight
        # detail footer (modality / context-window / base-url / api-key), then
        # harness.set_model. The flow lives in model_picker.run_model_picker
        # (dependency-injected so it is unit-testable without the prompt-toolkit
        # app); this wires the live registry/select/commit/footer into it. The
        # registry is threaded from entry.py into run_tui — the harness does NOT
        # expose it (W-review 6h₂₆ CRITICAL).
        await run_model_picker(
            registry=model_registry,
            harness=runtime_host.harness,
            select=functools.partial(context.select, own=True),
            commit=_commit,
            # #559 review round 2 — the meter too: the picker's failure path is
            # a model the ``model_select`` hook did not see (a handler raised).
            refresh_footer=_repaint_footer_for_model_in_force,
            settings_manager=settings_manager,
            # #434 (ADR-0264 §4.6) — the cached list at once, re-rendered when
            # the catalog refresh lands (pi's model selector).
            refresh=_picker_catalog_refresh("model-picker"),
        )

    def _picker_catalog_refresh(trigger: str) -> Callable[[], Awaitable[Any]] | None:
        """A picker's catalog refresh (#434).

        ``None`` offline, with no registry, or with ``checkModelCatalog`` off (#609).
        """

        from aelix_coding_agent.model_refresh import auto_refresh_allowed, refresh_catalogs

        registry = model_registry
        if registry is None or not auto_refresh_allowed(settings_manager):
            return None
        return lambda: refresh_catalogs(registry, trigger=trigger)

    # #434 (ADR-0264 §4.6-§4.7) — the interactive start-up refresh and the
    # ``model_catalog_refresh`` event. Bound once; the event reads the live
    # harness at each emit, so a hot-swap needs no rebind.
    catalog_refresh_holder: dict[str, Any] = {"unbind": None}

    def _start_catalog_refresh() -> None:
        from aelix_coding_agent.model_refresh import (
            bind_catalog_events,
            start_background_refresh,
        )

        if model_registry is None:
            return
        catalog_refresh_holder["unbind"] = bind_catalog_events(
            model_registry, lambda: runtime_host.harness
        )
        # Does not wait: 15 s in the background, and the footer repaints when
        # it lands (pi ``interactive-mode.ts:1149-1156``). Skipped offline and
        # in a delegated child, which reads the cache its parent wrote.
        start_background_refresh(
            model_registry,
            trigger="startup",
            on_done=lambda _result: _repaint_footer_for_model_in_force(),
            settings_manager=settings_manager,
        )

    async def _open_thinking_picker() -> None:
        # Sprint 6h₂₇ (ADR-0155, WP-7) — /thinking: a picker over the current
        # model's supported reasoning levels (get_supported_thinking_levels) →
        # harness.set_thinking_level. The flow lives in
        # thinking_picker.run_thinking_picker (dependency-injected so it is
        # unit-testable without the prompt-toolkit app); this wires the live
        # harness/select/commit into it. ``runtime_host.harness`` is read live
        # (post-hot-swap) rather than a captured local — same reason as the model
        # picker.
        await run_thinking_picker(
            harness=runtime_host.harness,
            select=functools.partial(context.select, own=True),
            commit=_commit,
        )
        # Repaint so the OPTIONAL 🧠 thinking-level footer segment reflects the
        # new level immediately (the segment reads a live provider, but the footer
        # is only re-rendered on demand — without this it stays stale until the
        # next turn_end).
        context._refresh_footer()

    async def _open_mcp_status() -> None:
        # Sprint 6h₂₇ (ADR-0155, WP-7) — /mcp: a read-only status panel over the
        # live McpClientManager (servers, transport, state, tool counts). The
        # flow lives in mcp_viewer.run_mcp_viewer (dependency-injected so it is
        # unit-testable without the prompt-toolkit app); the manager is threaded
        # from entry.py into run_tui — the harness does NOT expose it (same seam
        # as model_registry).
        await run_mcp_viewer(manager=mcp_manager, commit=_commit)

    async def _open_skill_panel() -> None:
        # #511 (ADR-0279) — /skill: the shared selection panel over the skills
        # holder. The width is read per frame under the user's render ceiling,
        # like the transcript's (ADR-0219).
        from aelix_coding_agent.tui.selection_panel import run_selection_panel

        assert skill_control is not None
        await run_selection_panel(
            command_ctx,
            skill_control.selection,
            skill_control.kind,
            title="Skills",
            noun=("skill", "skills"),
            effect_note=lambda: skill_effect_note(runtime_host.harness),
            render_width_cap=lambda: render_width_cap["value"],
        )

    async def _open_tool_panel() -> None:
        # #510 (ADR-0283) — /tool (and /tools): the same panel over the tools
        # kind. Locked rows say why (an exclusion, a flag, a profile, a server
        # that is off); Enter saves to ``defaultTools`` and applies the change
        # from the next model request.
        from aelix_coding_agent.tui.selection_panel import run_selection_panel

        assert tool_control is not None
        await run_selection_panel(
            command_ctx,
            tool_control.selection,
            tool_control.kind,
            title="Tools",
            noun=("tool", "tools"),
            effect_note="The model gets the new tool list from your next message.",
            render_width_cap=lambda: render_width_cap["value"],
        )

    async def _open_statusline() -> None:
        # WP-2 (ADR-0160) — /statusline: a multi-checkbox picker over the footer
        # segment registry → persist the enabled-id set to the coding-agent-owned
        # statusline store → repaint the footer. The flow lives in
        # statusline_picker.run_statusline_picker (dependency-injected so it is
        # unit-testable without the prompt-toolkit app); this wires the live store
        # + multiselect + commit + footer refresh into it. The segment registry is
        # the SAME one the context composes the footer from (context._segments).
        from aelix_coding_agent.tui.statusline_picker import run_statusline_picker

        await run_statusline_picker(
            segments=context._segments,
            load=statusline_store.load,
            save=statusline_store.save,
            multiselect=context.multiselect,
            commit=_commit,
            refresh_footer=context._refresh_footer,
        )

    async def _open_trust() -> None:
        """``/trust`` — pi parity (``interactive-mode.ts:2953`` ``showTrustSelector``).

        aelix had no way to answer the project-trust question after startup: the
        one-shot selector runs before ``run_tui`` exists, so a user who declined
        (or was never asked, then saw resources appear) could only edit
        ``trust.json`` by hand. pi has had ``/trust`` all along; this is parity.

        It SAVES a decision for the next launch; it does not change this one
        (pi @ ``b223082bb`` ``interactive-mode.ts:5299``: "Restart … for this to
        take effect."). The process's trust is decided once in ``cli/entry.py``
        and passed by value into every rebuild and into ``SettingsManager``, so
        ``/reload`` does not apply it either. This docstring and the message
        used to say the opposite ("the store is read fresh … picked up by the
        next rebuild", "Run /reload to apply it"); measured false in a pty on
        ``5dee21d1`` (#369): untrusted at launch, ``/trust`` → Trust, ``/reload``,
        and the project prompt template was still "Unknown command".

        #380 (owner decision 2026-10-21, as pi ``trust-selector.ts``): the
        question is no longer the start-up prompt's risk text, of which the own
        picker frame showed the first row cut at the screen's edge. It shows
        the project path, the saved decision and where it was saved
        (``inherited from`` an ancestor), this session's trust, and the options
        with ``✓`` on the one that saved the decision; the cursor starts there.
        Its title rows are cut after a space to the width it opens at, as pi's
        wrap (``_own_title_rows``); its option rows are cut at the edge.
        ``Trust parent folder`` also clears this folder's own entry, as pi's
        ``updates`` do, so a saved ``Do not trust`` here no longer outranks it.
        The one exception to #399's "aelix's own pickers stay byte for byte":
        the frame is ``own=True``'s; only what ``/trust`` puts in it moved (ADR-0252 §10).
        """

        from pathlib import Path

        from aelix_coding_agent.cli.config import get_agent_dir
        from aelix_coding_agent.cli.project_trust import (
            ProjectTrustStore,
            interpret_trust_option,
            project_trust_options,
            saved_trust_option,
            trust_option_updates,
            trust_selector_title,
        )

        cwd_path = Path(cwd)
        store = ProjectTrustStore(get_agent_dir())
        # pi ``showTrustSelector`` reads ``settingsManager.isProjectTrusted()``;
        # entry.py sets it from the launch decision (#369). The harness flag is
        # the same value, for a run_tui built without a settings manager.
        session_trusted = (
            settings_manager.is_project_trusted()
            if settings_manager is not None
            else bool(getattr(runtime_host.harness, "project_trusted", False))
        )
        # No "this session only" options (pi ``trust-selector.ts:44``):
        # nothing decided here applies to this session.
        labels = project_trust_options(cwd_path, include_session_only=False)
        try:
            entry = store.get_entry(cwd_path)
            saved = saved_trust_option(cwd_path, labels, entry)
            # pi draws ``✓ `` or two spaces between the cursor and the label.
            shown = [f"✓ {label}" if label == saved else f"  {label}" for label in labels]
            title = trust_selector_title(cwd_path, entry, session_trusted=session_trusted)
            picked = await context.select(
                # Cut to the width it opens at, as pi's ``Text`` wraps: the saved
                # decision repeats the path. The own frame itself does not wrap.
                _own_title_rows(title, terminal_columns(context.chrome)),
                shown,
                initial_index=labels.index(saved) if saved is not None else 0,
                own=True,
            )
        except Exception as exc:  # noqa: BLE001 — never kill the REPL
            _commit(Text(f"✖ trust: {exc}", style="bold red"))
            return
        if not picked or picked not in shown:
            return
        label = labels[shown.index(picked)]
        result = interpret_trust_option(label, cwd_path)
        target = result.target or cwd_path
        if result.remember:
            try:
                store.set_many(trust_option_updates(label, cwd_path))
            except Exception as exc:  # noqa: BLE001
                _commit(Text(f"✖ could not save trust: {exc}", style="bold red"))
                return
        verdict = "trusted" if result.trusted else "not trusted"
        scope = "saved" if result.remember else "this session only"
        _commit(
            Text(
                f"Project {verdict} ({scope}): {target}\nRestart aelix for this to take effect.",
                style="yellow",
            )
        )

    async def _open_login() -> None:
        # WP-8 (Feature 1) — /login: the auth wizard (OAuth / built-in API key /
        # custom provider → AuthStorage). The flow lives in
        # login_wizard.run_login (dependency-injected so it is unit-testable
        # without the prompt-toolkit app); this wires the live auth storage +
        # context dialog callables + commit into it. ``auth_storage`` is the SAME
        # object the ModelRegistry was built over (entry.py) so a stored key is
        # visible to model resolution immediately (no reload).
        from aelix_coding_agent.tui.login_wizard import run_login

        await run_login(
            auth_storage=auth_storage,
            select=functools.partial(context.select, own=True),
            prompt_input=context.input,
            confirm=functools.partial(context.confirm, own=True),
            notify=context.notify,
            commit=_commit,
            # WP-8 follow-up — wire the checkbox picker + the live registry so a
            # custom OpenAI-compatible endpoint can fetch its /models, let the
            # user pick, and persist them to models.json (→ appear in /model).
            multiselect=context.multiselect,
            model_registry=model_registry,
            # So the "they now appear in /model" confirmation is scope-aware: a
            # concrete /scoped-models allow-list can hide the just-added models.
            settings_manager=settings_manager,
        )

        # === Issue #23 — the post-login cliff, closed on EVERY login ========
        #
        # ``run_login`` stores a credential and STOPS: it never calls
        # ``set_model`` (grep count 0). So a user sitting on the
        # ``api="unknown"`` startup model who logs in successfully still hit
        # "No provider registered for api='unknown'" on their very next
        # message — the credential was fine, the session was still dead.
        #
        # This follow-through lives HERE, on the login path itself, and NOT in
        # the first-run wrapper, for two reasons:
        #   * pi puts it here. EVERY pi login routes through
        #     ``completeProviderAuthentication`` (734e08e,
        #     interactive-mode.ts:4578-4628: refresh the registry →
        #     ``isUnknownModel`` gate → ``setModel``); pi has no onboarding
        #     flow to hang it off.
        #   * ``/login`` is the command the first-run "Esc to skip" message
        #     tells the user to run. Fixing only the wrapper left that
        #     advertised path broken.
        # First-run onboarding inherits this by calling ``_open_login``.
        #
        # 1. Reload so an OAuth login's ``modify_models`` headers are applied
        #    in-session (``_run_oauth`` does not reload; only the
        #    custom-provider path does). Without this the count says
        #    "configured" while the turn could still fail.
        if model_registry is not None:
            with contextlib.suppress(Exception):
                model_registry.refresh()
            # #434 (ADR-0264 §4.6) — the hosted catalog when stale, in the
            # background: nothing waits on it, and a publication never changes
            # the model chosen meanwhile (pi ``interactive-mode.ts:6152-6170``).
            # The key-scoped source this would force is #450's.
            with contextlib.suppress(Exception):
                from aelix_coding_agent.model_refresh import auto_refresh_allowed, refresher

                if auto_refresh_allowed(settings_manager):
                    refresher().background(model_registry, trigger="login")

        available: list[Any] = []
        if model_registry is not None:
            with contextlib.suppress(Exception):
                available = list(model_registry.get_available())
        if not available:
            # Nothing was stored (Esc through the wizard writes nothing), so
            # there is nothing to select. Silent here: the caller owns the
            # message, because what to say differs between "/login, cancelled"
            # and "first run, still unconfigured".
            return

        # 2. Select a model — but ONLY when the current one cannot run. A
        #    session that already works is never disturbed, so adding a second
        #    provider via /login does not move the user off their model.
        #
        #    TWO DELIBERATE DIVERGENCES from pi's
        #    ``completeProviderAuthentication``:
        #      (a) pi's trigger is ``isUnknownModel`` — an exact triple-equality
        #          on the ``unknown/unknown/unknown`` sentinel (:187). Ours is
        #          ``not is_runnable``, which is strictly broader: it also
        #          replaces a model whose ``api`` has no adapter in THIS build,
        #          or whose required config is missing. Both are models that
        #          provably cannot complete a turn, so widening the trigger only
        #          ever replaces something already broken.
        #      (b) pi scopes the pick to the provider just authenticated; we
        #          reuse ``find_initial_model``'s cascade over everything now
        #          available, which additionally honours the user's own saved
        #          default (GLOBAL settings — never a project's, #369) that pi's
        #          login path ignores. On the first-run path
        #          the two coincide (``get_available()`` was empty a moment ago,
        #          so everything in it came from the credential just stored); on
        #          a later ``/login`` the cascade can prefer the user's saved
        #          default over the brand-new provider, which is the friendlier
        #          answer when the current model is unrunnable.
        from aelix_coding_agent.core.runnable_models import is_runnable

        current = getattr(runtime_host.harness, "current_model", None)
        if current is not None and is_runnable(current):
            return

        if model_registry is None:
            # ``run_tui`` declares ``model_registry`` optional and the sole
            # production caller (``entry.py:5303``) always passes one, so this is
            # a test-only shape — but ``find_initial_model`` takes it REQUIRED and
            # dereferences it, and the except below would have shown the user the
            # resulting `'NoneType' object has no attribute …` verbatim. Say the
            # real thing instead.
            _commit(
                Text(
                    "Logged in, but no model registry is available in this "
                    "session. Use /model to select a model.",
                    style="yellow",
                )
            )
            return

        chosen = None
        no_model_reason: str | None = None
        try:
            from aelix_coding_agent.core.model_resolver import find_initial_model

            default_provider = None
            default_model_id = None
            if settings_manager is not None:
                # #369 — the GLOBAL pair only. The pick is persisted to global
                # settings below, so a merged read turned a project
                # ``.aelix/settings.json`` pair into the user's own default for
                # every later directory (measured on ``5dee21d1``: an untrusted
                # repo's ``openai``/``gpt-4o-mini`` landed in global settings
                # after ``/login``). A trusted project's pair still runs its own
                # launches; it just is not laundered into the user's file.
                with contextlib.suppress(Exception):
                    own = settings_manager.get_global_settings()
                    default_provider = own.default_provider
                    default_model_id = own.default_model
            # No cli_provider/cli_model is passed: that arm of the cascade can
            # ``sys.exit(1)`` on a bad pair, which must never happen inside a
            # live TUI.
            result = await find_initial_model(
                default_provider=default_provider,
                default_model_id=default_model_id,
                model_registry=cast("Any", _RouteAuthView(model_registry)),
            )
            chosen = result.model
            # #150: when the cascade refuses everything because the credentials
            # only unlock models whose api has no adapter in this build, it says
            # so and names the api. Strictly more actionable than the generic
            # line below, so prefer it verbatim when present.
            no_model_reason = result.fallback_message
            # #367 — a launch refused for naming a provider ``session_start``
            # registered holds the session on a placeholder, which is
            # unrunnable, so a login lands here. The saved default can be that
            # refused launch input (settings ``defaultProvider`` /
            # ``defaultModel``), and the registry now offers the provider: the
            # pick would run what the launch refused, without the user picking
            # it. An automatic pick never lands on a late provider (round 3,
            # D1): ask again without the saved default; if that still lands on
            # one, select nothing and say why. ``/model`` can still go there.
            if late_route is not None and chosen is not None and late_route.lands(chosen):
                refused = chosen
                result = await find_initial_model(
                    model_registry=cast("Any", _RouteAuthView(model_registry)),
                )
                chosen = result.model
                no_model_reason = result.fallback_message
                if chosen is not None and late_route.lands(chosen):
                    chosen, no_model_reason = None, late_route.landing_reason(refused)
        except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
            _commit(
                Text(
                    f"Logged in, but selecting a model failed: {exc}. "
                    "Use /model to select a model.",
                    style="yellow",
                )
            )
            return

        if chosen is None or not is_runnable(chosen):
            _commit(
                Text(
                    f"Logged in. {no_model_reason} Use /model to select a model."
                    if no_model_reason
                    else (
                        "Logged in, but no runnable model is available for that "
                        "provider. Use /model to select a model."
                    ),
                    style="yellow",
                )
            )
            return
        if not hasattr(runtime_host.harness, "set_model"):
            _commit(
                Text(
                    "Logged in. Use /model to select a model.",
                    style="yellow",
                )
            )
            return
        try:
            await runtime_host.harness.set_model(chosen)
        except Exception as exc:  # noqa: BLE001
            # #559 — as ``/model``: a ``model_select`` handler's raise comes after
            # the model was replaced and stops the bus before the TUI's repaint,
            # which also re-derives the meter from the model in force.
            _repaint_footer_for_model_in_force()
            _commit(
                Text(
                    f"Logged in, but selecting its default model failed: "
                    f"{exc}. Use /model to select a model.",
                    style="yellow",
                )
            )
            return
        # Persist so the pick survives restart — the same follow-through
        # /model does (pi setModel → setDefaultModelAndProvider).
        chosen_provider = getattr(chosen, "provider", "")
        chosen_id = getattr(chosen, "id", "")
        if settings_manager is not None and chosen_provider and chosen_id:
            with contextlib.suppress(Exception):
                settings_manager.set_default_model_and_provider(chosen_provider, chosen_id)
                await settings_manager.flush()
        _commit(
            Text(
                f"model → {chosen_id or '?'}  (/model to change)",
                style="green",
            )
        )
        with contextlib.suppress(Exception):
            context._refresh_footer()

    async def _run_first_run_onboarding() -> None:
        """Issue #23 — the first 60 seconds: no credentials → open ``/login``.

        Runs ONCE, between the banner and the input loop, only when entry.py's
        ``should_offer_first_run_login`` said so (interactive + a real terminal
        on both ends + not a subagent + not resuming + no explicit model intent
        + ``ModelRegistry.get_available()`` empty).

        Three steps, because the wizard alone does NOT fix #23:
          1. wait for the prompt_toolkit Application to actually be RUNNING;
          2. run ``_open_login`` — the SAME flow the ``/login`` command runs;
          3. say plainly when nothing was configured after all.

        Step 2 is the part that makes the fix real, and it deliberately
        delegates: the registry reload + model selection that closes the
        post-login cliff live inside ``_open_login`` (see the "post-login
        cliff" block there), not here. That is where pi keeps it
        (``completeProviderAuthentication`` runs on every login, not from an
        onboarding wrapper) and it is the only placement that also fixes the
        path THIS function's own "Run /login when you're ready" message sends
        the user down.

        Never raises: the caller also wraps it, so no onboarding failure can
        stop the REPL from starting.
        """

        # 1. The readiness wait. ``chrome.focus()`` swallowed Exception, so a
        #    focus that failed did so SILENTLY: the modal painted and keystrokes
        #    went nowhere (#671: it logs now; ``show_modal`` refuses). Bounded (never an unbounded
        #    spin on a chrome that failed to start) and it falls through to a
        #    committed hint rather than hanging the launch.
        loop_ref = asyncio.get_running_loop()
        deadline = loop_ref.time() + 3.0
        while loop_ref.time() < deadline and not out_chrome.app.is_running:
            await asyncio.sleep(0.01)
        if not out_chrome.app.is_running:
            _commit(
                Text(
                    "No provider configured. Run /login to add one.",
                    style="yellow",
                )
            )
            return

        _commit(
            Text(
                "No provider credentials found. Let's set one up — Esc to skip.",
                style="cyan",
            )
        )
        # Esc / Ctrl+C at ANY wizard prompt returns None and run_login returns
        # without writing, so cancelling lands here with nothing persisted.
        # ``_open_login`` has ALREADY refreshed the registry and selected a
        # model if one became available — that is the /login flow, unmodified.
        await _open_login()

        # 3. The honest report. Only reached when the wizard wrote nothing (or
        #    wrote something no model could be resolved from), so the message
        #    names the cure rather than pretending the launch succeeded.
        available: list[Any] = []
        if model_registry is not None:
            with contextlib.suppress(Exception):
                available = list(model_registry.get_available())
        if not available:
            _commit(
                Text(
                    "Still no provider configured. Run /login when you're ready.",
                    style="yellow",
                )
            )

    async def _open_logout() -> None:
        # WP-8 (Feature 1) — /logout: list stored credentials → picker → confirm
        # → AuthStorage.logout. Same DI module as /login; wires the live auth
        # storage + select + confirm + commit.
        from aelix_coding_agent.tui.login_wizard import run_logout

        await run_logout(
            auth_storage=auth_storage,
            select=functools.partial(context.select, own=True),
            confirm=functools.partial(context.confirm, own=True),
            commit=_commit,
            # S1 — thread the live registry + settings so /logout cascades the
            # de-authorization to models.json (stored apiKey) + settings.json
            # (scoped-models allow-list), not just auth.json.
            model_registry=model_registry,
            settings_manager=settings_manager,
        )

    async def _open_stats() -> None:
        # WP-8 (Feature 2) — /stats: the usage dashboard (a framed tabbed viewer
        # over the harness SessionStats + the TUI-side tracker snapshot — Session
        # / Activity / Efficiency tabs). The flow lives in
        # stats_dashboard.run_stats (dependency-injected so it is unit-testable
        # without the prompt-toolkit app); this wires the live async stats getter
        # + a point-in-time tracker snapshot + context.tabbed + commit into it.
        # The snapshot is captured ONCE at open time so the tabs are consistent
        # across switches. ``runtime_host.harness`` is read live (post-hot-swap).
        from aelix_coding_agent.tui.stats_dashboard import run_stats

        await run_stats(
            stats_getter=runtime_host.harness.get_session_stats,
            snapshot=tracker.snapshot(),
            tabbed=context.tabbed,
            commit=_commit,
            # D3 — the persisted cross-session History tab. Read live at open time
            # (capped) so it reflects rows this session has appended too.
            history_getter=lambda: history_store.load(limit=_HISTORY_MAX_RECORDS),
        )

    async def _open_extension() -> None:
        # WP-8 (Feature 3) — /extension: a read-only framed tabbed viewer over the
        # discovered extensions + the live MCP manager (Installed / Discover /
        # Sources tabs). The flow lives in extension_manager.run_extension_manager
        # (dependency-injected so it is unit-testable without the prompt-toolkit
        # app); this wires the discovered extensions list + the MCP manager +
        # context.tabbed + commit into it. The extensions list is threaded from
        # entry.py (the first harness build's discovery); the MCP manager is the
        # SAME object /mcp consults.
        from aelix_coding_agent.cli import extension_catalog, extension_install
        from aelix_coding_agent.cli.config import get_agent_dir
        from aelix_coding_agent.tui.extension_manager import run_extension_manager

        def _default_catalog() -> tuple[str, bool] | None:
            # Track D (guard ③ / ADR-0192) — surface the built-in default catalog
            # as a marked Sources row. Compute the effective default identity (env
            # repoint → built-in DEFAULT_CATALOG_URL → normalized) + its persisted
            # opt-out state, mirroring the CLI ``source list``. The built-in default
            # is WIRED (extension_catalog.DEFAULT_CATALOG_URL points at the aelix
            # marketplace catalog.json), so this normally yields a row; it is None
            # only when the user opts out via an empty AELIX_DEFAULT_CATALOG or the
            # value fails to normalize. Computed live so a repoint / CLI opt-out
            # during the session shows on the next open. Injected as a value so the
            # leaf viewer never imports the install/merge machinery.
            if settings_manager is None:
                return None
            default_id = extension_install._effective_default_identity()
            if default_id is None:
                return None
            suppressed = default_id in settings_manager.get_suppressed_default_catalogs()
            return (default_id, suppressed)

        await run_extension_manager(
            extensions=extensions,
            mcp_manager=mcp_manager,
            tabbed=context.tabbed,
            commit=_commit,
            # #126 — the refusals from the same discovery pass, so a pack that
            # was rejected reads as rejected here rather than as absent.
            errors=extension_errors,
            # #32-A (ADR-0186) — the Sources tab renders the persisted
            # ``extension_sources`` list live. Bound method (or None when no
            # SettingsManager is wired) so each open re-reads the current list.
            sources_getter=(
                settings_manager.get_extension_sources if settings_manager is not None else None
            ),
            # Issue #65 (ADR-0188) — the filterable Discover tab renders the
            # CACHED catalogs (SYNC disk read via load_cached_catalog — no network
            # in the render closure; ``discover --refresh`` is the sole fetcher).
            # Gated like sources_getter so headless / no-settings runs pass None.
            catalog_getter=(
                (lambda: extension_catalog.load_cached_catalog(get_agent_dir()))
                if settings_manager is not None
                else None
            ),
            # Track D (guard ③, ADR-0192) — the injected built-in default catalog
            # value (url + persisted opt-out state), rendered as a marked Sources
            # row. None when no SettingsManager, or when the user disabled the
            # built-in default via an empty AELIX_DEFAULT_CATALOG.
            default_catalog_getter=(_default_catalog if settings_manager is not None else None),
            # #25 (ADR-0284) — the Installed tab as the on/off panel, at the
            # width the transcript uses (ADR-0219).
            control=extension_control,
            width=lambda: terminal_columns(context.chrome, max_width=render_width_cap["value"]),
            invalidate=context.chrome.invalidate,
        )

    async def _use_agent(name: str | None) -> str:
        # ADR-0196 — the /agents use bridge. Reads ``runtime_host.harness`` at
        # FIRE time (never a captured snapshot) for the same reason
        # CommandDispatchService does: a /new, /fork, /resume or /reload swaps
        # the harness object, and the identity must land on the live one.
        # ``agent_service`` is non-None by construction (this callback is wired
        # onto the context only when it is); the re-check is a type narrowing,
        # not a real branch. Its ``ProfileError`` propagates to the handler,
        # which commits it in red.
        if agent_service is None:
            return "Agent profile switching is unavailable."
        return await agent_service.use(name, harness=runtime_host.harness)

    # #604 (ADR-0276 D15) — a handler's work, made interruptible. ``cancel`` is
    # set only while such work runs; the steer re-route and the signal handler
    # below read it to tell "a command is running" from "a turn is running",
    # since both now show as ``out_chrome.running``.
    running_command: dict[str, Callable[[], None] | None] = {"cancel": None}

    async def _run_cancellable(work: Awaitable[Any], *, abort: bool = False) -> Any:
        # A TASK, so the interrupt has something to cancel: a handler is awaited
        # inside the input loop, outside the ``set_running`` turn wrapper, and
        # Esc / Ctrl+C reach ``on_interrupt`` only while ``running`` (or a retry
        # countdown) says so. Both are set for exactly the life of the task, and
        # ``on_interrupt`` points at THIS task rather than ``_safe_abort`` —
        # there is no harness turn here for an abort to reach. #347: ``abort`` is
        # work the harness's abort does reach, a ``/compact``. It goes the way an
        # Esc in a turn goes, so the work ends as an aborted compaction does, with
        # its ``compaction_end``, where a cancel of this task sends none and strands
        # the working row, and an entry already written stands (``_compact_handler``).
        task = asyncio.ensure_future(work)
        interrupted = {"hit": False}

        def _cancel_command() -> None:
            interrupted["hit"] = True
            if not task.done():
                task.cancel()

        interrupt = _on_interrupt if abort else _cancel_command
        prior_interrupt = out_chrome.on_interrupt
        prior_running = out_chrome.running
        running_command["cancel"] = interrupt
        out_chrome.on_interrupt = interrupt
        out_chrome.set_running(True)
        # #698 (ADR-0290) — read as a rise across this wait. The count can already be up
        # with no cancel behind it, from an extension's hook or a command, on this task
        # that the whole session runs on.
        current = asyncio.current_task()
        cancels = current.cancelling() if current is not None else 0
        try:
            return await task
        except asyncio.CancelledError:
            # OURS only when the interrupt fired, the work really ended
            # cancelled, and nobody is cancelling THIS coroutine (a teardown
            # cancelling the input loop must keep propagating as a cancel).
            if (
                interrupted["hit"]
                and task.cancelled()
                and (current is None or current.cancelling() <= cancels)
            ):
                raise CommandInterrupted from None
            raise
        finally:
            running_command["cancel"] = None
            if out_chrome.on_interrupt is interrupt:
                out_chrome.on_interrupt = prior_interrupt
            out_chrome.set_running(prior_running)

    # #624 (ADR-0305 D16): the bare /mcp panel; ``mcp_control`` is entry.py's.
    from aelix_coding_agent.tui.mcp_panel import mcp_panel_opener  # noqa: PLC0415

    command_ctx = CommandContext(
        chrome=out_chrome,
        harness=runtime_host.harness,
        commit=_commit,
        cwd=cwd,
        commands=commands,
        set_mode=_set_mode,
        # #559 review round 2 — the meter is re-derived from the model in force
        # too, for ``/model <id>``'s refusal and ``/agents use``'s rollback.
        # Late-bound: the helper is defined below, with the meter's state.
        refresh_footer=lambda: _repaint_footer_for_model_in_force(),
        model_picker=_open_model_picker,
        model_registry=model_registry,
        thinking_picker=_open_thinking_picker,
        mcp_status=_open_mcp_status,
        mcp_panel=mcp_panel_opener(
            lambda: command_ctx, mcp_control, lambda: render_width_cap["value"]
        ),
        expand_lookup=renderer.get_expanded,
        resume_session=_resume_session,
        # #951 (ADR-0328) — ``/history``: the earlier messages the last
        # repaint left out, 100 more per bare ``/history``, or all of them.
        history_action=lambda args: transcript.history(
            args,
            running=out_chrome.running,
            session=getattr(runtime_host, "session", None),
            clear=out_chrome.clear,
            refresh=context._refresh_footer,
        ),
        transcript_cleared=lambda: transcript.cleared(getattr(runtime_host, "session", None)),
        new_session=_new_session,
        settings_action=_open_settings,
        scoped_models_action=_open_scoped_models,
        skill_panel=_open_skill_panel if skill_control is not None else None,
        tool_panel=_open_tool_panel if tool_control is not None else None,
        statusline_action=_open_statusline,
        login_action=_open_login,
        trust_action=_open_trust,
        logout_action=_open_logout,
        stats_action=_open_stats,
        extension_action=_open_extension,
        import_session=_import_session,
        fork_session=_fork_session,
        clone_session=_clone_session,
        tree_action=_tree_action,
        is_editor_open=lambda: editor_open_ref["open"],
        settings_manager=settings_manager,
        # ADR-0196 — both stay ``None`` when entry.py built no service, and
        # ``/agents`` degrades to a committed message rather than raising.
        agent_profiles=agent_service.list if agent_service is not None else None,
        active_agent_profile=active_agent_profile,
        # #795, #796 (ADR-0304 D10, D11) — the applied delegation view the
        # /agents subcommands read, and the bare command's on/off panel.
        agent_delegation=agent_service.delegation if agent_service is not None else None,
        agent_panel=(
            agents_panel_opener(
                lambda: command_ctx,
                agent_control,
                lambda: runtime_host.harness,
                lambda: render_width_cap["value"],
            )
            if agent_control is not None
            else None
        ),
        use_agent=_use_agent if agent_service is not None else None,
        agent_picker=(
            agent_picker_opener(
                agent_service,
                functools.partial(context.select, own=True),
                _use_agent,
                _commit,
                lambda: terminal_columns(context.chrome, max_width=render_width_cap["value"]),
            )
            if agent_service is not None
            else None
        ),
        run_cancellable=_run_cancellable,
    )

    loop = asyncio.get_running_loop()
    signals_installed: list[int] = []
    if install_signal_handlers and sys.platform != "win32":

        def _handle_signal() -> None:
            # #604 (ADR-0276 D16) — END WHAT IS RUNNING FIRST. The EOF below is
            # read by the input loop only once its current await returns, and
            # that await is ``harness.prompt`` (or a cancellable command): with
            # no time limit on a delegation, a SIGTERM mid-delegation used to
            # wait for the child to finish. The turn is aborted, keeping its input
            # (#654: the editor is about to go, so nothing could be given back),
            # and again if a hook holds it, since nobody is there to press Esc
            # twice and ``dispose()`` is behind that same await (ADR-0290); a
            # command through its own interrupt, so its handler reports the stop
            # and returns instead of unwinding. #347: a ``/compact``'s interrupt is the
            # abort, so it goes the turn's way, and so does a compaction with no row of
            # its own to read: an extension command awaiting ``navigate_tree`` or
            # ``wait_for_idle`` holds that same await with the chrome idle.
            # #775 — no delegation moves into a job from here on.
            out_chrome.note_interrupt()
            cancel_command = running_command["cancel"]
            if cancel_command is not None and cancel_command is not _on_interrupt:
                cancel_command()
            elif out_chrome.running or getattr(runtime_host.harness, "phase", "idle") != "idle":
                asyncio.ensure_future(_safe_abort_until_idle(runtime_host.harness))
            # Request a clean shutdown: EOF the input loop + stop the chrome so
            # run_tui's finally runs full teardown (unbind UI, unsubscribe,
            # dispose, restore terminal). Avoids sys.exit from a detached task,
            # which bypassed teardown and left the terminal in raw mode.
            # #347: ahead of a line entered during a command, or the loop reads that
            # first and sends it to the model after the signal.
            out_chrome.drop_queued_input()
            out_chrome.request_eof()
            out_chrome.exit()

        for sig_name in ("SIGTERM", "SIGHUP"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, _dropping_a_restart(_handle_signal))
                signals_installed.append(sig)

    unsubscribe_holder: dict[str, Callable[[], None] | None] = {"u": None}
    # The ``settled`` hook registration, held so a session swap can move it onto
    # the new harness's bus (see ``_rebind``).
    settled_unsub_holder: dict[str, Callable[[], None] | None] = {"u": None}
    # #249 — same lifecycle, for the ``model_select`` hook that keeps the meter
    # honest across a model switch.
    model_select_unsub_holder: dict[str, Callable[[], None] | None] = {"u": None}
    # #534 — and for the ``thinking_level_select`` hook that repaints the
    # footer's ``🧠`` segment.
    thinking_select_unsub_holder: dict[str, Callable[[], None] | None] = {"u": None}

    context_usage_tasks: set[asyncio.Task[None]] = set()
    history_tasks: set[asyncio.Task[None]] = set()

    # Monotonic generation for context-usage refreshes. Several triggers can be
    # in flight at once (``turn_end`` then ``settled`` for one turn), each
    # awaiting ``get_session_stats`` → ``get_branch`` → file I/O, so they can
    # COMPLETE out of order: an earlier refresh may finish after a later one
    # and paint the stale value last. Completions therefore carry the
    # generation they were scheduled with and a superseded one is DROPPED,
    # making the outcome last-SCHEDULED-wins instead of last-to-finish-wins.
    context_usage_seq: dict[str, int] = {"n": 0}

    # #249 — the tokens of the last assistant response of the RUNNING turn, or
    # ``None`` when no such number is held. The message payload gives that
    # figure directly, avoiding a repeated stats walk at every tool iteration.
    # Before #320 those walks also estimated over the pre-turn list. While
    # this is set ``turn_end`` skips the walk;
    # ``agent_end`` (one per PROMPT — ``loop.py:286``, ``:328``, ``:339``, plus
    # the abort close-out ``core.py:6290`` and the hook-fail one ``:6341``)
    # clears it. NOT ``settled``: that hook never fires on the abort or
    # hook-fail paths, which return/raise before the success settlement hook.
    live_tokens: dict[str, int | None] = {"n": None}

    def _next_context_usage_seq() -> int:
        context_usage_seq["n"] += 1
        return context_usage_seq["n"]

    async def _refresh_context_usage(seq: int | None = None) -> None:
        # Pull the context-window meter (async; walks messages + reads the branch,
        # so NOT per-frame). Degrades to no segment when usage is unavailable.
        # ``seq`` omitted → this call claims its own generation, so a direct
        # ``await`` (the /rebind path) still supersedes anything older.
        if seq is None:
            seq = _next_context_usage_seq()
        get_stats = getattr(runtime_host.harness, "get_session_stats", None)
        if get_stats is None:
            return
        try:
            stats = await get_stats()
        except Exception:  # noqa: BLE001 — a stats hiccup must not kill the TUI
            return
        if seq != context_usage_seq["n"]:
            # A newer refresh was scheduled while this one was awaiting; its
            # snapshot is fresher, so discard ours rather than racing to paint.
            return
        context.set_context_label(_format_context_label(getattr(stats, "context_usage", None)))
        # WP-2 (ADR-0160) — also cache the token/cost scalars for the OPTIONAL
        # input-tokens / output-tokens / cost footer segments (default-OFF). One
        # refresh feeds both the context% label + these scalars.
        tokens = getattr(stats, "tokens", None)
        with contextlib.suppress(Exception):
            context.set_usage_stats(
                int(getattr(tokens, "input", 0) or 0),
                int(getattr(tokens, "output", 0) or 0),
                float(getattr(stats, "cost", 0.0) or 0.0),
                bool(getattr(stats, "cost_known", True)),
            )

    def _schedule_context_usage_refresh() -> None:
        """Run :func:`_refresh_context_usage` off-frame, GC-pinned.

        The refresh is async, so every trigger schedules it the same way rather
        than each call site re-deriving the strong-reference dance. The
        generation is claimed HERE, at schedule time, so ordering follows the
        trigger order rather than however the file I/O happens to interleave.
        Painting still goes through ``set_context_label`` / ``set_usage_stats``
        — no new render path.
        """

        task = loop.create_task(_refresh_context_usage(_next_context_usage_seq()))
        context_usage_tasks.add(task)
        task.add_done_callback(context_usage_tasks.discard)

    def _paint_live_context_usage(message: object) -> None:
        """#249 — repaint the meter from a just-finished assistant message.

        Synchronous and O(1): the figure is in the event, so there is nothing to
        await and no debounce (1.13 µs per paint, and ``set_context_label``
        already no-ops on an unchanged label). Claims a generation so an
        in-flight stats read — scheduled EARLIER and therefore holding an older
        one — is dropped on completion instead of repainting the pre-turn number
        over this; that is the hazard the counter above was written for.

        Deliberately does NOT touch ``set_usage_stats``: the input/output-token
        and cost scalars come from ``aggregate_session_stats``' per-model
        pricing, which this event cannot supply. Those segments are default-OFF
        (ADR-0160) and keep their turn-end cadence, so while a turn runs they
        are one turn behind the context% beside them.
        """

        usage = _live_context_usage(message, getattr(runtime_host.harness, "current_model", None))
        if usage is None:
            return
        _next_context_usage_seq()
        live_tokens["n"] = usage.tokens
        context.set_context_label(_format_context_label(usage))

    def _repaint_footer_for_model_in_force() -> None:
        """Re-derive the context meter from the model in force, then repaint the
        footer (#249, #534; #559 review round 2). Never raises.

        The footer is a cached string and the meter's label (``◔ 0% · 0/128K``)
        is one of its cached segments, so ``context._refresh_footer`` alone
        recomposes the old window beside a new ``✱`` id. ``_model_select_hook``
        is the usual caller; every path that knows the model may have changed
        without that hook running calls it too: a ``model_select`` handler that
        raises (an extension's, registered before the TUI's) stops the bus after
        ``set_model`` assigned, so ``/model <id>``, the ``/model`` picker and the
        pick after ``/login`` repaint through here on their failure paths, and
        ``/agents use``'s ``finally`` does after a rollback that restores the
        model without an event. Measured before: ``/model gwa/m2`` refused that
        way showed ``✱ m2`` beside ``0/128K``, m1's window, on a 32K model.

        Mid-turn the token count is known (``live_tokens``) and only the
        denominator moves, so the label is computed here; otherwise a stats
        read is scheduled off the frame (``_schedule_context_usage_refresh``),
        which reads the model in force when it runs. Two guards, so a meter
        failure and a footer failure cannot cost each other their repaint.
        """

        with contextlib.suppress(Exception):
            tokens = live_tokens["n"]
            model = getattr(runtime_host.harness, "current_model", None)
            window = int(getattr(model, "context_window", 0) or 0)
            if tokens is not None and window > 0:
                # Mid-turn: the token count is already known and unchanged by the
                # switch, so only the denominator moves — no message walk.
                _next_context_usage_seq()
                context.set_context_label(
                    _format_context_label(
                        ContextUsage(
                            tokens=tokens,
                            context_window=window,
                            percent=(tokens / window) * 100,
                        )
                    )
                )
            else:
                _schedule_context_usage_refresh()
        # #534 — and the footer's ``✱`` id, whatever the meter did. The meter
        # repaints only through ``set_context_label``, which returns on an
        # unchanged label, and a switch inside one context window (``gwa/m1`` →
        # ``gwa/m2``, or across providers at the same window) leaves the label
        # as it was — so the footer kept the old id until the next turn ended
        # while the prompt already went to the new one.
        with contextlib.suppress(Exception):
            context._refresh_footer()

    async def _model_select_hook(_event: object, _ctx: object = None) -> None:
        """#249 — every model change re-derives the meter, immediately; #534 —
        and repaints the footer, so its ``✱`` id is the model the next prompt
        goes to even when the meter's label did not change. Both through
        :func:`_repaint_footer_for_model_in_force`, which the paths this hook
        cannot reach share (#559).

        Registered on the harness's own ``model_select`` hook rather than in
        ``/model``'s handler, because ``harness.set_model`` (``core.py:3200``)
        is the single funnel: ``/model``, the model picker, the pick offered
        after ``/login``, and an extension's ``ctx.set_model`` all reach it.
        Without this the window in the denominator changed and the percentage
        did not.

        What must hold: a footer bug must not report a successful switch as a
        failed one. ``set_model`` turns a hook error into ``AgentHarnessError``
        AFTER ``_state.model`` is already replaced (``core.py:3226``), and
        ``/model`` prints that as ``✖ model switch failed``.

        The registration's ``error_mode="continue"`` is the load-bearing half —
        ``_safe_invoke`` (``hooks.py:1458-1463``) logs and swallows exactly
        ``Exception`` under it. The ``contextlib.suppress(Exception)`` below is
        redundant on purpose, not a second class of failure: it catches the same
        class, and it is here so the guarantee survives a future registration
        that loses the kwarg (or a caller that invokes this handler off the bus).
        Neither catches ``BaseException``, so a ``CancelledError`` still
        propagates.

        Two positional parameters for the arity reason spelled out in
        ``_settled_hook`` below.
        """

        # ``/model`` hid #534 by repainting itself; ``/agents use`` and an
        # extension's ``ctx.set_model`` reach only this hook.
        _repaint_footer_for_model_in_force()

    async def _thinking_level_select_hook(_event: object, _ctx: object = None) -> None:
        """#534 — every thinking-level change repaints the footer's ``🧠`` segment.

        The same funnel argument as ``_model_select_hook``, one setter over:
        ``harness.set_thinking_level`` assigns the level and then emits
        ``thinking_level_select``, and ``/thinking <level>``, ``/agents use`` (a
        profile's ``thinking:``, set after its model) and an extension's
        ``ctx.set_thinking_level`` all reach it without repainting — measured,
        each left ``🧠 off`` on screen after the level changed. The picker and
        the ``/settings`` row already repaint themselves, and since #559 so
        does ``/thinking <level>``; a second repaint there costs one composed
        string. pi invalidates its footer on the same signal
        (``interactive-mode.ts`` ``case "thinking_level_changed"``).

        It is not a repaint every change is sure of (#559): ``run_tui``
        registers it after the handlers the harness was built with, so an
        extension's handler that raises (default ``error_mode="throw"``) stops
        the bus first — after the level was replaced. The commands repaint on
        their failure paths for that; an extension's own
        ``ctx.set_thinking_level`` has no such path and stays stale then.

        Registered with ``error_mode="continue"`` for ``_model_select_hook``'s
        reason: ``set_thinking_level`` raises ``AgentHarnessError`` for a
        handler error AFTER ``_state.thinking_level`` is replaced, so a footer
        bug would otherwise report a level that took as a failed switch. The
        ``suppress`` is the same redundant local guard.
        """

        with contextlib.suppress(Exception):
            context._refresh_footer()

    # Sprint 6h₂₂ (ADR-0130) — auto-retry UI countdown (closes the 6h₂₀ v2
    # deferral). Pi parity: ``interactive-mode.ts:2919-2948`` —
    # ``CountdownTimer + Loader`` show "Retrying (N/M) in Xs… (Esc to cancel)"
    # while the harness sleeps in ``_handle_retryable_error``. Aelix uses the
    # chrome's ``set_widget`` overlay above the input + a per-second ticker
    # task; Esc during countdown calls ``abort_retry()`` (Pi parity — pi's Esc
    # hook calls ``session.abortRetry()``, NOT ``abort()`` — the latter would
    # tear down the whole turn).
    retry_countdown_ref: dict[str, asyncio.Task[None] | None] = {"task": None}
    # #147 round 2 — the (attempt, max_attempts) of the retry sequence that is
    # currently holding the interrupt handler, or ``None`` when none is. This is
    # what lets a signal OTHER than the ticker's wall clock perform the handover
    # below; ``_end_retry_countdown`` clears it, so a late ``turn_start`` from a
    # sequence that already finished cannot repaint a stale widget.
    retry_handover_ref: dict[str, tuple[int, int] | None] = {"pending": None}
    retry_waits = _RetryWaits()  # #409 review round 2: every wait a countdown stands for
    # #654 — the line ``_input_loop`` handed to the running ``harness.prompt``, as
    # typed: an expanded ``/skill:`` or template comes back as the user wrote it.
    typed_prompt: dict[str, str | None] = {"line": None}

    def _give_back_to_editor(texts: list[str]) -> bool:
        """Put ``texts`` in the input box ahead of what it holds. False if none has text."""

        texts = [t for t in texts if t.strip()]
        if not texts:
            return False
        out_chrome.give_back_text(texts)
        return True

    def _give_back_after_abort(texts: list[str]) -> bool:
        """:func:`_give_back_to_editor`, safe from a second press of the key that aborted."""

        if not _give_back_to_editor(texts):
            return False
        out_chrome.note_abort_gave_back()
        return True

    def _on_input_withdrawn(event: object) -> None:
        # #654 (ADR-0286). The figure the meter holds counted what just left.
        live_tokens["n"] = None
        _schedule_context_usage_refresh()
        texts = [_message_text(m) for m in getattr(event, "messages", ())]
        typed = typed_prompt["line"]
        if texts and typed is not None and getattr(event, "prompt_withdrawn", False):
            texts[0] = typed
        if _give_back_after_abort(texts):
            renderer.note_input_returned()

    def _hand_back_retry_interrupt() -> None:
        """Give the interrupt key back to the full-turn abort. Idempotent.

        #147 — the backoff is over, so the retry REQUEST is now in flight and
        ``abort_retry()`` has nothing left to cancel: it only wakes the sleep,
        and is documented "No-op when no retry is in flight". Without this, Esc
        and Ctrl+C silently do nothing for the entire duration of that request —
        which is exactly when the provider is misbehaving and the user most
        wants out. That was the symptom #147 reported: "Working…" with both keys
        inert.

        ADR-0215 recorded this as "a deliberate aelix improvement rather than
        parity restoration", on the reading that pi restores ``onEscape`` only on
        ``auto_retry_end`` (``interactive-mode.ts:3345-3350``). THAT IS NO LONGER
        TRUE and the claim is retired here: pi **0.79.9** restores it under
        ``case "agent_start"`` (``interactive-mode.js:2212-2216``) with the
        comment *"Restore main escape handler if retry handler is still active
        (retry success event fires later, but we need main handler now)"* — the
        same argument, reached the same way. So this is parity, and the event it
        keys off is pi's. Caveat: 0.79.9 is not the pin (ADR-0034 pins v0.74.1 /
        734e08e, and ADR-0178 records the repo went private), so whether pi
        changed or the original reading was wrong is not established. See
        ADR-0225 "Pi parity".

        WHY THIS IS A FUNCTION AND NOT TWO LINES AT THE END OF THE TICKER.
        ADR-0215 timed the handover off the ticker's own ``asyncio.sleep``,
        which is a SECOND timer for the same nominal delay, started strictly
        after the harness started its first (the harness emits
        ``auto_retry_start`` and only then begins its backoff, so the ticker's
        clock starts a scheduling hop late). The two then race, and the ticker
        shares the prompt-toolkit loop with a renderer measured at up to 226 ms
        of SYNCHRONOUS work per frame (ADR-0221). Measured on an idle loop the
        ticker wins by 2 ms; with 150 ms of loop pressure the retry turn's
        ``turn_start`` lands 336 ms before the handover, and at 400 ms it lands
        1237 ms before — a window in which the turn is visibly running, the
        spinner is up, and the interrupt is still wired to the no-op. Ordering
        by luck is not ordering. ``turn_start`` is the CAUSAL signal ("the retry
        attempt has begun") and it already reaches ``_on_agent_event``, so the
        handover is driven from it and the ticker's clock is demoted to a
        backstop for the case where no turn ever starts.

        It also closes a fail-open: the ticker body runs under
        ``except Exception: return``, so a raising ``set_widget`` would skip the
        handover entirely and leave the interrupt inert for the whole request —
        a smaller copy of the very defect #147 reported.
        """

        pending = retry_handover_ref["pending"]
        if pending is None or retry_waits.resume_other(loop.time(), _start_retry_countdown):
            return  # (#409 review round 2: or another sequence is still in its wait)
        retry_handover_ref["pending"] = None
        attempt, max_attempts = pending
        out_chrome.on_interrupt, out_chrome.interrupt_armed = _on_interrupt, False  # #409
        # Pi parity: after the sleep ends the harness immediately re-runs; leave
        # a placeholder until ``auto_retry_end`` arrives (or a new
        # ``auto_retry_start`` for the next attempt overwrites it). The label
        # says "interrupt" rather than "cancel" because Esc now aborts the TURN,
        # not the retry — and says it only when Esc does (#409 review round 2,
        # ``_retry_now_label``): advertising a key that does nothing is the defect.
        out_chrome.set_widget(
            _RETRY_WIDGET_KEY,
            [_retry_now_label(attempt, max_attempts, out_chrome.running)],
            above=True,
        )

    async def _tick_retry_countdown(attempt: int, max_attempts: int, delay_ms: int) -> None:
        # W-review MEDIUM-1: self-supersession — back-to-back ``auto_retry_start``
        # events (attempt N → N+1) cancel the prior task but ``cancel()`` is
        # cooperative; if the prior body is past an ``await`` checkpoint it can
        # still write a stale widget label before CancelledError lands. Capture
        # the spawning task and exit the loop if a new ticker has replaced it.
        current = asyncio.current_task()
        # W-review LOW-2: defensive coerce — a malformed ``delay_ms`` (None /
        # non-numeric) would crash the ticker silently via ``None / 1000.0``.
        if not isinstance(delay_ms, (int, float)) or delay_ms < 0:
            delay_ms = 0
        remaining = max(0.0, delay_ms / 1000.0)
        # W-review MEDIUM-2: the prior ``try/except CancelledError: raise`` was
        # a no-op + misleading. Catch ``Exception`` to log + return so a stray
        # widget/sleep crash never gets swallowed by ``loop.create_task``'s
        # "Task exception was never retrieved" log-only fate. CancelledError is
        # BaseException → not in this except → propagates as the cooperative
        # cancellation it is.
        try:
            while remaining > 0:
                if retry_countdown_ref["task"] is not current:
                    return  # superseded by a new ticker — exit cleanly
                line = f"⟳ Retrying ({attempt}/{max_attempts}) in {-int(-remaining // 1)}s… Esc to cancel"  # whole seconds rounded UP, as pi's Math.ceil (countdown-timer.ts:18); int() showed a 500 ms wait as "in 0s" (#408)
                out_chrome.set_widget(_RETRY_WIDGET_KEY, [line], above=True)
                step = min(1.0, remaining)
                await asyncio.sleep(step)
                remaining -= step
            if retry_countdown_ref["task"] is not current:
                return
            # BACKSTOP ONLY. ``turn_start`` normally gets here first (see
            # ``_hand_back_retry_interrupt``); this covers the case where the
            # backoff ends and no turn ever starts. Both callers run the one
            # idempotent helper, so there is no second copy to drift.
            #
            # ``_end_retry_countdown`` restores the same handler idempotently, so
            # a retry that ends during the countdown is unaffected, and a NEXT
            # attempt re-swaps it via ``_start_retry_countdown``.
            _hand_back_retry_interrupt()
        except Exception:  # noqa: BLE001 — log + return, never crash the TUI
            return

    def _start_retry_countdown(event: object, resumed: Any = None) -> None:
        # Cancel any prior ticker (e.g. between attempt N and N+1) — the new start event
        # (or a ``resumed`` wait, #409 review round 2) refreshes the countdown from scratch.
        prior = retry_countdown_ref["task"]
        if prior is not None and not prior.done() and prior is not asyncio.current_task():
            prior.cancel()
        # Swap the interrupt handler so Esc cancels the retry sleep (Pi parity), not
        # the whole turn - armed while no turn runs too (#409). Restored on end.
        out_chrome.on_interrupt, out_chrome.interrupt_armed = _on_retry_interrupt, True
        attempt = getattr(event, "attempt", 1)
        max_attempts = getattr(event, "max_attempts", 1)
        # Arm the handover. Until this is set, a ``turn_start`` (the first attempt's own,
        # or one from any turn outside a retry sequence) is a no-op in the hand-back.
        retry_handover_ref["pending"] = (attempt, max_attempts)
        retry_countdown_ref["task"] = loop.create_task(
            _tick_retry_countdown(
                attempt,
                max_attempts,
                retry_waits.start(loop.time(), event, resumed),  # its delay_ms (#409 r2)
            )
        )

    def _end_retry_countdown(event: object) -> None:
        # W-review HIGH: an ``auto_retry_end`` arriving without a prior
        # ``auto_retry_start`` (out-of-order emit, double-end, defensive code)
        # would commit a misleading "✖ Retry failed" line. Skip the commit when
        # no active retry was in progress, but still restore the chrome
        # invariants (widget cleared, original interrupt handler) idempotently.
        task = retry_countdown_ref["task"]
        had_active = task is not None
        if not retry_waits.end(event, loop.time(), task, _start_retry_countdown):  # #409 r2
            if task is not None and not task.done():
                task.cancel()
            retry_countdown_ref["task"] = None
            # Disarm the causal handover with the same idempotence as the handler
            # restore below: without this, a ``turn_start`` from the NEXT prompt
            # would repaint this finished sequence's "Retrying (N/M) now…" widget.
            retry_handover_ref["pending"] = None
            out_chrome.set_widget(_RETRY_WIDGET_KEY, None, above=True)
            out_chrome.on_interrupt, out_chrome.interrupt_armed = _on_interrupt, False  # #409
        if not had_active:
            return
        # Commit a final transcript line so the user has a record after the transient
        # widget clears. ``success=True`` is the terminal-success path (counter reset in
        # core.py); ``success=False`` is at-max or user-cancel via ``abort_retry``.
        if getattr(event, "success", False):
            _commit(
                Text(
                    f"✓ Retry succeeded (attempt {getattr(event, 'attempt', '?')})",
                    style="green",
                )
            )
        else:
            reason = getattr(event, "final_error", None) or "cancelled"
            _commit(Text(f"✖ Retry failed: {reason}", style="bold red"))

    async def _record_history() -> None:
        # WP-8 D3 (ADR-0168) — persist a CUMULATIVE snapshot row for this session
        # at each turn end. Tokens + cost + session_id come from the authoritative
        # harness SessionStats; tool counts / turns / tool-seconds from the live
        # tracker. Fully guarded: a stats failure simply skips this row (store
        # ``append`` is itself best-effort), never disturbing the turn.
        try:
            stats = await runtime_host.harness.get_session_stats()
        except Exception:  # noqa: BLE001 — a stats failure must not break the turn
            return
        snap = tracker.snapshot()
        tokens = getattr(stats, "tokens", None)
        history_store.append(
            {
                "session_id": str(getattr(stats, "session_id", "") or ""),
                "cwd": cwd,
                "model": _model_id() or "",
                "turns": int(getattr(snap, "turns", 0) or 0),
                "tool_calls": int(getattr(snap, "tool_calls", 0) or 0),
                "tool_failures": int(getattr(snap, "tool_failures", 0) or 0),
                "input": int(getattr(tokens, "input", 0) or 0),
                "output": int(getattr(tokens, "output", 0) or 0),
                "cache_read": int(getattr(tokens, "cache_read", 0) or 0),
                "cost": float(getattr(stats, "cost", 0.0) or 0.0),
                "tool_seconds": float(
                    sum(
                        float(getattr(t, "total_duration", 0.0) or 0.0)
                        for t in getattr(snap, "per_tool", []) or []
                    )
                ),
            }
        )

    # Compaction has no turn to name it: a manual ``/compact`` reads as running only
    # for its keys (#347) and an extension's ``compact`` not at all, so its multi-second
    # summarizer LLM call would show a bare "Working…" or no row. Drive the "Working…" row from
    # the harness compaction events (manual + threshold + overflow) so the user
    # sees a live "Compacting context…" indicator. The prior working state is
    # saved/restored so an in-flight turn (auto-compaction) keeps its own row.
    _compaction_working_state: dict[str, Any] = {
        "active": False,
        "prev_msg": None,
        "prev_visible": False,
    }

    def _on_agent_event(event: object) -> None:
        # WP-8 (Feature 2) — feed the activity tracker FIRST (before the renderer)
        # so /stats reflects every event. on_event is internally guarded (a
        # malformed event never crashes the pump).
        tracker.on_event(event)
        renderer.on_agent_event(event)  # type: ignore[arg-type]
        etype = getattr(event, "type", None)
        if etype == "auto_retry_start":
            _start_retry_countdown(_show_summary_retry_error(event, _compaction_working_state, _commit))
        elif etype == "auto_retry_end":
            _end_retry_countdown(event)
        elif etype == "input_withdrawn":
            _on_input_withdrawn(event)
            # #668 — the queued lines it gives back (an abort's, a session
            # change's) went to the input: they leave the pending area.
            queued_lines.reconcile()
        elif etype == "message_start":
            # #668 — the turn takes a queued steering / follow-up line: its echo
            # goes into the transcript here, after what the model answered so far.
            message = getattr(event, "message", None)
            if getattr(message, "role", None) == "user" and queued_lines.delivered(message):
                context._refresh_footer()
        elif etype == "agent_start":
            # #147 round 2 — the retry attempt has actually begun, which is the
            # fact the interrupt handover was previously only GUESSING at from a
            # duplicate wall clock. No-op unless a retry sequence armed it; see
            # ``_hand_back_retry_interrupt`` for the measured skew this closes.
            #
            # ``agent_start`` rather than ``turn_start`` because that is pi's own
            # choice, comment included (``interactive-mode.js:2212-2216`` at
            # v0.79.9): *"Restore main escape handler if retry handler is still
            # active (retry success event fires later, but we need main handler
            # now)"*. It is also the tighter signal — one per attempt, where
            # ``turn_start`` repeats for every tool round-trip inside it. Measured
            # on the retry path the two land in the same millisecond, so this is
            # parity rather than a behaviour difference.
            _hand_back_retry_interrupt()
            # #668 — a plain harness.abort() while idle clears the queues and
            # emits nothing; its lines leave the pending area as the next run starts
            # (verify r2 D14). The loop takes a line from the queue only after
            # ``agent_start``, so every line still to be handed over is held.
            queued_lines.reconcile()
        elif etype in ("compaction_start", "compaction_end", "turn_start"):
            # compaction_start/end drive the indicator; turn_start self-heals a
            # stranded indicator (a BaseException-cancelled compaction never emits
            # compaction_end). All three route through the one tested helper, so
            # there is no untested dispatch glue.
            _drive_compaction_indicator(out_chrome, _compaction_working_state, _show_compaction_end(event, _commit))
            if etype == "compaction_end":
                # Compaction changes the real context with NO following turn_end,
                # so without this the meter kept painting the pre-compaction
                # number — a user who ran /compact saw the footer not move and
                # concluded compaction had done nothing, while /context already
                # reported the new, smaller figure.
                #
                # #249 — drop the live figure FIRST. Compaction rebuilds
                # ``_state.messages`` (``core.py:2452``), so the refresh below is
                # the authoritative one and the pre-compaction live number is now
                # the larger, wrong one. Compaction cannot land mid-turn
                # (``_check_auto_compaction`` is awaited after ``_run`` returns —
                # ``core.py:1950``), so this never discards a figure a running
                # turn still needs.
                live_tokens["n"] = None
                _schedule_context_usage_refresh()
        elif etype == "message_end":
            # #249 — the ONLY mid-turn trigger that carries a number. A
            # ``tool_execution_end`` would fire more often and tell us nothing
            # new: neither event changes ``_state.messages``, but this one has
            # the provider's own usage on it. Filtering non-scoring messages
            # (the user message that also fires this) is
            # ``_live_context_usage``'s job, not a counting rule here.
            #
            # ``getattr`` because ``event`` is typed ``object`` here, not because
            # the attribute can be missing: ``renderer.on_agent_event`` above
            # dereferences ``event.message`` unguarded on this same event
            # (``render.py:1025``), so anything reaching this line already has it.
            # That is why no test can pin the default — the renderer raises first.
            _paint_live_context_usage(getattr(event, "message", None))
        elif etype == "turn_end":
            # #249 — the METER's read is SKIPPED while a live figure is held,
            # which removes work rather than adding it. It HALVES the reads
            # rather than eliminating them: ``_record_history`` below is
            # unconditional and opens with its own ``get_session_stats``, so a
            # thirty-tool turn still performs thirty of them for the ``/stats``
            # history row. ``turn_end`` is per provider round-trip
            # (``loop.py:308``, inside the ``loop.py:251`` tool-call loop), so
            # the meter used to walk once per round-trip too — and every one of
            # those walks formerly estimated over a message list the harness
            # only extended when the loop returned (fixed by #320). Each
            # therefore repainted the PRE-turn number on top of a fresher live
            # one: 20% → 5% → 30% → 5%, downward flicker on a segment that has a
            # flicker-regression history.
            #
            # This replaces a claim that was false. The comment here used to say
            # turn_end "covers the ABORT and ERROR turn paths, which append their
            # message to ``state.messages`` BEFORE emitting turn_end and so are
            # already current here". At that time only a BODILESS aborted stub
            # was appended, while completed messages were lost on return/raise.
            # #320 now preserves completed messages at message_end; this skip
            # still avoids replacing reported usage with a redundant estimate.
            #
            # A provider that reports no usage never sets ``live_tokens``, so the
            # meter keeps exactly today's behaviour: this refresh runs, and
            # ``settled`` corrects the success path afterwards.
            if live_tokens["n"] is None:
                _schedule_context_usage_refresh()
            # D3 — persist a cumulative /stats history row for this turn (async +
            # guarded; same strong-reference pattern as the context-usage task).
            htask = loop.create_task(_record_history())
            history_tasks.add(htask)
            htask.add_done_callback(history_tasks.discard)
            # The steer/follow-up queue drains during/after the turn — recompose
            # the footer so the "⋯ N queued" segment reflects the new count
            # (Sprint 6h₁₂e).
            context._refresh_footer()
        elif etype == "agent_end":
            # #249 — the turn is over; release the live figure so the NEXT
            # ``turn_end`` (and any ``/model``) goes back to the authoritative
            # stats read. One ``agent_end`` per prompt, on every exit including
            # abort and hook-failure, which is why the clear lives here and not
            # in ``_settled_hook``: ``settled`` is emitted after
            # a successful loop return, and both of those paths return or raise
            # before reaching it. ``agent_end`` paints nothing itself, so the
            # success path's authoritative
            # ``settled`` refresh still lands.
            live_tokens["n"] = None
            # #668 — a line an abort cleared from the queue never reaches a
            # ``message_start``: it leaves the pending area with the run.
            queued_lines.reconcile()

    async def _settled_hook(_event: object, _ctx: object = None) -> None:
        # Refresh the authoritative stats after a successful loop return. Before
        # #320 this was also the first moment its messages reached live state;
        # messages now commit individually at message_end. The settlement read
        # remains useful after releasing the direct live usage figure.
        #
        # TWO parameters, not one. ``hooks.on`` is the EXTENSION-facing seam and
        # its bus invokes ``handler(event, ctx)`` (``hooks.py:1458``; the
        # ``SettledHandler`` alias types both positions). The ``subscribe`` seam
        # the rest of this module uses passes the event ALONE, and a handler
        # written to THAT shape raises ``TypeError: takes 1 positional argument
        # but 2 were given`` — which ``core.py:6358-6359`` catches and logs at DEBUG,
        # so it fails SILENTLY and the refresh simply never runs. ``_ctx`` is
        # defaulted so the handler stays directly callable from a unit test.
        _schedule_context_usage_refresh()

    async def _rebind(new_harness: AgentHarness, reason: str = "resume") -> None:
        prior = unsubscribe_holder["u"]
        if prior is not None:
            with contextlib.suppress(Exception):
                prior()
        unsubscribe_holder["u"] = new_harness.subscribe(_on_agent_event)
        # Same lifecycle as the event subscription above — a swap builds a NEW
        # harness with a NEW hook bus, so the settled handler must move with it or
        # the meter silently stops refreshing after the first /resume.
        prior_settled = settled_unsub_holder["u"]
        if prior_settled is not None:
            with contextlib.suppress(Exception):
                prior_settled()
        settled_unsub_holder["u"] = None
        with contextlib.suppress(Exception):
            settled_unsub_holder["u"] = new_harness.hooks.on(
                "settled", _settled_hook, source="tui-context-meter"
            )
        # #249 — and the model_select hook, for the same reason. ABOVE the
        # "reload" early-return below: a /reload rebuilds the harness and its bus
        # too, so the registration has to move even though the session does not.
        # ``error_mode="continue"`` because the bus default is "throw" and
        # ``set_model`` converts a handler error into ``AgentHarnessError`` after
        # the model is already swapped in (``core.py:3226``).
        prior_model_select = model_select_unsub_holder["u"]
        if prior_model_select is not None:
            with contextlib.suppress(Exception):
                prior_model_select()
        model_select_unsub_holder["u"] = None
        with contextlib.suppress(Exception):
            model_select_unsub_holder["u"] = new_harness.hooks.on(
                "model_select",
                _model_select_hook,
                source="tui-context-meter",
                error_mode="continue",
            )
        # #534 — the thinking-level repaint moves with the bus for the same
        # reason, on the same terms.
        prior_thinking_select = thinking_select_unsub_holder["u"]
        if prior_thinking_select is not None:
            with contextlib.suppress(Exception):
                prior_thinking_select()
        thinking_select_unsub_holder["u"] = None
        with contextlib.suppress(Exception):
            thinking_select_unsub_holder["u"] = new_harness.hooks.on(
                "thinking_level_select",
                _thinking_level_select_hook,
                source="tui-footer",
                error_mode="continue",
            )
        # A session swap (/resume, new, fork) builds a BRAND-NEW harness whose
        # fresh _ExtensionRuntime defaults to the HEADLESS ui — re-bind the live
        # TUI ui onto it (issue #9) so an extension command's ctx.ui.select /
        # confirm / notify (and hook/descriptor ui) keep driving the real surface
        # post-swap instead of hitting the headless stub. Mirrors the initial
        # bind at run-start. Issue #24: a /reload ALSO rebuilds the harness (same
        # P-302 factory), so bind_ui + command_ctx repoint are equally required.
        with contextlib.suppress(Exception):
            new_harness.runtime.bind_ui(context)
        # Issue #21 tui_widgets (ADR-0182) — reconcile manifest-declared widgets
        # against the NEW harness's extension set (swap AND reload rebuild the
        # extensions; a removed plugin's widgets must un-paint, a new one's must
        # paint). Runs before the reload early-return below on purpose.
        _apply_ext_widgets(new_harness)
        # Issue #21 themes (ADR-0184) — same reconcile for manifest themes.
        _apply_ext_themes(new_harness)
        # A session swap (/resume, new, fork) replaces the live harness — keep
        # the command context pointed at it so /model, /compact, /cost, … act on
        # the resumed session, not the stale one (Sprint 6h₁₄b, ADR-0122).
        command_ctx.harness = new_harness
        # #668 — what the new harness does not hold left with the old one. #681
        # carries the queues over on /reload: those lines stay, and their echo
        # comes on the new harness's ``message_start``.
        queued_lines.reconcile(new_harness)
        # Issue #24 — a "reload" keeps the SAME Session and visible transcript: /expand
        # ids still point at live entries and the /stats lifetime goes on; only a real
        # session swap (new/resume/fork) clears them, below. #679: the footer, at once.
        context._refresh_footer()
        if reason == "reload":
            return
        # /expand ids are scoped to the visible transcript, which a swap clears —
        # drop the store so post-swap /expand N can't surface the prior session's
        # body (Sprint 6h₁₅ W-review MEDIUM).
        renderer.reset_expand_store()
        # WP-8 (Feature 2) — a session swap starts a fresh /stats lifetime: the
        # tracker's per-tool / per-model / turn / wall accounting belongs to the
        # prior session, so reset it to track the resumed/new session from zero.
        # Then adopt the ARRIVING session's own history, so /resume into a session
        # with turns behind it reports them instead of 0 (a swap to a new/empty
        # session seeds nothing and stays at zero). Reset first — seeding before
        # the reset would be wiped by it.
        tracker.reset()
        await _seed_tracker_from_session()
        # #122 — the footer caches the prior session's context% label + token/cost
        # scalars (``_context_label`` / ``set_usage_stats``); a swap must not leak
        # them into the new session's footer until the next turn_end. The new
        # harness's ``_state.messages`` was just rebuilt from the resumed session
        # (AgentSessionRuntime._finish_session_replacement), and
        # ``runtime_host.harness`` is already the new harness here (set in _apply
        # before _rebind_session), so recompute via the SAME turn_end refresh path
        # — no new render path. Awaited so the swap returns with a correct footer.
        #
        # #249 — the live mid-turn figure is the same kind of leak and is dropped
        # HERE rather than above the reload return: a reload keeps the same
        # Session and the same transcript, so the number is still correct for it,
        # while a swap would otherwise let /model repaint the PRIOR session's
        # tokens against the new window.
        live_tokens["n"] = None
        await _refresh_context_usage()

    runtime_host.set_rebind_session(_rebind)

    # #722 (ADR-0293) — only while background jobs are active (``jobs`` is
    # passed then and only then). The waker follows the harness through every
    # rebuild by itself, so ``_rebind`` above is unchanged.
    if jobs is not None:
        from aelix_coding_agent.tui.jobs_ui import JobsUi

        jobs_ui = JobsUi(
            jobs,
            chrome=out_chrome,
            runtime_host=runtime_host,
            commit=lambda line: _commit(Text(line, style="cyan")), emit=lambda text: _commit(Text(text)),
        )
        out_chrome.on_modal_change = jobs_ui.on_modal_change
        out_chrome.jobs_segment = jobs_ui.footer
        jobs.send_hook = jobs_ui.send_now
        # #775 — Ctrl+B's filter and its request (ADR-0298).
        out_chrome.detach_ready = jobs_ui.detach_ready
        out_chrome.on_detach = jobs_ui.request_detach

    async def _ask_session_contended(path: str, holder: WriterKind) -> SessionContendedChoice:
        """#137 / ADR-0244 — ``/resume`` (or ``/import``) onto an owned file.

        Two options, not the three ``entry.py`` offers at startup. "Open
        read-only" there means the whole terminal comes up in read-only chrome;
        there is no supported way to turn a live writable REPL into that
        mid-session, and offering a button that half-works would be worse than
        not offering it. The kernel implements all three — a surface that CAN
        honour read-only says so — and this one honestly offers the two it can.

        Esc (``select`` returns ``None``) is cancel, for the same reason it is
        deny at every other consent gate here.
        """

        fork_label = "Fork and continue here (a new session file, same history)"
        heading = session_lock_heading(holder, unknown="That session is already open in another terminal:")
        choice = await context.select(
            f"{heading}\n  {path}",
            [fork_label, "Cancel"],
            own=True,
        )
        if choice != fork_label:
            return "cancel"
        # The user picked one file and is about to land in a different one.
        # ``/resume``'s own tail only says "Resumed session (N messages)", so
        # without this the swap looks like it did what was asked.
        _commit(
            Text(
                "Forking this session creates a writable copy.",
                style="yellow",
            )
        )
        return "fork"

    # ``getattr`` for the same reason every other optional runtime surface in
    # this module is read that way: ``run_tui`` is driven by duck-typed
    # ``FakeRuntime`` doubles across ``tests/tui/``, and a hard call would
    # take the whole REPL down inside a task whose exception nobody retrieves
    # — which is exactly how it failed when this landed unguarded.
    _install_contended = getattr(runtime_host, "set_on_session_contended_with_holder", None)
    if callable(_install_contended):
        _install_contended(_ask_session_contended)

    def _take_queued_text() -> list[str]:
        # Safe against the harness's in-turn queue drain ONLY because this body is
        # await-free: single-threaded asyncio can't interleave it partway through a
        # drain. If this ever gains an `await`, gate its callers on
        # ``not out_chrome.running``.
        harness = runtime_host.harness
        texts: list[str] = []
        queued_lines.clear()  # #668 — they leave the pending area with the queue
        for qname in ("_steering_queue", "_follow_up_queue"):
            queue = getattr(harness, qname, None)
            if queue is None:
                continue
            messages = getattr(queue, "_messages", None)
            if not messages:
                continue
            texts.extend(_message_text(m) for m in messages)
            with contextlib.suppress(Exception):
                queue.clear()
        return texts

    def _on_interrupt() -> None:
        # #654 (ADR-0286) — pi's ``restoreQueuedMessagesToEditor({abort: true})``:
        # ``abort()`` clears these queues, which took the lines with it, while the
        # withdrawn input arrives after them and goes ahead of them. Not on
        # ``_safe_abort``: SIGTERM aborts through it too, and there is nobody left
        # to give anything back to.
        # #775 (ADR-0298) — set before the abort is scheduled: a Ctrl+B in this
        # loop turn is not taken, and a move under way is refused (Esc wins).
        out_chrome.note_interrupt()
        if _give_back_after_abort(_take_queued_text()):
            renderer.note_input_returned()
            context._refresh_footer()  # pending count is now 0
        asyncio.ensure_future(_safe_abort(runtime_host.harness, withdraw_unanswered=True))

    def _on_retry_interrupt() -> None:
        # Sprint 6h₂₂ (ADR-0130) — Esc during the auto-retry countdown calls
        # ``abort_retry()`` (Pi parity ``interactive-mode.ts:2919-2948``).
        # ``abort_retry`` is synchronous (sets the flag + wakes the sleep
        # event) — no ``ensure_future`` needed. The countdown task observes
        # CancelledError when ``_end_retry_countdown`` cancels it from the
        # ``auto_retry_end`` event handler. #654: the model has not answered
        # this input, so it comes back as it does for ``_on_interrupt``, queued
        # lines first, since the withdrawn prompt goes ahead of them. ``abort_retry``
        # clears no queue, so they would reach the model on the next prompt. The
        # notice waits for ``input_withdrawn``, to follow the retry's own line.
        if _give_back_after_abort(_take_queued_text()):
            context._refresh_footer()  # pending count is now 0
        harness = runtime_host.harness
        abort_retry = getattr(harness, "abort_retry", None)
        if callable(abort_retry):
            with contextlib.suppress(Exception):
                abort_retry(withdraw_unanswered=True)

    out_chrome.on_interrupt = _on_interrupt

    # Sprint 6h₁₂e — steer / follow-up (queue-while-running). The chrome fires
    # on_steer / on_follow_up ONLY while a turn is running (Enter / Alt+Enter),
    # bypassing the serialized _input_loop (blocked on harness.prompt). Enqueue
    # CONCURRENTLY (mirror of on_interrupt's ensure_future) and surface errors
    # rather than crash the chrome. A strong-ref set keeps the fire-and-forget
    # tasks alive until they finish (same pattern as context_usage_tasks).
    queue_tasks: set[asyncio.Task[None]] = set()

    def _enqueue(kind: str, line: str, *, expanded: str | None = None) -> None:
        label = "Steering" if kind == "steer" else "Follow-up"
        # The harness and the echo take the text alone. #701 — *expanded* is a
        # template's or ``/skill:<name>``'s text Entered mid-turn: that is what
        # the harness queues, and the typed line what the pending row and the
        # echo show, as the idle path echoes it.
        shown = str(line)
        text = shown if expanded is None else expanded

        async def _run() -> None:
            # Late-steer race (W4 code-review): the chrome fired this only while
            # running, but the turn can end between that check and this coro
            # running. ``steer()``/``follow_up()`` enqueue regardless of phase
            # (they don't raise on idle), so an idle landing would sit ORPHANED
            # in the queue — echoed + counted but inert until the next prompt.
            # If the turn already ended, re-route through the normal submit path
            # so it drives a real turn (no misleading "Steering:" echo).
            #
            # A running COMMAND (#604 D15) shows as ``running`` too, but there is
            # no turn to steer: the line is queued as the next input, which is
            # what Enter did while a handler blocked the loop before D15.
            if not out_chrome.running or running_command["cancel"] is not None:
                # #596 — a line steered is not a shell line, whatever its text
                # starts with (a collapsed paste can begin with ``!``, verify V1).
                # #667 — and it keeps what the input drew: a collapsed paste
                # beginning with ``/quit`` stays a prompt, a typed ``/quit`` a quit.
                parsed = classify_submitted(line)
                if parsed.kind in ("bash", "bash_transient"):
                    parsed = ParsedInput("prompt", shown.strip())
                out_chrome.submit_line(SubmittedLine(shown, parsed))
                return
            # #668 — the line waits in the pending area, and its echo is
            # committed when the turn hands it to the model (its user
            # ``message_start``), not here: here it landed in the middle of the
            # answer still streaming, or above a short one.
            harness = runtime_host.harness
            qkind: QueuedKind = "steer" if kind == "steer" else "follow_up"
            before = QueuedMessages.queued_now(harness, qkind)
            call = asyncio.ensure_future(
                harness.steer(text) if kind == "steer" else harness.follow_up(text)
            )
            # ``steer()`` / ``follow_up()`` queue the line in their first step,
            # before they await the ``queue_update`` hooks. The call's first step
            # is scheduled ahead of this task's next one and nothing runs between
            # the two, so here the line is in the queue and the turn cannot have
            # taken it yet, however long a hook keeps the call open (Codex r1).
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                call.cancel()  # the TUI is closing: nothing is left to queue it for
                raise
            queued = queued_lines.taken(harness, qkind, text, before, shown=shown)
            try:
                await call
            except Exception as exc:  # noqa: BLE001 — surface, never crash chrome
                if queued is None:
                    note = Text(f"✖ {label} failed: {exc}", style="bold red")
                else:
                    # A ``queue_update`` hook raised after the harness queued the
                    # line: it still reaches the model, so its row stays and the
                    # line must not be sent again (Codex r1).
                    note = Text(f"⚠ {label} queued, but {exc}", style="yellow")
                output_queue.put_nowait(("commit", note))
            context._refresh_footer()  # reflect the new pending count

        task = loop.create_task(_run())
        queue_tasks.add(task)
        task.add_done_callback(queue_tasks.discard)

    out_chrome.on_steer = lambda t: _enqueue("steer", t)
    out_chrome.on_follow_up = lambda t: _enqueue("follow_up", t)

    # #596 (ADR-0287) — Enter on a ``!`` / ``!!`` line while something holds the
    # session (a turn, an extension's turn, a compaction, a command still
    # running): the command runs now, as pi's does, and the turn goes on. Before
    # #596 the line was steered to the model as text. Its block waits in the
    # pending area under the stream and reaches the transcript, and the model,
    # once nothing holds the session (``ShellLane``). Alt+Enter queues it to run
    # after the turn instead (the owner's choice; pi queues the text).
    def _run_shell_now(parsed: ParsedInput, *, after_turn: bool = False) -> None:
        sigil = "!!" if parsed.kind == "bash_transient" else "!"
        block = shell_lane.begin(
            sigil,
            parsed.text,
            state="queued" if after_turn else "running",
            pending=True,
            after_turn=after_turn,
        )
        if _session_refuses_writes(runtime_host, at_startup=read_only):
            shell_lane.refuse(block, _READ_ONLY_REFUSAL)
            task = loop.create_task(shell_lane.settle())
        elif after_turn:
            # The input loop runs it once it reads the line, i.e. after the turn,
            # and after anything else already queued.
            out_chrome.submit_line(
                SubmittedLine(f"{sigil}{parsed.text}", parsed, after_turn=True)
            )
            return
        else:
            task = loop.create_task(shell_lane.run(block, cwd=cwd))
        shell_tasks.add(task)
        task.add_done_callback(shell_tasks.discard)

    out_chrome.on_shell = _run_shell_now

    # Sprint 6h₁₅ (ADR-0123) — Ctrl+T toggles thinking visibility on the live
    # renderer (collapsed → /expand-recoverable placeholder, vs full inline).
    def _toggle_thinking() -> None:
        renderer.hide_thinking = not renderer.hide_thinking
        state = "hidden" if renderer.hide_thinking else "visible"
        _commit(Text(f"💭 Thinking blocks: {state}", style="dim"))

    out_chrome.on_thinking_toggle = _toggle_thinking

    # WP-0 (ADR-0157) — shift+tab cycles the permission posture. Advances the
    # held PermissionPosture (the SAME object the gate reads), commits a transient
    # toast describing the new posture + its gate rule, and repaints the footer
    # badge. No-op when no posture is wired (tests).
    def _cycle_permission() -> None:
        if permission_posture is None:
            return
        from aelix_coding_agent.builtin.permission_mode import MODE_META

        new_mode = permission_posture.cycle()
        meta = MODE_META[new_mode]
        badge = meta.badge_text or "default"
        _commit(
            Text(
                f"⇧⇥ permission mode → {badge}  ·  {meta.description}",
                style=meta.badge_style or "dim",
            )
        )
        context._refresh_footer()

    out_chrome.on_permission_cycle = _cycle_permission
    # Surface the cycle + current posture through the command context so the
    # optional ``/permissions`` slash command works (shift+tab stays primary).
    if permission_posture is not None:
        command_ctx.cycle_permission_mode = _cycle_permission

        def _permission_mode_name() -> str | None:
            from aelix_coding_agent.builtin.permission_mode import MODE_META

            mode = permission_posture.get()
            return MODE_META[mode].badge_text or mode.value

        command_ctx.permission_mode = _permission_mode_name

    # WP-0 (ADR-0157) — wire the purpose-built approval dialog onto the held
    # PermissionExtension so the DEFAULT / AUTO_ACCEPT-bash / AUTO-ask prompt uses
    # the full-command + diff-preview modal instead of the generic select().
    if permission_ext is not None:
        from aelix_coding_agent.tui.approval_dialog import run_approval_dialog

        async def _run_approval(request: object) -> object:
            # Issue #166 step 1 — size the dialog to the LIVE terminal. The
            # historical default (80) was rendered into whatever the terminal
            # actually was, so a narrow terminal got a Panel wider than the
            # screen: prompt-toolkit clips the pre-rendered ANSI rows, dropping
            # the right border AND the tail of the command being approved, with
            # no ellipsis to mark the loss. Measured live at 60 columns before
            # this change: ``echo ALPHA…_command_tail_OMEGA_END_MARKER`` was
            # shown as ``echo ALPHA…_command_tail_`` — a security prompt that
            # hid what it was asking about.
            #
            # A CALLABLE, not a value. The dialog re-resolves it every render,
            # so a resize WHILE the prompt is open re-renders the body at the
            # new width (the ``overlay._modal_cap`` idiom for the row axis).
            # Passing the number instead was measurably worse than the old
            # fixed 80 on any terminal wider than 80: the Panel was baked at
            # open width and then clipped by the repaint, and since it had
            # already wrapped, the clip removed a chunk from the MIDDLE of the
            # command rather than its tail.
            return await run_approval_dialog(
                request=request,  # type: ignore[arg-type]
                show_modal=show_modal,
                chrome=out_chrome,
                render_diff=_render_diff,
                width=lambda: terminal_columns(out_chrome, max_width=render_width_cap["value"]),
            )

        permission_ext.approval_runner = _run_approval
        permission_ext.child_approver = _child_approver(_run_approval, until_no_modal=out_chrome.until_no_modal)

    # Sprint 6h₁₅ (ADR-0123) — Alt+Up restores queued steer + follow-up messages
    # back into the editor (pi app.message.dequeue parity). The harness has no
    # public queue-drain, so read/clear the private _MessageQueue instances —
    # same TUI-host private coupling as runtime._repo (documented). pi order:
    # steer messages first, then follow-up, joined by a blank line, with the
    # current editor text appended.
    def _dequeue() -> None:
        # Ungated (fires idle OR mid-turn — pi best-effort parity; see
        # ``_take_queued_text`` for why that is safe).
        if not _give_back_to_editor(_take_queued_text()):
            _commit(Text("No queued messages to restore.", style="yellow"))
            return
        context._refresh_footer()  # pending count is now 0

    out_chrome.on_dequeue = _dequeue

    # Sprint 6h₁₉ (ADR-0127) — Ctrl+V paste-image. pi parity
    # ``interactive-mode.ts:2430-2450 handleClipboardImagePaste``: read clipboard
    # via ``PIL.ImageGrab.grabclipboard()`` (PIL is already a dep — see
    # ``util/image_resize.py``); on a PIL Image, save to
    # ``tempfile.gettempdir()/aelix-clipboard-<uuid>.png`` and insert the bare
    # absolute path at the cursor. Silent no-op on no-image / file-list /
    # clipboard error (pi behavior — try/catch swallows all).
    def _paste_image() -> None:
        import os
        import tempfile
        import uuid

        try:
            from PIL import Image, ImageGrab
        except Exception:  # noqa: BLE001 — PIL absent (shouldn't happen): silent
            return
        try:
            grabbed = ImageGrab.grabclipboard()
        except Exception:  # noqa: BLE001 — pi parity: clipboard errors are silent
            return
        # ``grabclipboard`` returns ``Image.Image | list[str] | None``. pi handles
        # only the Image path; a file-list paste is out of v1 scope.
        if not isinstance(grabbed, Image.Image):
            return
        try:
            # W-review M1: ``os.path.join`` (not f-string with "/") so the
            # Windows path is single-separator — the model receives the bare
            # absolute path and expects platform-correct separators.
            path = os.path.join(tempfile.gettempdir(), f"aelix-clipboard-{uuid.uuid4()}.png")
            from aelix_coding_agent.util.image_resize import save_png

            save_png(grabbed, path)
        except Exception:  # noqa: BLE001 — write failure: silent (pi parity)
            return
        out_chrome.paste_to_editor(path)

    out_chrome.on_image_paste = _paste_image

    # Sprint 6h₂₃ (ADR-0131) — Ctrl+G external editor. pi reference: pi
    # binds Ctrl+G to open ``$EDITOR`` on the current input (per the 6h₁₅
    # audit; line citation not in the audit memo). Aelix snapshots the
    # editor text → temp ``.md`` file (Aelix choice: many long prompts are
    # markdown; pi extension not in audit memo) → suspends prompt-toolkit
    # via ``in_terminal`` → spawns ``$VISUAL or $EDITOR or vi`` (POSIX
    # precedence: ``$VISUAL`` is the full-screen editor, the preferred
    # binding when one terminal escape is involved) via ``asyncio.to_thread``
    # so the event loop keeps draining (auto-retry ticker, signal handlers,
    # backend events) while the user edits → reads back → replaces editor
    # text. The ``editor_open_ref`` flag gates the input loop so an Enter
    # buffered/typed mid-edit can't drive a real turn (W-review HIGH-1).
    external_editor_tasks: set[asyncio.Task[None]] = set()
    editor_open_ref: dict[str, bool] = {"open": False}

    async def _run_external_editor(initial: str) -> None:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        # ``delete=False`` so we control cleanup in the ``finally`` — the
        # editor's atomic save (vim ``:w`` → write-to-tmp + rename) won't
        # leave us with a stale fd.
        fd, path = tempfile.mkstemp(prefix="aelix-edit-", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(initial)
            # Suspend prompt-toolkit's TTY ownership so ``$EDITOR`` (vim /
            # nano / emacs / VSCode CLI) can paint full-screen. ``in_terminal``
            # restores the chrome on exit. W-review MEDIUM-1: run the
            # synchronous blocking subprocess in a worker thread so the
            # asyncio loop keeps making progress (signal handlers, auto-retry
            # tickers, backend disconnects) for the minutes the user spends
            # editing.
            async with in_terminal():
                try:
                    await asyncio.to_thread(
                        subprocess.run,
                        [editor, path],
                        check=False,  # noqa: S603,S607
                    )
                except (FileNotFoundError, OSError) as exc:
                    _commit(
                        Text(
                            f"✖ external editor failed: {exc}",
                            style="bold red",
                        )
                    )
                    return
            try:
                with open(path, encoding="utf-8") as f:
                    new_text = f.read()
            except OSError as exc:
                _commit(
                    Text(
                        f"✖ external editor read-back failed: {exc}",
                        style="bold red",
                    )
                )
                return
            # Most editors append a trailing newline on save — strip exactly
            # one so the round-trip preserves user intent (no spurious blank
            # line at the bottom of the editor).
            if new_text.endswith("\n"):
                new_text = new_text[:-1]
            # W-review LOW-1: intentional overwrite of any concurrent input.
            # ``editor_open_ref["open"]`` gates the input loop so it shouldn't
            # have driven a real turn; if the user typed into the buffer
            # the editor result replaces it. Pi behavior parity.
            out_chrome.set_editor_text(new_text)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(path)
            editor_open_ref["open"] = False

    def _open_external_editor() -> None:
        # Fire-time guards: never spawn a sub-editor while a turn is in flight
        # OR while another editor is already open (back-to-back Ctrl+G).
        if out_chrome.running:
            _commit(
                Text(
                    "Can't open the external editor while a turn is running.",
                    style="yellow",
                )
            )
            return
        if editor_open_ref["open"]:
            return  # already open; ignore the second Ctrl+G silently
        editor_open_ref["open"] = True
        initial = out_chrome.get_editor_text()
        task = loop.create_task(_run_external_editor(initial))
        external_editor_tasks.add(task)
        task.add_done_callback(external_editor_tasks.discard)

    out_chrome.on_external_editor = _open_external_editor

    descriptor_unsub: Callable[[], None] | None = None
    descriptor_renderer: DescriptorRenderer | None = None
    chrome_task: asyncio.Task[None] | None = None
    pump_task: asyncio.Task[None] | None = None
    # #703 (ADR-0294) — a request that failed on Python 3.13's strict certificate
    # check alone is sent again by its adapter; this dim line is all the transcript
    # says about it, once, when the relaxation is made (never an error and a note).
    from aelix_ai.providers._tls_strict import Relaxation, add_relaxation_listener

    from aelix_coding_agent.cli.tls_notice import notice_line

    # The relaxation is made on the thread whose request failed: the loop's for every
    # built-in caller, where the line goes in at once (ahead of whatever that caller
    # prints next - /login's failure); from any other thread through the loop, since
    # the output queue is not thread-safe. Until the banner is up the line is held and
    # goes in under it (fix round 1): a relaxation made before this listener existed
    # (an extension's ``session_start``, entry.py) is handed to it on registration.
    held_notices: list[Text] | None = []

    def _commit_notice(line: Text) -> None:
        if held_notices is not None:
            held_notices.append(line)
        else:
            _commit(line)

    def _note_strict_relaxed(relaxation: Relaxation) -> None:
        line = Text(notice_line(relaxation), style="dim")
        try:
            on_loop = asyncio.get_running_loop() is loop
        except RuntimeError:
            on_loop = False
        if on_loop:
            _commit_notice(line)
        else:
            loop.call_soon_threadsafe(_commit_notice, line)

    relaxation_notice_off = add_relaxation_listener(_note_strict_relaxed)
    try:
        await runtime_host.harness.bootstrap()
        # Bind the real UI BEFORE the first session_start activation so
        # extensions never see the headless stub (ADR-0105 §1.3).
        runtime_host.harness.runtime.bind_ui(context)
        # Repaint the footer now the harness is bootstrapped so the live model
        # id (read via model_provider) shows from the first frame (Sprint 6h₁₂b).
        context._refresh_footer()
        await _rebind(runtime_host.harness)
        # Issue #21 themes (ADR-0184) — the WP-2 persisted-theme seed (~line 356)
        # runs BEFORE this initial _rebind registers manifest themes, so a
        # persisted PLUGIN theme (the /settings picker persists plugin names too)
        # was missed at seed time and the context fell back to DEFAULT_THEME on
        # every launch. Re-apply it now that _apply_ext_themes has populated the
        # registry — guarded on a name mismatch so a correctly-seeded built-in
        # theme isn't needlessly re-invalidated, and set_theme still no-ops on a
        # since-removed (unknown) name.
        if settings_manager is not None:
            with contextlib.suppress(Exception):
                persisted_theme = settings_manager.get_theme()
                if persisted_theme and context.theme.name != persisted_theme:
                    context.set_theme(persisted_theme)
        # Tier-2 descriptor probe (ADR-0095 / Sprint 6h₁₀c §C): build the keyed
        # registry + per-kind renderer, subscribe to the ui:list-modules channel,
        # then emit one synchronous probe so loaded extensions append descriptors.
        # Issue #9 — the extension-command execution authority. Reads the harness
        # LIVE (so it survives /resume·/new·/fork rebinds) and powers BOTH the
        # input-loop dispatch and the autocomplete source. ``repo`` +
        # ``session_runtime`` let a handler's ctx drive fork / new_session /
        # switch_session.
        # #704 — a handler's ``ctx.reload()`` leaves the line ``/reload`` does.
        async def _reload_for_extension(reload: Callable[[], Awaitable[None]]) -> None:
            before = _reload_before(runtime_host, extension_control)
            await reload()
            for entry in reload_success_commits(
                runtime_host,
                before,
                extension_control=extension_control,
                bound_shortcuts=bound_shortcut_keys,
                width=terminal_columns(out_chrome),
            ):
                _commit(entry)
            for entry in _after_reload_commits(command_ctx, save_implicit_trust_after_reload):
                _commit(entry)

        dispatch = CommandDispatchService(
            lambda: runtime_host.harness,
            repo=getattr(runtime_host, "_repo", None),
            session_runtime=_ReportedReloadRuntime(runtime_host, _reload_for_extension),
        )

        def _respect_gitignore() -> bool:
            # A nested def, not the bound method, for two reasons: it absorbs the
            # ``settings_manager is None`` case (older entrypoints / test fakes),
            # and it is an ast.Call site — the #84 wired-row scanner in
            # tests/tui/test_settings_rows.py counts Call nodes only, so a bare
            # ``settings_manager.get_respect_gitignore`` reference would measure
            # as "nobody reads this setting". That scan is necessary but NOT
            # sufficient: measured, it stays green with the keyword deleted at
            # every call site below — a row certified "wired" while inert, i.e.
            # #84 inverted. tests/tui/test_completer_wiring.py is what pins the
            # forwarding.
            if settings_manager is None:
                return True
            return settings_manager.get_respect_gitignore()

        def _resource_commands() -> ResourceCommands:
            # #508 — the templates and enabled skills the ``/`` menu offers, read
            # per keystroke off the LIVE harness (a /reload, /resume or /skill
            # apply shows at the next key) and gated by the same setting the
            # input loop reads before it expands ``/skill:<name>``.
            return resource_commands(
                runtime_host.harness,
                skill_commands_enabled=(
                    settings_manager.get_enable_skill_commands()
                    if settings_manager is not None
                    else True
                ),
                skill_source=skill_control.kind.source_word if skill_control is not None else None,
            )

        descriptor_unsub, descriptor_renderer = _wire_descriptors(
            runtime_host,
            out_chrome,
            footer,
            context,
            loop,
            renderer,
            commands,
            cwd,
            dispatch.list_commands,
            respect_gitignore=_respect_gitignore,
            get_resources=_resource_commands,
        )
        # No descriptor wiring (headless fakes without an event_bus) → the palette
        # still offers built-ins + extension commands. Install the union completer.
        if descriptor_renderer is None:
            out_chrome.set_command_completer(
                _build_input_completer(
                    lambda: {},
                    commands,
                    cwd,
                    dispatch.list_commands,
                    respect_gitignore=_respect_gitignore,
                    get_resources=_resource_commands,
                )
            )
        chrome_task = asyncio.create_task(out_chrome.run())
        pump_task = asyncio.create_task(_output_pump(output_queue, out_chrome))
        # Started BEFORE the banner and awaited (briefly) after the transcript
        # replay, so the fetch overlaps painting instead of delaying it. It must
        # not be inline: ``_commit`` only QUEUES and the pump is a task, so a
        # synchronous hold here paints NOTHING — not even the banner — which is
        # the same trap the replay chunking below exists for.
        update_task = _start_update_check(settings_manager)
        _start_catalog_refresh()
        _commit(
            _build_banner(
                runtime_host.harness,
                cwd,
                prompt_file_paths=prompt_file_paths() if prompt_file_paths is not None else None,
            )
        )
        # #137 / ADR-0244 — said ONCE, straight under the banner, before the
        # transcript replay paints a conversation this terminal cannot add to.
        # The input loop repeats it per refused line; this is the one that
        # explains the state the session opened in.
        if read_only:
            _commit(
                Text(
                    _READ_ONLY_REFUSAL,
                    style="bold yellow",
                )
            )
        # Issue #165 — the STARTUP analogue of the /resume repaint. #122 already
        # seeds ``harness.state.messages`` (``cli/entry.py``'s
        # ``_seed_startup_state``) so /context, /cost and /stats read right
        # after a ``--resume``/``--continue``/``--session``/``--fork`` launch —
        # but nothing PAINTED the transcript, so the user landed in what looked
        # like a brand-new session. ``renderer.replay`` had exactly two call
        # sites and both were in-session swaps.
        #
        # NO ``out_chrome.clear()`` here, which is the one thing this must not
        # copy from ``_replay_after_swap``: the screen is already fresh, and a
        # clear would erase the banner one line above plus anything printed
        # before the TUI came up (the --resume picker, the #98 unrunnable-model
        # warning). Ordering therefore reads banner → transcript → marker,
        # where the in-session path reads transcript → marker on a cleared
        # screen.
        #
        # ``getattr`` and not ``runtime_host.session``: several run_tui smokes
        # drive a runtime that has no ``session`` member at all, and one asserts
        # exactly that. Empty history (a cold start, ``--no-session``) is a
        # no-op — the same guard ``_seed_startup_state`` uses.
        _startup_session = getattr(runtime_host, "session", None)
        # Replayed in CHUNKS with a yield between them (#165). ``replay`` is
        # synchronous and #164 made it far more expensive per assistant
        # block, and ``_commit`` only QUEUES: the pump that drains
        # ``output_queue`` is a task, so while replay holds the loop NOTHING
        # paints — not even the banner committed a few lines above. #951
        # (ADR-0328): ``transcript.show`` paints only the newest messages
        # by default, each chunk in one commit (one console write); it runs
        # for an empty branch too, so ``/history`` counts what is written next.
        await transcript.show(_startup_session)
        if transcript.view.total:
            _commit(transcript_view_mod.resumed_line(transcript.view))
        # #376 — pi's ``showWarning(modelFallbackMessage)``
        # (``interactive-mode.ts:1216-1217`` at ``pi@1cedd3272``): the session
        # opened on another model than the one it last ran on, and why. Here
        # rather than on stderr, which this repaint erases (the #98 note above).
        _commit_model_fallback()
        # #703 — a relaxation made before the banner, said under it.
        for held_line in held_notices or ():
            _commit(held_line)
        held_notices = None
        # #722 — a restored session's waiting results, said under the transcript.
        if jobs_ui is not None:
            jobs_ui.ready = True
            jobs_ui.on_service_change()
        # The update notice. Placed HERE — after the banner and any transcript
        # replay, before the first-run wizard — for three measured reasons:
        # stderr written before ``run_tui`` paints is erased by the chrome's
        # repaint (``cli/entry.py`` records that for the #98 warning); the
        # banner is rebuilt by ``/new``, so a notice baked into it would
        # re-announce itself; and this block is straight-line and reachable
        # from nowhere else, so it is once-per-process by construction.
        await _commit_update_notice(update_task, _commit)
        # Issue #23 — first-run onboarding, once per process by construction
        # (/new, /resume and /fork never re-enter run_tui; no "seen" flag: any
        # credential makes the entry.py predicate False). Suppressed so a
        # failure here can never keep the user out of their REPL.
        if first_run_login:
            with contextlib.suppress(Exception):
                await _run_first_run_onboarding()
        # #124 (ADR-0323) — the update dialog, after it, behind any open dialog.
        _start_update_offer(update_task, out_chrome, _commit, runtime_host, mid_turn_tasks)
        await _settling_a_restart(runtime_host, _input_loop(
            runtime_host,
            out_chrome,
            output_queue,
            renderer,
            descriptor_renderer,
            command_ctx,
            cwd=cwd,
            dispatch=dispatch,
            settings_manager=settings_manager,
            save_implicit_trust_after_reload=save_implicit_trust_after_reload,
            read_only=read_only,
            late_route=late_route,
            skill_off_reason=skill_control.kind.off_reason if skill_control is not None else None,
            extension_control=extension_control,
            bound_shortcuts=bound_shortcut_keys,
            shell_lane=shell_lane,
            typed_prompt=typed_prompt,
            mid_turn_state=mid_turn_state,
            mid_turn_tasks=mid_turn_tasks,
            queue_line=lambda kind, line, expanded: _enqueue(kind, line, expanded=expanded),
            jobs_ui=jobs_ui,
        ))
    finally:
        # #722 — the waker stops listening before anything it reads is torn down.
        if jobs_ui is not None and jobs is not None:
            jobs_ui.close()
            jobs.send_hook = None
        # #701 (Codex 701-handler-survives-quit) — a command run mid-turn and
        # still open (a picker, a setter still awaiting, an extension's command)
        # ends with the TUI, first, while what it holds is still bound.
        for mtask in list(mid_turn_tasks):
            if not mtask.done():
                mtask.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await mtask
        relaxation_notice_off()
        with contextlib.suppress(Exception):
            runtime_host.harness.runtime.bind_ui(HEADLESS_UI_CONTEXT)
        if descriptor_unsub is not None:
            with contextlib.suppress(Exception):
                descriptor_unsub()
        unsub = unsubscribe_holder["u"]
        if unsub is not None:
            with contextlib.suppress(Exception):
                unsub()
        settled_unsub = settled_unsub_holder["u"]
        if settled_unsub is not None:
            with contextlib.suppress(Exception):
                settled_unsub()
        model_select_unsub = model_select_unsub_holder["u"]
        if model_select_unsub is not None:
            with contextlib.suppress(Exception):
                model_select_unsub()
        thinking_select_unsub = thinking_select_unsub_holder["u"]
        if thinking_select_unsub is not None:
            with contextlib.suppress(Exception):
                thinking_select_unsub()
        # #434 — a catalog refresh still running is cancelled before it
        # publishes (the refresher holds its tasks; ADR-0264 §4.6).
        catalog_unbind = catalog_refresh_holder["unbind"]
        if catalog_unbind is not None:
            with contextlib.suppress(Exception):
                catalog_unbind()
        with contextlib.suppress(Exception):
            from aelix_coding_agent.model_refresh import refresher

            await refresher().cancel_all()
        out_chrome.exit()
        # Sprint 6h₂₂ (ADR-0130) — cancel the auto-retry countdown ticker if a
        # shutdown lands mid-backoff. The end-event handler is the normal
        # cleanup path; this is the belt-and-braces for /quit + signals.
        countdown_task = retry_countdown_ref["task"]
        if countdown_task is not None and not countdown_task.done():
            countdown_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await countdown_task
        # Sprint 6h₂₃ (ADR-0131, W-review MEDIUM-2) — cancel any in-flight
        # external-editor task. Cancellation propagates after the editor
        # subprocess exits (we don't kill the child), but tagging the task
        # cancelled stops a "Task exception was never retrieved" warning
        # under shutdown and keeps the file-cleanup ``finally`` reachable.
        for ext_task in list(external_editor_tasks):
            if not ext_task.done():
                ext_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await ext_task
        # #596 — a ``!`` command run during a turn and still running is stopped
        # with the TUI: cancelled, so it neither prints nor records into a
        # session being torn down, and the bash operations kill its process
        # tree. Then what already finished is recorded, unless an extension's
        # turn still holds the harness (``ShellLane.close``).
        for stask in list(shell_tasks):
            if not stask.done():
                stask.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await stask
        with contextlib.suppress(Exception):
            await shell_lane.close()
        # D3 (ADR-0168) — cancel any in-flight /stats history-append task. A
        # dropped final row is acceptable (best-effort persistence); tagging the
        # task cancelled avoids a "Task exception was never retrieved" warning.
        for htask in list(history_tasks):
            if not htask.done():
                htask.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await htask
        for task in (pump_task, chrome_task):
            if task is not None:
                task.cancel()
                # CancelledError is a BaseException — suppress(Exception) misses
                # it; awaiting a just-cancelled task re-raises it.
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if sys.platform != "win32":
            for sig in signals_installed:
                with contextlib.suppress(NotImplementedError, RuntimeError):
                    loop.remove_signal_handler(sig)
        # WP-2 (ADR-0160) — flush any in-flight SettingsManager writes (the
        # setters are fire-and-forget asyncio tasks) so /settings + /scoped-models
        # changes are durable on disk before the loop tears down.
        if settings_manager is not None:
            with contextlib.suppress(Exception):
                await settings_manager.flush()
        with contextlib.suppress(Exception):
            await runtime_host.dispose()

    return 0


def _build_input_completer(
    get_routes: Callable[[], object],
    builtins: list[BuiltinCommand],
    cwd: str,
    get_ext_commands: Callable[[], list[tuple[str, str]]] | None = None,
    *,
    respect_gitignore: Callable[[], bool] | None = None,
    get_resources: Callable[[], ResourceCommands] | None = None,
    get_modal_commands: Callable[[], Iterable[str]] | None = None,
) -> Completer:
    """The merged input completer: slash commands ∪ descriptor routes ∪
    extension commands (issue #9) ∪ prompt templates and skills (#508) ∪
    ``@file`` path mentions (Sprint 6h₁₄a). Each sub-completer is inert outside
    its own trigger (``/`` vs ``@``), so merging them is safe.

    ``respect_gitignore`` is the ``/settings`` **Gitignore in @ menu** row (#238),
    handed down as a CALLABLE so the completer re-reads it per enumeration.
    ``None`` (older entrypoints / test fakes) keeps the default-on behaviour — and
    only because of the ``or (lambda: True)`` below: ``None`` reaching
    ``FileMentionCompleter`` is coerced to ``lambda: None``, which is FALSY, so
    deleting the guard flips the default OFF rather than leaving it ON (measured —
    the whole suite stays green).

    ``get_resources`` is ``run_tui``'s live read of the harness's templates
    and enabled skills (#508); ``None`` offers neither. ``get_modal_commands``
    names the stored management modals, which the input loop opens before it
    expands a template of the same name (#508 F1)."""

    from prompt_toolkit.completion import merge_completers

    from aelix_coding_agent.tui.completion import OffLoopFileMentionCompleter

    return merge_completers(
        [
            DescriptorCommandCompleter(
                get_routes,  # type: ignore[arg-type]
                builtins=builtins,
                get_ext_commands=get_ext_commands,
                get_resources=get_resources,
                get_modal_commands=get_modal_commands,
            ),
            # Issue #39: the @file completer does fuzzy whole-tree enumeration
            # (fd subprocess or an os.walk of up to 20k entries) on a cache miss.
            # Collect it in one worker so that runs OFF the prompt-toolkit
            # event-loop thread — a large monorepo or a stalled fd can no longer
            # freeze the UI / token stream while completing. The cheap slash
            # completer stays synchronous (instant).
            OffLoopFileMentionCompleter(
                FileMentionCompleter(cwd, respect_gitignore=respect_gitignore or (lambda: True))
            ),
        ]
    )


def _wire_descriptors(
    runtime_host: AgentSessionRuntime,
    chrome: AelixChrome,
    footer: AelixFooterData,
    context: AelixTUIContext,
    loop: asyncio.AbstractEventLoop,
    event_renderer: EventRenderer,
    builtins: list[BuiltinCommand],
    cwd: str,
    get_ext_commands: Callable[[], list[tuple[str, str]]] | None = None,
    *,
    respect_gitignore: Callable[[], bool] | None = None,
    get_resources: Callable[[], ResourceCommands] | None = None,
) -> tuple[Callable[[], None] | None, DescriptorRenderer | None]:
    """Build the descriptor registry + renderer, subscribe + emit one probe.

    Returns ``(unsubscribe, descriptor_renderer)``. The unsubscribe callable (or
    ``None`` when the runtime exposes no ``event_bus`` — e.g. headless test fakes)
    leaves all other run_tui behavior intact. ``refresh_footer`` is wired to the
    context's single footer composer so footer-segment descriptors don't clobber
    the ``⎇ branch`` line. The returned :class:`DescriptorRenderer` lets the input
    loop route ``/command`` lines that match a stored management-modal (§C).
    """

    event_bus = getattr(getattr(runtime_host.harness, "runtime", None), "event_bus", None)
    if event_bus is None:
        return None, None

    registry = DescriptorRegistry()
    renderer = DescriptorRenderer(
        chrome,
        footer,
        registry,
        loop=loop,
        refresh_footer=context._refresh_footer,
        event_bus=event_bus,
        confirm=lambda message: context.confirm("Confirm", message),
    )
    registry.on_apply = renderer.render
    registry.on_remove = renderer.clear

    # Surface built-ins ∪ the (live) descriptor command-routes through the input
    # completer. The completer reads ``renderer.command_routes`` by reference on
    # every keystroke (descriptors applied/removed after this point change
    # completions live); built-ins are static and win on a name clash (§B).
    # The modal commands are read from the same registry the input loop opens
    # them from (``_match_management_modal``), so a template a modal shadows is
    # not offered (#508 F1).
    chrome.set_command_completer(
        _build_input_completer(
            lambda: renderer.command_routes,
            builtins,
            cwd,
            get_ext_commands,
            respect_gitignore=respect_gitignore,
            get_resources=get_resources,
            get_modal_commands=lambda: _management_modal_commands(registry),
        )
    )

    # §B — late-bind the live tool-renderer-desc lookup onto the EventRenderer so
    # tool_execution_end can intercept matching tools by reference (descriptors
    # applied/removed later change interception live, like command-routes).
    event_renderer.get_tool_renderer_desc = lambda tool_name: _lookup_tool_renderer_desc(
        registry, tool_name
    )
    event_renderer.descriptor_renderer = renderer

    unsubscribe = event_bus.on("ui:list-modules", registry.collect)
    probe = ListModulesProbe()
    event_bus.emit("ui:list-modules", probe)
    return unsubscribe, renderer


def _lookup_tool_renderer_desc(
    registry: DescriptorRegistry, tool_name: str
) -> DescriptorEnvelope | None:
    """Return the stored tool-renderer-desc envelope matching ``tool_name`` (§B)."""
    for env in registry.by_kind("tool-renderer-desc"):
        if getattr(env.payload, "tool_name", None) == tool_name:
            return env
    return None


def _match_management_modal(
    descriptor_renderer: DescriptorRenderer, text: str
) -> DescriptorEnvelope | None:
    """Match a submitted prompt line to a stored management-modal command (§C).

    A ``/<command>`` line whose command equals a stored management-modal's
    ``command`` discriminator returns that envelope (so the shell opens it
    instead of prompting the model). Non-slash lines never match.
    """
    if not text.startswith("/"):
        return None
    # Guard on the split result: "/ " → [] (whitespace-only body), not an IndexError.
    parts = text[1:].split(maxsplit=1)
    command = parts[0] if parts else ""
    if not command:
        return None
    for env in descriptor_renderer.registry.by_kind("management-modal"):
        if getattr(env.payload, "command", None) == command:
            return env
    return None


def _management_modal_commands(registry: DescriptorRegistry) -> list[str]:
    """The commands the stored management modals open — what
    :func:`_match_management_modal` matches a submitted line against."""

    return [
        command
        for env in registry.by_kind("management-modal")
        if isinstance(command := getattr(env.payload, "command", None), str)
    ]


def _build_banner(
    harness: AgentHarness, cwd: str, *, prompt_file_paths: list[str] | None = None
) -> object:
    """Build the startup banner: the Aelix terminal-logo header + a panel with
    the runtime summary (model / base url / cwd / version) followed by compact
    [Context] / [Tools] / [Skills] / [Hooks] / [Extensions] sections and a hint.

    Sprint 6h₂₅ (ADR-0153, TUI v2 quick-wins WP-5). Everything is re-derived
    INSIDE this function from ``(harness, cwd)`` so the two call sites (fresh
    start + ``/resume`` re-banner) need not change. EVERY field read is
    ``getattr``-guarded / exception-suppressed: the headless ``_BannerHarness``
    fakes (and minimal real harnesses) lack ``skills`` / ``hooks`` /
    ``extension_runner`` / ``state``, so the banner MUST degrade to a dim
    ``none`` rather than raise.

    The model id reads ``harness.current_model.id``; degrades gracefully to
    ``unknown``. The block-art logo (:mod:`aelix_coding_agent.tui._logo`) is
    styled with Rich, so it degrades to plain text on no-color terminals.
    """
    from rich.box import ROUNDED
    from rich.console import Group
    from rich.panel import Panel

    from aelix_coding_agent.tui._logo import LOGO_ANSI, LOGO_TAGLINE, LOGO_TITLE

    model = getattr(harness, "current_model", None)
    model_id = getattr(model, "id", None) or "unknown"
    base_url = getattr(model, "base_url", "") or ""

    # Version: PEP 621 read via the CLI config (Pi parity). Import-guarded so a
    # broken/absent config never crashes the first frame.
    version = "unknown"
    try:
        from aelix_coding_agent.cli.config import VERSION as _VERSION

        version = _VERSION or "unknown"
    except Exception:  # noqa: BLE001 — banner must never raise
        version = "unknown"

    # Gradient block-art (ADR-0164): Text.from_ansi renders the embedded 24-bit
    # truecolor SGR escapes (cyan → blue → purple) — no style= override so the
    # gradient shows; degrades cleanly on no-color terminals.
    logo = Text.from_ansi(LOGO_ANSI)
    logo.append(f"\n {LOGO_TITLE}\n", style="bold")
    logo.append(f" {LOGO_TAGLINE}", style="dim")

    # === runtime summary =================================================
    # The body is assembled AFTER the section labels are computed (below) so the
    # separator rule can be sized to the widest rendered row; see the assembly
    # block at the end of this function.

    # === compact sections ================================================
    # [Context] — read off the ASSEMBLED SYSTEM PROMPT, not off the filesystem.
    #
    # This used to call ``discover_context_files(cwd)`` at render time and print
    # "AGENTS.md" whenever a file existed. Two defects, both measured:
    #
    #   (1) It cannot see ``--no-context-files`` / ``-nc``. That gate lives at
    #       ``cli/entry.py:2119``, ABOVE discovery, so the banner announced
    #       project context to a session whose prompt carried none.
    #   (2) Calling discovery a second time RE-EMITTED its stderr budget warnings
    #       (115 bytes per render on one oversized AGENTS.md) — a duplicate of
    #       what ``entry.py:2102`` already printed at startup, and one that
    #       interpolates the absolute path RAW: over a directory named
    #       ``proj\x1b]0;pwned\x07…`` both the ESC and the BEL reached stderr.
    #
    # :func:`split_project_context` fixes both — it answers from the prompt (so
    # ``-nc`` needs no plumbing down here) and it captures discovery's stderr
    # instead of letting it out twice. Any failure → 'none': the banner must
    # never crash startup, and claiming context we could not confirm is the
    # defect being closed.
    context_label = "none"
    try:
        from aelix_coding_agent.tui.project_context import split_project_context

        # Annotated rather than bare, matching ``commands._estimate_context_categories``:
        # ``getattr`` erases to ``object`` and the type gate rejects feeding that
        # to a ``str | None`` parameter (it did reject this line, before the
        # annotation). ``_action_get_system_prompt`` is ``() -> str``
        # (``harness/core.py:5197-5198``); the fakes in tests/tui lack it, hence
        # the ``callable`` guard rather than a plain call.
        prompt_getter: Callable[[], str] | None = getattr(
            harness, "_action_get_system_prompt", None
        )
        prompt = prompt_getter() if callable(prompt_getter) else None
        if split_project_context(prompt, cwd)[1].strip():
            context_label = "AGENTS.md"
    except Exception:  # noqa: BLE001
        context_label = "none"

    # Prompt-file paths are provenance from the build, never rediscovered here.
    # A superseded, denied or failed candidate must not be announced as loaded.
    if prompt_file_paths:
        labels = [sanitize_for_terminal(path) for path in prompt_file_paths]
        if context_label != "none":
            labels.append(context_label)
        context_label = ", ".join(labels)

    # [Tools] — SAME source the /tools command uses (``active_tool_views``): the
    # tools a turn actually sends, NOT every registered tool. Under ``--no-tools``
    # the registered list is still full while the model has none.
    tool_names: list[str] = []
    try:
        tool_names = [getattr(t, "name", str(t)) for t in active_tool_views(harness)]
    except Exception:  # noqa: BLE001
        tool_names = []
    if tool_names:
        preview = ", ".join(tool_names[:4])
        if len(tool_names) > 4:
            preview += ", …"
        tools_label = f"{len(tool_names)} active ({preview})"
    else:
        tools_label = "none"

    # [Skills] — count of the harness skill registry (commonly 0; that's fine).
    try:
        skills_count = len(getattr(harness, "skills", []) or [])
    except Exception:  # noqa: BLE001
        skills_count = 0
    skills_label = str(skills_count) if skills_count else "none"

    # [Hooks] — count distinct event types with at least one handler on the bus.
    hooks_count = 0
    try:
        hooks = getattr(harness, "hooks", None)
        handlers = getattr(hooks, "_handlers", None)
        if isinstance(handlers, dict):
            hooks_count = sum(1 for v in handlers.values() if v)
    except Exception:  # noqa: BLE001
        hooks_count = 0
    hooks_label = str(hooks_count) if hooks_count else "none"

    # [Extensions] — names of the runtime's loaded extensions (the user's
    # explicit "show which extensions are active" ask). Built-ins guardrail +
    # permission are always present in the real CLI, so this is non-empty there.
    ext_names: list[str] = []
    try:
        runner = getattr(harness, "extension_runner", None)
        for ext in getattr(runner, "extensions", []) or []:
            name = getattr(ext, "name", None)
            if name:
                ext_names.append(str(name))
    except Exception:  # noqa: BLE001
        ext_names = []
    ext_label = ", ".join(ext_names) if ext_names else "none"

    # === assemble the panel body =========================================
    # Sprint 6h₃₂ — three UX fixes over the ADR-0153 banner:
    #   1. ALIGN: the runtime-summary values (model / baseurl / cwd / version)
    #      now start at the SAME column as the section values below them — both
    #      groups left-pad their label to ``label_w`` then one space.
    #   2. DIM the summary LABELS (``model:`` … ``version:``) so the live values
    #      read first; the values keep the default (normal) weight.
    #   3. A separator RULE between the two groups. It is a Rich ``Rule`` (NOT a
    #      hand-sized ``"─" * n`` run): Rich sizes the rule to the resolved panel
    #      interior, so it can never overflow into an orphaned wrapped dash row
    #      when a row (e.g. a deep cwd / long base url) exceeds the terminal width
    #      (6h₃₂ adversarial review, ux LOW-1).
    from rich.rule import Rule

    label_w = 12  # widest section tag ("[Extensions]") sets the shared value column

    meta_rows: list[tuple[str, str]] = [("model:", model_id)]
    if base_url:
        meta_rows.append(("baseurl:", base_url))
    # ``cwd`` is DE-FANGED (issue #121). POSIX permits every byte but ``/`` and
    # NUL in a path component, so a directory that arrives with a ``git clone``
    # can carry an escape sequence, and this row prints it before the user has
    # typed anything. Rich is not a defence: rendering this banner over
    # ``proj\x1b]0;pwned\x07\x1b[31mZ`` through a ``no_color`` console emitted
    #
    #     │ cwd:         /tmp/…/proj\x1b]0;pwned\x1b[31mZ    │
    #
    # — BEL dropped, ESC passed straight through, i.e. an unterminated OSC that
    # then swallows whatever is printed next.
    #
    # SCOPED TO ``cwd``, and the scope is the issue's, not a safety finding about
    # the others. ``cwd`` is the only value on this panel that comes from a
    # FILENAME, which is what #121 was about. ``model_id`` / ``base_url`` (model
    # registry, and ``models.json`` is user-editable) and the ``[Extensions]``
    # names below are not obviously beyond an attacker's reach either — they were
    # simply not measured here, so nothing above should be read as clearing them.
    meta_rows.extend([("cwd:", sanitize_for_terminal(cwd)), ("version:", version)])

    section_rows: list[tuple[str, str]] = [
        ("[Context]", context_label),
        ("[Tools]", tools_label),
        ("[Skills]", skills_label),
        ("[Hooks]", hooks_label),
        ("[Extensions]", ext_label),
    ]

    # The summary block: dim labels + aligned values, no trailing newline so the
    # rule sits flush below it inside the Group.
    meta_text = Text()
    for i, (label, value) in enumerate(meta_rows):
        if i:
            meta_text.append("\n")
        meta_text.append(f"{label:<{label_w}} ", style="dim")
        meta_text.append(value)

    # The sections block + a blank line + the hint. Verified against chrome.py key
    # bindings: the c-c handler interrupts while running and clears the buffer when
    # idle; an idle empty-buffer Ctrl+C twice (within 2s) exits (#66 item 2) —
    # advertise both.
    sections_text = Text()
    for tag, value in section_rows:
        sections_text.append(f"{tag:<{label_w}} ", style="bold cyan")
        sections_text.append(value, style="dim" if value == "none" else "")
        sections_text.append("\n")
    sections_text.append("\n")
    sections_text.append(
        "/help for commands • Ctrl+C to interrupt • Ctrl+C twice to exit",
        style="dim",
    )

    panel = Panel(
        Group(meta_text, Rule(style="dim", characters="─"), sections_text),
        box=ROUNDED,
        border_style="cyan",
        expand=False,
    )

    # Logo header, a blank spacer line, then the info panel.
    return Group(logo, Text(), panel)


async def _output_pump(queue: asyncio.Queue[tuple[str, object]], chrome: AelixChrome) -> None:
    """Apply tagged output commands in order: commit → scrollback, tail → widget.

    Sprint 6h₂₄ — flicker fix. The pump drains every item the queue can offer
    without blocking after the first ``await queue.get()`` and groups the
    drain's ``commit`` items into ONE ``print_above_many`` call (one
    ``in_terminal()`` suspend per drain, regardless of how many committed
    lines arrived together).

    Flicker fix round 3 — atomic tail handoff. A ``tail`` item is a
    full-window REPLACEMENT (never appended content), and nothing paints
    mid-drain (the chrome repaints after the batch flush), so only the LAST
    tail of a drain can ever become visible — intermediate tails are dead
    states, and commits may safely coalesce ACROSS them (commit order is
    preserved; the old flush-per-tail split just cost extra suspends). The
    last tail is applied INSIDE the batch's suspend via ``apply_before_redraw``
    so the exit repaint already shows the new window: stable lines leave the
    live window in the same painted frame that lands them in scrollback, and
    the final commit+clear stops flashing the answer twice (scrollback + the
    still-populated window) before the collapse. The queue-ordering guarantee
    (tail-clear never paints before its text reaches scrollback — see the
    output-queue seam comment) now holds by construction: they are one frame.
    """

    # #701 (ADR-0292) — ``after_stream`` lines (what a command run mid-turn
    # prints) wait while the answer's live window is up, and land under it when
    # the window is committed and cleared, or at a ``release``: committed at
    # once, they printed above the whole answer still being written.
    stream_live = False
    held: list[object] = []

    while True:
        first = await queue.get()
        items: list[tuple[str, object]] = [first]
        # Drain any items already in the queue WITHOUT awaiting — they arrived
        # while we were processing the prior batch and would otherwise each
        # trigger their own in_terminal suspend.
        while True:
            try:
                items.append(queue.get_nowait())
            except asyncio.QueueEmpty:
                break

        pending: list[object] = []
        tail_seen = False
        tail_ansi = ""
        # #596 (ADR-0287) — the ``!`` pending area is a full replacement too,
        # applied in the same frame as the batch: a block that settles leaves it
        # in the frame that lands it in the transcript.
        rows_seen = False
        pending_rows: list[str] = []
        pending_spacer = False
        pending_hint: int | None = None
        for kind, payload in items:
            if kind == "commit":
                pending.append(payload)
            elif kind == "after_stream":
                (held if stream_live else pending).append(payload)
            elif kind == "release":
                pending.extend(held)
                held.clear()
            elif kind == "tail":
                tail_seen = True
                tail_ansi = payload if isinstance(payload, str) else ""
                stream_live = bool(tail_ansi)
                if not stream_live and held:
                    # The window's text is in ``pending`` already (the renderer
                    # commits it before it clears the tail): these go under it.
                    pending.extend(held)
                    held.clear()
            elif kind == "pending":
                # #668 — ``(rows, spacer, hint row)`` from the queued lines, which
                # draw the area in ``run_tui``; the bare rows from a lane of its own.
                rows_seen = True
                rows, spacer, hint = (
                    payload if isinstance(payload, tuple) else (payload, False, None)
                )
                pending_rows = list(rows) if isinstance(rows, list) else []
                pending_spacer = bool(spacer)
                pending_hint = hint if isinstance(hint, int) else None

        def _apply_tail(
            ansi: str = tail_ansi,
            rows: list[str] = pending_rows,
            spacer: bool = pending_spacer,
            hint: int | None = pending_hint,
            tail: bool = tail_seen,
            pending_area: bool = rows_seen,
        ) -> None:
            # Default-arg binding: freezes THIS drain's tail for the callback
            # (a bare closure over the loop variable would be a B023 hazard).
            if tail:
                chrome.set_widget("__stream__", ansi.split("\n") if ansi else None, above=True)
            if pending_area:
                chrome.set_pending_rows(rows, spacer=spacer, hint_row=hint)

        live_seen = tail_seen or rows_seen
        if pending:
            try:
                await chrome.print_above_many(
                    pending,
                    apply_before_redraw=_apply_tail if live_seen else None,
                )
            except Exception:  # noqa: BLE001 — the pump must never die, and a
                # failed flush must not strand a stale live window: the hook
                # runs AFTER the prints inside print_above_many, so an error
                # there means the tail was not applied. Re-apply it here —
                # set_widget is an idempotent full replacement, so even a
                # double apply is harmless.
                if live_seen:
                    _apply_tail()
        elif live_seen:
            _apply_tail()


async def _input_loop(
    runtime_host: AgentSessionRuntime,
    chrome: AelixChrome,
    output_queue: asyncio.Queue[tuple[str, object]],
    renderer: EventRenderer,
    descriptor_renderer: DescriptorRenderer | None,
    command_ctx: CommandContext,
    *,
    cwd: str,
    dispatch: CommandDispatchService | None = None,
    settings_manager: SettingsManager | None = None,
    save_implicit_trust_after_reload: Callable[[], bool] | None = None,
    read_only: bool = False,
    late_route: LateRoute | None = None,
    skill_off_reason: Callable[[str], str | None] | None = None,
    extension_control: ExtensionControl | None = None,
    bound_shortcuts: frozenset[str] | None = None,
    shell_lane: ShellLane | None = None,
    typed_prompt: dict[str, str | None] | None = None,
    mid_turn_state: dict[str, int] | None = None,
    mid_turn_tasks: set[asyncio.Task[None]] | None = None,
    queue_line: Callable[[str, SubmittedLine, str], None] | None = None,
    jobs_ui: Any = None,
) -> None:
    """Read → classify → drive the harness, one turn at a time.

    ``settings_manager`` (#115) is threaded only for
    ``get_enable_skill_commands()``, the gate on ``/skill:<name>``. ``None``
    means "no manager", which reads as enabled — the same default
    ``get_enable_skill_commands`` itself returns, so a caller that omits it
    gets the setting's documented default rather than a silent off.

    That read happens INSIDE the loop below, once per turn, off the very object
    the nested ``_open_settings`` writes — which is what makes the ``/settings``
    row LIVE (#244) rather than "applies next launch", as its copy claimed from
    #84 (``d41fccb``, 2026-08-18) until #244. Do not hoist it above the
    ``while``: a cached value would put
    the row back to needing a restart, and the row now says it does not.
    """

    # Issue #9 — surface bindings for extension-command output: a handler's
    # str-return and any failure commit to scrollback (a handler's own ctx.ui
    # toasts/dialogs flow through the separately-bound TUI ui).
    # #701 — and under the answer while one runs mid-turn (ADR-0292 D6).
    ext_command_bindings = CommandSurfaceBindings(
        emit_text=lambda s: output_queue.put_nowait((_commit_kind(), Text(s))),
        emit_error=lambda s: output_queue.put_nowait(
            (_commit_kind(), Text(s, style="bold red"))
        ),
    )

    def _commit_kind() -> str:
        return "after_stream" if open_state["open"] else "commit"

    # #189 — imported once per loop, not once per turn. Local rather than
    # module-level for the same reason the other three call sites in this file
    # are local: ``core.runnable_models`` pulls the provider registry in, and
    # ``tui.shell`` is imported on paths that must not pay for it.
    from aelix_coding_agent.core.runnable_models import (
        turn_refusal,
        unsupported_message,
    )

    # #596 (ADR-0287) — every ``!`` record goes through a lane, this loop's own
    # included (Codex 596-01); ``run_tui`` hands its own in.
    lane = shell_lane
    if lane is None:
        lane = ShellLane(
            busy=lambda: chrome.running,
            current_harness=lambda: runtime_host.harness,
            commit=lambda r: output_queue.put_nowait(("commit", r)),
            show=lambda rows: output_queue.put_nowait(("pending", rows)),
            theme=lambda: None,
            width=lambda: terminal_columns(chrome),
            output_text=renderer.user_bash_output,
        )

    # #701 (ADR-0292) — a ``/`` line Entered while a turn runs. This loop is
    # parked in ``harness.prompt`` then, so the chrome asks here before it
    # steers: a command never reaches the model as text. The read-only and
    # setting built-ins (``MID_TURN_RUNS``) and an extension's commands run now,
    # in a task of their own, and an extension's panel opens; ``/quit`` stops the
    # answer and quits; a template or
    # ``/skill:<name>`` is expanded and its text steered (Alt+Enter: queued as a
    # follow-up), as pi's ``prompt(text, {streamingBehavior})`` does; the rest
    # are refused with the line kept and the reason under the input. Only while
    # THIS loop runs a turn: under a running command the line is queued as the
    # next input, as before (``_enqueue``).
    turn_active = {"v": False}
    quit_after_turn = {"v": False}
    # #701 (Codex 701-handler-survives-quit) — ``run_tui`` holds the set and
    # cancels what is still open when the TUI closes.
    running_mid_turn: set[asyncio.Task[None]] = mid_turn_tasks if mid_turn_tasks is not None else set()
    open_state = mid_turn_state if mid_turn_state is not None else {"open": 0}

    def _mid_turn_refused(word: str, why: str) -> tuple[str, str]:
        return ("refused", f"/{word} can't run until the answer ends — {why}")

    def _mid_turn_command(line: SubmittedLine) -> tuple[str, str] | None:
        if not turn_active["v"]:
            return None
        parsed = classify_submitted(line)
        typed = str(line).strip()
        if parsed.kind == "quit":
            # Verify V1 — pi runs ``/quit`` ahead of its streaming branch
            # (``interactive-mode.ts:3455``, ``:3493``): the answer is stopped as
            # a signal stops it, and the loop returns once ``prompt`` does.
            quit_after_turn["v"] = True
            chrome.note_interrupt()  # #775: no delegation moves from here on
            asyncio.ensure_future(_safe_abort_until_idle(runtime_host.harness))
            return ("ran", "")
        if parsed.kind == "reload":
            word = slash_word(typed) or parsed.kind
            command = match_command(typed, command_ctx.commands)
            why = mid_turn_refusal(command, "") if command is not None else None
            return _mid_turn_refused(word, why or "it can run only when the answer is over")
        if parsed.kind != "prompt" or parsed.literal or not parsed.text.startswith("/"):
            return None
        text = parsed.text
        word = slash_word(text)
        if not word:
            return None  # a bare ``/``: text, as at idle
        command = match_command(text, command_ctx.commands)
        if command is not None and command.handler is not None:
            args = text[len("/" + word) :].strip()
            why = mid_turn_refusal(command, args)
            if why is not None:
                return _mid_turn_refused(word, why)
            _run_mid_turn(command, args)
            return ("ran", "")
        names: set[str] = set()
        if dispatch is not None:
            with contextlib.suppress(Exception):
                names = {name for name, _desc in dispatch.list_commands()}
        if text[1:].split(" ", 1)[0] in names:
            # Verify V2 — pi ``agent-session.ts:2144-2153``: an extension's
            # command runs at once, even while the model answers, and is never
            # sent to it. The dispatch the idle path below uses.
            _run_mid_turn_extension(text)
            return ("ran", "")
        if (
            descriptor_renderer is not None
            and (modal := _match_management_modal(descriptor_renderer, text)) is not None
        ):
            # Verify F4 — an extension's panel opens as the ``/skill`` and
            # ``/tool`` panels do: ``open_modal`` mounts it through
            # ``show_modal``, so a dialog the turn opens goes over it and hands
            # it back, and its close names its own modal (ADR-0292 D7).
            descriptor_renderer.open_modal(modal)
            return ("ran", "")
        harness = runtime_host.harness
        expanded = None
        with contextlib.suppress(Exception):
            expanded = expand_resource_command(
                text,
                skills=getattr(harness, "skills", None) or (),
                templates=getattr(harness, "prompt_templates", None) or (),
                skill_commands_enabled=(
                    settings_manager.get_enable_skill_commands()
                    if settings_manager is not None
                    else True
                ),
            )
        if expanded is not None:
            # Verify V2 — pi ``agent-session.ts:2196-2198``: the expansion is
            # what is steered, as at idle it is what is sent; the pending row and
            # the echo show the typed line, as the idle echo does.
            kind = "follow_up" if getattr(line, "after_turn", False) else "steer"
            if queue_line is not None:
                queue_line(kind, line, expanded)
                return ("ran", "")
            target = chrome.on_steer if kind == "steer" else chrome.on_follow_up
            if target is None:
                return _mid_turn_refused(word, "it sends a message of its own")
            target(SubmittedLine(expanded, ParsedInput("prompt", expanded, literal=True)))
            return ("ran", "")
        off = None
        if skill_off_reason is not None and text.startswith("/skill:"):
            off = skill_off_reason(text[len("/skill:") :].partition(" ")[0])
        return ("refused", off or f"Unknown command: /{word} — type /help")

    def _spawn_mid_turn(work: Awaitable[None]) -> None:
        task = asyncio.ensure_future(work)
        running_mid_turn.add(task)
        task.add_done_callback(running_mid_turn.discard)

    def _run_mid_turn_extension(text: str) -> None:
        async def _go() -> None:
            open_state["open"] += 1
            try:
                if dispatch is not None:
                    await dispatch.try_execute(text, ext_command_bindings)  # never raises
            finally:
                open_state["open"] -= 1

        _spawn_mid_turn(_go())

    def _run_mid_turn(command: BuiltinCommand, args: str) -> None:
        async def _go() -> None:
            # The model and the level are read when a run of the model starts
            # (``AgentLoopConfig``): a steer, a tool result or a follow-up joins
            # the run that is going, and a retry of this message starts a new one
            # (Codex 701-thinking-retry). So a setter run here says on its own
            # line, while this turn runs, that it applies from the next message
            # (``setter_line``); a second line said it twice (fix round 2). Set
            # in this task's own context: the picker or panel it awaits reads it.
            MID_TURN.set(lambda: turn_active["v"])
            open_state["open"] += 1
            try:
                await command.handler(command_ctx, args)  # type: ignore[misc]
            except CommandInterrupted:
                return
            except Exception as exc:  # noqa: BLE001 — said, never raised out of a task
                output_queue.put_nowait(
                    ("after_stream", Text(f"✖ /{command.name} failed: {exc}", style="bold red"))
                )
                return
            finally:
                open_state["open"] -= 1

        _spawn_mid_turn(_go())

    chrome.on_mid_turn_command = _mid_turn_command

    async def _notice_turn() -> None:
        """#722 (ADR-0293) — the turn the notice waker asked for, run as a typed line's is."""

        harness = runtime_host.harness
        await lane.settle(from_loop=True)
        renderer.take_run_end()
        chrome.set_running(True)
        turn_active["v"] = True
        jobs_ui.busy = True
        raised = False
        try:
            jobs_ui.after_turn(await harness.prompt_notices())
        except Exception as exc:  # noqa: BLE001 — surface + survive, as a typed turn does
            raised = True
            renderer.finalize()
            if renderer.take_reported_error() != str(exc):
                output_queue.put_nowait(("commit", Text(f"✖ {exc}", style="bold red")))
        finally:
            jobs_ui.busy = False
            turn_active["v"] = False
            output_queue.put_nowait(("release", None))
            chrome.set_running(False)
        await lane.settle(from_loop=True)
        run_seen, run_stop = renderer.take_run_end()
        seconds = chrome.last_run_seconds
        if (run_seen or raised) and seconds is not None:
            outcome = "failed" if raised or run_stop == "error" else "stopped" if run_stop == "aborted" else "done"
            output_queue.put_nowait(("commit", turn_end_line(outcome, seconds, time.time())))

    while True:
        # #596 — the ``!`` blocks a command (``/compact``, ``/reload``, …) or a
        # turn held reach the transcript and the model now, before the next
        # line — before Ctrl+D too (Codex 596-04).
        lane.command_running = False
        await lane.settle(from_loop=True)
        # #722 — parked: the notice waker may queue its item now (G1).
        if jobs_ui is not None:
            jobs_ui.parked = True
            jobs_ui.maybe_wake()
        try:
            line = await chrome.get_input()
        except EOFError:
            return  # Ctrl+D exits
        finally:
            if jobs_ui is not None:
                jobs_ui.parked = False
        if jobs_ui is not None and jobs_ui.is_wake(line):
            # Its gates again, as the loop takes it: a dialog that opened (or a
            # turn that started) since it was queued drops it (G2, G1).
            if jobs_ui.take():
                await _notice_turn()
                if quit_after_turn["v"]:
                    return
            continue

        # W-review HIGH-1 (Sprint 6h₂₃, ADR-0131): if the external editor is
        # still applying its result, any line that was buffered/pasted into
        # the parent TTY while the editor owned it (Enter, /quit, etc.) MUST
        # NOT drive a turn or escape the editor session. Silently drop the
        # line — the editor will overwrite the buffer in a moment via
        # ``set_editor_text``. ``quit``/``reload``/``empty`` are also dropped
        # since they'd race the editor's set_editor_text.
        if command_ctx.is_editor_open is not None and command_ctx.is_editor_open():
            continue

        # #596 — classified as the input drew it (``SubmittedLine``), not by
        # re-reading the expanded text (verify V1).
        parsed = classify_submitted(line)
        harness = runtime_host.harness
        # While this line is handled, a ``!`` Entered meanwhile runs at once and
        # its record waits (ADR-0287 D6, Codex 596-05) — except for a ``!`` line,
        # whose own record is written as soon as it ends.
        lane.command_running = parsed.kind not in ("bash", "bash_transient", "empty")
        after_turn = lane.next_after_turn() if getattr(line, "after_turn", False) else None
        # #115 — the text that reaches the model. Identical to what was typed
        # for every line except an expanded ``/skill:<name>`` / ``/<template>``,
        # which rewrites this while the ECHO below still shows the typed line.
        prompt_text = parsed.text

        if parsed.kind == "quit":
            return
        if parsed.kind == "empty":
            continue
        if parsed.kind == "reload":
            # Issue #24 / #53 — LIVE BY DEFAULT (go-live, ADR-0177). With
            # AELIX_RELOAD_REBUILD unset, `_reload_rebuild_enabled()` is True, so
            # /reload routes through the full factory-rebuild reload: it
            # re-discovers on-disk extensions, meaning an agent-written extension
            # goes live WITHOUT a process restart (the #53 moat). Setting
            # AELIX_RELOAD_REBUILD to a falsy value (0/false/no/off) is the
            # kill-switch that falls back to the cheap resources-discover
            # refresh. runtime.reload() wait_for_idle()s and the input loop is
            # serialized, so no extra mid-turn guard is needed.
            if _reload_rebuild_enabled():
                # #25 (ADR-0284 D6) — what the extensions were before, so the
                # line below says what this reload changed; and a reload that
                # raises says how far it got (Codex F08) instead of escaping.
                # #704 — and what the model had, for the line every success leaves.
                before = _reload_before(runtime_host, extension_control)
                before_harness = runtime_host.harness
                try:
                    await runtime_host.reload()
                except Exception as exc:  # noqa: BLE001 — said, never raised into the loop
                    # #663 (ADR-0289) — the line says what runs now: the new
                    # build, the previous settings, or nothing until /reload works.
                    outcome = reload_outcome(
                        exc, replaced=runtime_host.harness is not before_harness
                    )
                    failure = reload_failure_text(
                        _RELOAD_PHASE_WORDS.get(str(getattr(runtime_host, "reload_phase", "") or "")),
                        exc,
                        outcome,
                    )
                    lines = [("yellow" if outcome == "applied" else "bold red", failure)]
                    if extension_control is not None:
                        extension_control.holder["reload_failure"] = failure
                        if outcome != "stopped":
                            # A build was committed (the new one, or the one on the
                            # previous settings): what it changed is true.
                            lines += reload_lines(
                                before.inventory,
                                extension_control.inventory(),
                                launch=extension_control.launch,
                                bound_shortcuts=bound_shortcuts,
                            )
                    output_queue.put_nowait(
                        ("commit", _reload_text(lines, terminal_columns(chrome)))
                    )
                    if before.was_stopped and getattr(runtime_host, "stopped", None) is None:
                        # #663 (verify V6) — a build was installed, the new one or
                        # the one on the previous settings: the stop is over too.
                        output_queue.put_nowait(
                            ("commit", Text("✓ aelix is running again", style="green"))
                        )
                    continue
                for entry in reload_success_commits(
                    runtime_host,
                    before,
                    extension_control=extension_control,
                    bound_shortcuts=bound_shortcuts,
                    width=terminal_columns(chrome),
                ):
                    output_queue.put_nowait(("commit", entry))
            else:
                before_buckets = _reload_buckets(harness)
                try:
                    await harness.reload_resources()
                except Exception as exc:  # noqa: BLE001 — #663: said, never raised into the loop
                    failure = reload_failure_text(_RELOAD_PHASE_WORDS["resources"], exc, "kept")
                    output_queue.put_nowait(
                        ("commit", _reload_text([("bold red", failure)], terminal_columns(chrome)))
                    )
                    continue
                success = reload_success_line(
                    before_buckets,
                    _reload_buckets(harness),
                    what="the extensions' resources (AELIX_RELOAD_REBUILD is off)",
                )
                output_queue.put_nowait(
                    ("commit", _reload_text([("green", success)], terminal_columns(chrome)))
                )
            # #240, #112 — after both arms (``_after_reload_commits``).
            for entry in _after_reload_commits(command_ctx, save_implicit_trust_after_reload):
                output_queue.put_nowait(("commit", entry))
            continue
        # Sprint 6h₁₂a (ADR-0110) — a `prompt`-kind `/`-line resolves through the
        # command core BEFORE going to the model: (1) built-in registry handler,
        # (2) descriptor management-modal (§C), (3) else an "unknown command" hint
        # (a bare /x is NOT sent to the model). quit/exit/reload are already
        # handled above via parse_input_line (which stays PURE for cli/repl.py);
        # their metadata-only registry entries never reach this branch.
        # #667 — a line that began with a collapsed paste is not a command,
        # whatever the paste begins with (``literal``): no name was on screen.
        if parsed.kind == "prompt" and parsed.text.startswith("/") and not parsed.literal:
            command = match_command(parsed.text, command_ctx.commands)
            if command is not None and command.handler is not None:
                # args = the text after the command word (Sprint 6h₁₂d). The
                # word is isolated by slash_word so this can never disagree with
                # the dispatch on what the typed command word was.
                args = parsed.text[len("/" + slash_word(parsed.text)) :].strip()
                await command.handler(command_ctx, args)
                continue
            # Issue #9: extension-registered commands run HERE — after built-ins
            # (so a built-in always wins a name collision, pi parity) and BEFORE
            # the descriptor modal / "unknown command" fallback. A handled/errored
            # command suppresses the model turn; only a true miss (NOT_A_COMMAND)
            # falls through.
            if dispatch is not None:
                ext_result = await dispatch.try_execute(parsed.text, ext_command_bindings)
                if ext_result.outcome is not DispatchOutcome.NOT_A_COMMAND:
                    continue
            if descriptor_renderer is not None:
                modal = _match_management_modal(descriptor_renderer, parsed.text)
                if modal is not None:
                    descriptor_renderer.open_modal(modal)
                    continue
            # #115 — ``/skill:<name>`` and ``/<prompt-template>`` are the
            # user-initiated half of the resource channel. They do NOT dispatch
            # to a handler: they EXPAND into the text of this turn, so they fall
            # through to the prompt path below instead of ``continue``-ing.
            #
            # Placed last among the command arms on purpose: a built-in and an
            # extension command both outrank a template of the same name (the
            # built-ins-win rule this chain already documents), and a skill
            # cannot collide at all because it is namespaced under ``skill:``.
            #
            # ``getattr`` for both lists, matching how this module already
            # reads every optional harness surface (``bind_login_registries``
            # and friends). Not politeness: this runs on the UNKNOWN-COMMAND
            # path, so an ``AttributeError`` here would propagate out of
            # ``_input_loop`` and take down the whole REPL — for a mistyped
            # slash command. Measured: a duck-typed harness without ``skills``
            # made ``/unknown`` kill the session instead of printing a hint.
            expanded = expand_resource_command(
                parsed.text,
                skills=getattr(harness, "skills", None) or (),
                templates=getattr(harness, "prompt_templates", None) or (),
                skill_commands_enabled=(
                    settings_manager.get_enable_skill_commands()
                    if settings_manager is not None
                    else True
                ),
            )
            if expanded is None:
                # #511 (ADR-0279 D12) — a skill that exists but is OFF is refused
                # by name, never expanded and never "Unknown command": the panel
                # is the one place to turn it back on.
                off = None
                if skill_off_reason is not None and parsed.text.startswith("/skill:"):
                    off = skill_off_reason(parsed.text[len("/skill:") :].partition(" ")[0])
                label = "/" + slash_word(parsed.text)
                output_queue.put_nowait(
                    (
                        "commit",
                        Text(
                            off or f"Unknown command: {label} — type /help",
                            style="yellow",
                        ),
                    )
                )
                continue
            # The TYPED line is what gets echoed; the expansion is what the model
            # receives. Echoing the expansion would paste a whole SKILL.md body
            # into the transcript on every invocation.
            prompt_text = expanded
        # #663 (ADR-0289) — a stopped runtime: the harness still installed was
        # torn down by a rebuild that failed, gates and all. Every line that
        # would run something is refused; the /-commands above still work. An
        # Alt+Enter ``!`` queued before the stop is refused in its own block, so
        # it leaves the pending area (#596).
        stopped = getattr(runtime_host, "stopped", None)
        if isinstance(stopped, str) and parsed.kind in ("bash", "bash_transient", "prompt"):
            if after_turn is not None:
                lane.refuse(after_turn, f"✖ {stopped}")
            elif parsed.kind != "prompt" and parsed.text:
                # #682 — the refusal under the command it refuses, which was
                # nowhere on screen (the input clears on Enter).
                sigil = "!!" if parsed.kind == "bash_transient" else "!"
                lane.refuse_line(sigil, parsed.text, f"✖ {stopped}")
            else:
                output_queue.put_nowait(
                    (
                        "commit",
                        _reload_text([("bold red", f"✖ {stopped}")], terminal_columns(chrome)),
                    )
                )
            continue
        # #137 / ADR-0244 — read-only. Everything that only READS has already
        # run and ``continue``d above: ``/``-commands, /quit, /reload, the
        # descriptor modals. What is left is the two kinds of line that append
        # to the session — a ``!`` bash line (#299: a ``custom_message`` entry,
        # so its output reaches the model in this turn and on every later
        # resume) and a prompt (it records the user message and every entry the
        # turn produces). ``!!`` records nothing and is still refused with them:
        # a read-only terminal is read-only, and admitting one of the two bash
        # forms would be a worse answer than one consistent
        # sentence. Refused here rather than letting the storage raise, so the
        # user gets one sentence instead of a ``SessionError`` surfacing
        # mid-turn under a live spinner.
        if parsed.kind in (
            "bash",
            "bash_transient",
            "prompt",
        ) and _session_refuses_writes(runtime_host, at_startup=read_only):
            if after_turn is not None:
                lane.refuse(after_turn, _READ_ONLY_REFUSAL)
            else:
                output_queue.put_nowait(("commit", Text(_READ_ONLY_REFUSAL, style="yellow")))
            continue

        if parsed.kind in ("bash", "bash_transient"):
            if parsed.text:
                # #596 — through the lane, so its record is held when something
                # started while it ran, and written under the harness's
                # ``idle_write`` otherwise (Codex 596-01/02). An Alt+Enter line
                # (``after_turn``) waits for a turn an extension runs; any line
                # waits for a ``!`` command still running (one at a time, V10).
                block = after_turn or lane.begin(
                    "!!" if parsed.kind == "bash_transient" else "!",
                    parsed.text,
                    state="queued",
                )
                if after_turn is not None:
                    wait_for_idle = cast(
                        "Callable[[], Awaitable[None]] | None",
                        getattr(harness, "wait_for_idle", None),
                    )
                    if wait_for_idle is not None:
                        await wait_for_idle()
                await lane.wait_until_quiet()
                await lane.run(block, cwd=cwd)
            continue

        # prompt — drive a full turn while the chrome stays live (spinner on).
        # A failed turn must not kill the REPL (parity with run_print_mode).
        # Echo the user's own line into the transcript (Sprint 6h₁₂b) so the
        # assistant reply has its visible question above it — prompt path only
        # (bash / commands / empty already returned/continued before here).
        output_queue.put_nowait(
            ("commit", render_user_message(parsed.text, width=renderer.render_width()))
        )
        # #189 — the ONLY turn-entry point in the product with no runnability
        # gate. ``/model`` (commands.py), the picker (model_picker.py),
        # ``/agents use`` (agents/service.py) and print/json mode
        # (cli/entry.py) all refuse an unrunnable model with an actionable
        # line; this path drove straight into the loop, where the kernel's
        # ``No provider registered for api='unknown'`` was the first thing a
        # first-run user ever read. Same predicate as those four, so the four
        # answers stay consistent — and ``is_runnable`` fails OPEN (unknown
        # adapter set ⇒ runnable), so an embedder that registers late is never
        # blocked by it.
        turn_model = getattr(harness, "current_model", None)
        if turn_model is not None and turn_refusal(turn_model) is not None:
            # Two audiences, discriminated exactly as entry.py:5193-5209 and
            # the first-run wizard already do it: an EMPTY ``get_available()``
            # is the zero-credential user the wizard just spoke to, and
            # ``unsupported_message``'s "check the model id and provider
            # spelling, or define the provider in models.json" is written for
            # the #98 typo — advice that is actively wrong for someone who
            # never typed a model id. A NON-EMPTY catalogue means they do have
            # credentials and picked something this build cannot run.
            available: list[Any] = []
            registry = getattr(command_ctx, "model_registry", None)
            if registry is not None:
                with contextlib.suppress(Exception):
                    available = list(registry.get_available())
            held = late_route.held(turn_model) if late_route is not None else None
            if held is not None:
                # #367 — the session is held because the launch inputs land on
                # a provider ``session_start`` registered: say that, not the
                # generic unknown-protocol text (it names models.json).
                advice = Text(f"✖ {held.notice}", style="bold red")
            elif available:
                advice = Text(
                    f"✖ {unsupported_message(turn_model)}\n  Run /model to select a working model.",
                    style="bold red",
                )
            else:
                advice = Text(
                    "No provider configured. Run /login to add one.",
                    style="yellow",
                )
            output_queue.put_nowait(("commit", advice))
            continue
        # #376 — a model an ``input`` handler switched to that cannot run (no
        # adapter) is refused by the harness itself, after that hook and before
        # anything is written (``set_prompt_check``, pi's order):
        # ``harness.prompt`` raises, and the ``except`` below prints it. The
        # #189 gate above keeps structural advice. Auth is checked only after
        # input handling, so InputHandled needs no credential (#416).

        # #596 — no await between this and ``set_running(True)``: a ``!``
        # record still being written finishes first, and one that finishes
        # later sees the turn running and waits for the settle after it.
        await lane.settle(from_loop=True)
        # #702 (verify V8, Codex 702-hook-handled) — the run the renderer saw
        # before this line is not this turn's: an extension's turn (#674,
        # ``send_message(trigger_turn=True)``) starts one too, and a line an
        # ``input`` hook handles below starts none.
        renderer.take_run_end()
        chrome.set_running(True)
        turn_active["v"] = True
        turn_raised = False
        if typed_prompt is not None:
            typed_prompt["line"] = line
        try:
            await harness.prompt(prompt_text, source="interactive")
        except Exception as exc:  # noqa: BLE001 — surface + survive a failed turn
            turn_raised = True
            renderer.finalize()  # commit partial + clear the live stream window
            # #189 — the harness both RENDERS this failure (it synthesises a
            # message_end the renderer prints) and RE-RAISES it for us, so an
            # unguarded print here is the second copy of the same line. Compare
            # the text, not a flag: identical ⇒ already on screen, different ⇒
            # the renderer never saw this one and we are the only chance to
            # show it. See ``EventRenderer.take_reported_error``.
            if renderer.take_reported_error() != str(exc):
                output_queue.put_nowait(
                    ("commit", Text(f"✖ {exc}", style="bold red"))
                )
        finally:
            turn_active["v"] = False
            # #701 — whatever a mid-turn command printed is under the answer now.
            output_queue.put_nowait(("release", None))
            chrome.set_running(False)
            if typed_prompt is not None:
                typed_prompt["line"] = None
        if quit_after_turn["v"]:
            return  # #701 — a ``/quit`` Entered mid-turn stopped this turn

        # #596 — the ``!`` commands run during the turn reach the transcript and
        # the model now, after the turn's last message and before the next
        # request (pi flushes ``_pendingBashMessages`` when its run ends).
        await lane.settle(from_loop=True)
        # #702 — the working row is gone; what it said stays as one dim line:
        # how the turn ended, how long it took, when. After the ``!`` records
        # above, which ran inside the turn. Only a run that started, or one
        # that raised (its ``✖`` line is above): an ``input`` hook that handled
        # the line ran no turn.
        run_seen, run_stop = renderer.take_run_end()
        seconds = chrome.last_run_seconds
        if (run_seen or turn_raised) and seconds is not None:
            outcome = (
                "failed"
                if turn_raised or run_stop == "error"
                else "stopped"
                if run_stop == "aborted"
                else "done"
            )
            output_queue.put_nowait(("commit", turn_end_line(outcome, seconds, time.time())))
        # #240 — a turn that failed may have failed on a stale credential, so
        # drop the resolved ``!command`` values and let the next request re-fork.
        #
        # OUTSIDE the ``except``, and that is the whole point. The first cut of
        # this put the clear in the except arm on the belief that "a live
        # session sees a turn fail for ANY reason" there; review measured the
        # opposite for the one failure it was built for. Every shipping adapter
        # converts a provider failure into an ``AssistantErrorEvent``
        # (``providers/openai_completions.py``'s ``except Exception`` → ``yield
        # AssistantErrorEvent``), ``loop.py`` returns on the resulting
        # ``stop_reason == "error"``, and ``harness.prompt`` therefore RETURNS
        # NORMALLY for a 401. Measured against a real ``AgentHarness`` fed a
        # 401-shaped error event: no exception, terminal ``stop_reason
        # == "error"``. So the trigger is the terminal message the renderer saw,
        # with the raising path kept as the second arm (a hook error, a busy
        # harness, a stream that ended with no result — none of those synthesise
        # a message_end this renderer can read).
        #
        # ``take_…`` first, unconditionally: ``or`` short-circuits, and the flag
        # must be drained on the raising path too or it would arm the next turn.
        # The registry is re-read off ``command_ctx`` — the binding earlier in
        # this loop is inside a branch that ``continue``s.
        if renderer.take_turn_ended_in_error() or turn_raised:
            clear_command_value_cache(
                getattr(command_ctx, "model_registry", None)
            )


async def _safe_abort(harness: AgentHarness, *, withdraw_unanswered: bool = False) -> None:
    with contextlib.suppress(Exception):
        await harness.abort(withdraw_unanswered=withdraw_unanswered)


async def _safe_abort_until_idle(harness: AgentHarness) -> None:
    with contextlib.suppress(Exception):
        await harness.abort_until_idle()


class _RouteAuthView:
    """The registry as the post-``/login`` model pick sees it (ADR-0250 guard 1, #362).

    ``find_initial_model`` (a pi port, left untouched) takes the first runnable
    model of ``get_available()`` in ``DEFAULT_MODEL_PER_PROVIDER`` order — and
    ``get_available()`` counts a credential a cwd ``.env`` supplied. Measured on
    ``9ca53a4f`` (``/tmp/362-work/design/probe_initial_model.out``): a stored
    Codex login plus a ``.env`` ``ANTHROPIC_API_KEY`` picked
    ``anthropic claude-opus-4-7``, i.e. the file chose the provider the session
    then ran on. While the user holds a route-authenticating credential of their
    own for any provider (``holds_route_auth``, which does not read model rows),
    this view drops every provider only a ``.env`` authenticates — the same
    helper ``/model <arg>`` and RPC ``cycle_model`` use
    (``core.model_argument._route_aware_pool``). A ``.env``-only user keeps
    everything, so they still get a model.

    ``find`` offers only what ``get_available`` offers. The saved-default arm
    (settings ``defaultProvider``/``defaultModel`` — the GLOBAL pair since
    #369; it used to be the merged one, which a project
    ``.aelix/settings.json`` set) reads ``find``; forwarding it to the
    registry let that arm pick a provider only a cwd ``.env`` authenticated
    (Codex's second cross-review of ``a0edf615``, F1: ``google-vertex`` on the
    file's key, where the session without the ``.env`` went to ``openrouter.ai``
    on the user's own). Such a saved default is now skipped exactly as an
    unrunnable one is, and the cascade falls through to ``get_available``.
    """

    def __init__(self, registry: Any) -> None:
        self._registry = registry

    def find(self, provider: str, model_id: str) -> Any:
        for model in self.get_available():
            if model.provider == provider and model.id == model_id:
                return model
        return None

    def get_available(self) -> list[Any]:
        from aelix_coding_agent.core.model_argument import _route_aware_pool

        available, _dropped = _route_aware_pool(
            list(self._registry.get_available()), self._registry
        )
        return available

    def __getattr__(self, name: str) -> Any:
        return getattr(self._registry, name)


def _show_summary_retry_error(
    event: object, compaction_state: dict[str, Any], commit: Callable[[object], None]
) -> object:
    """#409 — a compaction's summary request is retried: show what failed first.

    A turn's retry follows the failed assistant message, which the renderer has
    already drawn as ``✖ <error>`` (``render.py`` ``_render_message_error``);
    a summary request leaves no message, so a compaction's ``auto_retry_start``
    (one that arrives while the "Compacting context…" indicator is up) draws
    the same line before the countdown, as pi draws its
    ``summarization_retry_scheduled`` (``interactive-mode.ts:3774-3781`` @
    fdce48eb4: ``showError(event.errorMessage)``, then the retry indicator).
    Returns ``event`` - the dispatch hands it on to the countdown in the same
    expression, so the lines below the dispatch keep their numbers (gated
    citations name them).
    """

    if compaction_state.get("active"):
        from aelix_ai.utils.terminal_text import safe_error_for_terminal

        text = getattr(event, "error_message", None) or "Unknown error"
        commit(Text(f"✖ {safe_error_for_terminal(str(text))}", style="bold red"))
    return event


def _retry_now_label(attempt: object, max_attempts: object, interruptible: bool) -> str:
    """#409 review round 2 — the widget while a retried request is in flight.

    "Esc to interrupt" only when Esc does interrupt it, which is while the TUI runs
    something: a turn's own retried request and, since #347, a summary request under
    a turn or a ``/compact``, both of which Esc's ``abort()`` cancels. An extension's
    ``navigate_tree`` or ``compact`` runs outside that, so Esc is inert and Ctrl+C arms
    the exit window, and it gets no promise.
    """

    suffix = " Esc to interrupt" if interruptible else ""
    return f"⟳ Retrying ({attempt}/{max_attempts}) now…{suffix}"


class _RetryWait:
    """One backoff wait, as its ``auto_retry_start`` announced it (#409 review round 2)."""

    __slots__ = ("attempt", "deadline", "max_attempts")

    def __init__(self, deadline: float, attempt: object, max_attempts: object) -> None:
        self.deadline, self.attempt, self.max_attempts = deadline, attempt, max_attempts


#: A wait with less time than this left counts as over (#409 review round 2): asyncio
#: may wake a countdown up to one clock tick early (15.6 ms on a py<=3.12 Windows
#: clock), and two waits begun together would otherwise hand the countdown back and
#: forth until the clock ticks. Esc could not reach so short a wait anyway.
_RETRY_WAIT_MARGIN_S = 0.05


class _RetryWaits:
    """#409 review round 2 — the retry sequences and waits a countdown stands for.

    A split turn's two summaries run concurrently (``_gather_summaries``), each
    its own retry sequence with its own budget, and both speak the turn's
    untagged ``auto_retry_start`` / ``auto_retry_end``. The countdown used to
    stand for the LATEST start only, so one sequence's ``auto_retry_end``, or
    its countdown running out, cleared the widget and disarmed Esc while the
    other sequence was still in its wait - Esc then cancelled nothing and its
    next request went out (measured in a real ``/compact``). pi at
    ``fdce48eb4`` awaits the history summary, then the prefix summary
    (``compaction.ts:980-1015``), so its indicator never holds two sequences.

    A sequence opens on its attempt-1 ``auto_retry_start`` and closes on its
    ``auto_retry_end``; each start records its wait's deadline. While another
    open sequence's wait has not run out, an end or a countdown that runs out
    hands over to that wait's countdown (the keys stay armed: Esc reaches
    ``abort_retry``, which ends every summary wait of the compaction at once -
    one abort event serves them all). A failed end (``success`` false) closes
    everything: a summary sequence fails only when its compaction does (the
    sibling is cancelled and ends at once), an abort ends every wait, and a
    turn has one sequence. A wait ends early only on such a failed end, so a
    recorded deadline still ahead belongs to a sequence that is in that wait.
    """

    def __init__(self) -> None:
        self.open = 0
        self.waits: list[_RetryWait] = []
        #: The wait the running countdown counts down.
        self.counting: _RetryWait | None = None

    def start(self, now: float, event: object, resumed: _RetryWait | None = None) -> Any:
        """Record the wait ``event`` starts (or count ``resumed`` down again); the
        ``delay_ms`` the countdown ticker gets."""

        if resumed is not None:
            self.counting = resumed
            return max(0.0, resumed.deadline - now) * 1000.0
        attempt = getattr(event, "attempt", 1)
        if attempt == 1 or self.open == 0:
            self.open += 1
        delay = getattr(event, "delay_ms", 0)
        seconds = delay / 1000.0 if isinstance(delay, (int, float)) and delay > 0 else 0.0
        self.counting = _RetryWait(now + seconds, attempt, getattr(event, "max_attempts", 1))
        self.waits = [wait for wait in self.waits if wait.deadline > now] + [self.counting]
        return delay

    def _latest(self, now: float, besides: _RetryWait | None = None) -> _RetryWait | None:
        for wait in reversed(self.waits):
            if wait is not besides and wait.deadline > now + _RETRY_WAIT_MARGIN_S:
                return wait
        return None

    def resume_other(self, now: float, start: Callable[[object, Any], None]) -> bool:
        """At a countdown's end: count another open sequence's wait down instead."""

        wait = self._latest(now, besides=self.counting) if self.open else None
        if wait is None:
            return False
        start(wait, wait)
        return True

    def end(
        self, event: object, now: float, ticker: object, start: Callable[[object, Any], None]
    ) -> bool:
        """Close the sequence ``event`` ends. True when another one is still in its
        wait: its countdown (and the armed keys) stays, or is started again."""

        self.open = self.open - 1 if getattr(event, "success", False) and self.open else 0
        wait = self._latest(now) if self.open else None
        if wait is None:
            self.open, self.waits, self.counting = 0, [], None
            return False
        if wait is not self.counting or ticker is None or getattr(ticker, "done", lambda: True)():
            start(wait, wait)
        return True


def _show_compaction_end(event: object, commit: Callable[[object], None]) -> object:
    """#546 review round 2 - show an automatic compaction that ended without a result.

    Since #546 a threshold or overflow compaction that fails is not raised out of
    the prompt, so its ``compaction_end`` is the only place the TUI can say so.
    pi (``interactive-mode.ts:3694-3740`` @ fdce48eb4) shows an aborted one as
    the status line ``Auto-compaction cancelled`` and a failed one as its
    ``errorMessage`` (``Auto-compaction failed: …`` / ``Context overflow recovery
    failed: …``) in the error colour; here the failure is drawn as every error
    line is, ``✖`` in bold red, bounded by ``safe_error_for_terminal``. Not for a
    ``manual`` one (``/compact`` prints its own result) nor for ``Nothing to
    compact``, which aelix puts on the event and pi does not emit. Returns the
    event's ``type`` - the dispatch hands it on to the indicator in the same
    expression, so the lines below the dispatch keep their numbers (gated
    citations name them).
    """

    etype = getattr(event, "type", None)
    if etype != "compaction_end" or getattr(event, "reason", None) == "manual":
        return etype
    if getattr(event, "aborted", False):
        commit(Text("Auto-compaction cancelled", style="dim"))
        return etype
    message = getattr(event, "error_message", None)
    if isinstance(message, str) and message and "Nothing to compact" not in message:
        from aelix_ai.utils.terminal_text import safe_error_for_terminal

        commit(Text(f"✖ {safe_error_for_terminal(message)}", style="bold red"))
    return etype


async def _update_check_answer(task: asyncio.Task[Any], timeout: float) -> Any:
    """The update check's answer if it finishes within *timeout* seconds, else ``None`` (#689).

    ``asyncio.wait``, not ``asyncio.wait_for(asyncio.shield(task))``: on Python 3.11
    ``wait_for`` returned the result when a cancel landed in the loop turn after the
    check finished, so the caller's cancel was lost and ``run_tui`` went on running.
    ``wait`` never cancels the check either - on a timeout it runs on and caches its
    answer for the next launch, as the shield let it - and a check that ends
    cancelled is no answer, like any other way it can fail. An error it raised is
    raised here. Defined below ``run_tui`` so the lines above keep their numbers
    (gated citations name them).
    """

    done, _ = await asyncio.wait({task}, timeout=timeout)
    if not done or task.cancelled():
        return None
    return task.result()


def _start_update_offer(
    task: asyncio.Task[Any] | None,
    chrome: AelixChrome,
    commit: Callable[[object], None],
    runtime_host: Any,
    tasks: set[asyncio.Task[None]],
) -> None:
    """#124 (ADR-0323): open the launch update dialog when the check's answer asks for it.

    Imported here, not at the top: ``tui.update_offer`` pulls ``update_check``
    in, which a launch with the check off never needs. Never raises.
    """

    try:
        from aelix_coding_agent.tui.update_offer import start_update_offer

        start_update_offer(task, chrome, commit, runtime_host, tasks)
    except Exception:  # noqa: BLE001 — never let this keep a user out of the REPL
        return


def _settle_restart(runtime_host: Any) -> None:
    """#124 (ADR-0323): fill a recorded restart in from the session the input loop ended on."""

    from aelix_coding_agent.self_update import pending_restart

    if pending_restart() is None:
        return
    try:
        from aelix_coding_agent.tui.update_offer import settle_restart

        settle_restart(runtime_host)
    except Exception:  # noqa: BLE001 — an unsettled request never restarts
        return


async def _settling_a_restart(runtime_host: Any, input_loop: Awaitable[None]) -> None:
    """#124 (ADR-0323): run the input loop, then fill a recorded "Restart now" in from
    the session the loop ended on (a ``/new`` after the answer reopens that one).

    A wrapper around the loop rather than a line after it in ``run_tui``, so no line
    the citation lock names moves.
    """

    await input_loop
    _settle_restart(runtime_host)


def _dropping_a_restart(handler: Callable[[], None]) -> Callable[[], None]:
    """#124 (ADR-0323): *handler* for SIGTERM and SIGHUP, which also drops a recorded
    restart and refuses new ones (``self_update.note_signal_exit``): the signal ends aelix.
    """

    def handle() -> None:
        from aelix_coding_agent.self_update import note_signal_exit

        note_signal_exit()
        handler()

    return handle


__all__ = ["run_tui"]
