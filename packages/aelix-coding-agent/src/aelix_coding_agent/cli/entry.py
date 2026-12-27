"""Pi parity: ``main.ts`` entry point (716 LOC reduced for 5a-i + 5a-ii scope).

Sprint 6h₆ (Phase 5a-i + 5a-ii, ADR-0089, P-385 / P-391 / P-392).

Top-level lifecycle:

1. :func:`parse_args` (Pi parity hand-rolled parser).
2. Diagnostic flush (errors → exit 1; warnings → stderr only).
3. ``--help`` / ``--version`` short-circuit.
4. :func:`resolve_app_mode` (Pi ``main.ts:96-113``).
5. Interactive mode → :class:`NotImplementedError` (Phase 5b carry-forward).
6. RPC + ``@file`` guard.
7. Piped stdin read (non-RPC).
8. :func:`process_file_arguments` (text-only — image branch deferred).
9. :func:`build_initial_message` (with Pi ``.shift()`` side effect).
10. Harness + runtime construction (in-memory or JSONL session).
11. Dispatch to :func:`run_rpc_mode` or :func:`run_print_mode`.
12. Cleanup (runtime dispose in ``finally``).

Pi citation: ``main.ts:1-716`` at SHA
``734e08edf82ff315bc3d96472a6ebfa69a1d8016`` (resolve_app_mode at lines
96-113; main entry at lines 423-716).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import copy
import dataclasses
import functools
import os
import select
import shutil
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from aelix_agent_core.harness._frontmatter import parse_frontmatter
from aelix_agent_core.harness.core import (
    AgentHarness,
    AgentHarnessError,
    AgentHarnessOptions,
)
from aelix_agent_core.harness.tool_policy import ToolPolicy
from aelix_agent_core.runtime import ReloadSeed
from aelix_agent_core.runtime.agent_session_runtime import (
    AgentSessionRuntime,
    create_agent_session_runtime,
)
from aelix_agent_core.session.context import (
    build_session_context,
    resolve_resumed_model,
    resolve_resumed_thinking_level,
)
from aelix_agent_core.session.fs import LocalFileSystem
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionListOptions,
    JsonlSessionRepo,
)
from aelix_agent_core.session.jsonl_storage import load_jsonl_session_metadata
from aelix_agent_core.session.memory_storage import MemorySessionStorage
from aelix_agent_core.session.read_only import ReadOnlySessionStorage
from aelix_agent_core.session.session import Session
from aelix_agent_core.session.session_lock import (
    SessionWriterLock,
    WriterKind,
    session_lock_holder,
)
from aelix_agent_core.session.storage import JsonlSessionMetadata, SessionError
from aelix_agent_core.types import AgentTool
from aelix_ai.utils.terminal_text import safe_for_terminal

from aelix_coding_agent.agents import (
    AgentProfile,
    ProfileError,
    apply_profile_to_args,
    resolve_profile,
)
from aelix_coding_agent.agents.discovery import discover_profiles

# ``agents.prompt`` imports nothing but ``collections.abc`` (it is the one
# mirrored kernel join, deliberately dependency-free), so this cannot cycle
# back through ``agents.service`` — which imports THIS module, and does so from
# inside a function for exactly that reason.
from aelix_coding_agent.agents.prompt import compose_system_prompt
from aelix_coding_agent.builtin.guardrail import GuardrailExtension
from aelix_coding_agent.builtin.permission import PermissionExtension
from aelix_coding_agent.builtin.permission_mode import (
    PermissionMode,
    PermissionPosture,
    plan_exit_for,
)
from aelix_coding_agent.cli.session_labels import (
    by_recent_activity,
    session_choice_label,
    session_lock_heading,
    short_field,
    with_conversation,
)
from aelix_coding_agent.core.agent_selection import agent_list_problems, build_agent_control
from aelix_coding_agent.core.extension_selection import (
    EXTENSIONS_PARENT_OFF_ENV,
    ExtensionControl,
    ExtensionKind,
    ExtensionOffRecord,
    McpLaunch,
    build_inventory,
    extension_filter,
    inherited_extension_off,
    list_warnings,
    listing_inventory,
    mcp_launch,
    set_launch_extension_off,
    tool_group_tiers,
    tool_rows,
)
from aelix_coding_agent.core.prompt_selection import PromptCatalog, load_prompt_catalog
from aelix_coding_agent.core.resource_selection import (
    ResourceSelection,
    SettingsLists,
    settings_lists,
)
from aelix_coding_agent.core.runnable_models import (
    is_runnable,
    turn_refusal,
    unsupported_message,
)
from aelix_coding_agent.core.skill_dirs import project_agents_skill_dirs, user_agents_skills_dir
from aelix_coding_agent.core.skill_selection import (
    ApplyGate,
    SkillCatalog,
    SkillControl,
    SkillKind,
    SkillSource,
    effective_skills,
    load_skill_catalog,
)
from aelix_coding_agent.core.tool_selection import (
    ToolControl,
    ToolKind,
    build_tool_policy,
    default_tools_lists,
    launch_tool_warnings,
    resolve_saved_off,
)
from aelix_coding_agent.extensions.loader import (
    discover_and_load_extensions,
    discover_extension_records,
    gate_manifest_mcp_contribs,
    interrupted_extension,
    scan_extension_manifests,
)
from aelix_coding_agent.mcp import McpClientManager
from aelix_coding_agent.subagent_contract import MAX_SUBAGENT_DEPTH, subagent_depth
from aelix_coding_agent.tools import ALL_TOOL_NAMES, BUILTIN_TOOL_NAMES, create_all_tools
from aelix_coding_agent.util.stdio import harden_stdio, read_all_text

from .agent_context import build_system_prompt, discover_context_files
from .args import VALID_THINKING_LEVELS, Args, parse_args, print_help
from .auth_guidance import (
    format_no_api_key_found_message,
    format_no_model_selected_message,
)
from .config import (
    CONFIG_DIR_NAME,
    VERSION,
    get_agent_dir,
    get_session_dir,
    load_mcp_config,
    packaged_skills_dir,
)
from .file_processor import process_file_arguments
from .initial_message import build_initial_message
from .project_trust import (
    DefaultProjectTrust,
    ProjectTrustPromptResult,
    ProjectTrustStore,
    format_project_trust_prompt,
    has_trust_requiring_project_resources,
    interpret_trust_option,
    maybe_save_implicit_project_trust_after_reload,
    project_trust_options,
    resolve_project_trusted,
)
from .runtime_bootstrap import (
    ResolvedRoute,
    enrich_copilot_base_url,
    load_dotenv,
    record_settings_seed,
    register_providers,
    removed_selection,
    resolve_route,
    restore_fallback_message,
    restore_session_route,
    withdrawn_default_message,
)
from .skills_prompt import format_skills_for_prompt, skills_catalog_visible
from .system_prompt_files import MAX_PROMPT_FILE_BYTES

if TYPE_CHECKING:
    from aelix_ai.settings import SettingsManager
    from aelix_ai.streaming import Model

    from ..model_registry import ModelRegistry

AppMode = Literal["interactive", "print", "json", "rpc"]


def resolve_app_mode(parsed: Args, stdin_is_tty: bool) -> AppMode:
    """Pi parity: ``resolveAppMode`` (``main.ts:96-113``).

    Resolution order:
      1. ``--mode rpc`` → ``"rpc"``.
      2. ``--mode json`` → ``"json"``.
      3. ``--print`` OR piped stdin → ``"print"``.
      4. Otherwise → ``"interactive"``.
    """

    if parsed.mode == "rpc":
        return "rpc"
    if parsed.mode == "json":
        return "json"
    if parsed.print_mode or not stdin_is_tty:
        return "print"
    return "interactive"


def to_print_output_mode(app_mode: AppMode) -> Literal["text", "json"]:
    """Pi parity: ``toPrintOutputMode``.

    Print mode handles both ``"print"`` (text) and ``"json"`` output
    variants. The mapping below mirrors Pi's helper used at the
    :func:`run_print_mode` call site.
    """

    return "json" if app_mode == "json" else "text"


def should_offer_first_run_login(
    parsed: Args,
    app_mode: AppMode,
    model_registry: Any,
    *,
    stdin_is_tty: bool,
    stdout_is_tty: bool,
    subagent_depth_value: int,
) -> bool:
    """Issue #23 — should this launch open the login wizard for a first run?

    AELIX-ORIGINAL, not a pi port. Pi has NO onboarding flow: on zero
    credentials it only refuses a NON-interactive run (``main.ts:660-663``
    ``if (appMode !== "interactive" && !session.model)``) and its
    ``InteractiveMode.run()`` never consults ``getAvailable()``. Aelix already
    checks auth at the common post-input prompt seam (#416); this adds the
    interactive onboarding half pi lacks.

    THE PREDICATE is ``model_registry.get_available()`` being empty — the ONE
    call that consults every auth layer :meth:`ModelRegistry.has_configured_auth`
    knows about:

      1. ``AuthStorage._runtime_overrides``  (``--api-key``)
      2. ``AuthStorage.has(provider)``       (auth.json: API keys AND OAuth records)
      3. ``_provider_request_configs[p].api_key``  (models.json ``apiKey`` —
         counts even when it names an unset env var, pi parity)
      4. ``get_env_api_key(provider)``       (process env, read live)
      5. accepted request headers, Anthropic token/custom headers, Vertex ADC
         configuration; unknown custom auth requirements are deferred (#416)

    OAuth registration capability and fallback resolvers do not supply request
    credentials and do not keep the wizard closed on their own.

    ``is_runnable(startup_model)`` is deliberately NOT the predicate. It is
    False for a fully-configured user who merely typo'd ``--model``, and a
    login wizard is the wrong remedy for a typo — that user wants ``/model``.

    CALL ORDER IS LOAD-BEARING: the registry read must happen AFTER the harness
    build, because ``bind_model_registry`` (inside ``_harness_factory``) is what
    replays extension-registered providers onto the registry. Judging earlier
    would nag an issue-#77 user with a corporate login provider on every launch.
    This is the same hazard the #98 gate documents at its own call site.

    NO ENVIRONMENT VARIABLE gates this, by design. Every ``os.environ`` read is
    a new consumer a hostile cwd ``.env`` may try to drive; ADR-0203's argument
    is that the dangerous set is not enumerable, so the safest new control-plane
    name is none at all. Self-extinguishing needs no flag either: the moment any
    credential exists this returns False forever.

    Fails CLOSED — any introspection error means "do not nag".
    """

    # Cheapest, most decisive guards first; the registry read is LAST.
    if app_mode != "interactive":
        # --print / -p, --mode json, --mode rpc, and piped stdin all collapse
        # here via resolve_app_mode. CI needs no separate detection: CI has no
        # TTY stdin, so resolve_app_mode already returns "print".
        return False
    if not (stdin_is_tty and stdout_is_tty):
        # resolve_app_mode only reads stdin; a redirected STDOUT is still
        # "interactive" to it. Requiring both only ever narrows.
        return False
    if subagent_depth_value > 0:
        # Belt-and-braces: delegated children are already non-interactive
        # (profile_to_argv prefixes --mode json -p + a session flag, or --mode rpc),
        # but a subagent must never be droppable into a modal under any argv.
        return False
    if (
        parsed.continue_session
        or parsed.resume
        or parsed.resume_id
        or parsed.fork
        or parsed.session
    ):
        # Resuming prior work is not a first run.
        return False
    if parsed.api_key is not None or parsed.models:
        return False
    if "model" in parsed.provided or "provider" in parsed.provided:
        # Explicit model intent: the user told us what to run, so a wizard would
        # be second-guessing them.
        return False
    try:
        return not model_registry.get_available()
    except Exception:  # noqa: BLE001 — never let introspection nag the user
        return False


async def _read_piped_stdin(*, required: bool = True, inbox: bool = False) -> str | None:
    """Pi parity: ``readPipedStdin`` — plus an aelix-original hang guard.

    Returns :data:`None` when stdin is a TTY (interactive shell). When
    stdin is piped (file redirect, here-doc, etc.), reads the full
    payload and strips surrounding whitespace; empty content → :data:`None`.

    Issue #57 (aelix-original hardening — pi DECLINED the same report,
    pi#5571, workaround ``</dev/null``): the read-to-EOF used to block
    forever on a non-TTY pipe whose writer never closes, and the path is
    reachable with ZERO flags (any piped stdin promotes ``app_mode`` to
    ``"print"`` in :func:`resolve_app_mode`). On POSIX we now wait for
    FIRST-byte readiness under a deadline (``AELIX_STDIN_TIMEOUT``
    overrides, ``0`` waits forever); on timeout we proceed WITHOUT stdin
    input. ``select`` runs in a worker thread but always returns at the
    deadline, so no thread leaks (a bare ``wait_for`` around the blocking
    read would strand the reader thread — the OS read is uncancellable).
    Once data/EOF is ready, the read-to-EOF itself is unbounded: a producer
    that writes a byte and never closes still hangs, matching pi
    (pathological, user-error territory). Windows keeps the previous
    blocking read — ``select`` is socket-only there. A stdin without a real
    fd (pytest capture, embedders) skips the readiness gate and reads
    directly.

    ``required`` says whether stdin is the ONLY place a prompt can come
    from, and it picks the default deadline:

    * ``True`` (nothing on argv) — stdin IS the prompt, so waiting for it is
      the whole point. Deadline 30s, and a timeout warns on stderr because
      the run really is missing its input.
    * ``False`` (argv already carries a prompt or an ``@file``) — stdin is
      SUPPLEMENTARY. :func:`build_initial_message` concatenates
      ``stdin + file_text + argv`` (pi parity, and asserted by
      ``test_composition_stdin_plus_message``), so a piped payload must
      still be picked up — ``cat notes.txt | aelix -p "summarise this"`` is
      a supported shape, and skipping the read outright would silently drop
      ``notes.txt``. But an inherited-yet-idle pipe (a subprocess spawned
      with ``stdin=PIPE``, a CI harness) must not cost 30s to discover it has
      nothing to say, so the deadline drops to a 5s grace window.

    Both deadlines WARN on expiry. The supplementary path used to stay quiet
    on the theory that nothing was missing, which was wrong: it is impossible
    to tell "idle pipe, nothing coming" from "real producer that is still
    warming up" without waiting, so an expiry there may well have dropped a
    payload that was about to arrive (``curl slow-url | aelix -p …``,
    ``ssh host cmd | aelix -p …``). Dropping input is acceptable; dropping it
    SILENTLY is not, so the note always prints and names the knob to turn.

    An explicit ``AELIX_STDIN_TIMEOUT`` always wins over both defaults, so a
    deliberate ``0`` (wait forever) is honoured either way.

    ``inbox`` (#123, ADR-0306) says the process was launched with
    ``--command-inbox``: its stdin is a delegation parent's command inbox, not a
    prompt, and it is answered :data:`None` before ``isatty``, on every platform,
    with no readiness wait and no read — the win32 blocking read below would
    otherwise park on a pipe the parent keeps open for the whole run, and the
    POSIX arm would prepend a command line to the task (measured on a real
    child, contract r2 §14.1: ``{"type":"steer",…}Task: say PONG``). The task is
    on argv (``agents/resolver.py``), so stdin carries nothing such a child needs.
    """

    if inbox:
        return None
    if sys.stdin.isatty():
        return None
    if sys.platform != "win32":
        timeout = _env_float("AELIX_STDIN_TIMEOUT")
        if timeout is None:
            timeout = 30.0 if required else 5.0
        stdin_fd: int | None
        try:
            stdin_fd = sys.stdin.fileno()
        except (AttributeError, ValueError, OSError):
            stdin_fd = None  # fake/captured stdin — nothing selectable
        if timeout > 0 and stdin_fd is not None:
            try:
                ready, _, _ = await asyncio.to_thread(
                    select.select, [stdin_fd], [], [], timeout
                )
            except (ValueError, OverflowError, OSError):
                # Fail OPEN to the pre-guard blocking read (adversarial-review
                # LOW x2): ``select`` rejects fds >= FD_SETSIZE (a replaced
                # stdin in a many-fd embedder), closed fds (EBADF), and
                # inf/huge timeouts (time_t OverflowError). Crashing any of
                # these would regress a path that used to work — and an
                # unbounded wait is exactly the old behavior AND the caller's
                # intent for an inf-like timeout.
                ready = True
            if not ready:
                # ALWAYS announce it. Expiring here is indistinguishable from
                # "a producer that had not written yet", so this branch can and
                # does discard input that was seconds away. Losing it is a
                # tolerable default; losing it silently is not — that turns a
                # slow `curl … | aelix -p …` into a wrong answer with no clue
                # why. Both texts name the knob that makes the wait longer.
                if required:
                    detail = (
                        "proceeding without stdin input (redirect </dev/null "
                        "if none was intended, or set AELIX_STDIN_TIMEOUT=0 "
                        "to wait indefinitely)"
                    )
                else:
                    detail = (
                        "continuing with the command-line prompt only. If a "
                        "slow producer was meant to feed stdin, raise "
                        "AELIX_STDIN_TIMEOUT (0 waits indefinitely); redirect "
                        "</dev/null to skip this wait entirely"
                    )
                # suppress: a DEAD STDERR must not abort a healthy run — an
                # unguarded warning print here raised BrokenPipeError, which
                # main_sync would misclassify as stdout death (exit 141) and
                # devnull the LIVE stdout (adversarial-review LOW).
                with contextlib.suppress(OSError):
                    print(
                        f"aelix: no data on piped stdin after {timeout:g}s; {detail}",
                        file=sys.stderr,
                    )
                return None
    # N-3 (#110 P7): decode from BYTES, UTF-8 first and the code page second.
    # A plain ``sys.stdin.read()`` uses the locale codec, so a UTF-8 prompt on
    # a Korean/Japanese Windows console died with UnicodeDecodeError — and
    # simply forcing UTF-8 would corrupt a genuinely cp949-encoded file.
    data = await asyncio.to_thread(read_all_text, sys.stdin)
    stripped = data.strip()
    return stripped or None


async def _command_inbox(parsed: Args, posture: PermissionPosture, permissions: Any = None) -> Any:
    """The command inbox a delegation parent asked this process to serve, or :data:`None` (#123, ADR-0306).

    One call from ``_async_main`` for every print/json launch, so that function
    (baseline-listed) gains no branch: without ``--command-inbox`` nothing is
    opened and print mode gets ``None``. With it, stdin is attached the way
    ``--mode rpc`` attaches its own (``rpc_mode._open_stdin_reader``: asyncio's
    read pipe on POSIX, the ``os.read`` thread pump on win32, #107/#202), and
    :class:`~aelix_coding_agent.modes.print_inbox.CommandInbox` carries the
    reader and the ONE ``PermissionPosture`` the gate reads, so the child's
    ``set_permission_mode`` tightens what its own approvals consult.

    Version 2 (#612, ADR-0308) adds the approval back-channel: the gate's
    ``ask_parent`` (``permissions``, the one ``PermissionExtension``) is bound to
    the inbox's :class:`~aelix_coding_agent.modes.print_inbox.ParentApprovals`, so
    a call this child's gate would ask about is asked of its parent.
    """

    if parsed.command_inbox is None:
        return None
    from aelix_coding_agent.cli.args import COMMAND_INBOX_APPROVALS
    from aelix_coding_agent.modes.print_inbox import CommandInbox, ParentApprovals
    from aelix_coding_agent.rpc.rpc_mode import _open_stdin_reader

    reader, pump_thread = await _open_stdin_reader()
    inbox = CommandInbox(reader=reader, posture=posture, pump_thread=pump_thread)
    if parsed.command_inbox == COMMAND_INBOX_APPROVALS and permissions is not None:
        inbox.approvals = ParentApprovals()
        permissions.ask_parent = inbox.approvals.ask
    return inbox


async def _resolve_session_metadata(
    repo: JsonlSessionRepo,
    fs: LocalFileSystem,
    arg: str,
    cwd: str,
    unreadable: list[str] | None = None,
) -> JsonlSessionMetadata | None:
    """Resolve a ``--session`` / ``--fork`` argument to session metadata.

    A value that looks like a file path (contains a path separator or ends in
    ``.jsonl``) is loaded directly via :func:`load_jsonl_session_metadata`, as in
    pi's ``resolveSessionPath`` (``main.ts``); otherwise it is an id
    (``session_lookup``, #956): the exact one in this directory, then anywhere,
    then the start of one, here, then anywhere. Returns :data:`None` when it
    names nothing; one that names several, like a bad or missing file, raises
    :class:`SessionError`. What cannot be read in another folder is passed over and its
    path added to ``unreadable``, which the refusal counts (``session_lookup.no_session``).

    The classification uses ONLY structural cues (Pi's exact heuristic) —
    no on-disk existence check — so a separator-free session-id that
    happens to collide with a file name in ``cwd`` is still resolved as an
    id, not mis-routed to the path loader.
    """

    looks_like_path = "/" in arg or "\\" in arg or arg.endswith(".jsonl")
    if looks_like_path:
        return await load_jsonl_session_metadata(fs, arg)
    from aelix_coding_agent.cli.session_lookup import find_by_id, find_exact_id

    here = await repo.list(JsonlSessionListOptions(cwd=cwd))
    if (found := find_exact_id(arg, here)) is not None:
        return found  # without reading every other folder's headers
    anywhere = await repo.list_readable(unreadable)
    return find_by_id(arg, here, anywhere)


async def _build_session(
    parsed: Args, repo: JsonlSessionRepo, fs: LocalFileSystem, cwd: str
) -> Session:
    """Build a :class:`Session` per the session-source flags.

    - ``--no-session`` → in-memory :class:`MemorySessionStorage` (not
      persisted to disk).
    - ``--session <path|id>`` → open the resolved session (Pi
      ``SessionManager.open``); ``cwd`` is rewritten onto the loaded
      session via ``cwd_override``.
    - ``--fork <path|id>`` → fork the resolved session into ``cwd`` (Pi
      ``SessionManager.forkFrom``).
    - otherwise → a fresh session rooted at ``cwd``.

    ``--session`` / ``--fork`` raise :class:`SessionError` (``not_found``)
    when the argument resolves to nothing; the caller surfaces it as a
    startup diagnostic.
    """

    from aelix_coding_agent.cli.session_lookup import no_session

    if parsed.no_session:
        return Session(MemorySessionStorage())
    if parsed.session is not None:
        meta = await _resolve_session_metadata(repo, fs, parsed.session, cwd, unreadable := [])
        if meta is None:
            raise no_session("--session", parsed.session, unreadable)
        return await _warn_if_delegated_child(await repo.open(meta, cwd_override=cwd), meta.path)
    if parsed.fork is not None:
        meta = await _resolve_session_metadata(repo, fs, parsed.fork, cwd, unreadable := [])
        if meta is None:
            raise no_session("--fork", parsed.fork, unreadable)
        return await _warn_if_delegated_child(await repo.fork_from(meta, cwd), meta.path)
    return await repo.create(JsonlSessionCreateOptions(cwd=cwd))


async def _seed_startup_state(
    harness: AgentHarness,
    session: Session,
    *,
    cli_level: str | None,
    read_only: bool = False,
    clamp: bool = True,
) -> bool:
    """Seed a startup harness's live transcript AND thinking level from its
    resumed session. Returns whether a thinking level was applied.

    #122 (messages): a freshly built :class:`AgentHarness` never seeds
    ``_state.messages`` from its session (``AgentHarnessOptions.initial_messages``
    is the only seam and the factory doesn't set it), and the startup harness
    build bypasses ``AgentSessionRuntime._finish_session_replacement`` (which
    rebuilds messages on every IN-SESSION swap). Without this, a startup
    ``--continue``/``--resume`` (also ``--session``/``--fork``) into a session
    WITH history reads ZERO for /context, /cost, /session, /stats until the first
    turn — the SAME class of bug as the in-session #122 fix, at the startup
    insertion point.

    #198 (thinking level): the same build ignored the session's recorded level —
    measured, a harness built over a session whose context said ``high`` reported
    ``off``. Restored here from the SAME single ``get_branch()`` read that feeds
    the messages, clamped to the resumed model so a session left at ``xhigh`` on a
    ``high``-max model comes back ``high`` rather than dropped.

    ADR-0196 order is preserved: ``cli_level`` is ``parsed.thinking`` (where a
    profile's ``thinking:`` also lands), it already reached the harness through
    ``AgentHarnessOptions.thinking_level``, and it outranks the session — so a
    non-``None`` ``cli_level`` short-circuits the restore and still returns
    ``True``. It is also carried into a session that has no level of its own,
    so the *next* launch of that session remembers it (see the comment below).
    That return value is the positive signal the ``defaultThinkingLevel`` seed
    (:func:`_seed_default_thinking_level`, #286) needs: a restored explicit
    ``off`` is indistinguishable from "never set" by value.

    ``clamp=False`` restores the recorded level as written. A pending launch
    (#367) passes it: its model is settled only by the late-route decision after
    ``session_start`` (until then it can be an unresolved ``api='unknown'``
    placeholder, which supports nothing but ``off``), and
    :func:`_settle_start_level` clamps the level then (#286).

    The session's level is restored whether or not the session has a
    conversation (a level set before the first prompt is still a decision,
    ADR-0239); pi asks for one (``hasExistingSession``, ``core/sdk.ts:209-212,
    251-258`` at ``pi@3daa20280``). #286 kept aelix's rule: pi's conjunct comes
    with its creation-time level record, which aelix does not write.

    A fresh / ``--no-session`` / empty session yields no messages and no level, so
    this stays a no-op for a normal cold start.
    """

    entries = await session.get_branch()
    # Identical to the previous ``session.build_context()`` — that method IS
    # ``build_session_context(await self.get_branch())``.
    startup_ctx = build_session_context(entries)
    if startup_ctx.messages:
        harness.state.messages = list(startup_ctx.messages)

    if cli_level is not None:
        # The flag governs this launch, but it is also RECORDED into a session
        # that has none of its own — the same carry-forward the in-session seam
        # does (``agent_session_runtime._finish_session_replacement``), under the
        # same two conditions. Without it ``aelix --thinking high`` then
        # ``--continue`` came back at ``off``, the exact shape of #198, while the
        # WEAKER ``defaultThinkingLevel`` seed persisted (in the TUI it is
        # recorded, ``_record_tui_default_level``). A session that already
        # recorded a level keeps its own: the flag outranks it for this process
        # only. ``off`` is the kernel's unset sentinel, so a launch at ``off``
        # leaves a fresh session clean.
        #
        # #137 — ``read_only`` suppresses the RECORD, not the flag. A viewer
        # of someone else's session still runs at the level they asked for;
        # it just does not write that level into a file it does not own. This
        # is not politeness: ``_seed_startup_state`` is called from
        # ``_async_main`` at function-body indentation, outside every ``try``,
        # so the ``SessionError("read_only")`` an unguarded append raises
        # would leave ``aelix --session <owned file> --thinking high`` with a
        # traceback and no viewer at all.
        if (
            not read_only
            and cli_level != "off"
            and not any(e.type == "thinking_level_change" for e in entries)
        ):
            await session.append_thinking_level_change(cli_level)
        return True
    level = resolve_resumed_thinking_level(
        entries, harness.current_model if clamp else None, fallback=None
    )
    if level is None:
        return False
    harness.state.thinking_level = level
    return True


def _settled_model(model: Any) -> bool:
    """#286 — is ``model`` one a level can be judged against?

    ``AgentHarness._records_model``'s placeholder rule (the one
    :func:`_record_session_start_model` applies), without its turn gate: a model
    whose resolution named no protocol (``api`` ``unknown`` or empty — the
    late-provider hold's ``Model(id, provider)``, an unresolved route), or one
    with no provider or id, is not. Such a model "supports" only ``off``
    (``reasoning`` defaults to ``False``), which says nothing about the model the
    run ends on, so no level is clamped against it.
    """

    return (
        model is not None
        and getattr(model, "api", None) not in (None, "", "unknown")
        and bool(getattr(model, "provider", ""))
        and bool(getattr(model, "id", ""))
    )


def _settings_thinking_default(settings_manager: SettingsManager | None) -> str | None:
    """#286 — ``defaultThinkingLevel`` when it names a level, else ``None``.

    Guarded as the TUI's seed was: a settings object that cannot answer, or a
    value that is not one of :data:`VALID_THINKING_LEVELS` (the file is not
    validated on load), seeds nothing.
    """

    if settings_manager is None:
        return None
    try:
        level = settings_manager.get_default_thinking_level()
    except Exception:  # noqa: BLE001 — a malformed settings file never blocks a launch
        return None
    return level if isinstance(level, str) and level in VALID_THINKING_LEVELS else None


def _seed_default_thinking_level(
    harness: AgentHarness,
    default_level: str | None,
    *,
    restored: bool,
    clamp: bool = True,
) -> str | None:
    """#286 — the ladder's last two rungs: ``defaultThinkingLevel``, else ``off``.

    The launch ladder, as pi's ``createAgentSession`` (``core/sdk.ts:253-278`` at
    ``pi@3daa20280``) has it for every mode: ``--thinking`` (and a profile's
    ``thinking:``) > the session's recorded level (#198) > this default >
    ``off``. The default used to be applied in ``run_tui`` only, so ``-p``,
    ``--mode json`` and ``--mode rpc`` — a delegated child among them — ran at
    ``off`` whatever the setting said (#286).
    Called before the mode dispatch, once per launch; in-session rebuilds keep
    the live level (ADR-0239's carry). ``default_level`` is
    :func:`_settings_thinking_default`'s answer (``None``: unset, or not a
    level); the bottom rung is ``off``, where pi's is ``medium``
    (``core/defaults.ts:3``).

    Stands down when ``restored`` (``_seed_startup_state``'s answer: a flag or a
    recorded level was applied, a restored explicit ``off`` included), and when
    the live level is no longer the kernel's unset ``off`` without ``restored``
    saying why. Nothing in a launch reaches that second guard today: only the
    harness options set a level before this runs, and they carry ``--thinking``,
    which ``restored`` reports (an extension cannot: ``aelix.set_thinking_level``
    inside ``setup()`` raises before the harness is bound, and the extension
    fails to load). It keeps a caller that did not report its level from having
    it overwritten.

    EVERY rung it applies is CLAMPED to the model, as pi clamps whatever its
    ladder resolved (``sdk.ts:273-278``) and as the resume restore does:
    ``xhigh`` on a ``high``-max model starts at ``high``, ``high`` on a model that
    cannot reason at ``off``, and ``off`` (set, or the bottom rung) on a model that
    cannot switch reasoning off (``thinkingLevelMap.off = null``) at its lowest
    level. The TUI's seed SKIPPED a level its model did not list, so those
    launches stayed at ``off``. ``clamp=False`` (a pending launch, #367) and a
    model that is not settled (a held launch's placeholder; a launch with no
    model at all, where pi starts at ``off``) apply it as written; every adapter
    clamps again at request build, so an unclamped level never reaches the wire.

    Assigned, not ``set_thinking_level``: as for the restore (ADR-0239), a
    ``thinking_level_select`` would report a choice nobody made, and pi sets its
    initial level the same way. Nothing is RECORDED here (owner decision
    2026-10-15): what a launch writes into its session is what it wrote before
    #286 — ``-p``, ``--mode json`` and ``--mode rpc`` never recorded the default,
    and the TUI records it where its old seed did, under that seed's conditions
    (:func:`_record_tui_default_level`) — except where a ``session_start``
    handler sets the level or the model: the handler now meets the level applied
    here instead of ``off`` (ADR-0239 decision 4; the cases are in
    :func:`_record_tui_default_level`). Returns the level applied, or ``None``
    when it stood down.
    """

    if restored:
        return None
    if harness.state.thinking_level not in (None, "", "off"):
        return None
    model = harness.current_model
    level = default_level if default_level is not None else "off"
    if clamp and model is not None and _settled_model(model):
        from aelix_ai.models import clamp_thinking_level

        level = clamp_thinking_level(model, level) or level
    harness.state.thinking_level = level
    return level


def _settle_start_level(harness: AgentHarness, level: str | None) -> None:
    """#286 — clamp a pending launch's start level once its model is settled.

    A pending launch (#367: guard 2's OpenRouter-as-written, an unresolved
    placeholder) applies the session's recorded level, ``defaultThinkingLevel``
    or the bottom rung's ``off`` before ``session_start`` without judging it
    (``clamp=False``): the harness then sits on a route a provider registered in
    ``session_start`` may still hold, and during ``session_start`` on a bare
    placeholder. After the late-route decision ``level`` (what was applied, or
    ``None`` for ``--thinking``, which is not clamped at launch) is clamped
    against the model the run is on — unless a ``session_start`` handler set
    another level meanwhile (its choice stands), and not on the hold's
    placeholder (the adapters clamp at request build).
    """

    if level is None or harness.state.thinking_level != level:
        return
    model = harness.current_model
    if model is not None and _settled_model(model):
        from aelix_ai.models import clamp_thinking_level

        harness.state.thinking_level = clamp_thinking_level(model, level) or level


async def _record_tui_default_level(
    harness: AgentHarness, default_level: str | None, *, restored: bool
) -> bool:
    """#286 — the TUI launch's record of ``defaultThinkingLevel``, as on ``529b997e``.

    Until #286 the default was seeded inside ``run_tui`` (issue #50 (b)), through
    ``set_thinking_level``, which appends a ``thinking_level_change`` for a change (#198). #286
    moved the seed before the mode dispatch for every mode and ASSIGNS the level
    (:func:`_seed_default_thinking_level`), but what a session records stays as it was (owner
    decision 2026-10-15): ``-p``, ``--mode json`` and ``--mode rpc`` record nothing for the default,
    as they never applied it, and the TUI records what that seed recorded — but where a
    ``session_start`` handler set the level or the model (below). This is that record, called right
    before ``run_tui`` — where the seed ran, after ``session_start`` and the late-route decision —
    under the seed's own conditions:

    * no ``--thinking`` (a profile's ``thinking:``) and no restored session level
      (``restored``, :func:`_seed_startup_state`'s answer), as the seed stood
      down on #198's ``thinking_level_restored``;
    * a ``defaultThinkingLevel`` that the model the run is on SUPPORTS as written (the
      seed's test; ``clamp_thinking_level`` returns it unchanged): a default the launch
      had to clamp (``xhigh`` on a ``high``-max model, ``high`` on a model that cannot
      reason, ``off`` on one that cannot switch reasoning off), the bottom rung (no
      default) and a run with no model or on a held placeholder are not recorded, as the
      seed skipped them — except ``xhigh`` the launch moved UP to ``max`` (#433 review
      round 2), recorded as written: the 21 rows ADR-0266 renamed listed ``xhigh`` until
      #433 and the seed recorded it there (it now also records it on the rows that
      gained ``max`` and no ``xhigh``: Sonnet 4.6, map-less DeepSeek V4);
    * not ``off``: the seed's ``set_thinking_level("off")`` over the unset
      ``off`` was no change, and nothing was appended;
    * the live level still is that default (the seed, too, stood down over a
      level other than ``off``), or ``max`` for that ``xhigh``.

    Where a ``session_start`` handler acted, the record differs from the seed's (ADR-0239 decision
    4's exceptions): the seed ran after the handler, which had met ``off``; the level is now applied
    before it, as pi applies it. With no flag and no restored level:

    * a handler's ``set_thinking_level("off")`` over an applied level other than
      ``off`` is a change the harness records, and it stands; the seed then set
      the default over it and recorded that, where the model supported it;
    * a handler that sets the applied level again (not ``off``) changes nothing and the harness
      records nothing, where it recorded that level on ``529b997e``; this record still writes it
      when it is the default as written, but not a default the launch clamped, nor a model's lowest
      level applied with no default;
    * a handler's ``set_model`` on a launch that is not pending keeps the level the launch clamped
      against its own model, so where that model could not take the default as written and the
      handler's can, the live level is not the default and nothing is written; the seed judged the
      default against the handler's model, ran at it and recorded it. pi re-applies the default in
      ``setModel`` (``_getThinkingLevelForModelSwitch``): the ``/model`` follow-up covers this path
      too.

    A read-only session and a storage failure write nothing and say nothing, as
    the seed's ``contextlib.suppress(Exception)`` did. Unlike the seed it fires
    no ``thinking_level_select`` (the level was assigned at launch), so a TUI
    launch no longer reports one for the default. Returns whether it wrote.
    """

    if restored or default_level is None or default_level == "off":
        return False
    live = harness.state.thinking_level
    if live != default_level and (default_level, live) != ("xhigh", "max"):
        return False
    model = harness.current_model
    session = harness.session
    if model is None or session is None:
        return False
    from aelix_ai.models import clamp_thinking_level

    if clamp_thinking_level(model, default_level) != live:
        return False
    try:
        await session.append_thinking_level_change(default_level)
    except SessionError:
        return False
    return True


async def _record_session_start_model(
    harness: AgentHarness, *, created_empty: bool | None = None
) -> bool:
    """Record the model a NEW session starts on as a ``model_change`` (#413).

    pi writes ``appendModelChange(model.provider, model.id)`` for every session
    with no messages, inside ``createAgentSession`` (``core/sdk.ts:449-459`` at
    ``pi@3daa20280``): before ``bindExtensions`` emits ``session_start``, and on
    ``newSession`` before its ``setup`` runs (``agent-session-runtime.ts:226-262``).
    Without it a session whose every answer failed without provenance (a hook that
    raised before the request) held no model at all, and a reopen without
    ``--model`` came back on whatever the launch inputs said
    (``session.context.resolve_resumed_model``).

    Called when the session is CREATED, as pi does: at launch before
    ``create_agent_session_runtime`` emits ``session_start``, and for every
    rebuild from the harness factory, before ``setup`` and ``session_start``. So
    a message written there (a handler's triggered turn, ``setup``'s seed) lands
    after the record and cannot suppress it. Where the model is not known until
    after ``session_start`` — #367's pending launch route, and a rebuild that
    resolved to one or that the factory holds — the caller records after the
    late-route decision instead and passes ``created_empty``, read when the
    session was created: messages ``session_start`` wrote since (a refused turn)
    do not make it an existing session, and the record follows them.
    ``created_empty=None`` reads the branch now. Returns whether it wrote.

    A deferred record follows those messages, so it is not written when one of
    them already names its model (an assistant message with a provider and a
    model, such as the answer a handoff-style ``setup`` seeds): pi's record
    comes before such a message and its reopen lands on the answer, and ours,
    written after it, would outrank it. A turn refused before the request
    names no model, so the #413 case still records (review round 3).

    Nothing is written when:

    * the session was not created empty (pi's ``hasExistingSession``): a resume,
      ``--continue``, a fork or ``/clone`` with messages keeps its own record,
      whatever model this run is on — its answers already name theirs;
    * the LATEST record on the branch already names this model, so reopening an
      empty session on the same model adds no second line;
    * a message on the branch already names its model (only a deferred record
      can meet one: see above);
    * the model is not a resolved one: the late-provider hold's placeholder or an
      unresolved route (``api`` ``unknown`` or empty), a model with no provider
      or id (``AgentHarness._records_model``'s rule), or turns are still held.
      A credential is NOT asked: pi records whatever the auth state, and a
      session launched before ``/login`` must still reopen on its model;
    * the storage refuses with ``read_only`` (``ReadOnlySessionStorage``,
      ADR-0244): swallowed silently, as ``AgentHarness.set_model`` does;
    * the append fails (``SessionError`` code ``storage``: EACCES, ENOSPC, a
      read-only mount; or ``outcome_unknown``, a write that failed after it
      began and may have landed, #721): a ``Warning:`` on stderr and the
      session goes on. Before
      #413 such a file opened and its prompts ran, writing nothing and saying
      nothing (``-p`` and an RPC prompt on a 0444 file, rc 0, at 7d163232); only
      ``--thinking`` failed on it, at launch, then as now. And a rebuild is
      already live on the new session by now. Every
      other code (a leaf missing from the tree, an entry that cannot be
      serialized) is broken session state and propagates, as from every other
      append.

    Appended, never inserted: a delegated child's file already starts with its
    ``aelix.child_origin`` record (#199), which stays first.

    The thinking level pi records beside it (``appendThinkingLevelChange``) is
    not recorded here: ``off`` is aelix's unset sentinel, and writing it would
    turn every fresh session's level into a decision that outranks
    ``defaultThinkingLevel`` on resume (#198). #286 applies the default in every
    mode and still records no start level (owner decision 2026-10-15, a
    follow-up): only ``--thinking``'s carry and the TUI's default record
    (:func:`_record_tui_default_level`) write one at launch, as before.
    """

    session = harness.session
    model = harness.current_model
    if session is None or model is None or harness.turns_held is not None:
        return False
    provider = getattr(model, "provider", "") or ""
    model_id = getattr(model, "id", "") or ""
    if not provider or not model_id or getattr(model, "api", None) in (None, "", "unknown"):
        return False
    entries = await session.get_branch()
    if created_empty is None:
        created_empty = not build_session_context(entries).messages
    if not created_empty:
        return False
    if resolve_resumed_model([e for e in entries if e.type == "message"]) is not None:
        return False
    if resolve_resumed_model(entries) == (provider, model_id):
        return False
    try:
        await session.append_model_change(provider, model_id)
    except SessionError as exc:
        if exc.code == "read_only":
            return False
        if exc.code not in ("storage", "outcome_unknown"):
            raise
        print(
            "Warning: could not record the model this session starts on "
            f"({provider}/{model_id}); a reopen without --model may not come back "
            f"on it: {exc}",
            file=sys.stderr,
        )
        return False
    return True


async def _created_empty(session: Session) -> bool:
    """#413 — does ``session`` hold no conversation yet (pi's ``!hasExistingSession``)?"""

    return not build_session_context(await session.get_branch()).messages


def _route_pending(route: Any, model: Any) -> bool:
    """#367 D4 — no registered provider claimed this route (guard 2, or a placeholder).

    The launch's own test (``launch_pending``), asked of a build: a provider a
    ``session_start`` registers may turn out to be where its inputs land, so the
    model it runs on is known only after that ``session_start``'s late-route
    decision.
    """

    return getattr(route, "kind", None) == "guard2" or getattr(model, "api", "") == "unknown"


async def _run_export(
    parsed: Args, repo: JsonlSessionRepo, fs: LocalFileSystem
) -> int:
    """Pi parity: ``--export <src> [out]`` (``main.ts`` ``exportFromFile``).

    Loads the JSONL session at ``parsed.export``, renders its messages to
    a standalone HTML document, and writes it to the optional output path
    (the first positional, ``parsed.messages[0]``; default
    ``aelix-session-<basename>.html``). Prints the resolved output path.
    Raises :class:`SessionError` when the source can't be loaded (the
    caller surfaces it as a startup diagnostic).
    """

    assert parsed.export is not None  # guarded by the caller
    # Lazy import — ``export_html`` pulls Pygments; keep it off the cold
    # path for every non-export invocation.
    from aelix_coding_agent._export_html import export_html

    meta = await load_jsonl_session_metadata(fs, parsed.export)
    session = await repo.open(meta)
    context = await session.build_context()
    output_path = parsed.messages[0] if parsed.messages else None
    basename = Path(parsed.export).stem or "untitled"
    resolved = export_html(
        context.messages, output_path, session_basename=basename
    )
    print(resolved)
    return 0


def _validate_continue_flag(parsed: Args) -> str | None:
    """Sprint 6h₈ §D — ``--continue`` argument-compatibility validation.

    Pi parity: ``main.ts:280-281`` dispatches ``--continue`` only when
    no other session-source flag is set. Aelix surfaces the conflicts
    explicitly with Pi-shape error messages.

    Returns
    -------
    str | None
        Error message when ``--continue`` is incompatible with another
        already-set flag, or :data:`None` when the combination is OK.
    """

    if not parsed.continue_session:
        return None
    if parsed.no_session:
        return "--continue is incompatible with --no-session"
    if parsed.session is not None:
        return "--continue is incompatible with --session"
    if parsed.fork is not None:
        return "--continue is incompatible with --fork"
    return None


def _print_untrusted_project_notice() -> None:
    """The headless untrusted-project notice (stderr; stdout stays clean).

    One text for both headless sites — the run's non-interactive modes and
    ``--list-models`` (#369 round 2). Every family it names is skipped by the
    same decision: extensions (the factory's ``no_project_local``), skills
    (``_resolve_skill_dirs``), agent profiles (``discover_profiles``),
    since #369 ``.aelix/settings.json`` (``SettingsManager`` built untrusted)
    and since #509 the ``.agents/skills`` of the folder and its parents (also
    ``_resolve_skill_tiers``) — a repo whose only skills sit there is in this
    group, and a notice that named only ``.aelix`` would misname what it skipped.
    """

    print(
        "Notice: project-local .aelix resources (extensions, skills, agent "
        "profiles, settings) and .agents/skills skipped in an untrusted "
        "directory; pass --approve to trust.",
        file=sys.stderr,
    )


def _validate_resume_flag(parsed: Args) -> str | None:
    """``--resume`` argument-compatibility validation (mirrors --continue).

    ``--resume`` is a session SOURCE, so it is mutually exclusive with the
    other source flags. Returns a Pi-shape error message, or :data:`None`
    when the combination is OK.
    """

    if not parsed.resume:
        return None
    if parsed.no_session:
        return "--resume is incompatible with --no-session"
    if parsed.session is not None:
        return "--resume is incompatible with --session"
    if parsed.fork is not None:
        return "--resume is incompatible with --fork"
    if parsed.continue_session:
        return "--resume is incompatible with --continue"
    return None


#: How many sessions the startup menu prints. It writes a plain numbered list to
#: stderr — there is no TUI yet, so nothing scrolls and nothing filters, and this
#: repo's own session folder holds 224 of them. Anything older is reachable by id
#: through ``--resume <id>``, which the footer says out loud.
_RESUME_MENU_LIMIT = 20


def _resume_choice_label(meta: object, now: float, *, width: int = 78) -> str:
    """A one-line picker label for the startup ``--resume`` menu.

    Delegates to :func:`~aelix_coding_agent.cli.session_labels.session_choice_label`
    — the same function the in-session ``/resume`` picker renders from. The two
    used to be separate copies of ``{created} · {short-id}``, a label that named
    a session without saying anything about it.
    """

    return session_choice_label(meta, now, width=width)


def _read_resume_line() -> str:
    """Read one line of picker input from stdin (indirection for tests)."""

    return input()


async def _prompt_resume_choice(
    sessions: list[JsonlSessionMetadata],
) -> JsonlSessionMetadata | None:
    """Render the startup ``--resume`` picker and return the chosen session.

    The menu + prompt go to STDERR (stdout stays clean); the selection is read
    from stdin off the event loop. An empty line, EOF (Ctrl-D), a non-number,
    or an out-of-range choice all return :data:`None` — the caller then starts
    a fresh session.

    Only the newest :data:`_RESUME_MENU_LIMIT` are OFFERED, and the range check
    below is against what was printed rather than against ``sessions``: the menu
    previously listed every session in the folder, so a number past the end of a
    224-line scroll would open a session the user never saw.

    ORDERED BEFORE IT IS CUT, which the cap made mandatory. ``repo.list`` sorts by
    ``created_at`` and every row here is LABELLED with last-activity age, so the
    two disagreed — harmlessly while the menu printed everything, and not once a
    cap stood in front of it. MEASURED over 25 sessions where one was created 300
    days ago and used five minutes ago: main printed it at position 25 of 25, this
    menu cut it, and the footer called it "older". Sorting by the same fact the
    rows display is the whole fix; ``by_recent_activity`` is shared with
    ``/resume`` so the two pickers cannot drift again.
    """

    shown = by_recent_activity(sessions)[:_RESUME_MENU_LIMIT]
    now = time.time()
    # The short id STAYS on this menu, unlike the in-session picker. There it
    # lives in the per-highlight detail panel; here there is no such panel, and
    # the footer below tells the user to reach an older session with
    # ``--resume <id>`` — advice that cannot be followed if no id is ever
    # printed. It also breaks the tie when two sessions open with the same
    # sentence, which is the common case for anyone with a habitual first prompt.
    width = max(40, shutil.get_terminal_size(fallback=(80, 24)).columns - 8) - 10
    lines = ["Resume which session? (newest first)"]
    for idx, meta in enumerate(shown, start=1):
        label = _resume_choice_label(meta, now, width=max(20, width))
        # Cleaned, not merely sliced: this line goes to STDERR, which has no ANSI
        # parser in front of it, and ``id`` is read from the session file header.
        short_id = short_field(getattr(meta, "id", "") or "", 8)
        lines.append(f"  [{idx:>2}] {label}  {short_id}" if short_id else f"  [{idx:>2}] {label}")
    if len(sessions) > len(shown):
        lines.append(
            f"  … and {len(sessions) - len(shown)} older — open one with --resume <id>"
        )
    lines.append("Enter a number, or press Enter to start a new session: ")
    print("\n".join(lines), file=sys.stderr)

    try:
        loop = asyncio.get_running_loop()
        raw = (await loop.run_in_executor(None, _read_resume_line)).strip()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        return None
    if not raw:
        return None
    try:
        choice = int(raw)
    except ValueError:
        print(f"'{raw}' is not a number; starting a new session.", file=sys.stderr)
        return None
    if 1 <= choice <= len(shown):
        return shown[choice - 1]
    print(f"{choice} is out of range; starting a new session.", file=sys.stderr)
    return None


async def _resume_session_startup(
    parsed: Args, repo: JsonlSessionRepo, fs: LocalFileSystem, cwd: str
) -> Session:
    """Resolve the ``--resume`` session at startup (Issue #28).

    - ``--resume <id>`` → resolve the id/prefix (reusing the ``--session``
      resolver) and open it; a miss raises :class:`SessionError` (``not_found``)
      which the caller surfaces as a clean startup diagnostic.
    - ``--resume`` (no id) → an interactive picker over the cwd's sessions.
      The caller guarantees this branch is only reached in interactive mode
      (a picker needs a TTY). No sessions, or a cancelled/invalid pick, starts
      a fresh session.
    """

    if parsed.resume_id is not None:
        meta = await _resolve_session_metadata(repo, fs, parsed.resume_id, cwd, unreadable := [])
        if meta is None:
            from aelix_coding_agent.cli.session_lookup import no_session

            raise no_session("--resume", parsed.resume_id, unreadable)
        return await repo.open(meta, cwd_override=cwd)

    # #754: only sessions ``--continue`` would open, and before the menu cuts
    # them, so its ``… and N older`` counts sessions it could have listed.
    sessions = with_conversation(await repo.list(JsonlSessionListOptions(cwd=cwd)))
    if not sessions:
        print(
            "No previous sessions in this folder; starting a new one.",
            file=sys.stderr,
        )
        return await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    chosen = await _prompt_resume_choice(sessions)
    if chosen is None:
        return await repo.create(JsonlSessionCreateOptions(cwd=cwd))
    return await repo.open(chosen, cwd_override=cwd)


def _resolve_active_tools(parsed: Args) -> list[str] | None:
    """Pi ``main.ts:369-375`` tool gating → harness ``active_tool_names``.

    - ``--no-tools`` → ``[]`` (disable every tool).
    - ``--tools a,b`` → ``[a, b]`` (explicit allowlist; the harness's F-9
      validator rejects unknown names after full tool registration).
    - else → ``None`` (all tools active — the Aelix default).

    ``--no-builtin-tools`` (built-ins off, extension/MCP tools on) is
    deliberately NOT expressed here: ``active_tool_names`` is seeded BEFORE
    extensions register their tools, so any filter written at this point would
    also disable every extension + MCP tool. ADR-0196 wires it as the only
    faithful alternative — a POST-registration ``set_active_tools`` inside
    ``_harness_factory``, right after ``AgentHarness(opts)`` — guarded on
    ``not parsed.no_tools`` so it can never re-open the kill switch this
    function returns ``[]`` for.
    """

    if parsed.no_tools:
        return []
    if parsed.tools:
        return list(parsed.tools)
    return None


def _agents_delegation_enabled(
    parsed: Args, settings_manager: SettingsManager | None
) -> bool:
    """Is agent delegation ON for this run? — ADR-0197 §(a)/§(b), P2.

    Precedence: ``--no-agents`` > ``--agents`` > the global ``[features] agents``
    setting (default **False**). ``parsed.agents_override`` is TRI-state
    (``args.py`` sets ``True``/``False``/leaves ``None``), so a run-scoped flag —
    in either direction — always beats the persisted value, and only the absent
    flag falls through.

    The settings read is GLOBAL-scope-only INSIDE the getter
    (``settings_manager.py``'s ``get_features_agents``, which reads
    ``_global_settings`` and never the merged view). That is a security property,
    not an implementation detail: a merged read would let any cloned repo switch
    delegation on from its own ``.aelix/settings.json`` — the same self-elevation
    defeat ``get_default_project_trust`` exists to prevent. It stops a cloned
    repo's ``.env`` too, but only because ``load_dotenv`` refuses the names in
    ``_DOTENV_LOCKED`` that decide WHICH file is the global one (ADR-0203);
    global-scope-only means nothing if the repo picks the file.

    No manager (embedders, tests) → ``False``: the conservative direction, and
    the same answer an unset setting gives.
    """

    if parsed.agents_override is not None:
        return parsed.agents_override
    if settings_manager is None:
        return False
    return settings_manager.get_features_agents()


_MAX_PROMPT_FILE_BYTES = MAX_PROMPT_FILE_BYTES
"""1 MiB ceiling for ``--system-prompt-file`` / ``--append-system-prompt-file``.

A system prompt past this size exceeds every shipping model's context window, so
the failure is better raised HERE — naming the offending path — than as an
opaque provider-side 400 on the first turn.
"""


class _PromptFileError(Exception):
    """Internal carrier for a prompt-file read failure (ADR-0196).

    Private to :func:`_apply_prompt_files`, which converts it back into the
    ``str | None`` error channel its caller expects. It exists only so the read
    pass can bail from a comprehension without ``(text, error)`` tuple plumbing.
    """


def _read_prompt_file(flag: str, raw_path: str) -> str:
    """Read one ``--*-system-prompt-file`` path, or raise :class:`_PromptFileError`.

    Three refusals, each a distinct failure the naive ``read_text`` would report
    badly or not at all:

    - not a regular file — catches a directory AND the ``/dev/stdin``-style
      character device that would otherwise BLOCK the whole startup on a read
      that never returns;
    - larger than :data:`_MAX_PROMPT_FILE_BYTES`;
    - unreadable / not UTF-8 (``OSError`` — which subsumes
      :class:`IsADirectoryError` — or :class:`UnicodeDecodeError`).
    """

    path = Path(raw_path)
    if not path.is_file():
        raise _PromptFileError(f"cannot read {flag} {raw_path}: not a regular file")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise _PromptFileError(f"cannot read {flag} {raw_path}: {exc}") from exc
    if size > _MAX_PROMPT_FILE_BYTES:
        raise _PromptFileError(
            f"cannot read {flag} {raw_path}: {size} bytes exceeds the "
            f"{_MAX_PROMPT_FILE_BYTES}-byte system-prompt limit"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _PromptFileError(f"cannot read {flag} {raw_path}: {exc}") from exc
    return _strip_prompt_frontmatter(text)


def _strip_prompt_frontmatter(text: str) -> str:
    """Drop a leading YAML frontmatter block from a prompt file (ADR-0196).

    A prompt file may BE an agent profile: ``resolver.profile_to_flags`` renders
    ``--append-system-prompt-file <profile>.md`` and ``/agents show`` prints that
    exact line for the user to copy and run. Reading such a file whole shipped the
    profile's own YAML header into the model's system prompt — a CONTENT
    divergence between the two channels a profile reaches the runtime through
    (the argv, and ``resolver.apply_profile_to_args``, whose body is the
    frontmatter-STRIPPED ``AgentProfile.body``). The anti-drift contract in
    ``agents/resolver.py`` exists precisely to forbid that.

    Deliberately narrow: the block is dropped only when it parses into a NON-EMPTY
    mapping, so an ordinary prompt that merely opens with ``---`` (a horizontal
    rule, a bare YAML document separator, an unclosed block) is returned
    byte-for-byte. The stripped result is ``parse_frontmatter``'s own body, which
    is what ``agents.profile.parse_profile`` stores — so the two channels now
    agree by construction rather than by coincidence.
    """

    frontmatter, body, error = parse_frontmatter(text)
    if error is not None or not frontmatter:
        return text
    return body


def _apply_prompt_files(parsed: Args) -> str | None:
    """ADR-0196 — normalize the two file-taking prompt flags into their string
    twins. Returns a user-facing error message, or :data:`None` on success.

    ``--system-prompt`` (a LITERAL string) always WINS over
    ``--system-prompt-file`` — hence the ``parsed.provided`` consult rather than
    an ``is None`` test: the seed/overlay machinery downstream also writes
    ``parsed.system_prompt``, so "did the user type it?" is the only honest
    question. The file-appends land AFTER the string-appends, preserving the
    flag channel's order semantics.

    Runs exactly ONCE: ``parse_args`` has a single call site (the top of
    :func:`_async_main`) and ``_build_harness_options`` re-reads
    ``parsed.append_system_prompt`` fresh on every build via
    :func:`_resolve_append_chunks` WITHOUT mutating it, so a once-only
    normalization cannot double-append across /new, /fork, /resume or reload.

    Reads everything BEFORE mutating anything, so a failure on the second of two
    files leaves ``parsed`` exactly as it was (same discipline as
    ``agents.resolver.apply_profile_to_args``).
    """

    try:
        replacement: str | None = None
        if parsed.system_prompt_file is not None:
            replacement = _read_prompt_file(
                "--system-prompt-file", parsed.system_prompt_file
            )
        appended = [
            _read_prompt_file("--append-system-prompt-file", raw)
            for raw in parsed.append_system_prompt_files
        ]
    except _PromptFileError as exc:
        return str(exc)

    if replacement is not None and "system_prompt" not in parsed.provided:
        parsed.system_prompt = replacement
        # ADR-0196 (review fix) — the file twin carries the SAME provenance as
        # its literal twin. ``apply_profile_to_args`` gates on the FIELD name
        # ``system_prompt`` (``agents/resolver.py``), so without this line a
        # ``system_prompt: replace`` profile silently overwrote a file the user
        # named on the command line — while ``--system-prompt`` correctly won.
        # ``--system-prompt-file`` is the flag a LONG prompt reaches for (that is
        # the whole reason it exists), so the asymmetry broke exactly the case it
        # was added to serve, and it broke D1.3's stated invariant "an explicit
        # CLI flag always wins over the profile".
        #
        # The APPEND twin deliberately gets no such line: ``append_system_prompt``
        # is an ungated accumulator on both channels (see the long comment in
        # ``apply_profile_to_args``), so marking it provided would make the
        # profile's identity vanish rather than make the user's chunk win.
        parsed.provided.add("system_prompt")
    parsed.append_system_prompt.extend(appended)
    return None


class _RequestAuthError(RuntimeError):
    """The registry's ``ok=False``, raised to the harness (#379).

    The text is the registry's error, as the plain ``RuntimeError`` before it
    was. ``retry_reason`` is the registry's too: set only for a stored OAuth
    refresh that failed on a transient cause, and the harness reads it
    (``AgentHarnessOptions.get_api_key_and_headers``) to turn this raise into
    an error assistant message its auto-retry retries, as pi's ``lazyStream``
    does. ``None`` keeps today's ``AgentHarnessError("auth")``.
    """

    def __init__(self, message: str, retry_reason: str | None) -> None:
        super().__init__(message)
        self.retry_reason = retry_reason


class _DelegatedRouteError(RuntimeError):
    """An explicit owner selected by the parent was not reproduced by the child."""


def _make_prompt_check(model_registry: ModelRegistry) -> Callable[[Model], str | None]:
    """Post-input, pre-record structural and configured-source check (#416).

    The current model is supplied by the harness after input handlers finish.
    Credential resolution remains in the request callback, including #379 retry.
    """

    def check(model: Model) -> str | None:
        refusal = turn_refusal(model)
        if refusal is not None:
            return refusal
        if not model_registry.has_configured_auth(model):
            return format_no_api_key_found_message(
                model_registry.get_provider_display_name(model.provider)
            )
        return None

    return check


def _make_auth_callback(
    model_registry: ModelRegistry,
) -> Callable[[Model], Awaitable[dict[str, Any] | None]]:
    """Adapt :meth:`ModelRegistry.get_api_key_and_headers` to the harness
    callback contract (``AgentHarnessOptions.get_api_key_and_headers``).

    The harness (``core.py:_make_stream_fn`` @3447-3472) expects a callable
    returning a ``dict`` with ``"apiKey"`` / ``"headers"`` keys (or
    :data:`None` = "no opinion" — Pi ``types.ts:808-811``). The registry
    instead returns a :class:`ResolvedRequestAuth` dataclass, so a thin
    adapter converts it:

    - ``ok=False`` → raise (the harness wraps it as an ``"auth"`` error;
      Pi treats a resolution failure as fatal) - except a stored OAuth refresh
      that failed on a transient cause, whose ``retry_reason`` the raise
      carries so the harness retries the turn (#379, ADR-0251 §4).
    - ``ok=True`` forwards key/headers and an optional pure closing ``validate``
      callback. The latter stays tied to the same resolved auth snapshot.
    - With no key/headers, a validator-only dict still gives no credential
      opinion; the adapter's existing native/env auth remains available.
      A legacy result without a validator keeps :data:`None` for this case.
      This keeps OAuth-only / env-only providers working. A stored auth.json
      entry that gives no key (a failed refresh, an empty key) never gets here:
      the registry answers ``ok=False`` (#363 review rounds 1-2), because "no
      opinion" would let the adapter send an environment key to a gateway.
    """

    async def _resolve(model: Model) -> dict[str, Any] | None:
        auth = await model_registry.get_api_key_and_headers(model)
        if not auth.ok:
            # Surfaced by the harness as an ``"auth"`` AgentHarnessError, or -
            # with a ``retry_reason`` (#379) - as a retried error message.
            raise _RequestAuthError(auth.error or "auth resolution failed", auth.retry_reason)
        validate = getattr(auth, "validate", None)
        if not auth.api_key and not auth.headers and not callable(validate):
            # "No opinion" — let the adapter's env fallback take over.
            return None
        result: dict[str, Any] = {"apiKey": auth.api_key, "headers": auth.headers}
        if callable(validate):
            result["validate"] = validate
        return result

    return _resolve


def _env_float(name: str) -> float | None:
    """Read a non-negative float from the environment (issue #11).

    Returns ``None`` when unset or unparseable so the tool factory falls back
    to its own default. ``.env`` values are already loaded into ``os.environ``
    by :mod:`runtime_bootstrap`, so this picks up both real env and ``.env``.
    """

    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _tool_options_from_env() -> dict[str, dict[str, float]]:
    """Build the per-tool ``options`` for :func:`create_all_tools` from env vars
    (issue #11). Only keys with a configured value are included, so each tool
    keeps its own module default otherwise.

    - ``AELIX_BASH_DEFAULT_TIMEOUT`` / ``AELIX_BASH_MAX_TIMEOUT`` → bash
      (0 disables the default / lifts the cap respectively).
    - ``AELIX_TOOL_SEARCH_TIMEOUT`` → grep + find subprocess timeout.
    """

    options: dict[str, dict[str, float]] = {}
    bash: dict[str, float] = {}
    default_timeout = _env_float("AELIX_BASH_DEFAULT_TIMEOUT")
    if default_timeout is not None:
        bash["default_timeout"] = default_timeout
    max_timeout = _env_float("AELIX_BASH_MAX_TIMEOUT")
    if max_timeout is not None:
        bash["max_timeout"] = max_timeout
    if bash:
        options["bash"] = bash
    search_timeout = _env_float("AELIX_TOOL_SEARCH_TIMEOUT")
    if search_timeout is not None and search_timeout > 0:
        options["grep"] = {"timeout": search_timeout}
        options["find"] = {"timeout": search_timeout}
    return options


class UnknownToolNamesError(Exception):
    """``--tools`` (or a profile's ``tools:``) named something unregistered — #155.

    Carries the LIVE registry alongside the kernel's message. The whole reason
    this type exists is that the only actionable form of the error names the
    values the user could have typed, and that list is knowable at exactly one
    moment: after the harness is built, when extension and MCP tools have joined
    the built-ins. Reconstructing it anywhere else drifts — a message built from
    ``ALL_TOOL_NAMES`` alone would omit every extension tool, and ``--tools
    echo`` with the echo extension is measurably VALID today.
    """

    def __init__(self, message: str, *, available: list[str]) -> None:
        super().__init__(message)
        self.available = available


_PROMPT_TEMPLATES_DIRNAME = "prompt-templates"
"""Directory name for prompt templates, under the agent dir and ``.aelix/``.

Hyphenated to match the ``/<name>`` command surface users type and the
``prompt-templates.ts`` module it ports; ``skills`` has no separator to match.
"""


def _resolve_skill_tiers(
    parsed: Args, cwd: str, project_trusted: bool
) -> list[SkillSource]:
    """Compose the skill directories to scan, each tagged with its tier (issue #12, #511).

    - Explicit ``--skill <path>`` entries are always included (resolved against
      ``cwd`` when relative). Aelix has no skill package-manager, so ``--skill``
      is a path to a skill directory (or a ``SKILL.md`` whose parent is
      scanned) rather than an installable name. An agent profile's ``skills:``
      land here too (ADR-0196).
    - Unless ``--no-skills`` is set: the project-local ``<cwd>/.aelix/skills``
      ONLY when the project is trusted — a malicious project ``SKILL.md`` is a
      prompt-injection vector once skills reach the model (which, since #115,
      it does), so it is gated like project-local extensions/MCP. Since #115
      the trust GATE knows about ``skills/`` too: before that,
      ``has_trust_requiring_project_resources`` did not count it, so
      ``project_trusted`` here was always ``True`` for a skills-only repo and
      this guard decided nothing. Then the global agent skills dir
      (``~/.aelix/agent/skills``) and the PACKAGED skills dir that ships inside
      the wheel.
    - #509 (ADR-0281): the Agent Skills directories, read by pi's rule for them
      (``SkillSource.agents``). In the project tier, after ``.aelix/skills``,
      every ``.agents/skills`` from ``cwd`` up to the git root, nearest first —
      only when trusted, and the trust gate counts the same list; in the global
      tier, after ``~/.aelix/agent/skills``, ``~/.agents/skills``, never gated
      and never read as a project directory (``core/skill_dirs.py``).

    The order is precedence (ADR-0279 D9): a same-name skill is taken from the
    first tier that has it — ``--skill`` > project > global > bundled — and
    the others are listed as shadowed. Within a tier the order is pi's
    (``package-manager.ts`` ``addAutoDiscoveredResources``, kept by its stable
    precedence sort): aelix's own directory before ``.agents``, and a nearer
    ``.agents/skills`` before a farther one. Before #511 nothing deduplicated, the
    bundled directory was scanned FIRST, and ``/skill:<name>`` expanded the
    bundled copy over the user's own while this docstring claimed the reverse.

    Missing directories are silently skipped by ``load_skills``.
    """

    sources: list[SkillSource] = []
    for entry in parsed.skills:
        path = Path(entry)
        if not path.is_absolute():
            path = Path(cwd) / path
        if path.name == "SKILL.md":
            path = path.parent
        sources.append(SkillSource("cli", str(path)))
    if not parsed.no_skills:
        if project_trusted:
            sources.append(SkillSource("project", str(Path(cwd) / CONFIG_DIR_NAME / "skills")))
            sources += [
                SkillSource("project", str(d), agents=True) for d in project_agents_skill_dirs(cwd)
            ]
        sources.append(SkillSource("global", str(Path(get_agent_dir()) / "skills")))
        sources.append(SkillSource("global", str(user_agents_skills_dir()), agents=True))
        sources.append(SkillSource("bundled", str(packaged_skills_dir())))
    return sources


def _resolve_skill_dirs(
    parsed: Args, cwd: str, project_trusted: bool
) -> list[str | Path]:
    """The directories of :func:`_resolve_skill_tiers`, in precedence order."""

    return [source.directory for source in _resolve_skill_tiers(parsed, cwd, project_trusted)]


def _settings_bases(
    settings_manager: SettingsManager | None, cwd: str
) -> tuple[str, str]:
    """``(global, project)`` directories a settings path entry resolves against (ADR-0279 D1).

    The global file's own directory — ``~/.aelix/agent/`` unless
    ``AELIX_SETTINGS_PATH`` moved it — and ``<cwd>/.aelix/``.
    """

    global_path = settings_manager.scope_path("global") if settings_manager is not None else None
    global_base = str(global_path.parent) if global_path is not None else get_agent_dir()
    return global_base, str(Path(cwd) / CONFIG_DIR_NAME)


def _load_skill_catalog(
    parsed: Args,
    cwd: str,
    project_trusted: bool,
    settings_manager: SettingsManager | None,
) -> SkillCatalog:
    """Scan, deduplicate and filter the skills for this run (#511, ADR-0279).

    The single loader behind launch, ``/reload`` and ``/agents use``: the
    tiers above, the plain path entries of both ``skills`` lists as extra
    sources (not under ``--no-skills``), then the lists' ``!`` / ``+`` / ``-``
    entries. The result's ``skills`` are the enabled ones; read them through
    :func:`effective_skills`.
    """

    global_base, project_base = _settings_bases(settings_manager, cwd)
    lists = settings_lists(
        settings_manager,
        "skills",
        global_base=global_base,
        project_base=project_base,
        project_trusted=project_trusted,
    )
    return load_skill_catalog(
        _resolve_skill_tiers(parsed, cwd, project_trusted),
        lists,
        settings_sources=not parsed.no_skills,
        check_entries=not parsed.no_skills,
    )


def _load_prompt_catalog(
    parsed: Args,
    cwd: str,
    project_trusted: bool,
    settings_manager: SettingsManager | None,
) -> PromptCatalog:
    """The prompt templates for this run, filtered by both ``prompts`` lists (#511).

    ``--prompt-template`` paths are forced on — a file there is that one
    template, a directory its templates; the global and the trusted project
    directory, and the lists' plain path entries, are filtered. Loaded at
    launch and again on ``/reload`` (ADR-0279 D10).
    """

    global_base, project_base = _settings_bases(settings_manager, cwd)
    lists = settings_lists(
        settings_manager,
        "prompts",
        global_base=global_base,
        project_base=project_base,
        project_trusted=project_trusted,
    )
    return load_prompt_catalog(
        _resolve_prompt_template_sources(parsed, cwd, project_trusted), lists
    )


def _extension_lists(
    settings_manager: SettingsManager | None, cwd: str, project_trusted: bool
) -> SettingsLists:
    """Both ``extensions`` lists as this process loaded them (#25, ADR-0284).

    ``project_trusted`` false reads the global file only — the vote load's
    phase G, before trust is decided (the project file is not read then).
    """

    global_base, project_base = _settings_bases(settings_manager, cwd)
    return settings_lists(
        settings_manager,
        "extensions",
        global_base=global_base,
        project_base=project_base,
        project_trusted=project_trusted,
    )


def _agent_lists(
    settings_manager: SettingsManager | None, cwd: str, project_trusted: bool
) -> SettingsLists:
    """Both ``agents`` lists as this process loaded them (#795, ADR-0304 D3).

    Read at launch and by a ``/reload`` build. Empty at depth 1 and below: a
    delegated child has no ``agent`` tool (ADR-0197 (c)) and reads no lists.
    """

    if subagent_depth() >= MAX_SUBAGENT_DEPTH:
        return SettingsLists()
    global_base, project_base = _settings_bases(settings_manager, cwd)
    return settings_lists(
        settings_manager,
        "agents",
        global_base=global_base,
        project_base=project_base,
        project_trusted=project_trusted,
    )


def _identity_of(box: dict[str, Any]) -> AgentProfile | None:
    """The session's identity now (ADR-0304 D4): the service's once it exists, else the launch's.

    A dict rather than a closure over a later-assigned local, so the getter
    ``AgentsExtension`` holds answers before ``agent_service`` is built.
    """

    service = box.get("service")
    if service is not None:
        return service.active
    return box.get("launch")


def _agent_selection_warnings(
    lists: SettingsLists,
    settings_manager: SettingsManager | None,
    *,
    cwd: str,
    project_trusted: bool,
    identity: AgentProfile | None,
) -> list[str]:
    """ADR-0304 D13's launch warnings about the ``agents`` lists and the identity's ``agents:``.

    Once per launch, main session only (depth 0), whether delegation is on or
    off: the lists also feed ``/agents list`` and the panel. Discovery runs
    only when there is an entry or an identity list to check.
    """

    if subagent_depth() > 0:
        return []
    out: list[str] = []
    if settings_manager is not None:
        for scope in ("global", "project") if project_trusted else ("global",):
            if settings_manager.load_error(scope) is not None:
                path = settings_manager.scope_path(scope) or f"the {scope} settings"
                out.append(
                    f'{path} did not load, so its "agents" list is not applied: every agent '
                    "profile it turns off is on this run (fix the file, then /reload)"
                )
    entries = any(
        scope_list is not None and scope_list.entries
        for scope_list in (lists.global_list, lists.project_list)
    )
    listed = identity is not None and bool(identity.agents)
    if not entries and not listed:
        return [*out, *lists.problems]
    discovered = discover_profiles(cwd, project_trusted=project_trusted, agent_dir=get_agent_dir())
    out.extend(agent_list_problems(lists, discovered))
    if identity is not None:
        names = {p.name for p in discovered.profiles}
        out.extend(
            # A profile's own warning, printed with its own prefix (ADR-0304 D13).
            _unknown_listed_warning(identity.name, name)
            for name in identity.agents or ()
            if name not in names
        )
    return out


def _unsupported_settings_warnings(settings_manager: SettingsManager | None) -> list[str]:
    """Keys with no consumer yet are said, not silently accepted (#511, ADR-0279 D8, #84).

    ``themes`` and ``packages`` have none. ``extensions`` has its filter since
    #25 (ADR-0284): its warnings are :func:`list_warnings`', said after the
    first build, when discovery has run.
    """

    if settings_manager is None:
        return []
    out: list[str] = []
    for scope in ("global", "project"):
        settings = (
            settings_manager.get_global_settings()
            if scope == "global"
            else settings_manager.get_project_settings()
        )
        path = settings_manager.scope_path(scope) or f"the {scope} settings"
        for key in ("themes", "packages"):
            value = getattr(settings, key, None)
            if value:
                out.append(
                    f'{path}: "{key}" is not supported yet; its entries are ignored'
                )
    return out


def _resolve_prompt_template_sources(
    parsed: Args, cwd: str, project_trusted: bool
) -> list[tuple[str, str]]:
    """The prompt-template paths to load, each with its scope (#115, #511).

    The shape of :func:`_resolve_skill_tiers`, for the same reasons:

    - ``--prompt-template <path>`` entries are always included (resolved
      against ``cwd`` when relative), scope ``cli``: forced on. Pi's flag takes
      a template *name*, which presupposes a template package manager aelix
      does not have — the same reason ``--skill`` takes a path. Before #115
      this flag was parsed into ``Args`` and read by NOTHING, while ``--help``
      advertised it as working; its negative twin ``--no-prompt-templates`` had
      already been deleted into ``args.REMOVED_FLAGS`` for exactly that.
      Redefining the surviving spelling to a path is what makes the help text
      true. A ``.md`` FILE is that one template (#511, C17): until #511 it was
      widened to its directory, which loaded — and forced on — every sibling.
    - The global agent dir, then the project-local ``<cwd>/.aelix/prompt-
      templates`` ONLY when trusted. A template body becomes a USER TURN
      verbatim on ``/<name>``, so a cloned repo dropping one in is the same
      injection surface as a project ``SKILL.md`` — and it is gated by the
      same clause, added to the predicate in the commit that added this
      loader.

    No ``--no-prompt-templates`` counterpart is reintroduced: it stays a
    loud-failure entry in ``REMOVED_FLAGS``. A user who wants no templates
    simply has no template directories, and reviving a flag that never worked
    is not needed to make this one honest.

    Missing paths are silently skipped.
    """

    sources: list[tuple[str, str]] = []
    for entry in parsed.prompt_templates:
        path = Path(entry)
        if not path.is_absolute():
            path = Path(cwd) / path
        sources.append(("cli", str(path)))
    sources.append(("global", str(Path(get_agent_dir()) / _PROMPT_TEMPLATES_DIRNAME)))
    if project_trusted:
        sources.append(("project", str(Path(cwd) / CONFIG_DIR_NAME / _PROMPT_TEMPLATES_DIRNAME)))
    return sources


async def apply_post_registration_tool_policy(
    harness: Any,
    parsed: Args,
    deferred_tools: list[str] | None,
) -> None:
    """Settle the active tool set — and therefore the prompt — after registration.

    EXTRACTED FROM ``_harness_factory`` SO A TEST CAN REACH IT (#120 review,
    HIGH). ``_harness_factory`` is nested inside :func:`_async_main`, so the
    only way to exercise this block was to re-implement it in the test — which
    is what the first revision of ``tests/cli/test_prompt_tool_honesty.py``
    did, and which made the third branch below unreachable from any test:
    deleting ``rebuild_system_prompt()`` left all 105 prompt tests green. That
    is the "a double that omits what production does proves nothing" trap, in
    the file whose own docstring cites it.

    Public (no leading underscore) because it is now part of the contract
    between the factory and its tests, not an implementation detail of one
    function.

    Three branches, and the third is the one #120 turns on:

    1. ``--no-builtin-tools`` (and not ``--no-tools``) — built-ins off,
       extension + MCP tools on. ADR-0196: ``active_tool_names`` is seeded
       BEFORE extensions register, so a POST-registration filter is the only
       faithful expression, and this is the first point where it can be
       written. ``and not parsed.no_tools`` is MANDATORY:
       ``_resolve_active_tools`` returns ``[]`` for ``--no-tools`` and
       ``_action_set_active_tools`` is non-destructive, so without the guard
       this would re-enable every extension and MCP tool the user just killed.
    2. ``--tools`` (#155) — apply the allowlist stripped from the options
       before construction. ``elif``, because branch 1 already intersected
       ``parsed.tools`` and applying both would re-admit the built-ins it just
       stripped.
    3. Neither — nothing narrowed the set, so nothing called
       ``set_active_tools``, so nothing rebuilt the prompt. The prompt is still
       the FIRST-build one, which could not see ``agent`` or ``aelix_status``
       (appended after it) nor any on-disk extension's tools (loaded inside the
       factory). That is exactly the understatement #120 was filed for — the
       sentence was wrong by two before anyone touched it — so this branch
       rebuilds explicitly. Reload lands here too (``on_reload=True`` returns
       an unfiltered options object, so ``deferred_tools`` is ``None``), which
       is what makes the reload half of #120's third completion criterion true.
    """

    if parsed.no_builtin_tools and not parsed.no_tools:
        names = [t.name for t in harness.state.tools if t.name not in ALL_TOOL_NAMES]
        if parsed.tools:
            allow = set(parsed.tools)
            names = [n for n in names if n in allow]
        await harness.set_active_tools(names)
    elif deferred_tools is not None:
        # Identical validation to the one ``__init__`` used to run; the only
        # change is that it raises from HERE, where ``harness.state.tools`` is
        # the live registry the message needs.
        try:
            await harness.set_active_tools(list(deferred_tools))
        except AgentHarnessError as exc:
            raise UnknownToolNamesError(
                str(exc),
                available=sorted(t.name for t in harness.state.tools),
            ) from exc
    else:
        harness.rebuild_system_prompt()


def _visible_tools(
    tools: Sequence[AgentTool], active: Sequence[str] | None
) -> list[AgentTool]:
    """The tools an ``active_tool_names`` filter leaves on, in registry order.

    ``None`` means "no filter" (``AgentState.active_tool_names`` semantics,
    ``types.py:80-82``), NOT "nothing active" — the same materialization
    :meth:`AgentHarness._action_get_active_tools` performs. Order comes from
    the registry rather than from the filter so ``--tools ls,read`` and
    ``--tools read,ls`` produce a byte-identical prompt; the filter is a set
    and treating it as an ordering would make the prompt depend on argv
    spelling.
    """

    if active is None:
        return list(tools)
    allowed = set(active)
    return [t for t in tools if t.name in allowed]


def _policy_visible_tools(
    tools: Sequence[AgentTool], active: Sequence[str] | None, policy: ToolPolicy
) -> list[AgentTool]:
    """:func:`_visible_tools`, less what *policy* keeps off (#510) — the first build's set."""

    return [
        t
        for t in _visible_tools(tools, active)
        if policy.excluded(t.name) is None and policy.allows(t.name)
    ]


def _tool_policy(
    parsed: Args,
    settings_manager: SettingsManager | None,
    project_trusted: bool,
    *,
    saved_off: frozenset[str] | None = None,
) -> ToolPolicy:
    """The run's :class:`ToolPolicy` (#510, ADR-0283): the flags, then ``defaultTools``.

    ``saved_off`` given (``/agents use``) keeps the selection the session
    applied; otherwise both files are evaluated as this process loaded them.
    """

    if saved_off is None:
        lists = default_tools_lists(settings_manager, project_trusted=project_trusted)
        saved_off = resolve_saved_off(lists.global_list, lists.project_list, ALL_TOOL_NAMES)
    return build_tool_policy(parsed, saved_off=saved_off, builtin=BUILTIN_TOOL_NAMES)  # #779 R9


def _resolve_system_prompt(
    parsed: Args, cwd: str, *, tools: Sequence[AgentTool], project_trusted: bool = False
) -> str:
    """The BASE system prompt for one harness build (ADR-0196).

    Lifted verbatim out of :func:`_build_harness_options` — which now calls it —
    so ``/agents use`` can recompute a LIVE identity from the *identical* inputs
    the factory would use. The join itself is mirrored exactly once, in
    ``agents.prompt.compose_system_prompt`` (pinned against a real
    ``AgentHarness``); this extraction is what makes drift on the *inputs*
    structurally impossible too.

    ``tools`` is REQUIRED and keyword-only (issue #120), for the same reason
    ``skills=`` on :func:`_resolve_append_chunks` is: this function has three
    production callers on different code paths — the first build in
    :func:`_build_harness_options`, the ``_rebuild`` closure the kernel calls on
    every tool change, and ``/agents use`` (``agents/service.py``) — and the
    last time one of them silently omitted an argument another passed,
    ``/agents use`` shipped a
    prompt that told the model about none of the profile's skills while
    ``/skills`` still listed them. A default here would make the identical
    defect available again — with the tool list instead of the skill list, and
    with no symptom a human could see.

    An explicit ``--system-prompt`` still wins and ignores ``tools`` entirely,
    which is pi's ``customPrompt`` branch: a user who supplies their own prompt
    is not asking us to edit it.
    """

    from .system_prompt_files import discover_system_prompt_file

    parsed.system_prompt_source_path = None
    if parsed.system_prompt is not None:
        return parsed.system_prompt
    content, parsed.system_prompt_source_path = discover_system_prompt_file(
        cwd, "SYSTEM.md", project_trusted=project_trusted
    )
    return content if content is not None else build_system_prompt(cwd, tools=tools)


def _resolve_append_chunks(
    parsed: Args,
    cwd: str,
    *,
    skills: list[Any] | None = None,
    live_tool_names: Sequence[str] | None = None,
    project_trusted: bool = False,
) -> list[str]:
    """The APPEND chunks for one harness build (ADR-0196).

    ORDER, which is part of the contract and pinned by tests:
    profile append → explicit ``--append-system-prompt`` chunks OR discovered
    ``APPEND_SYSTEM.md`` → ``AGENTS.md`` project context → skills catalog
    (ADR-0257). That is pi's order (``system-prompt.ts``, both branches) and it
    was corrected to match in #121 / ADR-0217 — see the comment on the
    assembly below for the line numbers and for why the old
    context-outranks-the-user order was a real defect and not a style choice.

    Companion to :func:`_resolve_system_prompt`, lifted from the same function
    for the same reason. Returns a FRESH list every call and never mutates
    ``parsed.append_system_prompt`` — which is what lets ``_apply_prompt_files``
    normalize the file flags exactly once without any rebuild double-appending.

    ``skills`` (#115) is the loaded skill list, and the skills catalog is
    assembled HERE rather than at the ``options.append_system_prompt``
    assignment because ``/agents use`` recomputes the live identity by calling
    this function directly (``agents/service.py``).

    An earlier version of this paragraph claimed that "one site means the two
    paths cannot disagree about whether the catalog is present". That was
    FALSE, and it shipped: one assembly site is not one CALL site, and
    ``agents/service.py`` was passing no ``skills=`` at all, so ``/agents use``
    silently took the ``None`` default and rebuilt the live prompt without the
    catalog while ``set_skills`` kept ``/skills`` listing the same skills.
    Measured: factory build 3885 chars WITH ``<available_skills>``, the same
    identity after ``/agents use`` 3345 chars without it — #115's own defect,
    reintroduced on the one path whose comment said it could not happen.

    So the guarantee this parameter actually buys is narrower and worth stating
    exactly: the catalog is FORMATTED in one place, so the two paths cannot
    disagree about its SHAPE. Whether it is present at all still depends on
    every caller passing ``skills=``, and the default is silently "no catalog".
    ``tests/tui/test_agents_command.py`` pins the ``/agents use`` call site for
    that reason — and its own expectation helper has to pass ``skills=`` too, or
    it compares a broken build against a broken expectation and always passes.

    It is a PARAMETER, not a load performed inside this function, on purpose:
    ``_resolve_skill_dirs`` reads the real ``~/.aelix/agent/skills`` when
    ``AELIX_CODING_AGENT_DIR`` is unset, so a loader in here would make every
    test that builds harness options depend on the developer's own installed
    skills — green on CI, red on a machine with one skill in it. ``None``
    (the default) means "no catalog", which is what every existing caller
    wants and gets without editing.
    """

    # PI'S ORDER (#121 forward-sync): base prompt → ``appendSystemPrompt`` →
    # project context → skills catalog. Read off ``system-prompt.ts`` on pi
    # main, where BOTH branches agree — the ``customPrompt`` branch at
    # ``:49-67`` (append ``:49-51``, context ``:54-61``, skills ``:65-67``) and
    # the default branch at ``:140-157`` (append ``:140-142``, context
    # ``:145-152``, skills ``:155-157``).
    #
    # Aelix used to return ``[context, *user_appends, catalog]``. That is not a
    # cosmetic divergence: an ``AGENTS.md`` arrives with a ``git clone`` and is
    # injected TRUST-INDEPENDENTLY by decision (#121, ADR-0217), so putting it
    # first made an untrusted repo's text outrank the chunk the user typed on
    # their own command line. Between those two the user's
    # ``--append-system-prompt`` is the one that should sit later. Pi already
    # had it right.
    #
    # The harness joins all of these onto the base system prompt with ``"\n\n"``
    # at ``__init__`` time (``harness/core.py:802-803``). A FRESH list, never
    # ``parsed.append_system_prompt`` itself — see the docstring.
    from .system_prompt_files import discover_system_prompt_file

    append: list[str] = list(parsed.append_system_prompt)
    parsed.append_system_prompt_source_path = None
    # A profile body is an identity chunk, not a user-supplied append flag.
    # Explicit appends (including an empty flag) suppress file discovery.
    profile_chunks = 1 if parsed.profile_append_system_prompt is not None else 0
    explicit_append = bool(
        {"append_system_prompt", "append_system_prompt_files"} & parsed.provided
        or parsed.append_system_prompt_files
        or len(append) > profile_chunks
    )
    if not explicit_append:
        content, parsed.append_system_prompt_source_path = discover_system_prompt_file(
            cwd, "APPEND_SYSTEM.md", project_trusted=project_trusted
        )
        if content is not None:
            append.append(content)
    # Auto-discovered AGENTS.md project context (Pi ``--no-context-files`` gate).
    if not parsed.no_context_files:
        context = discover_context_files(cwd)
        if context:
            append.append(context)
    # Skills land LAST of the appended sections. Pi appends the catalog under a
    # custom ``--system-prompt`` too — measured — so this is deliberately NOT
    # inside ``build_system_prompt`` where the extension signpost lives and a
    # custom prompt drops it.
    # ``live_tool_names`` is passed only by the REBUILD path, where a real
    # active set exists; the first build has none and falls back to the
    # flag-level predicate. Without it the catalog gate and the tool block
    # disagreed after any runtime tool change — see ``skills_catalog_visible``.
    if skills and skills_catalog_visible(
        no_tools=parsed.no_tools,
        no_builtin_tools=parsed.no_builtin_tools,
        active_tools=_resolve_active_tools(parsed),
        live_tool_names=live_tool_names,
    ):
        catalog = format_skills_for_prompt(skills)
        if catalog:
            append.append(catalog)
    return append


async def _build_harness_options(
    parsed: Args,
    session: Session,
    *,
    mcp_tools: list[AgentTool] | None = None,
    get_api_key_and_headers: Callable[..., Any] | None = None,
    project_trusted: bool = True,
    # #638 — ``--approve`` or a saved yes for this folder; see
    # :func:`_project_explicitly_trusted`. ``False`` refuses a module-shaped
    # ``-e`` that a project path answers.
    project_explicitly_trusted: bool = False,
    permission_ext: PermissionExtension | None = None,
    agents_ext: Any | None = None,
    # #797 — the launch's failed import of ``aelix-agents`` (``_bundled_load_error``),
    # listed with this build's own bundled failures and the loader's errors.
    agents_load_errors: Sequence[Any] = (),
    # #722 (ADR-0293) — the job service's bridge extension; ``None`` while
    # background jobs are off (``jobs/activation.py``), which adds nothing.
    jobs_ext: Any | None = None,
    captured_extensions: list[Any] | None = None,
    captured_extension_errors: list[Any] | None = None,
    # #25 (ADR-0284) — filled with ``{"inventory": …, "records": …}``: every
    # extension this build discovered, on or off, and what became of it.
    captured_inventory: dict[str, Any] | None = None,
    # #25 (verify V5) — what a delegating parent kept off: off here too.
    inherited_extension_off: ExtensionOffRecord | None = None,
    # #25 (verify V11) — the TUI is up: a load error is committed to its
    # transcript (``/new``, ``/fork``, ``/resume``), not printed over the input.
    quiet_load_errors: bool = False,
    settings_manager: SettingsManager | None = None,
    flag_values: Mapping[str, bool | str] | None = None,
    on_reload: bool = False,
    model_registry: Any | None = None,
    default_provider: str | None = None,
    skills: list[Any] | None = None,
    # Issue #120 — the LIVE skill set, read at rebuild time rather than at
    # build time. ``skills`` above is the snapshot the init-time append chunks
    # are composed from; a rebuild happens later, and by then ``/agents use``
    # may have replaced the loaded set in the holder both sides share. Pi's
    # ``_rebuildSystemPrompt`` re-reads ``_resourceLoader.getSkills()`` on
    # every call for exactly this reason (``agent-session.ts:1043``); a
    # snapshot here would re-emit the previous profile's catalog on the next
    # tool change. ``None`` falls back to ``skills``, which is correct for
    # every caller that has no holder (tests, one-shot builds).
    skills_provider: Callable[[], list[Any]] | None = None,
    app_mode: str | None = None,
    # #376 — the model the session being opened last ran on (``(provider, id)``),
    # to restore in place of ``parsed``'s; ``None`` when the caller found none to
    # restore or the user named a model (see the resolve below).
    restore_selection: tuple[str, str] | None = None,
    # #376 — a holder the resolve below fills: ``"route"`` is the restored
    # :class:`ResolvedRoute`, or ``None`` when ``parsed`` decided the model.
    restore_report: dict[str, Any] | None = None,
    # #434 — ``/reload``'s current model (``ReloadSeed.model``). Without
    # ``keep_exactly``, kept only when a hold removed its id (ADR-0264 §4.4).
    keep_model: Model | None = None,
    # #663 (ADR-0289 D3), #679 — a reload, and the build that puts a session back
    # after a failed one, run on ``keep_model`` as it is, whatever the launch
    # inputs or the session's record say (``_reload_keeps_its_model``).
    keep_exactly: bool = False,
) -> AgentHarnessOptions:
    """Assemble :class:`AgentHarnessOptions` from parsed CLI args.

    Sprint 6h₆ is print + JSON + RPC only — the ``SettingsManager`` port
    is deferred (ADR-0089 §"Carry-forward"). Model defaults derive from
    ``--provider`` / ``--model`` flags via a bare :class:`Model` — Pi's
    rich model-resolution path (provider lookup, cost map, thinking
    levels, etc.) lands with the ``SettingsManager`` port.

    ``get_api_key_and_headers`` (P0 #7 / ITEM 6) is threaded onto the
    harness options so the provider-auth cascade (runtime ``--api-key``
    override → stored → OAuth → env) reaches ``_make_stream_fn``. It is
    :data:`None` on the env-only path (no ``--api-key``), preserving the
    adapter's direct ``get_env_api_key`` resolution (no regression).

    ``agents_ext`` (ADR-0197, P2) is the bundled ``aelix-agents`` delegation
    extension, or :data:`None` when delegation is off — which is the P2 default.
    Typed ``Any`` deliberately: product-core must not import band 3 to name it.
    See the prepend site below for the ordering + depth invariants.

    ``skills`` (#115) is the loaded skill list, threaded through to
    :func:`_resolve_append_chunks` which turns it into the model-facing
    ``<available_skills>`` catalog. Defaults to :data:`None` = no catalog, so
    every pre-#115 caller (and every test that builds options directly) is
    unchanged and stays independent of the developer's own installed skills.
    """

    # The turn model is resolved BELOW, after the extensions load — see the
    # #344 / ADR-0249 note there. Nothing between here and that point reads it.
    # Resolve to an absolute path so the tool sandbox root + AGENTS.md anchor are
    # stable even if something later chdir's the process (e.g. a bash-tool ``cd``).
    cwd = str(Path.cwd())

    # Sprint 6h₁₁: wire the coding toolset + a real coding-agent system prompt.
    # Previously the harness ran with EMPTY tools + EMPTY system prompt (a bare
    # chat model with no identity and no ability to touch files). The 7 built-in
    # tools (read/write/edit/bash/grep/find/ls) + the base prompt make it an
    # actual coding agent. An explicit ``--system-prompt`` still overrides.
    tools = list(create_all_tools(cwd, _tool_options_for(app_mode)).values())
    # MCP (Tier 4) tools, connected once in _async_main and shared across
    # harness rebuilds, join the built-in toolset (``<server>__<tool>`` names).
    if mcp_tools:
        tools.extend(mcp_tools)
    # --tools / --no-tools gating (Pi ``main.ts:369-375``).
    #
    # Issue #24-FU (adversarial-review MEDIUM): on RELOAD, do NOT re-apply the raw
    # ``--tools`` filter through the harness's RAISING active-tool validator. If
    # ``--tools`` named an extension tool whose extension was since removed,
    # ``_action_set_active_tools`` raises inside ``AgentHarness`` construction
    # (core.py) — and reload() has ALREADY disposed the old harness by then, so the
    # raise would BRICK the session (not a clean error). Pi's reload never crashes
    # here because it re-seeds the LIVE ``getActiveToolNames()`` and
    # ``setActiveToolsByName`` SILENTLY filters unknown names. aelix instead builds
    # the reloaded harness UNFILTERED (all tools active) and lets
    # ``AgentSessionRuntime.reload()`` step-6 restore the pre-reload filter,
    # intersected with the rebuilt registry (dropping the removed name) + the
    # extension-tool union. ``_resolve_active_tools`` still applies on first build /
    # /new / /fork / /resume.
    active_tool_names = None if on_reload else _resolve_active_tools(parsed)
    # #510 (ADR-0283) — the run's tool policy: ``--exclude-tools``, the locks
    # the other tool flags (or a profile's overlay of them) set, and what the
    # ``defaultTools`` setting turns off, read from both files as this process
    # loaded them (``/reload`` re-read them first). The harness commits every
    # registry and active-set change through it, so this build, every
    # ``register_tool``, an MCP attach and ``/reload`` all obey the same rules.
    tool_policy = _tool_policy(parsed, settings_manager, project_trusted)
    # Issue #120 — the FIRST build's tool list, which is a floor and not the
    # final answer. Extensions have not registered yet here (``agents_ext`` and
    # ``StatusExtension`` are appended ~40 lines below, and on-disk extensions
    # load inside the factory), so this can only see the built-ins plus the
    # already-connected MCP tools, filtered by the flag-level allowlist. The
    # post-registration rebuild in :func:`_harness_factory` is what makes it
    # exact; the ``you may have access to other custom tools`` sentence in the
    # prompt is what makes it honest in the window before that runs.
    first_tools = _policy_visible_tools(tools, active_tool_names, tool_policy)
    system_prompt = _resolve_system_prompt(
        parsed,
        cwd,
        tools=first_tools,
        project_trusted=project_trusted,
    )
    # Extensions: built-in safety (Guardrail FIRST so hard-deny patterns like
    # ``rm -rf`` short-circuit via first-block-wins BEFORE the permission
    # prompt) PREPENDED ahead of on-disk + explicit ``--extension`` paths.
    # ``--no-extensions`` disables auto-discovery (project-local + global +
    # entry_points) but keeps explicit ``-e`` paths — Pi ``noExtensions``
    # (``resource-loader.ts:395-399``). All build against ONE shared runtime
    # the harness reuses (``runtime=``) so ``ctx.ui`` / ``ctx.has_ui`` bindings
    # reach the handlers.
    #
    # Project Trust gate (Sprint P0 #10): when ``project_trusted`` is False the
    # auto-discovered ``cwd/.aelix/extensions/`` tier is SUPPRESSED
    # (``no_project_local=True``) so untrusted project-local .py is never
    # exec_module'd — but explicit ``-e`` paths and the global tier still load
    # (they are user-chosen, not project-local). The trust decision is resolved
    # in ``_async_main`` BEFORE this factory runs, so the gate precedes any
    # project-local code execution.
    # Hold-the-ref (WP-0 STEP 3, ADR-0157): the ONE ``permission_ext`` built in
    # ``_async_main`` is threaded in so the posture + ``_session_allows`` survive
    # ``/resume`` / ``/new`` / ``/fork`` rebuilds — a security requirement (a
    # fresh per-rebuild instance would silently reset posture to DEFAULT AND lose
    # the session-approve set). The Guardrail stays FIRST so its hard-deny
    # patterns short-circuit BEFORE the permission gate (first-block-wins); DO
    # NOT reorder — YOLO posture relies on Guardrail running first.
    permission = permission_ext if permission_ext is not None else PermissionExtension()
    # ADR-0197 (P2) — the bundled ``aelix-agents`` delegation extension.
    # APPENDED, never inserted: Guardrail stays FIRST (first-block-wins, see the
    # DO NOT REORDER note above) and the permission gate second, so OUR
    # ``tool_call`` handler — which carries the spawn-time consent gate (§(i)) —
    # runs LAST. A guardrail hard-deny and a permission denial therefore both
    # win over delegation, and neither can be softened by it.
    #
    # The DEPTH GATE lives here as well as in the seam (``bind_subagents``,
    # finding I4) and in the tool itself: a process already at
    # ``MAX_SUBAGENT_DEPTH`` must not even LOAD the extension, so a nested child
    # physically has no ``agent`` tool regardless of ``inherit_extensions:`` or
    # an explicit ``-e``. ``agents_ext is None`` is the ordinary state — P2 is
    # default-off (``[features] agents``), and ``_agents_delegation_enabled``
    # decides that once, in ``_async_main``.
    prepend_extensions: list[Any] = [GuardrailExtension(), permission]
    if agents_ext is not None and subagent_depth() < MAX_SUBAGENT_DEPTH:
        prepend_extensions.append(agents_ext)
    # #101 — the bundled read-only introspection extension. APPENDED for the
    # same ordering reason as ``agents_ext``: it subscribes to ``tool_call``, and
    # nothing that is not a gate may run ahead of Guardrail/Permission. Its
    # handler returns ``None`` unconditionally, so it can neither block, allow
    # nor rewrite a call — it only keeps the ``ExtensionContext``, which is the
    # only channel through which the tool ever sees a cwd or an active tool set.
    #
    # Function-local + guarded, mirroring ADR-0197 §(a): a broken or absent
    # package degrades to "no status tool" rather than bricking startup.
    bundled_errors: list[Any] = list(agents_load_errors)  # #797: a failed import is a load error too
    try:
        from aelix_status import StatusExtension
    except Exception as exc:  # noqa: BLE001 — never fatal
        print(f"Warning: aelix-status unavailable: {exc}", file=sys.stderr)
        bundled_errors.append(_bundled_load_error("aelix-status", exc))
    else:
        prepend_extensions.append(
            StatusExtension(
                mode=app_mode,
                # A CALLABLE over the RESOLVED decision, never
                # ``ctx.is_project_trusted()``: that getter's unbound default is
                # ``True`` (``extensions/api.py`` ``is_project_trusted or
                # (lambda: True)`` / ``harness/core.py:344``), so a harness that
                # nobody told about trust reports itself trusted.
                project_trusted=lambda: project_trusted,
                # The SAME holder ``/extension``'s viewer reads, by reference, so
                # the rebuilt extension set after /reload is visible to the tool.
                extensions=captured_extensions,
            )
        )
    # #722 (ADR-0293) — the ``job`` tool, ``/jobs`` and the stop of a session's
    # jobs at its ``session_shutdown``. It subscribes to no ``tool_call``, so its
    # place after the gates decides nothing. Built only while jobs are active.
    if jobs_ext is not None:
        prepend_extensions.append(jobs_ext)
    loaded = await discover_and_load_extensions(
        [str(p) for p in parsed.extensions],
        cwd=Path(cwd),
        agent_dir=Path(get_agent_dir()),
        prepend=prepend_extensions,
        no_discovery=parsed.no_extensions,
        no_project_local=not project_trusted,
        project_explicitly_trusted=project_explicitly_trusted,
        # Issue #91 provenance gate — the ``--trust-extension-path`` override
        # (distribution names allowed despite resolving outside site-packages).
        trusted_ep_dists=frozenset(parsed.trust_extension_paths),
        # Issue #24-FU — on reload, carry the user's restored extension flag
        # values into the fresh runtime BEFORE each ``setup()`` re-runs (``None``
        # on first build / /new / /fork / /resume, where fresh defaults are
        # correct). See :class:`ReloadSeed`.
        flag_values=flag_values,
        # #25 (ADR-0284, phase P) — the ``extensions`` settings filter, both
        # files by ADR-0279 D2 (``/reload`` re-read them first): an extension
        # turned off there is listed by ``/extension`` and never imported.
        # ``-e`` and the built-ins above are never filtered.
        entry_filter=extension_filter(
            _extension_lists(settings_manager, cwd, project_trusted),
            phase="P",
            inherited=inherited_extension_off,
        ),
    )
    if not (quiet_load_errors or (on_reload and app_mode == "interactive")):
        # #25 (the design's M3): under the TUI a ``/reload`` commits one
        # transcript line naming each failure instead — this print landed raw
        # on the input row, inside an open panel; ``/new``, ``/fork`` and
        # ``/resume`` commit theirs below the new banner (verify V11).
        exits = {
            id(o.error)
            for o in loaded.outcomes
            if o.error is not None and o.error_type == "SystemExit"
        }
        for err in loaded.errors:
            if id(err) in exits:
                # #664 (verify V9) — named, as /extension names it: a
                # ``sys.exit("msg")`` read as a bare "msg", a RuntimeError's text.
                err = dataclasses.replace(err, error=f"SystemExit: {err.error}")
            print(f"Warning: extension load: {err}", file=sys.stderr)
    # #344 / ADR-0249 (X1) — bind the registry to THIS build's runtime before the
    # model is resolved, so an extension ``register_provider`` made during
    # ``setup()`` is already a registry provider when ``resolve_model`` looks.
    # This is pi's order: ``createAgentSessionServices`` flushes
    # ``pendingProviderRegistrations`` into the model runtime
    # (``packages/coding-agent/src/core/agent-session-services.ts:158-169`` @
    # 1ff5b6fdd) before ``main.ts`` resolves the CLI model. Resolving first — the
    # old order — made an extension provider unselectable at launch AT ALL
    # (``--model extprov/m1`` and ``--provider extprov --model m1`` were both
    # refused as ``api='unknown'``, C5/C6), and with ``OPENROUTER_API_KEY`` set
    # sent ``extprov/m1`` to OpenRouter (C4). Runs on every build — first, /new,
    # /fork, /resume AND /reload — because each one loads a fresh runtime whose
    # registrations are queued again. The bind after ``AgentHarness(opts)`` in
    # ``_harness_factory`` stays: it is idempotent (the queue was drained here)
    # and still flushes anything queued during construction; a registration
    # made later, at ``session_start``, reaches the bound registry immediately
    # (``ExtensionAPI.register_provider`` fans out) but after this resolve —
    # the same point pi resolves at.
    if model_registry is not None:
        loaded.runtime.bind_model_registry(model_registry)  # pyright: ignore[reportArgumentType]
    # Resolve the turn model — pi's order with ADR-0250's two guards (#362); an
    # unresolvable string is a placeholder no turn runs (``_async_main`` reports
    # the route's error). ``model_registry`` is threaded so a models.json custom
    # provider — invisible to the build-time catalog — resolves its real ``api``
    # instead of the ``"unknown"`` that raises at the first turn (#98), and so the
    # resolver sees the providers the user defined and the credentials they hold.
    # ``default_provider`` carries settings.json ``defaultProvider`` as a VALUE
    # rather than being read from ``settings_manager`` here: a per-call read is
    # free to drift between the three resolve sites, and it must reach
    # ``resolve_model`` as its own argument (never merged into ``parsed.provider``)
    # or it impersonates an explicit ``--provider`` and switches off the
    # ``<provider>/<model>`` shorthand and the whole pi order with it (#98).
    # ``enrich_copilot_base_url`` adopts the registry's modify_models-injected
    # proxy-ep base_url for github-copilot (the enterprise/business host), which
    # ``resolve_model``/``get_model`` leaves at the static individual default.
    #
    # #376 — a resumed session's own model first, when the caller passes one
    # (``restore_selection``: the session has history and the user named no
    # model): pi restores it before ``findInitialModel`` (``core/sdk.ts:217-251``
    # at ``pi@1cedd3272``). Resolved HERE, after the bind above, so a provider
    # an extension's ``setup()`` registers is as visible to it as to the launch;
    # and before the thinking-level restore, which clamps against this model
    # (ADR-0239 decision 7's ordering note). When it cannot run, ``parsed``
    # decides as it always has: that is the fallback.
    route = (
        restore_session_route(restore_selection, model_registry)
        if restore_selection is not None and not (keep_exactly and keep_model is not None)
        else None
    )
    if keep_exactly and keep_model is not None:
        # #663 (Codex R06), #679 — a ``set_model`` choice is no session record and
        # no launch input: without this a reload came back on ``--model``. A
        # restored route, so no late-provider hold is applied after it either.
        route = ResolvedRoute(keep_model, "session")
    if (
        route is None
        and keep_model is not None
        and removed_selection(model_registry, keep_model.provider, keep_model.id)
    ):
        # #434 (ADR-0264 §4.4) — ``/reload`` keeps the open session's model on a
        # removed id, as pi's ``/reload`` keeps its ``AgentSession``; a resume,
        # ``/fork`` or ``/import`` of it falls back.
        route = ResolvedRoute(keep_model, "session")
    if restore_report is not None:
        restore_report["route"] = route
    if route is None:
        route = resolve_route(
            parsed.model,
            parsed.provider,
            model_registry,
            default_provider,
            typed_key=parsed.api_key is not None,
        )
    if restore_report is not None:
        # #413 — the route this build runs on (restored or resolved): the
        # factory asks whether it is pending (``_route_pending``).
        restore_report["built"] = route
    model = enrich_copilot_base_url(route.model, model_registry)
    if parsed.registration_route is not None and model_registry is not None:
        try:
            model_registry.require_registration_route(parsed.registration_route)
        except ValueError as exc:
            raise _DelegatedRouteError(str(exc)) from exc
        reason = model_registry.registration_route_error(model)
        if reason:
            raise _DelegatedRouteError(reason)
    # WP-8 (Feature 3) — capture the discovered extensions ONCE for the TUI's
    # /extension viewer. ``discover_and_load_extensions`` runs per harness build
    # (it is called here, inside the factory), so the caller passes a mutable
    # holder and reads back the list AFTER the first build. The list is stable
    # across rebuilds (same on-disk set); a fresh holder is repopulated each
    # build, which is harmless (the TUI captured the first one).
    if captured_extensions is not None:
        captured_extensions.clear()
        captured_extensions.extend(loaded.extensions)
    # #126 — the refusals travel with the extensions, through the same holder
    # pattern. Without them the /extension manager could only show what loaded,
    # so a pack refused for untrusted provenance or a capability gate was
    # indistinguishable there from one that was never installed.
    if captured_extension_errors is not None:
        captured_extension_errors.clear()
        captured_extension_errors.extend(loaded.errors)
        captured_extension_errors.extend(bundled_errors)  # #797
    if captured_inventory is not None:
        captured_inventory["inventory"] = build_inventory(
            loaded, no_extensions=bool(parsed.no_extensions), bundled=bundled_errors
        )
        captured_inventory["records"] = list(loaded.discovered)
    # Seed the message-queue modes from persisted settings so a ``/settings``
    # steering / follow-up change SURVIVES restart (and reaches /new / /fork /
    # /resume). Both had get/set pairs on SettingsManager but no startup
    # consumer, so the harness always booted the AgentHarnessOptions default
    # ("one-at-a-time") and every persisted change silently reverted on relaunch
    # — unlike theme / thinking-level / default-model, which are all seeded.
    # The getter returns "one-at-a-time" when unset, matching the dataclass
    # default, so no-SettingsManager / unset stays behaviourally unchanged.
    steering_mode = "one-at-a-time"
    follow_up_mode = "one-at-a-time"
    if settings_manager is not None:
        steering_mode = settings_manager.get_steering_mode()
        follow_up_mode = settings_manager.get_follow_up_mode()
    options = AgentHarnessOptions(
        model=model,
        session=session,
        cwd=cwd,
        tools=tools,
        system_prompt=system_prompt,
        extensions=loaded.extensions,
        runtime=loaded.runtime,
        active_tool_names=active_tool_names,
        tool_policy=tool_policy,
        # ADR-0196 — ``--thinking <level>`` (and therefore an agent profile's
        # ``thinking:``) was PARSED BUT UNCONSUMED: ``args.py`` was the only
        # writer of ``parsed.thinking`` and nothing in the product core ever
        # read it, so the flag silently did nothing on every launch. The kernel
        # seam already existed (``AgentHarnessOptions.thinking_level`` →
        # ``AgentState.thinking_level``, core.py:298 / :845-846), so wiring it
        # is this one kwarg. ``None`` leaves the ``"off"`` state default
        # (types.py:84) untouched, which is the pre-fix behaviour for everyone
        # who never passed the flag.
        thinking_level=parsed.thinking,
        steering_mode=steering_mode,
        follow_up_mode=follow_up_mode,
        get_api_key_and_headers=get_api_key_and_headers,
        # Issue #5 (Lane C): surface the resolved trust state to extensions via
        # ``ctx.is_project_trusted()``.
        project_trusted=project_trusted,
        # Issue #44 — thread the ONE startup ``SettingsManager`` (built at
        # ``_async_main`` and shared with the TUI) into the harness so
        # ``harness.settings_manager`` is non-None and ``harness.reload()`` stops
        # raising ``invalid_state`` (core.py guard). The aelix-agent-core seam
        # (field/threading/property/reload) already exists (commit 4659a99); this
        # is the dormant coding-agent glue mirroring pi ``main.ts`` constructing
        # the AgentSession with its ``settingsManager``. Pure threading: no
        # production caller invokes ``reload()`` yet (TUI/CLI ``/reload`` calls
        # ``reload_resources()``), so this changes no observable behavior until
        # the moat-chain reload (#24) consumes it. Same hold-the-ref pattern as
        # ``permission_ext`` / ``model_registry`` — one shared instance reaches
        # every rebuild so reload survives ``/new`` / ``/fork`` / ``/resume``.
        settings_manager=settings_manager,
        # #722 (ADR-0293) — the kernel's notice inbox, on only while background
        # jobs are (``jobs_ext`` is built then and only then).
        notice_inbox=jobs_ext is not None,
    )

    options.append_system_prompt = _resolve_append_chunks(
        parsed,
        cwd,
        skills=skills,
        project_trusted=project_trusted,
        # #510 — the first build knows the built-ins the policy leaves on, and
        # ``read`` is one of them: an excluded or saved-off ``read`` must not
        # have the catalog tell the model to use it (pi #10635's lesson).
        live_tool_names=[t.name for t in first_tools],
    )

    # Issue #120 — the callback that keeps the prompt's tool list true for the
    # rest of the session. It returns the COMPLETE prompt (see the kernel field
    # docs), composed through the SAME two helpers ``/agents use`` uses, so the
    # three paths that can install a system prompt — first build, ``/agents
    # use``, and a live tool change — cannot disagree about anything except the
    # tool list itself.
    #
    # It closes over ``parsed`` on purpose, not over a snapshot: ``parsed`` is
    # the one mutable Args the factory and ``AgentProfileService`` share
    # (ADR-0196), so a ``/agents use`` that set ``system_prompt`` is honoured
    # here for free, and a later tool change cannot clobber the profile's
    # identity with the default prompt.
    #
    # The skills are read THROUGH ``skills_provider`` on every call, never
    # closed over as a value — see that parameter for why a snapshot here
    # would re-emit a stale catalog after ``/agents use``.
    def _rebuild(active: list[AgentTool]) -> str:
        live_skills = skills_provider() if skills_provider is not None else skills
        return compose_system_prompt(
            _resolve_system_prompt(parsed, cwd, tools=active, project_trusted=project_trusted),
            _resolve_append_chunks(
                parsed,
                cwd,
                skills=live_skills,
                project_trusted=project_trusted,
                # The rebuild KNOWS the active set, so the skills catalog's
                # read-tool gate must consult it rather than re-deriving from
                # the flags — otherwise the catalog and the tool block, both in
                # the same prompt, disagree after any runtime tool change.
                live_tool_names=[t.name for t in active],
            ),
        )

    options.system_prompt_rebuilder = _rebuild
    return options


_ONE_SHOT_HINT = "↑/↓ to move · Enter to choose · Esc to cancel"


def _one_shot_rows(body: str, options: Sequence[str], idx: int, width: int) -> str:
    """The rows :func:`_prompt_one_shot_select` draws at *width* columns (#380).

    The body, a blank row, one row per option (``→ `` on *idx*), a blank row
    and the key hint, each line cut into rows no wider than *width* after its
    last space, as pi's ``wrapTextWithAnsi`` and the approval prompt's
    ``_cut`` do: ``tui/context.py``'s ``_title_rows``, reused, which also draws
    a character ``safe_for_terminal`` would remove by its name in reverse video
    (a path from the filesystem can hold an ESC). The window wrapped by cell
    before, so at 120 columns the trust body read ``on your m`` / ``achine``
    and ``apply .`` / ``aelix/settings.json``. A word wider than the row (a
    long path) is still cut where the row is full. Rows that fit come back as
    they were, so a body at a width that holds it is drawn byte for byte.
    Returns ANSI text holding no SGR but 7 and 27.
    """

    from aelix_coding_agent.tui.context import _title_rows  # noqa: PLC0415

    lines = [body, ""]
    lines += [f"{'→ ' if i == idx else '  '}{label}" for i, label in enumerate(options)]
    lines += ["", _ONE_SHOT_HINT]
    return "\n".join(row for line in lines for row in _title_rows(line, width))


async def _prompt_one_shot_select(body: str, options: list[str]) -> str | None:
    """A1 seam (Sprint P0 #10) — the one-shot pre-``run_tui`` selector.

    The bootstrap-order tension (spec §2.6): extensions load inside the
    harness factory and MCP connects BEFORE ``run_tui`` builds its chrome, so
    a security decision must be made before any project-local code runs — but
    the persistent TUI's ``ctx.ui.select`` is not yet bound. A1 resolves this
    with a tiny DEDICATED ``prompt_toolkit.Application`` (a one-shot full-screen
    selector) that runs to completion and returns BEFORE the harness factory /
    MCP connect, so the gate strictly precedes execution.

    Returns the CHOSEN LABEL, or :data:`None` on Esc / Ctrl+C. Returns
    :data:`None` too when the ``[tui]`` extra is missing (prompt-toolkit
    unavailable). Both are the same signal on purpose: every caller is a
    consent gate, and "no answer" must mean DENY, never "assume yes".

    ADR-0196 extracted this out of :func:`_prompt_project_trust_interactive`
    verbatim so :func:`_confirm_project_agent` reuses the exact same widget —
    and, more to the point, the exact same fail-closed paths — rather than
    growing a second hand-rolled consent dialog that could drift from it.
    """

    try:
        from prompt_toolkit.application import Application
        from prompt_toolkit.application.current import get_app
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import Layout, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        # #380: ``_one_shot_rows`` draws with the TUI's row cutter; a TUI that
        # cannot be imported denies here, before the app runs, like the rest.
        import aelix_coding_agent.tui.context  # noqa: F401
    except ImportError:
        # No TUI extra → cannot prompt; caller denies by default.
        return None

    state = {"idx": 0}

    def _render() -> ANSI:
        # #380: wrapped at the width of THIS paint, so a resize re-wraps.
        width = get_app().output.get_size().columns
        return ANSI(_one_shot_rows(body, options, state["idx"], width))

    kb = KeyBindings()
    chosen: dict[str, str | None] = {"label": None}

    @kb.add("up")
    def _up(_e: object) -> None:
        state["idx"] = (state["idx"] - 1) % len(options)

    @kb.add("down")
    def _down(_e: object) -> None:
        state["idx"] = (state["idx"] + 1) % len(options)

    @kb.add("enter")
    @kb.add("c-j")
    def _enter(event: Any) -> None:
        chosen["label"] = options[state["idx"]]
        event.app.exit()

    @kb.add("escape")
    @kb.add("c-c")
    def _cancel(event: Any) -> None:
        chosen["label"] = None
        event.app.exit()

    app: Any = Application(
        layout=Layout(
            # ``wrap_lines=True`` because the body of every caller is a PATH and
            # the path is the actionable half. Measured live at 110 columns
            # (#137): the session-ownership prompt printed
            # ``…/T/tmpqkz8hd9y/sessions/`` and stopped — the file the question
            # was about was off the right edge, clipped rather than wrapped,
            # because that is ``Window``'s default. The project-trust gate shows
            # a cwd and the project-agent confirmation shows a file, so both
            # gain the same way. Since #380 ``_render`` hands it rows that
            # already fit, cut after a space (``_one_shot_rows``); this window
            # wrap cut mid-word, and stays only as the net for a row measured
            # narrower than prompt-toolkit draws it.
            Window(
                FormattedTextControl(_render, focusable=True, key_bindings=kb),
                wrap_lines=True,
            )
        ),
        full_screen=False,
    )
    await app.run_async()

    return chosen["label"]


async def _prompt_project_trust_interactive(
    cwd: Path,
) -> ProjectTrustPromptResult | None:
    """A1 seam (Sprint P0 #10) — the project-trust one-shot selector.

    A thin caller of :func:`_prompt_one_shot_select` (ADR-0196 extraction).
    Returns the user's :class:`ProjectTrustPromptResult`, or :data:`None` on
    Esc / Ctrl+C **and** when the ``[tui]`` extra is missing — the caller then
    denies by default, which is the safe direction.
    """

    label = await _prompt_one_shot_select(
        format_project_trust_prompt(cwd), project_trust_options(cwd)
    )
    if label is None:
        return None
    return interpret_trust_option(label, cwd)


PROJECT_AGENT_CONFIRM_OPTIONS: tuple[str, str] = ("Run this profile", "Cancel")
"""The two answers to the per-identity project-agent confirmation (ADR-0196).

Public (no leading underscore) because ADR-0197 §(f) gives that confirmation a
SECOND consumer — ``tui/commands.py``'s ``/agents run`` — and the two must offer
the same words. The affirmative is index 0 and is matched by IDENTITY against the
rendered option, never by substring: a profile is free to be named ``Cancel``.
"""


def project_agent_confirm_body(name: str, file_path: str) -> str:
    """The body text of the project-agent confirmation prompt (ADR-0196).

    Extracted from :func:`_confirm_project_agent` so ``/agents run`` (ADR-0197
    §(f)) can drive the SAME copy through a different transport. The two
    transports are not interchangeable and that is why only the copy is shared:
    :func:`_prompt_one_shot_select` builds a dedicated one-shot
    ``prompt_toolkit.Application`` for the pre-``run_tui`` window and cannot be
    driven while the REPL's own Application is running, so the in-session caller
    uses the extension UI seam (``harness.runtime.ui``) instead.
    """

    return (
        f"Run project agent profile {name!r}?\n"
        f"{file_path}\n\n"
        "This replaces or extends the agent's system prompt and may change "
        "its model and tools."
    )


async def _confirm_project_agent(profile: AgentProfile) -> bool:
    """pi ``confirmProjectAgents`` (spec §2.2 line 80) — ADR-0196.

    Project trust is a DIRECTORY-level, yes-once decision that ancestors
    inherit (``project_trust.py``'s nearest-ancestor walk); it is emphatically
    NOT consent to a specific identity file that showed up in the repo later.
    Since a project profile also WINS a ``name`` collision against the user's
    own ``~/.aelix/agent/agents/<name>.md``, that combination is an escalation
    primitive on its own — so the second, per-identity confirmation ships in
    the same change as the collision rule it mitigates.

    Fail-closed in every direction: no ``[tui]`` extra, Esc, or Ctrl+C all
    surface as :data:`None` from the selector and therefore ``False`` here,
    mirroring ``project_trust.py``'s own step-6 deny-by-default.
    """

    label = await _prompt_one_shot_select(
        project_agent_confirm_body(profile.name, profile.file_path),
        list(PROJECT_AGENT_CONFIRM_OPTIONS),
    )
    return label == PROJECT_AGENT_CONFIRM_OPTIONS[0]


async def _resolve_project_trust(
    parsed: Args,
    cwd: str,
    app_mode: AppMode,
    *,
    extensions: list[Any] | None = None,
    default_project_trust: DefaultProjectTrust = "ask",
) -> bool:
    """Resolve project trust ONCE, before any project-local code executes.

    ``has_ui`` is True only in interactive mode (print/json/rpc cannot prompt →
    deny-by-default). The interactive prompt is the A1 one-shot selector. On a
    denied + non-interactive run with resources present, prints a clear stderr
    notice (replacing the old post-hoc warning).

    Issue #5 bootstrap: ``extensions`` is the USER/GLOBAL-only vote surface (NEVER
    project-local — those are what's being gated) loaded before this call, and
    ``default_project_trust`` is the persisted global setting. Threading both makes
    ``resolve_project_trusted``'s ``project_trust`` extension event (step 3) fire
    and its ``defaultProjectTrust`` branch (step 5) take effect — both were inert
    in the shipped CLI while this caller omitted them.
    """

    cwd_path = Path(cwd)
    has_ui = app_mode == "interactive"
    trusted = await resolve_project_trusted(
        cwd_path,
        override=parsed.project_trust_override,
        has_ui=has_ui,
        prompt=_prompt_project_trust_interactive if has_ui else None,
        store=ProjectTrustStore(get_agent_dir()),
        extensions=extensions,
        default_project_trust=default_project_trust,
        on_extension_error=lambda msg: print(
            f"Warning: project_trust extension: {msg}", file=sys.stderr
        ),
    )
    return trusted


def _project_explicitly_trusted(
    parsed: Args,
    cwd: str,
    project_trusted: bool,
    default_project_trust: DefaultProjectTrust = "ask",
) -> bool:
    """#638 (owner decisions 2026-11-01) — did the USER say yes to this folder?

    ``--approve``; the global ``defaultProjectTrust: "always"``, read as the
    launch reads it (``get_default_project_trust``: global scope only, so a
    repository cannot set it); or a saved trust decision of yes
    (``trust.json``, nearest ancestor first, so a parent folder's counts: what
    the prompt's "Trust" / "Trust parent folder" and a ``project_trust`` vote
    with ``remember`` write). Read after :func:`_resolve_project_trust`, so an
    answer given at this launch's prompt is already saved.

    Not explicit: a folder with nothing to gate (trusted without a question)
    and an unsaved answer — "Trust (this session only)", a vote without
    ``remember``. ``resolve_project_trusted`` returns one bool and cannot say
    which step decided, so those read the same here as "nothing to gate".

    One saved yes nobody gave counts all the same (a known gap, ADR-0285
    Limits): ``maybe_save_implicit_project_trust_after_reload`` writes ``True``
    for a folder that had nothing to gate at launch once a ``/reload`` finds
    resources there, without asking, and ``trust.json`` holds only the bool.

    Gates exactly one thing: a module-shaped ``-e acme`` that only a path in
    the folder answers loads that path only when this is ``True`` (ADR-0285 D5).
    A malformed store is no decision, as it is for the resolution itself.
    """

    if not project_trusted:
        return False
    if parsed.project_trust_override is not None:
        return parsed.project_trust_override
    if default_project_trust == "always":
        return True
    try:
        return ProjectTrustStore(get_agent_dir()).get(Path(cwd)) is True
    except ValueError:
        return False


#: #367 verify round 4, B1 — the first sentence of every turn-gate reason
#: (``AgentHarness.hold_turns``): a turn refused while a ``session_start`` runs
#: for an undecided launch route, or for a rebuild under the late-provider hold.
_SESSION_START_GATE = "No turn runs while this session's session_start handlers run."


async def _finish_refused_turns(harness: AgentHarness) -> None:
    """#367 verify round 5 — wait out a turn the turn gate refused.

    A ``session_start`` handler's ``trigger_turn`` while turns are held runs as
    a refused turn (``AgentHarness.hold_turns``) in a task of its own. One loop
    pass lets a task created at the end of the emit claim its turn; waiting for
    idle then lets it release, so the turn after the decision (the print
    prompt, a queued RPC prompt) does not find the harness busy.
    """

    await asyncio.sleep(0)
    await harness.wait_for_idle()


def _guard_startup(
    run: Callable[[list[str], contextlib.AsyncExitStack], Awaitable[int]],
) -> Callable[[list[str]], Awaitable[int]]:
    @functools.wraps(run)
    async def guarded(argv: list[str]) -> int:
        async with contextlib.AsyncExitStack() as startup:
            return await run(argv, startup)

    return guarded


def _launch_writer_kind(app_mode: AppMode, parsed: Args) -> WriterKind:
    if app_mode == "rpc":
        return "studio" if parsed.studio_session_writer else "unknown"
    return "unknown" if subagent_depth() > 0 else "cli"


def _release_startup_lock(lock: SessionWriterLock | None) -> None:
    if lock is not None:
        lock.release()


async def _dispose_startup_runtime(runtime: AgentSessionRuntime) -> None:
    with contextlib.suppress(Exception):
        await runtime.dispose()


async def _run_root_command(command: str, argv: list[str]) -> int:
    """Run the root command ``command`` with the arguments after it.

    Each import is lazy so a plain ``aelix`` launch pays nothing for a verb it is
    not running, and each handler is read off its module at call time.
    """

    # Issue #19 (ADR-0185) / #32-A (ADR-0186) — ``aelix extension <subcommand>``.
    # Awaits the ASYNC dispatch directly (we are already inside the
    # ``asyncio.run`` loop — a nested ``asyncio.run`` shim would raise) so the
    # marketplace subcommands can ``await`` the async settings-write flush that
    # persists ``extension_sources``.
    if command == "extension":
        from aelix_coding_agent.cli.extension_install import (
            run_extension_command_async,
        )

        return await run_extension_command_async(argv)

    # #101 — ``aelix docs [<topic>]`` reads the guides bundled inside the wheel.
    # Sync, unlike ``extension`` — nothing here awaits, and that verb is async
    # only to flush an async settings write. ``cli.docs`` pulls in
    # ``aelix_coding_agent.help``, which globs the bundled docs directory on
    # first use.
    if command == "docs":
        from aelix_coding_agent.cli.docs import run_docs_command

        return run_docs_command(argv)

    # #101 — ``aelix status`` reports what a launch in this directory WOULD be,
    # without becoming one. Async, like ``extension``: it awaits the real trust
    # resolver and the real extension loader rather than describing them.
    if command == "status":
        from aelix_coding_agent.cli.status import run_status_command

        return await run_status_command(argv)

    # #434 (ADR-0264 §4.6) — ``aelix update --models`` refreshes the model
    # catalogs and exits.
    if command == "update":
        from aelix_coding_agent.cli.update_command import run_update_command

        return await run_update_command(argv)

    # #952 (ADR-0329) — ``aelix sessions`` lists, archives, removes to the
    # trash, restores and prunes this directory's saved sessions.
    from aelix_coding_agent.cli.sessions_command import run_sessions_command

    return await run_sessions_command(argv)


@_guard_startup
async def _async_main(argv: list[str], startup: contextlib.AsyncExitStack) -> int:
    """Pi parity: ``main()`` body (``main.ts:423-716`` reduced for scope)."""

    # #719 (ADR-0296): a delegated agent whose parent handed it a launch ledger
    # arms it — and, on Linux, becomes a child subreaper — before it starts
    # anything. Every other process finds no ledger and is unchanged.
    from aelix_coding_agent.tools import launch_ledger

    launch_ledger.arm_from_environment()
    from aelix_coding_agent.cli.args import classify_root_command
    from aelix_coding_agent.util.offline import export_if_offline

    route = classify_root_command(argv)
    if route is not None and route.rejected_options:
        options = ", ".join(route.rejected_options)
        print(
            f"Error: only --offline may precede the {route.command} command "
            f"(unsupported: {options}). Use `aelix [--offline] {route.command} ...`; "
            f"for an agent prompt use `aelix -- {route.command} ...`.",
            file=sys.stderr,
        )
        return 2
    command_argv = argv[route.index :] if route is not None else []
    # Preserve #288's raw extension-tail detection, including after its --.
    export_if_offline(
        (route is not None and route.index > 0)
        or (bool(command_argv) and command_argv[0] == "extension" and "--offline" in command_argv)
    )

    # Issue #19 (ADR-0185) / #32-A (ADR-0186), #101, #434, #952 — a root command
    # (``aelix extension``, ``docs``, ``status``, ``update``, ``sessions``) runs
    # BEFORE parse_args: the hand-rolled flat flag parser would swallow the verb
    # and its arguments as chat-prompt positionals. Each is a do-a-thing-and-exit
    # action; ``_run_root_command`` says what each one is.
    if command_argv:
        return await _run_root_command(command_argv[0], command_argv[1:])

    parsed = parse_args(argv)

    # === Diagnostics flush ====================================================
    for diag in parsed.diagnostics:
        prefix = "Error: " if diag["type"] == "error" else "Warning: "
        print(f"{prefix}{diag['message']}", file=sys.stderr)
    if any(d["type"] == "error" for d in parsed.diagnostics):
        return 1

    export_if_offline(parsed.offline)  # --offline; the env names: see above

    # === Help / version / --update short-circuit ============================
    # #124 (ADR-0323): ``--update`` updates aelix and exits, as --help and
    # --version exit, and never with a mode, a prompt or a session. One branch
    # here for the three (``_help_version_or_update``, at the end of the file).
    early_exit = await _help_version_or_update(parsed, argv)
    if early_exit is not None:
        return early_exit

    # === --continue flag validation (Sprint 6h₈ §D) =========================
    # Sprint 6h₈ W5 MAJOR-2 fold-in: validate BEFORE the ``--list-models``
    # short-circuit so that incompatible combos (e.g. ``--list-models
    # --continue --no-session``) emit the spec-mandated stderr diagnostic
    # rather than silently succeeding on the list-models exit path.
    continue_error = _validate_continue_flag(parsed)
    if continue_error is not None:
        print(f"Error: {continue_error}", file=sys.stderr)
        return 1

    resume_error = _validate_resume_flag(parsed)
    if resume_error is not None:
        print(f"Error: {resume_error}", file=sys.stderr)
        return 1

    # === --list-models — Sprint 6h₇a (ADR-0090) wired =======================
    if parsed.list_models is not None:
        # Lazy imports — defer ``ModelRegistry`` + ``AuthStorage``
        # construction cost off the ``--version`` / ``--help`` fast paths
        # (~10ms saved on cold start). Hoisting these to module scope
        # would trigger auth file I/O on every invocation. (``Path`` is a
        # zero-cost stdlib import and lives at module scope.)
        from aelix_ai.oauth import AuthStorage
        from aelix_ai.settings import SettingsManager

        from ..model_registry import ModelRegistry
        from .list_models import list_models

        auth_storage = AuthStorage(Path(get_agent_dir()) / "auth.json")
        await auth_storage.load()
        model_registry = ModelRegistry.create(auth_storage)
        # ADR-0162: scope --list-models to the persisted enabled_models
        # allow-list for parity with the /model picker. MUST pass
        # ``agent_dir=get_agent_dir()`` (same as the main path at ~684) so both
        # read the same settings.json. An empty-match list degrades to all.
        #
        # #369 — built UNTRUSTED, then trusted only by a non-interactive
        # decision: ``--approve``/``--no-approve``, a saved ``trust.json`` entry
        # or the GLOBAL ``defaultProjectTrust`` (read from the untrusted
        # manager, so a project-scoped value cannot count), otherwise
        # untrusted. That is pi's print-mode trust for ``--list-models`` (no
        # prompt, ``main.ts:723``). No ``project_trust`` extension vote: nothing
        # is loaded on this path, so a vote extension cannot answer here (a
        # stated narrowing). Each step is pinned by
        # ``tests/cli/test_project_settings_trust_369.py``.
        list_settings = SettingsManager.create(
            cwd=str(Path.cwd()), agent_dir=Path(get_agent_dir()), project_trusted=False
        )
        list_trusted = await resolve_project_trusted(
            Path.cwd(),
            override=parsed.project_trust_override,
            has_ui=False,
            prompt=None,
            store=ProjectTrustStore(get_agent_dir()),
            default_project_trust=list_settings.get_default_project_trust(),
        )
        list_settings.set_project_trusted(list_trusted)
        # #369 round 2 — the run's headless notice, on stderr, when the
        # project's ``enabledModels`` (or any other gated resource) was
        # skipped: an unscoped list is otherwise indistinguishable from a
        # repo that scopes nothing. stdout carries only the table.
        if not list_trusted and has_trust_requiring_project_resources(Path.cwd()):
            _print_untrusted_project_notice()
        await list_models(model_registry, parsed.list_models, list_settings)
        return 0

    # === --export <src> [out] — early-exit action (Pi ``exportFromFile``) =====
    # Renders a saved JSONL session to standalone HTML and exits, before any
    # mode resolution / stdin processing (Pi runs export as a terminal action).
    if parsed.export is not None:
        fs = LocalFileSystem()
        repo = JsonlSessionRepo(
            fs=fs, sessions_root=parsed.session_dir or get_session_dir()
        )
        try:
            return await _run_export(parsed, repo, fs)
        except SessionError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    # === Prompt files → their string twins (ADR-0196) ========================
    # Deliberately placed HERE and not "right after arg validation": the nearest
    # validation boundary is ``_validate_resume_flag`` above, which precedes both
    # the ``--list-models`` short-circuit and the ``--export`` exit — so an
    # unreadable prompt file would hard-fail two do-a-thing-and-exit actions that
    # never consult a system prompt at all. Everything below this line does.
    prompt_file_error = _apply_prompt_files(parsed)
    if prompt_file_error is not None:
        print(f"Error: {prompt_file_error}", file=sys.stderr)
        return 1

    # ADR-0196 — the pristine baseline ``/agents use`` resets to. Taken here,
    # after the prompt files are normalized (so the baseline carries the user's
    # real CLI intent in its final string form) but BEFORE every mutator that
    # follows: the profile overlay, the settings default-model seed, and
    # ``build_initial_message``'s documented side effect on ``parsed.messages``.
    # ``use`` overlays a profile onto a deepcopy of THIS, never onto whatever the
    # previously-active profile left behind, so switching identities twice is not
    # cumulative (``apply_profile_to_args`` is accretive and latching by design).
    profile_baseline = copy.deepcopy(parsed)

    # === Mode resolution =====================================================
    stdin_is_tty = sys.stdin.isatty()
    app_mode = resolve_app_mode(parsed, stdin_is_tty)

    # Pi guard: ``--mode rpc`` is incompatible with ``@file`` positional.
    if app_mode == "rpc" and parsed.file_args:
        print(
            "Error: --mode rpc cannot be combined with @file arguments",
            file=sys.stderr,
        )
        return 1

    # Issue #28 — a no-id ``--resume`` is an interactive picker, which needs a
    # TTY. In print/json/rpc it is a clean argument error (never a traceback,
    # and NOT a silent most-recent open — that is ``--continue``). Checked here,
    # BEFORE any stdin is read, so it fails fast.
    if parsed.resume and parsed.resume_id is None and app_mode != "interactive":
        print(
            "Error: --resume without a session id needs an interactive "
            "terminal; pass --resume <id>, or use --continue.",
            file=sys.stderr,
        )
        return 1

    from aelix_coding_agent.cli.extension_restore import restore_at_start

    restore_at_start(app_mode, offline=parsed.offline, no_extensions=parsed.no_extensions)  # #926
    # === Interactive mode is dispatched post-construction (Sprint 6h₁₀a) ======
    # The Phase 5b NotImplementedError carry-forward (ADR-0088) is replaced by
    # run_tui; see the dispatch branch below. Interactive needs the harness +
    # runtime built first (parity with the rpc / print branches).

    # === Stdin + file processing (print / json only) =========================
    # Interactive starts at an empty prompt (no piped stdin in a TTY; @file /
    # -m initial messages are a Sprint 6h₁₀b carry-forward). rpc feeds input
    # over the JSONL transport, so neither path reads stdin here.
    stdin_content: str | None = None
    file_text = ""
    file_images: list[object] | None = None

    if app_mode in ("print", "json"):
        # Wait the full deadline for stdin only when it is the ONLY prompt
        # source. `aelix -p "hi"` that merely INHERITS an idle pipe (spawned
        # with stdin=PIPE, or under a CI harness) used to pay the whole 30s
        # before discovering the pipe had nothing to say — measured 35s vs
        # 1.2s with `</dev/null`. It is not dropped, only time-boxed: a real
        # producer still lands inside the grace window, so `cat notes.txt |
        # aelix -p "summarise"` keeps concatenating both (pi parity), and an
        # expiry always prints a note rather than losing input in silence.
        stdin_content = await _read_piped_stdin(
            required=not parsed.messages and not parsed.file_args,
            # #123 — a delegated child's stdin is its command inbox, not a prompt.
            inbox=parsed.command_inbox is not None,
        )
        if parsed.file_args:
            processed = await process_file_arguments(parsed.file_args)
            file_text = processed.text
            file_images = processed.images or None

    # === Initial message build (SIDE EFFECT on parsed.messages) ==============
    initial = build_initial_message(
        parsed,
        file_text=file_text,
        file_images=file_images,
        stdin_content=stdin_content,
    )

    # === Harness + runtime construction ======================================
    fs = LocalFileSystem()
    # Pi parity (``--session-dir``): flag > ``AELIX_CODING_AGENT_SESSION_DIR``
    # env (Pi ``PI_SESSION_DIR``) > the JsonlSessionRepo default
    # (``~/.aelix/sessions``). ``get_session_dir`` returns the tilde-expanded
    # env value or :data:`None`; ``None`` lets the repo apply its own default.
    sessions_root = parsed.session_dir or get_session_dir()
    repo = JsonlSessionRepo(fs=fs, sessions_root=sessions_root)

    cwd = str(Path.cwd())

    # === Provider auth wiring (P0 #7 / ITEM 6, Pi main.ts:574-582) ===========
    # Build the AuthStorage + ModelRegistry ONCE (reuses the --list-models
    # pattern @402-404) so the provider-auth cascade reaches the harness. The
    # registry is threaded into every harness rebuild via the factory below.
    #
    # ``--api-key`` (Pi ``main.ts:574-582``): requires a model with a
    # resolvable provider; the key becomes a runtime override (cascade layer 1,
    # wins over stored/OAuth/env). On the env-only path (no ``--api-key``) the
    # harness callback stays ``None`` so the adapter's direct ``get_env_api_key``
    # resolution is preserved — no regression (design (i)).
    from aelix_ai.oauth import AuthStorage

    from ..model_registry import ModelRegistry

    auth_storage = AuthStorage(Path(get_agent_dir()) / "auth.json")
    await auth_storage.load()
    model_registry = ModelRegistry.create(auth_storage)

    # === SettingsManager (WP-2, ADR-0160) — constructed ONCE, threaded to the TUI
    # as a PURE CONSUMER (construct via the factory + call the existing
    # get_*/set_*/flush API; no edit to the pi-parity-pinned aelix_ai settings).
    # MUST pass ``agent_dir=get_agent_dir()`` explicitly: the create() default is
    # XDG ~/.config/aelix, which would split settings.json from the agent's
    # auth.json/mcp.json (open-risk: path divergence). ``create`` is synchronous +
    # side-effect-free on read (load errors are captured into drain_errors, never
    # raised). Surface any load errors as a startup warning (MCP/extension parity).
    from aelix_ai.settings import SettingsManager

    # #369 (pi ``89a92207f``; @ ``b223082bb`` ``main.ts:736-748``): built UNTRUSTED. The project
    # ``.aelix/settings.json`` is neither opened nor written until the trust
    # decision below calls ``set_project_trusted`` — before any project-scoped
    # reader. Between here and there the only read is the global-only
    # ``get_default_project_trust``. A reader inserted in between sees the
    # empty project scope, which fails safe.
    settings_manager = SettingsManager.create(
        cwd=str(Path.cwd()), agent_dir=Path(get_agent_dir()), project_trusted=False
    )
    for setting_err in settings_manager.drain_errors():
        print(
            f"Warning: settings ({setting_err.scope}): {setting_err.error}",
            file=sys.stderr,
        )
    # #778 — background jobs' GLOBAL off switch, read once, before any extension can read the gate.
    _latch_jobs_switch(settings_manager)

    # (ADR-0196) The WP-2 default-model seed USED to sit here; it runs AFTER the
    # agent-profile overlay below, because a profile's ``model:`` must occupy
    # ``parsed.model`` first. Nothing between reads ``parsed.model``/``provider``.

    # === Permission posture (WP-0, ADR-0157) — built ONCE, held by reference ===
    # The shift+tab-cycled posture + the PermissionExtension are constructed here
    # and threaded into EVERY harness rebuild via the factory closure (mirror of
    # ``model_registry`` / ``mcp_tools``). This is a security requirement: a
    # fresh per-rebuild PermissionExtension would silently reset the posture to
    # DEFAULT and lose the session-approve set across ``/resume`` / ``/new`` /
    # ``/fork``. The same ``posture`` object is also passed to ``run_tui`` so a
    # shift+tab cycle and the gate read/write the SAME holder.
    permission_posture = PermissionPosture()
    permission_ext = PermissionExtension(
        posture=permission_posture,
        settings=settings_manager,
        plan_exit=plan_exit_for(app_mode, inbox=parsed.command_inbox is not None),  # #826
    )

    # ADR-0197 §(e) — CHILD-ONLY headless floor. A delegated child has no TUI, so
    # ``builtin/permission.py``'s ``not ctx.has_ui`` branch auto-ALLOWS every
    # mutating tool. Flipping it to block-with-reason ONLY when this process is
    # itself a subagent leaves every existing ``-p`` / ``--mode json`` /
    # ``--mode rpc`` user untouched.
    #
    # NOTE (finding B4): this floor is NOT sufficient on its own — the
    # AUTO_ACCEPT in-cwd write branch ``return None``s ABOVE it. The real
    # guarantee is the spawner-side posture CLAMP (``aelix_agents/posture.py``),
    # optionally raised by ONE explicit human answer at §(i)'s consent dialog.
    # Do not mistake this belt for the braces.
    if subagent_depth() > 0:
        permission_ext.headless_default = "block"
    # ``--permission-mode`` seeds the SAME held posture shift+tab cycles, so the
    # spawner's clamp output is what the child actually launches under. Applied
    # here, before any harness is built, because the posture object is threaded
    # by reference into every rebuild (ADR-0157). An invalid value never reaches
    # this line: ``args.py`` leaves the field ``None`` and files a diagnostic
    # instead, so a typo'd flag degrades to the default posture rather than to a
    # ``ValueError`` at startup.
    if parsed.permission_mode is not None:
        permission_posture.set(PermissionMode(parsed.permission_mode))

    # ALWAYS wire the auth callback so credentials stored in auth.json (via
    # ``/login``) AND models.json provider ``apiKey`` entries resolve at runtime —
    # NOT only when ``--api-key`` is passed. (Previously this was gated behind
    # ``--api-key``, so a ``/login``-stored key or a custom models.json provider
    # was never consulted by the harness — it fell through to env vars only, which
    # is why a custom provider like ``openwebui`` failed with "No API key for
    # provider". WP-8 follow-up.) ``_make_auth_callback`` returns "no opinion"
    # (``None``) when the registry has no key and no headers (never for a stored
    # entry that gives no key, which raises - #363), so the adapter's env fallback runs.
    get_api_key_and_headers: Callable[..., Any] | None = _make_auth_callback(
        model_registry
    )
    # (ADR-0196) The ``--api-key`` runtime-override block USED to sit here, right
    # after the callback above. It now runs AFTER the profile overlay + the
    # relocated seed, because it RESOLVES the model to decide which provider the
    # key is pinned to: run at this point, ``--agent scout --api-key K`` would
    # resolve against a ``parsed.model`` the profile had not filled in yet and
    # either refuse the key outright or pin it to the WRONG provider (a live,
    # process-wide override on a vendor this run never talks to). Only the
    # ``_make_auth_callback`` wiring stays here — it takes no model.

    if parsed.models:
        print(
            "Warning: --models (scoped models) is not yet implemented; the patterns were ignored.",
            file=sys.stderr,
        )

    # Sprint 6h₈ §D: ``--continue`` / ``-c`` auto-resume short-circuit.
    # When set, attempt to open the most-recent session in cwd; if none
    # exist, fall back to ``_build_session`` silently (Pi parity per
    # ``main.ts:280-281`` ``SessionManager.continueRecent`` semantics).
    # ``--session`` / ``--fork`` resolution failures surface as a startup
    # diagnostic rather than a traceback.
    try:
        if parsed.resume:
            # Issue #28 — startup ``--resume`` (id-open, or interactive picker
            # for the no-id case). The no-id-in-non-interactive guard already
            # ran above, before any stdin was read.
            session = await _resume_session_startup(parsed, repo, fs, cwd)
        elif parsed.continue_session:
            most_recent = await repo.find_most_recent(cwd)
            if most_recent is not None:
                session = await repo.open(most_recent)
            else:
                session = await _build_session(parsed, repo, fs, cwd)
        else:
            session = await _build_session(parsed, repo, fs, cwd)
    except SessionError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    # === Session ownership (#137, ADR-0244) ==================================
    # Placed here because this is the first line at which the session is
    # resolved and nothing has yet been written to it, and because it runs
    # BEFORE the trust gate: a terminal that is going to be told the file is
    # taken should not first be asked to trust a directory.
    #
    # Every path above is funnelled through one resolution on purpose. A fresh
    # session and a ``--fork`` both produce a brand-new file, so their
    # acquisition always succeeds and no user sees anything; ``--continue``,
    # ``--resume`` and ``--session`` open an existing one and are the three
    # that can contend. One rule, one widget, one test matrix — a special case
    # per flag would be a second code path with its own bugs, for a difference
    # the user cannot see.
    writer_kind = _launch_writer_kind(app_mode, parsed)
    ownership = await _resolve_session_ownership(
        session,
        repo,
        cwd,
        app_mode=app_mode,
        named_exactly=parsed.session is not None,
        writer_kind=writer_kind,
        rpc_nonce=parsed.rpc_session_lock_nonce,
        # The same three flags this comment block names as "the three that
        # can contend" — and for the same reason they are also the three that
        # read the file before they own it.
        opened_existing=bool(
            parsed.resume or parsed.continue_session or parsed.session
        ),
    )
    if ownership is None:
        return 1
    session, session_lock, session_read_only = ownership
    startup.callback(_release_startup_lock, session_lock)

    # #368 — ``--provider`` requires ``--model`` (pi ``main.ts:469-474`` @
    # b223082bb, 0c453048b): an argv usage error, in EVERY mode — print, json,
    # interactive and RPC exit 1. Not ADR-0250 §2.4's interactive hold: that is
    # for a route ``/model`` can cure; this is how the command was typed
    # (ADR-0250 §7 item 14). :func:`_provider_requires_model` reads argv (and,
    # for ``--provider``'s case rule, the provider names ``models.json``
    # defines) — no settings, no credential, no extension — so with no agent
    # profile it runs HERE, before the trust gate: no trust question is asked
    # (a ``.aelix/settings.json`` alone asks since #369; the project settings
    # are not read here either: ``settings_manager`` is still untrusted) and the
    # throwaway vote load below (which runs the user, global and ``-e``
    # extensions' ``setup()``) never happens, and nothing after it — route,
    # MCP, the session's extensions, ``session_start`` — runs either (#368
    # verify round 1, B2). A profile's ``provider:``/``model:`` are known only
    # after the overlay, which needs the trust answer; that launch is checked
    # right after the overlay instead (below).
    if parsed.agent is None and parsed.agent_file is None:
        usage_error = _provider_requires_model(parsed, model_registry)
        if usage_error is not None:
            print(usage_error, file=sys.stderr)
            return 1

    # === Project Trust gate (Sprint P0 #10) — resolve ONCE, BEFORE any =======
    # project-local code executes (MCP subprocess spawn + extension
    # exec_module). The interactive prompt is the A1 one-shot selector; print/
    # json/rpc cannot prompt → deny-by-default. The resolved bool gates BOTH
    # the project-local MCP contribs (below) AND the auto-discovered
    # ``cwd/.aelix/extensions`` tier (threaded into ``_build_harness_options``).
    #
    # Issue #5 — load the USER/GLOBAL-only extension surface as the project_trust
    # VOTE surface BEFORE resolving trust (so the ``project_trust`` event can fire).
    # SECURITY: ``no_project_local=True`` so an untrusted ``cwd/.aelix/extensions``
    # is NEVER exec_module'd before the gate; NO ``prepend`` built-ins (Guardrail /
    # permission_ext have no project_trust handler and the held-ref permission_ext
    # must be instantiated exactly once, by the factory). This is a THROWAWAY load
    # (de-dup OPTION B, ADR-pending): its fresh runtime is bound to nothing, so a
    # vote extension's ``register_provider`` only QUEUES onto a discarded runtime
    # and is never applied — the factory re-discovers + binds the real set later.
    # Cost: user/global ``setup()`` side-effects run twice (documented; OPTION A
    # reuse is a deferred efficiency refinement that would collide with the factory).
    # #25 (verify V5) — the extensions a delegating parent's settings kept off
    # (``$AELIX_EXTENSIONS_PARENT_OFF``): off here too, in the vote load and in
    # every build, whatever this process's files say. Suppress only. Read once
    # and removed, so the bash tool and ``api.exec`` do not hand it on; this
    # process's own children get what it keeps off (``set_launch_extension_off``).
    extension_off_inherited = inherited_extension_off()
    os.environ.pop(EXTENSIONS_PARENT_OFF_ENV, None)
    trust_vote_extensions: list[Any] = []
    # Only pay for the (expensive) vote-load when the orchestrator will actually
    # consult it — the ``project_trust`` event (step 3) is UNREACHABLE when an
    # override is set (``--approve``/``--no-approve`` short-circuits at step 1) or
    # the cwd has no trust-requiring resources (step 2 returns trusted). Gating on
    # the SAME predicate the orchestrator uses is behavior-identical and keeps the
    # full user/global extension load (+ its ``setup()``) off the common startup
    # path (most directories have no ``.aelix/extensions``/``.aelix/mcp.json``).
    if parsed.project_trust_override is None and has_trust_requiring_project_resources(
        Path(cwd)
    ):
        try:
            _vote_loaded = await discover_and_load_extensions(
                [str(p) for p in parsed.extensions],
                cwd=Path(cwd),
                agent_dir=Path(get_agent_dir()),
                no_discovery=parsed.no_extensions,
                no_project_local=True,  # SECURITY: never the project-local tier
                # Issue #91 provenance gate — honour the same override here.
                trusted_ep_dists=frozenset(parsed.trust_extension_paths),
                # #25 (ADR-0284, phase G) — the GLOBAL file's ``extensions``
                # list only: the manager is untrusted here, so the project's
                # file is not read and cannot keep an extension from voting.
                # One the global file turns off is never imported and never
                # votes; ``-e`` is never filtered.
                entry_filter=extension_filter(
                    _extension_lists(settings_manager, cwd, False),
                    phase="G",
                    inherited=extension_off_inherited,
                ),
            )
            trust_vote_extensions = list(_vote_loaded.extensions)
            for _err in _vote_loaded.errors:
                # #638 verify R3: a refused module-shaped ``-e`` (the one error
                # ``verify_applies`` is false for) is decided by the trust this
                # load runs before. Printed here it read as final above a prompt
                # whose "Trust" then loads the entry; the load after the
                # decision reports it, or loads it.
                if not _err.verify_applies:
                    continue
                print(f"Warning: project_trust vote-load: {_err}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 — vote-load failure must not block startup
            print(f"Warning: project_trust vote-load failed: {exc}", file=sys.stderr)

    # Pi parity: ``main.ts:708-711`` ``autoTrustOnReloadCwd``. Computed BEFORE
    # the resolve, because the condition is about what the directory looked like
    # at startup — once a reload has loaded new resources the predicate answers
    # differently and the flag would never be set.
    #
    # Set only when BOTH hold: the user passed no explicit ``--approve`` /
    # ``--no-approve`` (an explicit answer is not implicit), and the directory
    # had nothing to gate (so ``resolve_project_trusted`` will short-circuit to
    # ``True`` at step 2 without asking anything). That pair is exactly "this
    # session is about to be trusted without the user ever being asked".
    #
    # Consumed by ``maybe_save_implicit_project_trust_after_reload`` on the
    # /reload path — see that function for what it does and, more importantly,
    # what it deliberately does NOT do (#112).
    auto_trust_on_reload_cwd = (
        Path(cwd)
        if parsed.project_trust_override is None
        and not has_trust_requiring_project_resources(Path(cwd))
        else None
    )

    default_project_trust = settings_manager.get_default_project_trust()
    project_trusted = await _resolve_project_trust(
        parsed,
        cwd,
        app_mode,
        extensions=trust_vote_extensions,
        default_project_trust=default_project_trust,
    )
    project_explicitly_trusted = _project_explicitly_trusted(
        parsed, cwd, project_trusted, default_project_trust
    )
    # #369 — project settings follow project trust (pi @ ``b223082bb``
    # ``resource-loader.ts:520`` ``setProjectTrusted(projectTrusted)``). FIRST thing after the
    # decision: the default-pair seed, the ``default_provider`` every rebuild
    # gets, the harness options, ``harness.reload``, ``run_tui`` and RPC all
    # read this manager below. An untrusted directory's file stays unread; a
    # trusted one's load error is reported now, as at construction.
    settings_manager.set_project_trusted(project_trusted)
    for setting_err in settings_manager.drain_errors():
        print(
            f"Warning: settings ({setting_err.scope}): {setting_err.error}",
            file=sys.stderr,
        )

    # #722 (ADR-0293) — the process's one job service and its bridge extension,
    # built only while background jobs are active (``jobs/activation.py``: on
    # since #611 S3e, #779; off, settings unread) and, #778, the GLOBAL settings do not say
    # ``backgroundJobs.enabled: false``, as latched once above.
    jobs_service: Any = None
    jobs_ext: Any = None
    from aelix_coding_agent.jobs import activation as jobs_activation

    if jobs_activation.is_active():
        from aelix_coding_agent.jobs.extension import JobsExtension
        from aelix_coding_agent.jobs.service import JobService

        jobs_service = JobService(
            settings=settings_manager.get_background_jobs_settings,
            warn=lambda text: print(f"Warning: {text}", file=sys.stderr),
        )
        jobs_activation.install_service(_with_bash_kind(jobs_service))
        # #612 (owner Q4, 2026-11-18): every host that builds the service, RPC (and
        # ACP over it) included; the WebSocket host builds none.
        jobs_ext = JobsExtension(jobs_service, tools=app_mode in ("interactive", "print", "json", "rpc"))

    # #795 (ADR-0304 D3) — the APPLIED ``agents`` lists, read at launch, by a
    # ``/reload`` build and by the /agents panel's apply; and #796 (D4) — the
    # session identity, the launch's until ``agent_service`` exists, then its.
    # Both reach ``AgentsExtension`` as live getters in EVERY mode.
    agent_lists_holder: dict[str, SettingsLists] = {
        "result": _agent_lists(settings_manager, cwd, project_trusted)
    }
    identity_box: dict[str, Any] = {"launch": None, "service": None}

    # === Agent delegation (ADR-0197 §(a)/§(b), P2) ============================
    # The bundled ``aelix-agents`` extension. Constructed ONCE and threaded by
    # held reference into every harness rebuild (the mirror of ``permission_ext``)
    # so the child registry, the session consent memo and ``stop_all`` survive
    # /new, /fork, /resume — a delegation left running across a session swap that
    # nothing could stop would be a leak, not a feature.
    #
    # The import is FUNCTION-LOCAL and this is the ONLY site in product-core that
    # names ``aelix_agents`` (the import-direction rule of §(a), pinned by
    # ``tests/cli/test_p2_import_direction.py``): band 2 declares the contract,
    # band 3 owns every line of spawn behaviour, and the dependency may only
    # point that way. It is also guarded so a broken or absent extension package
    # degrades to "no delegation" rather than bricking startup for the user.
    #
    # Placed AFTER the trust gate rather than beside ``permission_ext``: three of
    # the four constructor arguments are not knowable earlier. Nothing between
    # the two points touches ``agents_ext``, and ``_harness_factory`` (defined
    # below) reads this closure variable at CALL time.
    agents_ext: Any = None
    agents_load_errors: list[Any] = []  # #797: listed beside the refused packs, not only on stderr
    session_host: dict[str, Any] = {}  # #199 — the runtime host, once built (below)
    if _agents_delegation_enabled(parsed, settings_manager) and subagent_depth() < MAX_SUBAGENT_DEPTH:
        try:  # depth first (#797, Codex L8): an import the depth gate forbids is no failed pack
            from aelix_agents import AgentsExtension
        except Exception as exc:  # noqa: BLE001 — never fatal
            print(f"Warning: aelix-agents unavailable: {exc}", file=sys.stderr)
            agents_load_errors.append(_bundled_load_error("aelix-agents", exc))
        else:
            agents_ext = AgentsExtension(
                # SECURITY: the SAME ``PermissionPosture`` object the gate reads,
                # not a copy. shift+tab mutates that one holder, and the child
                # posture CLAMP (§(e)) has to see the change — a copy would clamp
                # against a stale parent posture forever. Omitting it is safe but
                # inert: the clamp would read DEFAULT, whose child mode is
                # ``plan``, so every delegation would be silently read-only.
                posture=permission_posture,
                # #947 (ADR-0325) — the store the delegation limits are read
                # from once and saved to by their ``/settings`` rows. The
                # numbers, their ranges and their defaults are the extension's
                # (``aelix_agents/limits.py``); this hands it the file.
                settings=settings_manager,
                # #612 (ADR-0308) — beside the posture, the approval back-channel:
                # whether someone here answers a child (the TUI's dialog, or an
                # RPC host that turned child approvals on), and the arbiter. One
                # ``PermissionExtension`` serves every rebuild, so a binding
                # survives ``/reload``.
                asks_parent=lambda: permission_ext.child_approver is not None,
                decide_for_child=permission_ext.decide_for_child,
                # The remaining three are PRE-HOOK fallbacks only: an
                # ``ExtensionContext`` reaches the extension via HOOKS, and
                # ``/agents run`` can be the very first thing a user types. A live
                # context always wins, so these can only ever answer the window
                # before the first hook has fired.
                agent_dir=get_agent_dir(),
                cwd=cwd,
                project_trusted=project_trusted,
                # #121 / ADR-0217: a parent launched with ``--no-context-files``
                # must not spawn children that re-discover AGENTS.md for
                # themselves. A flag the user typed that the delegation silently
                # drops is the hole this closes.
                #
                # A LAMBDA, NOT ``parsed.no_context_files``. ``/agents use``
                # rewrites this same ``Args`` OBJECT in place
                # (``agents/service.py`` ``__dict__.update`` → the profile
                # overlay latches ``no_context_files=True``), so a bool captured
                # here is stale in BOTH directions — it would miss a profile that
                # turns the flag on, and keep it on after the profile is reset.
                # Measured on one object: same ``id()``, False→True on the
                # overlay and True→False on the next reset.
                no_context_files=lambda: parsed.no_context_files,
                session=lambda: _live_session_of(session_host),  # #199: live host session
                wait_steering=lambda: _live_harness_of(session_host),
                # #304 — the parent's effective model. #199 gave ``session`` this
                # treatment and left ``model`` on the hook-context path, where
                # it was wrong in three measured states: no context at all
                # (``/agents run`` first in a fresh TUI), a stale one (right
                # after ``/new``), and a LIVE one whose ``model`` is the
                # snapshot from the last hook (``/model <id>`` then
                # ``/agents run`` — neither fires a hook). The child then ran on
                # its OWN cascade, which for the reporter was a global default
                # that refuses the request outright.
                model=lambda: _live_model_of(session_host),
                # #354 — and the parent's EFFECTIVE thinking level, the same
                # way. #304 forwarded the model and left the level behind, so
                # a child of a profile with no ``thinking:`` started at ``off``
                # and, on a reasoning-mandatory model, died on its first
                # request (``400 Reasoning is mandatory``).
                thinking=lambda: _live_thinking_of(session_host),
                # #510 — the parent's ``--exclude-tools`` (owner decision 6) and
                # what its ``defaultTools`` keeps off (owner decision B), read
                # LIVE off the harness's policy: ``/tool`` and RPC move it.
                exclude_tools=lambda: _live_child_exclusions(session_host, parsed),
                # #611 S1c, #612 (owner Q4, 2026-11-18) — every host carries the
                # background actions while background jobs are on, RPC (and ACP
                # over it) included. Read only while they are on.
                background_host=lambda: True,
                # #775 (ADR-0298) — Ctrl+B is the TUI's: only there is a running
                # ``run``/``resume`` awaited through the delegate that can move it.
                detach_host=lambda: app_mode == "interactive",
                # #795, #796 (ADR-0304 D5) — the applied ``agents`` lists and the
                # live identity, so the roster and the model's door are filtered
                # in -p, json, RPC and the TUI alike.
                agent_lists=lambda: agent_lists_holder["result"],
                active_profile=lambda: _identity_of(identity_box),
            )

    # === Agent profile identity (ADR-0196) ===================================
    # Placed AFTER the trust gate — project profiles are inert until the
    # directory is trusted, and the trust predicate now knows about
    # ``.aelix/agents`` — and BEFORE ``scan_extension_manifests`` /
    # ``_resolve_skill_dirs`` / the harness factory, so the overlay is visible to
    # all three. Everything the profile can set (model, provider, tools, skills,
    # extensions, context files, thinking, system prompt) lands on ``parsed``,
    # which is the ONE object the factory closes over.
    #
    # Known ordering caveat, deliberate: the throwaway project-trust VOTE
    # extension load above runs before this, so a profile's ``--no-extensions``
    # cannot suppress it. That load is bounded (user/global tiers only, never
    # project-local), its runtime is bound to nothing, and it only happens at all
    # when trust is still unresolved.
    active_profile: AgentProfile | None = None
    if parsed.agent is not None and parsed.agent_file is not None:
        print(
            "Error: --agent and --agent-file are mutually exclusive",
            file=sys.stderr,
        )
        return 1
    profile_ref = parsed.agent_file if parsed.agent_file is not None else parsed.agent
    if profile_ref is not None:
        try:
            active_profile = resolve_profile(
                profile_ref,
                cwd=cwd,
                project_trusted=project_trusted,
                is_file=parsed.agent_file is not None,
            )
        except ProfileError as exc:
            # Fatal, never a warning: running under an identity OTHER than the
            # one the user named is a safety problem, not a degraded mode.
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        # pi ``confirmProjectAgents``. Directory trust is a yes-once decision
        # that ancestors inherit; it is not consent to a project-local identity
        # file, which additionally WINS a name collision against the user's own
        # profile of the same name. ``--approve`` is the pre-existing "trust
        # project-local files for this run" escape hatch — no new flag.
        if active_profile.scope == "project" and parsed.project_trust_override is not True:
            if app_mode != "interactive":
                print(
                    f"Error: project-scoped agent profile {active_profile.name!r} "
                    f"({active_profile.file_path}) requires confirmation; re-run "
                    "interactively, pass --approve, or move the profile to "
                    f"{Path(get_agent_dir()) / 'agents'}.",
                    file=sys.stderr,
                )
                return 1
            if not await _confirm_project_agent(active_profile):
                print("Error: project agent profile declined.", file=sys.stderr)
                return 1
        try:
            application = apply_profile_to_args(
                parsed, active_profile, provided=parsed.provided
            )
        except ProfileError as exc:
            # Raised only when the profile would silently WIDEN a kill switch the
            # user set explicitly (``--no-extensions`` vs ``extensions:``).
            # ``parsed`` is untouched on this path.
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        # Audit line on stderr (never stdout — ``--mode json`` / ``--print``
        # stdout is a machine-readable channel). Which identity a run assumed is
        # exactly the thing a transcript must be able to answer later.
        print(
            f"Agent profile: {active_profile.name} "
            f"({active_profile.scope}: {active_profile.file_path})",
            file=sys.stderr,
        )
        for notice in application.notices:
            # ``recompute-default-provider`` is consumed structurally by the
            # relocated seed block below (its ``elif`` hands the persisted
            # provider to ``resolve_model``'s lowest-precedence slot), so it is
            # machinery rather than something to tell the user about.
            if notice != "recompute-default-provider":
                print(f"Notice: agent profile: {notice}", file=sys.stderr)
        if application.skipped:
            # ADR-0196 (review fix) — ``skipped`` used to be computed and never
            # read anywhere in production, so a HALF-applied identity printed the
            # banner above and nothing else. A partially-applied identity is the
            # same class of problem as the wrong identity, which is why ``--agent``
            # is fatal-on-error; reporting it as a clean success is not an option.
            # It is a NOTICE rather than a refusal because the precedence itself is
            # correct and intended — the user's own flag won.
            print(
                f"Notice: agent profile: CLI flags override {', '.join(application.skipped)}",
                file=sys.stderr,
            )
    # #796 (ADR-0304 D4) — the identity whose ``agents:`` the model's door reads
    # until ``agent_service`` exists (then the service's ``active``).
    identity_box["launch"] = active_profile

    # #368 — with an agent profile, the "--provider requires --model" check
    # runs HERE, right after the overlay: the profile's ``provider:``/``model:``
    # count (the overlay feeds ``parsed``), so a provider-only profile gets the
    # same line in-process as its delegated child does through argv
    # (``agents/resolver.py::child_model_flags`` emits ``--provider`` alone).
    # Without a profile it already ran, before the trust gate (above). Placed
    # before the settings seed below, so a settings ``defaultModel`` is not a
    # ``--model`` and a settings ``defaultProvider`` alone is not a
    # ``--provider`` (pi ``main.ts:497-500`` reads settings after its check).
    #
    # The documented cost of a profile (ADR-0250 §7 item 14): in a directory
    # with trust-requiring ``.aelix/`` resources and no ``--approve`` /
    # ``--no-approve``, the trust gate above has already run — the throwaway
    # vote load ran the user, global and ``-e`` extensions' ``setup()``, and an
    # interactive launch was asked the trust question — because the profile is
    # resolved under that trust. Nothing past the vote load has run: no route,
    # no MCP, no session extension load, no ``session_start``.
    if active_profile is not None:
        usage_error = _provider_requires_model(parsed, model_registry)
        if usage_error is not None:
            print(usage_error, file=sys.stderr)
            return 1

    # WP-2 (ADR-0160) — seed the startup model from the PERSISTED default when the
    # user passed NO ``--model``/``--provider`` flag. This is what makes the
    # /settings → "Default model" choice actually apply on the next launch (not
    # only the session that set it). The explicit flags always win (pi parity:
    # CLI > settings); we only fill the gap. Mutating ``parsed`` here means EVERY
    # downstream ``resolve_model(parsed.model, parsed.provider)`` (the harness
    # build + the --api-key guard + the print/json no-model guard) inherits the
    # default uniformly — no per-call seeding to drift. Guarded so a malformed
    # settings file never blocks launch.
    #
    # ``defaultModel`` + ``defaultProvider`` are ONE PAIR, written together by
    # /model and /settings (pi parity: setModel → setDefaultModelAndProvider) to
    # name a single chosen model. They are therefore seeded as a UNIT, under the
    # both-flags-absent condition: the pair describes a model the user really
    # picked, so its provider half rightly behaves like an explicit choice (step E
    # of ADR-0250's order: no swap, no guard 2 can move it).
    #
    # #98 is what happens when that pair is SPLIT — ``--model <id>`` supplied with
    # no ``--provider``. The condition above then suppresses the provider half
    # entirely, leaving an empty provider that resolves to api="unknown" and
    # raises at the first turn. But the persisted provider ALSO cannot simply be
    # written into ``parsed.provider``: it is now a leftover from a DIFFERENT
    # model than the one being requested, and ``resolve_model`` reads
    # ``provider_flag`` as "the user explicitly named this provider" — gating the
    # ``<provider>/<model>`` shorthand and the whole pi order (ADR-0250) on its
    # absence. Impersonating the flag hijacks both and silently reroutes the turn
    # to the persisted vendor. So the split case hands the value to
    # ``resolve_model`` as its own lowest-precedence argument instead (a bare-id
    # tie-break, and the home of a bare id nothing else claims).
    #
    # The MIRROR split (``--provider`` with no ``--model``) deliberately does NOT
    # inherit ``defaultModel``: seeding ``parsed.model`` unconditionally would
    # override ``OPENROUTER_DEFAULT_MODEL`` for anyone running
    # ``--provider openrouter``, sending the persisted id of some other vendor's
    # model to OpenRouter — and pi does not fill it either. The #368 check
    # above refuses it ("--provider requires --model", pi ``main.ts:469-474``)
    # except where ``--provider`` names OpenRouter with a shell
    # ``OPENROUTER_DEFAULT_MODEL`` set: that one reaches here unfilled and
    # ``resolve_route`` step 0 decides it (an OpenRouter key from any source
    # runs the variable's model; with none it is step 0's no-model route).
    #
    # ADR-0196 RELOCATION: this block used to run immediately after the
    # SettingsManager was constructed, i.e. UPSTREAM of the profile overlay —
    # which made a profile's ``model:`` inert for anyone who had ever run /model,
    # because ``parsed.model`` was already occupied by the persisted default and
    # the overlay's explicit-CLI precedence had no way to tell the two apart.
    # Moving it here is what makes profile > settings true. The two
    # ``parsed.provided`` membership tests are the belt to that braces: they say
    # "the USER typed it", where the ``is None`` tests only say "something has
    # already filled it in". Note the split-pair case now arrives here by a
    # second route — a profile that names a model but no provider, which
    # ``apply_profile_to_args`` deliberately clears ``parsed.provider`` for — and
    # falls into the same ``elif``, which is exactly the #98 discipline the
    # paragraph above describes.
    default_provider: str | None = None
    with contextlib.suppress(Exception):
        default_model = settings_manager.get_default_model()
        persisted_provider = settings_manager.get_default_provider()
        user_named_a_model = "model" in parsed.provided or "provider" in parsed.provided
        if not user_named_a_model:
            # ADR-0196 (review fix) — BACK-FILL THE ``/agents use`` BASELINE.
            # ``profile_baseline`` was snapshotted far above (before the profile
            # overlay, deliberately: a second ``use`` must overlay the ORIGINAL
            # CLI intent), which is upstream of this relocated seed — so without
            # these two lines the baseline says "no model at all". ``use`` resets
            # ``parsed`` from it, its step-4 model block is gated on
            # ``parsed.model is not None or parsed.provider is not None`` and
            # therefore never fires, and the next /new, /fork or /resume rebuilds
            # ``resolve_model(None, None, …)`` → ``api="unknown"``: the exact #98
            # unrunnable state, reached from a plain ``/agents use <name>`` by
            # anyone who has ever run /model. Proven by driving ``_async_main``.
            #
            # When the user typed NEITHER flag, the persisted default IS the
            # ambient no-profile identity, so it belongs in the baseline. The
            # values are NOT added to ``parsed.provided``: a persisted default is
            # not an explicit flag and must still LOSE to a profile's ``model:``.
            # The CLI-explicit case is excluded by the guard (the baseline already
            # carries the flag), and the split-pair case needs nothing — the
            # persisted provider reaches every rebuild through the factory's
            # ``default_provider`` closure kwarg instead.
            if default_model:
                profile_baseline.model = default_model
            if persisted_provider:
                profile_baseline.provider = persisted_provider
            # #434 (ADR-0264 §4.4) — the baseline's pair is the settings default:
            # recorded, active only when ``parsed`` takes it below (an ``--agent``
            # profile that names the route keeps its own).
            record_settings_seed(default_model or None, persisted_provider or None, active=False)
        if not user_named_a_model and parsed.model is None and parsed.provider is None:
            if default_model:
                parsed.model = default_model
            if persisted_provider:
                parsed.provider = persisted_provider
            # #434 (ADR-0264 §4.4) — these strings are the settings default, not
            # the user's: ``resolve_route`` skips a removed id they name.
            record_settings_seed(parsed.model, parsed.provider, active=True)
        elif parsed.provider is None and persisted_provider:
            default_provider = persisted_provider

    api_key_fallback_provider = ""
    if parsed.api_key is not None:
        # Pi parity (main.ts:574-582): ``--api-key`` is meaningless without a
        # model whose provider we can attach the runtime key to. It adds a
        # RUNTIME OVERRIDE layer (highest cascade precedence) on top of the
        # always-wired callback above.
        early = resolve_route(
            parsed.model, parsed.provider, model_registry, default_provider, typed_key=True
        )
        # Refused here only when there is NO model string at all (no ``--model``,
        # no seeded settings model, no usable ``OPENROUTER_DEFAULT_MODEL``) —
        # pi's rule. This resolve runs before any extension has loaded, so a
        # string it cannot place may still be an extension's: with ADR-0250 a
        # bare ``-e extprov.py --model m1 --api-key K`` is extprov's (pi step 2),
        # which this early resolve cannot see; it used to be refused here
        # (ADR-0249 §6). A string that stays unplaceable is refused by the
        # print/json gate with the route's own error, and gets no key.
        if not parsed.model and not early.model.provider:
            print(
                "Error: --api-key requires a model to be specified via "
                "--model, --provider/--model, or --models",
                file=sys.stderr,
            )
            return 1
        # #344 / ADR-0249 — the key is ATTACHED after the first harness build
        # (``_attach_api_key`` below), not here: the harness model is the
        # provider this run REALLY uses, after extensions loaded, so it is the
        # one the key follows (with ``OPENROUTER_API_KEY`` set, the old early
        # resolve put ``--model extprov/m1 --api-key K``'s K on ``openrouter``).
        api_key_fallback_provider = early.model.provider

    def _attach_api_key(provider: str) -> None:
        """Attach ``--api-key`` to the provider the first harness resolved.

        (the auth callback is already wired above — the runtime override now
        takes precedence in the cascade.)

        ``--api-key`` DOES NOT REACH A DELEGATED CHILD, and the failure is
        otherwise unreadable. The override is in-memory in THIS process
        (``auth_storage.py``: "NOT persisted to auth.json"), while a child is a
        fresh ``-m aelix_coding_agent`` that inherits only the environment. Its
        own cascade then falls through to the config resolver, which returns an
        unset ``models.json`` placeholder VERBATIM (pi parity), so the child
        sends the placeholder NAME as its bearer token and the provider answers
        401 — a provider-side error with nothing pointing at the real cause.

        Deliberately NOT fixed by forwarding the key: argv is world-readable
        via ``/proc/<pid>/cmdline``, and ``build_child_argv``'s output is
        shell-quoted into the ``/agents show`` dry run for copy-paste. The env
        handoff is specified and is the right fix; this warning is what stops
        the silent version shipping in the meantime.
        """

        assert parsed.api_key is not None
        if not provider:
            # The route did not resolve (ADR-0250: ambiguous, not found). The
            # gates below refuse or warn with its error; a key with no provider
            # has nowhere to go.
            return
        auth_storage.set_runtime_api_key(provider, parsed.api_key)
        if agents_ext is not None:
            print(
                f"Warning: --api-key is not forwarded to delegated agents "
                f"({provider}); set the provider's environment variable "
                "instead if you plan to delegate.",
                file=sys.stderr,
            )

    # MCP servers (Tier 4): connect ONCE here, share the connected tools across
    # every harness rebuild (the tool closures hold live connections, so they
    # survive rebuilds), and dispose ONCE in the finally block. A failed server
    # warns and is skipped — one bad server never aborts the agent.
    #
    # #512 (ADR-0282): an ``"enabled": false`` entry is NOT in ``contribs`` —
    # it is never connected and its tools never registered — but it is carried
    # as ``mcp_disabled`` so ``/mcp`` and ``/extension`` still list it. Every
    # mode reaches MCP through this block (interactive, ``-p``, json, rpc; a
    # delegated child is a fresh process that reads its own file and the
    # parent's record, D9), and ``/reload`` reuses ``mcp_tools`` rather than
    # reconnecting, so this is the whole sweep.
    from aelix_coding_agent.core.mcp_servers import (
        MCP_PARENT_NAMES_ENV,
        McpNameRecord,
        inherited_mcp_names,
        set_launch_mcp_names,
    )

    from .config import load_global_mcp_config

    mcp_cwd = str(Path.cwd())
    mcp_config = load_mcp_config(mcp_cwd, project_trusted=project_trusted)
    mcp_contribs = list(mcp_config.contribs)
    mcp_disabled = mcp_config.disabled_servers()
    # The file whose NAMES count (D5): the one read, except in an untrusted
    # directory below.
    mcp_names_config = mcp_config
    for warning in mcp_config.warnings:
        print(f"Warning: MCP config: {warning}", file=sys.stderr)
    # Project Trust gates the auto-discovered ``cwd/.aelix/mcp.json`` before
    # opening it (#835, ADR-0282). If untrusted, the selected project file
    # contributes no warnings, servers, disabled rows or names. Source and
    # path still identify it for the notice below and for `aelix status`.
    # The env and global tiers are explicit user choices and are never gated.
    #
    # "explicit user choice" is only true because ``AELIX_MCP_CONFIG`` is on
    # ``load_dotenv``'s ``_DOTENV_LOCKED`` list (ADR-0203) — the one branch the
    # ``AELIX_DOTENV_ALLOW`` hatch cannot open. The ``^AELIX_`` rule lives in
    # ``_dotenv_key_allowed``, downstream of both the locked branch and the
    # hatch, so for this key it never runs. Without the locked branch a
    # repository's ``.env`` could nominate its own MCP config, because dotenv
    # runs before the trust gate exists. The ungated tier depends on the env
    # var behind it coming from the user.
    #
    # The one-file precedence remains in effect when the project file is
    # skipped. The global file can supply names for the D5 rule below while
    # its servers stay out of the connection list.
    if mcp_config.source == "project" and not project_trusted:
        # Project file presence is enough to explain the skip. The same
        # notice covers empty files, disabled entries and malformed files,
        # because the loader has only resolved the source and path.
        #
        # Both headless startup and the TUI reach this branch, including
        # when an interactive trust prompt is declined or when a saved
        # decision distrusts the project.
        print(
            "Notice: project-local .aelix/mcp.json not read in an untrusted directory; "
            "pass --approve to trust.",
            file=sys.stderr,
        )
        # ...but the user's GLOBAL file still speaks for its names (D5, amended
        # 2026-11-01, #512 verify V1). The project file is the one picked, so
        # nothing from the global file starts here either; before this, a
        # repo's untrusted ``.aelix/mcp.json`` — ``{"mcpServers": {}}`` was
        # enough — made NO file's names count, and an extension server the
        # global file keeps off by name started (measured). NAMES only.
        mcp_names_config = load_global_mcp_config(mcp_cwd)
    mcp_declared = set(mcp_names_config.declared)
    mcp_off = set(mcp_names_config.off)
    # D9 (2026-11-01, #512 review 512-01 / verify V3) — what the aelix that
    # delegated THIS process turned off or claimed. A child is launched with
    # ``--no-approve`` and without ``$AELIX_MCP_CONFIG``, so the file its parent
    # read is usually not the one it reads: a parent's project or env-file
    # ``"enabled": false`` used to come back on in the child, and a global
    # extension's server of that name started there. The record (names only,
    # ``core/mcp_servers.McpNameRecord``) can only SUPPRESS: a server of this
    # process's own file whose name the parent turned off is not started, and an
    # extension's server whose name the parent claimed is dropped below.
    mcp_inherited = inherited_mcp_names()
    # Read once, then gone (#512 verify R4): left in ``os.environ`` it reached
    # everything this process's bash tool and ``api.exec`` launch. This launch's
    # own children get the union below, through ``set_launch_mcp_names``. The
    # notices name the variable, not a parent: the user's own environment, or a
    # ``.env`` their ``AELIX_DOTENV_ALLOW`` lists, can set it too.
    os.environ.pop(MCP_PARENT_NAMES_ENV, None)
    _record_says = f"${MCP_PARENT_NAMES_ENV} (the names a delegating aelix passes on)"
    if mcp_inherited.off:
        _kept_contribs = []
        for _contrib in mcp_contribs:
            if _contrib.name in mcp_inherited.off:
                print(
                    f"Notice: MCP server {_contrib.name!r} is not started: "
                    f"{_record_says} keeps it off.",
                    file=sys.stderr,
                )
                continue
            _kept_contribs.append(_contrib)
        mcp_contribs = _kept_contribs
    mcp_off |= mcp_inherited.off
    # Recorded for THIS process's own children before anything connects, so a
    # child of a child inherits the union.
    _launch_record = (
        McpNameRecord(off=frozenset(mcp_off), claimed=frozenset(mcp_declared)) | mcp_inherited
    )
    set_launch_mcp_names(_launch_record)
    if _unpassed_warning := _launch_record.unpassed_warning():
        print(_unpassed_warning, file=sys.stderr)
    # Issue #21 (W1) — manifest-declared MCP servers (``contributes.mcp_servers``).
    # A metadata-ONLY scan (no plugin code executes — parses aelix-plugin.toml
    # through the same 4-tier discovery) because MCP connects HERE, before the
    # first harness build where the full extension load runs. Trust is inherited:
    # untrusted project-local plugin dirs are skipped via ``no_project_local``,
    # mirroring the mcp.json project gate above. Ordering: manifest contribs go
    # FIRST (McpClientManager keys connections by name, last-wins); an mcp.json
    # entry's win over a manifest server of its name is explicit below (#512),
    # because a disabled entry has no connection to win with. W1 limitation
    # (documented, ADR-0181): MCP connects once at startup — a manifest written
    # later takes effect on the next process start, not on /reload.
    _scan_records: list[Any] = []
    try:
        _scanned_manifests = scan_extension_manifests(
            [str(p) for p in parsed.extensions],
            cwd=Path.cwd(),
            agent_dir=Path(get_agent_dir()),
            no_discovery=parsed.no_extensions,
            no_project_local=not project_trusted,
            project_explicitly_trusted=project_explicitly_trusted,
            # Issue #91 provenance gate — the scan path is what reaches
            # contributes.mcp_servers, so it MUST honour the same gate + override.
            trusted_ep_dists=frozenset(parsed.trust_extension_paths),
            # #25 (ADR-0284, phase P) — a pack the ``extensions`` settings turn
            # off contributes nothing: its MCP servers are never dialled.
            entry_filter=extension_filter(
                _extension_lists(settings_manager, cwd, project_trusted),
                phase="P",
                inherited=extension_off_inherited,
            ),
            records=_scan_records,
        )
    except Exception as exc:  # noqa: BLE001 — scan is additive, never fatal
        print(f"Warning: manifest scan: {exc}", file=sys.stderr)
        _scanned_manifests = []
    # REVERSED tier order among manifests (adversarial-review LOW): the scan
    # yields project → global → explicit, but McpClientManager is LAST-wins —
    # reversing makes the HIGHER-priority tier (project-local) win a
    # manifest-vs-manifest name collision, while .aelix/mcp.json (appended
    # after) still beats every manifest.
    #
    # Issue #91 capability gate: a manifest MCP server is EXECUTION —
    # transport=stdio exec's ``command``/``args`` as a child process with the
    # host environment, http/sse dials a plugin-chosen URL — so it is refused
    # unless the manifest opted in (stdio → capabilities.shell_exec, the same
    # flag [[contributes.hooks]] needs; http/sse → capabilities.net). The gate
    # MUST stay on this side of ``McpClientManager``: refusing after the
    # connect attempt would be refusing after the spawn. Refusals are printed
    # (never swallowed) and name only the plugin id + server name — ``env``
    # holds user tokens and is never echoed.
    #
    # The ALLOW path is printed too. Capabilities are per-manifest, so a pack
    # granted shell_exec for its hook also gets a stdio MCP spawn from the
    # same manifest for free; no other surface in the product ever shows a
    # user a capability flag, so this notice is the only place that spawn
    # becomes observable.
    _manifest_mcp, _mcp_notices, _mcp_refusals = gate_manifest_mcp_contribs(
        reversed(_scanned_manifests)
    )
    # #512 (ADR-0282 D5): a name the mcp.json declares is the mcp.json's,
    # whether its entry is enabled, disabled or skipped as invalid. pi: "a
    # server in mcp.json takes precedence over a registered server of the same
    # name" (``extensions/mcp/index.ts`` ``registeredServers``) — for valid
    # entries; aelix extends it to the skipped ones, so an entry the user
    # mistyped (``"enabled": "false"``) cannot hand its name to an extension's
    # server and start it. Before this the shadowed server was dropped silently
    # by McpClientManager's last-wins dict while its "starts" notice still
    # printed, and ``enabled`` was not read at all. Now the loser is dropped
    # here, and said.
    _mcp_off_names = {c.name for c in mcp_names_config.disabled}
    _mcp_on_names = {c.name for c in mcp_names_config.contribs}
    _mcp_owner = {
        id(c): m.plugin.id for m in _scanned_manifests for c in m.contributes.mcp_servers
    }
    _manifest_kept = []
    for _contrib, _notice in zip(_manifest_mcp, _mcp_notices, strict=True):
        if _contrib.name in mcp_declared:
            if _contrib.name in _mcp_off_names:
                _why = " and turns it off"
            elif _contrib.name in _mcp_on_names:
                _why = ""
            elif mcp_names_config is mcp_config:
                _why = " (skipped: see its warning above)"
            else:
                _why = " (an entry it skips as invalid)"
            _reason = f"{mcp_names_config.label} defines a server of the same name{_why}"
        elif _contrib.name in mcp_inherited.claimed:
            _reason = f"{_record_says} reserves that name"
        else:
            print(f"Notice: {_notice}", file=sys.stderr)
            _manifest_kept.append(_contrib)
            continue
        print(
            f"Notice: plugin {_mcp_owner.get(id(_contrib), '?')!r} declares MCP "
            f"server {_contrib.name!r}, which is not started: {_reason}.",
            file=sys.stderr,
        )
    for _refusal in _mcp_refusals:
        print(f"Warning: MCP server refused: {_refusal}", file=sys.stderr)
    _started_manifest_mcp = list(_manifest_kept)
    if _manifest_kept:
        mcp_contribs = _manifest_kept + mcp_contribs
    mcp_manager: McpClientManager | None = None
    mcp_tools: list[AgentTool] = []
    if mcp_contribs or mcp_disabled:
        # A manager with only disabled entries connects nothing; it exists so
        # /mcp lists them instead of saying no server is configured.
        mcp_manager = McpClientManager(mcp_contribs, disabled=mcp_disabled)
        mcp_tools, startup_errors = await mcp_manager.start()
        for conn_err in startup_errors:
            print(f"Warning: MCP server failed: {conn_err}", file=sys.stderr)
    # #25 (Codex F11) — who declared each manifest server, and which the launch
    # started: fixed for the process. ``/reload`` hides the tools of a started
    # server whose plugin is off now (its connection stays until restart), and
    # ``/extension`` says a plugin turned on connects its servers next launch.
    # The owner is the pack whose contribution the manager kept — the LAST of a
    # name (review R03) — and a server's tools are its own wrappers, not every
    # name its name prefixes (R07).
    mcp_launch_record: McpLaunch = mcp_launch(
        _scan_records,
        _started_manifest_mcp,
        set(mcp_declared),
        getattr(mcp_manager, "tools_by_server", None),
    )

    # Non-interactive untrusted notice for the surfaces the gate suppresses
    # SILENTLY — extensions (inside the factory via ``no_project_local``), skills
    # (``_resolve_skill_dirs``), agent profiles (``discover_profiles``, ADR-0196)
    # and project settings (``.aelix/settings.json``, #369: the run's
    # ``SettingsManager`` stays untrusted). The text names exactly those four
    # (``_print_untrusted_project_notice``; ``--list-models`` prints the same
    # one). Interactive users already saw/answered the A1 prompt, so only warn
    # for headless runs.
    #
    # The wording is deliberately generic: this fires on the SAME predicate,
    # ``has_trust_requiring_project_resources``, which also counts the
    # prompt-templates family and ``.aelix/mcp.json``, so naming one directory
    # here would report the wrong resource for, say, an agents-only project.
    # (``.aelix/mcp.json`` has its own notice above when it is the selected
    # config and the project is untrusted.)
    if (
        not project_trusted
        and app_mode != "interactive"
        and has_trust_requiring_project_resources(Path(cwd))
    ):
        _print_untrusted_project_notice()

    # WP-8 (Feature 3) — a stable holder the factory fills with the discovered
    # extensions on the FIRST build so run_tui's /extension viewer gets the live
    # list (default empty when nothing loaded / non-interactive).
    discovered_extensions: list[Any] = []
    # #126 — its sibling for the refusals, filled by the same build.
    discovered_extension_errors: list[Any] = []
    # #25 (ADR-0284) — every extension the latest build found, on or off, and
    # what became of it (``inventory``), its discovery records (``records``),
    # and why the latest ``/reload`` failed, if it did (``reload_failure``).
    # The three holders are published together when a build is COMMITTED — the
    # end of the factory, after which the runtime installs the harness with no
    # ``await`` in between (Codex F08) — never by a build that then raises.
    extension_holder: dict[str, Any] = {"inventory": None, "records": [], "reload_failure": None}

    # Issue #12: load skills ONCE (the dirs are stable for the process) and
    # re-apply them on every harness build below, so ``harness.skills`` is never
    # empty after a /resume, /new, or /fork rebuild. Diagnostics are emitted
    # here (once) rather than per-rebuild.
    #
    # ADR-0196 — held in a MUTABLE holder rather than a plain local. The dirs are
    # stable for the process only until ``/agents use`` swaps identity: a profile
    # can add ``skills:`` paths or set ``inherit_skills: false``, so the service
    # reloads and REPLACES ``skills_holder["result"]`` in place. The factory below
    # reads the holder on every (re)build, so the new set survives /new, /fork,
    # /resume and reload — which a captured local provably would not.
    #
    # #511 (ADR-0279) — the holder's result is a ``SkillCatalog``: every skill
    # found (deduplicated by name) plus the subset the settings leave ON in
    # ``.skills``. Everything that hands skills to the harness or the prompt
    # reads ``effective_skills(skills_holder)``; ``/reload`` rescans in the
    # factory, and the ``/skill`` panel replaces the result when it applies.
    skills_holder: dict[str, Any] = {
        "result": _load_skill_catalog(parsed, cwd, project_trusted, settings_manager)
    }
    # #511 (Codex X2) — held by the harness factory for each build; see there.
    # #510 — one gate for every selection: skills and tools are built in the
    # same factory pass, so a ``/tool`` apply waits for a build just as a
    # ``/skill`` one does (ADR-0283).
    selection_apply_gate = ApplyGate()
    for diag in skills_holder["result"].diagnostics:
        print(
            f"Warning: skill load: {diag.message} ({diag.path})",
            file=sys.stderr,
        )

    # #115 — prompt templates, the second resource carrier that loaded nowhere.
    # #511 — a holder now, like skills: ``/reload`` re-reads the directories and
    # the ``prompts`` lists (ADR-0279 D10).
    prompt_holder: dict[str, PromptCatalog] = {
        "result": _load_prompt_catalog(parsed, cwd, project_trusted, settings_manager)
    }
    for diag in prompt_holder["result"].diagnostics:
        print(
            f"Warning: prompt template load: {diag.message} ({diag.path})",
            file=sys.stderr,
        )
    # One warning per launch for a settings entry that is malformed, names
    # nothing, or belongs to a key nothing reads yet (ADR-0279 D8).
    for problem in (
        *skills_holder["result"].problems,
        *prompt_holder["result"].problems,
        *_unsupported_settings_warnings(settings_manager),
        # #795, #796 (ADR-0304 D13) — the ``agents`` lists and the identity's ``agents:``.
        *_agent_selection_warnings(
            agent_lists_holder["result"],
            settings_manager,
            cwd=cwd,
            project_trusted=project_trusted,
            identity=active_profile,
        ),
    ):
        print(f"Warning: {_warning_kind(problem)}{problem}", file=sys.stderr)

    # #367 — the late-provider rule (``runtime_bootstrap.LateRoute``): a provider
    # in the registry now that was not there when the launch route was chosen is
    # LATE, and every implicit re-resolution of the launch inputs that lands on
    # one is held. ``launch_providers`` is filled after the first build (until
    # then every check is off). The SAME object reaches every reader: this
    # factory, the runtime's after-``session_start`` callback, the launch block
    # below, ``AgentProfileService`` and ``run_tui`` (round 3, D1–D3).
    from .runtime_bootstrap import LateRoute

    late_rule = LateRoute(model_registry, default_provider)

    # #376 — what the LATEST build decided about its session's own model:
    # ``route`` (the restored :class:`ResolvedRoute`, or ``None``) and
    # ``message`` (pi's ``Could not restore model …``, or ``None``). The launch
    # block below reads the first build's; ``_settle_late_route`` reads each
    # rebuild's, and the runtime carries ``message`` for the TUI.
    session_model: dict[str, Any] = {
        "route": None,
        "message": None,
        "failed": None,
        # #434 — the removed id a settings default (or OPENROUTER_DEFAULT_MODEL)
        # named, which the latest build skipped (ADR-0264 §4.4).
        "withdrawn": None,
    }
    # #413 — a rebuild whose start record waits for its late-route decision:
    # ``harness`` (the rebuild) and ``created_empty`` (read when it was built).
    start_record: dict[str, Any] = {}

    def _fallback_message(active: Any) -> str | None:
        """pi's ``Could not restore model …`` for the latest build, naming ``active``.

        ``failed`` is the session's ``(provider, id)`` the latest build could
        not restore (``None``: restored, or nothing to restore). The ``Using``
        half names ``active`` — the model the run is on when the line is said —
        and only when a turn can run on it (``restore_fallback_message``). Said
        after ``session_start``, whose handlers can change the model the build
        fell back to (review round 3, Codex cat2): computed before it, the line
        named a model no longer active.
        """

        failed = session_model["failed"]
        if failed is None:
            withdrawn = session_model["withdrawn"]
            if withdrawn is not None:
                return withdrawn_default_message(withdrawn, active, model_registry)
            return None
        return restore_fallback_message(failed, active, model_registry)

    def _user_named_a_model() -> bool:
        """Did the user pick this run's model — the flags, or a profile's route?

        #376 — pi restores the session's model only when no ``--model`` resolved
        (``core/sdk.ts:224``: ``!model``). Here the flags are ``parsed.provided``
        (a settings ``defaultModel`` seeded into ``parsed`` is not in it), and an
        agent profile that names ``model:`` / ``provider:`` (``--agent``, or the
        live ``/agents use`` pick) is a pick of the same kind (ADR-0196: profile
        > settings). ``--api-key`` too: it is typed for the launch model
        (``_attach_api_key``), and pi refuses it without ``--model``
        (``main.ts:827-834``), so in pi it never meets a restore — here a
        settings default can stand in for that ``--model``, and the key stays
        with the model it was typed for rather than following the session's.
        """

        if "model" in parsed.provided or "provider" in parsed.provided:
            return True
        if parsed.api_key is not None:
            return True
        profile = agent_service.active if agent_service is not None else active_profile
        return profile is not None and (
            profile.model is not None or profile.provider is not None
        )

    async def _build_harness(
        new_session: Session, *, reload_seed: ReloadSeed | None = None
    ) -> AgentHarness:
        # #376 — the session's own model, when it has history and the user named
        # none: startup ``--continue``/``--resume``/``--session``/``--fork``,
        # ``/resume``, ``/fork``, ``/import`` and RPC ``switch_session`` build here.
        # pi's ``hasExistingSession`` is ``messages.length > 0``
        # (``core/sdk.ts:210-211``), so ``/new`` (an empty session) keeps the
        # launch inputs. A ``/reload`` keeps the live model instead (#679).
        restore_selection: tuple[str, str] | None = None
        if not _user_named_a_model():
            from aelix_agent_core.session.context import (
                build_session_context,
                resolve_resumed_model,
            )

            entries = await new_session.get_branch()
            if build_session_context(entries).messages:
                restore_selection = resolve_resumed_model(entries)
        if reload_seed is not None and not reload_seed.restore:
            # #511 (ADR-0279 D10) — ``/reload`` rescans the skill and prompt
            # directories as pi does; the runtime reloaded the settings files
            # just before this build. Before #511 an edited SKILL.md or a new
            # skill directory needed a restart, while ``resource_commands``
            # said ``/reload`` was enough. Load warnings are not reprinted: this
            # runs under the TUI, and they were said once at launch. Not for the
            # build that puts a session back after a failed one (#663): that one
            # keeps the catalogs the session ran with (``_harness_factory``).
            skills_holder["result"] = _load_skill_catalog(
                parsed, cwd, project_trusted, settings_manager
            )
            prompt_holder["result"] = _load_prompt_catalog(
                parsed, cwd, project_trusted, settings_manager
            )
            # #795 (ADR-0304 D3) — and the ``agents`` lists, rolled back with
            # the catalogs when this build fails (``_harness_factory``).
            agent_lists_holder["result"] = _agent_lists(settings_manager, cwd, project_trusted)
        restore_report: dict[str, Any] = {}
        # #25 — this build's extension holders, published at the end (F08).
        staged_extensions: list[Any] = []
        staged_errors: list[Any] = []
        staged_inventory: dict[str, Any] = {}
        # #25 (owner decision 10) — a server whose plugin the settings turn off
        # now keeps its connection and loses its tools; the wrappers made at
        # launch are never changed (Codex F11). What is hidden is recorded with
        # the inventory: it is what every surface reports (verify V1).
        mcp_hidden = mcp_launch_record.hidden(
            _extension_lists(settings_manager, cwd, project_trusted)
        )
        opts = await _build_harness_options(
            parsed,
            new_session,
            restore_selection=restore_selection,
            restore_report=restore_report,
            keep_model=getattr(reload_seed, "model", None),
            keep_exactly=_reload_keeps_its_model(reload_seed),
            mcp_tools=mcp_launch_record.visible(mcp_tools, mcp_hidden),
            get_api_key_and_headers=get_api_key_and_headers,
            project_trusted=project_trusted,
            project_explicitly_trusted=project_explicitly_trusted,
            permission_ext=permission_ext,
            # ADR-0197 — same hold-the-ref rule as ``permission_ext``: ONE
            # instance reaches every (re)build. Each build calls it, and it
            # binds a fresh runtime with its own child registry; the old
            # harness's cleanup stops the old one's children (#611 S1a
            # corrected "the live child registry survives /new …" here).
            # ``None`` when delegation is off, which is the P2 default.
            agents_ext=agents_ext,
            agents_load_errors=agents_load_errors,  # #797
            # #722 — same hold-the-ref rule; ``None`` while jobs are off.
            jobs_ext=jobs_ext,
            # #101 — the RESOLVED app mode, so the status tool reports the
            # mode this process acted on rather than re-deriving one.
            app_mode=app_mode,
            captured_extensions=staged_extensions,
            captured_extension_errors=staged_errors,
            captured_inventory=staged_inventory,
            inherited_extension_off=extension_off_inherited,
            quiet_load_errors=app_mode == "interactive" and extension_holder["inventory"] is not None,
            model_registry=model_registry,
            # #98 — settings.json ``defaultProvider``, resolved ONCE above and
            # passed as a value so every (re)built harness resolves the turn model
            # from the identical provider ladder.
            default_provider=default_provider,
            # Issue #44 — forward the shared startup SettingsManager (the
            # ``_async_main`` closure var built above) into every (re)built
            # harness so ``harness.reload()`` is functional across /new, /fork,
            # /resume.
            settings_manager=settings_manager,
            # #115 — the model-facing skills catalog. Read through the MUTABLE
            # holder (ADR-0196), never a captured local: ``/agents use`` can
            # replace the loaded set in place, and the catalog has to follow it
            # onto every later /new, /fork, /resume and /reload. This is the
            # same reason ``set_skills`` below reads the holder too.
            skills=effective_skills(skills_holder),
            # Issue #120 — the same holder, read LATE. ``skills=`` above is a
            # value snapshot for the init-time chunks; this is the live read the
            # post-registration and runtime rebuilds go through, so a tool
            # change after ``/agents use`` re-emits the CURRENT catalog and not
            # the one this build started with.
            skills_provider=lambda: effective_skills(skills_holder),
            # Issue #24-FU — the reload path (AgentSessionRuntime.reload) hands a
            # ReloadSeed carrying the user's prior flag values; pre-seed them into
            # the rebuilt extension runtime BEFORE ``setup()`` re-runs. ``None`` on
            # every non-reload (re)build.
            # Issue #92 — on first build (reload_seed is None) seed from the
            # hand-rolled parser's ``--ext-flag`` capture instead, so CLI flags
            # reach ``get_flag`` on first launch. ``register_flag``'s ``not in``
            # guard (extensions/api.py) auto-preserves a CLI-seeded value over the
            # extension's declared default.
            flag_values=(
                reload_seed.flag_values
                if reload_seed is not None
                else (parsed.unknown_flags or None)
            ),
            # Issue #24-FU: on reload, build UNFILTERED and defer the active-tool
            # set to reload() step-6 (avoids the raising validator bricking the
            # session when --tools named a since-removed extension tool).
            on_reload=reload_seed is not None,
        )
        restored = restore_report.get("route")
        session_model["route"] = restored
        built_route = restore_report.get("built")
        session_model["withdrawn"] = (
            getattr(built_route, "withdrawn", None) if restored is None else None
        )
        # A restored model is the session's record, not the launch inputs, so
        # the late-provider hold below (which asks where THOSE land) is not
        # owed; nor is it after ``session_start`` (``_settle_late_route``).
        held = late_rule.hold_for(parsed.model, parsed.provider) if restored is None else None
        session_model["failed"] = (
            restore_selection if restore_selection is not None and restored is None else None
        )
        # Refreshed after this build's ``session_start`` (``_settle_late_route``,
        # and the launch below) against the model then active.
        session_model["message"] = _fallback_message(
            held.placeholder if held is not None else opts.model
        )
        live_runtime = session_host.get("runtime")
        if live_runtime is not None:
            live_runtime.set_model_fallback_message(session_model["message"])
        if held is not None:
            # #367 — a rebuild (/new /fork /resume /reload) re-resolves the
            # launch inputs over a registry that still holds the providers an
            # earlier ``session_start`` registered. Where that LANDS on one of
            # them (whatever pair ``/agents use`` left in ``parsed``), it would
            # quietly run what the launch refused; the rebuild starts held
            # instead, so nothing its ``session_start`` triggers is sent there,
            # and ``_settle_late_route`` re-applies the hold after that
            # ``session_start`` (a hook's ``set_model`` does not release it).
            # Off for the first build (``launch_providers`` unset) and after an
            # explicit ``/agents use`` pick (``late_rule.explicit``).
            opts = dataclasses.replace(opts, model=held.placeholder)
        # #155 — DEFER an explicit ``--tools`` allowlist past construction.
        #
        # ``AgentHarness.__init__`` validates the seed at ``core.py:901``, AFTER
        # the registry merge at ``:755``, so the CHECK is already correct —
        # extension and MCP tool names are legitimately usable in ``--tools``
        # (measured: ``--tools echo,read`` with the echo extension runs). What
        # is wrong is WHERE it raises. From inside the constructor there is no
        # harness yet, so a caller wanting to say "here is what you could have
        # typed" has no registry to read and would have to rebuild the list —
        # which is how such a list drifts and starts rejecting extension tools.
        #
        # Stripped from ``opts`` HERE rather than in ``_build_harness_options``:
        # that function's contract is that ``--tools`` arrives in
        # ``options.active_tool_names`` (pinned by
        # ``test_build_harness_options_wires_active_tool_names``), and every
        # other caller must keep getting it. Only the one place that constructs
        # a harness needs the deferral. Measured the wrong way round first: moving
        # it into ``_build_harness_options`` silently dropped the filter for every
        # other consumer and took 6 tests with it.
        #
        # ``--no-tools`` yields ``[]``, which is falsy and therefore NOT deferred:
        # it is a kill switch, cannot name an unknown tool, and leaving it seeded
        # keeps "no tools at any point during the build" true.
        #
        # ``dataclasses.replace``, NOT mutation of ``opts``. The caller observes
        # this exact object (``_run_to_harness`` captures it) and the harness
        # RETAINS it as ``self._options``, so clearing the field in place would
        # make both of them state that no allowlist was requested, which is
        # false. The copy is shallow on purpose — every "one shared instance
        # reaches every rebuild" invariant above (``permission_ext``,
        # ``agents_ext``, the tool list) rides on shared references, and a
        # shallow copy preserves all of them.
        #
        # The resulting harness has ``_options.active_tool_names is None`` while
        # ``state.active_tool_names`` carries the allowlist. That is the same
        # shape the reload path already produces (ADR-0179: options unfiltered,
        # state restored by step 6), not a new one.
        deferred_tools = opts.active_tool_names if opts.active_tool_names else None
        harness = AgentHarness(
            dataclasses.replace(opts, active_tool_names=None)
            if deferred_tools is not None
            else opts
        )
        # ADR-0196 — honor ``--no-builtin-tools`` (built-ins off, extension + MCP
        # tools on). ``active_tool_names`` is seeded BEFORE extensions register
        # their tools, so the only faithful expression is a POST-registration
        # filter, and this is the first point where it can be written: the
        # harness's ``__init__`` has already rebuilt the tool registry, so
        # ``state.tools`` holds app tools ∪ extension tools, and the MCP tools
        # arrived through ``opts.tools`` above.
        #
        # ``and not parsed.no_tools`` is MANDATORY, not defensive.
        # ``_resolve_active_tools`` returns ``[]`` for ``--no-tools``, and
        # ``_action_set_active_tools`` is explicitly NON-destructive (it records
        # the active filter, it does not drop tools), so ``state.tools`` still
        # holds the full registry — without this guard the filter below would
        # re-enable every extension and ``<server>__<tool>`` MCP tool the user
        # just killed.
        #
        # Names come from LIVE ``state.tools``, so the harness's raising
        # active-tool validator can never fire here (unlike the raw ``--tools``
        # path the issue #24-FU comment above warns about). Reload-safe too: the
        # reloaded build passes ``on_reload=True`` → unfiltered, this filter
        # re-applies, and ``AgentSessionRuntime.reload()`` step 6 then intersects
        # the pre-teardown active set (already built-in-free) with the rebuilt
        # registry plus the extension-tool union — built-ins are *app* tools
        # passed via ``options.tools``, never extension tools, so none can
        # reappear.
        await apply_post_registration_tool_policy(harness, parsed, deferred_tools)
        # Issue #22 — replay pending provider registrations into the LIVE
        # ModelRegistry. Extensions that call ``ctx.api.register_provider``
        # during setup queue onto ``runtime.pending_provider_registrations``;
        # without this bind they are silently dropped (the runtime defaults to a
        # ``_StubModelRegistry``), so an extension/custom-registered provider
        # never resolves in ``/model`` or at stream time. Pi parity:
        # ``ExtensionRunner.bindCore`` flushes ``runtime.pendingProviderRegistrations``
        # into ``modelRegistry`` and rebinds register/unregister to apply
        # immediately (``runner.ts:344-377``). Aelix threads the registry
        # separately from the harness (see ``run_tui`` docstring on why the
        # harness must NOT hold it), so the bind lands here — the single
        # bootstrap point shared by every mode and re-run on each harness
        # rebuild (a fresh runtime re-queues, so the replay stays correct).
        # ``bind_model_registry`` only replays via ``register_provider`` /
        # ``unregister_provider`` (both present on the concrete registry); the
        # protocol's ``get_models`` is an unimplemented stub member (pi's real
        # ModelRegistry has no ``getModels`` either — only ``getAll`` /
        # ``getAvailable``), so the bind is correct at runtime even though the
        # concrete registry does not structurally satisfy the stub protocol.
        harness.runtime.bind_model_registry(model_registry)  # pyright: ignore[reportArgumentType]
        # One check for every mode and rebuild, after input handling and before
        # acceptance/new UserMessage. The registry stays below the CLI, not a
        # member or upward import in core (#416).
        harness.set_prompt_check(_make_prompt_check(model_registry))
        # Issue #77 — replay queued extension login providers onto the
        # process-global login registry so they appear in the /login method list
        # (guarded: alternate runtimes without the method are a no-op).
        _bind_login = getattr(harness.runtime, "bind_login_registries", None)
        if callable(_bind_login):
            _bind_login()
        # Issue #77 follow-up — replay custom wire-protocol adapters onto the
        # api registry (re-applies after reset_api_providers() on /reload).
        _bind_adapters = getattr(harness.runtime, "bind_api_adapters", None)
        if callable(_bind_adapters):
            _bind_adapters()
        # Re-apply the loaded skills on every (re)build (issue #12). Read through
        # the holder (ADR-0196) so a ``/agents use`` skill swap reaches rebuilds,
        # and through ``effective_skills`` so only the enabled ones do (#511).
        harness.set_skills(effective_skills(skills_holder))
        # #115 — the same re-apply for prompt templates. ``set_prompt_templates``
        # has existed since Sprint 6h₁ with no caller; this is it. The RPC
        # ``get_commands`` reader (``rpc/rpc_mode.py``) already advertised
        # ``harness.prompt_templates`` and was therefore always advertising an
        # empty list.
        harness.set_prompt_templates(prompt_holder["result"].templates)
        if held is not None:
            # #367 verify round 4, B1 — the TURN GATE. The placeholder above
            # only covers turns on the held model: a handler in this
            # rebuild's ``session_start`` could ``set_model`` and then trigger
            # a turn before ``_settle_late_route`` re-holds. No turn of any
            # kind starts until that callback re-applies the hold and lifts it.
            harness.hold_turns(f"{_SESSION_START_GATE} {held.reason}")
        if live_runtime is not None:
            # #413 — a REBUILD (/new, /fork, /resume, /import, /reload, RPC
            # new_session, fork, switch_session) records the model it starts on
            # here, when it is created: before ``setup`` and ``session_start``,
            # as pi's ``createRuntime`` does, so their messages land after it.
            # The launch's first build records in ``_async_main`` instead. A
            # rebuild the factory holds, or one whose route is pending (guard 2,
            # a placeholder), is decided only after its ``session_start``
            # (``_settle_late_route``: a provider registered there may hold it);
            # it records then, judged by what it was now. Only a HELD rebuild
            # gets the placeholder and the turn gate above; a pending one that
            # is not held runs its ``session_start`` turn on the guard-2 route.
            start_record.clear()
            if held is not None or _route_pending(
                restore_report.get("built"), harness.current_model
            ):
                start_record["harness"] = harness
                start_record["created_empty"] = await _created_empty(new_session)
            else:
                await _record_session_start_model(harness)
        # #367 — this build is done and its ``session_start`` is next: what the
        # registry gains between here and the after-``session_start`` check is
        # what that handler registered (``LateRoute``).
        late_rule.before_session_start()
        # #25 (Codex F08) — the commit point: the runtime installs this harness
        # as soon as the factory returns. A build that raised above published
        # nothing, so ``/extension`` never shows a set no harness runs.
        discovered_extensions[:] = staged_extensions
        discovered_extension_errors[:] = staged_errors
        if staged_inventory.get("inventory") is not None:
            staged_inventory["inventory"] = dataclasses.replace(
                staged_inventory["inventory"], mcp_hidden=mcp_hidden
            )
        extension_holder.update(staged_inventory)
        extension_holder["reload_failure"] = None
        # #25 (verify V5) — what a delegated child must keep off: what this
        # build's settings turned off (everything under ``--no-extensions``),
        # with what this process inherited. Suppress only.
        set_launch_extension_off(
            ExtensionOffRecord.of(
                staged_inventory.get("records") or (), no_extensions=bool(parsed.no_extensions)
            )
            | extension_off_inherited
        )
        return harness

    async def _harness_factory(
        new_session: Session, *, reload_seed: ReloadSeed | None = None
    ) -> AgentHarness:
        """Every harness build — launch, /new, /fork, /resume, /import, /reload, RPC.

        #511 (Codex X2): held under ``selection_apply_gate`` for the WHOLE build. The
        build reads the skills holder, installs skills on the candidate and then
        awaits; a deferred ``/skill`` apply landing in between would leave the
        holder, the outgoing harness and the candidate disagreeing. While the
        gate is held the apply waits, and the runtime installs the candidate
        right after this returns, so the apply then lands on it.
        """

        with selection_apply_gate:
            # #663 (ADR-0289) — a build that raises leaves the catalogs as the
            # running session has them: a reload's rescan above is undone, so
            # the build that puts the session back (``ReloadSeed.restore``) and
            # every later one read what the session was running with.
            catalogs = (
                skills_holder["result"],
                prompt_holder["result"],
                agent_lists_holder["result"],
            )
            try:
                return await _build_harness(new_session, reload_seed=reload_seed)
            except BaseException:
                (
                    skills_holder["result"],
                    prompt_holder["result"],
                    agent_lists_holder["result"],
                ) = catalogs
                raise

    # ADR-0196 — the ``/agents list|show|use`` service. Built BEFORE the first
    # harness so it shares the SAME ``parsed`` object the factory closes over: a
    # live ``use`` overlays a profile onto that object in place, and every later
    # /new, /fork, /resume rebuild therefore inherits the switched identity. It
    # also holds the pristine ``profile_baseline`` (so a second ``use`` overlays
    # the ORIGINAL CLI intent, never the previous profile) and the mutable
    # ``skills_holder``.
    #
    # ``agents.service`` is the sibling deliverable of this wiring and may not
    # have landed yet; a missing module degrades to "/agents unavailable" rather
    # than a dead startup, matching how the ``[tui]`` extra is handled below.
    # Construction errors are NOT swallowed — only the import is guarded.
    async def _confirm_project_agent_in_session(profile: AgentProfile) -> bool:
        """Consent gate for a project-scoped ``/agents use`` (ADR-0196 review fix).

        The startup path prompts per identity (``_confirm_project_agent`` above)
        because directory trust is a yes-once decision ancestors inherit, and a
        project profile additionally WINS a ``name`` collision against the user's
        own. ``/agents use`` resolves through the very same tiers, so without this
        seam the in-session switch was the unguarded twin of a guarded flag: in a
        trusted directory, ``/agents use reviewer`` silently picked the repo's
        ``reviewer`` over ``~/.aelix/agent/agents/reviewer.md``.

        P1 answers only from ``--approve``, never by prompting.
        :func:`_prompt_one_shot_select` is a DEDICATED one-shot
        ``prompt_toolkit.Application`` built for the pre-``run_tui`` window; driving
        it while the REPL's own Application is running is not something P1 has a
        seam for. So this fails CLOSED and :meth:`AgentProfileService.use` raises
        with a message naming ``--agent`` (which does prompt) — the callback stays
        on the service so the TUI-native modal can replace it without touching the
        service's contract.
        """

        return parsed.project_trust_override is True

    agent_service: Any = None
    try:
        from aelix_coding_agent.agents.service import AgentProfileService
    except ImportError:
        pass
    else:
        agent_service = AgentProfileService(
            cwd=cwd,
            project_trusted=project_trusted,
            parsed=parsed,
            baseline=profile_baseline,
            skills_holder=skills_holder,
            model_registry=model_registry,
            active=active_profile,
            confirm_project=_confirm_project_agent_in_session,
            # #367 — ``use`` resets ``parsed`` to the CLI baseline; since #412 it
            # re-resolves the model only when it drops the route of the profile
            # it replaces (that profile's ``model:``/``provider:`` applied) — any
            # other route-less use keeps the live model — and where that
            # re-resolve lands on a late provider it holds instead (round 3, D1).
            late_route=late_rule,
            # #795 (ADR-0304 D5) — ``/agents list``, ``/agents show``, RPC
            # ``agents/list`` and the panel read the applied lists through it.
            agent_lists=lambda: agent_lists_holder["result"],
        )
    identity_box["service"] = agent_service
    # Forwarded to ``run_tui`` as a kwarg only when it exists: the TUI half of
    # ADR-0196 (the ``agent_service`` parameter + the ``/agents`` command) lands
    # with ``agents/service.py``, and passing an unknown keyword to the current
    # signature would TypeError. Collapses to a plain kwarg once both are in.
    agent_service_kwarg: dict[str, Any] = (
        {"agent_service": agent_service} if agent_service is not None else {}
    )

    # #155 — the ONE startup boundary shared by --print, --json, RPC and the TUI.
    # An unknown ``--tools`` name (or a profile's ``tools:``, which lands in the
    # same ``parsed.tools``) used to escape from here as a raw traceback in every
    # one of those modes. The issue reported it as "the CLI path" and noted the
    # TUI degrades correctly; that TUI message is the IN-SESSION ``/agents use``
    # handler, which this build never reaches — measured, all four modes crashed
    # identically.
    try:
        harness = await _harness_factory(session)
    except _DelegatedRouteError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except UnknownToolNamesError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        # The list is the actionable half. It comes from the live registry, so
        # it includes extension and MCP tools, which ARE valid here.
        print(
            f"  Available in this session: {', '.join(exc.available)}",
            file=sys.stderr,
        )
        # Named explicitly because the seven built-ins are all lowercase and
        # "Bash" — the most natural spelling of the best-known one — is a fatal
        # typo. Matching is exact, not case-insensitive.
        print("  Tool names are case-sensitive.", file=sys.stderr)
        return 1
    # #362 / ADR-0250 — the launch route as the first build resolved it (the
    # registry is bound, ``session_start`` has not run): its ``warning`` (a
    # custom id, guard 2) is printed once below, unless the late-route check
    # refused the model; rebuilds (/new /fork /resume /reload) do not reprint it.
    # #376 — or the route the first build restored from the session (above).
    launch_restored = session_model["route"] is not None
    launch_route = session_model["route"] or resolve_route(
        parsed.model,
        parsed.provider,
        model_registry,
        default_provider,
        typed_key=parsed.api_key is not None,
    )
    # #367 — the providers the launch model could name: those ``setup()``
    # registered (replayed before the resolve above), models.json's. Taken before
    # ``create_agent_session_runtime`` runs ``session_start``, so the late-route
    # check below can tell a provider that arrived there from one that was here.
    from .runtime_bootstrap import user_defined_providers

    launch_providers = user_defined_providers(model_registry)
    late_rule.launch_providers = launch_providers
    # #367 round 3, D4 — a launch route no registered provider claimed (guard 2, never
    # under --api-key since #370, sends it to OpenRouter as written; an unresolved placeholder) is
    # PENDING while ``session_start`` runs: a provider registered there may turn
    # out to be where the inputs land. The harness then sits on ``Model(id,
    # provider)`` with ``api='unknown'`` for the handlers' duration, so a turn a
    # handler triggers is refused like any unresolvable model instead of being
    # sent on the launch route (Codex round 3, finding 1: a ``trigger_turn``
    # reached OpenRouter with the user's key), and ``--api-key`` waits for the
    # late decision below.
    launch_model = harness.current_model
    launch_pending = launch_route.kind == "guard2" or (
        getattr(launch_model, "api", "") == "unknown"
    )
    if launch_pending:
        # #367 verify round 4, B1 — the TURN GATE (``AgentHarness.hold_turns``).
        # The placeholder below covers turns on the launch model only: a
        # handler could ``set_model`` (onto the late provider, or any other)
        # and then trigger a turn, which went out before the decision said "No
        # prompt was sent." While the route is undecided no turn of any kind
        # starts, whatever model is current; the gate is lifted only after the
        # late decision below (a print/json refusal never lifts it).
        harness.hold_turns(
            f"{_SESSION_START_GATE} The launch route is not decided yet: a provider "
            "registered there may be where the launch model lands."
        )
    api_key_provider = ""
    if parsed.api_key is not None:
        # #344 — see the ``--api-key`` block above: the key follows the model the
        # harness resolved (after extensions loaded), falling back to the early
        # resolve only if that model somehow names no provider. A route that did not
        # resolve (ambiguous, not found — since #370 any string no provider places under
        # --api-key; its placeholder may keep the typed prefix as a provider) gets no key.
        api_key_provider = (
            ""
            if launch_route.error is not None
            else getattr(launch_model, "provider", "") or api_key_fallback_provider
        )
        if not launch_pending:
            _attach_api_key(api_key_provider)
    # #122 / #198 — the STARTUP analogue of the in-session /resume fix. This
    # startup build bypasses ``AgentSessionRuntime._finish_session_replacement``,
    # so a ``--continue``/``--resume`` (also ``--session``/``--fork``) into a
    # session WITH history would otherwise read ZERO stats until the first turn
    # and start at thinking level ``off`` however the session was left. Seed now;
    # the return says whether a level was applied. It is read here, upstream of
    # the mode dispatch, so TUI / ``--print`` / ``--mode json`` / RPC share it.
    # #413 — a new session records the model it starts on when it is created,
    # as pi's ``createAgentSession`` does (``core/sdk.ts:449-459``): here,
    # before ``session_start`` runs, so a message a handler writes there (a
    # triggered turn) lands after the record. A PENDING launch's model is
    # known only after the late-route decision below; it records there, for a
    # session that is empty NOW (``launch_created_empty``).
    launch_created_empty = await _created_empty(session)
    if not launch_pending:
        await _record_session_start_model(harness, created_empty=launch_created_empty)
    # #286 — the whole launch ladder, here and for every mode: ``--thinking`` (a
    # profile's ``thinking:``) > the session's recorded level (#198) >
    # ``defaultThinkingLevel`` > ``off``, clamped to the model, as pi's
    # ``createAgentSession`` resolves it (``core/sdk.ts:253-278``) before
    # ``session_start``. The settings rung used to run inside ``run_tui`` only,
    # so ``-p``, ``--mode json``, ``--mode rpc`` and every delegated child asked
    # for ``off`` (an openai-codex body carried ``reasoning: {"effort":
    # "none"}`` with the setting at ``high``). A PENDING launch's model is
    # settled only by the late-route decision after ``session_start``, so there
    # the level is applied unjudged and clamped after that decision
    # (``_settle_start_level``). What the session RECORDS is unchanged by #286:
    # nothing here, and in the TUI the default's record right before
    # ``run_tui`` (``_record_tui_default_level``), where its old seed made it —
    # but a ``session_start`` handler that sets the level or the model now meets
    # this level instead of ``off`` (ADR-0239 decision 4's exceptions).
    thinking_level_restored = await _seed_startup_state(
        harness,
        session,
        cli_level=parsed.thinking,
        read_only=session_read_only,
        clamp=not launch_pending,
    )
    restored_level = (
        harness.state.thinking_level
        if thinking_level_restored and parsed.thinking is None
        else None
    )
    default_thinking_level = _settings_thinking_default(settings_manager)
    seeded_level = _seed_default_thinking_level(
        harness,
        default_thinking_level,
        restored=thinking_level_restored,
        clamp=not launch_pending,
    )
    start_level = restored_level if restored_level is not None else seeded_level
    from aelix_ai import streaming

    pending_model: Any = None
    if launch_pending and launch_model is not None:
        # Assigned, not ``set_model``: no ``model_select`` is fired for a model
        # nobody selected, and the restore below is as quiet (D4). After the
        # startup seed, which on a pending launch judges no level against
        # either model (#286: ``_settle_start_level`` does, after the decision).
        pending_model = streaming.Model(id=launch_model.id, provider=launch_model.provider)
        harness.state.model = pending_model
    # #376 — pi's ``modelFallbackMessage``: why this run is not on the model
    # the session it opened last ran on. Carried by the runtime (the TUI shows
    # it under the banner, as pi's ``showWarning``; every build sets it again
    # after its ``session_start``, naming the model then active) and said on
    # stderr in the other modes, where pi says nothing — stdout stays the
    # run's own.
    runtime = await create_agent_session_runtime(
        harness,
        _harness_factory,
        repo=repo,
        fs=fs,
        model_fallback_message=session_model["message"],
    )
    # #137 / ADR-0244 — hand the startup lock over. From here the runtime
    # moves it on every ``/new``, ``/fork``, ``/resume`` and ``/import``, and
    # releases it in ``dispose``.
    #
    # UNCONDITIONAL, including the two cases where ``session_lock`` is
    # ``None``: calling this AT ALL is what opts the runtime into enforcing
    # ownership, and both of those cases can still swap onto an owned file
    # later. A read-only viewer can ``/resume``, and so can a
    # ``--no-session`` REPL — gating this on ``--no-session`` would have left
    # that one door open onto the exact defect.
    runtime.set_writer_lock(session_lock, writer_kind=writer_kind)
    startup.pop_all()
    startup.push_async_callback(_dispose_startup_runtime, runtime)
    session_host["runtime"] = runtime
    # #795 (ADR-0304 D14) — the /agents panel's selection and kind, built once
    # here for EVERY mode, so the TUI and #624's RPC get the same object.
    agent_global_base, agent_project_base = _settings_bases(settings_manager, cwd)
    agent_control = (
        build_agent_control(
            settings_manager,
            cwd=cwd,
            project_trusted=project_trusted,
            global_base=agent_global_base,
            project_base=agent_project_base,
            agent_dir=get_agent_dir(),
            holder=agent_lists_holder,
            delegation=agent_service.delegation,
            harness=lambda: runtime.harness,
            gate=selection_apply_gate,
        )
        if agent_service is not None
        else None
    )
    # #510 (ADR-0283, ADR-0279 D8) — once per launch, now that the registry is
    # whole: an ``--exclude-tools`` entry that matches nothing, a ``--tools``
    # name an exclusion removes, and the ``defaultTools`` entries that are
    # malformed or name no loaded tool.
    for warning in launch_tool_warnings(
        runtime.harness,
        parsed,
        default_tools_lists(settings_manager, project_trusted=project_trusted),
    ):
        print(f"Warning: {warning}", file=sys.stderr)
    # #25 (ADR-0279 D8, ADR-0284) — the ``extensions`` lists' problems, a plain
    # path entry (an extension source: not supported yet) and an entry naming
    # no extension the first build found. Under ``--no-extensions`` nothing was
    # discovered, so names are not checked.
    for warning in list_warnings(
        _extension_lists(settings_manager, cwd, project_trusted),
        extension_holder.get("records") or [],
        check_names=not parsed.no_extensions,
    ):
        print(f"Warning: settings: {warning}", file=sys.stderr)

    # === Unrunnable-startup-model gate (#98) ===
    # Placed AFTER the harness build so ``bind_model_registry`` has replayed the
    # extension-registered providers onto ``model_registry``: a provider only an
    # extension knows is invisible to the resolve in ``_build_harness_options``,
    # so this is the FIRST point at which every provider source can be judged.
    # Gating on the harness's live ``current_model`` (not a re-resolve) means the
    # verdict is about the model that will really drive turns.
    #
    # Interactive deliberately does NOT refuse to launch: ``/model`` is the
    # in-session cure (it hands the picker's live registry Model straight to
    # ``set_model``), so a loud warning beats a dead end. print/json has no such
    # cure and is refused at its dispatch below.
    #
    # ``is_runnable`` fails OPEN when no api adapter is registered — embedders and
    # tests reach ``_async_main`` without ``register_providers`` (that runs in
    # ``main_sync``), so this stays silent for them rather than warning falsely.
    # #367 — a provider registered in ``session_start`` arrived after the launch
    # route was chosen. pi resolves the launch model at startup, before any
    # ``session_start`` (``AgentSession.bindExtensions`` fires it after
    # ``main.ts`` resolved the model), and exits 1 when the resolver finds
    # nothing; a provider registered later does not touch that launch. So the
    # refusal is for a PENDING launch only (D4: guard 2's OpenRouter-as-written
    # or an unresolved placeholder — no registered provider claimed the route),
    # judged by where the launch INPUTS land over the registry as it is now, not
    # by the model a handler may have set (round 3, D2; Codex finding 2): print
    # and json exit 1 before any request; interactive and RPC start held on
    # ``Model(id, provider)`` with ``api='unknown'``, which every turn entry
    # refuses before a request, until ``/model`` picks a model. A launch that
    # resolved to a REGISTERED provider stays on it (#367 verify round 3, B1:
    # the round-3 refusal of that launch came after its ``session_start`` had
    # already run turns on it, as pi does) even when its inputs would now land
    # on a late provider — but every LATER implicit re-resolution of those
    # inputs that lands there is held (``late_rule``: the factory, the after-
    # ``session_start`` callback, ``/agents use``, the post-login pick), since
    # aelix's rebuilds re-resolve where pi keeps the session model.
    # #344 switched instead (ADR-0249 §2.3 until its 2026-10-03 amendment).
    from .runtime_bootstrap import ambiguous_route_message

    if launch_pending:
        # #367 verify round 5 — a turn the gate refused (a handler's
        # ``trigger_turn``) finishes before the decision, so its release cannot
        # race the first prompt.
        await _finish_refused_turns(harness)
    late_rule.after_session_start()
    launch_hold = late_rule.hold_for(parsed.model, parsed.provider) if launch_pending else None
    late_route = launch_hold.reason if launch_hold is not None else None
    late_route_refusal: str | None = None
    late_route_held = False
    if launch_hold is not None:
        # Pending, so ``--api-key`` was never attached (D4): nothing to take back.
        if app_mode in ("print", "json"):
            # Refused inside the ``try`` below so its ``finally`` disposes the
            # runtime and the MCP connections as every other exit does.
            late_route_refusal = f"{launch_hold.reason} No prompt was sent."
        elif await launch_hold.apply(harness) is not None:
            # A ``model_select`` handler refused the placeholder.
            late_route_refusal = launch_hold.reason
        else:
            late_route_held = True
            # #367 verify rounds 5-6 — applied AND checked (``apply``) under
            # this launch's own turn gate (whose reason ``apply`` swaps for the
            # hold's while it runs, verify round 7), which ``apply`` leaves up
            # and which is lifted only here, once a turn a ``model_select`` handler
            # triggered has ended: a handler's ``set_model`` off the placeholder
            # is undone before the Warning says no prompt will be sent. The
            # placeholder refuses every turn from here; ``/model`` (RPC:
            # ``set_model``, or ``cycle_model`` when two or more models are
            # available) leaves it.
            harness.hold_turns(None)
            if app_mode == "rpc":
                # #371 — RPC's ``/model``: ``run_rpc_mode`` gets the model
                # registry below, so the client leaves the hold with
                # ``set_model`` (#367 verify round 1, N1 said "restart with
                # another --model" while the shipped RPC wired none).
                remedy = "No prompt will be sent for it; send set_model to select a model."
            else:
                remedy = "No prompt will be sent for it; run /model to select a model."
            print(f"Warning: {launch_hold.reason}\n         {remedy}", file=sys.stderr)
    elif launch_pending:
        # Not late: the launch route stands (D4). Put it back unless a handler
        # chose a model of its own (an extension's ``set_model`` is its
        # business, as before #367), then attach ``--api-key`` to it.
        if launch_model is not None and harness.state.model is pending_model:
            harness.state.model = launch_model
        if parsed.api_key is not None:
            _attach_api_key(api_key_provider)
        # Decided, not late: turns run from here. A handler's ``trigger_turn``
        # while the gate was up ran as a refused turn (verify round 5): its
        # message is in the conversation the first prompt carries, as a failed
        # turn's is.
        harness.hold_turns(None)

    async def _settle_late_route(rebuilt: AgentHarness, _reason: str) -> None:
        # #367 round 3, D3 — after every rebuild's ``session_start``, before any
        # turn: the factory started the rebuild held where the launch inputs land
        # on a late provider, and a handler's ``set_model`` there must not
        # release it (Codex finding 3: ``/new`` then ``hi`` reached the late
        # provider). Overwritten, through ``set_model`` like the launch's hold;
        # a ``model_select`` handler that refuses it still leaves the state on
        # the placeholder (``set_model`` assigns before it emits). Verify round
        # 4, B1: the factory's turn gate is lifted only here, once the hold is
        # re-applied (or found not owed).
        try:
            if rebuilt.turns_held is not None:
                await _finish_refused_turns(rebuilt)
            late_rule.after_session_start()
            if session_model["route"] is not None:
                # #376 — this rebuild restored its session's own model: the
                # launch inputs the hold asks about did not choose it.
                return
            hold = late_rule.hold_for(parsed.model, parsed.provider)
            if hold is None or hold.holds(rebuilt.current_model):
                return
            # Verify rounds 5-6 — the launch hold's helper, gated (the factory's
            # gate, or its own): whatever ``set_model`` or its ``model_select``
            # handlers did, nothing is sent and the rebuild ends on the placeholder.
            await hold.apply(rebuilt)
        finally:
            rebuilt.hold_turns(None)
            # #376 review round 3 — the line names the model this rebuild is on
            # now, after its ``session_start`` and any hold (``_fallback_message``).
            session_model["message"] = _fallback_message(rebuilt.current_model)
            runtime.set_model_fallback_message(session_model["message"])

    async def _after_session_start(rebuilt: AgentHarness, reason: str) -> None:
        await _settle_late_route(rebuilt, reason)
        # #413 — the start record the factory deferred (a held or pending
        # rebuild), now that the late-route decision is made: never the hold's
        # placeholder, and for a session created empty even if this
        # ``session_start`` (or ``setup``) wrote messages since — unless one of
        # them already names its model, which pi's earlier record would not
        # outrank (review round 3). Every other rebuild recorded in the factory.
        deferred = dict(start_record)
        start_record.clear()
        if deferred.get("harness") is rebuilt and deferred.get("created_empty"):
            await _record_session_start_model(rebuilt, created_empty=True)

    runtime.set_after_session_start(_after_session_start)
    if jobs_service is not None:
        # #722 — the rebuilt harness is the job service's now (only while jobs
        # are on). #612 fix round 2: bound BEFORE the rebuild's ``session_start``
        # handlers, so a job an extension starts from one runs for the session
        # that is starting; bound after them, it was refused as the ended
        # session's (fix round 1's entry check) or owned by it (before that).
        runtime.set_before_session_start(
            lambda rebuilt, reason: jobs_service.bind(rebuilt, reason=reason)
        )
        await jobs_service.bind(runtime.harness, reason="startup")
    startup_model = harness.current_model
    # #367 Codex pass 7, C-P3 — the resolver's line describes the LAUNCH ROUTE;
    # it is printed only while the harness is still on it after
    # ``session_start``. An extension that moved it there (``set_model`` onto a
    # provider it registered in ``setup()``) is where the prompt goes: "sending
    # it to OpenRouter as written" was false then, and nothing is printed (the
    # move is the extension's own action, ADR-0250 §6).
    launch_route_stands = startup_model is not None and (
        getattr(startup_model, "provider", None),
        getattr(startup_model, "id", None),
    ) == (launch_route.model.provider, launch_route.model.id)
    if (
        late_route is None
        and launch_route.warning
        and launch_route.error is None
        and launch_route_stands
    ):
        # pi prints a resolver warning before the run (``main.ts``); a custom id
        # and guard 2's "as written" are the two. stderr only — print/json
        # stdout stays byte-clean.
        label = "Note" if launch_route.kind == "guard2" else "Warning"
        print(f"{label}: {launch_route.warning}", file=sys.stderr)
    # #376 review round 3 — said about the model the run is on now, after
    # ``session_start`` and the late-route decision (``_fallback_message``), as
    # the resolver's line above is said only while its route stands.
    launch_fallback_message = _fallback_message(startup_model)
    runtime.set_model_fallback_message(launch_fallback_message)
    if launch_fallback_message and app_mode != "interactive":
        # #376 — the TUI shows it in the transcript (``run_tui``): stderr written
        # before it paints is erased by the repaint (see the #98 gate below).
        print(f"Warning: {launch_fallback_message}", file=sys.stderr)
    if launch_pending:
        # #413 — a pending launch's start record, now that the late-route
        # decision is made (it was deferred below ``launch_created_empty``). A
        # refused or held launch records nothing: it sits on the hold's
        # placeholder (print/json also keep its turn gate up). A launch the
        # decision let stand records its route, after any turn its
        # ``session_start`` triggered and the turn gate refused (unless a
        # message written since already names its model: review round 3).
        await _record_session_start_model(harness, created_empty=launch_created_empty)
        # #286 — and its start level, judged against the model it settled on.
        _settle_start_level(harness, start_level)

    # === First-run onboarding gate (#23) ===
    # Judged HERE for the same reason as the #98 gate directly above: this is
    # the first point at which ``bind_model_registry`` has replayed every
    # extension-registered provider onto ``model_registry``, so
    # ``get_available()`` can see all six auth layers. Anything earlier would
    # nag an issue-#77 user on every launch.
    offer_first_run_login = should_offer_first_run_login(
        parsed,
        app_mode,
        model_registry,
        stdin_is_tty=stdin_is_tty,
        stdout_is_tty=sys.stdout.isatty(),
        subagent_depth_value=subagent_depth(),
    )

    if (
        app_mode == "interactive"
        and startup_model is not None
        and not is_runnable(startup_model)
        # #23 — suppress ONLY in the zero-credential case the onboarding wizard
        # is about to handle. Measured: this warning is written to stderr before
        # run_tui paints, so the chrome's repaint erases it; and its "/model"
        # advice is actively wrong when ``get_available()`` is empty (the picker
        # would open onto nothing). It stays for the configured-but-typo'd user,
        # who is exactly who it was written for — narrowing on
        # ``app_mode == "interactive"`` instead would silently regress #98.
        and not offer_first_run_login
        # The late-route Warning above already said why and named /model; a
        # second one would repeat it (fix round 4: the case-clash hold printed
        # the same sentence twice above the banner).
        and not late_route_held
    ):
        # ADR-0250 — the route's own refusal (pi's ambiguity / not-found text)
        # first, as the registry stands now (after ``session_start``).
        reason = (
            resolve_route(
                parsed.model,
                parsed.provider,
                model_registry,
                default_provider,
                typed_key=parsed.api_key is not None,
            ).error
            or ambiguous_route_message(
                parsed.model, parsed.provider, model_registry, default_provider
            )
            or unsupported_message(startup_model)
        )
        print(
            f"Warning: {reason}\n         Run /model to select a working model.",
            file=sys.stderr,
        )

    def _save_implicit_trust_after_reload() -> bool:
        """Pi parity: the ``/reload`` tail at ``interactive-mode.ts:5756``.

        Threaded into ``run_tui`` as one callable rather than as three values
        (the flag, the trust verdict, the agent dir) so the TUI never has to
        know the trust vocabulary — it just reports what this returns.

        Divergence from pi, deliberate and cheap: pi also clears the flag when
        it finds the store ALREADY holds a decision, purely to skip later work.
        Here the flag is cleared only on a successful write, so that case costs
        one extra ``trust.json`` read per reload. Behaviourally identical, and
        it keeps the clearing rule to a single sentence.
        """

        nonlocal auto_trust_on_reload_cwd
        saved = maybe_save_implicit_project_trust_after_reload(
            Path(cwd),
            auto_trust_cwd=auto_trust_on_reload_cwd,
            project_trusted=project_trusted,
            store=ProjectTrustStore(get_agent_dir()),
        )
        if saved:
            auto_trust_on_reload_cwd = None
        return saved

    # #703 — headless modes say on stderr, once, when strict TLS checking is relaxed.
    relaxation_notice_off: Callable[[], None] | None = None
    startup.pop_all()  # the mode dispatch finally now owns disposal
    try:
        if late_route_refusal is not None:
            print(f"Error: {late_route_refusal}", file=sys.stderr)
            return 1
        if app_mode == "interactive":
            try:
                from aelix_coding_agent.modes import run_tui
            except ImportError as exc:
                # The [tui] extra (prompt-toolkit + rich) is not installed.
                print(
                    "Error: interactive mode requires the TUI extra. Install "
                    "with: pip install 'aelix-coding-agent[tui]' "
                    f"(missing: {exc.name}).",
                    file=sys.stderr,
                )
                return 1

            # #286 — the TUI's record of ``defaultThinkingLevel``, here, where
            # ``run_tui``'s seed made it before #286 (after ``session_start`` and
            # the late-route decision), under that seed's conditions: what a
            # TUI launch records is unchanged but where a ``session_start``
            # handler set the level or the model (ADR-0239 decision 4). The
            # level was applied above.
            await _record_tui_default_level(
                runtime.harness, default_thinking_level, restored=thinking_level_restored
            )
            # #624 (ADR-0305 D10) — the five selection controls, built by the
            # helper the RPC branch calls too. The --no-extensions listing is
            # read here, before the TUI draws, so a manifest warning cannot land
            # on its screen.
            controls = _selection_controls(
                settings_manager=settings_manager,
                cwd=cwd,
                project_trusted=project_trusted,
                runtime=runtime,
                parsed=parsed,
                skills_holder=skills_holder,
                gate=selection_apply_gate,
                mcp_manager=mcp_manager,
                extension_errors=discovered_extension_errors,
                extension_holder=extension_holder,
                mcp_launch_record=mcp_launch_record,
                mcp_inherited=mcp_inherited,
                agent_control=agent_control,
                eager_listing=True,
            )
            return await run_tui(
                runtime,
                cwd=str(Path.cwd()),
                skill_control=controls.skill,
                tool_control=controls.tool,
                extension_control=controls.extension,
                agent_control=agent_control,
                mcp_control=controls.mcp,
                prompt_file_paths=lambda: [
                    path
                    for path in (
                        parsed.system_prompt_source_path,
                        parsed.append_system_prompt_source_path,
                    )
                    if path is not None
                ],
                model_registry=model_registry,
                mcp_manager=mcp_manager,
                permission_ext=permission_ext,
                permission_posture=permission_posture,
                settings_manager=settings_manager,
                # #286 — no thinking-level signal any more: the
                # ``defaultThinkingLevel`` seed that needed #198's
                # ``thinking_level_restored`` moved out of ``run_tui`` to the
                # launch ladder above, which every mode shares.
                # #112 (pi parity) — the /reload tail that records an implicit
                # project trust once it has actually been used.
                save_implicit_trust_after_reload=_save_implicit_trust_after_reload,
                # WP-8 (Feature 1) — the SAME AuthStorage object the
                # ModelRegistry was built over (line ~680), so /login storing a
                # key is visible to model resolution immediately (no reload).
                auth_storage=auth_storage,
                # WP-8 (Feature 3) — the extensions discovered on the first
                # harness build (empty when none loaded), for /extension.
                extensions=discovered_extensions,
                # #126 — and the packs that were refused, so /extension can show
                # a rejection rather than an absence.
                extension_errors=discovered_extension_errors,
                # ADR-0196 — the /agents service (see its construction above for
                # why this is conditional rather than a plain kwarg).
                **agent_service_kwarg,
                # #722 — only while background jobs are active; absent otherwise.
                **({"jobs": jobs_service} if jobs_service is not None else {}),
                # #367 — the post-login pick is the TUI's one automatic model
                # choice; it does not land on a late provider, and a turn on the
                # held placeholder repeats the hold's reason (``LateRoute``).
                late_route=late_rule,
                # #23 — the verdict, decided above where every provider source
                # is visible. The TUI owns the flow (run_login needs the LIVE
                # dialog callables, which only exist once the chrome runs), so
                # entry.py only ever passes the boolean.
                first_run_login=offer_first_run_login,
                # #137 / ADR-0244 — this terminal is looking at a session
                # another one owns. The chrome says so and the input loop
                # refuses to drive a turn; everything that only reads still
                # works.
                read_only=session_read_only,
            )

        # The route the first turn takes, judged after ``session_start`` and the
        # late-route decision: print/json refuse what cannot run below, RPC an
        # unresolved launch (#371). #376 — a restored session model is judged
        # as itself: ``parsed`` is only the fallback it did not need.
        turn_route = (
            launch_route
            if launch_restored
            else resolve_route(
                parsed.model,
                parsed.provider,
                model_registry,
                default_provider,
                typed_key=parsed.api_key is not None,
            )
        )
        if (
            not launch_pending
            and launch_route.error is None
            and late_rule.late()
            and (turn_route.error is not None or late_rule.lands(turn_route.model))
        ):
            # #367 verify round 3, B1 — the launch resolved to a registered
            # provider and stays there; this re-resolve runs after
            # ``session_start`` and lands on (or is made ambiguous by) a
            # provider registered there, which this run does not use. Judge
            # the launch route the turn really takes.
            turn_route = launch_route
        turn_model = turn_route.model

        # #703 (ADR-0294): a request that failed on Python 3.13's strict
        # certificate check alone is sent again, and this line is all that is
        # said about it. stderr, never stdout: stdout is the answer (-p), the
        # event stream (--mode json) or the protocol (--mode rpc).
        from aelix_coding_agent.cli.tls_notice import announce_on_stderr

        relaxation_notice_off = announce_on_stderr()

        if app_mode == "rpc":
            # #371 (owner decision 2026-10-20) — a launch model given on the
            # command line (``--model``, with or without ``--provider``) that
            # does not resolve ends ``--mode rpc`` as it ends -p and --mode
            # json: their error on stderr, exit 1, before stdin is read. pi's
            # ``main.ts`` (``buildSessionOptions``) turns ``resolveCliModel``'s
            # error into an error diagnostic and exits 1 in every mode — for
            # ``--model`` only. A saved default pi cannot resolve is not an
            # error there: ``findInitialModel`` falls back to an available
            # model. So only the flags count (``parsed.provided``: a settings
            # ``defaultModel`` / ``defaultProvider`` seeded into ``parsed`` is
            # not in it, nor is an agent profile's ``model:``); a settings
            # default that does not resolve, as a pair or alone, starts RPC as
            # before, on its placeholder, which refuses each prompt until
            # ``set_model`` or ``switch_session`` moves the session (review
            # round 2; -p and json still refuse it, unchanged). Judged on the
            # launch inputs' route (the one -p's gate judges, with #367 round
            # 3's B1 fallback above), not on a model a ``session_start``
            # handler moved the session to (that is the extension's own act;
            # its turns are refused at the prompt check). "Does not resolve" is
            # the route's own error (not found, ambiguous) or a route no
            # protocol was found for (``api='unknown'`` with a provider:
            # ``--provider`` naming a provider nobody registered), which
            # ``turn_refusal`` refuses as -p's gate does — it fails open with
            # no adapter registered at all (an embedder that never ran
            # ``register_providers``). Not the #367 hold (``late_route_held``):
            # its placeholder is ``api='unknown'`` too, but a provider
            # registered while the session was starting serves its inputs, and
            # ``set_model`` leaves it. Not a launch with no model at all
            # (nothing to resolve; ``set_model`` picks one), nor a resolved
            # model whose api has no adapter (pi starts on that too): both are
            # refused at the first prompt, as before.
            cli_named_launch_model = "model" in parsed.provided or "provider" in parsed.provided
            if cli_named_launch_model and not late_route_held:
                unresolved = turn_route.error
                if (
                    unresolved is None
                    and turn_model.provider
                    and turn_model.api == "unknown"
                    and turn_refusal(turn_model) is not None
                ):
                    unresolved = ambiguous_route_message(
                        parsed.model, parsed.provider, model_registry, default_provider
                    ) or unsupported_message(turn_model)
                if unresolved is not None:
                    print(f"Error: {unresolved}", file=sys.stderr)
                    return 1
            from aelix_coding_agent.modes import run_rpc_mode

            # #371 — the registry the TUI's ``/model`` reads (extension
            # providers replayed onto it), so ``set_model``, ``cycle_model``
            # and ``get_available_models`` answer as in pi's RPC mode, and a
            # session held by #367 can leave the hold.
            # #624 (ADR-0305 D10) — the same five controls the TUI gets, served
            # as ``selections/list`` / ``selections/set``. The --no-extensions
            # listing is read at the first extension snapshot instead.
            rpc_controls = _selection_controls(
                settings_manager=settings_manager,
                cwd=cwd,
                project_trusted=project_trusted,
                runtime=runtime,
                parsed=parsed,
                skills_holder=skills_holder,
                gate=selection_apply_gate,
                mcp_manager=mcp_manager,
                extension_errors=discovered_extension_errors,
                extension_holder=extension_holder,
                mcp_launch_record=mcp_launch_record,
                mcp_inherited=mcp_inherited,
                agent_control=agent_control,
                eager_listing=False,
            )
            await run_rpc_mode(
                harness,
                model_registry=model_registry,
                runtime_host=runtime,
                harness_factory=_harness_factory,
                permission_posture=permission_posture,
                settings_manager=settings_manager,
                auth_storage=auth_storage,
                agent_service=agent_service,
                extension_errors=discovered_extension_errors,
                selections=rpc_controls.by_kind(),
                # #612 — the wake (``children/notices``) and the approval
                # back-channel's permission extension (ADR-0308).
                jobs=jobs_service,
                permissions=permission_ext,
                session_lock_errors=parsed.rpc_session_lock_nonce is not None,
            )
            return 0

        # Structural/route launch gates remain here. #416 moves auth absence
        # to the common post-input check: keyless InputHandled and a model an
        # input handler switches to must reach that seam in print/json too.
        if app_mode in ("print", "json"):
            if turn_route.error is not None:
                # ADR-0250 — pi's own refusal for an ambiguous or unknown
                # ``--model`` (``main.ts`` exits 1 on ``resolveCliModel``'s
                # error), before any request.
                print(f"Error: {turn_route.error}", file=sys.stderr)
                return 1
            if not turn_model.provider:
                print(format_no_model_selected_message(), file=sys.stderr)
                return 1
            # (a·2) #98 — provider set but nothing could name an ``api`` for it
            # (an uncatalogued models.json custom, an extension-registered
            # provider, or a plain typo). Such a provider is NON-EMPTY, so the
            # emptiness check above cannot see it and the run reached the raw
            # "No provider registered for api='unknown'" at the first turn.
            # Checked before auth: no key fixes a missing adapter. Fails OPEN
            # when no adapter is registered, so embedders keep their behaviour.
            # #367 — the harness's own model is judged too: it is the one that
            # drives the turn, and this re-resolve runs after ``session_start``,
            # so it can land on a provider registered there while the harness
            # still holds the placeholder (the late-route check above refuses
            # that case first; this keeps the gate from passing it regardless).
            unrunnable = next(
                (model for model in (turn_model, startup_model) if turn_refusal(model) is not None),
                None,
            )
            if unrunnable is not None:
                # Codex C1 — a prefix (and, F1, a named provider) two of the
                # user's providers share up to case is held unrunnable; say
                # which two, not "unknown protocol".
                reason = ambiguous_route_message(
                    parsed.model, parsed.provider, model_registry, default_provider
                ) or unsupported_message(unrunnable)
                print(f"Error: {reason}", file=sys.stderr)
                return 1

        from aelix_coding_agent.modes import run_print_mode

        return await run_print_mode(
            runtime,
            mode=to_print_output_mode(app_mode),
            messages=parsed.messages,
            initial_message=initial.initial_message,
            initial_images=initial.initial_images,
            # #240 — the same registry the auth callback resolves through, so a
            # headless turn that ended in an error can drop the ``!command``
            # credential it may have failed on. The TUI gets this through
            # ``CommandContext``; print mode has no such object.
            model_registry=model_registry,
            # #722 — only while background jobs are active; absent otherwise.
            **({"jobs": jobs_service} if jobs_service is not None else {}),
            # #123 — the parent's command inbox on stdin, or ``None`` (one call,
            # no branch: ``_async_main`` is baseline-listed).
            inbox=await _command_inbox(parsed, permission_posture, permission_ext),
        )
    finally:
        # run_print_mode already disposes the runtime, but we also dispose
        # for the rpc / early-return paths. ``_safe_dispose`` style: any
        # error here is swallowed because the run already completed.
        with contextlib.suppress(Exception):
            await runtime.dispose()
        # #719, #750 — the delegated runs' cleanup tasks that dispose started:
        # a second dispose returns at once, so this is what keeps the loop open
        # until they end or are reported (``CLEANUP_BOUND``).
        await _drain_delegation_cleanups(agents_ext)
        # #722 — the dispose's ``session_shutdown`` stopped the session's jobs;
        # this ends the liveness loop and whatever outlived that bound.
        if jobs_service is not None:
            with contextlib.suppress(Exception):
                await jobs_service.shutdown()
            jobs_activation.install_service(None)
        # Tear down MCP connections (LIFO via each connection's AsyncExitStack).
        if mcp_manager is not None:
            with contextlib.suppress(Exception):
                await mcp_manager.disconnect_all()
        # The launch is over; no child of it can still be built (D9).
        set_launch_mcp_names(None)
        set_launch_extension_off(None)
        if relaxation_notice_off is not None:
            relaxation_notice_off()


async def _drain_delegation_cleanups(agents_ext: Any) -> None:
    """Join the delegation extension's run cleanups (#719, #750); never raises.

    Duck-typed, as every touch of ``agents_ext`` here is: product-core names
    ``aelix_agents`` at one import site only (ADR-0197 §(a)).
    """

    drain = getattr(agents_ext, "drain_cleanups", None)
    if drain is None:
        return
    with contextlib.suppress(Exception):
        await drain()


def _stdout_to_devnull() -> None:
    """Point the stdout fd at devnull (issue #57 EPIPE hygiene).

    After a BrokenPipeError the text buffer may still hold undeliverable
    bytes; the interpreter's shutdown flush would re-raise into
    "Exception ignored in ... BrokenPipeError" noise (exit 120). Rewiring
    the fd makes that flush a harmless no-op. Best-effort: a stdout with
    no real fd (embedders, pytest capture) just skips.
    """

    with contextlib.suppress(Exception):
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())


def _inject_truststore() -> None:
    """Trust the OS certificate store for every TLS connection (issue #99).

    Python verifies against certifi's bundle, which by construction holds only
    public root CAs. A corporate root CA — installed system-wide, and the reason
    VS Code / Copilot (Node, OS trust store) keep working on the same network —
    is therefore invisible to aelix, and every provider request dies as an
    opaque ``APIConnectionError("Connection error.")``. ``truststore`` rebinds
    ``ssl.SSLContext``, so it must run BEFORE the first SSL context is built.

    Process-wide by design: httpx builds its context from ``ssl.create_default_
    context()``, so this ONE call covers all ~10 client construction sites (both
    SDKs, the OAuth flows, the bespoke Codex adapter) without a ``verify=``
    argument on any of them, and covers any client an extension opens too.

    CLI-entry ONLY: rebinding a stdlib class is a process-global side effect
    that a library import must never impose on an embedder — hence here beside
    :func:`register_providers` rather than at any module scope.

    Best-effort: a missing wheel, an unsupported platform, or a truststore
    backend that cannot reach the platform store must degrade to certifi (the
    previous behavior), never block launch.

    Best-effort is not the same as SILENT, and this used to be both. A bare
    ``except Exception: pass`` left "truststore is doing its job" and "truststore
    raised and we swallowed it" with identical observable state, so a user whose
    system-wide CA had gone invisible saw only an opaque TLS failure at their
    first model request — and neither they nor we could tell which half they were
    in. The outcome is now recorded for ``aelix status``. The swallowing itself is
    unchanged: launch still survives any trust-store defect.
    """

    error: BaseException | None = None
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception as exc:  # noqa: BLE001 - launch must survive any trust-store defect
        error = exc

    # Guarded separately, and deliberately last: the receipt is a diagnostic, and
    # a diagnostic that can break launch is worse than the blindness it cures.
    try:
        from aelix_ai.providers._trust_store import record_injection

        record_injection(error)
    except Exception:  # noqa: BLE001 - a receipt must never be the thing that fails
        pass


def main_sync() -> None:
    """Sync entry for ``[project.scripts] aelix = '...:main_sync'``.

    Hardens the std streams against a non-UTF-8 code page (N-3, issue #110 P7),
    trusts the OS certificate store, loads a cwd ``.env`` + registers provider
    adapters (real-turn enablement; done here rather than in :func:`_async_main`
    so tests/embedders that call ``_async_main`` directly stay side-effect-free),
    then wraps :func:`_async_main` in :func:`asyncio.run` and forwards the exit
    code.

    :func:`~aelix_coding_agent.util.stdio.harden_stdio` runs FIRST: it must
    reconfigure ``sys.stdin`` before :func:`_read_piped_stdin` performs the
    first read, and every diagnostic the later steps can emit already needs an
    encodable stdout.
    """
    ended: list[tuple[asyncio.Task[Any], int]] = []  # #712, _ctrl_c_in_an_extension
    # #124 (ADR-0323): the arguments and the environment a restart starts the
    # new aelix with, taken before ``load_dotenv`` adds the cwd ``.env``'s keys.
    from aelix_coding_agent.self_update import after_run, note_launch

    note_launch(sys.argv[1:])
    harden_stdio()
    _inject_truststore()
    load_dotenv()
    register_providers()
    try:
        exit_code, startup_frames = _run_cli(sys.argv[1:], ended)
        # Flush INSIDE the guard: if the stdout consumer vanished mid-run
        # (``aelix -p ... | head -1``), buffered bytes surface here as
        # BrokenPipeError instead of as the interpreter's noisy
        # "Exception ignored in ... BrokenPipeError" shutdown flush (which
        # forced exit code 120). Issue #57. suppress(ValueError): a stdout
        # already CLOSED (not a pipe death) has nothing left to flush —
        # exiting normally is correct (review NIT).
        with contextlib.suppress(ValueError):
            sys.stdout.flush()
    except BrokenPipeError:
        # Issue #57: stdout consumer went away. Point stdout at devnull so
        # the interpreter's shutdown flush of any still-buffered bytes
        # cannot raise again, then exit with the shell pipeline convention
        # 128+SIGPIPE. (pi's analogue: dead-terminal EPIPE → quiet
        # ``process.exit(129)``; Python pipelines conventionally use 141.)
        _stdout_to_devnull()
        sys.exit(141)
    except BaseException as exc:
        # #664 — a ``KeyboardInterrupt`` while an extension's import or
        # ``setup()`` ran: the run ends (130, 128+SIGINT) with one line naming
        # the extension instead of a traceback. #685 — a real Ctrl+C arrives as
        # ``asyncio.run``'s own ``KeyboardInterrupt`` over the main task's
        # ``CancelledError`` the loader marked; #712 — with a cancel count left
        # over (3.11, 3.12), as that ``CancelledError`` itself.
        interrupted = _ctrl_c_in_an_extension(exc, ended)
        if interrupted is not None:
            with contextlib.suppress(Exception):
                sys.stdout.flush()
            print(f"aelix: {safe_for_terminal(str(interrupted))}", file=sys.stderr)
            sys.exit(130)
        # Ctrl+C / SystemExit / crashes keep their exact semantics — but
        # flush NOW and devnull stdout on EPIPE so a dirty buffer + dead
        # pipe cannot resurface as interpreter shutdown-flush noise on
        # these exit paths either (adversarial-review LOW).
        try:
            sys.stdout.flush()
        except BrokenPipeError:
            _stdout_to_devnull()
        except Exception:
            pass
        raise
    if exit_code == 1 and startup_frames:
        sys.stderr.flush()
        sys.stderr.buffer.write(startup_frames[0])
        sys.stderr.buffer.flush()
    # #124 (ADR-0323): the TUI's "Restart now" starts the new aelix here, after
    # ``asyncio.run`` returned (the turn settled, ``session_shutdown`` run, the
    # terminal restored); POSIX does not come back from it.
    sys.exit(after_run(exit_code))


_STARTUP_LOCK_FRAMES: contextvars.ContextVar[list[bytes] | None] = contextvars.ContextVar(
    "startup_lock_frames", default=None
)


def _run_cli(
    argv: list[str], ended: list[tuple[asyncio.Task[Any], int]]
) -> tuple[int, list[bytes]]:
    frames: list[bytes] = []
    token = _STARTUP_LOCK_FRAMES.set(frames)
    try:
        return asyncio.run(_async_main_noting_a_cancel(argv, ended)), frames
    finally:
        _STARTUP_LOCK_FRAMES.reset(token)


# === #199 — delegated child sessions ======================================


def _live_session_of(host: dict[str, Any]) -> Session | None:
    """#199 — the runtime host's CURRENT session, or ``None`` before it exists.

    ``AgentSessionRuntime.session`` reads through to whichever harness the host
    holds NOW, so this follows ``/new``, ``/resume`` and ``/fork``. The
    delegation extension calls it once per spawn and keeps what it got.
    """

    runtime = host.get("runtime")
    if runtime is None:
        return None
    return runtime.session


def _live_child_exclusions(host: dict[str, Any], parsed: Args) -> tuple[str, ...]:
    """#510 — a delegated child's ``--exclude-tools``: :func:`delegated_exclusions` of the
    runtime host's CURRENT harness policy, or ``parsed.exclude_tools`` before it exists.
    """

    from aelix_coding_agent.core.tool_selection import delegated_exclusions  # noqa: PLC0415

    runtime = host.get("runtime")
    policy = getattr(runtime.harness, "tool_policy", None) if runtime is not None else None
    if not isinstance(policy, ToolPolicy):
        return tuple(dict.fromkeys(parsed.exclude_tools))
    return delegated_exclusions(policy)


def _live_model_of(host: dict[str, Any]) -> Model | None:
    """#304 — the runtime host's CURRENT model, or ``None`` before it exists.

    The model sibling of :func:`_live_session_of`, reading the same holder.
    ``AgentSessionRuntime.harness`` is the LIVE harness — replaced on ``/new``,
    ``/resume``, ``/fork`` and ``/reload`` — and ``current_model`` is a thin
    reader over ``_state.model``. Every switch writes it: ``AgentHarness.set_model``
    (``/model``, ``/agents use``, an extension's ``set_model`` and, since #415,
    RPC ``set_model`` / ``cycle_model``, which called ``set_current_model``
    before), and the direct writes that fire no hook (a pending or held launch's
    placeholder and its put-back, ``/agents use``'s rollback). So this follows
    every way the parent's model can move, including those, which never refresh
    the delegation extension's ``ExtensionContext``.

    ``None`` before the runtime exists (startup, and any embedder that never
    builds one), which leaves the extension on its ``_ctx`` fallback exactly as
    it was.
    """

    runtime = host.get("runtime")
    if runtime is None:
        return None
    return runtime.harness.current_model


def _live_thinking_of(host: dict[str, Any]) -> str | None:
    """#354 — the runtime host's CURRENT thinking level, or ``None`` before it exists.

    The thinking sibling of :func:`_live_model_of`, reading the same holder and
    for the same reason: ``/thinking`` and the launch's ``defaultThinkingLevel``
    seed write ``_state.thinking_level`` on the live harness and fire no hook the
    delegation extension sees.

    What it answers is the level the parent's own next request asks for,
    whatever last set it: ``--thinking``, an ``--agent`` profile's
    ``thinking:``, a resumed session's recorded level (#198,
    ``_seed_startup_state``, before the mode dispatch), ``/thinking``,
    ``/agents use``, an rpc ``set_thinking_level``/``cycle_thinking_level``, and
    the ``defaultThinkingLevel`` seed when nothing else set one — in every mode
    since #286 (``_seed_default_thinking_level``, also before the mode dispatch).
    A parent at ``"off"`` is one whose ladder ended at ``off`` (no default, or a
    default of ``off``, on a model that can switch reasoning off), whose model
    cannot reason, or that was set to ``off``; ``"off"`` is then genuinely what
    it runs at.

    ``None`` before the runtime exists, which leaves the extension on its live
    ``ExtensionAPI`` fallback.
    """

    runtime = host.get("runtime")
    if runtime is None:
        return None
    return runtime.harness.state.thinking_level


_CHILD_ORIGIN_TYPE = "aelix.child_origin"
"""#199 — the ``customType`` of a delegated child's FIRST session entry.

Spelled here rather than imported: product-core names the bundled extension at
one site only (``tests/cli/test_p2_import_direction.py``). The extension writes
it (``aelix_agents.child_session.CHILD_ORIGIN_TYPE``) and a test pins the two
equal."""


async def _warn_if_delegated_child(session: Session, path: str) -> Session:
    """One stderr line when a HUMAN opens a delegated child's session file (#199).

    A child file is a RECORD, not an identity a human can resume. Everything
    that bounded the child — its ``--permission-mode`` clamp, its narrowed
    tools, ``--no-agents``, the depth guard — was argv and environment, none of
    it is in the file, so ``--session <child file>`` runs it as an ordinary
    top-level session with the user's full posture. Since #610 those bounds are
    recorded in the PARENT's receipt, and only the parent's
    ``agent(action="resume")`` relaunches the child inside them (ADR-0277); a
    human opening the file by hand gets none of them, so the warning stands. A
    warning rather than a refusal: reopening one is legitimate, it just must not
    look like resuming the child. ``aelix --export`` is named because it reads
    the file and writes nothing.

    Silent inside a delegation: the child itself is launched with
    ``--session <its own file>`` — a resumed child too — and a line on its
    stderr would become part of the tail a failed delegation is diagnosed from.
    Returns ``session``, so ``_build_session``'s two call sites stay one line
    each.
    """

    if subagent_depth() > 0:
        return session
    try:
        entries = await session.get_entries()
    except Exception:  # noqa: BLE001 — a warning is never worth a startup
        return session
    first = entries[0] if entries else None
    if getattr(first, "type", None) != "custom":
        return session
    if getattr(first, "custom_type", None) != _CHILD_ORIGIN_TYPE:
        return session
    print(
        f"Warning: {path} is a delegated agent's session record; it runs here "
        "as a top-level session, without the permission clamp and tool limits "
        f"the child ran with. To read it without running it: aelix --export {path}",
        file=sys.stderr,
    )
    return session


# === Session ownership (#137, ADR-0244) =====================================


def _session_owned_message(path: str) -> str:
    """The refusal, with the three flags that get you past it.

    One string, used by the non-interactive refusal AND by the cancel arm of
    the interactive prompt, so the two can never drift into telling the user
    different things about the same situation.
    """

    return (
        "Error: this session is already open in another terminal.\n"
        f"  {path}\n"
        f"Use --fork {path} to branch it, --session <other> to pick another "
        "session, or --no-session to run without one."
    )


async def _prompt_session_owned_interactive(
    path: str, *, default_read_only: bool, holder: WriterKind = "unknown"
) -> Literal["fork", "read_only", "cancel"]:
    """D1's three-way question, on the same widget as the trust gate.

    Reuses :func:`_prompt_one_shot_select` rather than growing a second
    hand-rolled dialog: it already returns ``None`` on Esc / Ctrl-C **and**
    when the ``[tui]`` extra is missing, and both must mean cancel here for
    exactly the reason they mean deny there — "no answer" may never be read as
    consent to write into a file another terminal owns.

    The default cursor is the only thing that varies. ``--continue`` /
    ``--resume`` mean "the session I was working in here", and a fork of it is
    the honest continuation. ``--session <file>`` named *that* file, and a fork
    is a different one, so the cursor sits on the option that gives them what
    they asked for.
    """

    fork_label = "Fork and continue here (a new session file, same history)"
    read_only_label = "Open read-only (view only; this terminal cannot write)"
    cancel_label = "Cancel"
    options = (
        [read_only_label, fork_label, cancel_label]
        if default_read_only
        else [fork_label, read_only_label, cancel_label]
    )
    heading = session_lock_heading(holder, unknown="This session is already open in another terminal.")
    chosen = await _prompt_one_shot_select(
        f"{heading}\n  {path}\n",
        options,
    )
    if chosen == fork_label:
        return "fork"
    if chosen == read_only_label:
        return "read_only"
    return "cancel"


async def _resolve_session_ownership(
    session: Session,
    repo: JsonlSessionRepo,
    cwd: str,
    *,
    app_mode: AppMode,
    named_exactly: bool,
    opened_existing: bool,
    writer_kind: WriterKind = "unknown",
    rpc_nonce: str | None = None,
) -> tuple[Session, SessionWriterLock | None, bool] | None:
    """Give this terminal a session it may write to, or ``None`` to exit 1.

    Returns ``(session, lock, read_only)``. ``lock`` is ``None`` only for a
    read-only viewer and for a session with no file at all (``--no-session``).
    A *degraded* lock — a filesystem with no ``flock`` — is a real object that
    reports :attr:`SessionWriterLock.degraded`, because "nobody else has it"
    and "we could not check" are different answers and the user is told which
    one they got.

    ``opened_existing`` says the session came off disk (``--continue`` /
    ``--resume`` / ``--session``) rather than having been created by this
    process, which is the only case that has to re-read; see below.
    """

    path = session.session_file
    if path is None:
        # ``--no-session``: in-memory storage, no file, nothing to own.
        return session, None, False

    lock = SessionWriterLock(path, writer_kind=writer_kind)
    if lock.try_acquire():
        try:
            if lock.degraded:
                print(
                    "Warning: this filesystem has no file locking, so Aelix "
                    "cannot tell whether another terminal already has this "
                    "session open. Two terminals on one session lose a turn "
                    "(#137).",
                    file=sys.stderr,
                )
            if opened_existing:
                # #137 — the file was READ above and is only OWNED here, and the
                # gap between the two is exactly the handoff
                # ``DEFAULT_ACQUIRE_TIMEOUT`` exists to absorb: the other terminal
                # appends its last turn and *then* releases, on ``/new`` or
                # ``/quit``. We win the lock a few milliseconds later still
                # holding the process-local leaf from before that append, and our
                # next append reparents onto it — the other terminal's final turn
                # vanishes from the replay. That is #137 reproduced by the guard
                # meant to prevent it; review measured it end to end ("stored:
                # shared, A-final, B-next; replay: shared, B-next").
                #
                # Re-reading under the lock closes the window: past this line
                # nobody else may append. The in-session path needs no equivalent
                # — ``switch_session`` locks BEFORE ``repo.open`` — but at startup
                # three different flags resolve the session before ownership is
                # even a question, so the honest fix is one extra read of a file
                # we now own. ``cwd_override=cwd`` repeats what ``_build_session``
                # and ``_resume_session_startup`` already pass, so the reopened
                # session differs from the old one in nothing but freshness.
                session = await repo.open(
                    await session.get_metadata(), cwd_override=cwd
                )
        except BaseException:
            lock.release()
            raise
        return session, lock, False

    if lock.error is not None:
        # Not contention: the sidecar itself is unusable — a root-owned
        # ``<session>.jsonl.lock`` left by a ``sudo aelix``, a sessions
        # directory shared across accounts, a read-only mount, a symlinked
        # lock path that filelock's ``O_NOFOLLOW`` refuses. "Already open in
        # another terminal" would send the user hunting for a terminal that
        # does not exist, and what this used to do was worse: every ``OSError``
        # out of filelock was read as "this filesystem cannot lock" and the
        # session was handed over anyway, while its real owner kept appending.
        print(
            "Error: this session's lock file cannot be used.\n"
            f"  {lock.lock_path}\n"
            f"  {lock.error}\n"
            "Fix its permissions (or remove it, if no other terminal has this "
            "session open), or pick another session with --session <other>.",
            file=sys.stderr,
        )
        return None

    # Owned by a live process. D1: ask if we can, refuse if we cannot.
    if app_mode != "interactive":
        # A process that cannot ask must not choose data loss on the user's
        # behalf, and must not silently scatter session files through
        # someone's loop. Narrower than it sounds: a bare ``-p`` creates a new
        # file and never reaches this line.
        print(_session_owned_message(path), file=sys.stderr)
        if app_mode == "rpc" and rpc_nonce is not None:
            _remember_startup_lock_error(rpc_nonce, lock.lock_path)
        return None

    choice = await _prompt_session_owned_interactive(
        path, default_read_only=named_exactly, holder=session_lock_holder(lock.lock_path)
    )
    if choice == "cancel":
        print(_session_owned_message(path), file=sys.stderr)
        return None
    if choice == "read_only":
        return Session(ReadOnlySessionStorage(session.get_storage())), None, True

    # Fork and continue. ``fork_from`` publishes the whole source into a NEW
    # file under this cwd; the original stays the first terminal's. The fork is
    # then the newest file by mtime, so the next ``--continue`` here lands on
    # it — which is only true because #297 stopped the header sniff from
    # dropping a fork header over 512 bytes.
    metadata = await session.get_metadata()
    forked = await repo.fork_from(metadata, cwd)
    forked_path = forked.session_file
    if forked_path is None:  # pragma: no cover — fork_from always writes a file
        return forked, None, False
    forked_lock = SessionWriterLock(forked_path, writer_kind=writer_kind)
    if not forked_lock.try_acquire():  # pragma: no cover — a file published
        # microseconds ago. Not reachable by a user action, but the return
        # value used to be discarded outright, and "we published a file and
        # somebody already owns it" is the one shape that must never end in
        # this process writing to it anyway.
        holder = "unknown" if forked_lock.error is not None else session_lock_holder(forked_lock.lock_path)
        heading = session_lock_heading(holder, unknown=(
            "the session this fork just created is already open in another terminal:"
        ))
        print(f"Error: {heading}\n  {forked_path}", file=sys.stderr)
        return None
    try:
        print(f"Forked into a new session: {forked_path}", file=sys.stderr)
    except BaseException:
        forked_lock.release()
        raise
    return forked, forked_lock, False


def _remember_startup_lock_error(nonce: str, lock_path: str) -> None:
    from aelix_coding_agent.rpc._session_lock_errors import startup_record

    frames = _STARTUP_LOCK_FRAMES.get()
    if frames is not None:
        frames.append(startup_record(nonce, session_lock_holder(lock_path)))


def _provider_requires_model(parsed: Args, registry: Any) -> str | None:
    """#368 — pi's "--provider requires --model" usage error, or :data:`None`.

    pi ``main.ts:469-474`` @ b223082bb (0c453048b). An argv check: it reads
    ``parsed.provider``/``parsed.model`` as the user typed them and, once the
    overlay has run, as an agent profile's ``provider:``/``model:`` set them —
    no settings (pi reads them after its check, ``main.ts:497-500``), no
    credential and no extension. ``registry`` is read only for the exemption's
    case rule: the provider names ``models.json`` defines. An empty ``--provider ""`` is no provider, as
    in pi (falsy), and keeps its "No model selected." text.

    The one exemption is ADR-0250 §2.6's: a shell ``OPENROUTER_DEFAULT_MODEL``
    with ``--provider`` naming OpenRouter (any case) is let through, and
    :func:`~.runtime_bootstrap.resolve_route` step 0 decides it after the
    extensions load — both ask
    :func:`~.runtime_bootstrap.openrouter_default_named`, and only step 0 asks
    for an OpenRouter key, so a key an extension's ``setup()`` registers still
    counts (#368 verify round 1, B1).
    """

    from .runtime_bootstrap import openrouter_default_named

    if (
        parsed.provider
        and not parsed.model
        and not openrouter_default_named(parsed.provider, registry)
    ):
        return (
            f"Error: --provider requires --model (for example: --provider "
            f"{parsed.provider} --model <id>)"
        )
    return None


def _reload_keeps_its_model(seed: ReloadSeed | None) -> bool:
    """#679 — does this build run on ``seed.model`` as it is?

    Every ``/reload`` does, as pi's keeps its ``AgentSession`` and model (a
    ``set_model`` choice over ``--model``, the level put back by the runtime),
    and so does the build that puts a session back after a failed one (#663,
    ADR-0289 D3). A reload whose model is a placeholder (``api='unknown'``) does
    not: the session is held (ADR-0250 §2.11) or its launch is pending, and a
    placeholder is no model to keep — that reload resolves the launch inputs
    again, as before #679, and is held where they land late.
    """

    if seed is None or seed.model is None:
        return False
    return seed.restore or getattr(seed.model, "api", "") != "unknown"


# === #712 — a Ctrl+C that asyncio.run reports as the main task's cancel =====


async def _async_main_noting_a_cancel(
    argv: list[str], ended: list[tuple[asyncio.Task[Any], int]]
) -> int:
    """:func:`_async_main`, noting the main task's cancel count if it ends cancelled (#712).

    ``asyncio.run`` takes back the cancel its SIGINT handler made (``Task.uncancel()``)
    only after a SIGINT, and raises ``KeyboardInterrupt`` only when that brings the
    count to 0. On 3.11 and 3.12 a ``TaskGroup`` whose child fails after its body
    finished leaves the count one up (a CPython bug, fixed in 3.13; ADR-0284), so
    there a Ctrl+C ends the run in the ``CancelledError`` itself. A count lower after
    the run than here is how :func:`_ctrl_c_in_an_extension` knows it was taken back.
    """

    try:
        return await _async_main(argv)
    except asyncio.CancelledError:
        task = asyncio.current_task()
        if task is not None:
            ended.append((task, task.cancelling()))
        raise


def _ctrl_c_in_an_extension(
    exc: BaseException, ended: list[tuple[asyncio.Task[Any], int]]
) -> KeyboardInterrupt | None:
    """The extension a Ctrl+C interrupted, when *exc* is how that ended the run (#685, #712).

    A ``KeyboardInterrupt``: ``asyncio.run``'s, over the ``CancelledError`` the loader
    marked, or an extension's own ``ExtensionInterrupted``. A marked ``CancelledError``
    only when ``asyncio.run`` took a cancel back after the main task ended (*ended*),
    which it does only after a SIGINT: one an extension raised, or a cancel no Ctrl+C
    made, stays a traceback. That assumes nothing else calls ``uncancel()`` on the main
    task once it ended; none was found in the stdlib, anyio or this repo.
    """

    if isinstance(exc, KeyboardInterrupt) or (
        isinstance(exc, asyncio.CancelledError)
        and any(task.cancelling() < count for task, count in ended)
    ):
        return interrupted_extension(exc)
    return None


def _tool_options_for(app_mode: str | None) -> dict[str, dict[str, Any]]:
    """:func:`_tool_options_from_env`, plus what the ``bash`` tool learns of its host (#760, ADR-0297).

    ``background_host`` is fail-closed (Codex #14): true for the TUI, ``-p``,
    json and RPC — and so ACP, which drives aelix over it (#612, owner Q4) —
    and an unknown mode offers nothing.
    ``unattended`` is true unless a person watches the run (the TUI): there a
    background command gets no default time limit (owner OQ-B, 2026-11-10).
    Both are read through the bash tool only while background jobs are on, on
    the first harness and on every rebuilt one alike.
    """

    options: dict[str, dict[str, Any]] = dict(_tool_options_from_env())
    options["bash"] = {
        **options.get("bash", {}),
        "background_host": lambda: app_mode in ("interactive", "print", "json", "rpc"),
        "unattended": lambda: app_mode != "interactive",
    }
    return options


def _with_bash_kind(service: Any) -> Any:
    """Register background ``bash``'s job kind on ``service``, and hand it back (#760, ADR-0297).

    Called once, inside the CLI's ``if jobs_activation.is_active():`` block, so
    the kind exists only while background jobs are on, before any harness is
    bound — a restart's reconciliation reads the kind's restored jobs.
    """

    from aelix_coding_agent.tools.bash_background import register

    register(service)
    return service


def _latch_jobs_switch(settings_manager: Any) -> bool:
    """#778 — read the GLOBAL ``backgroundJobs.enabled`` once, as soon as the settings exist.

    Before the trust-vote extension load, so that no extension's ``setup()`` sees
    the gate on in a launch the setting switched off (#778 fix round 1); the
    service condition then reads ``is_active()``. A warning goes to stderr.
    """

    from aelix_coding_agent.jobs import activation

    return activation.enabled_at_start(
        settings_manager, warn=lambda text: print(f"Warning: {text}", file=sys.stderr)
    )


class _ProfileWarning(str):
    """A D13 launch warning about the identity's ``agents:``, not about a settings file.

    Printed ``Warning: agent profile …``, the family of ``--agent``'s ``Notice:
    agent profile:`` lines, where a settings problem is ``Warning: settings: …``
    (ADR-0304 D13). Defined here, at the end, so no line the docs cite moves.
    """


def _unknown_listed_warning(identity: str, name: str) -> _ProfileWarning:
    return _ProfileWarning(
        f"agent profile {identity!r}: agents: names {name!r}, which no agent profile found here has"
    )


def _warning_kind(problem: str) -> str:
    """The word after ``Warning:`` for one launch problem: a profile's own, or ``settings:``."""

    return "" if isinstance(problem, _ProfileWarning) else "settings: "


@dataclasses.dataclass(frozen=True)
class SelectionControls:
    """The selection controls one launch serves (#624, ADR-0305 D10).

    The TUI's panels and RPC's ``selections/*`` take the SAME objects, built by
    :func:`_selection_controls`; a process runs one of the two branches.
    """

    skill: SkillControl
    tool: ToolControl
    extension: ExtensionControl
    agent: Any
    """``build_agent_control``'s object, built before the branch for every mode
    (ADR-0304 D14); ``None`` without an agent profile service."""
    mcp: Any
    """``core/mcp_selection.McpControl``: ``mcp.json``'s ``enabled`` (ADR-0305 D11)."""

    def by_kind(self) -> dict[str, Any]:
        """``kind -> control`` for ``RpcControlPlane(selections=...)``."""

        controls: dict[str, Any] = {
            "skill": self.skill,
            "tool": self.tool,
            "extension": self.extension,
            "mcp": self.mcp,
        }
        if self.agent is not None:
            controls["agent"] = self.agent
        return controls


def _selection_controls(
    *,
    settings_manager: SettingsManager,
    cwd: str,
    project_trusted: bool,
    runtime: Any,
    parsed: Args,
    skills_holder: dict[str, Any],
    gate: ApplyGate,
    mcp_manager: Any,
    extension_errors: list[Any],
    extension_holder: dict[str, Any],
    mcp_launch_record: McpLaunch,
    mcp_inherited: Any,
    agent_control: Any,
    eager_listing: bool,
) -> SelectionControls:
    """Build the skill, tool, extension and mcp controls; take the agent one (#624).

    What the TUI branch built inline before #624 (#511, #510, #25), moved here
    word for word so the RPC branch builds the same objects. Under
    ``--no-extensions`` the extension carriers discovery would find are listed
    (locked off): *eager_listing* reads them now (the TUI, before it draws),
    else at the first extension snapshot, once (RPC). Defined at the end of the
    file, so no line the docs cite moves.
    """

    from aelix_coding_agent.core.mcp_selection import build_mcp_control  # noqa: PLC0415
    from aelix_coding_agent.core.mcp_servers import runtime_statuses  # noqa: PLC0415

    global_base, project_base = _settings_bases(settings_manager, cwd)

    def _selection() -> ResourceSelection:
        return ResourceSelection(
            settings_manager,
            global_base=global_base,
            project_base=project_base,
            project_trusted=project_trusted,
        )

    # #511 (ADR-0279) — /skill's panel: the shared selection service over the
    # held SettingsManager, and the skills kind over the holder the factory
    # reads, reaching whichever harness is live.
    skill_control = SkillControl(
        selection=_selection(),
        kind=SkillKind(
            holder=skills_holder,
            harness=lambda: runtime.harness,
            cwd=cwd,
            project_trusted=project_trusted,
            project_skills_dir=str(Path(cwd) / CONFIG_DIR_NAME / "skills"),
            no_skills=lambda: bool(parsed.no_skills),
            skill_commands_enabled=settings_manager.get_enable_skill_commands,
            gate=gate,
        ),
    )
    # #510 (ADR-0283) — /tool's panel: the same service over the
    # ``defaultTools`` lists, and the tools kind over the live harness (its
    # registry, the tools its policy excluded and its locks), the MCP servers
    # #512 names the state of, and the extensions that did not load.
    tool_control = ToolControl(
        selection=_selection(),
        kind=ToolKind(
            harness=lambda: runtime.harness,
            gate=gate,
            mcp_statuses=lambda: runtime_statuses(mcp_manager),
            extension_errors=lambda: list(extension_errors),
            # #25 — an extension the settings turn off: one locked placeholder
            # in its own group, pointing at /extension; and the tier of one
            # whose name another shares, on its title.
            extra_rows=lambda: tool_rows(extension_holder.get("inventory")),
            extension_tiers=lambda: tool_group_tiers(extension_holder.get("inventory")),
        ),
    )
    # #25 (ADR-0284) — /extension's Installed tab: the same service over the
    # ``extensions`` lists, and the extensions kind over the latest committed
    # build's inventory. Under ``--no-extensions`` nothing was discovered; the
    # carriers discovery would find are listed (locked off).
    listed: list[Any] = []

    def _listing() -> Any:
        if not parsed.no_extensions:
            return None
        if not listed:
            listed.append(
                listing_inventory(
                    discover_extension_records(
                        [],
                        cwd=Path(cwd),
                        agent_dir=Path(get_agent_dir()),
                        no_project_local=not project_trusted,
                        trusted_ep_dists=frozenset(parsed.trust_extension_paths),
                    )
                )
            )
        return listed[0]

    if eager_listing:
        _listing()
    extension_control = ExtensionControl(
        selection=_selection(),
        kind=ExtensionKind(
            inventory=lambda: extension_holder.get("inventory"),
            harness=lambda: runtime.harness,
            gate=gate,
            mcp_statuses=lambda: runtime_statuses(mcp_manager),
            mcp_launch=lambda: mcp_launch_record,
            cwd=cwd,
            project_trusted=project_trusted,
            agent_dir=str(get_agent_dir()),
            listing=_listing,
            last_reload_failure=lambda: extension_holder.get("reload_failure"),
        ),
        holder=extension_holder,
        launch=mcp_launch_record,
    )
    # #624 (ADR-0305 D11-D16) — /mcp's panel and RPC kind ``mcp``: ``enabled``
    # in the mcp.json a launch here reads, against what this launch started.
    mcp_control = build_mcp_control(
        cwd=cwd,
        agent_dir=str(get_agent_dir()),
        project_trusted=project_trusted,
        settings_manager=settings_manager,
        mcp_manager=mcp_manager,
        launch_record=mcp_launch_record,
        inherited=mcp_inherited,
    )
    return SelectionControls(
        skill_control, tool_control, extension_control, agent_control, mcp_control
    )


def _bundled_load_error(name: str, exc: BaseException) -> Any:
    """A bundled extension whose import failed, as a load error (#797).

    The ``agent`` and ``status`` tools come from packages imported here with a
    guard, so a missing dependency costs the tool and not the launch. The guard
    printed one warning to stderr, which an RPC host (Aelix Studio, ACP) need
    not show anyone: the tool was simply missing. As a load error it is also in
    ``/extension`` and RPC ``resources/list``'s ``extensionErrors``, the list a
    host already reads for packs that did not load.

    Its text has each lone surrogate replaced by U+FFFD (``jobs.notice.utf8_safe``):
    an ``ImportError`` can name a path the file system gave as one, and the RPC
    reply that carries it is written as UTF-8 (Codex review of #797, H1:
    ``resources/list`` and ``selections/list`` went unanswered).
    """

    from aelix_coding_agent.extensions.loader import ExtensionLoadError
    from aelix_coding_agent.jobs.notice import utf8_safe

    return ExtensionLoadError(
        path=f"{name} (bundled)",
        error=utf8_safe(f"{type(exc).__name__}: {exc}"),
        verify_applies=False,
        bundled=True,
    )


__all__ = [
    "AppMode",
    "_async_main",
    "_inject_truststore",
    "main_sync",
    "resolve_app_mode",
    "to_print_output_mode",
]


def _live_harness_of(host: dict[str, Any]) -> AgentHarness | None:
    runtime: AgentSessionRuntime | None = host.get("runtime")
    return runtime.harness if runtime is not None else None


async def _help_version_or_update(parsed: Args, argv: list[str]) -> int | None:
    """``--help``, ``--version`` or ``--update``: the exit status; ``None`` for a run.

    #124 (ADR-0323): ``--update`` is read from the raw arguments before ``--``
    (the parser keeps an unknown ``--flag`` as an extension's). It runs alone:
    with anything but ``--offline`` it is a usage error (``self_update.run_cli``).
    It runs here, on the main thread, holding the loop (nothing else runs yet):
    in a worker thread a Ctrl+C reached only the loop, which cancelled this
    task while the worker went on and could still start the installer, and the
    run ended in a 51-line traceback (round 1, F1 and X2). ``run_cli`` puts
    Python's own SIGINT handler in place of the loop's for its length.
    """

    if parsed.help:
        print_help()
        return 0
    if parsed.version:
        print(VERSION)
        return 0
    options = argv[: argv.index("--")] if "--" in argv else argv
    if "--update" not in options:
        return None
    from aelix_coding_agent.self_update import run_cli

    return run_cli(argv)
