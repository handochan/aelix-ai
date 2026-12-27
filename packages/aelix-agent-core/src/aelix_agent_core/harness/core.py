"""AgentHarness — the hook-aware layer above the low-level agent loop.

Architecture (Phase 1.2):

- :class:`AgentHarness` owns a :class:`~aelix_agent_core.harness.hooks.HookBus`, a
  shared :class:`~aelix_coding_agent.extensions.api._ExtensionRuntime`, and an
  :class:`AgentState`. It calls :func:`agent_loop` with its own callback
  bridges that translate ``before_tool_call`` / ``after_tool_call`` /
  ``transform_context`` into hook emits.
- The Phase 1.1 :class:`~aelix_agent_core.agent.Agent` stays as-is. Direct callers
  of :func:`agent_loop` still get the original callback path without any
  hook overhead.

The callback↔hook bridge respects D.1.5: the dict reference passed in
``BeforeToolCallContext.args`` is the same dict that flows into the
:class:`~aelix_agent_core.harness.hooks.ToolCallHookEvent`. Mutations made by a hook
handler are therefore visible to ``tool.execute`` and to the
``after_tool_call`` callback chain.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, assert_never

from aelix_ai.api_registry import reset_api_providers
from aelix_ai.messages import (
    AssistantMessage,
    ImageContent,
    TextContent,
    ToolResultMessage,
    UserMessage,
)
from aelix_ai.streaming import (
    AssistantErrorEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    Model,
    ProviderResponse,
    SimpleStreamOptions,
    StreamFn,
    stream_simple,
)
from aelix_ai.streaming import (
    Context as LlmContext,
)
from aelix_ai.utils.overflow import ClassifiedErrorText, RetryVerdict

from aelix_agent_core.agent import AgentListener
from aelix_agent_core.default_convert import default_convert_to_llm
from aelix_agent_core.harness._input_observation import (
    InputObservation,
    call_with_input_origin,
    is_base_method,
    take_input_origin,
)
from aelix_agent_core.harness.hooks import (
    AbortHookEvent,
    AfterProviderResponseHookEvent,
    AgentEndHookEvent,
    AgentStartHookEvent,
    BeforeAgentStartHookEvent,
    BeforeAgentStartResult,
    BeforeProviderPayloadHookEvent,
    BeforeProviderPayloadResult,
    BeforeProviderRequestHookEvent,
    BeforeProviderRequestResult,
    ContextHookEvent,
    ContextResult,
    HookBus,
    HookEvent,
    InputHandled,
    InputHookEvent,
    InputTransform,
    InputWithdrawnHookEvent,
    MessageEndHookEvent,
    MessageStartHookEvent,
    MessageUpdateHookEvent,
    ModelSelectHookEvent,
    QueueUpdateHookEvent,
    ResourcesDiscoverHookEvent,
    ResourcesDiscoverResult,
    ResourcesUpdateHookEvent,
    SavePointHookEvent,
    SessionBeforeCompactHookEvent,
    SessionBeforeCompactResult,
    SessionBeforeTreeHookEvent,
    SessionBeforeTreeResult,
    SessionCompactHookEvent,
    SessionShutdownHookEvent,
    SessionStartHookEvent,
    SessionTreeHookEvent,
    SettledHookEvent,
    ThinkingLevelSelectHookEvent,
    ToolCallResult,
    ToolExecutionEndHookEvent,
    ToolExecutionStartHookEvent,
    ToolExecutionUpdateHookEvent,
    ToolResultPatch,
    TurnEndHookEvent,
    TurnStartHookEvent,
    make_tool_call_event,
    make_tool_result_event,
)
from aelix_agent_core.harness.inbox import (
    NOTICE_DRAIN_BUDGET,
    NOTICE_ID_KEY,
    Notice,
    NoticeChange,
    NoticeInbox,
    PromptNoticesResult,
    cut_utf8,
    is_notice_details,
    notice_entry_id,
)
from aelix_agent_core.harness.tool_policy import ToolPolicy
from aelix_agent_core.loop import _occurrence_sink, _OccurrenceSink, agent_loop
from aelix_agent_core.session.jsonl_storage import JsonlSessionStorage
from aelix_agent_core.session.transcript import ROLES, MessageAppendError, StoredMessage
from aelix_agent_core.types import (
    AfterToolCallContext,
    AfterToolCallResult,
    AgentContext,
    AgentEndEvent,
    AgentEvent,
    AgentLoopConfig,
    AgentMessage,
    AgentState,
    AgentTool,
    BeforeToolCallContext,
    BeforeToolCallResult,
    ConvertToLlmFn,
    InputWithdrawnEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    QueueMode,
    ToolExecutionMode,
    TurnEndEvent,
)

if TYPE_CHECKING:
    # Imported at type-check time only to break the harness↔extensions
    # runtime import cycle (D.1.9). The concrete classes are resolved via
    # local imports inside :class:`AgentHarness.__init__` and
    # :meth:`AgentHarness._make_context`.
    from aelix_ai.settings import SettingsManager
    from aelix_coding_agent.extensions.api import (
        Extension,
        ExtensionContext,
        _ExtensionRuntime,
    )

    from aelix_agent_core.session import Session
    from aelix_agent_core.session.compaction import CompactResult


_log = logging.getLogger(__name__)

AgentHarnessPhase = Literal["idle", "turn", "compaction", "branch_summary"]
"""Sprint 4b (Phase 2.2.2 — ADR-0023): Phase Literal expanded.

Pi ``types.ts:262`` defines 5 values; Pi's ``"retry"`` is declared-but-unused
at SHA ``734e08e``, so Aelix omits it (P-15 — Aelix-additive omission tracked
in ADR-0023 §"Aelix-additive divergences"). The four shipped values mirror
Pi's transitions exactly:

- ``"idle"`` — no work in flight; prompt / steer / follow_up / compact /
  navigate_tree all legal.
- ``"turn"`` — :meth:`AgentHarness.prompt` is running: from its entry to its
  return, including every re-run, the retry backoff and the closing overflow /
  threshold checks (#334 — before it the phase went idle when each run ended,
  while the prompt still had its tail to do).
- ``"compaction"`` — :meth:`AgentHarness.compact` is running, called either
  on an idle harness or from inside a prompt's tail; in the second case the
  phase goes back to ``"turn"``, not ``"idle"``, when it ends (#334).
- ``"branch_summary"`` — :meth:`AgentHarness.navigate_tree` is running.

All four method paths guard with ``raise AgentHarnessError("busy", ...)`` when
the phase is anything other than ``"idle"`` — except the prompt's own tail
compaction, which nests under the prompt's claim (ADR-0023, #334 amendment).
"""
HarnessListener = AgentListener  # type alias — same shape as AgentListener


class AgentHarnessError(Exception):
    """Errors surfaced by the harness itself.

    Sprint 6a (Phase 4.1, ADR-0035 Accepted) — 10-code taxonomy:

    - **Pi-parity (9)** — ``busy``, ``invalid_state``, ``invalid_argument``,
      ``session``, ``hook``, ``auth``, ``compaction``, ``branch_summary``,
      ``unknown``.
    - **Aelix-additive (1)** — ``aborted`` (Pi has no ``aborted`` harness
      code at SHA 734e08e; Aelix raises this from ``abort()``).

    See ADR-0035 §"Code taxonomy" and ADR-0046 §"AgentHarnessError"
    for the full audit. The ``"auth"`` code lands Sprint 6a and is
    raised by ``_make_stream_fn`` when ``get_api_key_and_headers``
    fails OR the adapter rejects an OAuth token (P-42b) - not for a
    callback failure that carries a ``retry_reason`` (#379), which is
    retried instead, nor for one inside a retry sequence, which ends the
    turn as a non-retryable error message (#379 review round 2).
    """

    def __init__(
        self,
        code: Literal[
            "busy",
            "invalid_state",
            "invalid_argument",
            "session",
            "hook",
            "auth",
            "compaction",
            "branch_summary",
            "unknown",
            "aborted",
        ],
        message: str,
    ) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class AgentHarnessOptions:
    """Constructor options for :class:`AgentHarness`.

    Per D.1.7, ``runtime`` may be supplied (typically from
    ``load_extensions(...).runtime``) so the same runtime instance shared by
    every extension also drives this harness's action bindings. When ``None``
    the harness creates an empty runtime.
    """

    model: Model = field(default_factory=Model)
    extensions: list[Extension] = field(default_factory=list)
    tools: list[AgentTool] = field(default_factory=list)
    system_prompt: str = ""
    # Sprint 6h₇a (Phase 5a-iii-α, ADR-0090, §D): minimal text-only port
    # of Pi ``--append-system-prompt`` (Pi `args.ts:101` accumulates,
    # Pi `agent-session.ts:_rebuildSystemPrompt` joins). Aelix joins
    # ONCE in :class:`AgentHarness.__init__` (Aelix has no reload trigger
    # for append-system-prompt in 6h₇a scope, so init-time placement is
    # semantically equivalent for the supported lifecycle). NO ``@file``
    # resolution / NO auto-discovery — those land with ResourceLoader.
    append_system_prompt: list[str] = field(default_factory=list)
    # Issue #120 — the seam that keeps the prompt's tool list true after the
    # active set changes. Given the tools that are active NOW, return the WHOLE
    # system prompt to install (base + whatever the product layer appends).
    #
    # WHY IT LIVES HERE AT ALL. Pi keeps both halves in one class: its
    # ``AgentSession`` owns the tool registry AND ``_rebuildSystemPrompt``, and
    # every registry mutation funnels through ``setActiveToolsByName``, which
    # rebuilds (``agent-session.ts:928-943``, and ``_refreshToolRegistry``
    # ``:2553`` ends by calling it). Aelix split those: the registry landed in
    # this kernel while the prompt text stayed in ``aelix_coding_agent``. A
    # callback is the join — the kernel never learns what a prompt says, and
    # the product layer never learns when the registry changed.
    #
    # ``None`` disables the rebuild entirely, which is the correct state for a
    # bare-loop / SDK caller that supplied a fixed ``system_prompt``, and for
    # ``--system-prompt`` (the product layer simply returns the user's text
    # unchanged — pi's ``customPrompt`` branch ignores ``selectedTools`` too).
    #
    # It returns the COMPLETE prompt rather than a base for this class to
    # re-join, deliberately: ``append_system_prompt`` is not the only thing the
    # product layer appends (``/agents use`` recomputes the skills catalog and
    # the ``AGENTS.md`` chunk from live state), so a kernel-side re-join would
    # silently revert those. One composition site, in the layer that owns it.
    system_prompt_rebuilder: Callable[[list[AgentTool]], str] | None = None
    initial_messages: list[AgentMessage] = field(default_factory=list)
    convert_to_llm: ConvertToLlmFn | None = None
    transform_context: Callable[[list[AgentMessage], Any], list[AgentMessage] | Awaitable[list[AgentMessage]]] | None = None
    get_api_key: Callable[[str], Awaitable[str | None] | str | None] | None = None
    steering_mode: QueueMode = "one-at-a-time"
    follow_up_mode: QueueMode = "one-at-a-time"
    stream_fn: StreamFn | None = None
    after_tool_call: Callable[..., Any] | None = None
    runtime: _ExtensionRuntime | None = None
    cwd: str = "."

    # === F-6 placeholders (Pi parity with AgentHarnessOptions) ===
    # Pi line citations are relative to SHA 734e08edf82ff315bc3d96472a6ebfa69a1d8016.
    # Sprint 3b wires 4 of the 7 placeholders into AgentState; the remaining 3
    # stay inert until owning ADRs land (Phase 2.2 / Phase 4).
    # Sprint 4a (ADR-0022): narrowed from ``Any | None`` to ``Session | None``.
    # Pi parity: ``AgentHarnessOptions.session`` (``types.ts:790``). When ``None``
    # the harness operates in the Aelix-additive backward-compat fallback path
    # (no append-on-message_end; flush dispatcher drops with debug log).
    session: Session | None = None  # Pi: types.ts:790
    env: dict[str, str] | None = None  # Phase 4 / Phase 2.2 deferred — ExecutionEnv ADR TBD. Pi: types.ts:562
    # Sprint 3b wired: resources is now dict[str, Any] (Pi type fix — see spec §D)
    # and flows into AgentState.resources at __init__ time.
    resources: dict[str, Any] | None = None  # Sprint 3b wired — flows into AgentState.resources. Pi: types.ts:565
    thinking_level: str | None = None  # Sprint 3b wired — flows into AgentState.thinking_level. Pi: types.ts:~576
    active_tool_names: list[str] | None = None  # Sprint 3b wired — flows via F-9 validator path. Pi: types.ts:~577
    # #510 (ADR-0283) — the run's tool rules: what may be registered and what may
    # be active. Every registry and active-set write goes through
    # :meth:`AgentHarness._commit_tools`, which applies it. ``None`` allows
    # everything, which is what an SDK caller and every test that builds a
    # harness directly get.
    tool_policy: ToolPolicy | None = None
    # #722 (ADR-0293) — the notice inbox (:mod:`aelix_agent_core.harness.inbox`).
    # Off by default, and then it is not there: posting a notice and
    # :meth:`AgentHarness.prompt_notices` raise, the readers answer empty, and
    # every boundary drains exactly the queues it drained before #722. The host
    # that delivers background results turns it on (product-core, only while
    # its background jobs are active).
    notice_inbox: bool = False
    # Phase 4 / Phase 2.2 deferred — ADR-0038 provider. Pi: types.ts:~571. A raise
    # fails the turn as AgentHarnessError("auth"), unless the exception carries a
    # non-empty str ``retry_reason`` (#379, ADR-0251 §4): that one becomes an error
    # assistant message the auto-retry loop retries (pi ``lazyStream``). Inside a
    # retry sequence any other raise ends the turn as a non-retryable error
    # message instead, so the sequence closes (ADR-0251 §12.5).
    get_api_key_and_headers: Callable[..., Any] | None = None
    stream_options: dict[str, Any] | None = None  # Sprint 3b wired — flows into AgentState.stream_options. Pi: types.ts:~574

    # === Sprint 3c (Phase 2.1.3) — parallel tool execution ===
    # Pi parity (types.ts:226-232): default "parallel". A single tool with
    # ``execution_mode == "sequential"`` downgrades the whole batch to
    # sequential at the loop dispatcher (agent-loop.ts:380-387).
    tool_execution: ToolExecutionMode = "parallel"

    # === Sprint 4b (Phase 2.2.2) — Aelix-additive test-only seams ===
    # Per P-14 (W1 finding), Aelix does NOT add Pi-divergent summarizer
    # callbacks to the public surface. These two underscore-prefixed fields
    # are explicit test-only seams documented in ADR-0023 §"Aelix-additive
    # divergences" — production callers MUST leave them as ``None`` and rely
    # on ``get_api_key_and_headers`` per Pi parity.
    _summarizer_override: Any | None = None
    _branch_summarizer_override: Any | None = None
    settings_manager: SettingsManager | None = None

    # === Issue #5 (Lane C) — Project Trust extension surface ===
    # Resolved project-trust state for the active ``cwd``; surfaced to
    # extensions via ``ctx.is_project_trusted()`` (Pi ``isProjectTrusted``,
    # ``extensions/types.ts:318``). Defaults to ``True`` (Pi pre-bind default
    # ``runner.ts:273`` ``() => true``); the coding-agent threads the resolved
    # decision in from :func:`resolve_project_trusted`.
    project_trusted: bool = True


# === Sprint 4a — pending session writes (Pi: agent-harness.ts:414-432 + 459-481) ===
#
# Pi defers state mutations that happen DURING a turn (set_model, set_thinking_level,
# append_message) onto a per-harness ``pendingSessionWrites`` queue. The queue is
# drained when the turn ends. The DRAIN's failure handling diverges from Pi on
# purpose — ``flush_pending_session_writes`` below, and ADR-0245 (issue #301).
# **P-11 LOAD-BEARING REVERSAL (Sprint 4a):** Sprint 3b W4 MAJOR-1 introduced a
# ``PendingActiveToolsChangeWrite`` variant claiming Pi pushes an active-set
# change onto ``pendingSessionWrites``. **Verified at SHA 734e08e**: Pi
# ``setActiveTools`` (``agent-harness.ts:875-882``) does NOT push to the
# queue — it only validates and assigns. Pi ``flushPendingSessionWrites``
# (``agent-harness.ts:459-481``) has NO ``active_tools_change`` case. The
# variant has been **deleted** + the push site in ``set_active_tools`` has
# been removed. The active-set is a per-process runtime concept in Pi —
# restoration is via ``options.activeToolNames`` on harness construction,
# not session replay. See ADR-0022 §"Removed claims".
#
# **P-12:** Pi pending union is 8 dispatcher arms but only 3 push sites
# exist (message / model_change / thinking_level_change). Sprint 4a ships
# 8 dispatcher arms for defensive completeness; only 3 push sites exist
# (matching Pi exactly). The 5 unreachable arms are tested via synthetic
# injection in ``test_session_pending_writes_integration.py``.


@dataclass(frozen=True)
class PendingMessageWrite:
    """Pi push site: ``agent-harness.ts:674`` (``appendMessage`` during turn)."""

    message: AgentMessage
    type: Literal["message"] = "message"


@dataclass(frozen=True)
class PendingModelChangeWrite:
    """Pi push site: ``agent-harness.ts:851`` (``setModel`` during turn)."""

    provider: str
    model_id: str
    type: Literal["model_change"] = "model_change"


@dataclass(frozen=True)
class PendingThinkingLevelChangeWrite:
    """Pi push site: ``agent-harness.ts:866`` (``setThinkingLevel`` during turn)."""

    thinking_level: str
    type: Literal["thinking_level_change"] = "thinking_level_change"


@dataclass(frozen=True)
class PendingCustomWrite:
    """Defensive flush arm — Pi has no push site for ``custom`` at this SHA.

    The variant exists so the 8-arm dispatcher in
    ``_apply_pending_session_write`` matches Pi
    ``agent-harness.ts:459-481`` exactly. Future Pi versions or
    Aelix-additive callers may inject one via the queue directly.
    """

    custom_type: str
    data: Any | None = None
    type: Literal["custom"] = "custom"


@dataclass(frozen=True)
class PendingCustomMessageWrite:
    """Defensive flush arm — Pi has no push site for ``custom_message``."""

    custom_type: str
    content: Any = None
    display: bool = True
    details: Any | None = None
    type: Literal["custom_message"] = "custom_message"


@dataclass(frozen=True)
class PendingLabelWrite:
    """Defensive flush arm — Pi has no push site for ``label``."""

    target_id: str
    label: str | None = None
    type: Literal["label"] = "label"


@dataclass(frozen=True)
class PendingSessionInfoWrite:
    """Defensive flush arm — Pi has no push site for ``session_info``."""

    name: str | None = None
    type: Literal["session_info"] = "session_info"


@dataclass(frozen=True)
class PendingLeafWrite:
    """Defensive flush arm — Pi has no push site for ``leaf``."""

    target_id: str | None = None
    type: Literal["leaf"] = "leaf"


PendingSessionWrite = (
    PendingMessageWrite
    | PendingModelChangeWrite
    | PendingThinkingLevelChangeWrite
    | PendingCustomWrite
    | PendingCustomMessageWrite
    | PendingLabelWrite
    | PendingSessionInfoWrite
    | PendingLeafWrite
)


@dataclass(frozen=True)
class NavigateTreeOptions:
    """Pi ``NavigateTreeOptions`` (``types.ts:269-273``, Sprint 4b §C).

    Mirrors Pi exactly. All four fields are optional; the caller's call site
    typically provides ``summarize=True`` + ``custom_instructions=...``.
    """

    summarize: bool = False
    custom_instructions: str | None = None
    replace_instructions: bool = False
    label: str | None = None


@dataclass(frozen=True)
class NavigateTreeResult:
    """Pi ``NavigateTreeResult`` (``types.ts:269-273``, Sprint 4b §C).

    ``cancelled=True`` is returned when either the ``session_before_tree``
    hook handler short-circuited via ``SessionBeforeTreeResult(cancel=True)``
    OR ``target_id is None`` and there is nothing to navigate to.
    """

    cancelled: bool
    editor_text: str | None = None
    summary_entry: Any | None = None


@dataclass
class _TurnState:
    """Per-turn snapshot of state values resolved before ``_run`` (F-10).

    The harness rebuilds this on every :meth:`AgentHarness.prompt` call so that
    state mutations made by ``before_agent_start`` (e.g. chained system prompt)
    do not leak into subsequent turns. Outside of a turn, callers fall back to
    the long-lived ``self._state``.

    Sprint 4b (ADR-0025 §"Pending extensions") extends the snapshot with
    ``messages`` + ``session_id`` per ADR-0022 §"Sprint 4a → 4b transition
    plan". When :class:`Session` is attached the harness derives
    ``messages`` from ``session.build_context().messages`` at turn start;
    otherwise it copies ``state.messages`` (in-memory primary, backward
    compat per ADR-0022 §"Aelix-additive divergences" item 3).

    Sprint 6a (ADR-0045) — ``stream_options`` snapshot lands here so the
    ``_make_stream_fn`` closure can clone it per provider call without
    racing the live ``state.stream_options`` setter.
    """

    system_prompt: str
    model: Model
    messages: list[AgentMessage] = field(default_factory=list)
    session_id: str | None = None
    stream_options: dict[str, Any] = field(default_factory=dict)


@dataclass
class _UnansweredInputs:
    """One prompt's input the model has not answered yet (#654, ADR-0286).

    Lives from just before the prompt's first ``_run`` to the end of the prompt,
    unless a compaction inside it ends it first: the summary may hold this input
    by then, and the path behind it cannot be moved. ``committed`` pairs each
    input ``message_end`` committed, as queued and as stored, and empties when an
    answer commits. ``safe_leaf`` is the session entry to return to.
    """

    prompt: AgentMessage
    drained: list[AgentMessage]
    injected: list[AgentMessage]
    safe_leaf: str | None
    committed: list[tuple[AgentMessage, AgentMessage]] = field(default_factory=list)


@dataclass(frozen=True)
class TranscriptOutcome:
    status: Literal["stored", "storageOnly", "notStored", "unknown"]
    stored: StoredMessage | None = None
    replaced: bool = False


class _TranscriptListener:
    def __init__(
        self, callback: Callable[[Any, str | None, TranscriptOutcome | None], None]
    ) -> None:
        self.callback = callback

    def __call__(self, event: Any) -> None:
        self.callback(event, None, None)


def _answers_input(message: AgentMessage) -> bool:
    """A tool result, or an assistant message that did not fail (#654, ADR-0286)."""

    if isinstance(message, ToolResultMessage):
        return True
    return isinstance(message, AssistantMessage) and message.stop_reason not in ("error", "aborted")


class _MessageQueue:
    """Mirror of :class:`aelix_agent_core.agent._MessageQueue` (kept independent)."""

    def __init__(self, mode: QueueMode) -> None:
        self.mode: QueueMode = mode
        self._messages: list[AgentMessage] = []

    def enqueue(self, message: AgentMessage) -> None:
        self._messages.append(message)

    def drain(self) -> list[AgentMessage]:
        if self.mode == "all":
            drained, self._messages = self._messages, []
            return drained
        if not self._messages:
            return []
        first = self._messages[0]
        self._messages = self._messages[1:]
        return [first]

    def clear(self) -> None:
        self._messages = []

    def set_mode(self, mode: QueueMode) -> None:
        """Pi parity: queue mode mutator. No emit (setter-no-emit P-4).

        Sprint 6h₂ (P-253): mode changes must propagate to the existing
        queue instance so the dispatcher drains with the new mode. The
        :meth:`AgentHarness.set_steering_mode` /
        :meth:`AgentHarness.set_follow_up_mode` setters call this helper
        in addition to writing :attr:`AgentState.steering_mode` /
        :attr:`AgentState.follow_up_mode`.

        Sprint 6h₂ W6 (P-265 BLOCKING): defensive runtime check — Pi's
        TS type narrows ``mode`` at compile time; Aelix mirrors via
        :exc:`ValueError` so a buggy direct caller (bypassing the
        harness setters) still trips fast rather than corrupting the
        queue dispatcher.
        """

        if mode not in ("all", "one-at-a-time"):
            raise ValueError(
                f"queue mode must be 'all' or 'one-at-a-time', got {mode!r}"
            )
        self.mode = mode


# pi parity (``settings-manager.ts:681-683``): default
# ``compaction.reserveTokens`` is 16384. Since #469 the FALLBACK for settings.json
# ``compaction.reserveTokens``, read at each check (``_compaction_policy``, at the end
# of this module); same ``shouldCompact`` semantics (``compaction.ts:219-222``).
_AUTO_COMPACT_RESERVE_TOKENS = 16384


# pi ``SETTINGS_DEFAULTS.retry`` (``settings-defaults.ts:18-22`` @ 3daa20280): ``maxRetries=3``,
# ``baseDelayMs=2000`` (2s / 4s / 8s). Since #408 the FALLBACKS for settings.json
# ``retry.maxRetries`` / ``retry.baseDelayMs``, read at each retry decision
# (``_auto_retry_policy`` and the ``maxAgentDelayMs`` fallback are at the end of this module).
_AUTO_RETRY_MAX_ATTEMPTS = 3
_AUTO_RETRY_BASE_DELAY_MS = 2000

# What ``abort_until_idle`` gives a turn to end before it aborts it again, and how many
# times it does (ADR-0290). The re-abort lands in whatever is still unwinding, a tool's
# async cleanup included, so this is also how long that cleanup has under one SIGTERM. A
# hook parked on a cut call ends in one such wait, inside the delegation reaper's 5 s
# (``reaper.py``, ``DEFAULT_GRACE_SECONDS``). ``RpcClient.stop()`` gives its child 1 s
# and then kills the group, so such a child dies there holding what the hook held.
_REABORT_GRACE_SECONDS = 2.0
_REABORTS = 4

# pi parity (``isRetryableAssistantError``, ``packages/ai/src/utils/retry.ts`` @ 3daa20280, what
# ``_isRetryableError`` calls): a case-insensitive regex over the error text; ``.?`` is pi's one-
# or-no separator ("rate limit" / "rate-limit" / "ratelimit"). The statuses are pi's seven, ``520``
# and ``524`` added by #414, matched as pi matches them: anywhere, so digits that contain one
# ("max_tokens: 25000", "messages.520", a request id) retry too (ADR-0128, #414 amendment).
# Context overflow is excluded first, in :meth:`_is_retryable_error` (pi ``isContextOverflow``):
# a provider can wrap an overflow in a retryable-looking envelope (e.g. "provider returned error:
# ...maximum context length is 200000 tokens") that this regex WOULD otherwise match.
_RETRYABLE_ERROR_PATTERN = re.compile(
    r"overloaded|provider.?returned.?error|rate.?limit|too many requests|"
    r"429|500|502|503|504|520|524|service.?unavailable|server.?error|internal.?error|"
    r"network.?error|connection.?error|connection.?refused|connection.?lost|"
    r"websocket.?closed|websocket.?error|other side closed|fetch failed|"
    r"upstream.?connect|reset before headers|socket hang up|ended without|"
    r"stream ended before message_stop|stream ended before a terminal response event|http2 request did not get a response|"
    r"timed? out|timeout|terminated|retry delay",
    re.IGNORECASE,
)


class _SetupErrorText(ClassifiedErrorText):
    """The ``error_message`` of a turn whose auth callback failed (#379).

    pi's ``lazyStream`` turns every setup failure (auth resolution, a failed
    OAuth refresh) into an error assistant message, and its auto-retry decides
    on that message's text (``packages/ai/src/api/lazy.ts:46-60``,
    ``isRetryableAssistantError``, ``packages/ai/src/utils/retry.ts:252`` @
    1cedd3272). Here the CALLBACK decides (an exception it raises with a
    ``retry_reason``), and the harness keeps that answer itself
    (:class:`_SetupFailure`): neither this text nor its type decides a retry,
    because a ``message_end`` hook may rebuild either (#379 review round 3: a
    JSON round trip turned this into a plain ``str``, and a ``401`` body naming
    ``502`` was then retried by its text). This class only carries the text
    the classifiers read (:attr:`classifier_text`, #186): aelix's own sentence,
    so a token endpoint's body cannot route the turn into overflow compaction
    when no hook touched it.

    Displayed and serialised as the plain message, like every
    :class:`ClassifiedErrorText`.
    """


def _setup_error_text(display: str) -> _SetupErrorText:
    text = _SetupErrorText(display)
    text.classifier_text = "request setup failed before anything was sent"
    return text


@dataclass
class _SetupFailure:
    """The harness's own record of the setup failure that ended an attempt (#379).

    Set by :meth:`AgentHarness._setup_error_events` when the auth callback's
    raise ends the attempt as an error assistant message, or by the pure closing
    validator when that snapshot is refused (#365). The latter's adapter may
    convert the raise into an error event; message_end binds this record to it.
    Re-pointed at the
    message ``message_end`` hooks leave behind (the one in state), and cleared
    when the next attempt starts. :meth:`AgentHarness._is_retryable_error`
    and the overflow recovery read ``retry_reason`` from here for that message
    - never its text or type, which a hook can rebuild (review round 3).
    ``retry_reason`` is the callback's (``None``: a refusal inside a retry
    sequence, never retried).
    """

    message: Any
    retry_reason: str | None
    #: ``message_end`` has run for it: ``message`` is what the hooks left.
    ended: bool = False


def _rechain_system_prompt(returned: str, before: str, live: str) -> str:
    """The prompt a turn runs with when ``before_agent_start`` returned one (#510, Codex F05).

    The handlers chain from *before*, the prompt when the event was built; a
    handler that changes the tools meanwhile (a ``set_active_tools``, the
    ``agent`` tool's re-registration) rebuilds the LIVE prompt. Text they ADDED
    — after *before*, before it, or both (Codex F02) — is put around *live*
    instead, so the prompt and ``_run``'s tool snapshot agree; *before* is found
    inside only when it occurs once. A prompt replaced outright is kept as it
    was returned: its tool list is its own (ADR-0283 Limits).
    """

    if live == before or not before:
        return returned
    if returned.count(before) == 1:
        return returned.replace(before, live, 1)
    if returned.startswith(before):
        return live + returned[len(before) :]
    if returned.endswith(before):
        return returned[: len(returned) - len(before)] + live
    return returned


class AgentHarness:
    """Hook-aware orchestrator built on top of :func:`agent_loop`.

    Phase 1.2 scope: ``idle`` / ``turn`` phases only (D.1.10 / B9).
    ``compaction`` / ``branch_summary`` / ``retry`` are deferred. ``steer()``
    and ``follow_up()`` are always legal and simply enqueue when idle —
    the next ``prompt()`` drains the queues (Pi parity, D.1.10).

    Requires ``aelix-coding-agent`` to be installed at the moment of
    construction; ``aelix-agent-core`` does not declare it as runtime
    dependency to preserve a clean ``import aelix_agent_core`` for clients
    that only consume the loop or hook bus.
    """

    def __init__(self, options: AgentHarnessOptions) -> None:
        # Local imports break the harness↔extensions runtime cycle (D.1.9):
        # ``extensions/api.py`` already imports types from ``harness/hooks``.
        from aelix_coding_agent.extensions.api import _ExtensionRuntime

        self._options = options
        # Issue #5 (Lane C) — resolved Project-Trust state for ``ctx.is_project_trusted()``.
        self._project_trusted: bool = options.project_trusted
        self._runtime = options.runtime or _ExtensionRuntime()
        # Sprint 4a — Session is owned by the caller; we just hold a
        # reference and route writes/append_message through it. ``None``
        # keeps the Aelix backward-compat path (no session = drop
        # non-message variants with a debug log).
        self._session = options.session
        self._settings_manager = options.settings_manager
        self._extensions: list[Extension] = list(options.extensions)
        self._listeners: list[HarnessListener] = []
        self._transcript_listener: _TranscriptListener | None = None
        self._input_observation: InputObservation | None = None
        self._phase: AgentHarnessPhase = "idle"
        # Issue #334 — the claim of the ``prompt()`` call that holds the turn,
        # from its entry flip to the one release in its ``finally``; ``None``
        # when no prompt is in flight. Nothing reads it to decide who may give
        # the phase back: while it is held every other flipper refuses a
        # non-idle phase and ``_run`` flips nothing, so the release is always
        # the holder's. It exists so that the holder's own tail compactions can
        # nest under it — ``compact(_claim=...)`` accepts a non-idle phase
        # exactly when handed this object. It replaced #321's ``_turn_owner``,
        # which had to name the call whose flip came last because two prompts
        # could be in flight at once (ADR-0023, #334 amendment 2026-09-25).
        self._claim: object | None = None
        self._abort_requested = False
        # #654 (ADR-0286) — set by ``abort(withdraw_unanswered=True)`` and
        # ``abort_retry(withdraw_unanswered=True)``, cleared with the flag above
        # at ``_run`` entry so that it shares that flag's fate. The tracker is
        # what such an abort takes out of context.
        self._withdraw_requested = False
        self._unanswered: _UnansweredInputs | None = None
        # The steer and follow-up lines such an abort cleared, on their way to
        # ``input_withdrawn``. Whichever site emits next takes them, so each goes once.
        self._withdrawn_queued: list[AgentMessage] = []
        # F-10: per-turn snapshot rebuilt at every prompt(). None when idle.
        self._turn_state: _TurnState | None = None
        # Sprint 3c §C.2 — track the in-flight turn task so abort() can call
        # ``task.cancel()`` on it. Aelix additive over Pi (Pi does NOT cancel
        # ``Promise.all`` on tool error). None when idle.
        self._current_turn_task: asyncio.Task[Any] | None = None
        # #698 (ADR-0290) — ``abort()`` cancelled this turn's task. Not
        # ``_abort_requested``: an extension's ``ctx.abort()`` sets that with no
        # cancel, and it does not stop the batch. Reset as each turn task is made.
        self._turn_cancelled = False

        # Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §D, P-450) — tool merge
        # extracted into ``_rebuild_tool_registry`` for Pi parity with
        # ``agent-session.ts:_buildRuntime``. Application-supplied tools
        # still win over extension-registered ones with the same name
        # (D.1.13 M-9) — semantic unchanged. Full ``_buildRuntime``
        # extraction (extension runner re-create + active tool filter
        # refresh + state assembly) stays inline (Phase 5b carry-forward).
        merged_tools = self._rebuild_tool_registry()

        # Sprint 6h₇a (Phase 5a-iii-α, ADR-0090, §D): assemble
        # ``--append-system-prompt`` chunks onto the base system prompt
        # ONCE at init time. Pi `agent-session.ts:_rebuildSystemPrompt`
        # rebuilds on every reload; Aelix 6h₇a has no reload trigger in
        # scope so init-time placement is semantically equivalent.
        base_system_prompt = options.system_prompt
        if options.append_system_prompt:
            appended = "\n\n".join(options.append_system_prompt)
            base_system_prompt = (
                f"{base_system_prompt}\n\n{appended}"
                if base_system_prompt
                else appended
            )

        # Issue #120 — held before ``_state`` exists so every later mutation of
        # the active set can reach it. Read only through
        # :meth:`_rebuild_system_prompt`.
        self._system_prompt_rebuilder = options.system_prompt_rebuilder

        # #510 (ADR-0283, Codex F02) — the registry is SEEDED EMPTY and the
        # merged tools are committed through the policy, so an excluded tool
        # never enters it, not even for the length of this constructor. The
        # prompt is not rebuilt here (it never was at this point); the first
        # rebuild is the active-set seed below or the factory's.
        self._tool_policy: ToolPolicy = options.tool_policy or ToolPolicy()
        self._excluded_tools: dict[str, tuple[AgentTool, str]] = {}
        self._state = AgentState(
            system_prompt=base_system_prompt,
            model=options.model,
            messages=list(options.initial_messages),
        )
        self._commit_tools(list(merged_tools), None, rebuild=False)
        # Sprint 4a — populate ``state.session_id`` from the attached
        # Session's metadata when present (Pi parity:
        # ``before_provider_request`` uses this). The metadata is stored
        # eagerly by every ``SessionStorage`` impl (Memory / Jsonl), so the
        # internal ``_metadata`` attribute is safe to peek synchronously.
        # ``get_metadata()`` itself is async per Pi Protocol — we do not
        # call it here because ``__init__`` cannot ``await``.
        if self._session is not None:
            storage = self._session.get_storage()
            metadata = getattr(storage, "_metadata", None)
            if metadata is not None:
                self._state.session_id = metadata.id

        # Sprint 3b — F-6 placeholder wire-up (§D). Pi parity: AgentHarness
        # constructor seeds these from options into state. ``active_tool_names``
        # routes through the F-9 validator path so unknown names raise at
        # construction time rather than reaching the loop.
        if options.thinking_level is not None:
            self._state.thinking_level = options.thinking_level
        if options.resources is not None:
            self._state.resources = dict(options.resources)
        if options.stream_options is not None:
            self._state.stream_options = dict(options.stream_options)

        # Action table installed for ExtensionContext + ExtensionAPI.
        # Sprint 5a (Phase 3.1, P-22 / P-28): the 15-method action surface
        # mixes real bindings (set/get_session_name, set_label, set_model,
        # set/get_thinking_level, get_all_tools, exec) with throwing stubs
        # for 5b/Phase 4 actions (send_message, send_user_message,
        # append_entry, get_commands). Real bindings delegate to the
        # ``self._action_*`` helpers defined below.
        from aelix_coding_agent.extensions.api import (
            ExtensionRuntimeActions as _RuntimeActions,
        )
        from aelix_coding_agent.extensions.api import (
            _make_throwing_stub as _stub,
        )

        self._runtime.bind_core(
            _RuntimeActions(
                # Sprint 3a originals.
                get_active_tools=self._action_get_active_tools,
                set_active_tools=self._action_set_active_tools,
                get_system_prompt=self._action_get_system_prompt,
                # Sprint 5a (Phase 3.1) — real bindings.
                set_session_name=self._action_set_session_name,
                get_session_name=self._action_get_session_name,
                set_label=self._action_set_label,
                set_model=self._action_set_model,
                get_thinking_level=self._action_get_thinking_level,
                set_thinking_level=self._action_set_thinking_level,
                get_all_tools=self._action_get_all_tools,
                exec=_stub("exec"),  # ExtensionAPI falls back to subprocess port.
                # Sprint 5b §F — wired bindings (ADR-0042).
                send_message=self._action_send_message,
                send_user_message=self._action_send_user_message,
                append_entry=self._action_append_entry,
                get_commands=self._action_get_commands,
                # P0 #7 Wave 2 (item 3) — register_tool refresh. Pi:
                # agent-session.ts:2192 ``refreshTools: () => this._refreshToolRegistry()``.
                refresh_tools=self._refresh_extension_tools,
                # Issue #21 — HookBus re-sync after a LAZY manifest-plugin
                # activation (its factory runs post-construction; without this
                # the late ``api.on`` handlers would be silently dead — the
                # symmetric counterpart of ``refresh_tools``).
                refresh_hooks=self._wire_extension_hooks,
            )
        )

        # Wire active_tool_names AFTER bind_core so the F-9 validator has the
        # populated tool list to check names against. Pi parity:
        # agent-harness.ts initialises active set during construction.
        if options.active_tool_names is not None:
            self._action_set_active_tools(list(options.active_tool_names))

        # Hook bus + handler wiring.
        # ADR-0019 v3: per-handler ``error_mode`` is carried on
        # ``Extension.handler_error_modes`` (keyed by ``(event, id(handler))``)
        # and threaded into ``HookBus.on(...)`` here. Default is ``"throw"``
        # which preserves Pi shipped behavior for any extension that didn't
        # opt into ``"continue"``.
        self._hooks = HookBus(ctx_factory=self._make_context)
        # Issue #21 — the wiring loop lives in ``_wire_extension_hooks`` and is
        # RE-RUNNABLE: the seen-sets below make it idempotent so a LAZY
        # manifest-plugin activation can re-sync late-registered handlers into
        # the SAME bus (the ExtensionRunner bridges capture bound methods of
        # THIS bus instance, so the bus must never be recreated).
        self._wired_hook_handlers: set[tuple[str, int]] = set()
        self._wired_hook_cleanups: set[int] = set()
        self._wire_extension_hooks()
        self._steering_queue = _MessageQueue(options.steering_mode)
        self._steering_waiters: set[asyncio.Future[None]] = set()
        self._follow_up_queue = _MessageQueue(options.follow_up_mode)
        # ADR-0306 — the final-steer latch. ``steer(final=True)`` remembers its
        # message; the drain that returns it marks it consumed, and the next
        # model call then runs with no tools and ends the run
        # (``_without_tools_after_final``, ``_request_response_is_terminal``).
        # Read at EVERY drain the loop performs, so a final queued behind an
        # error, abort or stop-after-turn ending stays unconsumed and the run
        # ends as it does today.
        self._final_message: AgentMessage | None = None
        self._final_consumed = False
        # Sprint 6h₂ (P-248): keep ``state.steering_mode`` /
        # ``state.follow_up_mode`` aligned with the constructed queue modes
        # so the public properties and the new sync setters share the
        # same source of truth from start.
        self._state.steering_mode = options.steering_mode
        self._state.follow_up_mode = options.follow_up_mode
        # Sprint 3b — next_turn queue + pending_session_writes (Pi parity,
        # agent-harness.ts:172 + 466-472).
        self._next_turn_queue: list[AgentMessage] = []
        # #722 (ADR-0293) — the notice inbox, beside the queues and never
        # touched by what clears them: an abort, an Esc withdrawal, a give-back
        # or a reload's hand-over (:mod:`aelix_agent_core.harness.inbox`).
        # ``_notice_messages`` holds, by identity, the messages a boundary made
        # from placed notices: their entry is already written, so ``message_end``
        # neither appends them again nor counts them as the user's input.
        self._notices_enabled = bool(options.notice_inbox)
        self._inbox = NoticeInbox()
        self._notice_messages: dict[int, AgentMessage] = {}
        # The notice ids whose entries were on the path the running ``_run``
        # built its context from: an entry a boundary adopts (its line landed
        # and then raised) is shown unless it is one of these (Codex #2).
        self._context_notice_ids: set[str] = set()
        # Set by :meth:`prompt_notices` for the boundary its run starts with:
        # the batch it placed before the run is that boundary's, so one request
        # never carries two drains.
        self._notices_drained_for_run = False
        self._pending_session_writes: list[PendingSessionWrite] = []
        # #334 — held by :meth:`_drain_pending_session_writes`, so a write that
        # goes behind the queue cannot be flushed ahead of items another drain
        # has already detached and is still appending.
        self._drain_lock = asyncio.Lock()
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        # Sprint 5b §E ergonomics — Pi parity ``cachedSessionName`` (sync read
        # surface) + GC-pinning set for fire-and-forget tasks fanned from
        # synchronous extension actions.
        self._cached_session_name: str | None = None
        self._pending_tasks: set[asyncio.Task[Any]] = set()
        # #367 (Aelix-additive) — the turn gate, see :meth:`hold_turns`.
        self._turn_gate: str | None = None
        # #663 (Aelix-additive) — set by :meth:`dispose`, see :attr:`disposed`.
        self._disposed = False
        # #376 (Aelix-additive) — can a turn run on the model? See
        # :meth:`set_prompt_check`. ``None``: nothing to ask (an embedder).
        self._prompt_check: Callable[[Model], str | None] | None = None
        # #367 verify round 5 — set while the claimed turn is one the gate
        # refused (a gated ``trigger_turn``): ``_run`` streams nothing for it.
        self._turn_refusal: str | None = None
        # Sprint 6h₁ (ADR-0069, P-219/P-220): Pi parity
        # ``session.promptTemplates`` / ``session.resourceLoader.getSkills()`` —
        # harness-side surface for the ``get_commands`` RPC handler. Each
        # attribute defaults to empty; callers populate via the setters
        # or by passing pre-loaded results from
        # :func:`aelix_agent_core.harness.prompt_templates.load_prompt_templates`
        # and :func:`aelix_agent_core.harness.skills.load_skills`.
        from aelix_agent_core.harness._extension_runner import ExtensionRunner
        from aelix_agent_core.harness.prompt_templates import PromptTemplate
        from aelix_agent_core.harness.skills import Skill

        # Sprint 6h₅a (Phase 4.14, ADR-0081, P-333) — wire the HookBus
        # bridge callables so ``ExtensionRunner.emit`` / ``has_handlers``
        # delegate to the harness's tested reducer/observer pipeline (Pi
        # parity ``runner.ts:680-712`` aggregation via the shared
        # :func:`_reducer_session_before` and observational reducers).
        self._extension_runner: ExtensionRunner = ExtensionRunner(
            extensions=self._extensions,
            _emit=self._hooks.emit,
            _has_handlers=self._hooks.has_handlers,
            # Sprint 6h₅b (Phase 4.15, ADR-0083, P-362) — wire bridge so
            # ``ExtensionRunner.invalidate`` delegates to the runtime's
            # single-source-of-truth stale flag.
            _invalidate_runtime=self._runtime.invalidate,
            # Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §C, P-447) — wire
            # bridge so ``ExtensionRunner.get_flag_values`` /
            # ``set_flag_value`` delegate to the runtime's owning dict.
            _runtime=self._runtime,
        )
        self._prompt_templates: list[PromptTemplate] = []
        self._skills: list[Skill] = []
        # Sprint 6f W6 (ADR-0066 / P-187): :meth:`set_current_model` writes
        # ``self._state.model`` directly per Pi
        # ``agent-session.ts:1423`` (``this.agent.state.model = model``).
        # The Sprint 6f W2 ``_current_model_override`` indirection has
        # been removed — provider calls that read ``_state.model``
        # (Anthropic / OpenAI lines 955, 1087, 1644, 2230, 2240, 2343)
        # see the latest model immediately.
        # Sprint 5b §F shutdown binding placeholder — CLI loop installs a
        # richer signal-aware shutdown via ``install_shutdown_action``.
        self._shutdown_action: Callable[[], None] | None = None
        # Sprint 5b §B.3 — bootstrap-fired ``resources_discover`` emit can
        # populate this lazily. AgentState.resources already exists.
        # Sprint 6h₂₀ (ADR-0128) — auto-retry state machine. pi parity
        # ``agent-session.ts:2432-2506`` ``_handleRetryableError``. The abort
        # event is created on demand by the retry handler so ``abort_retry()``
        # can signal an in-flight ``asyncio.sleep`` to cancel mid-backoff.
        self._retry_attempt: int = 0
        self._retry_abort_event: asyncio.Event | None = None
        # #347 — the summary request a compaction or a branch summary is waiting for,
        # held so that :meth:`abort` can cancel it.
        self._summary_task: asyncio.Future[Any] | None = None
        # #379 review round 3: the setup failure that ended the latest attempt,
        # as the harness itself recorded it (see ``_SetupFailure``).
        self._setup_failure: _SetupFailure | None = None
        # #572: the latest answer's error text as its adapter described it (see
        # ``_ProviderErrorRecord``, at the end of this module).
        self._error_record: _ProviderErrorRecord | None = None
        # Issue #4 Lane B (ADR-0126 follow-up) — overflow-driven compaction
        # recovery. pi parity ``agent-session.ts:_checkCompaction`` Case 1 +
        # ``_overflowRecoveryAttempted``. Reset at the start of each ``prompt()``
        # so a turn gets at most ONE compact-and-retry on context overflow,
        # guaranteeing no infinite retry loop (pi #5720).
        self._overflow_recovery_attempted: bool = False
        # Sprint 3 cooperative-abort: registry of in-flight bash AbortSignals.
        # Typed ``Any`` to avoid an import cycle (``_abort`` lives in the
        # coding-agent package; harness is in agent-core).  Each entry is an
        # ``AbortSignal`` instance registered by the RPC bash handler before the
        # exec starts and unregistered in its ``finally`` block.
        self._active_bash_signals: set[Any] = set()

    # === Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §D, P-450) ===
    # Pi parity (partial): the tool-merge step of
    # ``agent-session.ts:_buildRuntime``. Extension runner re-create +
    # active tool filter refresh + state assembly stay inline in
    # ``__init__`` until Phase 5b extracts the full constructor
    # pipeline.

    def _rebuild_tool_registry(self) -> list[AgentTool]:
        """Pi parity (partial): tool merge step of ``agent-session.ts:_buildRuntime``.

        Sprint 6h₇c §D extracted from :meth:`AgentHarness.__init__`
        (former lines 509-516). Application-supplied tools win over
        extension-registered ones with the same name (D.1.13 M-9) —
        ``setdefault`` collects the first extension occurrence for each
        name; the options.tools loop then overrides on collision via
        direct assignment.

        The full ``_buildRuntime`` port (extension runner re-create +
        active tool names refresh + ``flagValues`` restore + state
        assembly) stays in ``__init__`` until Phase 5b extracts the
        entire constructor pipeline.
        """

        merged: dict[str, AgentTool] = {}
        for extension in self._extensions:
            for name, tool in extension.tools.items():
                merged.setdefault(name, tool)
        for tool in self._options.tools:
            merged[tool.name] = tool
        return list(merged.values())

    def _wire_extension_hooks(self) -> None:
        """Wire ``Extension.handlers`` / ``.cleanups`` into the live HookBus.

        Runs at construction (the original bind_core wiring loop) AND as the
        ``refresh_hooks`` runtime action after a LAZY manifest-plugin
        activation (issue #21) — a factory that runs post-construction
        registers via ``api.on`` into ``Extension.handlers``, which the bus
        snapshot never saw. Idempotent via the ``(event, id(handler))`` /
        ``id(cleanup)`` seen-sets, and always targets the SAME
        ``self._hooks`` instance (the ExtensionRunner bridges hold bound
        methods of it — recreating the bus would strand them).

        ADR-0019 v3: per-handler ``error_mode`` is carried on
        ``Extension.handler_error_modes`` (keyed by ``(event, id(handler))``)
        and threaded into ``HookBus.on(...)``. Default is ``"throw"`` which
        preserves Pi shipped behavior for any extension that didn't opt into
        ``"continue"``.

        Why ``id()``-keyed dedup is safe here: within one harness lifetime
        ``self._extensions`` is FIXED (lazy activation only fills pre-existing
        shells; nothing is removed), so every wired handler object stays
        referenced and its ``id`` cannot be recycled while the seen-set holds
        it. Extension removal only happens via the #24 reload, which rebuilds
        the harness — fresh bus, fresh seen-sets. Deliberate divergence:
        registering the SAME handler object twice on the SAME event now wires
        it once (previously it fired twice) — an exact-duplicate registration
        is treated as author error.
        """

        for extension in self._extensions:
            for event_name, handler_list in extension.handlers.items():
                for handler in handler_list:
                    key = (event_name, id(handler))
                    if key in self._wired_hook_handlers:
                        continue
                    self._wired_hook_handlers.add(key)
                    mode = extension.handler_error_modes.get(key, "throw")
                    # The ``HookBus.on`` overloads narrow handler-by-event; this
                    # generic registration loop feeds the union ``HookEventName``
                    # / ``HookHandler`` straight from ``extension.handlers``, so
                    # no single narrowed overload matches (the impl carries the
                    # dual ``reportInconsistentOverload`` suppression). The call
                    # is correct at runtime — ``event_name``/``handler`` are the
                    # paired key/value of the same map. (Adding the #5
                    # ``project_trust`` overload tipped pyright's union-expansion
                    # threshold and surfaced this pre-existing imprecision.)
                    self._hooks.on(  # pyright: ignore[reportCallIssue]
                        event_name,  # pyright: ignore[reportArgumentType]
                        handler,
                        source=extension.name,
                        error_mode=mode,
                    )
            for cleanup in extension.cleanups:
                if id(cleanup) in self._wired_hook_cleanups:
                    continue
                self._wired_hook_cleanups.add(id(cleanup))
                self._hooks.add_cleanup(cleanup)

    def _refresh_extension_tools(self) -> None:
        """P0 #7 Wave 2 (item 3): recompute the live tool registry + active set.

        Bound into the extension runtime as ``refresh_tools`` and invoked by
        :meth:`ExtensionAPI.register_tool` (pi ``loader.ts:220``
        ``runtime.refreshTools()``). Implements pi's ``_refreshToolRegistry``
        no-options path (``agent-session.ts:2238-2326``):

        1. Snapshot the previous registry names and the previous *active*
           names (``getActiveToolNames()`` → :meth:`_action_get_active_tools`,
           which materializes ``None`` ⇒ all registered names).
        2. Rebuild ``_state.tools`` via :meth:`_rebuild_tool_registry`
           (extension tools merged with app tools — app tools win).
        3. Compute the next active set = previous active names ∪
           newly-registered names (names now in the registry that were absent
           before), then filter to names still present in the rebuilt
           registry (drops any tool removed from the registry — pi's
           ``filter(isAllowedTool)``). This is pi's
           ``else if (!options?.activeToolNames)`` branch, which fires because
           ``register_tool`` calls ``refresh_tools()`` with NO options — so a
           newly-registered tool is auto-activated *even when an explicit
           active filter already exists* (added on top of it).
        4. Commit both through :meth:`_commit_tools` (NOT via
           :meth:`_action_set_active_tools` / :meth:`set_tools`, whose
           validators raise on stale names mid-rebuild), which applies the
           run's :class:`ToolPolicy` (#510).

        None→explicit-list materialization decision: pi always materializes
        the active set via ``setActiveToolsByName([...])``. We mirror that —
        after a refresh ``active_tool_names`` is always a concrete list, never
        ``None``. This is pi-faithful and observably identical: the previous
        active names already enumerated every tool when the filter was
        ``None`` (step 1 via ``_action_get_active_tools``), so materializing
        the union does not change which tools are active.
        """

        previous_registry_names = {tool.name for tool in self._state.tools}
        previous_active_names = self._action_get_active_tools()

        registry = self._rebuild_tool_registry()

        # pi: nextActiveToolNames = [...previousActiveToolNames], then push
        # every registry name not present before the rebuild (auto-activate).
        next_active = list(previous_active_names)
        for tool in registry:
            if tool.name not in previous_registry_names:
                next_active.append(tool.name)

        # pi: filter(isAllowedTool) + new Set(...). ``_commit_tools`` keeps
        # only names still in the registry, dedups in order, and — #510 — drops
        # an excluded tool from the registry and a locked-off or saved-off one
        # from the set, so a ``register_tool`` (the ``agent`` tool's
        # re-registration, a lazy pack) cannot widen what the run allows. It
        # assigns directly and never raises on a stale name, and it ends in the
        # prompt rebuild pi reaches through ``setActiveToolsByName``
        # (``agent-session.ts:2553``, #120): without it a ``register_tool`` at
        # runtime auto-activates a tool the prompt has never heard of.
        self._commit_tools(registry, next_active)

    # === Public properties ===

    @property
    def phase(self) -> AgentHarnessPhase:
        return self._phase

    @property
    def hooks(self) -> HookBus:
        return self._hooks

    @property
    def state(self) -> AgentState:
        return self._state

    @property
    def runtime(self) -> _ExtensionRuntime:
        return self._runtime

    @property
    def project_trusted(self) -> bool:
        """Resolved Project-Trust state surfaced via ``ctx.is_project_trusted()``."""

        return self._project_trusted

    def set_project_trusted(self, trusted: bool) -> None:
        """Issue #5 (Lane C) — update the Project-Trust flag.

        Pi binds ``isProjectTrustedFn`` once at ``bindCore``; aelix mirrors with
        a mutable flag the context bridge reads live, so a trust decision made
        after harness construction is reflected in subsequent hook contexts.
        """

        self._project_trusted = bool(trusted)

    @property
    def is_idle(self) -> bool:
        return self._phase == "idle"

    @property
    def disposed(self) -> bool:
        """Aelix-additive (#663, ADR-0289): :meth:`dispose` has begun, or :meth:`stop` ran.

        Its HookBus is cleared then — Guardrail, Permission and every
        extension's ``tool_call`` handler with it — so a disposed harness blocks
        every tool call instead of running it ungated (:meth:`_before_tool_call_bridge`),
        and refuses :meth:`prompt`, :meth:`steer` and :meth:`follow_up`.
        """

        return self._disposed

    def stop(self, reason: str) -> None:
        """Aelix-additive (#663, ADR-0289): refuse everything from now on, with ``reason``.

        What ``AgentSessionRuntime`` does to every harness it gives up on — the
        torn-down one a failed rebuild leaves installed, and a restored one
        whose settlement failed, which a surface may already hold. Turns are
        held (:meth:`hold_turns`) and the harness reads :attr:`disposed`, so a
        tool call, :meth:`prompt`, :meth:`steer` and :meth:`follow_up` are
        refused even before (or without) a completed :meth:`dispose`. Synchronous,
        so it is in force before an interruption propagates; a later
        :meth:`dispose` still runs the cleanups. The runtime replaces the
        harness to end it.
        """

        self._disposed = True
        self._turn_gate = reason

    def hold_turns(self, reason: str | None) -> None:
        """Aelix-additive (#367): while ``reason`` is set, no turn starts; ``None`` lifts it.

        A held harness refuses :meth:`prompt` (``AgentHarnessError
        ("invalid_state", reason)``, raised before it claims the turn), a
        manual :meth:`compact` and a summarising :meth:`navigate_tree` — every
        entry that sends a request — whatever model is current. An
        extension's ``send_message(..., trigger_turn=True)`` (#367 verify round
        5) runs as a REFUSED turn: the turn a model that cannot be reached
        runs — ``agent_start``, the message, an error answer carrying
        ``reason``, ``turn_end``, ``agent_end`` — with no request made, so a
        handler that awaits its own turn's ``agent_end`` is woken instead of
        waiting forever. The message is that turn's prompt, recorded with it
        like any failed turn's (not queued again); the ``next_turn`` queue is
        left for the next real prompt. Asked while another turn runs, it is
        queued as before. During a pending launch or a late-provider hold
        (ADR-0250 §2.11), the CLI holds turns until it decides the route, so
        a ``session_start`` handler's ``set_model`` cannot start a turn on that
        model (#367 verify round 6). Pi resolves the model before ``session_start``.
        """

        was_sealed = isinstance(self._turn_gate, TurnSeal)
        self._turn_gate = reason = self._unretired(reason)  # #849: an ended gate's own
        if was_sealed and self.has_pending_steering():
            self._wake_steering_waiters()
        if reason is None and self._notices_enabled:
            # #722 — a notice that waited for the gate can be taken now.
            self._inbox.notify("released")

    def set_prompt_check(self, check: Callable[[Model], str | None] | None) -> None:
        """Aelix-additive (#376): what :meth:`prompt` asks before it writes anything.

        ``check(model)`` answers a refusal reason or ``None`` to proceed. Core
        does not own the policy or a model/auth registry.
        :meth:`prompt` asks it once, at one point every prompt path goes
        through — RPC ``prompt``, the TUI, ``-p``, ``--mode json`` and an
        extension's ``send_message(..., trigger_turn=True)`` alike — AFTER the
        ``input`` hook ran and BEFORE the user message is built, and raises
        ``AgentHarnessError("invalid_state", reason)`` on an answer: nothing is
        written and no turn starts. That is pi's place (``prompt`` runs
        ``_runInputHandlers`` at ``agent-session.ts:1993``, then validates the
        model at ``:2032-2050``, at ``pi@1cedd3272``): an ``InputHandled``
        input needs no model, and a model an ``input`` handler switched to is
        the one judged. #416's CLI factory composes structural runnability and
        configured request-source presence without resolving credentials.
        pi does not ask on ``sendMessage``'s
        ``triggerTurn``; here that turn is refused like the others. A refused
        turn of the turn gate (:meth:`hold_turns`) is not asked: it sends
        nothing. The CLI's harness factory binds it on every build
        (``cli.entry._make_prompt_check``); ``None`` asks nothing.
        """

        self._prompt_check = check

    @property
    def turns_held(self) -> str | None:
        """Why turns are held (:meth:`hold_turns`), or ``None`` when they are not."""

        return self._turn_gate

    @property
    def messages(self) -> list[AgentMessage]:
        return self._state.messages

    # === Sprint 6d RPC public surface (P-118) ===
    # The RPC mode dispatcher needs to read pending-queue counts and the
    # session storage path without reaching into `_`-prefixed attributes.
    # These properties expose only the data the RPC layer asks for; the
    # underlying queue / session objects remain encapsulated.

    @property
    def pending_message_count(self) -> int:
        """Total queued steer + follow_up messages (Pi parity: ``rpc-mode.ts:288-302``).

        Sum of both queue lengths so the RPC `get_state` payload reflects
        every message awaiting the next turn.
        """

        return len(self._steering_queue._messages) + len(
            self._follow_up_queue._messages
        )

    @property
    def session_file(self) -> str | None:
        """Path to the attached session's storage file, or None.

        Probes ``_file_path`` first (`JsonlSessionStorage` Sprint 4a) then
        falls back to ``_path`` for forward-compat with future storage
        backends. Returns None when no session is attached or the storage
        does not expose a file path (e.g. ``MemorySessionStorage``).
        """

        if self._session is None:
            return None
        storage = self._session.get_storage()
        raw_path = getattr(storage, "_file_path", None) or getattr(
            storage, "_path", None
        )
        return str(raw_path) if raw_path is not None else None

    @property
    def session_name(self) -> str | None:
        """Currently cached session label (Pi parity ``cachedSessionName``)."""

        return self._cached_session_name

    @property
    def session(self) -> Session | None:
        """Pi parity for ``runtimeHost.session`` (Pi
        ``agent-session-runtime.ts:83-85``).

        Sprint 6h₅d §E (P-384 / MINOR-3 carry-forward from ADR-0086):
        replaces 6 ``harness._session`` private reaches across the
        :class:`AgentSessionRuntime` getters, the factory bootstrap, the
        ``set_session_name`` RPC handler, and the REPL ``user_bash``
        path. Re-reads :attr:`_session` per call so rebind-driven
        replacements propagate to runtime-captured harness references.

        Internal :class:`AgentHarness` code keeps reading
        :attr:`_session` directly (a class accessing its own private
        attribute is canonical Python). The property exists for external
        consumers in the ``runtime`` / ``rpc`` / ``cli`` layers.
        """

        return self._session

    @property
    def settings_manager(self) -> SettingsManager | None:
        """The :class:`~aelix_ai.settings.SettingsManager` attached at
        construction, or ``None`` when no settings manager was provided.

        Sprint 6h₇b (Phase 5a-iii-β, ADR-0091): exposes the settings manager
        so that :meth:`reload` and external consumers (CLI, RPC) can drive
        a coordinated settings reload without reaching into private state.
        """

        return self._settings_manager

    @property
    def steering_mode(self) -> Literal["all", "one-at-a-time"]:
        """Steering queue mode (Pi parity ``rpc-types.ts:90-103``)."""

        return (
            "all" if self._steering_queue.mode == "all" else "one-at-a-time"
        )

    @property
    def follow_up_mode(self) -> Literal["all", "one-at-a-time"]:
        """Follow-up queue mode (Pi parity ``rpc-types.ts:90-103``)."""

        return (
            "all" if self._follow_up_queue.mode == "all" else "one-at-a-time"
        )

    @property
    def auto_compaction_enabled(self) -> bool:
        """Pi parity: ``session.autoCompactionEnabled``.

        #469: pi's getter IS ``getCompactionEnabled()`` - settings.json ``compaction.enabled``
        when it holds a boolean, else the harness's toggle (:meth:`set_auto_compaction_enabled`),
        as #408 does for retry. RPC ``get_state``; the threshold and overflow checks read it.
        """

        return _compaction_enabled(_compaction_policy(self._settings_manager), self._state)

    @property
    def auto_retry_enabled(self) -> bool:
        """Pi parity: ``session.autoRetryEnabled``
        (``agent-session.ts:2536-2538``).

        #408: pi's getter IS ``settingsManager.getRetryEnabled()``, so with a
        settings manager attached this is settings.json ``retry.enabled`` (the
        merged view, as the manager holds it now); the harness's own toggle
        (``AgentState.auto_retry_enabled``, :meth:`set_auto_retry_enabled`)
        answers when there is no manager or no boolean there. RPC ``get_state``.
        """

        return _retry_enabled(_auto_retry_policy(self._settings_manager), self._state)

    # === Sprint 6h₁ (ADR-0069) — extension/template/skill aggregation ===
    # Pi parity: ``session.extensionRunner`` / ``session.promptTemplates`` /
    # ``session.resourceLoader.getSkills()`` — read surface consumed by the
    # ``get_commands`` RPC handler. The harness owns the lifetime of the
    # registries; callers populate them via the setters or by passing
    # pre-loaded results from
    # ``aelix_agent_core.harness.prompt_templates.load_prompt_templates`` /
    # ``aelix_agent_core.harness.skills.load_skills``.

    @property
    def extension_runner(self) -> Any:
        """Pi parity: ``session.extensionRunner``.

        Returns the :class:`ExtensionRunner` view over the harness's
        loaded extensions. The runner exposes
        ``get_registered_commands()`` (Pi ``getRegisteredCommands``)
        aggregated across every extension.
        """

        return self._extension_runner

    @property
    def prompt_templates(self) -> list[Any]:
        """Pi parity: ``session.promptTemplates``.

        Returns the harness's prompt-template registry. Defaults to
        an empty list; populate via :meth:`set_prompt_templates`.
        """

        return self._prompt_templates

    @property
    def skills(self) -> list[Any]:
        """Pi parity: ``session.resourceLoader.getSkills().skills``.

        Returns the harness's skill registry. Defaults to an empty
        list; populate via :meth:`set_skills`.
        """

        return self._skills

    def set_prompt_templates(self, templates: list[Any]) -> None:
        """Replace the harness's prompt-template registry.

        Pi parity: ``session.promptTemplates = templates`` — Sprint 6h₁
        ships the setter for the RPC handler; the actual loader call
        is the caller's responsibility (matches Pi where the session
        bootstrap path populates the attribute).
        """

        self._prompt_templates = list(templates)

    def set_skills(self, skills: list[Any]) -> None:
        """Replace the harness's skill registry.

        Pi parity: equivalent of ``resourceLoader.setSkills(...)`` —
        Sprint 6h₁ ships the setter. The loader call is the caller's
        responsibility.
        """

        self._skills = list(skills)

    # === Sprint 6f W6 — runtime-mutable model (P-187, ADR-0066) ===

    @property
    def current_model(self) -> Model | None:
        """Pi parity: ``agent-session.ts::currentModel``.

        Thin reader over ``self._state.model``. Sprint 6f W6 (P-187)
        dropped the ``_current_model_override`` indirection — Pi
        ``agent-session.ts:1423`` writes ``this.agent.state.model = model``
        directly so provider calls (Anthropic / OpenAI lines 955, 1087,
        1644, 2230, 2240, 2343) that read ``_state.model`` see the
        latest model immediately. The RPC ``get_state`` / ``set_model``
        / ``cycle_model`` handlers read through this property.
        """

        return self._state.model

    def set_current_model(self, model: Model) -> None:
        """Pi parity: ``agent-session.ts:1423`` writes ``state.model``
        directly.

        Used by the RPC ``set_model`` and ``cycle_model`` handlers. Does
        NOT emit the :class:`ModelSelectHookEvent` (that's the
        :meth:`set_model` async path). The Pi RPC handlers also bypass
        the hook because the runtime-host owns its own observation
        path. Callers that want the hook should use :meth:`set_model`.

        Sprint 6f W6 W4 m4 / P-187: rejects :data:`None` because the Pi
        signature is non-nullable; writes :attr:`_state.model` directly
        so stale-model reads via ``_state.model`` cannot happen.
        """

        if model is None:
            raise ValueError("set_current_model requires a non-None Model")
        self._state.model = model

    # === Subscription ===

    def subscribe(self, listener: HarnessListener) -> Callable[[], None]:
        """Register an :class:`AgentEvent` listener (mirrors ``Agent.subscribe``)."""

        self._listeners.append(listener)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def subscribe_transcript(
        self, callback: Callable[[Any, str | None, TranscriptOutcome | None], None]
    ) -> Callable[[], None]:
        listener = _TranscriptListener(callback)
        self._transcript_listener = listener
        unsubscribe = self.subscribe(listener)

        def retire() -> None:
            if self._transcript_listener is listener:
                self._transcript_listener = None
            unsubscribe()

        return retire

    def _can_change_input_observation(self) -> bool:
        return not (
            self._phase != "idle" or self._disposed or self._turn_gate is not None
            or self._steering_queue._messages or self._follow_up_queue._messages
            or self._next_turn_queue or self._inbox.pending
            or self._pending_session_writes or self._drain_lock.locked()
        )

    # === Driving the loop ===

    async def prompt(
        self,
        text: str,
        *,
        images: list[ImageContent] | None = None,
        source: Literal["interactive", "rpc", "extension"] = "interactive",
        on_accept: Callable[[str], None] | None = None,
        _refused_by: str | None = None,
    ) -> list[AgentMessage]:
        # Sprint 4b §A: guard covers all non-idle phases (turn / compaction /
        # branch_summary). steer()/follow_up() remain enqueue-only per Pi
        # parity (Pi ``agent-harness.ts`` steer paths enqueue regardless of
        # phase). See ADR-0023 phase-machine table.
        #
        # #334 — the guard stays OUTSIDE the ``try`` below: a refused call must
        # raise before it owns anything, because that ``finally`` releases
        # unconditionally and would otherwise give away the live caller's turn.
        if self._turn_gate is not None and _refused_by is None:
            # #367 — the turn gate (:meth:`hold_turns`): refused before any
            # claim, so nothing is sent and nothing is written. ``_refused_by``
            # is the gate's own refused turn (:meth:`_action_send_message`).
            raise AgentHarnessError("invalid_state", self._turn_gate)
        if self._disposed and _refused_by is None:
            # #663 (ADR-0289, verify V2) — a torn-down harness has no hooks left
            # to run a turn through: a surface still holding it while a session
            # change rebuilds (an RPC ``prompt`` between the teardown and the
            # install) is refused here, before anything is sent or written.
            raise AgentHarnessError("invalid_state", "AgentHarness has been disposed")
        if self._phase != "idle":
            raise AgentHarnessError(
                "busy",
                f"AgentHarness is busy (phase={self._phase!r}); use "
                "steer()/follow_up() while in a turn.",
            )
        # Flip phase synchronously BEFORE the first await so concurrent callers
        # see the guard immediately (C-2 re-entrancy fix). #334: the claim taken
        # here is held through the WHOLE call — every run, the retry backoff,
        # the ``auto_retry_end`` emit, overflow recovery and the threshold
        # compaction check — and released once, in the ``finally`` at the end.
        # pi's shape: ``_runAgentPrompt`` sets ``_isAgentRunActive`` and clears
        # it only in its ``finally``'s ``_emitAgentSettled()``
        # (``agent-session.ts:1468-1490`` @ a328aa89a).
        self._phase = "turn"
        self._idle_event.clear()
        claim = self._claim = object()
        self._turn_refusal = _refused_by
        observation = self._input_observation
        observation and observation.start(
            "prompt",
            *take_input_origin(observation, "prompt", "native" if source == "interactive" else source),
        )
        # #684 — from here an abort is this prompt's own: one made while an
        # ``input`` or ``before_agent_start`` handler still runs ends the turn as
        # it starts (:meth:`_run`) instead of being cleared there (#336).
        self._abort_requested = self._withdraw_requested = False
        # ADR-0306 — a consumed final belongs to the prompt that consumed it;
        # the runs of THIS prompt (its retries included) read the flag afresh.
        self._final_consumed = False
        # Issue #4 Lane B — fresh overflow-recovery budget for this turn. pi
        # parity: ``agent-session.ts:492`` resets ``_overflowRecoveryAttempted``
        # on every user ``message_start``.
        self._overflow_recovery_attempted = False
        try:
            # #334 — writes an earlier call left queued (its release flush was
            # cancelled) go to the session before anything this call writes.
            # pi flushes its pending messages "before the new prompt"
            # (``agent-session.ts:1669-1671`` @ a328aa89a). No await when
            # nothing is queued; inside the ``try``, so a cancel here releases.
            await self._drain_pending_session_writes()
            # Sprint 5b §B.1 — ``input`` emit (P-24/P-34). Pi parity
            # (``agent-session.ts:984-1001``): runs BEFORE existing
            # before_agent_start emit so a ``handled`` short-circuit also
            # skips the rest of prompt. Gated by has_handlers so harnesses
            # with no input subscribers stay zero-cost.
            if self._hooks.has_handlers("input"):
                try:
                    input_result = await self._hooks.emit(
                        InputHookEvent(text=text, images=images, source=source)
                    )
                except Exception as exc:
                    raise AgentHarnessError(
                        "hook",
                        f"input hook handler raised: {exc}",
                    ) from exc
                if isinstance(input_result, InputHandled):
                    # Pi: handled exits prompt() entirely — harness returns idle,
                    # through the ``finally`` below like every other exit (#334).
                    observation and observation.set_outcome("handled")
                    if on_accept is not None:
                        on_accept("handled")
                    return []
                if isinstance(input_result, InputTransform):
                    text = input_result.text
                    if input_result.images is not None:
                        images = input_result.images
            # #376 — can a turn run on the model? Asked HERE, after the input
            # hook and before anything of this prompt is built or written: pi's
            # order (``agent-session.ts:1993`` then ``:2032-2050`` at
            # ``pi@1cedd3272``). See :meth:`set_prompt_check`.
            if _refused_by is None and self._prompt_check is not None:
                refusal = self._prompt_check(self._state.model)
                if refusal is not None:
                    raise AgentHarnessError("invalid_state", refusal)
            if on_accept is not None:
                # pi's ``preflightResult`` (``agent-session.ts:2109``): the prompt
                # is accepted. A caller that answers on it (RPC's response) does
                # so at the next suspension, which comes before ``agent_start``
                # (``test_the_response_precedes_the_turns_first_event``).
                on_accept("started")
            if self._notices_enabled and _refused_by is None and self._inbox.pending:
                # #722 (ADR-0293, Codex #8) — notices waiting when the user types
                # go to the model ahead of the line, in the same request: placed
                # here, before the point an Esc returns to (``safe_leaf`` below),
                # so withdrawing the line never replays a notice. Before anything
                # of this prompt is detached, so a cancel here loses nothing.
                placed_first = await self._place_notices()
                self._state.messages.extend(placed_first)
                self._notices_drained_for_run = bool(placed_first)
            # ``images`` REACHES THE MODEL HERE, and until this line it did not.
            #
            # Pi builds every user message through one helper —
            # ``createUserMessage(text, images)`` at ``agent-harness.ts:43-45``,
            # whose second statement is ``if (images) content.push(...images)``
            # — and uses it for ``prompt`` (via ``executeTurn`` at ``:532``),
            # ``steer`` (``:654``), ``followUp`` (``:660``) and ``nextTurn``
            # (``:665``) alike. Aelix ported the helper's BEHAVIOUR into
            # ``steer`` / ``follow_up`` and not into ``prompt``, so an image
            # attached to a prompt was accepted at the signature, carried
            # through the input hook — which may even REPLACE it, just above —
            # and then silently dropped on the floor one line later.
            #
            # It survived because every test on this path asserted the
            # FORWARDING (that ``prompt`` was called with ``images=``) rather
            # than the DELIVERY (that the provider's context contains them).
            # ``tests/harness/test_harness_prompt_images.py`` asserts the
            # delivery, at the ``stream_fn`` boundary, for exactly that reason.
            content: list[Any] = [TextContent(text=text)]
            if images:
                content.extend(images)
            user_msg = UserMessage(content=content)
            observation and observation.bind_direct(user_msg, refused=_refused_by is not None)
            # Sprint 3b — drain the next_turn queue (Pi parity, executeTurn
            # L466-472): messages queued via ``next_turn()`` while idle (or
            # during the previous turn) are prepended to this turn's prompt.
            drained_next = self._next_turn_queue
            self._next_turn_queue = []
            if _refused_by is not None:
                # #367 verify round 5 — a refused turn carries its own message
                # only: what others queued waits for the next real prompt.
                self._next_turn_queue, drained_next = drained_next, []
            observation and observation.detach(drained_next)
            # Issue #311 (ADR-0246) — from the detach above until ``agent_loop``
            # receives the list, the drained messages live in a LOCAL and nowhere
            # else. Two awaits sit between here and the ``_run`` call and both
            # convert a handler exception into a raised ``AgentHarnessError``
            # (``_emit_queue_update`` and ``_emit_before_agent_start``, each
            # method's ``except``), while a handler's ``error_mode`` defaults to ``"throw"``
            # (``hooks.py:2604-2611``). Either raise unwound the frame and the
            # user's queued text existed on no queue, in no turn and in no
            # exception. The guard covers the region, not those two calls by name,
            # so an await added to this gap later is covered too.
            #
            # This guard ends at ``_run``. Its setup guard owns the remaining
            # ``build_context`` await and restores BOTH the drained messages
            # and this live input if it fails (ADR-0258, #320). Once the loop
            # owns them, ``message_end`` commits each message to live state.
            # Its uncommitted inputs are also restored on cancellation, while
            # committed inputs never replay merely because the provider fails.
            #
            # Prepended, not appended: ``next_turn()`` is legal from inside these
            # very handlers, so the queue can already hold a STRICTLY NEWER message
            # (ARM 3) and appending would reorder the user's two sentences.
            # ``BaseException`` because a ``CancelledError`` is the same loss in
            # other clothing — from an embedder cancelling ``prompt()``, not from
            # ``abort()`` (its ``_current_turn_task.cancel()``, which cannot reach
            # this window). ADR-0246 has what the restore cannot undo.
            try:
                # F-3b-3 (W5 should-fix): Pi emits ``queue_update`` when the
                # next_turn queue is drained at start of the next turn (Pi
                # ``executeTurn`` L487). Emit before ``before_agent_start`` so
                # observers see the empty queue snapshot consistent with Pi.
                if drained_next:
                    await self._emit_queue_update()
                # Fire the before_agent_start hook so extensions can inject
                # messages or rewrite the system prompt before the first turn.
                prompt_before_hook = self._state.system_prompt
                injected = await self._emit_before_agent_start(text)
                prompts: list[AgentMessage] = []
                if injected and injected.messages:
                    prompts.extend(injected.messages)
                observation and observation.initial_prefix(len(prompts))
                prompts.extend(drained_next)
                prompts.append(user_msg)
                system_prompt = (
                    _rechain_system_prompt(
                        injected.system_prompt, prompt_before_hook, self._state.system_prompt
                    )
                    if injected and injected.system_prompt is not None
                    else self._state.system_prompt
                )
                unanswered = _UnansweredInputs(
                    prompt=user_msg,
                    drained=list(drained_next),
                    injected=list(injected.messages) if injected and injected.messages else [],
                    safe_leaf=(
                        await self._session.get_leaf_id() if self._session is not None else None
                    ),
                )
            except BaseException:
                self._next_turn_queue = drained_next + self._next_turn_queue
                observation and observation.restore(drained_next)
                raise
            self._unanswered = unanswered
            result = await self._run(
                prompts,
                system_prompt=system_prompt,
                pending_inputs=[*drained_next, user_msg],
            )
            result = await self._settle_runs(result, system_prompt, claim)
            observation and observation.complete(self._abort_requested)
            return result
        except asyncio.CancelledError:
            observation and observation.set_outcome("aborted")
            raise
        finally:
            await self._release_prompt()

    async def _settle_runs(
        self, result: list[AgentMessage], system_prompt: str, claim: object
    ) -> list[AgentMessage]:
        """What follows a prompt's first run: retries, overflow recovery, the closing checks.

        #722 — moved out of :meth:`prompt` unchanged, so :meth:`prompt_notices`
        settles its run the same way. Runs under the caller's claim.
        """

        # Issue #4 Lane B — outer recovery loop. pi parity
        # ``agent-session.ts:_runAgentPrompt`` (``while (_handlePostAgentRun())
        # agent.continue()``). Each pass first drains the auto-retry loop
        # (retriable provider errors), then attempts ONE overflow-driven
        # compact-and-retry. The loop re-enters after an overflow re-run so a
        # retriable error on the recovered turn is still retried while a
        # second overflow is refused by ``_overflow_recovery_attempted`` —
        # guaranteeing no infinite retry.
        while True:
            # Sprint 6h₂₀ (ADR-0128) — auto-retry loop. pi parity
            # ``agent-session.ts:572-585`` ``_processAgentEvent``: the retry
            # check fires after every ``agent_end`` BEFORE compaction. While
            # the last assistant message is a retriable error, sleep with
            # backoff and re-run the turn from the existing context (the user
            # message is already in ``_state.messages``;
            # ``_handle_retryable_error`` pops the error assistant). Empty
            # ``prompts=[]`` means ``_run`` appends no new user message —
            # equivalent to pi's ``agent.continue()``.
            while True:
                last_assistant = None
                for msg in reversed(self._state.messages):
                    if isinstance(msg, AssistantMessage):
                        last_assistant = msg
                        break
                if last_assistant is None or not self._is_retryable_error(
                    last_assistant
                ):
                    break
                # #334 — an ``abort()`` made after the last run started is a
                # request to stop THIS prompt, and the claim now spans the
                # tail, so ``dispose()`` (abort, then wait for idle) waits for
                # whatever the tail still does. ``_run`` clears the flag only
                # at its entry, so here it still says whether one came since.
                # pi checks ``_agentRunAbortRequested`` after every await of
                # its post-run loop and neither retries, compacts nor
                # continues once it is set (``agent-session.ts:1473-1480``,
                # ``:1497-1528`` @ a328aa89a). An extension's ``ctx.abort()``
                # (and the default ``ctx.shutdown()``) sets the same flag, so
                # one made in a ``turn_end`` or ``settled`` handler of a
                # failed run stops its retry too — pi's ``ctx.abort()`` is
                # ``this.abort()`` (``agent-session.ts:3101-3106``). The
                # overflow recovery and the threshold check read the flag
                # themselves after their branch reads, their only await
                # before the compaction.
                if self._abort_requested:
                    break
                # #379 review round 2: a raise from the backoff or the re-run
                # (a hook, an adapter's token rejection, a cancelled
                # ``prompt()``) would skip the #147 arm below and leave the
                # sequence open - no ``auto_retry_end``, the TUI's widget up,
                # and the counter carried into the next prompt, which then
                # started mid-budget. Every way out closes it.
                try:
                    did_retry = await self._handle_retryable_error(last_assistant)
                    if not did_retry:
                        break  # max retries / disabled / aborted
                    # W-review MEDIUM-2: invariant — the user message must
                    # still be in state for ``agent_loop`` to have something
                    # to continue from. ``_handle_retryable_error`` pops only
                    # the trailing error assistant, so a preceding
                    # ``UserMessage`` is preserved.
                    assert any(
                        isinstance(m, UserMessage) for m in self._state.messages
                    ), "retry continue requires a pending user message in state"
                    result = await self._run([], system_prompt=system_prompt)
                except BaseException as exc:
                    await self._close_retry_sequence_on_raise(exc)
                    raise

            # Reset the retry counter and close out the retry sequence. pi
            # emits ``auto_retry_end`` on BOTH terminal paths and aelix had
            # ported only the first (#147):
            #
            #   success  — pi ``agent-session.ts:671-678``
            #   error    — pi ``agent-session.ts:1088-1096``  ← was MISSING
            #
            # The missing arm is not cosmetic. ``auto_retry_end`` is the only
            # signal the TUI restores its interrupt handler on
            # (``tui/shell.py`` ``_end_retry_countdown``), because
            # ``_start_retry_countdown`` swaps ``on_interrupt`` to one that
            # calls ``abort_retry()`` — a documented no-op once no retry is in
            # flight. So a retry sequence that ended on a NON-retryable error
            # left Esc and Ctrl+C wired to a no-op **for the rest of the
            # session**, including later turns containing no retry at all, and
            # left the "Retrying (N/M)…" widget on screen.
            #
            # The triggering sequence is mundane, not exotic: a rate limit
            # (retryable, so the loop engages) followed by an expired token
            # (not retryable, so the loop breaks). Measured before this arm
            # existed: 1 ``auto_retry_start``, 0 ``auto_retry_end``,
            # ``_retry_attempt`` left at 1 — which also made the NEXT turn's
            # first retryable error resume mid-sequence instead of at 1.
            if self._retry_attempt > 0:
                terminal_assistant = None
                for msg in reversed(self._state.messages):
                    if isinstance(msg, AssistantMessage):
                        terminal_assistant = msg
                        break
                if terminal_assistant is not None:
                    from aelix_agent_core.types import AutoRetryEndEvent

                    final_attempt = self._retry_attempt
                    # ``"aborted"`` is NOT a success. The pre-#147 arm used a
                    # bare ``!= "error"``, so a user who interrupted a retry
                    # was congratulated with a green "✓ Retry succeeded" —
                    # observed live in the tmux gate for this very fix. The
                    # comparison predates #147, but this change is what made
                    # the path reachable often enough to see, and shipping a
                    # fix that thanks the user for cancelling would be worse
                    # than the defect it replaces.
                    failure = self._setup_failure  # #379: authoritative record
                    succeeded = terminal_assistant.stop_reason not in ("error", "aborted") and (
                        failure is None or terminal_assistant is not failure.message
                    )
                    # Reset BEFORE emitting: a subscriber that reads the
                    # counter must not observe the stale value. (One that
                    # prompts again from here is refused ``busy`` since
                    # #334 — the claim is held until ``prompt()`` returns.)
                    self._retry_attempt = 0
                    await self._emit_to_subscribers(
                        AutoRetryEndEvent(
                            success=succeeded,
                            attempt=final_attempt,
                            final_error=(
                                None
                                if succeeded
                                else getattr(
                                    terminal_assistant, "error_message", None
                                )
                            ),
                        )
                    )

            # Issue #4 Lane B — overflow-driven compaction recovery. pi
            # parity ``agent-session.ts:_checkCompaction`` Case 1: a provider
            # context-overflow on the last assistant triggers a compaction
            # with reason="overflow" and a single re-run of the failed turn.
            # Returns ``True`` only when a re-run is warranted (will_retry).
            # #334 — not after an abort: it checks the flag itself after
            # its branch read (see the retry loop above), and the flag is
            # checked again here after the compaction's awaits: an
            # ``abort()`` landing in them used to be cleared by the re-run's
            # own ``_run`` entry, and the re-run went to the provider anyway.
            if not await self._try_overflow_recovery(system_prompt, claim=claim):
                break
            if self._abort_requested:
                break
            result = await self._run([], system_prompt=system_prompt)

        # #654 (ADR-0286) — an abort made between runs (the retry wait, or one
        # that stopped overflow recovery) has no close-out to take the input
        # out. Before the threshold check, which must not summarise it.
        if self._withdraw_requested:
            await self._withdraw_unanswered_inputs()
        # Sprint 6h₁₈ (ADR-0126) — auto-compaction trigger AFTER retry.
        # pi order is retry-then-compact (``agent-session.ts:577-582``).
        # #334 — after an abort it compacts nothing, as pi's post-run loop
        # does: it reads the flag after its branch read, before the
        # summariser (an earlier check here would only skip that read).
        await self._check_auto_compaction(claim=claim)
        return result

    async def _release_prompt(self) -> None:
        """The release at the end of :meth:`prompt` (#334), shared with :meth:`prompt_notices` (#722)."""

        # #334 — THE one release. The claim is this call's from the flip
        # above to here and nothing else can flip the phase meanwhile: every
        # other flipper refuses a non-idle phase, ``_run`` flips nothing, and
        # the tail's own compactions nest under the claim and hand "turn"
        # back in their own ``finally``. So this is unconditional, and it is
        # the only place a prompt goes idle — a return, a raise, a cancel
        # and an ``InputHandled`` all leave through it.
        #
        # Writes queued while the tail said "turn" (a ``set_model``,
        # ``set_thinking_level`` or ``append_message`` during the backoff or
        # a closing check's branch read — the mid-turn rule sends them to
        # the pending queue; while a nested compaction runs the phase says
        # "compaction", where ``append_message`` still queues,
        # ``set_model`` records nothing and ``set_thinking_level`` appends
        # at once only while nothing is queued or being drained — otherwise
        # it goes behind the queue) are flushed before the phase says idle,
        # so they are on disk when ``prompt()`` returns and
        # ``wait_for_idle()`` wakes. pi's
        # ``finally`` flushes its own pending messages before
        # ``_emitAgentSettled()`` in the same order
        # (``agent-session.ts:1483-1489`` @ a328aa89a). The drain loops: a
        # write made while a flush awaited a session append still meets
        # phase "turn" and lands on the fresh queue, and one pass would
        # leave it pending on an idle harness (measured on the one-pass
        # version: ``set_model`` + ``append_message`` made during the flush
        # were still pending after the return). A cancelled flush hands its
        # un-attempted tail back and leaves through the inner ``finally``,
        # so a cancel still releases; the drain returns without awaiting
        # when nothing is pending and no drain is running, so that release
        # is as synchronous as #321's ``except`` clause was. pi's flush is
        # synchronous and has no such cancel point, so what a cancel leaves
        # queued here is kept in order by
        # :meth:`_drain_pending_session_writes`: the next ``prompt()``, an
        # idle ``set_thinking_level``, a public ``compact()`` /
        # ``navigate_tree()`` and ``dispose()`` drain it before they write.
        #
        # The release drains through the same lock, even with its own queue
        # empty. A drain another caller started can still be appending: an
        # idle setter's, begun before this prompt's entry, when this
        # prompt's entry drain was CANCELLED while it waited for it. It
        # holds items it has detached, this call's tail writes maybe among
        # them, and an unlocked flush wrote a tail write ahead of them (#334
        # verification P1: on disk ``['x', 'medium', 'low']``). So the
        # release waits for that drain. The cost: one cancel does not
        # release until it ends (an append that never returns keeps the
        # phase "turn"); a second cancel leaves through the inner ``finally``
        # — what is still queued stays queued, and the next drain writes it
        # in order: nothing lost or reordered.
        observation = self._input_observation
        settled = False
        try:
            # #654 — the exits that skipped the check above: a raise, or an
            # abort made during the threshold check. Ahead of the drain, so
            # that what the tail queued lands on the path the input left.
            if self._withdraw_requested:
                await self._withdraw_unanswered_inputs()
            await self._drain_pending_session_writes()
            await self._settle_session_storage()
            settled = True
        except Exception:  # noqa: BLE001
            _log.warning(
                "flush_pending_session_writes raised at the prompt's release "
                "— the broken entry was dropped; the un-attempted tail was requeued",
                exc_info=True,
            )
        finally:
            observation and observation.release(settled=settled)
            self._unanswered = None
            self._claim = None
            self._turn_state = None
            self._turn_refusal = None
            self._notices_drained_for_run = False
            if self._notice_messages:
                # #722 (verify N6) — the identities a run needed for its
                # ``message_end``; past it only a session-less harness reads
                # them (``unanswered_notice_at_leaf``), for what live state holds.
                live = {id(m) for m in self._state.messages} if self._session is None else set()
                self._notice_messages = {
                    k: m for k, m in self._notice_messages.items() if k in live
                }
            self._phase = "idle"
            self._idle_event.set()
            # #722 — a notice that arrived after the turn's last boundary can be
            # taken now, by whoever waits for an idle harness.
            if self._notices_enabled:
                self._inbox.notify("idle")
        # #654 — queued lines nothing has said yet: an abort made before ``_run``
        # cleared its flag, or one during the drain above, which found this prompt
        # alive. Does not suspend when there are none, so the release stays as it was.
        await self._emit_withdrawn_queue()


    async def steer(
        self,
        text: str,
        *,
        images: list[ImageContent] | None = None,
        final: bool = False,
    ) -> None:
        """Pi parity: ``session.steer(message, images)``
        (``rpc-mode.ts:483-486`` + ``agent-session.ts:1181-1192``).

        Sprint 6h₂ (P-246): accept optional ``images`` parameter. When
        supplied, the enqueued :class:`UserMessage` content carries both
        the :class:`TextContent` and the supplied :class:`ImageContent`
        blocks. Existing callers passing only ``text`` continue to work.

        Sprint 6h₂ W6 (P-263 MAJOR): ``images`` is keyword-only — Pi's
        TS signature pairs the argument by position behind the message
        string, but the Aelix surface is freshly introduced this sprint
        and has no positional callers to migrate. Forcing the keyword
        avoids silent typo bugs (e.g. ``steer(images_list)`` mistakenly
        coerced into ``text``).

        ``final`` (ADR-0306; pi's ``steer`` has no such flag) marks this message
        as the LAST input of the run: once a drain hands it to the loop, the next
        model call is made with no tools and ends the run, whatever the model
        answers (the flag is the contract; the text is a courtesy to the model).
        The latch lives here, not in the loop, and is read at every drain
        (``_note_final``): a final still queued when the run ends on an error,
        an abort or a stop-after-turn is withdrawn with the queue or stays for
        the next turn, and the run ends as it does today. A second final
        replaces the first.
        """

        # D.1.10: enqueue regardless of phase — Pi parity.
        self._refuse_queue_if_disposed()
        content: list[Any] = [TextContent(text=text)]
        if images:
            content.extend(images)
        message = UserMessage(content=content)
        if final:
            self._final_message = message
        self._enqueue_steer(message)
        observation = self._input_observation
        if observation is not None:
            input_source, request_id = take_input_origin(observation, "steer", "native")
            observation.enqueue(message, input_source, "steer", request_id)
        # Sprint 3b — enqueue paths emit ``queue_update`` (P-4: setters do
        # NOT, only enqueue paths do). Pi: ``agent-harness.ts`` steer path.
        await self._emit_queue_update()

    def _note_final(self, drained: list[AgentMessage]) -> None:
        """Mark the final steer consumed once a drain returns it (ADR-0306)."""

        final = self._final_message
        if final is not None and any(message is final for message in drained):
            self._final_consumed = True
            self._final_message = None

    def _without_tools_after_final(self, fn: StreamFn | None) -> StreamFn | None:
        """``fn`` with an empty tool list for every call after the final steer was consumed (ADR-0306).

        Applied to whichever stream function ``_run`` chose, unconditionally, so ``_run``
        (baseline-listed) gains no branch. Empty tools, not ``tool_choice`` (a provider-dependent
        optimisation). What the wire then carries is each adapter's: every one leaves ``tools``
        out, chat-completions too unless the model's compat asks for ``[]`` (ADR-0306 D6 lists
        them and says what was measured). ``None`` stays ``None`` (the loop resolves its default).
        """

        if fn is None:
            return None

        async def stream_fn(
            model: Model, context: LlmContext, options: SimpleStreamOptions
        ) -> AsyncIterator[AssistantMessageEvent]:
            if self._final_consumed:
                context = replace(context, tools=[])
            async for event in fn(model, context, options):
                yield event

        return stream_fn

    async def follow_up(
        self,
        text: str,
        *,
        images: list[ImageContent] | None = None,
    ) -> None:
        """Pi parity: ``session.followUp(message, images)``
        (``rpc-mode.ts:488-491`` + ``agent-session.ts:1206-1215``).

        Sprint 6h₂ (P-246): accept optional ``images`` parameter — mirrors
        :meth:`steer` for the follow-up queue.

        Sprint 6h₂ W6 (P-263 MAJOR): ``images`` is keyword-only — see
        :meth:`steer` for the rationale.
        """

        self._refuse_queue_if_disposed()
        content: list[Any] = [TextContent(text=text)]
        if images:
            content.extend(images)
        message = UserMessage(content=content)
        self._follow_up_queue.enqueue(message)
        observation = self._input_observation
        if observation is not None:
            input_source, request_id = take_input_origin(observation, "follow_up", "native")
            observation.enqueue(message, input_source, "followUp", request_id)
        await self._emit_queue_update()

    def _refuse_queue_if_disposed(self) -> None:
        """#663 (ADR-0289, verify V1) — a disposed harness runs no turn to deliver a queued message.

        Enqueued there, a steer or follow-up was answered ``success: true`` over
        RPC and then lost when the next build replaced the harness. Refused
        instead, with the stopped runtime's reason when there is one. An
        :meth:`idle_write` is refused the same way.
        """

        if self._disposed:
            raise AgentHarnessError(
                "invalid_state", self._turn_gate or "AgentHarness has been disposed"
            )

    async def abort(self, *, withdraw_unanswered: bool = False) -> None:
        """Signal a cooperative abort. Hook handlers should check the signal.

        #654 (ADR-0286) — ``withdraw_unanswered`` is a user's Esc: input the model
        has not answered leaves context and comes back on ``input_withdrawn``. The
        default is False because this is also how a process ends (:meth:`dispose`
        on SIGTERM or quit, and through it a stopped delegation child), and there
        nobody is left to give the input back to: it stays, so that a resume has it.
        The last caller wins: a plain abort after a stale request keeps the input.
        The steer and follow-up user messages it clears travel on the same event, after
        what committed. With no prompt alive to emit that, this call emits it.

        Sprint 3c §C.2 (Aelix additive over Pi): when a turn task is
        in-flight, call ``task.cancel()`` on it so any tool that ignores the
        cooperative signal still gets unwound. Pi does NOT cancel
        ``Promise.all`` on tool error; this is a strict superset (Pi-observing
        tools would have cancelled anyway via the signal). Since #672 and #673
        (ADR-0290) that holds for what the model reads too: the cancel unwinds the
        calls, and on its way out the loop commits a finished call's real result and a
        cut call's result saying so, before :meth:`_run`'s close-out. A second call of
        this method cancels again: it is the way out of a tool stuck on the first one,
        of a hook holding a result's ``message_end`` (that result is lost) and of a
        listener holding the close-out. In a parallel batch it also stops waiting for a
        tool that ignores the first, which reads as stopped. A sequential tool that
        ignores every cancel still holds the turn.

        #347 — it stops a running compaction or branch summary too, and nothing of it is
        written: the summary request it waits for takes the same cancel
        (:func:`_stopped_by_abort`). A ``session_before_compact`` hook is not cut: the abort
        counts when it returns. An entry already written stands.

        Race-safety: read of ``self._current_turn_task`` → local copy →
        ``cancel()`` on a done-or-already-cancelled Task is a no-op in
        asyncio. Single-threaded event loop guarantees no torn reads.

        Sprint 3d (P-10 closure): emit a dedicated ``AbortHookEvent`` carrying
        the snapshot of messages that were cleared from the steer and
        follow_up queues. Pi parity: ``agent-harness.ts`` ``abort()`` emits an
        ``abort`` own-event with ``clearedSteer`` / ``clearedFollowUp`` arrays
        captured BEFORE the queue ``clear()`` calls. ``queue_update`` is also
        emitted (post-clear) so observers can see both the explicit
        ``abort`` lifecycle signal AND the resulting empty-queue state.
        """

        self._abort_requested = True
        self._withdraw_requested = withdraw_unanswered
        # Capture pre-clear snapshots for AbortHookEvent (P-10 closure).
        cleared_steer = list(self._steering_queue._messages)
        cleared_follow_up = list(self._follow_up_queue._messages)
        self._steering_queue.clear()
        self._follow_up_queue.clear()
        observation = self._input_observation
        observation and observation.remove(cleared_steer)
        observation and observation.remove(cleared_follow_up)
        # ADR-0306 — a final steer still queued goes with the queue: never consumed.
        self._final_message = None
        if withdraw_unanswered:
            self._withdrawn_queued.extend([*cleared_steer, *cleared_follow_up])
        # Sprint 3c §C.2 — cancel in-flight turn task if any.
        turn_task = self._current_turn_task
        if turn_task is not None and not turn_task.done():
            self._turn_cancelled = True
            turn_task.cancel()
        # #347 — and the summary request a compaction or a branch summary is waiting for
        # (:func:`_stopped_by_abort`): pi's ``abort()`` calls ``abortCompaction()`` and
        # ``abortBranchSummary()`` (``agent-session.ts:2565-2566`` @ 469d8651b).
        summary_task = self._summary_task
        if summary_task is not None and not summary_task.done():
            summary_task.cancel()
        # #147 / ADR-0225 — an auto-retry BACKOFF sits BETWEEN turn tasks, so the
        # branch above has nothing to cancel there, and the next attempt's
        # :meth:`_run` clears ``_abort_requested`` on entry. The abort was
        # therefore discarded for the whole sleep. MEASURED against a local
        # provider, counting requests: no abort → 2, ``abort()`` during the
        # backoff → 2 (identical, i.e. lost), ``abort_retry()`` → 1.
        #
        # The TUI is not how this is reached — during the countdown its interrupt
        # is deliberately wired to ``abort_retry`` for pi parity — but the RPC
        # ``abort`` command and any SDK embedder call THIS method, and asking a
        # turn to stop has to include "stop retrying it". ``abort_retry`` is
        # documented as a no-op when no retry is in flight, so this costs nothing
        # on every other abort.
        self.abort_retry()
        # Sprint 3 Lane B — fire all registered bash AbortSignals so that an
        # in-flight bash subprocess is killed by Esc, not just the Python task.
        # Mirrors abort_bash() which fires the same set via the RPC path.
        for sig in list(self._active_bash_signals):
            sig.abort()
        # #654 — ahead of the hook, whose raise must not lose these lines.
        if self._claim is None:
            await self._emit_withdrawn_queue()
        # Sprint 3d (P-10) — emit dedicated abort lifecycle event with the
        # cleared-queue snapshots. Closes the last Phase 2.1 emit-site gap.
        try:
            await self._hooks.emit(
                AbortHookEvent(
                    cleared_steer=cleared_steer,
                    cleared_follow_up=cleared_follow_up,
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"abort hook handler raised: {exc}",
            ) from exc
        # Sprint 3b — abort clears queues; emit ``queue_update`` so observers
        # see the empty state. Pi parity (``agent-harness.ts`` abort path).
        await self._emit_queue_update()

    # === Sprint 4b §B/§C — compact() + navigate_tree() ===

    async def compact(
        self,
        custom_instructions: str | None = None,
        *,
        reason: Literal["manual", "threshold", "overflow"] = "manual",
        will_retry: bool = False,
        _claim: object | None = None,
    ) -> CompactResult:
        """Pi ``compact()`` (``agent-harness.ts:689-745``, Sprint 4b §B).

        ``reason`` (pi #5962) flows verbatim into the emitted
        :class:`SessionBeforeCompactHookEvent` /
        :class:`SessionCompactHookEvent` so extensions can distinguish a manual
        ``/compact`` (default) from threshold auto-compaction. ``will_retry``
        (issue #4 Lane B) is ``True`` only on the overflow recovery path
        (:meth:`_try_overflow_recovery`) where the harness re-runs the failed
        turn after compaction; manual / threshold callers leave it ``False``.

        ``_claim`` is private (#334): the tail of :meth:`prompt` — overflow
        recovery and the threshold check — passes its own claim so that the
        compaction runs INSIDE the prompt instead of needing an idle harness
        the prompt no longer hands out mid-call. Only the object
        ``self._claim`` currently holds is accepted; every public caller (RPC
        ``compact``, the extension ``ctx.compact()``, the TUI ``/compact``)
        passes nothing and keeps the idle guard.

        Phase flow:

        1. Guard: raise :class:`AgentHarnessError("busy")` if not idle —
           unless called with the live claim of the prompt that holds the
           turn (#334), which requires phase ``"turn"``.
        2. Flip ``self._phase`` to ``"compaction"``; clear ``_idle_event``.
        3. Build :class:`CompactionPreparation` from current branch entries.
        4. Emit :class:`SessionBeforeCompactHookEvent` carrying
           ``{preparation, branch_entries, custom_instructions, signal}``
           (P-17 payload extension).
        5. If the reducer returned ``SessionBeforeCompactResult(cancel=True)``
           → raise ``AgentHarnessError("invalid_state", "Compaction cancelled")``.
        6. If the reducer substituted ``compaction=CompactResult(...)`` → use
           it directly (skip LLM call, ``from_hook=True``).
        7. Else call :func:`compaction.compact` with ``self._state.model`` +
           ``options.get_api_key_and_headers`` (or ``_summarizer_override``
           for tests).
        8. Persist via :meth:`Session.append_compaction` and emit
           :class:`SessionCompactHookEvent`. #347: an :meth:`abort` before this
           step cuts the request of 7 where it stands, counts when the hook of 4
           returns, and writes nothing. Once the write is entered the entry stands.
        9. ``finally``: restore ``self._phase = "idle"`` + set idle event —
           or, nested under a prompt's claim, hand ``"turn"`` back and leave
           the idle event clear: the prompt is still running, and only its
           own release may say idle (#334).
        """

        from aelix_agent_core.session.compaction import (
            compact as compaction_compact,
        )
        from aelix_agent_core.session.compaction import (
            prepare_compaction,
        )
        from aelix_agent_core.types import (
            CompactionEndEvent,
            CompactionStartEvent,
        )

        # #334 — ``is``, not "any token": a stale claim from a finished prompt
        # must not let a compaction in under another prompt's turn.
        nested = _claim is not None and _claim is self._claim
        if not nested and self._turn_gate is not None:
            # #367 — the turn gate (:meth:`hold_turns`): a summary is a request.
            raise AgentHarnessError("invalid_state", self._turn_gate)
        if not nested and self._phase != "idle":
            raise AgentHarnessError(
                "busy",
                f"compact() requires idle harness (phase={self._phase!r})",
            )
        if nested and self._phase != "turn":
            # Unreachable while the claim model holds: the holder's tail runs
            # with "turn", and a nested compaction hands "turn" back before the
            # tail can reach another one.
            raise AgentHarnessError(
                "invalid_state",
                f"compact() under a prompt's claim needs phase 'turn' (phase={self._phase!r})",
            )
        if self._session is None:
            raise AgentHarnessError(
                "invalid_state",
                "compact() requires options.session to be attached",
            )
        if not nested:
            # #347 — from here an abort is this compaction's, as from a prompt's claim:
            # one made while idle does not cancel it. A nested one keeps its prompt's.
            self._abort_requested = self._withdraw_requested = False
        self._phase = "compaction"
        self._idle_event.clear()
        written = False  # #347 — from here an abort no longer rewrites how this ends
        try:
            # Issue #4 (FU3) — compaction_start to subscribers (listener-only, pi
            # parity) on the manual / threshold / overflow paths; the matched
            # compaction_end fires on every exit below (success, "Nothing to
            # compact", cancelled hook, or summarizer failure).
            # ``_emit_to_subscribers`` swallows listener errors, so neither emit
            # can break the compaction or mask a body exception. It sits INSIDE
            # the ``try`` because an async subscriber can park it, and a cancel
            # landing there before the ``finally`` was entered left the phase at
            # "compaction" for good (#321; pi's ``_emit`` is synchronous).
            await self._emit_to_subscribers(CompactionStartEvent(reason=reason))
            if not nested:
                # #334 — writes a cancelled prompt left queued land before the
                # compaction entry (see :meth:`_drain_pending_session_writes`).
                # A nested compaction leaves its prompt's queue to the release.
                await self._drain_pending_session_writes()
            branch_entries = await self._session.get_branch()
            preparation = prepare_compaction(branch_entries, custom_instructions, settings=_compaction_settings(self))
            if preparation is None:
                raise AgentHarnessError(
                    "invalid_state", "Nothing to compact"
                )
            _stop_compaction_if_aborted(self)
            try:
                hook_result = await self._hooks.emit(
                    SessionBeforeCompactHookEvent(
                        preparation=preparation,
                        branch_entries=list(branch_entries),
                        custom_instructions=custom_instructions,
                        signal=None,
                        reason=reason,
                        will_retry=will_retry,
                    )
                )
            except Exception as exc:
                _stop_compaction_if_aborted(self)  # #347: a raise after an abort is that abort's
                raise AgentHarnessError(
                    "hook",
                    f"session_before_compact hook handler raised: {exc}",
                ) from exc
            if isinstance(hook_result, SessionBeforeCompactResult) and hook_result.cancel:
                raise _CompactionCancelled(  # #546: an AgentHarnessError, marked
                    "compaction",
                    hook_result.reason or "Compaction cancelled",
                )
            provided: CompactResult | None = None
            if isinstance(hook_result, SessionBeforeCompactResult):
                provided = hook_result.compaction
            if provided is not None:
                result = provided
                from_hook = True
            else:
                _stop_compaction_if_aborted(self)
                result = await _stopped_by_abort(
                    self,
                    _with_summary_retry(  # #409: retried as the turn is
                        self,
                        compaction_compact,
                        preparation,
                        custom_instructions,
                        _summarizer_override=self._options._summarizer_override,
                    ),
                )
                from_hook = False
            # #654 (ADR-0286), #347 — an abort that came while the summary returned, that the
            # summary swallowed, or during a hook that provided it comes before the barrier below.
            # It ends as a cancelled compaction does, and on a withdrawing abort the prompt's tail
            # withdraws.
            _stop_compaction_if_aborted(self)
            entry_id = await self._session.append_compaction(
                summary=result.summary,
                first_kept_entry_id=result.first_kept_entry_id,
                tokens_before=result.tokens_before,
                details=result.details,
                from_hook=from_hook,
            )
            written = True
            # #654 (ADR-0286) — the barrier: an input this summary may hold, on a
            # path whose kept tail starts behind it, cannot be withdrawn any more.
            self._unanswered = None
            # Pi parity (agent-session.ts:1693-1695, ADR-0117): rebuild the live
            # in-memory context from the post-compaction branch so the reduction
            # takes effect on the NEXT turn — drop the summarized prefix + prepend
            # the summary. Without this, _state.messages keeps the full
            # pre-compaction history and /compact has no live effect until reload.
            # Mutate in place (clear+extend) so the list identity is preserved.
            from aelix_agent_core.session.context import build_session_context

            rebuilt = build_session_context(
                await self._session.get_branch()
            ).messages
            self._state.messages.clear()
            self._state.messages.extend(rebuilt)
            entry = await self._session.get_entry(entry_id)
            if entry is not None and entry.type == "compaction":
                try:
                    await self._hooks.emit(
                        SessionCompactHookEvent(
                            compaction_entry=entry,
                            from_hook=from_hook,
                            reason=reason,
                            will_retry=will_retry,
                        )
                    )
                except Exception as exc:
                    raise AgentHarnessError(
                        "hook",
                        f"session_compact hook handler raised: {exc}",
                    ) from exc
            # Issue #4 (FU3) — success compaction_end (matched with the start).
            await self._emit_to_subscribers(
                CompactionEndEvent(
                    reason=reason,
                    result=result,
                    aborted=False,
                    will_retry=will_retry,
                )
            )
            return result
        except Exception as exc:
            # Issue #4 (FU3) — emit a compaction_end on the error path so a
            # subscriber always sees a matched start/end pair, "Nothing to
            # compact" included (pi emits none for it: it checks before its
            # compaction_start). #546: an automatic compaction's end reads as
            # pi's does (:func:`_compaction_end_failure`). BaseException bypasses.
            aborted, error_message = _compaction_end_failure(self, reason, exc, written)
            await self._emit_to_subscribers(
                CompactionEndEvent(
                    reason=reason,
                    result=None,
                    aborted=aborted,
                    will_retry=False,
                    error_message=error_message,
                )
            )
            raise
        finally:
            if nested:
                # #334 — the claim is still the prompt's: hand "turn" back and
                # leave the idle event CLEAR. Setting it here, even with the
                # phase right, would wake every ``wait_for_idle()`` mid-prompt
                # (the prompt's overflow re-run is still to come) — measured on
                # a copy with only that one line added: a waiter parked before
                # the prompt returned during the re-run's provider call.
                self._phase = "turn"
            else:
                self._phase = "idle"
                self._idle_event.set()

    async def _check_auto_compaction(self, *, claim: object | None = None) -> None:
        """pi parity: ``agent-session.ts:1766-1843`` ``_checkCompaction`` —
        threshold path only (Sprint 6h₁₈ v1, ADR-0126).

        Called from :meth:`prompt` after ``_run`` returns, still under the
        prompt's claim (``claim``, #334). When :attr:`auto_compaction_enabled`
        is true (settings.json ``compaction.enabled``, default ``True``) and the
        most-recent assistant message's context-token count exceeds
        ``context_window - compaction.reserveTokens`` (read now, #469; pi
        ``compaction.ts:219-222`` ``shouldCompact``), invokes :meth:`compact` — the path manual
        ``/compact`` uses (ADR-0117), nested under that claim so that it needs
        no idle harness. Called without a claim (the unit tests, on an idle
        harness) it takes the public path unchanged. The complementary overflow path
        (LLM-returned context-overflow → compact + re-run) is handled
        separately by :meth:`_try_overflow_recovery` (issue #4 Lane B), which runs BEFORE
        this check; an overflow last answer is that path's alone (#391 r2, :func:`_overflow_case`).

        Auto-trigger MUST NOT turn a successful turn into a propagated
        exception (W-review HIGH-1/HIGH-2, #546):
        - no Session attached → skip (the in-memory path has none to compact);
        - ``Nothing to compact`` (no viable cut) → swallowed, a no-op;
        - any other failure (past its retries, cancelled, aborted, a raise of
          its auth callback or a hook) → on ``compaction_end`` as pi's
          ``Auto-compaction failed: …``, logged at DEBUG, never raised.
        """

        from aelix_ai.messages import AssistantMessage

        from aelix_agent_core.session.compaction import (
            calculate_context_tokens,
            estimate_context_tokens,
            get_latest_compaction_boundary_ms,
        )

        if not _compaction_enabled(policy := _compaction_policy(self._settings_manager), self._state):
            return
        if self._session is None or _overflow_case(self):
            # Aelix in-memory backward-compat path (ADR-0022) — no session
            # to compact. W-review HIGH-1 fix.
            return
        model = self._state.model
        if model is None:
            return
        context_window = getattr(model, "context_window", 0) or 0
        if context_window <= 0:
            return

        # pi (``agent-session.ts:1824-1840``): on a NORMAL turn the
        # context-token source is ``calculate_context_tokens(assistant.usage)``;
        # on an error/aborted turn — where the assistant's usage is not
        # trustworthy — pi switches to ``estimate_context_tokens`` (which
        # itself walks back to the most-recent NON-error assistant's usage
        # plus a heuristic for trailing messages).
        last_assistant: AssistantMessage | None = None
        for msg in reversed(self._state.messages):
            if isinstance(msg, AssistantMessage):
                last_assistant = msg
                break

        usage_index: int | None = None
        if last_assistant is None or last_assistant.stop_reason in ("error", "aborted"):
            estimate = estimate_context_tokens(self._state.messages)
            context_tokens = estimate.tokens
            # Issue #4 (FU2 Guard B): the assistant whose usage seeded the estimate.
            usage_index = estimate.last_usage_index
        else:
            context_tokens = calculate_context_tokens(last_assistant.usage)

        # pi ``compaction.ts:219-222`` ``shouldCompact``; ``compaction.reserveTokens`` (#469).
        if context_tokens > context_window - policy.reserve_tokens:
            # Issue #4 (FU2) — compaction-boundary staleness guards (pi parity),
            # consulted ONLY once the threshold trips so a non-triggering turn pays
            # no ``get_branch()`` boundary read. ``boundary_ms`` is the latest
            # compaction entry's timestamp in unix-ms (``None`` = no compaction
            # yet). A turn's messages are stamped in seconds (``loop.py``), a rebuilt
            # summary in ms: both are read in ms (:func:`_timestamp_ms`, #565); a
            # message with no timestamp (``None``) is current, never stale.
            boundary_ms = get_latest_compaction_boundary_ms(
                await self._session.get_branch()
            )
            if boundary_ms is not None:
                # Guard A (pi ``agent-session.ts:1781-1789``): a most-recent
                # assistant that predates the latest compaction is stale — its
                # usage reflects pre-compaction context and must not re-trigger
                # compaction on the first prompt after a compaction.
                if (
                    last_assistant is not None
                    and (stamped_ms := _timestamp_ms(last_assistant.timestamp)) is not None
                    and stamped_ms <= boundary_ms
                ):
                    return
                # Guard B (pi ``:1827-1835``): on the error/aborted estimate path
                # the usage source is an EARLIER assistant; skip if THAT message
                # predates the boundary (its usage is stale).
                if usage_index is not None:
                    usage_msg = self._state.messages[usage_index]
                    usage_ts = _timestamp_ms(getattr(usage_msg, "timestamp", None))
                    if usage_ts is not None and usage_ts <= boundary_ms:
                        return
            # #334 — an ``abort()`` that landed during the branch read above
            # stops the prompt's tail here, before the summariser is called.
            # This is the only check: ``prompt()`` makes none before calling
            # this, so an abort from before the read is caught here too, one
            # branch read later (pi re-checks after every await of its post-run
            # loop).
            if claim is not None and self._abort_requested:
                return
            try:
                await self.compact(reason="threshold", _claim=claim)
            except Exception as exc:  # noqa: BLE001 — #546: reported, never raised
                # #546 (pi ``_runAutoCompaction``, ``agent-session.ts:3242-3267``
                # @ fdce48eb4): the turn just succeeded and its answer is the
                # prompt's result. A compaction that fails (a summary request
                # past its retries, a cancel, an abort, a raising auth callback
                # or hook) is told on its ``compaction_end`` and logged at DEBUG
                # (:func:`_auto_compaction_failed`); "Nothing to compact" is not.
                if not isinstance(exc, AgentHarnessError):
                    return _auto_compaction_failed("threshold", exc)
                if exc.code == "invalid_state" and "Nothing to compact" in str(exc):
                    return
                _auto_compaction_failed("threshold", exc)

    async def _try_overflow_recovery(
        self, system_prompt: str, *, claim: object | None = None
    ) -> bool:
        """Issue #4 Lane B — overflow-driven compact-and-retry.

        pi parity: ``agent-session.ts:_checkCompaction`` **Case 1** (overflow)
        + ``_runAutoCompaction("overflow", will_retry)``. Called once per pass
        of :meth:`prompt`'s outer recovery loop, AFTER the auto-retry loop has
        drained retriable provider errors. Detects a provider context-overflow
        on the most-recent assistant message and, when recoverable, compacts
        with ``reason="overflow"`` then signals the caller to re-run the failed
        turn (``_run([])``, equivalent to pi's ``agent.continue()``).

        Returns ``True`` iff the caller should re-run the turn.

        Faithful guards:

        - **pi #5720** (already-completed response): a *successful* overflow
          (``stop_reason in {"stop","end_turn"}`` — e.g. z.ai silent overflow)
          already produced an answer that ``_run([])`` cannot continue from, so
          it compacts but does NOT retry (``will_retry=False``).
        - **No infinite retry**: ``_overflow_recovery_attempted`` (reset per
          ``prompt()``) allows at most ONE compact-and-retry per turn; a second
          overflow refuses the re-run (pi ``:1848-1859``).
        - **pi #4811** (nothing eligible to compact): a "Nothing to compact"
          raise from :meth:`compact` is swallowed, no re-run happens, and (#391,
          unlike pi) the failed answer is back, as on every way out but a re-run.
        """

        from aelix_ai.utils.overflow import is_context_overflow

        from aelix_agent_core.session.compaction import (
            get_latest_compaction_boundary_ms,
        )

        # pi ``:1812-1813`` — gated by ``compaction.enabled`` (#469). Also keeps
        # the in-memory backward-compat path (no Session → ``compact()`` raises)
        # and the model-less path a no-op, mirroring :meth:`_check_auto_compaction`.
        if not _compaction_enabled(_compaction_policy(self._settings_manager), self._state):
            return False
        if self._session is None:
            return False
        model = self._state.model
        if model is None:
            return False
        context_window = getattr(model, "context_window", 0) or 0

        last_assistant: AssistantMessage | None = None
        for msg in reversed(self._state.messages):
            if isinstance(msg, AssistantMessage):
                last_assistant = msg
                break
        if last_assistant is None:
            return False

        # pi ``:1824-1825`` — skip an overflow attributed to a DIFFERENT model
        # (the user may have switched to a larger-context model after the error).
        # Aelix adapters do not always populate the provider/model provenance
        # trio (``messages.py``: Sprint 6a leaves it ``None``), so absent
        # provenance is treated as same-model — an explicit mismatch still skips.
        msg_provider = getattr(last_assistant, "provider", None)
        msg_model = getattr(last_assistant, "model", None)
        has_provenance = msg_provider is not None and msg_model is not None
        if has_provenance and (
            msg_provider != getattr(model, "provider", None)
            or msg_model != getattr(model, "id", None)
        ):
            return False

        # #379 review round 3: a setup failure carries the token endpoint's words,
        # not the model's; it is never an overflow, whatever a hook made its text.
        failure = self._setup_failure
        if failure is not None and last_assistant is failure.message:
            return False
        if not is_context_overflow(_as_described(self, last_assistant), context_window):  # #572
            return False

        # Issue #4 (FU2 Guard A) — pi ``agent-session.ts:1781-1789``. Skip when the
        # most-recent assistant predates the latest compaction: a stale
        # pre-compaction error must not re-trigger overflow recovery on the first
        # prompt after a compaction. A fresh overflow error is stamped after the
        # boundary (in seconds, read in ms by :func:`_timestamp_ms`, #565), so it
        # still recovers; only a message from before the boundary is skipped.
        # Placed AFTER the overflow check so this per-turn recovery pass pays the
        # ``get_branch()`` boundary read ONLY when an overflow is actually present.
        boundary_ms = get_latest_compaction_boundary_ms(
            await self._session.get_branch()
        )
        if (
            boundary_ms is not None
            and (stamped_ms := _timestamp_ms(last_assistant.timestamp)) is not None
            and stamped_ms <= boundary_ms
        ):
            return False
        # #334 — an ``abort()`` during the read above: no compaction, no re-run
        # (see the same check in :meth:`_check_auto_compaction`).
        if claim is not None and self._abort_requested:
            return False

        # pi ``:1842`` — ``will_retry = stopReason !== "stop"``. Aelix's Anthropic
        # adapter emits ``"end_turn"`` (not ``"stop"``) for a completed answer,
        # so both count as "completed, do not retry" (pi #5720).
        will_retry = last_assistant.stop_reason not in ("stop", "end_turn")

        if not will_retry:
            # pi ``:1844-1846`` — silent overflow on a completed answer: compact
            # to shrink context for the NEXT turn, but do not re-run this one.
            try:
                await self.compact(reason="overflow", will_retry=False, _claim=claim)
            except Exception as exc:  # noqa: BLE001 — #546: an auth callback's raise too
                if getattr(exc, "code", None) == "invalid_state" and "Nothing to compact" in str(exc):
                    return False
                _log.debug("overflow compaction (no-retry) failed: %r", exc, exc_info=True)
            return False

        # pi ``:1848-1859`` — already recovered once this turn; refuse a second
        # compact-and-retry so a persistently-overflowing turn cannot loop.
        if self._overflow_recovery_attempted:
            _log.debug(
                "context-overflow recovery already attempted this turn; refusing re-run"
            )
            return False
        self._overflow_recovery_attempted = True

        # pi ``:1862-1867`` — drop the error assistant from the live context
        # before the retry (it remains in session history). The retry re-runs
        # from the compacted pre-error context. #391: every way out that does
        # not re-run puts it back (:func:`_restore_failed_answer`).
        failed = _drop_failed_answer(self._state)

        # pi ``:1868`` — ``runAutoCompaction("overflow", will_retry=True)``.
        try:
            await self.compact(reason="overflow", will_retry=True, _claim=claim)
        except BaseException as exc:  # #391: a cancel too, re-raised; #546: any raise
            _restore_failed_answer(self._state, failed, context_window, harness=self)
            if not isinstance(exc, Exception):
                raise
            # pi ``:1931-1934`` / #4811 (nothing to compact), ``:2054-2069`` (failed): no retry.
            if not (getattr(exc, "code", None) == "invalid_state" and "Nothing to compact" in str(exc)):
                _log.debug("overflow compaction failed: %r", exc, exc_info=True)
            return False

        # Issue #4 (FU1) — pi ``agent-session.ts:1988-1994`` (willRetry branch).
        # ``compact()`` rebuilt ``_state.messages`` from the session branch, which
        # RE-ADDS the trailing overflow message (still persisted in history, the
        # FIRST pop above only removed it from the LIVE list) as the last kept-tail
        # entry. Pop it a SECOND time AFTER the rebuild so the re-run does not
        # replay it. Guard on ``is_context_overflow`` (not pi's ``stopReason ==
        # "error"``) so it also drops a ``"length"`` overflow (Case 3 in
        # ``overflow.py``); a legitimate trailing assistant is never an overflow.
        # #572: read as its adapter described it, as the check that got here was.
        if (
            self._state.messages
            and isinstance(self._state.messages[-1], AssistantMessage)
            and is_context_overflow(_as_described(self, self._state.messages[-1]), context_window)
        ):
            self._state.messages.pop()
        # #391 — an abort during the compaction: no re-run, so the answer is back.
        if claim is not None and self._abort_requested:
            _restore_failed_answer(self._state, failed, context_window, harness=self)
            return False
        return True

    # === Sprint 6h₂₀ (ADR-0128) — auto-retry state machine ====================

    async def _emit_to_subscribers(
        self, event: Any, stream_id: str | None = None, outcome: TranscriptOutcome | None = None
    ) -> None:
        """Deliver the classic event and its private transcript observation."""
        for listener in list(self._listeners):
            try:
                if isinstance(listener, _TranscriptListener):
                    listener.callback(event, stream_id, outcome)
                    continue
                raw = listener(event)
                if inspect.isawaitable(raw):
                    await raw
            except Exception:  # noqa: BLE001 — listener errors must not break
                _log.debug("subscriber listener raised", exc_info=True)

    def _is_retryable_error(self, message: Any) -> bool:
        """pi parity ``agent-session.ts:2484-2488`` ``_isRetryableError``.

        Returns True only when the assistant ``stop_reason == "error"`` and the
        ``error_message`` matches the retriable regex (network / rate-limit /
        5xx / etc.) AND the message is **not** a context overflow.

        pi ``:2486`` short-circuits ``isContextOverflow(message, contextWindow)``
        to ``false`` first: context overflow is recovered by compact-and-retry
        (:meth:`_try_overflow_recovery`), NOT this backoff retry loop. A provider
        that wraps an overflow in a retryable-looking envelope (e.g. "Provider
        returned error: ...maximum context length is 200000 tokens") matches
        BOTH the retryable regex and an overflow pattern; excluding overflow here
        routes it straight to overflow recovery instead of burning the auto-retry
        budget re-running the same oversized context.
        """

        from aelix_ai.utils.overflow import classifier_text_of, is_context_overflow

        # #379: a setup failure the harness recorded is decided by the auth
        # callback's answer it kept (a stored OAuth refresh whose token endpoint
        # answered 429/500/502/503/504/520/524 or could not be reached), never
        # by the message's text or type - a ``message_end`` hook may rebuild
        # both (review round 3), and the text is the token server's words.
        # ``None`` (a refusal inside a retry sequence) is never retried.
        failure = self._setup_failure
        if failure is not None and message is failure.message:
            return failure.retry_reason is not None
        # #572: classified as its adapter described it, whatever a hook rebuilt.
        message = _as_described(self, message)

        # pi ``:2486`` — context overflow is handled by compaction, not retry.
        model = self._state.model
        context_window = (
            (getattr(model, "context_window", 0) or 0) if model is not None else 0
        )
        if is_context_overflow(message, context_window):
            return False

        if getattr(message, "stop_reason", None) != "error":
            return False
        err = getattr(message, "error_message", None)
        if not err:
            return False
        verdict = _retry_verdict(err)  # #551 / #572: a TLS verification failure
        if verdict is not None:
            return verdict == "resend"
        return _RETRYABLE_ERROR_PATTERN.search(classifier_text_of(err)) is not None  # #186

    async def _close_retry_sequence_on_raise(self, exc: BaseException) -> None:
        """End an open retry sequence that a raise is leaving (#379 review round 2).

        The #147 arm in :meth:`prompt` closes a sequence that ends on an
        assistant message; this closes one that ends on a raise instead: the
        counter is reset first (a subscriber must not read the stale value, and
        the next prompt must start at attempt 1), then ``auto_retry_end
        {success: False}`` is emitted once with the raise's text, so the TUI
        clears its widget and restores its interrupt handler. A no-op when no
        sequence is open (the backoff's own max/abort paths already closed it).
        """

        if self._retry_attempt <= 0:
            return
        from aelix_agent_core.types import AutoRetryEndEvent

        attempt = self._retry_attempt
        self._retry_attempt = 0
        await self._emit_to_subscribers(
            AutoRetryEndEvent(
                success=False,
                attempt=attempt,
                final_error=str(exc) or type(exc).__name__,
            )
        )

    async def _handle_retryable_error(self, message: Any) -> bool:
        """pi parity ``agent-session.ts:2432-2506`` ``_handleRetryableError``.

        Emits ``auto_retry_start`` + sleeps ``min(base * 2^(attempt-1), cap)``
        (2s/4s/8s by default) + supports mid-sleep abort via :meth:`abort_retry`.
        On max-retries-exceeded or abort, emits ``auto_retry_end {success: False}``
        and returns False; True when the caller should re-run the turn. #408: the
        values come from settings.json ``retry``, read now (``_auto_retry_policy``).
        """

        from aelix_agent_core.types import AutoRetryEndEvent, AutoRetryStartEvent

        if not _retry_enabled(policy := _auto_retry_policy(self._settings_manager), self._state):
            return False

        # W-review MEDIUM-1: clear the abort flag at retry entry so it tracks
        # the CURRENT retry's cancellation state — not a stale ``True`` from a
        # prior session. pi parity: pi's ``_retryAbortController`` is recreated
        # per retry (``agent-session.ts:2479``).
        self._state.retry_aborted = False

        self._retry_attempt += 1
        if self._retry_attempt > policy.max_retries:
            # pi ``:2447-2453``: max retries exceeded — emit final failure + reset. With
            # ``maxRetries: 0`` no sequence started: no end (pi's needs ``_retryAttempt > 0``).
            attempt, self._retry_attempt = self._retry_attempt - 1, 0
            if attempt > 0:
                await self._emit_to_subscribers(
                    AutoRetryEndEvent(
                        success=False, attempt=attempt,
                        final_error=getattr(message, "error_message", None),
                    )
                )
            return False

        # pi ``:2458``: ``delayMs = baseDelayMs * 2^(attempt-1)``, capped (``retryDelayMs``).
        delay_ms = policy.delay_ms(self._retry_attempt)
        await self._emit_to_subscribers(
            AutoRetryStartEvent(
                attempt=self._retry_attempt,
                max_attempts=policy.max_retries,
                delay_ms=delay_ms,
                error_message=getattr(message, "error_message", "") or "Unknown error",
            )
        )

        # pi ``:2473-2476``: remove the error message from agent state (keep in
        # session history). The next turn re-runs from the pre-error context.
        if self._state.messages and isinstance(
            self._state.messages[-1], AssistantMessage
        ):
            self._state.messages.pop()

        # pi ``:2479-2495``: ``await sleep(delayMs, abortSignal)``. asyncio
        # equivalent: ``_retry_backoff_aborted`` (wait on the abort event, then
        # read it and the abort flag - True means this retry was cancelled).
        self._retry_abort_event = asyncio.Event()
        # #334 — an ``abort_retry()`` (or ``abort()``, which calls it) made
        # while the ``auto_retry_start`` emit above was awaiting an async
        # subscriber found no event to set, only ``retry_aborted`` (reset at
        # this method's entry). It is this retry's cancellation, so it counts:
        # before this line the whole backoff ran and the re-run still reached
        # the provider — measured with ``dispose()`` there at a 1 s base delay:
        # it returned 1.00 s after the subscriber released, provider calls 2.
        if self._state.retry_aborted:
            self._retry_abort_event.set()
        try:
            # #408 review round 2: settings can now ask for a 0 ms wait, and
            # ``wait_for(..., timeout=0)`` raised TimeoutError even with the
            # event already set - the abort was lost and the turn sent again.
            aborted = await _retry_backoff_aborted(
                self, self._retry_abort_event, delay_ms
            )
        finally:
            self._retry_abort_event = None

        if aborted:
            # pi ``:2484-2492``: abort during sleep → emit cancel + reset.
            attempt = self._retry_attempt
            self._retry_attempt = 0
            await self._emit_to_subscribers(
                AutoRetryEndEvent(
                    success=False, attempt=attempt, final_error="Retry cancelled"
                )
            )
            return False

        return True

    async def navigate_tree(
        self,
        target_id: str | None,
        options: NavigateTreeOptions | None = None,
    ) -> NavigateTreeResult:
        """Pi ``navigateTree()`` (``agent-harness.ts:747-867``, Sprint 4b §C).

        Phase flow:

        1. Guard busy → raise :class:`AgentHarnessError("busy")` if not idle.
        2. Flip ``self._phase`` to ``"branch_summary"``; clear idle event.
        3. ``target_id is None`` → noop, return ``cancelled=False``.
        4. Resolve target entry. ``user_message`` / ``custom_message`` →
           editor branch: extract text + parent_id (Pi ``:760-780``).
        5. Build :class:`BranchSummaryPreparation`; emit
           :class:`SessionBeforeTreeHookEvent` (P-18 payload with ``signal``).
        6. If reducer returned ``cancel=True`` → return ``cancelled=True``.
        7. If ``options.summarize`` AND no hook-provided summary AND entries
           are non-empty → call :func:`generate_branch_summary`.
        8. :meth:`Session.move_to` with the summary dict.
        9. Emit :class:`SessionTreeHookEvent` (P-19 ``new_leaf_id: str | None``).
        10. ``finally``: restore ``self._phase = "idle"``.
        """

        from aelix_agent_core.session.branch_summarization import (
            BranchSummaryPreparation,
            collect_entries_for_branch_summary,
            generate_branch_summary,
        )

        if self._phase != "idle":
            raise AgentHarnessError(
                "busy",
                f"navigate_tree() requires idle harness (phase={self._phase!r})",
            )
        if self._turn_gate is not None and options is not None and options.summarize:
            # #367 — the turn gate (:meth:`hold_turns`): a branch summary is a
            # request; a plain navigation sends nothing and is not refused.
            raise AgentHarnessError("invalid_state", self._turn_gate)
        if self._session is None:
            raise AgentHarnessError(
                "invalid_state",
                "navigate_tree() requires options.session to be attached",
            )
        if target_id is None:
            return NavigateTreeResult(cancelled=False)
        # #347 — from here an abort is this navigation's, as in a public :meth:`compact`.
        self._abort_requested = self._withdraw_requested = False
        self._phase = "branch_summary"
        self._idle_event.clear()
        try:
            # #334 — writes a cancelled prompt left queued land on the branch
            # they were made on, before the leaf moves
            # (see :meth:`_drain_pending_session_writes`).
            await self._drain_pending_session_writes()
            old_leaf_id = await self._session.get_leaf_id()
            if old_leaf_id == target_id:
                return NavigateTreeResult(cancelled=False)
            target_entry = await self._session.get_entry(target_id)
            if target_entry is None:
                raise AgentHarnessError(
                    "invalid_argument", f"Entry {target_id} not found"
                )
            entries, common_ancestor_id = await collect_entries_for_branch_summary(
                self._session, old_leaf_id, target_id
            )
            opts = options or NavigateTreeOptions()
            preparation = BranchSummaryPreparation(
                target_id=target_id,
                old_leaf_id=old_leaf_id,
                common_ancestor_id=common_ancestor_id,
                entries_to_summarize=list(entries),
                user_wants_summary=opts.summarize,
                custom_instructions=opts.custom_instructions,
                replace_instructions=opts.replace_instructions,
                label=opts.label,
            )
            try:
                hook_result = await self._hooks.emit(
                    SessionBeforeTreeHookEvent(
                        preparation=preparation,
                        signal=None,
                    )
                )
            except Exception as exc:
                raise AgentHarnessError(
                    "hook",
                    f"session_before_tree hook handler raised: {exc}",
                ) from exc
            if isinstance(hook_result, SessionBeforeTreeResult) and hook_result.cancel:
                return NavigateTreeResult(cancelled=True)
            summary_dict_override: dict[str, Any] | None = None
            summary_text: str | None = None
            summary_details: Any | None = None
            from_hook_summary = False
            if (
                isinstance(hook_result, SessionBeforeTreeResult)
                and hook_result.summary is not None
            ):
                summary_dict_override = hook_result.summary
                summary_text = summary_dict_override.get("summary")
                summary_details = summary_dict_override.get("details")
                from_hook_summary = True
            if (
                summary_text is None
                and opts.summarize
                and len(entries) > 0
            ):
                try:
                    _stop_compaction_if_aborted(self)
                    summary_text = await _stopped_by_abort(
                        self,
                        _with_summary_retry(  # #409: retried as the turn is
                            self,
                            generate_branch_summary,
                            entries,
                            opts.custom_instructions,
                            replace_instructions=opts.replace_instructions,
                            _summarizer_override=(
                                self._options._branch_summarizer_override
                            ),
                        ),
                    )
                    _stop_compaction_if_aborted(self)  # returned as the abort landed, or swallowed it
                except _CompactionCancelled:  # #347: the leaf stays, as pi's ``aborted``
                    return NavigateTreeResult(cancelled=True)
            # Editor-branch extraction (Pi `:760-780`): user_message /
            # custom_message → resolve new_leaf_id to parent_id + extract text.
            editor_text: str | None = None
            new_leaf_id: str | None
            if (
                target_entry.type == "message"
                and target_entry.message.role == "user"  # type: ignore[union-attr]
            ):
                new_leaf_id = target_entry.parent_id
                editor_text = _extract_text_content(
                    target_entry.message.content  # type: ignore[union-attr]
                )
            elif target_entry.type == "custom_message":
                new_leaf_id = target_entry.parent_id
                editor_text = _extract_text_content(target_entry.content)  # type: ignore[union-attr]
            else:
                new_leaf_id = target_id
            summary_payload: dict[str, Any] | None = None
            if summary_text:
                summary_payload = {
                    "summary": summary_text,
                    "details": summary_details,
                    "from_hook": from_hook_summary,
                }
            summary_id = await self._session.move_to(
                new_leaf_id, summary=summary_payload
            )
            summary_entry: Any | None = None
            if summary_id is not None:
                stored = await self._session.get_entry(summary_id)
                if stored is not None and stored.type == "branch_summary":
                    summary_entry = stored
            new_leaf_after = await self._session.get_leaf_id()
            try:
                await self._hooks.emit(
                    SessionTreeHookEvent(
                        new_leaf_id=new_leaf_after,
                        old_leaf_id=old_leaf_id,
                        summary_entry=summary_entry,
                        from_hook=from_hook_summary,
                    )
                )
            except Exception as exc:
                raise AgentHarnessError(
                    "hook",
                    f"session_tree hook handler raised: {exc}",
                ) from exc
            return NavigateTreeResult(
                cancelled=False,
                editor_text=editor_text,
                summary_entry=summary_entry,
            )
        finally:
            self._phase = "idle"
            self._idle_event.set()

    async def _emit_queue_update(self) -> None:
        """Helper: emit ``QueueUpdateHookEvent`` with current queue snapshots."""

        try:
            await self._hooks.emit(
                QueueUpdateHookEvent(
                    steer=list(self._steering_queue._messages),
                    follow_up=list(self._follow_up_queue._messages),
                    next_turn=list(self._next_turn_queue),
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"queue_update hook handler raised: {exc}",
            ) from exc

    # === Sprint 3b — 8 setters (Pi parity, agent-harness.ts:704-776) ===

    def _records_model(self, model: Model) -> bool:
        """Is ``model`` a selection the session should record (#376)?

        Not a placeholder: a model whose resolution never named a protocol
        (``api`` ``"unknown"``, the :class:`Model` default, or empty) — the
        late-provider hold's ``Model(id, provider)`` (#367, ADR-0250 §2.11), an
        unresolved route — or one with no provider or id. Restoring such a
        record could only fall back, and recording the hold's placeholder
        would name the late provider the hold keeps the session off. Nor a
        model set while turns are held (:meth:`hold_turns`): the CLI holds
        them while a pending launch or a held rebuild runs ``session_start``
        and while it applies a hold, and a model a handler sets there is put
        back to the placeholder, so it was never the session's.
        """

        if self._turn_gate is not None:
            return False
        return (
            getattr(model, "api", None) not in ("", "unknown")
            and bool(getattr(model, "provider", ""))
            and bool(getattr(model, "id", ""))
        )

    async def set_model(self, model: Model) -> None:
        """Replace the active model. Pi: ``agent-harness.ts:704-718``.

        Emits :class:`ModelSelectHookEvent`. When called during a turn the
        change is also queued onto ``_pending_session_writes`` so the eventual
        Session ADR-0022 path can persist it (Phase 2.2). State mutation is
        immediate either way.

        Issue #376 — an IDLE change is written to the session too, as #198 did
        for the thinking level. pi's ``AgentSession.setModel`` appends a
        ``model_change`` on every call (``agent-session.ts:2485`` at
        ``pi@1cedd3272``); here only the in-turn queue did, while every caller
        a user reaches (the ``/model`` picker, ``/model <id>``, ``/agents use``,
        an extension's ``setModel`` between turns) runs idle — so ``/model X``
        then quitting reopened on the model the session's last answer named.
        :meth:`_records_model` keeps placeholders out, in a turn too. Unlike the
        thinking level it is not gated on a change: the live model can be one the
        session never recorded (this class writes no ``model_change`` for a launch
        model; the CLI records a new session's, ``cli/entry.py``
        ``_record_session_start_model``, #413), and re-picking it makes it the
        record. The idle append runs after the emit and only while the state still
        holds ``model``: a ``model_select`` handler that refuses it (the raise) or
        answers with a ``set_model`` of its own (which records that one) leaves none.
        """

        previous = self._state.model
        self._state.model = model
        if self._phase == "turn" and self._records_model(model):
            # #376 — the PROVIDER, as pi records it (``appendModelChange(
            # model.provider, model.id)``). This wrote ``model.api`` here
            # (``anthropic-messages``), a name no provider has, so the session
            # restore read a record it could not resolve.
            self._pending_session_writes.append(
                PendingModelChangeWrite(
                    provider=getattr(model, "provider", ""),
                    model_id=getattr(model, "id", ""),
                )
            )
        try:
            await self._hooks.emit(
                ModelSelectHookEvent(
                    model=model, previous_model=previous, source="set"
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"model_select hook handler raised: {exc}",
            ) from exc
        if (
            self._phase != "turn"
            and self._session is not None
            and self._state.model is model
            and self._records_model(model)
        ):
            write = PendingModelChangeWrite(
                provider=getattr(model, "provider", ""),
                model_id=getattr(model, "id", ""),
            )
            if self._pending_session_writes or self._drain_lock.locked():
                # #334's ordering, as ``set_thinking_level`` keeps it: behind an
                # older queued write, never ahead of it.
                self._pending_session_writes.append(write)
                if self._phase == "idle":
                    await self._drain_pending_session_writes()
            else:
                from aelix_agent_core.session.storage import SessionError

                try:
                    await self._session.append_model_change(write.provider, write.model_id)
                except SessionError as exc:
                    # A session another terminal owns (#137, ADR-0244): this one
                    # switches its live model and records nothing — ``/model``
                    # worked here before #376 and must not start failing.
                    if exc.code != "read_only":
                        raise

    async def set_thinking_level(self, level: str) -> None:
        """Replace the thinking level. Pi: ``agent-harness.ts:720-733``
        (state + emit; the SESSION APPEND below is Aelix-side — pi does it in
        its product layer, ``coding-agent/src/core/agent-session.ts:1793-1815``
        at ``pi@da840b6``, and its harness only declares the setter).

        Issue #198 — an idle change is written to the session too. Measured on
        ``main`` before the fix: with ``_phase == "idle"`` this mutated
        ``_state.thinking_level`` to ``"high"`` and left the session's entry
        list EMPTY (``build_context().thinking_level`` still ``"off"``), because
        the pending queue below is only drained by
        :meth:`flush_pending_session_writes` at the end of a turn. Every caller a
        user actually reaches — the ``/thinking`` picker, the ``/settings`` row,
        the startup seed, ``/agents use`` — runs idle, so the level a session ran
        at was never recorded and both resume seams had nothing to read.

        Two orderings matter. The append runs AFTER the emit, so a level a
        ``thinking_level_select`` handler refuses (the raise below) leaves no
        entry — ``/agents use`` rolls such a level back by writing
        :class:`AgentState` directly (``agents/service.py``), which cannot undo a
        session append. And it is gated on an actual CHANGE (pi's ``isChanging``)
        so re-selecting the live level in the picker does not grow the JSONL.
        Divergence from pi, which appends BEFORE the emit and appends the
        CLAMPED level: this setter does not clamp, and refuses a non-level (#949,
        :func:`_refuse_a_non_level`); the restore seams clamp (ADR-0235, ADR-0239).
        """
        _refuse_a_non_level(level)
        previous = self._state.thinking_level
        self._state.thinking_level = level
        if self._phase == "turn":
            self._pending_session_writes.append(
                PendingThinkingLevelChangeWrite(thinking_level=level)
            )
        try:
            await self._hooks.emit(
                ThinkingLevelSelectHookEvent(level=level, previous_level=previous)
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"thinking_level_select hook handler raised: {exc}",
            ) from exc
        if self._phase != "turn" and self._session is not None and level != previous:
            if self._pending_session_writes or self._drain_lock.locked():
                # #334 — an older write is still queued (a prompt cancelled in
                # its release flush left it there) or being appended by a
                # drain: a direct append would land ahead of it, and a resume
                # would restore the older level. Go behind it instead. On an
                # idle harness drain now; in a nested compaction the prompt's
                # release writes it, and in a public compaction or tree
                # navigation it waits, in order, for the next drain (the next
                # prompt, idle setter, compaction, navigation or dispose()).
                # (#314's double record is untouched: a call parked in the
                # hook above still re-reads the phase here.)
                self._pending_session_writes.append(
                    PendingThinkingLevelChangeWrite(thinking_level=level)
                )
                if self._phase == "idle":
                    await self._drain_pending_session_writes()
            else:
                await self._session.append_thinking_level_change(level)

    async def set_active_tools(self, tool_names: list[str]) -> None:
        """Public async wrapper over the F-9 sync action.

        Pi: ``agent-harness.ts:875-882``. Pi ``setActiveTools`` validates
        + assigns only — no event emission, no pending push. Aelix mirrors
        that exactly (P-4 spec verdict + P-11 reversal in Sprint 4a).

        **P-11 reversal (Sprint 4a, ADR-0022):** the prior Sprint 3b W4
        MAJOR-1 push site has been **removed**. Verified at SHA 734e08e Pi
        ``setActiveTools`` does NOT push to ``pendingSessionWrites`` and
        ``flushPendingSessionWrites`` has NO ``active_tools_change`` case.
        The active-set is a per-process runtime concept in Pi — restoration
        is via ``options.activeToolNames`` on harness construction, not
        session replay.

        #510 (ADR-0283): the run's :class:`ToolPolicy` applies — a name the
        policy keeps off (excluded, locked off, saved off) is dropped, never
        raised on; an unknown name still raises (F-9).
        """

        self._action_set_active_tools(tool_names)

    # === #510 (ADR-0283) — the tool policy ===================================

    @property
    def tool_policy(self) -> ToolPolicy:
        """The rules every registry and active-set change is committed under."""

        return self._tool_policy

    def excluded_tools(self) -> list[tuple[AgentTool, str]]:
        """The tools the policy keeps out of the registry, with why, in registration order."""

        return list(self._excluded_tools.values())

    def tool_refusal(self, name: str) -> str | None:
        """Why *name* cannot be on at all this run (excluded, locked off), or ``None`` (RPC's)."""

        return self._tool_policy.run_refusal(name)

    def set_tool_policy(
        self,
        policy: ToolPolicy,
        *,
        turn_on: tuple[str, ...] | list[str] = (),
        strict: bool = False,
    ) -> None:
        """Install *policy*, then commit the live set clamped to it, plus *turn_on*.

        A DELTA, not a reseed (owner decision 2): the set keeps what is active
        now — an extension's narrowing survives — loses what the new policy
        keeps off, and gains *turn_on* (the names a panel turned back on) where
        the policy allows them. ``strict`` computes the prompt first and
        raises what the rebuilder raises, changing nothing (ADR-0279 D7).
        """

        current = self._action_get_active_tools()
        target = current + [n for n in turn_on if n not in current]
        self._commit_tools(self._full_registry(), target, policy=policy, strict=strict)

    def restore_active_tools(
        self, names: list[str] | None, *, policy: ToolPolicy | None = None
    ) -> None:
        """Make *names* the active set as far as the policy allows; ``None`` is every tool.

        For callers that put back a set they saved — ``/agents use``'s
        rollback, ``/reload``'s round trip: a name no longer registered is
        dropped instead of raised on, and *policy*, when given, is installed
        with it.
        """

        self._commit_tools(self._full_registry(), names, policy=policy)

    def _full_registry(self) -> list[AgentTool]:
        """The registry with the tools the policy excluded, for a commit that re-applies it."""

        registered = {t.name for t in self._state.tools}
        return list(self._state.tools) + [
            tool for tool, _reason in self._excluded_tools.values() if tool.name not in registered
        ]

    def _commit_tools(
        self,
        registry: list[AgentTool],
        active: list[str] | None,
        *,
        rebuild: bool = True,
        strict: bool = False,
        policy: ToolPolicy | None = None,
    ) -> None:
        """THE ONE WRITER of ``state.tools`` and ``state.active_tool_names`` (#510, C7).

        1. Filter *registry* by the policy's exclusions, recording each name it
           kept out and why (:meth:`excluded_tools`).
        2. The active set: *active* (``None`` = every tool) restricted to the
           registry and to what the policy allows — a locked-off or saved-off
           name is dropped, a locked-on one stays as asked. ``None`` stays
           ``None`` while the policy keeps nothing off, so an unrestricted
           harness looks exactly as it did before the policy existed.
        3. Assign both, then rebuild the prompt (#120) — or, with *strict*,
           compute the prompt BEFORE assigning and let a rebuilder failure
           raise with nothing changed.

        ``tests/cli/test_prompt_tool_honesty.py`` holds an AST gate: nothing
        else in ``packages/`` assigns a harness's ``tools`` or
        ``active_tool_names``, constructs its state with tools, or replaces it.
        """

        rules = policy if policy is not None else self._tool_policy
        kept: list[AgentTool] = []
        excluded: dict[str, tuple[AgentTool, str]] = {}
        seen_tools: set[str] = set()
        for tool in registry:
            if tool.name in seen_tools:
                continue
            seen_tools.add(tool.name)
            reason = rules.excluded(tool.name)
            if reason is not None:
                excluded[tool.name] = (tool, reason)
                continue
            kept.append(tool)
        names = [t.name for t in kept]
        new_active: list[str] | None
        if active is None:
            new_active = [n for n in names if rules.allows(n)] if rules.restricts(names) else None
        else:
            registered = set(names)
            new_active = []
            seen: set[str] = set()
            dropped: list[str] = []
            for name in active:
                if name in seen:
                    continue
                seen.add(name)
                if name in registered and rules.allows(name):
                    new_active.append(name)
                elif name in registered or name in excluded:
                    dropped.append(name)
            if dropped:
                _log.debug("tool policy kept these off: %s", dropped)
        prompt: str | None = None
        rebuilder = self._system_prompt_rebuilder
        if strict and rebuilder is not None:
            allowed = set(new_active) if new_active is not None else None
            prompt = rebuilder([t for t in kept if allowed is None or t.name in allowed])
        self._tool_policy = rules
        self._excluded_tools = excluded
        self._state.tools = kept
        self._state.active_tool_names = new_active
        if prompt is not None:
            self._state.system_prompt = prompt
        elif rebuild:
            self._rebuild_system_prompt()

    def _prompt_tools(self) -> list[AgentTool]:
        """The active tools, in registry order — what a rebuilt prompt describes."""

        active = self._state.active_tool_names
        if active is None:
            return list(self._state.tools)
        allowed = set(active)
        return [t for t in self._state.tools if t.name in allowed]

    def prepare_system_prompt(self) -> str | None:
        """The prompt a rebuild would install now — computed, NOT installed (#511).

        Aelix-additive. :meth:`rebuild_system_prompt` swallows a failing
        ``system_prompt_rebuilder`` and keeps the old prompt, which is right for
        a tool registration and wrong for a caller that must not report a
        change as applied when the prompt still describes the old state
        (ADR-0279 D7). This RAISES what the rebuilder raises and changes
        nothing; the caller commits the result to ``state.system_prompt`` along
        with whatever the rebuilder read. ``None`` when no rebuilder was
        supplied.
        """

        rebuilder = self._system_prompt_rebuilder
        if rebuilder is None:
            return None
        return rebuilder(self._prompt_tools())

    def rebuild_system_prompt(self) -> None:
        """Re-derive ``state.system_prompt`` from the active tools (issue #120).

        The public face of :meth:`_rebuild_system_prompt`, for the one caller
        that changes what the prompt should say WITHOUT changing the active
        set: a build whose tool registry grew because extensions registered
        after the prompt was first composed. Every other path reaches the
        rebuild through :meth:`set_active_tools` or the extension-tool refresh.

        A no-op when no ``system_prompt_rebuilder`` was supplied.
        """

        self._rebuild_system_prompt()

    def set_steering_mode(self, mode: str) -> None:
        """Pi parity: ``session.setSteeringMode``
        (``rpc-mode.ts:498-501`` + ``agent-session.ts:1587-1592``).

        Sprint 6h₂ (P-248 / P-253): sync setter — runtime-validates the
        ``mode`` argument (Pi narrows at compile time; Aelix mirrors via
        :exc:`ValueError`). Updates :attr:`AgentState.steering_mode` AND
        the existing :class:`_MessageQueue` instance's mode via
        :meth:`_MessageQueue.set_mode` so subsequent drains observe the
        new mode immediately.

        No event emitted — Pi parity (P-4 setter-no-emit rule).

        Sprint 6h₂ W6 (W4 LOW-3): post-validation, the local ``mode`` is
        narrowed via :func:`typing.cast` to :class:`QueueMode` so the
        downstream assignments stay type-checker-clean without
        ``type: ignore`` comments.
        """

        from typing import cast

        if mode not in ("all", "one-at-a-time"):
            raise ValueError(
                f"steering_mode must be 'all' or 'one-at-a-time', got {mode!r}"
            )
        narrowed = cast(QueueMode, mode)
        self._state.steering_mode = narrowed
        self._steering_queue.set_mode(narrowed)

    def set_follow_up_mode(self, mode: str) -> None:
        """Pi parity: ``session.setFollowUpMode``
        (``rpc-mode.ts:503-506`` + ``agent-session.ts:1594-1599``).

        Sprint 6h₂ (P-248 / P-253): sync setter — see
        :meth:`set_steering_mode` for the rationale.
        """

        from typing import cast

        if mode not in ("all", "one-at-a-time"):
            raise ValueError(
                f"follow_up_mode must be 'all' or 'one-at-a-time', got {mode!r}"
            )
        narrowed = cast(QueueMode, mode)
        self._state.follow_up_mode = narrowed
        self._follow_up_queue.set_mode(narrowed)

    async def cycle_thinking_level(self) -> str | None:
        """Pi parity: ``session.cycleThinkingLevel``
        (``rpc-mode.ts:486-490`` + ``agent-session.ts:1537-1548``).

        Sprint 6h₂ (P-247): rotates through
        :func:`aelix_ai.models.get_supported_thinking_levels` for the
        :attr:`current_model`; returns the new level (persisted via
        :meth:`set_thinking_level`) or :data:`None` when the model does not
        reason. P-254: the guard is pi's ``supportsThinking()``
        (``agent-session.ts:1539``, ``!!model.reasoning``), not
        ``len(levels) <= 1``, which also refused a reasoning model whose map
        leaves one level (pi rotates and returns it). ``async`` because
        :meth:`set_thinking_level` is (the RPC handler awaits this).

        #433 review round 2: the live level is FITTED first
        (:func:`aelix_ai.models.clamp_thinking_level`). pi's setter clamps, so
        its live level is always listed (``agent-session.ts:2642-2681`` at
        ``pi@fdce48eb4``); this one does not, so ``--thinking xhigh`` or an RPC
        ``set_thinking_level`` can leave an unlisted level, which fell back to
        index 0: ``xhigh`` on ``claude-opus-4-6`` (``max`` and no ``xhigh``
        since #433) stepped to ``minimal``, where it wrapped to ``off`` before.
        Fitted, it steps as ``max`` does (``/settings`` → Thinking level and
        RPC ``cycle_thinking_level`` call this).
        """

        from aelix_ai.models import clamp_thinking_level, get_supported_thinking_levels

        model = self.current_model
        # Pi parity (P-254): ``agent-session.ts:1539`` ``supportsThinking()``
        # short-circuit (``!!this.model?.reasoning``). No model → no
        # reasoning support → nothing to cycle.
        if model is None or not getattr(model, "reasoning", False):
            return None
        levels = get_supported_thinking_levels(model)
        if not levels:
            return None
        current = self._state.thinking_level or "off"
        current = clamp_thinking_level(model, current) or current
        idx = levels.index(current) if current in levels else 0
        next_level = levels[(idx + 1) % len(levels)]
        await self.set_thinking_level(next_level)
        return next_level

    def set_auto_compaction_enabled(self, enabled: bool) -> None:
        """Pi parity: ``session.setAutoCompactionEnabled``
        (``rpc-mode.ts:516-519`` + ``agent-session.ts:2026-2034``).

        #469: pi's is ``settingsManager.setCompactionEnabled`` - it writes ``compaction.enabled``
        to the GLOBAL settings.json. Same when a manager is attached (as #408's retry). P-4 no-emit.
        """

        _set_compaction_enabled(self._state, self._settings_manager, bool(enabled))

    def set_auto_retry_enabled(self, enabled: bool) -> None:
        """Pi parity: ``session.setAutoRetryEnabled``
        (``rpc-mode.ts:525-528`` + ``agent-session.ts:2540-2545``).

        #408: pi's is ``settingsManager.setRetryEnabled`` - it writes ``retry.enabled``
        to the GLOBAL settings.json. Same when a manager is attached. P-4 no-emit.
        """

        _set_retry_enabled(self._state, self._settings_manager, bool(enabled))

    def abort_retry(self, *, withdraw_unanswered: bool = False) -> None:
        """Pi parity: ``session.abortRetry``
        (``rpc-mode.ts:530-533`` + ``agent-session.ts:2511-2516``).

        Sprint 6h₂₀ (ADR-0128): the retry loop is now ported, so this also
        wakes the in-flight ``asyncio.sleep`` mid-backoff via
        :attr:`_retry_abort_event`. The pre-existing ``retry_aborted`` state
        flag is still set for any consumer still reading it. No-op when no
        retry is in flight.

        ``withdraw_unanswered``: as :meth:`abort` (#654). This is the TUI's Esc in
        the retry countdown; RPC ``abort_retry`` leaves it off, as "stop retrying".
        Left off it changes nothing: :meth:`abort` calls this too, and "stop retrying"
        is no reason to keep what an earlier Esc asked to withdraw. It clears no queue.
        """

        if withdraw_unanswered:
            self._withdraw_requested = True
        self._state.retry_aborted = True
        if self._retry_abort_event is not None:
            self._retry_abort_event.set()

    def register_bash_signal(self, sig: Any) -> None:
        """Register an in-flight :class:`~aelix_coding_agent.tools._abort.AbortSignal`.

        Sprint 3 cooperative-abort: called by the RPC bash handler
        (:func:`~aelix_coding_agent.rpc.rpc_mode._handle_bash`) **before**
        ``ops.exec`` is awaited so that :meth:`abort_bash` can reach the
        signal regardless of which asyncio task is running.
        """

        self._active_bash_signals.add(sig)

    def unregister_bash_signal(self, sig: Any) -> None:
        """Unregister an :class:`~aelix_coding_agent.tools._abort.AbortSignal`.

        Called in the ``finally`` block of the RPC bash handler so the
        registry never leaks stale signals after the exec completes.
        """

        self._active_bash_signals.discard(sig)

    def abort_bash(self) -> None:
        """Pi parity: ``session.abortBash``
        (``rpc-mode.ts:544-547`` + ``agent-session.ts:2622-2625``).

        Sprint 6h₂ (P-250) persisted cancel intent via ``_state.bash_aborted``
        as a future-sprint placeholder.  Sprint 3 cooperative-abort (this
        sprint) fulfils that promise: in addition to setting the state flag,
        every :class:`~aelix_coding_agent.tools._abort.AbortSignal` registered
        via :meth:`register_bash_signal` is fired here, causing the watcher
        task inside the in-flight RPC bash exec to kill the subprocess group.
        P-4 setter-no-emit.
        """

        self._state.bash_aborted = True
        for sig in list(self._active_bash_signals):
            sig.abort()

    # === Sprint 6h₃ (ADR-0073) — session inspection methods =================
    # Pi parity: ``session.getSessionStats()``
    # (``agent-session.ts:2901-2945``) and
    # ``session.exportToHtml(outputPath?)``
    # (``coding-agent/src/core/export-html/``). Both methods read in-memory
    # state — they do not mutate the session.

    async def get_session_stats(self) -> Any:
        """Pi parity: ``session.getSessionStats()`` (``agent-session.ts:2901-2945``).

        Sprint 6h₃ (ADR-0073, P-269/P-271): per-role message counts, token
        totals, cost and ``context_usage`` over ``self._state.messages`` — pi's
        ``session.messages``; ``Session`` is a storage wrapper with no message
        list of its own (W6 W4 HIGH, P-292). ``context_usage`` is :data:`None`
        until a model is wired, as pi's ``getContextUsage`` is undefined for an
        unknown model. Returns a frozen
        :class:`aelix_agent_core.harness._session_stats.SessionStats`.

        ADR-0243, #199: the ``aelix.usage`` records on the current branch —
        spend a tool reported for work it ran outside this session's own model
        calls, which no message here carries — are folded into the same totals
        and broken out as ``tool_usage``. They are read over the whole root→leaf
        path, INCLUDING entries before the latest compaction; a record that a
        tree move left off the path stops counting, as its messages do. pi sums
        every entry of the file, every branch (ADR-0235 divergence).
        """

        # Local imports keep the harness import graph free of these modules at
        # load time, the import-cycle policy the rest of the harness follows.
        from aelix_agent_core.harness._session_stats import (
            USAGE_RECORD_TYPE,
            aggregate_session_stats,
        )
        from aelix_agent_core.session.entries import CustomEntry

        messages: list[Any] = list(self._state.messages)
        context_usage = await self._get_context_usage_safe()
        # ONE branch read serves both the compaction check and the records
        # (``_get_context_usage_safe`` reads it for its own reasons): ``[]``
        # without a session, ``None`` when it cannot be read — which
        # ``_cost_is_complete`` turns into a floor and which yields no records.
        branch: list[Any] | None = []
        if self._session is not None:
            try:
                branch = await self._session.get_branch()
            except Exception:  # noqa: BLE001 — unreadable branch → cannot claim complete
                branch = None
        return aggregate_session_stats(
            session_id=self._state.session_id or "",
            messages=messages,
            session_file=self.session_file,  # Sprint 6f P-118 public property
            context_usage=context_usage,
            cost_complete=self._cost_is_complete(branch),
            usage_records=[
                entry.data
                for entry in branch or ()
                if isinstance(entry, CustomEntry)
                and entry.custom_type == USAGE_RECORD_TYPE
            ],
        )

    def _cost_is_complete(self, branch: list[Any] | None) -> bool:
        """Does ``_state.messages`` still cover everything the session spent?

        ``False`` once ``branch`` carries a compaction entry. After a ``/compact``
        (or on resuming a compacted session) ``_state.messages`` holds only the
        post-compaction branch: ``compact`` rebuilds it from
        ``select_display_entries``, which drops everything before
        ``first_kept_entry_id``. The summarized-away turns were still PAID FOR,
        so what remains is real but PARTIAL, and the cost renders as a floor.
        The compaction entry records ``tokens_before`` — a context LEVEL, not a
        per-model spend — so the missing cost is flagged, never invented. Fails
        CLOSED: an unreadable branch (``None``) cannot show that it is complete,
        and "at least $X" stays true either way, whereas an exact figure might
        not. Tool-reported records are read over the whole branch, so this
        judgement does not apply to them.
        """

        from aelix_agent_core.session.compaction import get_latest_compaction_entry

        return branch is not None and get_latest_compaction_entry(branch) is None

    def export_to_html(self, output_path: str | None = None) -> str:
        """Pi parity: ``session.exportToHtml(outputPath?)``
        (``rpc-mode.ts:558-561``).

        Sprint 6h₃ (ADR-0073, P-270/P-279/P-281) ships a minimal HTML
        emitter (:func:`aelix_coding_agent._export_html.export_html`).
        Returns the resolved output path as a string. Pi visual
        fidelity deferred to Sprint 6h₅+ per ADR-0074.

        Pi parity: ``export-html.ts:242-248`` — Pi raises early on
        in-memory or empty sessions. The harness owns the
        precondition checks; the renderer is a pure writer.

        When ``output_path`` is :data:`None`, the default is the
        Pi-shape ``aelix-session-<basename>.html`` cwd-relative path
        (``export-html.ts:273-277``).
        """

        # Pi parity: export-html.ts:242-248 — Pi raises early on
        # in-memory or empty sessions.
        if self._session is None or self.session_file is None:
            raise RuntimeError("Cannot export in-memory session to HTML")
        if not Path(self.session_file).exists():
            raise RuntimeError(
                "Nothing to export yet - start a conversation first"
            )

        # Local import keeps ``aelix_agent_core`` independent of
        # ``aelix_coding_agent`` at module load time (the harness
        # already does this for ``_ExtensionRuntime``).
        from aelix_coding_agent._export_html import export_html

        # Pi parity: Pi's `session.messages` corresponds to Aelix's
        # in-memory `AgentState.messages` (canonical accessor via the
        # `messages` property at line 673). `Session` is a storage
        # wrapper, no `.messages` attr.
        messages: list[Any] = list(self._state.messages)
        title = self._cached_session_name or "Aelix Session"
        session_basename = Path(self.session_file).stem  # strips .jsonl
        return export_html(
            messages,
            output_path,
            title=title,
            session_basename=session_basename,
        )

    async def _get_context_usage_safe(self) -> Any | None:
        """Pi parity: ``getContextUsage`` (``agent-session.ts:2946-2990``).

        Sprint 6h₅c (ADR-0085, P-369) replaces the Sprint 6h₃ stub
        (``return None``) with the real Pi algorithm. The method is
        ``async`` because Aelix :meth:`Session.get_branch` is async (Pi
        ``getBranch()`` is sync); all callers MUST ``await``.

        Algorithm (Pi parity):

          1. Return :data:`None` when no model is bound (or its
             ``context_window`` is zero/missing — Pi probes for a
             positive window before computing).
          2. When the harness has no persisted session, fall back to
             :func:`estimate_context_tokens` over the in-memory message
             list and return the heuristic estimate.
          3. Otherwise, walk the session branch for the latest
             ``compaction`` entry. If a compaction exists but no
             assistant message AFTER it carries a positive
             :attr:`AssistantMessage.usage` token count, Pi returns a
             :class:`ContextUsage(tokens=None, percent=None)` shape —
             a "compaction occurred but no post-compaction usage yet"
             sentinel.
          4. Otherwise compute the heuristic estimate over the
             in-memory messages and return the full
             :class:`ContextUsage` triple.
        """

        from aelix_coding_agent.extensions.api import ContextUsage

        from aelix_agent_core.session.compaction import (
            calculate_context_tokens,
            estimate_context_tokens,
            get_latest_compaction_entry,
        )

        model = self._state.model
        if model is None:
            return None
        context_window = getattr(model, "context_window", 0) or 0
        if context_window <= 0:
            return None

        if self._session is None:
            estimate = estimate_context_tokens(self._state.messages)
            percent = (estimate.tokens / context_window) * 100
            return ContextUsage(
                tokens=estimate.tokens,
                context_window=context_window,
                percent=percent,
            )

        branch_entries = await self._session.get_branch()
        latest_compaction = get_latest_compaction_entry(branch_entries)

        if latest_compaction is not None:
            compaction_idx = branch_entries.index(latest_compaction)
            has_post_compaction_usage = False
            for i in range(len(branch_entries) - 1, compaction_idx, -1):
                entry = branch_entries[i]
                if getattr(entry, "type", None) != "message":
                    continue
                msg = getattr(entry, "message", None)
                if msg is None or getattr(msg, "role", None) != "assistant":
                    continue
                stop = getattr(msg, "stop_reason", None)
                if stop in ("aborted", "error"):
                    continue
                ctx_tokens = calculate_context_tokens(getattr(msg, "usage", None))
                if ctx_tokens > 0:
                    has_post_compaction_usage = True
                break
            if not has_post_compaction_usage:
                return ContextUsage(
                    tokens=None, context_window=context_window, percent=None
                )

        estimate = estimate_context_tokens(self._state.messages)
        percent = (estimate.tokens / context_window) * 100
        return ContextUsage(
            tokens=estimate.tokens,
            context_window=context_window,
            percent=percent,
        )

    # === Sprint 6h₄a (ADR-0075) — session navigation read-only methods =======
    # Pi parity: ``session.getUserMessagesForForking()``
    # (``agent-session.ts:2870-2885``) +
    # ``session.getLastAssistantText()`` (``agent-session.ts:3059-3081``) +
    # ``_extractUserMessageText`` (``agent-session.ts:2887-2896``). All three
    # methods read state only — they do not mutate the session.

    async def get_user_messages_for_forking(self) -> list[Any]:
        """Pi parity: ``session.getUserMessagesForForking()``
        (``agent-session.ts:2870-2885``).

        Sprint 6h₄a (ADR-0075, P-294) — Aelix ``Session.get_entries()`` is
        async so this method must be async. Pi behavior verbatim: walk
        entries, keep only user :class:`MessageEntry` whose extracted text
        is non-empty, return :class:`ForkPointInfo` records preserving
        the source entry order.

        Returns ``list[ForkPointInfo]``; the public annotation is
        ``list[Any]`` to keep the harness import-graph free of the
        ``_fork_point`` module at type-check time (consistent with the
        ``get_session_stats`` Pi-parity pattern from Sprint 6h₃).
        """

        from aelix_agent_core.harness._fork_point import ForkPointInfo
        from aelix_agent_core.session.entries import MessageEntry

        if self._session is None:
            return []
        entries = await self._session.get_entries()
        result: list[ForkPointInfo] = []
        for entry in entries:
            if not isinstance(entry, MessageEntry):
                continue
            msg = entry.message
            if getattr(msg, "role", None) != "user":
                continue
            text = self._extract_user_message_text(getattr(msg, "content", []))
            if text:
                result.append(ForkPointInfo(entry_id=entry.id, text=text))
        return result

    def get_last_assistant_text(self) -> str | None:
        """Pi parity: ``session.getLastAssistantText()``
        (``agent-session.ts:3059-3081``).

        Sprint 6h₄a (ADR-0075, P-297/P-298). Reverse-walk
        ``self._state.messages`` (Pi: ``this.messages.slice().reverse()``)
        skipping assistant messages whose ``stop_reason == "aborted"`` AND
        empty ``content``, concatenate the :class:`TextContent` blocks,
        and return the trimmed text — or :data:`None` when the trimmed
        text is empty.

        P-298 SYNTHESIS: returning :data:`None` (not ``""``) lets the RPC
        handler emit the Pi key-omission wire shape (``data == {}``).
        """

        from aelix_ai.messages import AssistantMessage, TextContent

        last_assistant: AssistantMessage | None = None
        for msg in reversed(self._state.messages):
            if not isinstance(msg, AssistantMessage):
                continue
            if msg.stop_reason == "aborted" and len(msg.content) == 0:
                continue
            last_assistant = msg
            break
        if last_assistant is None:
            return None
        text = "".join(
            block.text
            for block in last_assistant.content
            if isinstance(block, TextContent)
        )
        trimmed = text.strip()
        return trimmed if trimmed else None

    def _extract_user_message_text(self, content: Any) -> str:
        """Pi parity: ``_extractUserMessageText``
        (``agent-session.ts:2887-2896``).

        Sprint 6h₄a (ADR-0075, P-296). Pi accepts string-or-array. Aelix
        ``UserMessage.content`` is always ``list[TextContent |
        ImageContent]`` so the list path is the production case; the
        string branch stays as defensive parity in case future Pi shapes
        flow through.
        """

        from aelix_ai.messages import TextContent

        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        return "".join(
            block.text for block in content if isinstance(block, TextContent)
        )

    async def set_resources(self, resources: dict[str, Any]) -> None:
        """Replace the resources dict. Pi: ``agent-harness.ts:751-760``.

        Emits :class:`ResourcesUpdateHookEvent` with cloned snapshots of the
        previous and current dicts so handlers can mutate without affecting
        live state.

        Sprint 3b uses ``dict(...)`` shallow clone. Phase 2.2 may deepen.
        """

        previous = dict(self._state.resources)
        new_state = dict(resources)
        self._state.resources = new_state
        try:
            await self._hooks.emit(
                ResourcesUpdateHookEvent(
                    resources=dict(new_state),
                    previous_resources=previous,
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"resources_update hook handler raised: {exc}",
            ) from exc

    async def set_stream_options(self, stream_options: dict[str, Any]) -> None:
        """Replace the stream-options dict. Pi: ``agent-harness.ts:762-764``.

        No event emitted — Pi parity. Shallow clone in Sprint 3b.
        """

        # TODO(Phase-4): deep-clone headers/metadata to mirror Pi
        # ``cloneStreamOptions`` (agent-harness.ts:96-127 region).
        self._state.stream_options = dict(stream_options)

    async def set_tools(
        self,
        tools: list[AgentTool],
        active_tool_names: list[str] | None = None,
    ) -> None:
        """Atomic replace of the tool list. Pi: ``agent-harness.ts:766-776``.

        Validates the proposed active set against the NEW tool list BEFORE
        mutating state — on validation failure, the call raises and state is
        left untouched (no partial mutation). Pi ``validateToolNames``
        (``agent-harness.ts:407-410``) is strict: any name in the active
        filter that is not present in the new tool list raises immediately,
        regardless of whether the caller provided the active set explicitly
        or relied on the prior state. F-3b-2 (W5 must-document) flips Aelix
        from the prior silent-widening behaviour to this Pi-parity raise.

        To intentionally widen the active filter when replacing tools, the
        caller must pass ``active_tool_names=[]`` (or a fresh explicit list).

        No event emitted — Pi parity.
        """

        new_names = {t.name for t in tools}
        if active_tool_names is not None:
            # Explicit active list — validate against new tool names.
            # #510 — a name the policy excludes is known, not unknown: it is
            # dropped by the commit below like any other name it keeps off.
            unknown = [
                n
                for n in active_tool_names
                if n not in new_names and self._tool_policy.excluded(n) is None
            ]
            if unknown:
                raise AgentHarnessError(
                    "invalid_argument",
                    f"set_tools: unknown tool name(s) in active set: {unknown!r}",
                )
            new_active: list[str] | None = list(active_tool_names)
        elif self._state.active_tool_names is None:
            # No prior filter and no override — nothing to validate.
            new_active = None
        else:
            # F-3b-2: Pi ``validateToolNames`` raises when the prior active
            # filter contains names that are no longer present in the new
            # tool list. Aelix mirrors this exactly — silent widening is not
            # Pi-equivalent and was a Sprint 3b W5 must-document divergence.
            stale = [n for n in self._state.active_tool_names if n not in new_names]
            if stale:
                raise AgentHarnessError(
                    "invalid_argument",
                    f"set_tools: current active_tool_names contains names "
                    f"not in new tools: {stale!r}. Pass active_tool_names=[] "
                    f"(or a fresh list) to intentionally widen the filter.",
                )
            new_active = list(self._state.active_tool_names)
        # Atomic mutation after all validation succeeded, through the policy
        # (#510): an MCP attach cannot register an excluded tool or activate
        # one the run keeps off. The tools it already excluded stay recorded
        # as excluded unless this list replaces them by name. The commit ends
        # in the rebuild (#120 review, MEDIUM: this method replaces BOTH the
        # registry and the active filter, and was once the writer that did not
        # rebuild); a rejected call never reaches it, so the prompt cannot
        # describe a registry the state never took.
        taken = {t.name for t in tools}
        self._commit_tools(
            list(tools)
            + [tool for tool, _reason in self._excluded_tools.values() if tool.name not in taken],
            new_active,
        )

    # === Sprint 3b — next_turn / append_message (Pi: agent-harness.ts:572-582) ===

    async def next_turn(
        self,
        text: str | None = None,
        *,
        images: list[ImageContent] | None = None,
    ) -> None:
        """Enqueue a user message for the NEXT ``prompt()`` invocation.

        Pi: ``agent-harness.ts:572-575``. Always legal regardless of phase —
        the queue is drained at the start of the next ``prompt()`` call.
        Emits :class:`QueueUpdateHookEvent` with snapshots of all three queues.
        """

        content: list[Any] = []
        if text is not None:
            content.append(TextContent(text=text))
        if images:
            content.extend(images)
        message = UserMessage(content=content)
        self._next_turn_queue.append(message)
        observation = self._input_observation
        observation and observation.enqueue(message, "native", "nextTurn")
        # W4 MINOR: DRY — reuse the shared queue_update emit helper so the
        # snapshot logic and hook-error wrapping live in exactly one place.
        await self._emit_queue_update()

    async def append_message(self, message: AgentMessage) -> None:
        """Append a message to the conversation. Pi: ``agent-harness.ts:575-582``.

        Idle: appended directly to ``state.messages``.
        Turn: queued onto ``_pending_session_writes`` (drained at turn_end).

        No event emitted — Pi parity.
        """

        if self._phase == "idle":
            self._state.messages.append(message)
        else:
            self._pending_session_writes.append(PendingMessageWrite(message=message))

    async def _apply_pending_session_write(self, entry: PendingSessionWrite) -> None:
        """Route one queued write to its ``session.append_*`` call.

        Split out of :meth:`flush_pending_session_writes` so that method can
        wrap exactly one item at a time (issue #301). Raises whatever the
        session raises.
        """

        if self._session is not None:
            # Pi parity branch — every variant routes to a session
            # append_* call. Match exhaustiveness is enforced by
            # ``assert_never`` so adding a future variant without a
            # dispatcher arm fails the type check.
            match entry:
                case PendingMessageWrite():
                    await self._session.append_message(entry.message)
                case PendingModelChangeWrite():
                    await self._session.append_model_change(
                        entry.provider, entry.model_id
                    )
                case PendingThinkingLevelChangeWrite():
                    await self._session.append_thinking_level_change(
                        entry.thinking_level
                    )
                case PendingCustomWrite():
                    await self._session.append_custom_entry(
                        entry.custom_type, entry.data
                    )
                case PendingCustomMessageWrite():
                    await self._session.append_custom_message_entry(
                        entry.custom_type,
                        entry.content,
                        entry.display,
                        entry.details,
                    )
                case PendingLabelWrite():
                    await self._session.append_label(entry.target_id, entry.label)
                case PendingSessionInfoWrite():
                    await self._session.append_session_name(entry.name or "")
                case PendingLeafWrite():
                    # Pi: ``this.session.getStorage().setLeafId(...)``.
                    await self._session.get_storage().set_leaf_id(entry.target_id)
                case _ as unreachable:
                    assert_never(unreachable)
        else:
            # Aelix-additive backward-compat path (no session attached).
            # ``message`` lands in ``state.messages`` to preserve the
            # Sprint 3b behavior used by existing tests; the other 7
            # variants are dropped with a debug log.
            if isinstance(entry, PendingMessageWrite):
                self._state.messages.append(entry.message)
            else:
                _log.debug(
                    "dropping %r (no session attached — Sprint 4a fallback)",
                    entry,
                )

    async def flush_pending_session_writes(self) -> int:
        """Drain ``_pending_session_writes`` FIFO. Pi: ``agent-harness.ts:459-481``.

        Sprint 4a 8-arm match dispatcher (P-12). When a :class:`Session` is
        attached, routes each variant to the corresponding ``session.append_*``
        call. When ``session is None`` (Aelix backward-compat fallback per
        ADR-0022), :class:`PendingMessageWrite` is mirrored into
        ``state.messages`` (transitional behavior so existing tests keep
        passing) and the other 7 variants are dropped with a debug log.

        Returns how many writes raised out of their ``session.append_*`` call.
        That is a count of refusals, not of records missing from the session —
        :class:`SavePointHookEvent`, which carries it, documents the two
        measured ways the two differ, and the ``WARNING`` records below are the
        fuller account.

        Issue #301 / ADR-0245: the queue is detached before the loop runs, so
        one raising item used to end the loop and take every already-detached
        item behind it with it — a label, a leaf move and a model-change record
        vanished together, and the only report was that ``prompt()`` raised.
        Each item is now attempted independently and a failure is logged at
        ``WARNING`` and counted rather than ending the drain. The failed item
        itself is dropped, not requeued: ADR-0242 makes the storage layer's
        refusals a property of the entry (an ``invalid_entry`` raises
        identically on every retry) while guaranteeing the *next*, different
        append still lands, so a requeued head could stall the queue forever
        while delivering nothing.

        ``BaseException`` (notably :class:`asyncio.CancelledError` from an
        abort) is deliberately **not** caught — a cancelled flush must stay
        cancelled. It does, however, hand the queue back: the items after the
        cancelled one were never attempted, and the list they came from is
        already detached, so re-raising without them is the #301 loss wearing
        an abort for a costume. They go back on the queue and something does
        flush them before ``prompt()`` returns — measured by wrapping this
        method and reading the caller's line number: on an abort it is this
        method AGAIN, called at ``:4613`` by the turn_end projection that the
        close-out's synthetic ``TurnEndEvent`` (``:4700-4705``) drives. The
        ``finally`` safety net in :meth:`_run` (``:4786``) runs uncancelled but
        finds the queue already empty; it is the backstop, and it does deliver
        when that ``TurnEndEvent`` is suppressed or when the cancellation is
        not an abort (the ``raise`` at ``:4713``). A later turn's ``turn_end``
        flush is the backstop after that. The cancelled item itself is not put
        back: its ``append_*`` was already in flight and may have landed.

        :class:`AssertionError` is not caught either; only ``assert_never`` in
        :meth:`_apply_pending_session_write` can reach here when a
        :class:`PendingSessionWrite` variant has no dispatcher arm. The broken
        entry is dropped, the un-attempted tail is requeued, and the programming
        error propagates rather than being reported as a storage refusal.

        **Divergence from Pi, recorded per ADR-0235.** Pi at 734e08e loops
        ``while (this.pendingSessionWrites.length > 0)``, peeking ``[0]`` and
        ``shift()``-ing only once the await returns, so a raising write stays
        at the head with the whole queue behind it and the flush propagates —
        Pi's shape *is* the requeue rejected above, and the stall is why. Pi's
        own tree has since dropped ``pendingSessionWrites`` entirely, so there
        is nothing newer upstream to follow here.
        """

        if not self._pending_session_writes:
            return 0
        pending = self._pending_session_writes
        self._pending_session_writes = []
        failed = 0
        for index, entry in enumerate(pending):
            try:
                await self._apply_pending_session_write(entry)
            except asyncio.CancelledError:
                # Give the un-attempted tail back before the abort leaves.
                # Prepend rather than assign: an ``append_message`` that
                # landed during one of the awaits above is already on the new
                # queue and must stay behind these, FIFO.
                self._pending_session_writes[0:0] = pending[index + 1 :]
                if failed:
                    # This method raises instead of returning, so ``failed``
                    # dies here and no ``save_point`` will ever carry it: the
                    # close-out's second flush counts only what it attempts
                    # itself, which is the requeued tail, and reports 0.
                    # Measured in ``.omc/specs/301-failed-writes-accounting.py``
                    # ARM 1 — one refusal, then a cancellation, and the only
                    # save point said ``had_pending=True failed_writes=0``.
                    # The WARNING is what keeps that from being silent.
                    _log.warning(
                        "session write flush cancelled after %d of %d writes "
                        "had already failed; that count reaches no save_point "
                        "— these WARNING records are the whole report",
                        failed,
                        len(pending),
                    )
                raise
            except AssertionError:
                # ``assert_never`` met a variant with no dispatcher arm. A
                # broken dispatcher is a bug in this file, not a write the
                # storage refused, and logging it as one would hide it.
                # Keep the writes after the broken variant; they were not attempted.
                self._pending_session_writes[0:0] = pending[index + 1 :]
                raise
            except Exception as exc:  # noqa: BLE001
                failed += 1
                _log.warning(
                    "session write lost: %s could not be persisted (%r); "
                    "%d of %d writes in this flush have failed so far, the "
                    "rest are still being attempted",
                    type(entry).__name__,
                    exc,
                    failed,
                    len(pending),
                    # One traceback per flush, on the first failure. The tree
                    # installs no logging handler, so these reach
                    # ``logging.lastResort`` → stderr, and N tracebacks would
                    # paint over a live TUI when a disk fills. The variant,
                    # the repr and the count are on every record regardless.
                    exc_info=failed == 1,
                )
        return failed

    async def _drain_pending_session_writes(self) -> None:
        """Flush whatever is queued before the caller writes anything (#334).

        A prompt cancelled while its release flush awaits a session append goes
        idle (it must: #321) with the un-attempted writes still queued — the
        flush hands them back above. Measured on the #334 commit before this
        method (Codex cross-review): a thinking level queued behind the parked
        append, the prompt cancelled, then ``set_thinking_level("low")`` while
        idle appended ``low`` at once and the next turn's flush appended the
        older ``medium`` after it (a resume restores ``medium``); and
        ``dispose()`` returned with the write still queued, never persisted.
        pi has no such state: its pending flush in ``_runAgentPrompt``'s
        ``finally`` is synchronous (``agent-session.ts:1483-1489`` @
        a328aa89a), and ``setThinkingLevel`` appends at once (``:2267-2268``).

        So the harness's own writers of what the queue carries (a model change,
        a thinking level, an appended message) go behind it when they would
        reach the session directly: ``prompt()`` at its entry (pi flushes
        "before the new prompt", ``:1669-1671``) and at its release, an idle
        ``set_thinking_level``, a public ``compact()`` and ``navigate_tree()``
        at their entries, and ``dispose()``. Writers that never used the queue
        are unchanged and do not wait for it: the extension actions
        ``set_session_name`` / ``set_label`` / ``append_entry``, the REPL's
        user-bash record, the TUI ``/name`` and the RPC
        ``set_session_name`` append directly, as before. The TUI's user-bash
        record holds this lock instead (:meth:`idle_write`, #596), so a turn
        that starts while it writes waits for it here. It returns without
        awaiting when nothing is queued and no drain is running, so those
        paths gain no cancellation point in the common case. The lock:
        :meth:`flush_pending_session_writes` detaches the queue before it
        appends, so an empty queue does not mean nothing is in flight — a
        second drain started meanwhile waits for the first, whose loop then
        writes the second caller's item after the ones it holds.

        A cancel here propagates with the un-attempted tail requeued (the flush
        does that). An ``AssertionError`` drops the broken entry, requeues the
        un-attempted tail, and propagates (#326).
        """

        if not self._pending_session_writes and not self._drain_lock.locked():
            return
        async with self._drain_lock:
            while self._pending_session_writes:
                await self.flush_pending_session_writes()

    @contextlib.asynccontextmanager
    async def idle_write(self) -> AsyncIterator[None]:
        """Aelix-additive (#596, ADR-0287): an outside writer's turn at the session.

        For a caller that appends to the session and the live message list
        between turns and must not be overtaken while it awaits — the TUI's
        ``!`` record. Entered only while idle: :class:`AgentHarnessError`
        ``("busy")`` otherwise, raised before any await, so a caller that
        checked :attr:`is_idle` and enters with no await in between cannot
        lose that race to a turn. Held, it is the lock
        :meth:`_drain_pending_session_writes` takes, so every entry that drains
        first — :meth:`prompt` (an extension's ``send_message(...,
        trigger_turn=True)`` included), a public :meth:`compact`,
        :meth:`navigate_tree`, an idle :meth:`set_model` /
        :meth:`set_thinking_level`, :meth:`dispose` — waits for it before it
        writes anything, instead of refusing. A turn that claimed meanwhile
        is queued behind it, so what it writes still comes first.

        What it closes, measured by the #596 Codex review: a record whose
        append awaited a slow write while an extension's turn started got the
        same ``parent_id`` as that turn's user message, so the turn forked
        away from it and the model never saw it. pi has no such window: its
        ``recordBashResult`` appends synchronously.

        Three hazards (measured by the #596 verify, R1V3):

        - An :meth:`abort` made while a turn waits at its entry drain is lost:
          :meth:`_run` clears the flag on entry (the pre-``_run`` window #336
          owns), so the turn still sends its request, and a :meth:`dispose`
          made then waits for that whole turn.
        - The body must not call a drainer on its own task (an idle
          :meth:`set_thinking_level`, a nested ``idle_write``, :meth:`prompt`
          …): the lock is not re-entrant, so that deadlocks. A turn the body
          starts on another task — an extension's ``trigger_turn`` — waits.
        - A write that never returns blocks every drainer, :meth:`dispose`
          included.

        #663 (ADR-0289): a :attr:`disposed` harness — torn down, or stopped
        (:meth:`stop`) — takes no outside write. :class:`AgentHarnessError`
        ``("invalid_state")`` with the stop's reason, raised before any await,
        and again once the lock is held: a write that waited behind
        :meth:`dispose`'s drain finds the harness torn down and writes nothing.
        Nothing here waits for an ``AgentSessionRuntime`` transition, so a
        teardown that waits for a held write is never waited on by it.
        """

        self._refuse_queue_if_disposed()
        if self._phase != "idle":
            raise AgentHarnessError(
                "busy", f"idle_write() requires idle harness (phase={self._phase!r})"
            )
        async with self._drain_lock:
            self._refuse_queue_if_disposed()
            yield

    async def wait_for_idle(self) -> None:
        """Return once no prompt, compaction or tree navigation is running.

        #334: for a prompt that means once the WHOLE ``prompt()`` call is done —
        its retries, its closing overflow / threshold compaction and the flush
        of writes queued meanwhile — not when its first run ends. pi's
        ``waitForIdle()`` resolves in ``_emitAgentSettled()`` at the same point
        (``agent-session.ts:2087-2092`` @ a328aa89a). Awaiting it from inside a
        prompt's own tail (an async subscriber or hook handler the prompt is
        awaiting) therefore never returns.
        """

        await self._idle_event.wait()

    async def abort_until_idle(self) -> None:
        """Abort, and abort again while the harness is not idle, a few times at most.

        #672, #673 (ADR-0290): how a process ends. The way out of a cut call runs hooks,
        and one parked there takes another cancel, so one abort no longer ends every turn
        and one SIGTERM still has to. A press of Esc is one abort: a person can press again.
        """

        await self.abort()
        for _ in range(_REABORTS):
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.wait_for_idle(), _REABORT_GRACE_SECONDS)
                return
            with contextlib.suppress(Exception):
                await self.abort()

    async def _settle_session_storage(self) -> None:
        if self._session is None:
            return
        storage = self._session.get_storage()
        if isinstance(storage, JsonlSessionStorage) and storage.settlement_pending:
            try:
                await storage.resolve_pending()
            except Exception:
                _log.debug("session storage settlement is still pending", exc_info=True)

    async def dispose(self) -> None:
        """Tear down the harness — abort + wait + cleanups LIFO (D.1.13 M-4).

        After :meth:`abort_until_idle` it waits as it always did: what no cancel can
        unblock is what the delegation reaper's grace and escalation are for.
        """

        self._disposed = True
        if self._phase != "idle":
            await self.abort_until_idle()
            with contextlib.suppress(Exception):
                await self.wait_for_idle()
        # #334 — nothing queued is lost at teardown: a prompt cancelled in its
        # release flush left its un-attempted writes on the queue of an idle
        # harness, and nothing else would ever write them (the runtime's
        # session replace comes through here too). A write the session refuses
        # is logged by the flush, as everywhere else; anything else raised here
        # is logged and the teardown goes on.
        try:
            await self._drain_pending_session_writes()
        except Exception:  # noqa: BLE001
            _log.warning(
                "flush_pending_session_writes raised in dispose() — the broken "
                "entry was dropped; the un-attempted tail was requeued",
                exc_info=True,
            )
        # Sprint 5b §E.2 — drain GC-pinned fire-and-forget tasks before
        # invalidating the runtime so background appends settle cleanly.
        for task in list(self._pending_tasks):
            with contextlib.suppress(Exception):
                await task
        self._pending_tasks.clear()
        await self._hooks.dispose()
        # Invalidate AFTER cleanups so cleanup callables can still inspect ctx.
        await self._settle_session_storage()
        self._runtime.invalidate("AgentHarness has been disposed")

    # === Sprint 5b §B.3 — resources_discover (Pi parity ``extendResourcesFromExtensions``) ===

    async def bootstrap(self) -> None:
        """Sprint 5b §B.3 — one-shot startup hook for resource discovery.

        Pi parity: ``AgentSession.start()`` calls
        ``extendResourcesFromExtensions("startup")``. Aelix exposes this
        explicitly because ``AgentHarness.__init__`` cannot ``await``. Call
        once after construction; safe to call multiple times (gated by
        ``has_handlers``).
        """

        await self.discover_resources()
        # Sprint 5b §E.1 — populate the sync session-name cache after the
        # initial discovery + ready state.
        if self._session is not None:
            try:
                self._cached_session_name = await self._session.get_session_name()
            except Exception:  # noqa: BLE001
                self._cached_session_name = None

    async def discover_resources(self) -> None:
        """Pi parity ``extendResourcesFromExtensions("startup")``."""

        await self._emit_resources_discover("startup")

    async def reload_resources(self) -> None:
        """Pi parity ``extendResourcesFromExtensions("reload")``.

        Invoked by :class:`ExtensionCommandContext.reload` (§D) and by the
        minimal CLI ``/reload`` command. Idempotent.
        """

        await self._emit_resources_discover("reload")

    async def reload(self) -> None:
        """Pi parity: ``agent-session.ts:reload`` (``:2382-2413``, SHA ``734e08e``).

        Sprint 6h₇c §F (Phase 5a-iii-γ, ADR-0093, P-453) expands the
        Sprint 6h₇b 2-op stub (ADR-0091 §E) into the full 7-op chain.
        Two Pi steps remain deferred to Phase 5b (P-380 #3 + #5 — see
        inline TODO markers below).

        Raises :class:`AgentHarnessError` with code ``"invalid_state"``
        when no :attr:`settings_manager` is attached — callers must
        supply one via :class:`AgentHarnessOptions` before invoking
        this method.

        Steps (Pi ``agent-session.ts:2382-2413`` ordering):

        1. Guard: ``settings_manager`` must be present (Pi ``:2383``).
        2. Snapshot ``previous_flag_values =
           self._extension_runner.get_flag_values()`` (Pi ``:2384``).
           Round-trip restoration is deferred to Phase 5b (depends on
           full ``_buildRuntime`` extraction — P-447 partial closure).
        3. Emit ``session_shutdown`` event with ``reason="reload"``
           (Pi ``:2385``). Gated on
           :meth:`ExtensionRunner.has_handlers`.
        4. Delegate to ``self._settings_manager.reload()`` (Pi ``:2386``).
        5. ``reset_api_providers()`` + conditional
           ``self._model_registry.reset()`` (Pi ``:2388-2389``). The
           model-registry call is gated on ``hasattr`` because Aelix
           harnesses may not attach a registry.
        6. (DEFERRED) Pi ``:2391`` ``_resourceLoader.reload()`` —
           Phase 5b (ResourceLoader port required; ADR-0087 P-380 #3).
        7. (DEFERRED) Pi ``:2393``
           ``_buildRuntime({flagValues: previous_flag_values})`` —
           Phase 5b (full ``__init__`` pipeline extraction required;
           ADR-0087 P-380 #5).
        8. ``has_bindings = bool(self._extension_runner.extensions)``
           (Pi 4-field UI check proxy; Phase 5c-tui Sprint 6h₁₀b (see
           ADR-0100) will replace with the real
           ``_extensionUIContext`` /
           ``_extensionCommandContextActions`` /
           ``_extensionShutdownHandler`` / ``_extensionErrorListener``
           check per P-449. ADR-0033 (cited in earlier sprint
           comments) does not exist — reserved slot never written;
           ADR-0100 is the actual ExtensionUIContext closure.).
        9. If ``has_bindings``: emit ``session_start`` event with
           ``reason="reload"`` (Pi ``:2407``) THEN
           ``await self._emit_resources_discover("reload")`` (Pi
           ``:2411`` ``extendResourcesFromExtensions("reload")``;
           Sprint 6h₇b wired this outside the gate — 6h₇c re-orders to
           inside).

        See ADR-0087 P-380 ledger for the remaining Phase 5b items.
        """

        # 1. Guard.
        if self._settings_manager is None:
            raise AgentHarnessError(
                "invalid_state",
                "reload() requires options.settings_manager to be attached",
            )

        # 2. Snapshot flag values for Phase 5b round-trip restoration.
        # Pi ``:2384`` captures ``previousFlagValues`` before teardown so
        # the post-reload ``_buildRuntime({flagValues})`` call (Pi
        # ``:2389-2393``) can re-seed the new extension runtime. Aelix
        # captures here for audit-trail fidelity but cannot consume the
        # snapshot this sprint because ``_buildRuntime`` is only
        # partially extracted (P-450 §D — only the tool-merge step
        # lands; full extension-runner re-create deferred to Phase 5b).
        # The leading underscore suppresses the pyright unused-local
        # diagnostic; W4 MINOR-1 fold-in (Sprint 6h₇c) preserves the
        # variable name vs the earlier ``del`` which destroyed the
        # audit trail.
        # TODO Phase 5b — pass into
        # ``_rebuild_runtime({flag_values: _previous_flag_values})``
        # once full ``_buildRuntime`` extraction lands (P-380 #4 + #5).
        _previous_flag_values = self._extension_runner.get_flag_values()

        # 3. Emit session_shutdown.
        await self._emit_session_shutdown("reload")

        # 4. Delegate to settings manager.
        await self._settings_manager.reload()

        # 5. Reset API providers + model registry.
        reset_api_providers()
        if (
            hasattr(self, "_model_registry")
            and self._model_registry is not None  # type: ignore[attr-defined]
        ):
            self._model_registry.reset()  # type: ignore[attr-defined]

        # 6. TODO Phase 5b — ``_resourceLoader.reload()`` (P-380 #3
        # ResourceLoader port required; ADR-0093 §F deferred marker).

        # 7. TODO Phase 5b — ``_buildRuntime({flagValues})`` full
        # extraction + round-trip wire (P-380 #5; ADR-0093 §F deferred
        # marker).

        # 8. has_bindings proxy (Pi 4-field UI check deferred to
        # Phase 5c-tui Sprint 6h₁₀b per P-449; see ADR-0100. ADR-0033
        # cited in earlier sprints does not exist — reserved slot
        # never written).
        has_bindings = bool(self._extension_runner.extensions)

        # 9. Conditional session_start emit + resources_discover
        # re-order inside the gate (Pi ``:2407`` + ``:2411``).
        if has_bindings:
            await self._emit_session_start("reload")
            await self._emit_resources_discover("reload")

    async def _emit_resources_discover(
        self, reason: Literal["startup", "reload"]
    ) -> None:
        if not self._hooks.has_handlers("resources_discover"):
            return
        try:
            result = await self._hooks.emit(
                ResourcesDiscoverHookEvent(cwd=self._options.cwd, reason=reason)
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"resources_discover hook handler raised: {exc}",
            ) from exc
        if not isinstance(result, ResourcesDiscoverResult):
            return
        if self._state.resources is None:
            self._state.resources = {}
        for bucket_name, items in (
            ("skill_paths", result.skill_paths),
            ("prompt_paths", result.prompt_paths),
            ("theme_paths", result.theme_paths),
        ):
            if not items:
                continue
            existing = list(self._state.resources.get(bucket_name) or [])
            for p in items:
                if p not in existing:
                    existing.append(p)
            self._state.resources[bucket_name] = existing

    # === Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §E, P-448) ===
    # Pi parity wrappers around ``ExtensionRunner.emit`` for the two
    # session lifecycle events the reload chain (``agent-session.ts:
    # 2382-2413``) emits. Pi exposes ``emitSessionShutdownEvent`` as a
    # module-level helper in ``runner.ts:177-189``; Aelix wraps inside
    # :class:`AgentHarness` so :meth:`reload` can call directly without
    # re-binding the runner reference.

    async def _emit_session_shutdown(
        self,
        reason: Literal["quit", "reload", "new", "resume", "fork"],
    ) -> bool:
        """Pi parity: ``emitSessionShutdownEvent`` (``runner.ts:177-189``).

        Sprint 6h₇c §E (P-448). Gates on
        :meth:`ExtensionRunner.has_handlers` before emitting; returns
        ``True`` when at least one handler fired, ``False`` when no
        handler was registered (no-op short-circuit matches Pi).

        W4 NIT-1 / W5 MINOR-1 fold-in: ``reason`` narrowed to the
        ``SessionShutdownHookEvent.reason`` ``Literal`` union so typos
        surface at call sites instead of being swallowed by a
        ``# type: ignore[arg-type]``.
        """

        if not self._extension_runner.has_handlers("session_shutdown"):
            return False
        await self._extension_runner.emit(
            SessionShutdownHookEvent(reason=reason)
        )
        return True

    async def _emit_session_start(
        self,
        reason: Literal["startup", "reload", "new", "resume", "fork"],
    ) -> bool:
        """Pi parity: ``session_start`` emit site (``agent-session.ts:2407``).

        Sprint 6h₇c §E (P-448). Symmetric pair to
        :meth:`_emit_session_shutdown`. Gates on
        :meth:`ExtensionRunner.has_handlers` before emitting; returns
        ``True`` when at least one handler fired, ``False`` when no
        handler was registered.

        W4 NIT-1 / W5 MINOR-1 fold-in: ``reason`` narrowed to the
        ``SessionStartHookEvent.reason`` ``Literal`` union.
        """

        if not self._extension_runner.has_handlers("session_start"):
            return False
        await self._extension_runner.emit(
            SessionStartHookEvent(reason=reason)
        )
        return True

    # === Sprint 5b §E.3 — sync event-loop guard helper ===

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        """Pi parity: synchronous extension actions REQUIRE an active loop.

        ``asyncio.run`` is rejected because it constructs a fresh loop —
        masking lifecycle bugs in CI and conflicting with the calling
        event loop. Callers must enter from inside an ``await`` context.
        """

        try:
            return asyncio.get_running_loop()
        except RuntimeError as exc:
            raise AgentHarnessError(
                "invalid_state",
                "Extension action requires an active asyncio event loop; "
                "call from within `asyncio.run(main())` or "
                "`await harness.<method>(...)`.",
            ) from exc

    def _pin_task(self, task: asyncio.Task[Any]) -> None:
        """§E.2 — GC-pin a fire-and-forget task, and retrieve its exception.

        Nobody awaits these tasks, so an exception that is never *retrieved*
        surfaces as asyncio's ``Task exception was never retrieved`` on the
        event loop at GC time, in a traceback with no caller. That became
        reachable with #198: ``set_thinking_level`` now does session file I/O
        on the idle path, so ``ExtensionAPI.setThinkingLevel`` over a read-only
        session directory raises where it previously could only no-op. Logged,
        not swallowed silently — and never re-raised, since there is no caller
        to re-raise to.
        """

        self._pending_tasks.add(task)

        def _done(t: asyncio.Task[Any]) -> None:
            self._pending_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                _log.debug("pinned extension-action task raised", exc_info=exc)

        task.add_done_callback(_done)

    # === Sprint 5b §F — CLI shutdown installer ===

    def install_shutdown_action(self, action: Callable[[], None]) -> None:
        """Sprint 5b §F.4 — CLI loop installs a real shutdown binding."""

        self._shutdown_action = action

    # === Internal: callback bridges ===

    def _make_context_kwargs(self) -> dict[str, Any]:
        """Assemble the shared :class:`ExtensionContext` constructor kwargs.

        Issue #9 — extracted from :meth:`_make_context` so the command-context
        factory (:meth:`make_command_context`) builds its
        :class:`ExtensionCommandContext` from the SAME closure assembly, with
        no drift between the hook context and the command context.

        Sprint 5a (Phase 3.1, P-23) wires the 8 non-UI fields:
        ``has_ui`` (constant), ``session_manager``, ``model_registry``,
        ``signal``, ``has_pending_messages``, ``shutdown``,
        ``get_context_usage``, ``compact``.
        """

        # Adapter binding ``ReadonlySessionManager`` to the harness session.
        session_manager: Any | None
        if self._session is None:
            session_manager = None
        else:
            session = self._session

            class _SessionManagerView:
                def get_session(self) -> Any | None:
                    return session

            session_manager = _SessionManagerView()

        def _has_pending() -> bool:
            return bool(
                self._steering_queue._messages
                or self._follow_up_queue._messages
                or self._next_turn_queue
            )

        def _compact_action(
            *,
            custom_instructions: str | None = None,
            on_complete: Callable[[Any], Any] | None = None,
            on_error: Callable[[Exception], Any] | None = None,
        ) -> None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return  # No loop — Sprint 5a fire-and-forget is a noop.

            async def _runner() -> None:
                try:
                    result = await self.compact(custom_instructions)
                    if on_complete is not None:
                        on_complete(result)
                except Exception as exc:  # noqa: BLE001
                    if on_error is not None:
                        on_error(exc)

            loop.create_task(_runner())

        def _get_context_usage() -> Any | None:
            """Pi parity: ``ctx.getContextUsage()`` — sync bridge for
            extensions.

            Sprint 6h₅c (ADR-0085, P-374) replaces the Sprint 5a stub
            ``return None`` with the heuristic estimate path. Pi's
            ``getContextUsage`` (``agent-session.ts:2946-2990``) runs
            synchronously because Pi ``Session.getBranch()`` is sync; the
            full algorithm including the compaction sentinel can stay
            inline. Aelix's :meth:`Session.get_branch` is async, which
            forces the harness-level :meth:`_get_context_usage_safe`
            method async. The extension-context bridge MUST stay sync
            (Pi `ExtensionContext.getContextUsage` returns
            ``ContextUsage | undefined`` synchronously), so this branch
            uses the heuristic estimate path only — no async
            ``get_branch`` walk, no compaction sentinel. Extensions
            wanting full Pi parity reach for the async harness method
            directly.
            """

            from aelix_coding_agent.extensions.api import ContextUsage

            from aelix_agent_core.session.compaction import (
                estimate_context_tokens,
            )

            model = self._state.model
            if model is None:
                return None
            context_window = getattr(model, "context_window", 0) or 0
            if context_window <= 0:
                return None
            estimate = estimate_context_tokens(self._state.messages)
            percent = (estimate.tokens / context_window) * 100
            return ContextUsage(
                tokens=estimate.tokens,
                context_window=context_window,
                percent=percent,
            )

        def _shutdown_default() -> None:
            # Sprint 5b §F.4: prefer the CLI-installed shutdown action if any,
            # otherwise fall back to the abort signal (Sprint 5a default).
            if self._shutdown_action is not None:
                self._shutdown_action()
                return
            self._mark_abort()

        return {
            "cwd": self._options.cwd,
            "model": self._state.model,
            "is_idle": lambda: self._phase == "idle",
            "abort": lambda: self._mark_abort(),
            "get_active_tools": self._action_get_active_tools,
            "get_system_prompt": self._action_get_system_prompt,
            "session_manager": session_manager,
            "signal": None,  # Phase 4 provider work threads the real signal.
            "has_pending_messages": _has_pending,
            "shutdown": _shutdown_default,
            "get_context_usage": _get_context_usage,
            "compact": _compact_action,
            # Issue #5 (Lane C) — Pi ``isProjectTrusted`` bridge. Reads the
            # live flag so a later :meth:`set_project_trusted` is reflected.
            "is_project_trusted": lambda: self._project_trusted,
        }

    def _make_context(self) -> ExtensionContext:
        """Build a fresh :class:`ExtensionContext` for the current hook emit."""

        from aelix_coding_agent.extensions.api import (
            ExtensionContext as _ExtensionContext,
        )

        return _ExtensionContext(self._runtime, **self._make_context_kwargs())

    def make_command_context(
        self,
        *,
        repo: Any | None = None,
        session_runtime: Any | None = None,
    ) -> Any:
        """Issue #9 — build an :class:`ExtensionCommandContext` for a slash
        command handler.

        Reuses :meth:`_make_context_kwargs` (the SAME closures as the hook
        context) and layers the 6 Pi ``ExtensionCommandContext`` lifecycle
        methods (``wait_for_idle`` / ``new_session`` / ``fork`` /
        ``switch_session`` / ``navigate_tree`` / ``reload``). The bound UI flows
        through ``self._runtime.ui`` (set by the surface's ``bind_ui``), so a
        handler's ``ctx.ui.select`` / ``confirm`` / ``notify`` drive the live
        surface. Constructed by the coding-agent ``CommandDispatchService``
        (the Pi ``createCommandContext`` construction site).
        """

        from aelix_coding_agent.extensions.command_context import (
            ExtensionCommandContext,
        )

        return ExtensionCommandContext(
            self._runtime,
            harness=self,
            repo=repo,
            session_runtime=session_runtime,
            **self._make_context_kwargs(),
        )

    def create_replaced_session_context(
        self, *, runtime: Any | None = None
    ) -> Any:
        """Pi parity: ``createReplacedSessionContext`` (Pi
        ``agent-session.ts:3087-3095``).

        Sprint 6h₅b (Phase 4.15, ADR-0083, P-357). Returns a fresh
        Protocol-conforming context handle for the ``with_session``
        callback that fires after a session-replacement operation
        (:meth:`AgentSessionRuntime.switch_session` /
        :meth:`~AgentSessionRuntime.new_session` /
        :meth:`~AgentSessionRuntime.fork`).

        Pi uses ``Object.defineProperties`` to clone an
        :class:`ExtensionContext` while overlaying ``sendMessage`` /
        ``sendUserMessage`` to bypass the staleness guard. Aelix mirrors
        with :class:`types.SimpleNamespace` (P-356/P-357 rationale —
        :class:`ExtensionContext.__getattribute__` would trip on a
        cloned subclass; ``SimpleNamespace`` structurally conforms to
        :class:`ReplacedSessionContext` Protocol without subclassing).

        The overlay's ``send_message`` / ``send_user_message`` route
        through :meth:`_action_send_message` /
        :meth:`_action_send_user_message` on the CURRENT (post-replace)
        harness — that is the whole point of the Pi handle. Other
        attributes (``cwd`` / ``model`` / ``session_manager`` / etc.)
        mirror :meth:`_make_context` so existing handler ergonomics
        carry over verbatim.

        Sprint 6h₅b W6 (P-364 W5 MAJOR fix) — the ``runtime`` kwarg wires
        the 6 ``ExtensionCommandContext`` command methods (Pi
        ``extensions/types.ts:333-364`` + ``:371``
        ``ReplacedSessionContext extends ExtensionCommandContext``):

        - ``wait_for_idle`` / ``navigate_tree`` live on the
          :class:`AgentHarness` (this object).
        - ``new_session`` / ``fork`` / ``switch_session`` and ``reload``
          (#663, Codex R09) live on the :class:`AgentSessionRuntime`; the
          runtime is threaded in via ``runtime`` so post-replace work routes
          through the SAME runtime that just replaced this harness. Without
          one, ``reload`` is :meth:`AgentHarness.reload`.

        When ``runtime`` is ``None`` (the test-only / unattached path),
        the 6 commands become no-op stubs that raise
        :class:`RuntimeError("not bound to a runtime")` — this preserves
        :data:`runtime_checkable` Protocol conformance without silently
        succeeding on a half-wired ctx.
        """

        import types as _types

        base = self._make_context()

        # Pi parity: the ``ReplacedSessionContext`` handle deliberately
        # bypasses the OLD harness's stale guard by handing the caller
        # a fresh object literal. We overlay the action methods directly
        # so they always route through THIS harness's action helpers.
        async def _send_message(
            message: Any,
            options: Any | None = None,
        ) -> None:
            # Pi ``sendMessage(message, options)`` signature — ``options``
            # carries ``triggerTurn`` / ``deliverAs`` in TS. The Aelix
            # action helper accepts those as keyword-only parameters.
            trigger_turn = False
            deliver_as: Any = None
            if options is not None:
                trigger_turn = bool(options.get("trigger_turn") or options.get("triggerTurn"))
                deliver_as = options.get("deliver_as") or options.get("deliverAs")
            self._action_send_message(
                message, trigger_turn=trigger_turn, deliver_as=deliver_as
            )

        async def _send_user_message(
            content: Any,
            options: Any | None = None,
        ) -> None:
            deliver_as: Any = None
            if options is not None:
                deliver_as = options.get("deliver_as") or options.get("deliverAs")
            self._action_send_user_message(content, deliver_as=deliver_as)

        # Sprint 6h₅b W6 (P-364 W5 MAJOR) — 6 ExtensionCommandContext
        # methods. Pi ``extensions/types.ts:333-364``. ``wait_for_idle`` /
        # ``navigate_tree`` live on the harness; ``new_session`` / ``fork`` /
        # ``switch_session`` live on the runtime (threaded via ``runtime``
        # kwarg from ``_finish_session_replacement``), and so does ``reload``
        # when there is one (Pi parity — ctx.reload === AgentSession.reload via
        # the runner's reloadHandler).
        async def _wait_for_idle() -> None:
            await self.wait_for_idle()

        async def _navigate_tree(target_id: Any, options: Any | None = None) -> Any:
            return await self.navigate_tree(target_id, options)

        async def _reload() -> None:
            # Pi parity: ``ctx.reload`` === ``AgentSession.reload`` via the
            # runner's ``reloadHandler`` (``extensions/runner.ts:664-666`` →
            # ``agent-session.ts:reload``). #663 (ADR-0289, Codex R09): with a
            # runtime, that is ``AgentSessionRuntime.reload`` — the rebuild
            # every other ``ctx.reload()`` runs, its failure path included —
            # as ``ExtensionCommandContext.reload`` does. The legacy
            # :meth:`reload` below rebuilt nothing and cleared the
            # process-wide provider registry (``reset_api_providers``); it is
            # left for a context with no runtime (raises
            # ``AgentHarnessError("invalid_state")`` without a settings_manager).
            if runtime is not None:
                await runtime.reload()
                return
            await self.reload()

        if runtime is not None:
            new_session_cb = runtime.new_session
            fork_cb = runtime.fork
            switch_session_cb = runtime.switch_session
        else:
            async def _unbound(*_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError(
                    "ReplacedSessionContext command not bound to a runtime"
                )

            new_session_cb = _unbound
            fork_cb = _unbound
            switch_session_cb = _unbound

        return _types.SimpleNamespace(
            cwd=base.cwd,
            model=base.model,
            session_manager=(
                base.session_manager  # type: ignore[attr-defined]
                if self._session is not None
                else None
            ),
            signal=base.signal,
            has_ui=base.has_ui,
            is_idle=base.is_idle,
            is_project_trusted=base.is_project_trusted,  # Issue #5 (Lane C)
            abort=base.abort,
            get_active_tools=base.get_active_tools,
            get_system_prompt=base.get_system_prompt,
            has_pending_messages=base.has_pending_messages,
            shutdown=base.shutdown,
            get_context_usage=base.get_context_usage,
            compact=base.compact,
            send_message=_send_message,
            send_user_message=_send_user_message,
            # P-364 W6 — 6 ExtensionCommandContext methods.
            wait_for_idle=_wait_for_idle,
            new_session=new_session_cb,
            fork=fork_cb,
            navigate_tree=_navigate_tree,
            switch_session=switch_session_cb,
            reload=_reload,
        )

    def _mark_abort(self) -> None:
        _mark_abort_and_wake_backoff(self)  # #408 review round 3

    def _current_system_prompt(self) -> str:
        """F-10: prefer per-turn snapshot, else fall back to long-lived state."""

        if self._turn_state is not None:
            return self._turn_state.system_prompt
        return self._state.system_prompt

    def _action_get_active_tools(self) -> list[str]:
        # F-9: ``active_tool_names is None`` means "every registered tool is
        # active"; otherwise return registered tools filtered by the set.
        if self._state.active_tool_names is None:
            return [tool.name for tool in self._state.tools]
        active = set(self._state.active_tool_names)
        return [tool.name for tool in self._state.tools if tool.name in active]

    def _action_set_active_tools(self, names: list[str]) -> None:
        # F-9: non-destructive — record the active filter, don't drop tools.
        # #510 — a name the policy excludes is known too (it is never in the
        # registry); like a locked-off or saved-off one it is dropped by the
        # commit, so an extension can narrow the set but never widen it past
        # the run's rules (owner decisions 1-2, ADR-0283). Unknown still raises.
        known = {t.name for t in self._state.tools}
        unknown = [
            n for n in names if n not in known and self._tool_policy.excluded(n) is None
        ]
        if unknown:
            raise AgentHarnessError(
                "invalid_argument",
                f"set_active_tools: unknown tool name(s): {unknown!r}",
            )
        # Pi parity: ``setActiveToolsByName`` rebuilds the system prompt from
        # the new tool set before returning (``agent-session.ts:940-942``) —
        # the commit does, AFTER the assignment and after the validator, so a
        # rejected call cannot leave the prompt describing a set the state
        # never took.
        self._commit_tools(self._full_registry(), list(names))

    def _rebuild_system_prompt(self) -> None:
        """Re-derive ``state.system_prompt`` from the ACTIVE tools. Issue #120.

        A no-op unless :attr:`AgentHarnessOptions.system_prompt_rebuilder` was
        supplied — see that field for why the callback exists and what it is
        expected to return.

        Called from every place the active set or the registry changes. Since
        #510 that is ONE writer, :meth:`_commit_tools`, which every other path
        goes through: :meth:`_action_set_active_tools` (the extension-facing
        setter and the public :meth:`set_active_tools`),
        :meth:`_refresh_extension_tools` (``register_tool`` at runtime),
        :meth:`set_tools` (atomic registry replace — the one the first revision
        of this docstring missed while asserting there was nothing to miss),
        :meth:`set_tool_policy` and :meth:`restore_active_tools`. The
        constructor's seed is the one commit that does not rebuild.

        The list is kept honest by ``test_every_writer_of_the_active_set_rebuilds``
        (``tests/cli/test_prompt_tool_honesty.py``), which enumerates the
        assignments to ``_state.active_tool_names`` / ``_state.tools`` in this
        module and fails when one of them is not followed by a rebuild, and by
        the #510 gate beside it, which allows those assignments nowhere but
        :meth:`_commit_tools`.

        FAILURE IS SWALLOWED, deliberately. The callback runs product-layer
        code — it touches the filesystem (the docs signpost globs the bundled
        directory, the extension signpost stats two package files) — and the
        callers are a tool registration and an extension action. Letting an
        ``OSError`` from a prompt refresh abort ``register_tool`` would turn a
        cosmetic staleness into a broken session; the previous prompt stays
        installed, which is wrong in exactly the way it was wrong before this
        seam existed.
        """

        rebuilder = self._system_prompt_rebuilder
        if rebuilder is None:
            return
        try:
            self._state.system_prompt = rebuilder(self._prompt_tools())
        except Exception:  # noqa: BLE001 — see the docstring
            _log.debug(
                "system_prompt_rebuilder raised; keeping the previous prompt",
                exc_info=True,
            )

    def _action_get_system_prompt(self) -> str:
        return self._current_system_prompt()

    # === Sprint 5a (Phase 3.1) — action bindings (P-22) ===

    def _action_set_session_name(self, name: str) -> None:
        """Pi parity ``ExtensionAPI.setSessionName`` + Sprint 5b §E.1/E.2.

        Updates the sync cache immediately (Pi parity ``cachedSessionName``)
        so a subsequent :meth:`get_session_name` sees the new value before
        the async append settles. The append is fired-and-forget but
        GC-pinned via :attr:`_pending_tasks`.
        """

        if self._session is None:
            raise AgentHarnessError(
                "invalid_state",
                "set_session_name() requires options.session to be attached",
            )
        loop = self._ensure_loop()
        self._cached_session_name = name
        task = loop.create_task(self._session.append_session_name(name))
        self._pin_task(task)

    def _action_get_session_name(self) -> str | None:
        """Sprint 5b §E.1 — return cached session name synchronously.

        Pi parity ``cachedSessionName`` — the harness mirrors the latest
        ``setSessionName`` write into a sync cache so this read is
        non-blocking and always reflects the most recent intent.
        """

        if self._session is None:
            return None
        return self._cached_session_name

    def _action_set_label(self, entry_id: str, label: str | None) -> None:
        """Pi parity ``ExtensionAPI.setLabel`` + Sprint 5b §E.2 GC pin."""

        if self._session is None:
            raise AgentHarnessError(
                "invalid_state",
                "set_label() requires options.session to be attached",
            )
        loop = self._ensure_loop()
        task = loop.create_task(self._session.append_label(entry_id, label))
        self._pin_task(task)

    async def _action_set_model(self, model: Model) -> bool:
        """Pi parity: ``ExtensionAPI.setModel`` (``types.ts:1228``).

        Sprint 5a delegates to :meth:`AgentHarness.set_model`. Returns
        ``True`` on success (Pi returns ``false`` when no API key is
        available; that branch lands with Phase 4 provider work — Sprint 5a
        always returns ``True``).
        """

        await self.set_model(model)
        return True

    def _action_get_thinking_level(self) -> str:
        """Pi parity: ``ExtensionAPI.getThinkingLevel`` (``types.ts:1231``)."""

        level = self._state.thinking_level
        return level if level is not None else "off"

    def _action_set_thinking_level(self, level: str) -> None:
        """Pi parity ``ExtensionAPI.setThinkingLevel`` + §E.2 GC pin; a non-level raises (#949)."""
        _refuse_a_non_level(level)
        loop = self._ensure_loop()
        task = loop.create_task(self.set_thinking_level(level))
        self._pin_task(task)

    # === Sprint 5b §F — wired bindings for 4 throwing stubs ===

    def _action_append_entry(self, custom_type: str, data: Any = None) -> None:
        """Pi parity ``ExtensionAPI.appendEntry`` (``types.ts:1195``).

        Sprint 5b §F.1: direct delegate to :meth:`Session.append_custom_entry`.
        """

        if self._session is None:
            raise AgentHarnessError(
                "invalid_state",
                "append_entry() requires options.session to be attached",
            )
        loop = self._ensure_loop()
        task = loop.create_task(
            self._session.append_custom_entry(custom_type, data)
        )
        self._pin_task(task)

    def _action_send_message(
        self,
        message: Any,
        *,
        trigger_turn: bool = False,
        deliver_as: str | None = None,
    ) -> None:
        """Pi parity ``ExtensionAPI.sendMessage`` (``types.ts:1178-1182``).

        Sprint 5b §F.2: route by ``deliver_as``:

        - ``"steer"`` → :meth:`steer` (text only)
        - ``"follow_up"`` → :meth:`follow_up` (text only)
        - ``"next_turn"`` or omitted → enqueue onto ``next_turn_queue``
        - ``trigger_turn=True`` + idle → call :meth:`prompt`
        """

        loop = self._ensure_loop()
        text = _extract_message_text(message)
        if deliver_as == "steer":
            call = call_with_input_origin(
                self._input_observation, "steer", "extension", None, self,
                _BASE_INPUT_METHODS["steer"], self.steer, text
            )
            task = loop.create_task(call)
            self._pin_task(task)
            return
        if deliver_as == "follow_up":
            call = call_with_input_origin(
                self._input_observation, "follow_up", "extension", None, self,
                _BASE_INPUT_METHODS["follow_up"], self.follow_up, text
            )
            task = loop.create_task(call)
            self._pin_task(task)
            return
        # next_turn / default path.
        # W4 MINOR-9 elevated fix: Pi parity — ``sendMessage`` is
        # either-enqueue-or-trigger, never both. If we trigger a turn,
        # ``prompt(text)`` is the carrier; otherwise we enqueue onto
        # ``next_turn_queue`` and emit a queue-update so listeners can
        # repaint. Without this split we double-deliver every triggered
        # message (once via the queue, once via prompt).
        if trigger_turn and self._phase == "idle" and self._turn_gate is None:
            turn = call_with_input_origin(
                self._input_observation, "prompt", "extension", None, self,
                _BASE_INPUT_METHODS["prompt"], self.prompt, text
            )
            task = loop.create_task(turn)
            self._pin_task(task)
            return
        if trigger_turn and self._phase == "idle" and _refuses_a_trigger(self._turn_gate):
            # #367 verify round 5 — decided HERE, when the handler asks, not
            # when the task would start: the gate may be lifted by then. A
            # REFUSED turn, not a queued message: a handler awaiting its
            # turn's ``agent_end`` (or ``wait_for_idle``) is woken by it, where
            # a queued message left that wait — and the ``session_start`` emit
            # around it — hanging. Nothing is sent (:meth:`hold_turns`).
            _log.info("trigger_turn while turns are held (%s): refused", self._turn_gate)
            turn = call_with_input_origin(
                self._input_observation, "prompt", "extension", None, self,
                _BASE_INPUT_METHODS["prompt"], self.prompt, text,
                _refused_by=self._turn_gate,
            )
            task = loop.create_task(turn)
            self._pin_task(task)
            return
        msg = _coerce_agent_message(message)
        self._next_turn_queue.append(msg)
        observation = self._input_observation
        observation and observation.enqueue(msg, "extension", "nextTurn")

    def _action_send_user_message(
        self,
        content: Any,
        *,
        deliver_as: str | None = None,
    ) -> None:
        """Pi parity ``ExtensionAPI.sendUserMessage`` (``types.ts:1190-1192``).

        Sprint 5b §F.2: text-extracted form of ``send_message``.
        """

        text = _extract_message_text(content)
        user_msg = UserMessage(content=[TextContent(text=text)])
        self._action_send_message(user_msg, deliver_as=deliver_as)

    def _action_get_commands(self) -> list[Any]:
        """Pi parity ``ExtensionAPI.getCommands`` (``types.ts:1221``).

        Sprint 5b §F.3: enumerate every command across loaded extensions.
        """

        from aelix_coding_agent.extensions.api import SlashCommandInfo

        out: list[Any] = []
        for ext in self._extensions:
            for cmd_name, cmd in ext.commands.items():
                out.append(
                    SlashCommandInfo(
                        name=cmd_name,
                        description=cmd.description,
                        source=cmd.source,
                    )
                )
        return out

    def _action_get_all_tools(self) -> list[Any]:
        """Pi parity: ``ExtensionAPI.getAllTools`` (``types.ts:1215``).

        Snapshots the harness ``_state.tools`` as a list of
        :class:`~aelix_coding_agent.extensions.api.ToolInfo` views.
        """

        from aelix_coding_agent.extensions.api import ToolInfo

        return [
            ToolInfo(name=tool.name, description=getattr(tool, "description", None))
            for tool in self._state.tools
        ]

    async def _before_tool_call_bridge(
        self, ctx: BeforeToolCallContext
    ) -> BeforeToolCallResult | None:
        """Translate the loop callback into a ``tool_call`` hook emit.

        Per D.1.5 we pass ``ctx.args`` by reference — no defensive copy. This
        is the contract that lets a handler mutate the dict and have the
        mutation reach ``tool.execute`` and the after-callback.
        """

        if self._disposed:
            # #663 (ADR-0289) — the bus holds no gate any more: refuse, never run
            # ungated. The reason is the turn gate's when there is one (a stopped
            # runtime's, ``AgentSessionRuntime.stopped``).
            return BeforeToolCallResult(
                block=True, reason=self._turn_gate or "AgentHarness has been disposed"
            )
        # Sprint 5b (ADR-0043 §C.2): dispatch to the tool-typed variant so
        # ``match event:`` narrowing works in handler bodies. Base
        # ``ToolCallHookEvent`` instances are still type-compatible (subclasses).
        hook_event = make_tool_call_event(
            tool_call_id=ctx.tool_call.tool_call_id,
            tool_name=ctx.tool_call.tool_name,
            args=ctx.args,  # SAME REFERENCE — see D.1.5
            assistant_message=ctx.assistant_message,
            context=ctx.context,
        )
        try:
            result = await self._hooks.emit(hook_event)
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"tool_call hook handler raised: {exc}",
            ) from exc
        if isinstance(result, ToolCallResult) and result.block:
            return BeforeToolCallResult(block=True, reason=result.reason)
        return None

    async def _after_tool_call_bridge(
        self, ctx: AfterToolCallContext
    ) -> AfterToolCallResult | None:
        """Translate the loop callback into a ``tool_result`` hook emit.

        Composition order per D.1.6: hook patches FIRST, then the
        application-supplied ``after_tool_call`` override runs on top.
        """

        # Sprint 5b (ADR-0043 §C.2): symmetric typed dispatch for tool_result.
        hook_event = make_tool_result_event(
            tool_call_id=ctx.tool_call.tool_call_id,
            tool_name=ctx.tool_call.tool_name,
            args=ctx.args,
            content=list(ctx.result.content),
            details=ctx.result.details,
            is_error=ctx.result.is_error,
        )
        try:
            hook_patch = await self._hooks.emit(hook_event)
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"tool_result hook handler raised: {exc}",
            ) from exc

        combined: AfterToolCallResult | None = (
            hook_patch if isinstance(hook_patch, ToolResultPatch) else None
        )

        app_callback = self._options.after_tool_call
        if app_callback is not None:
            raw = app_callback(ctx)
            if inspect.isawaitable(raw):
                raw = await raw
            if isinstance(raw, AfterToolCallResult):
                if combined is None:
                    combined = raw
                else:
                    combined = AfterToolCallResult(
                        content=raw.content if raw.content is not None else combined.content,
                        details=raw.details if raw.details is not None else combined.details,
                        is_error=(
                            raw.is_error
                            if raw.is_error is not None
                            else combined.is_error
                        ),
                        terminate=(
                            raw.terminate
                            if raw.terminate is not None
                            else combined.terminate
                        ),
                    )
        return combined

    async def _transform_context_bridge(
        self,
        messages: list[AgentMessage],
        _signal: Any,
    ) -> list[AgentMessage]:
        """Emit ``context`` hook, then chain the app-supplied transform."""

        observation = self._input_observation
        observation and observation.arbitrary_context(self._hooks.has_handlers("context"))
        try:
            result = await self._hooks.emit(ContextHookEvent(messages=list(messages)))
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"context hook handler raised: {exc}",
            ) from exc
        out = (
            list(result.messages)
            if isinstance(result, ContextResult) and result.messages is not None
            else list(messages)
        )
        if self._options.transform_context is not None:
            observation and observation.arbitrary_context(True)
            raw = self._options.transform_context(out, _signal)
            if inspect.isawaitable(raw):
                raw = await raw
            if raw is not None:
                out = list(raw)
        return out

    async def _emit_before_agent_start(
        self, prompt: str, *, source: Literal["interactive", "notice"] = "interactive"
    ) -> BeforeAgentStartResult | None:
        try:
            result = await self._hooks.emit(
                BeforeAgentStartHookEvent(
                    prompt=prompt,
                    system_prompt=self._state.system_prompt,
                    source=source,
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"before_agent_start hook handler raised: {exc}",
            ) from exc
        return result if isinstance(result, BeforeAgentStartResult) else None

    # === Sprint 6a (Phase 4.1) — provider chain emit helpers + StreamFn factory ===

    async def _emit_before_provider_request(
        self,
        model: Model,
        session_id: str | None,
        stream_options: dict[str, Any],
    ) -> dict[str, Any]:
        """Emit ``before_provider_request`` and return the (possibly patched) options.

        Pi parity: ``agent-harness.ts:232-250``. Handlers may return a
        :class:`BeforeProviderRequestResult` with a ``stream_options``
        patch — the reducer deep-merges via
        :func:`_apply_stream_options_patch` and we return the final
        chained dict. When no handler patches, returns ``stream_options``
        unchanged.
        """

        try:
            result = await self._hooks.emit(
                BeforeProviderRequestHookEvent(
                    model=model,
                    session_id=session_id or "",
                    stream_options=dict(stream_options),
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"before_provider_request hook handler raised: {exc}",
            ) from exc
        if (
            isinstance(result, BeforeProviderRequestResult)
            and result.stream_options is not None
        ):
            return dict(result.stream_options)
        return dict(stream_options)

    async def _emit_before_provider_payload(
        self, model: Model, payload: Any
    ) -> Any:
        """Emit ``before_provider_payload`` and return the (possibly patched) payload.

        Pi parity: ``agent-harness.ts:265-280``. The reducer chains
        :class:`BeforeProviderPayloadResult`s; if no handler patches,
        ``payload`` is returned verbatim.
        """

        try:
            result = await self._hooks.emit(
                BeforeProviderPayloadHookEvent(model=model, payload=payload)
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"before_provider_payload hook handler raised: {exc}",
            ) from exc
        if isinstance(result, BeforeProviderPayloadResult):
            return result.payload
        return payload

    async def _emit_after_provider_response(
        self, model: Model, status: int, headers: dict[str, str]
    ) -> None:
        """Emit ``after_provider_response`` (observational — no result).

        Pi parity: ``agent-harness.ts:275`` ``onResponse`` callback.
        Exceptions raised by handlers propagate as
        ``AgentHarnessError("hook", …)`` so authors don't get silent
        misconfigurations.
        """

        try:
            await self._hooks.emit(
                AfterProviderResponseHookEvent(
                    status=status, headers=dict(headers)
                )
            )
        except Exception as exc:
            raise AgentHarnessError(
                "hook",
                f"after_provider_response hook handler raised: {exc}",
            ) from exc

    async def _setup_error_events(
        self, model: Model, text: str, retry_reason: str | None
    ) -> AsyncIterator[AssistantMessageEvent]:
        """A setup failure as a model error's events (#379, pi ``lazyStream``).

        pi's ``createSetupErrorMessage`` shape (``packages/ai/src/api/lazy.ts:
        4-23`` @ 1cedd3272): no content, the model's provenance, the error's
        own text. The ``start`` comes first so the loop emits ``message_start``
        before ``message_end``, as pi's loop does for a message with no partial
        (``packages/agent/src/agent-loop.ts:451-453``) and as a model error
        that began streaming does here; its partial is the failure itself, as
        pi's ``message_start`` carries the final message. The retry decision
        is recorded here, on the harness (:class:`_SetupFailure`), not in the
        message (review round 3).
        """

        failure = AssistantMessage(
            content=[],
            stop_reason="error",
            error_message=_setup_error_text(text),
            timestamp=time.time(),
            api=model.api,
            provider=model.provider,
            model=model.id,
        )
        self._setup_failure = _SetupFailure(message=failure, retry_reason=retry_reason)
        yield AssistantStartEvent(partial=failure)
        yield AssistantErrorEvent(
            reason="error", error=failure, error_message=failure.error_message
        )

    def _make_stream_fn(
        self, get_turn_state: Callable[[], _TurnState]
    ) -> StreamFn:
        """Build the production-path :class:`StreamFn` (Sprint 6a, ADR-0045).

        Pi parity: ``agent-harness.ts:358-389`` ``createStreamFn``.

        The returned closure:

        1. Resolves auth via :attr:`AgentHarnessOptions.get_api_key_and_headers`
           (Pi ``getApiKeyAndHeaders``). Failure / missing apiKey AND
           missing headers raises :class:`AgentHarnessError("auth", …)` -
           except a failure the callback raises with a ``retry_reason``
           (#379), which ends the stream with an error assistant message the
           auto-retry loop retries (pi ``lazyStream``), and any failure inside
           a retry sequence, which ends it with a non-retryable one so the
           sequence closes (#379 review round 2).
        2. Builds an initial :class:`SimpleStreamOptions` snapshot from
           the per-turn ``stream_options`` merged with auth headers.
        3. Emits ``before_provider_request`` and applies the chained
           patch.
        4. Wires ``on_payload`` → emits ``before_provider_payload`` and
           returns the (possibly patched) payload.
        5. Wires ``on_response`` → emits
           ``after_provider_response`` (observational).
        6. Delegates to :func:`aelix_ai.streaming.stream_simple` with the
           assembled options.
        """

        async def stream_fn(
            model: Model,
            context: LlmContext,
            options: SimpleStreamOptions,
        ) -> AsyncIterator[AssistantMessageEvent]:
            turn_state = get_turn_state()
            # An opted-in auth snapshot also guards the live harness selection.
            # Metadata-only changes remain valid; headers are copied, not aliased.
            from aelix_ai.streaming import _model_request_identity

            active_model = self.current_model
            session_id = turn_state.session_id
            # #379 review round 3: a new attempt; the last one's record is spent.
            self._setup_failure = None

            # 1) Resolve auth.
            auth_dict: dict[str, Any] | None = None
            get_auth = self._options.get_api_key_and_headers
            if get_auth is not None:
                try:
                    raw_auth = get_auth(model)
                    if inspect.isawaitable(raw_auth):
                        raw_auth = await raw_auth
                    auth_dict = raw_auth if isinstance(raw_auth, dict) else None
                except Exception as exc:  # noqa: BLE001
                    # #379 / ADR-0251 §4: a failure the callback marks transient
                    # (``retry_reason``: a stored OAuth refresh whose token
                    # endpoint answered 429/500/502/503/504/520/524 or could not
                    # be reached) ends this attempt as an error assistant message,
                    # as pi's ``lazyStream`` does (``packages/ai/src/api/lazy.ts:
                    # 4-23``, ``:46-60`` @ 1cedd3272), so the auto-retry loop
                    # retries the turn with its own budget, backoff and
                    # ``auto_retry_enabled``, and every mode shows what it shows
                    # for a provider's 502. Nothing was sent; the retry asks the
                    # callback again, so a stored credential still owns the
                    # provider (no environment key while it exists).
                    retry_reason = getattr(exc, "retry_reason", None)
                    if isinstance(retry_reason, str) and retry_reason:
                        async for event in self._setup_error_events(
                            model, str(exc), retry_reason
                        ):
                            yield event
                        return
                    # #379 review round 2: any other failure INSIDE a retry
                    # sequence (a refused refresh after a transient one - a
                    # rotated refresh token whose 502'd answer was lost gets
                    # invalid_grant next) ends the turn as a non-retryable error
                    # message, as pi's ``lazyStream`` turns every setup failure
                    # into one: the prompt's #147 arm then emits
                    # ``auto_retry_end(success=False)`` once and resets the
                    # counter, exactly as for a provider's non-retryable error
                    # (pi ``agent-session.ts:1874-1882``). The text is the one the
                    # raise below carries, byte for byte. Outside a sequence the
                    # turn fails at once, as before.
                    text = f"get_api_key_and_headers failed: {exc}"
                    if self._retry_attempt > 0:
                        async for event in self._setup_error_events(model, text, None):
                            yield event
                        return
                    raise AgentHarnessError("auth", text) from exc
                # Pi parity (types.ts:808-811): the callback may return
                # ``undefined`` (here: ``None``) which is "no opinion".
                # Reject only when explicitly returned dict carries
                # neither apiKey nor headers nor a pure closing validator. A
                # validator-only result retains native/env credential resolution.
                if auth_dict is not None and not (
                    auth_dict.get("apiKey") or auth_dict.get("headers")
                    or callable(auth_dict.get("validate"))
                ):
                    text = "get_api_key_and_headers returned neither apiKey nor headers"
                    if self._retry_attempt > 0:  # #379 review round 2, as above
                        async for event in self._setup_error_events(model, text, None):
                            yield event
                        return
                    raise AgentHarnessError("auth", text)

            api_key = (auth_dict or {}).get("apiKey")
            auth_headers = (auth_dict or {}).get("headers") or {}
            validate_auth = (auth_dict or {}).get("validate")
            active_identity = _model_request_identity(active_model) if callable(validate_auth) else None

            async def _validate_request(request_model: Model) -> None:
                try:
                    if not callable(validate_auth):
                        return
                    result = validate_auth(request_model)
                    if inspect.isawaitable(result):
                        await result
                    if _model_request_identity(self.current_model) != active_identity:
                        raise RuntimeError("Current model changed after request authentication; select the model again")
                except Exception as exc:  # noqa: BLE001 — closing failure is fatal, never OAuth retry
                    # Adapters may convert this raise into AssistantErrorEvent.
                    # Keep the fatal identity outside its text/type, just as
                    # auth setup failures survive message_end replacements.
                    self._setup_failure = _SetupFailure(message=None, retry_reason=None)
                    raise AgentHarnessError("auth", f"Request authentication snapshot is no longer valid: {exc}") from exc

            # 2) Snapshot — Pi parity ``snapshotOptions``: turn state +
            # auth headers (auth wins on key collision).
            merged_headers: dict[str, str] = dict(
                turn_state.stream_options.get("headers") or {}
            )
            merged_headers.update(auth_headers)
            snapshot_dict: dict[str, Any] = dict(turn_state.stream_options)
            snapshot_dict["headers"] = merged_headers

            # 3) before_provider_request — chained patch.
            chained = await self._emit_before_provider_request(
                model, session_id, snapshot_dict
            )

            # 4 + 5) on_payload + on_response callbacks.
            async def _on_payload(payload: Any, _model: Model) -> Any:
                return await self._emit_before_provider_payload(model, payload)

            async def _on_response(
                response: ProviderResponse, _model: Model
            ) -> None:
                await self._emit_after_provider_response(
                    model, response.status, response.headers
                )

            # 6) Final SimpleStreamOptions for the provider call.
            opts = SimpleStreamOptions(
                api_key=api_key,
                headers=dict(chained.get("headers") or {}),
                metadata=dict(chained.get("metadata") or {}),
                signal=options.signal,
                cache_retention=chained.get("cacheRetention"),
                transport=chained.get("transport"),
                timeout_ms=chained.get("timeoutMs"),
                max_retries=chained.get("maxRetries"),
                max_retry_delay_ms=chained.get("maxRetryDelayMs"),
                reasoning=options.reasoning,
                session_id=session_id,
                on_payload=_on_payload,
                on_response=_on_response,
                client=options.client,
                validate_request=_validate_request if callable(validate_auth) else None,
            )

            # W6 Fix 1: translate adapter-layer _AuthError to harness contract
            # (W4 MAJOR-2 / spec §D.2 promise — without this, OAuth-token
            # rejection from providers/anthropic.py bubbles up untranslated).
            from aelix_ai.providers.anthropic import _AuthError  # noqa: PLC0415

            try:
                iterator = await stream_simple(model, context, opts)
                async for event in iterator:
                    yield event
            except _AuthError as exc:
                raise AgentHarnessError("auth", str(exc)) from exc

        return stream_fn

    def _request_response_is_terminal(self, message: AssistantMessage) -> bool:
        """Setup refusal ends this loop independently of hook-rewritten display data.

        Transient OAuth failures also end the loop; the outer harness alone owns
        their retry. Closing refusals have no retry reason. Queues remain pending
        for a later user prompt rather than reopening this request's dispatch.
        """
        failure = self._setup_failure
        # ADR-0306 — the tool-less call after a consumed final steer ends the run (a retry of it: tool-less, ends it too).
        return self._final_consumed or (failure is not None and message is failure.message)

    # === Run loop ===

    def _visible_stream(self, event: AgentEvent, stream_id: str | None) -> str | None:
        if isinstance(event, (MessageStartEvent, MessageUpdateEvent, MessageEndEvent)) and (
            self.is_notice_message(event.message) or event.message.role not in ROLES
        ):
            return None
        return stream_id

    async def _persist_observed_message(
        self,
        message: AgentMessage,
        answered: _UnansweredInputs | None,
        *,
        notice: bool,
        tracked: bool,
        replaced: bool,
    ) -> TranscriptOutcome | None:
        observation = self._input_observation
        record = observation and observation.take_receipt_target(message)
        if self._session is None or notice:
            return None
        try:
            if tracked:
                receipt = await self._session.append_message_receipt(message)
                entry_id = receipt.entry_id
                outcome = TranscriptOutcome(
                    "stored" if receipt.stored is not None else "storageOnly",
                    receipt.stored,
                    replaced,
                )
            else:
                entry_id = await self._session.append_message(message)
                outcome = None
        except Exception as exc:  # noqa: BLE001 — classic listeners still receive the end
            _log.debug("session append raised on message_end", exc_info=True)
            if not tracked:
                return None
            uncertain = isinstance(exc, MessageAppendError) and exc.uncertain
            outcome = TranscriptOutcome("unknown" if uncertain else "notStored")
            entry_id = None
        else:
            if answered is not None:
                answered.safe_leaf = entry_id
        if observation is not None and record is not None:
            observation.receipt(record, outcome, entry_id)
        return outcome

    async def _run(
        self,
        prompts: list[AgentMessage],
        *,
        system_prompt: str,
        pending_inputs: list[AgentMessage] | None = None,
    ) -> list[AgentMessage]:
        # #334 — runs under its ``prompt()``'s claim and flips nothing: the
        # phase is "turn" from the prompt's entry to its release, and this
        # method's ``finally`` no longer sets it idle (that is what let a second
        # ``prompt()`` in during the retry backoff and the closing checks). No
        # defensive ``self._phase = "turn"`` either — it would mask a nested
        # compaction that failed to hand "turn" back.
        #
        # The abort flag is still cleared here for a re-run (the tail read it just
        # before); an abort made after it survives this run, which is what the
        # tail's checks in ``prompt()`` read. #684 — not for the first run when
        # one was made since the prompt began (``prompt()`` cleared any older
        # one): see ``aborted_before`` below.
        if pending_inputs is None or not self._abort_requested:
            self._abort_requested = False
            self._withdraw_requested = False
        uncommitted_inputs = list(pending_inputs or [])
        observation = self._input_observation
        # Sprint 4b §F — state.messages source flip: when a Session is
        # attached, derive the turn's messages list from
        # ``session.build_context().messages`` (Pi parity:
        # ``agent-harness.ts:419, 427`` rebuilds per turn). When None, keep
        # the in-memory primary (Sprint 3b backward compat per ADR-0022
        # §"Aelix-additive divergences" item 3).
        try:
            if self._session is not None:
                session_ctx = await self._session.build_context()
                turn_messages: list[AgentMessage] = list(session_ctx.messages)
                turn_session_id = self._state.session_id
                if self._notices_enabled:
                    # #722 (Codex #2) — which placed notices this context holds,
                    # so a boundary that adopts an entry shows it unless it is here.
                    self._context_notice_ids = {
                        entry.details[NOTICE_ID_KEY]  # type: ignore[union-attr]
                        for entry in await self._session.get_branch()
                        if entry.type == "custom_message"
                        and is_notice_details(getattr(entry, "details", None))
                    }
            else:
                turn_messages = list(self._state.messages)
                turn_session_id = self._state.session_id
        except BaseException:
            # #320 — the loop has not received any input yet. Preserve the
            # submitted messages, including the live user message, ahead of
            # anything queued during the await. Hook-injected messages are
            # deliberately excluded: before_agent_start will generate them
            # again. A retry's inputs are already committed and supplies none.
            if uncommitted_inputs:
                self._next_turn_queue = uncommitted_inputs + self._next_turn_queue
                observation and observation.restore(uncommitted_inputs)
            raise
        # F-10: install per-turn snapshot so ``_current_system_prompt`` returns
        # the chained value resolved by ``before_agent_start`` for the duration
        # of this turn only. Sprint 4b extends with messages + session_id per
        # ADR-0025 §"Pending extensions".
        self._turn_state = _TurnState(
            system_prompt=system_prompt,
            model=self._state.model,
            messages=turn_messages,
            session_id=turn_session_id,
            # Sprint 6a (ADR-0045) — clone the live ``state.stream_options``
            # into the per-turn snapshot so ``_make_stream_fn`` chains
            # patches against an immutable baseline.
            stream_options=dict(self._state.stream_options or {}),
        )
        try:
            config = AgentLoopConfig(
                model=self._state.model,
                convert_to_llm=(
                    self._options.convert_to_llm or default_convert_to_llm
                ),
                transform_context=self._transform_context_bridge,
                get_api_key=self._options.get_api_key,
                get_steering_messages=self._drain_steering,
                get_follow_up_messages=self._drain_follow_up,
                should_stop_after_response=self._request_response_is_terminal,
                before_tool_call=self._before_tool_call_bridge,
                after_tool_call=self._after_tool_call_bridge,
                # Sprint 3c §A.5 — Pi parity, default "parallel".
                tool_execution=self._options.tool_execution,
                # ADR-0135 (P0 #1): snapshot the live thinking level into the
                # per-turn config so the loop forwards it on
                # ``SimpleStreamOptions.reasoning``. ``"off"``/unset collapses
                # to ``None`` so adapters omit reasoning uniformly (pi parity:
                # ``streamSimpleAnthropic`` gates on ``!options.reasoning`` and
                # OpenAI maps ``"off"`` → ``undefined``). Re-read every turn —
                # a ``set_thinking_level`` between prompts is picked up here
                # with no ``prepare_next_turn`` dependency (mirrors set_model).
                reasoning=(
                    self._state.thinking_level
                    if self._state.thinking_level
                    and self._state.thinking_level != "off"
                    else None
                ),
            )
            # F-9: apply the active-tool filter without mutating ``_state.tools``.
            active = self._state.active_tool_names
            if active is None:
                active_tools = list(self._state.tools)
            else:
                active_set = set(active)
                active_tools = [t for t in self._state.tools if t.name in active_set]
            # Sprint 4b §F — when Session attached, ``turn_messages`` is
            # already derived from ``session.build_context().messages`` above.
            # Otherwise it's a fresh copy of ``state.messages`` (backward
            # compat). Either way we pass the snapshot, not ``state.messages``
            # directly, so per-turn mutations don't leak.
            context = AgentContext(
                system_prompt=system_prompt,
                messages=list(turn_messages),
                tools=active_tools,
            )

            async def deliver(event: AgentEvent, stream_id: str | None) -> AgentMessage | None:
                observation and observation.before_event(event)
                # P0 #7 Wave 3 (ADR-0145, supersedes ADR-0013 + ADR-0018) —
                # ``message_end`` is now a REPLACEMENT reducer. The order is
                # REORDERED vs the old observational path: the hook reduction
                # runs FIRST so we can persist (and return) the REPLACEMENT,
                # not the original. pi parity: ``runner.ts:714``
                # ``emitMessageEnd`` returns the replaced message; the consumer
                # (``agent-session.ts:669``) mutates the message in place so the
                # persisted/state copies all see it. ``AgentMessage`` is a
                # frozen dataclass, so aelix swaps by identity (loop return)
                # instead — see ``loop.py`` ``_stream_assistant_response``.
                if event.type == "message_end":
                    # #572: what the adapter described, kept before any hook runs.
                    if isinstance(event.message, AssistantMessage):
                        self._error_record = _record_provider_error(event.message)
                    # 1) Run the hook reduction FIRST. The new
                    #    ``_reducer_message_end`` returns the replaced
                    #    ``AgentMessage`` (same role) or ``None`` (no
                    #    replacement). Hook errors are listener-style swallowed
                    #    so a faulty handler cannot break the loop (the reducer
                    #    itself only raises for ``error_mode="throw"``; any such
                    #    raise is caught here and logged — pi parity with the
                    #    observational fan-out it replaces).
                    reduced: AgentMessage | None = None
                    try:
                        reduced = await self._hooks.emit(_to_hook_event(event))
                    except Exception as exc:  # noqa: BLE001
                        _log.debug(
                            "message_end hook reducer raised: %r",
                            exc,
                            exc_info=True,
                        )
                        reduced = None
                    final_message = (
                        reduced
                        if (reduced is not None and reduced is not event.message)
                        else event.message
                    )
                    # #320 — commit at the same lifecycle boundary as the
                    # session, not only when the entire loop returns. A later
                    # provider/tool failure or cancellation must retain inputs
                    # and completed partial turns. Use the reduced message in
                    # both stores, and never append the loop's return again.
                    self._state.messages.append(final_message)
                    # Admission happens at this commit, not when the loop was
                    # scheduled: cancellation in agent_start/message_start or
                    # the reducer still owes the uncommitted input back. Match
                    # the original identity since hooks may replace it.
                    for input_index, pending in enumerate(uncommitted_inputs):
                        if pending is event.message:
                            uncommitted_inputs.pop(input_index)
                            break
                    # #654 (ADR-0286) — before the append's await, in which a
                    # cancel can land: an answer already committed to state keeps
                    # what led to it, whether or not its entry made it to the file.
                    unanswered = self._unanswered
                    answered = unanswered is not None and _answers_input(final_message)
                    # #722 — a placed notice: already written, and not the user's input.
                    notice = self.is_notice_message(event.message)
                    if unanswered is not None:
                        if answered:
                            unanswered.committed.clear()
                            observation and observation.answered()
                        elif not isinstance(final_message, AssistantMessage) and not notice:
                            unanswered.committed.append((event.message, final_message))
                    # #379 review round 3: the setup failure's record follows the
                    # message the hooks leave (the loop swaps it into state).
                    failure = self._setup_failure
                    if (
                        failure is not None
                        and not failure.ended
                        and isinstance(event.message, AssistantMessage)
                    ):
                        failure.message = (
                            final_message
                            if isinstance(final_message, AssistantMessage)
                            else event.message
                        )
                        failure.ended = True
                    # #572: and so does the adapter's error text.
                    record = self._error_record
                    if (
                        record is not None
                        and record.message is event.message
                        and isinstance(final_message, AssistantMessage)
                    ):
                        record.message = final_message
                    stream_id = self._visible_stream(event, stream_id)
                    persist = self._persist_observed_message
                    observation and observation.admit(
                        event.message, final_message, stream_id, notice=notice,
                        base_persistence=is_base_method(persist, self, _BASE_INPUT_PERSIST),
                    )
                    outcome = await persist(
                        final_message,
                        unanswered if answered else None,
                        notice=notice,
                        tracked=stream_id is not None,
                        replaced=final_message is not event.message,
                    )
                    await self._emit_to_subscribers(event, stream_id, outcome)
                    # 4) Close recovery before tools or later responses (#197).
                    await self._close_recovered_retry(final_message)
                    # #684 — an abort made before this run's task existed ends it
                    # here, once the last of its inputs is in: the cancel
                    # ``abort()`` would have sent, before anything is asked of the model.
                    if aborted_before and not uncommitted_inputs:
                        raise asyncio.CancelledError
                    # 5) Return the replacement for the loop's identity swap
                    #    into context/new/state messages. The hook reduction
                    #    already ran in step 1; do not fan out a second time.
                    return reduced
                await self._emit_to_subscribers(event, self._visible_stream(event, stream_id))
                # Sprint 6h₂₀ (ADR-0128) — UI-only retry events
                # (``auto_retry_start``/``auto_retry_end``) go to subscribers
                # via the listener loop above (the TUI renderer subscribes for
                # the countdown UI), but they are NOT extension lifecycle hooks
                # and have no ``HookEvent`` projection in ``_to_hook_event``.
                # pi parity: pi emits these only to ``agent-session``'s own
                # listeners, not through the hook bus.
                if event.type in ("auto_retry_start", "auto_retry_end"):
                    return None
                # Then fan-out to the hook bus as observational lifecycle events.
                # ADR-0030: ``_to_hook_event`` returns ``HookEvent`` (not
                # ``HookEvent | None``) — every AgentEvent has a 1:1 projection.
                hook_payload = _to_hook_event(event)
                try:
                    await self._hooks.emit(hook_payload)
                except Exception as exc:  # noqa: BLE001
                    # Listener-style projection: lifecycle hook errors are
                    # swallowed so a faulty observer cannot break the loop.
                    # Matches Pi ``subscribe()`` behavior
                    # (``agent-harness.ts:649-660``).
                    _log.debug(
                        "lifecycle hook handler raised: %r", exc, exc_info=True
                    )
                # Sprint 3b — after a turn_end projection, flush pending
                # session writes (Pi: ``agent-harness.ts:417``) and emit
                # ``save_point`` with the had-pending flag.
                if event.type == "turn_end":
                    had_pending = bool(self._pending_session_writes)
                    # Issue #301: the flush no longer raises when one write
                    # fails, so this call site can no longer take the turn
                    # down with it — but the save point must stop claiming
                    # everything was committed. ``failed_writes`` carries the
                    # count of records that did not reach the session.
                    failed_writes = await self.flush_pending_session_writes()
                    try:
                        await self._hooks.emit(
                            SavePointHookEvent(
                                had_pending_mutations=had_pending,
                                failed_writes=failed_writes,
                            )
                        )
                    except Exception as exc:  # noqa: BLE001
                        _log.debug(
                            "save_point hook handler raised: %r",
                            exc,
                            exc_info=True,
                        )
                # Non-message_end events never carry a replacement.
                return None

            async def classic_emit(event: AgentEvent) -> AgentMessage | None:
                return await deliver(event, None)

            emit = _OccurrenceSink(deliver, observation=observation) if self._transcript_listener else classic_emit

            try:
                # Sprint 6a (Phase 4.1, ADR-0045 §D.1): if an explicit
                # ``stream_fn`` was injected (Sprint 1–5 test mock path)
                # use it verbatim; otherwise build the production-path
                # ``_make_stream_fn`` closure that emits the 3 provider
                # hook events and delegates to ``stream_simple``.
                if self._turn_refusal is not None:
                    # #367 verify round 5 — the gate's refused turn: it fails
                    # where a request would be built, before any provider hook,
                    # so ``_run``'s failure close-out below emits what a turn
                    # that cannot reach its model emits, and nothing is sent.
                    effective_stream_fn: StreamFn | None = _refusing_stream_fn(self._turn_refusal)
                elif self._options.stream_fn is not None:
                    effective_stream_fn = self._options.stream_fn
                else:
                    effective_stream_fn = self._make_stream_fn(
                        lambda: self._turn_state  # type: ignore[return-value]
                        if self._turn_state is not None
                        else _TurnState(
                            system_prompt=self._state.system_prompt,
                            model=self._state.model,
                        )
                    )
                # ADR-0306 — whichever was chosen, with no tools once the final
                # steer was consumed (one call, no branch: this method is listed).
                effective_stream_fn = self._without_tools_after_final(effective_stream_fn)
                # #684 — an abort made since the prompt began and before this
                # task exists (an ``input`` or ``before_agent_start`` handler, the
                # context read above: #336's window) has no task to cancel. The
                # first run then commits its inputs and ends there (``emit``), as
                # a turn ``abort()`` cancelled before its first request does — an
                # Esc takes them back out, any other abort keeps them — and
                # nothing is sent. Cleared, the turn went to the model, and a swap
                # waiting for the Esc's withdraw waited for its whole answer.
                aborted_before = pending_inputs is not None and self._abort_requested
                # #698 (ADR-0290) — how the loop learns its turn was cancelled when
                # whoever caught the cancel went on: ``abort()`` says so, and a cancel
                # of this task reaches the turn's through the ``await`` below with
                # nothing of ours in between. This task is parked there for the whole
                # turn, so its count cannot go stale from here on, and what an ``input``
                # or ``before_agent_start`` hook left on it is under this read. The
                # turn task's own count says nothing: anything running on it can leave
                # it up with no cancel behind it.
                self._turn_cancelled = False
                awaiting_task = asyncio.current_task()
                awaiting_cancels = awaiting_task.cancelling() if awaiting_task else 0

                def cancel_requested() -> bool:
                    return self._turn_cancelled or (
                        awaiting_task is not None
                        and awaiting_task.cancelling() > awaiting_cancels
                    )

                config.cancel_requested = cancel_requested
                # Sprint 3c §C.2 — wrap the loop in a task so abort() can
                # cancel it. We await the task (not the coroutine directly)
                # and surface CancelledError as the expected abort path.
                turn_task = asyncio.create_task(
                    agent_loop(
                        prompts,
                        context,
                        config,
                        emit=emit,
                        stream_fn=effective_stream_fn,
                    )
                )
                self._current_turn_task = turn_task
                try:
                    new_messages = await turn_task
                except asyncio.CancelledError:
                    # Sprint 3c §C.2 — abort() called ``task.cancel()`` during
                    # an in-flight turn. Treat this as a normal abort path:
                    # we already cleared queues + flipped _abort_requested in
                    # abort(); just return without raising. The phase stays
                    # the prompt's until ``prompt()``'s release (#334).
                    if self._abort_requested:
                        observation and observation.set_outcome("aborted")
                        # #654 (ADR-0286) — first, so that the terminator's
                        # ``agent_end`` never carries what left context.
                        if self._withdraw_requested:
                            await self._withdraw_unanswered_inputs(uncommitted_inputs)
                        # RPC sprint — an aborted turn MUST still produce a
                        # terminator. Previously this returned here and emitted
                        # nothing, so every automated parent (``RpcClient.
                        # prompt_and_wait``, whose sole completion signal is
                        # ``agent_end``) blocked for its full 60 s timeout.
                        #
                        # Pi parity, but deliberately NOT via ``emitRunFailure``:
                        # pi's *primary* abort path is ``agent-loop.ts:196-199``,
                        # which emits ``turn_end`` + ``agent_end`` and RETURNS
                        # normally — it never throws and never synthesises a
                        # ``message_start``/``message_end`` pair.
                        # ``emitRunFailure`` is pi's fallback for a genuinely
                        # *thrown* error, and routing abort through it would
                        # stack a synthetic message_start on top of the real
                        # assistant message_start already in flight — a shape pi
                        # never produces.
                        #
                        # Emitting only these two also keeps abort off the
                        # session write path: ``message_end`` is what calls
                        # ``session.append_message`` (see :4175-4177 above), so
                        # a resumed session does not gain a bodiless assistant
                        # turn with no preceding user message. The message is
                        # appended to in-memory state only, so that
                        # ``state.messages[-1].stop_reason`` still reads
                        # ``"aborted"`` for ``modes/print_mode.py`` — the one
                        # consumer of that stop reason in the product.
                        aborted_message = AssistantMessage(
                            content=[],
                            stop_reason="aborted",
                        )
                        self._state.messages.append(aborted_message)
                        # #672, #673 (ADR-0290) — each emit in a task of its own,
                        # held where ``abort()`` looks, because the loop task above
                        # is finished: without this a listener parked here could not
                        # be reached by any number of Esc presses. A cancel from
                        # ``abort()`` ends that one emit and the next event goes on.
                        # A cancel of this prompt itself comes up the ``await`` too,
                        # and shows on this task's own count, and it propagates.
                        prompt_task = asyncio.current_task()
                        outer_cancels = prompt_task.cancelling() if prompt_task else 0

                        async def emit_held(closure: AgentEvent) -> None:
                            # Published from inside, not by the caller: a cancel before
                            # a task's first step ends a coroutine that never ran, and
                            # the event would reach nobody. An abort before this line
                            # aims at a finished task and does nothing.
                            self._current_turn_task = asyncio.current_task()
                            await emit(closure)

                        for closure_event in (
                            TurnEndEvent(message=aborted_message, tool_results=[]),
                            AgentEndEvent(messages=list(self._state.messages)),
                        ):
                            try:
                                await asyncio.ensure_future(emit_held(closure_event))
                            except asyncio.CancelledError:
                                if prompt_task and prompt_task.cancelling() > outer_cancels:
                                    raise
                                _log.debug(
                                    "a cancel ended the abort close-out's %s",
                                    closure_event.type,
                                )
                            except Exception as emit_exc:  # noqa: BLE001
                                _log.debug(
                                    "emit during abort close-out raised: %r",
                                    emit_exc,
                                    exc_info=True,
                                )
                        return []
                    raise
                finally:
                    self._current_turn_task = None
            except Exception as exc:
                # Pi parity: synthesize failure assistant message + emit closure events.
                #
                # RPC sprint — widened from ``except AgentHarnessError``. Pi's
                # filter is a bare ``catch (error)`` (``agent-harness.ts:568``),
                # so any exception type produced a terminator there while in
                # Aelix anything other than ``AgentHarnessError`` escaped
                # silently and hung every ``agent_end``-waiting parent.
                #
                # NOT widened to ``BaseException``/``CancelledError``: abort is
                # handled above and returns before reaching here, and a
                # ``CancelledError`` that is *not* an abort is an outer
                # cancellation which must propagate untouched. (``CancelledError``
                # derives from ``BaseException``, not ``Exception``, since 3.8 —
                # so this clause cannot catch it by accident.)
                #
                # The ``raise`` at the end of this block is preserved
                # deliberately: callers keep seeing the same exception they saw
                # before, so the only behavioural delta is the added events.
                failure = AssistantMessage(
                    content=[TextContent(text=f"[error] {exc}")],
                    stop_reason="error",
                    error_message=str(exc),
                )

                def failure_events() -> Iterator[AgentEvent]:
                    yield MessageStartEvent(message=failure)
                    yield MessageEndEvent(message=failure)
                    yield TurnEndEvent(message=failure, tool_results=[])
                    # Build after message_end committed the failure/replacement.
                    yield AgentEndEvent(messages=list(self._state.messages))

                failure_emit = _occurrence_sink(emit)
                for closure_event in failure_events():
                    try:
                        await failure_emit(closure_event)
                    except Exception as emit_exc:  # noqa: BLE001
                        _log.debug("emit during hook-fail close-out raised: %r", emit_exc, exc_info=True)
                raise
            # Settled event: this run is over. Not idle yet — ``prompt()``'s
            # tail may still retry or compact (#334).
            # Sprint 3b populates ``next_turn_count`` from the queue size at
            # turn settlement (Pi parity, types.ts:491-494).
            try:
                await self._hooks.emit(
                    SettledHookEvent(next_turn_count=len(self._next_turn_queue))
                )
            except Exception as exc:  # noqa: BLE001
                _log.debug("settled hook handler raised: %r", exc, exc_info=True)
            return new_messages
        finally:
            # Before any cleanup await: a cancelled reducer/listener can leave
            # only part of the input list committed. Restore that remainder,
            # once, ahead of late queue entries; completed messages stay put.
            if uncommitted_inputs:
                self._next_turn_queue = uncommitted_inputs + self._next_turn_queue
                observation and observation.restore(uncommitted_inputs)
            # Safety net: guarantee a flush even if the loop crashed before
            # turn_end fired. Idempotent if turn_end already drained the queue.
            # Issue #301: a write that the session refuses is now handled
            # inside the flush (logged at WARNING, counted, drain continues),
            # and ``assert_never`` on an unhandled variant is the only
            # ``Exception`` left that can reach here — a broken dispatcher,
            # not a storage failure, and not worth hiding at DEBUG. There is
            # no ``save_point`` on this path, so the per-item WARNING the
            # flush already logged is the only report.
            # This is the abort tail's BACKSTOP, not where it normally lands.
            # The flush does hand the un-attempted remainder back on
            # ``CancelledError``, but on an abort the close-out's synthetic
            # ``TurnEndEvent`` (``:4680-4685``) has already re-run the turn_end
            # projection's flush at ``:4593``, and THAT is what writes the tail
            # inside the same ``prompt()`` — measured by wrapping the flush and
            # reading the caller's line number: by the time this runs the queue
            # is empty and it writes nothing. Suppress that ``TurnEndEvent``
            # and this net delivers the tail itself (measured); it is also what
            # delivers when the cancellation is NOT an abort (the ``raise`` at
            # ``:4693``). A later turn's ``turn_end`` flush is the backstop
            # after that.
            try:
                await self.flush_pending_session_writes()
            except Exception:  # noqa: BLE001
                _log.warning(
                    "flush_pending_session_writes raised in finally — "
                    "the broken entry was dropped; the un-attempted tail was requeued",
                    exc_info=True,
                )
            self._turn_state = None

    async def _withdraw_unanswered_inputs(
        self, uncommitted_inputs: list[AgentMessage] | None = None
    ) -> None:
        """Take what the model never answered out of context (#654, ADR-0286).

        ``uncommitted_inputs`` is the running ``_run``'s list, for a cancel that
        landed before an input committed. Live state and the queue change first and
        synchronously, so a second cancel can only cost the session write. Takes the
        tracker with it, so a later call finds nothing. Lines the abort cleared go on the
        event whether or not anything committed.
        """

        unanswered = self._unanswered
        if unanswered is None:
            await self._emit_withdrawn_queue()
            return
        prompt = unanswered.prompt
        pending = uncommitted_inputs if uncommitted_inputs is not None else []
        prompt_uncommitted = any(m is prompt for m in pending)
        if not unanswered.committed and not prompt_uncommitted:
            await self._emit_withdrawn_queue()
            return
        self._unanswered = None
        committed = unanswered.committed
        observation = self._input_observation
        observation and observation.withdraw(committed, prompt if prompt_uncommitted else None)
        prompt_withdrawn = prompt_uncommitted or any(o is prompt for o, _ in committed)

        # In commit order, so the queue keeps it: what committed went ahead of what
        # did not. Taking both here keeps ``_run``'s ``finally`` from putting the
        # uncommitted remainder in front of the rest.
        requeued = [
            o for o, _ in committed if any(o is drained for drained in unanswered.drained)
        ]
        requeued.extend(m for m in pending if m is not prompt)
        pending.clear()
        if requeued:
            self._next_turn_queue = requeued + self._next_turn_queue
            observation and observation.restore(requeued)

        finals = [final for _, final in committed]

        # A failed answer goes with its input. Nothing else behind the first input
        # is touched: an answer would have emptied ``committed``, and what is left
        # is a neighbour, such as a message written between two attempts.
        def is_withdrawn(message: AgentMessage) -> bool:
            return any(message is final for final in finals) or (
                isinstance(message, AssistantMessage)
                and message.stop_reason in ("error", "aborted")
            )

        if committed:
            start = next(
                (i for i, m in enumerate(self._state.messages) if m is finals[0]), None
            )
            if start is None:
                _log.warning("withdrawn input is not in live state; state left as it is")
            else:
                self._state.messages[start:] = [
                    m for m in self._state.messages[start:] if not is_withdrawn(m)
                ]

        if committed and self._session is not None:
            # The storage policy of ``emit``: a refused write is logged.
            try:
                await self._session.withdraw_tail(
                    unanswered.safe_leaf,
                    lambda entry: entry.type == "message" and is_withdrawn(entry.message),  # type: ignore[union-attr]
                )
            except Exception:  # noqa: BLE001
                _log.warning("withdrawing input from the session failed", exc_info=True)

        if requeued:
            with contextlib.suppress(AgentHarnessError):
                await self._emit_queue_update()

        given_back: list[AgentMessage] = [prompt] if prompt_withdrawn else []
        not_the_users = [prompt, *unanswered.drained, *unanswered.injected]
        given_back.extend(
            o
            for o, _ in committed
            if isinstance(o, UserMessage) and not any(o is m for m in not_the_users)
        )
        await self._emit_input_withdrawn(given_back, prompt_withdrawn=prompt_withdrawn)

    async def _emit_withdrawn_queue(self) -> None:
        """``input_withdrawn`` for cleared queue lines alone; nothing when there are none."""

        if self._withdrawn_queued:
            await self._emit_input_withdrawn([], prompt_withdrawn=False)

    async def _emit_input_withdrawn(
        self, messages: list[AgentMessage], *, prompt_withdrawn: bool
    ) -> None:
        """The event, with the queued lines behind ``messages``. Takes them, so each goes once."""

        queued, self._withdrawn_queued = self._withdrawn_queued, []
        event = InputWithdrawnEvent(messages=[*messages, *queued], prompt_withdrawn=prompt_withdrawn)
        await self._emit_to_subscribers(event)
        try:
            await self._hooks.emit(_to_hook_event(event))
        except Exception as exc:  # noqa: BLE001
            _log.debug("input_withdrawn hook handler raised: %r", exc, exc_info=True)

    async def _drain_steering(self) -> list[AgentMessage]:
        # #722 — a boundary takes pending notices too, ahead of the lines it
        # drains: they are written now and those at their ``message_end``, so
        # the file and the model see them in the same order. With the inbox off
        # (``notice_inbox``) this is the drain it was before #722.
        steering = self._steering_queue.drain()
        self._input_observation and self._input_observation.detach(steering)
        self._note_final(steering)  # ADR-0306 — at every drain, notices or not
        if not self._notices_enabled:
            return steering
        return [*await self._place_notices(), *steering]

    async def _drain_follow_up(self) -> list[AgentMessage]:
        follow_up = self._follow_up_queue.drain()
        self._input_observation and self._input_observation.detach(follow_up)
        if not self._notices_enabled:
            return follow_up
        return [*await self._place_notices(), *follow_up]

    # === #722 (ADR-0293) — the notice inbox ====================================

    def post_notice(
        self,
        notice: Notice,
        *,
        on_placed: Callable[[Notice, str], None] | None = None,
    ) -> bool:
        """Queue ``notice`` for the model; ``False`` when its id is already known here.

        Never starts a turn: a running one takes it at its next boundary, and
        an idle harness waits for its host to call :meth:`prompt_notices` (the
        TUI's waker, the print drain). ``on_placed(notice, entry_id)`` is called
        once the entry is in the session, synchronously, from the placing task.
        Raises ``AgentHarnessError("invalid_state")`` when the inbox is off
        (``AgentHarnessOptions.notice_inbox``).
        """

        self._require_notices()
        return self._inbox.post(notice, on_placed)

    @property
    def notices_enabled(self) -> bool:
        """Whether this harness has the notice inbox (``AgentHarnessOptions.notice_inbox``)."""

        return self._notices_enabled

    def _require_notices(self) -> None:
        if not self._notices_enabled:
            raise AgentHarnessError(
                "invalid_state", "this harness has no notice inbox (notice_inbox is off)"
            )

    @property
    def pending_notices(self) -> int:
        """Notices posted and not yet claimed by a boundary."""

        return self._inbox.pending

    def undelivered_notices(self) -> list[Notice]:
        """Every notice this harness holds that is not placed: claimed, pending or held."""

        return self._inbox.undelivered()

    def held_notices(self) -> dict[str, str]:
        """``notice_id`` → why it is held out of every drain (``placement_conflict``)."""

        return self._inbox.held()

    def add_notice_listener(self, listener: Callable[[NoticeChange], None]) -> Callable[[], None]:
        """Call ``listener`` when a notice is queued, placed or held, turns are released, or the harness goes idle.

        Synchronous and from the changing task; returns the unsubscribe. The
        TUI's waker re-checks its gates on each call. Raises as
        :meth:`post_notice` does when the inbox is off.
        """

        self._require_notices()
        return self._inbox.add_listener(listener)

    async def notice_changed(self) -> None:
        """Return at the next inbox change (see :meth:`add_notice_listener`)."""

        self._require_notices()
        await self._inbox.changed()

    def is_notice_message(self, message: object) -> bool:
        """Whether ``message`` is one a boundary made from a placed notice (by identity)."""

        return self._notice_messages.get(id(message)) is message

    async def unanswered_notice_at_leaf(self) -> bool:
        """Whether the last message on the current path is a placed notice nothing answered.

        A notice placed by a turn that then ended before the model answered (an
        abort, a crash, a ``-p`` run cut short) is still the leaf's last message.
        :meth:`prompt_notices` runs a turn for it with nothing new placed.
        ``False``, with nothing read, when the inbox is off.
        """

        if not self._notices_enabled:
            return False
        if self._session is None:
            for message in reversed(self._state.messages):
                if isinstance(message, AssistantMessage):
                    return False
                if self.is_notice_message(message):
                    return True
            return False
        for entry in reversed(await self._session.get_branch()):
            kind = entry.type
            if kind == "custom_message":
                return is_notice_details(getattr(entry, "details", None))
            if kind in ("message", "compaction", "branch_summary"):
                return False
        return False

    @property
    def final_consumed(self) -> bool:
        """Whether the run that started last read a final steer (ADR-0306; #123 fix round 1, F5).

        Raised by the drain that returns a ``steer(final=True)`` message and
        lowered when the next run starts (:meth:`prompt`, :meth:`prompt_notices`),
        so between two runs it says whether the earlier one was told to finish.
        A host that must start no further run after that reads it there (print
        mode: ``modes/print_mode._wrapped_up``). Read-only; who asked and why
        stay outside the kernel.
        """

        return self._final_consumed

    async def prompt_notices(self, *, source: Literal["notice"] = "notice") -> PromptNoticesResult:
        """Run a turn for what the inbox holds: pending notices, or one unanswered at the leaf.

        The turn a host starts for an idle harness. It claims the turn as
        :meth:`prompt` does (refused, not raised, when held, disposed or busy),
        places what is pending before the run so the model's context is read
        from the session with it already there, emits ``before_agent_start``
        with ``source="notice"``, and settles the run through the same retry,
        overflow and compaction tail. Nothing here is an input the user typed,
        so an Esc withdraws nothing (ADR-0286) and the notices stay placed.
        Raises as :meth:`post_notice` does when the inbox is off.
        """

        self._require_notices()
        if self._turn_gate is not None:
            return PromptNoticesResult(started=False, reason="held")
        if self._disposed:
            return PromptNoticesResult(started=False, reason="disposed")
        if self._phase != "idle":
            return PromptNoticesResult(started=False, reason="busy")
        # The claim, synchronously, as :meth:`prompt` takes it (#334).
        self._phase = "turn"
        self._idle_event.clear()
        claim = self._claim = object()
        placed_before = self._inbox.placed_count  # #857: every placement from here is this turn's
        self._turn_refusal = None
        observation = self._input_observation
        observation and observation.start("notice")
        self._abort_requested = self._withdraw_requested = False
        # ADR-0306 (#123 fix round 1, F5) — as in :meth:`prompt`: a consumed
        # final belongs to the run that read it. Left up, this turn's call had
        # no tools and ended the run whatever it asked for.
        self._final_consumed = False
        self._overflow_recovery_attempted = False
        try:
            await self._drain_pending_session_writes()
            if self._prompt_check is not None and self._prompt_check(self._state.model) is not None:
                return PromptNoticesResult(started=False, reason="refused")
            placed = await self._place_notices()
            if not placed and not await self.unanswered_notice_at_leaf():
                observation and observation.set_outcome("noWork")
                return PromptNoticesResult(started=False, reason="nothing")
            # Live state follows the session (``_run`` reads the context from it).
            self._state.messages.extend(placed)
            self._notices_drained_for_run = bool(placed)
            prompt_before_hook = self._state.system_prompt
            injected = await self._emit_before_agent_start("", source=source)
            prompts: list[AgentMessage] = (
                list(injected.messages) if injected and injected.messages else []
            )
            system_prompt = (
                _rechain_system_prompt(
                    injected.system_prompt, prompt_before_hook, self._state.system_prompt
                )
                if injected and injected.system_prompt is not None
                else self._state.system_prompt
            )
            observation and observation.initial_prefix(len(prompts))
            result = await self._run(prompts, system_prompt=system_prompt)
            await self._settle_runs(result, system_prompt, claim)
            observation and observation.complete(self._abort_requested)
            return PromptNoticesResult(
                started=True,
                placed=len(placed),
                placed_in_turn=self._inbox.placed_count - placed_before,
            )
        except asyncio.CancelledError:
            observation and observation.set_outcome("aborted")
            raise
        finally:
            await self._release_prompt()

    async def _place_notices(self) -> list[AgentMessage]:
        """Claim pending notices within the drain budget and place each; the messages the model is to see.

        Nothing is claimed for a refused turn or once an abort is asked, and
        nothing while an input the user typed is still unanswered: such an input
        can still be withdrawn by an Esc (ADR-0286), and a notice placed after
        it would then be appended again under a fresh id by the withdrawal's
        replay — two deliveries of one notice (Codex #8). The notice waits for
        the boundary after the answer, and once placed it becomes the point a
        later withdrawal returns to, so no withdrawal ever replays one.

        A notice whose entry was already in the file (adopted: an earlier
        attempt's line landed and then raised) is marked placed, and its message
        is still given to the model unless the context this run was built from
        already holds that entry (Codex #2). An id held by a different payload is
        held out of every drain (an availability residual, never a second copy).
        A write that fails is released to the front of the queue for the next
        boundary; a cancel releases what this call had not placed and propagates.
        """

        if self._notices_drained_for_run:
            self._notices_drained_for_run = False
            return []
        if not self._inbox.pending or self._turn_refusal is not None or self._abort_requested:
            return []
        unanswered = self._unanswered
        if unanswered is not None and unanswered.committed:
            return []
        claimed = self._inbox.claim(NOTICE_DRAIN_BUDGET)
        messages: list[AgentMessage] = []
        done = 0
        try:
            for posted in claimed:
                message = await self._place_one(posted)
                done += 1
                if message is not None:
                    messages.append(message)
        except BaseException:
            self._inbox.release(claimed[done:])
            raise
        return messages

    async def _place_one(self, posted: Any) -> AgentMessage | None:
        from aelix_agent_core.session.entries import CustomMessageEntry
        from aelix_agent_core.session.storage import PlacementConflict, SessionError

        notice: Notice = posted.notice
        body = notice.body
        if notice.finalize is not None and notice.finalize_max > 0:
            try:
                extra = await notice.finalize()
            except Exception:  # noqa: BLE001 — a hint that cannot be made adds nothing
                _log.warning("a notice's finalize raised; placed without its line", exc_info=True)
                extra = None
            # Cut to what the drain charged for it (Codex #10): the line and its
            # newline fit in ``finalize_max`` bytes, at a character boundary.
            extra = cut_utf8(extra, notice.finalize_max - 1) if extra else None
            if extra:
                body = f"{body}\n{extra}"
        entry_id = notice_entry_id(notice.notice_id)
        message = UserMessage(content=[TextContent(text=body)], timestamp=time.time() * 1000)
        if self._session is None:
            self._inbox.mark_placed(posted, entry_id)
            self._notice_messages[id(message)] = message
            return message
        details = {**notice.details, NOTICE_ID_KEY: notice.notice_id}

        def same(existing: Any) -> bool:
            return isinstance(existing, CustomMessageEntry) and (
                isinstance(existing.details, dict)
                and existing.details.get(NOTICE_ID_KEY) == notice.notice_id
            )

        placement = None
        for attempt in (1, 2):
            try:
                placement = await self._session.place_custom_message(
                    entry_id, notice.custom_type, body, True, details, same=same
                )
                break
            except PlacementConflict:
                self._inbox.hold(posted, "placement_conflict")
                return None
            except SessionError as exc:
                # #721 — an unknown outcome is settled by the next placement of
                # the same id, under the store's lock: adopted if it landed.
                if exc.code == "outcome_unknown" and attempt == 1:
                    continue
                _log.warning("placing notice %s failed: %s", notice.notice_id, exc)
                self._inbox.release([posted])
                return None
            except Exception:  # noqa: BLE001 — a write that failed waits for the next boundary
                _log.warning("placing notice %s failed", notice.notice_id, exc_info=True)
                self._inbox.release([posted])
                return None
        if placement is None:  # pragma: no cover — the loop above returns or breaks
            self._inbox.release([posted])
            return None
        self._inbox.mark_placed(posted, entry_id)
        at_leaf = not placement.adopted or await self._session.get_leaf_id() == entry_id
        unanswered = self._unanswered
        if unanswered is not None and at_leaf:
            # Nothing typed is unanswered here (:meth:`_place_notices`): a later
            # withdrawal returns to this notice and never replays it.
            unanswered.safe_leaf = entry_id
        if placement.adopted:
            if self._turn_state is None or notice.notice_id in self._context_notice_ids:
                # Before a run (:meth:`prompt_notices`), the context about to be
                # read from the session holds it; inside one, this run's did.
                return None
            # Inside a run whose context was read before the line landed: shown now.
            stored = getattr(placement.entry, "content", None)
            text = stored if isinstance(stored, str) else body
            message = UserMessage(content=[TextContent(text=text)], timestamp=time.time() * 1000)
        self._context_notice_ids.add(notice.notice_id)
        self._notice_messages[id(message)] = message
        return message

    async def _close_recovered_retry(self, message: AgentMessage) -> None:
        """#197 / ADR-0260 — success closes at the recovered assistant response.

        Pi closes here too (agent-session.ts @ ce950d78). Waiting for `_run()`
        to return leaves the retry widget up during successful tool work and
        spends this call's budget on a later, unrelated provider failure.
        """

        failure = self._setup_failure
        if (
            not isinstance(message, AssistantMessage)
            or message.stop_reason in ("error", "aborted")
            # #379's recorded setup failure remains authoritative even if a
            # hook rebuilt its type or made it look like a successful response.
            or (failure is not None and message is failure.message)
            or self._retry_attempt <= 0
        ):
            return
        from aelix_agent_core.types import AutoRetryEndEvent

        attempt = self._retry_attempt
        self._retry_attempt = 0
        await self._emit_to_subscribers(AutoRetryEndEvent(success=True, attempt=attempt))

    def take_queued_messages(
        self,
    ) -> tuple[list[AgentMessage], list[AgentMessage], list[AgentMessage]]:
        """Aelix-additive (#681): the steer, follow-up and next-turn queues, taken out.

        What :meth:`AgentSessionRuntime.reload` carries from the harness it tore
        down to the one it built (:meth:`adopt_queued_messages`): pi's
        ``reload`` keeps its ``AgentSession`` and with it every queue. No event:
        the lines are not leaving the session, only the harness.
        """

        steer, self._steering_queue._messages = self._steering_queue._messages, []
        follow_up, self._follow_up_queue._messages = self._follow_up_queue._messages, []
        next_turn, self._next_turn_queue = self._next_turn_queue, []
        return steer, follow_up, next_turn

    def adopt_queued_messages(
        self,
        steer: list[AgentMessage],
        follow_up: list[AgentMessage],
        next_turn: list[AgentMessage],
    ) -> None:
        """Aelix-additive (#681): queue what :meth:`take_queued_messages` took, ahead of anything here."""

        self._steering_queue._messages = [*steer, *self._steering_queue._messages]
        if steer:
            self._wake_steering_waiters()
        self._follow_up_queue._messages = [*follow_up, *self._follow_up_queue._messages]
        self._next_turn_queue = [*next_turn, *self._next_turn_queue]

    async def give_back_queued(self) -> None:
        """Aelix-additive (#681): the queued steer and follow-up lines come back, as an Esc gives them.

        A session swap (``/new``, ``/resume``, ``/fork``, ``/clone``, ``/import``)
        replaces this harness, and the lines queued on it would never reach a
        model — though ``steer`` and ``follow_up`` answered success, and a
        torn-down idle harness is not aborted, so nothing said so. They leave the
        queues and come back on ``input_withdrawn`` with ``prompt_withdrawn``
        false (ADR-0286): the TUI puts them in the input box, RPC sends the
        event. Nothing happens when nothing is queued.

        The user messages on the next-turn queue come first, in the order the
        next prompt would have sent them: a prompt a cancelled turn put back
        there before it committed (#320), a ``next_turn`` text, a text an
        extension queued there (as its steer and follow-up lines come back). An
        extension's custom message (role ``custom``) is no line anyone could
        type and is left to the teardown, as pi's new ``AgentSession`` starts
        without the old one's ``_pendingNextTurnMessages``.
        """

        users = [m for m in self._next_turn_queue if isinstance(m, UserMessage)]
        queued = [*users, *self._steering_queue._messages, *self._follow_up_queue._messages]
        if not queued:
            return
        self._next_turn_queue = [m for m in self._next_turn_queue if not isinstance(m, UserMessage)]
        self._steering_queue._messages, self._follow_up_queue._messages = [], []
        self._input_observation and self._input_observation.remove(queued)
        self._withdrawn_queued.extend(queued)
        await self._emit_input_withdrawn([], prompt_withdrawn=False)
        with contextlib.suppress(AgentHarnessError):
            await self._emit_queue_update()

    @property
    def withdraw_pending(self) -> bool:
        """Aelix-additive (#684): a turn is still ending that an Esc asked to give its input back.

        ``abort(withdraw_unanswered=True)`` (or ``abort_retry``'s) has been made
        and the turn it cancels has not unwound yet. A session swap waits for it
        (:meth:`wait_for_idle`) before it reads or tears down this session: its
        ``dispose`` would abort again with the default, and the last abort wins
        (ADR-0286 §2), so the input stayed and no ``input_withdrawn`` went out.
        """

        return self._phase != "idle" and self._withdraw_requested

    @property
    def abort_pending(self) -> bool:
        """Aelix-additive (#775): an abort of the running turn has been asked for.

        :meth:`abort` sets ``_abort_requested`` and then cancels the turn task,
        which sets ``_turn_cancelled``; an extension's ``ctx.abort()`` sets the
        first with no cancel. Read-only: a host that is about to move work out
        of the turn (the TUI's Ctrl+B, ADR-0298) refuses while either holds.
        """

        return self._abort_requested or self._turn_cancelled

    #: #849 — gates whose holds ended while another gate was up (:meth:`release_turns`),
    #: until no gate is up (:meth:`_unretired`).
    _retired_gates: dict[int, tuple[str, str | None]] | None = None

    def release_turns(self, gate: str, restore: str | None) -> None:
        """#849 (ADR-0307 D3) — a save/restore hold ends: ``gate``, which it put up, gives way to ``restore``.

        ``restore`` is the gate the hold saved when it began (``LateRouteHold.apply``).
        While ``gate`` is still up it is lifted for ``restore`` (:meth:`hold_turns`),
        as a plain restore did. When another gate went up after it and is still up —
        a swap's seal, another hold — that gate stays, and ``gate`` is retired: from
        now on a restore of it, by whatever replaced it (a seal's
        ``_unseal_when_settled``, a hold that saved it), puts back ``restore``
        instead (:func:`_unspent`). On ``0436193c`` the restore went up whatever was
        up: a live seal came down while its settle could still re-abort the next
        prompt (Codex review C5 of #849, also on the base), and another hold's gate
        came down while that hold ran; in round 1 a hold that had saved a seal
        over this one then put this expired gate back after both ended, and every
        prompt was refused (Codex C4).
        """

        if self._turn_gate is gate:
            self.hold_turns(restore)
            return
        retired = self._retired_gates
        if retired is None:
            retired = self._retired_gates = {}
        retired[id(gate)] = (gate, restore)

    def _unretired(self, gate: str | None) -> str | None:
        """#849 — the gate :meth:`hold_turns` puts up for ``gate`` (:func:`_unspent`), and the retired gates' end.

        When the answer is no gate, the retired gates are forgotten (verify round 2
        N3: the map only grew, one entry for each hold that ended under another
        gate). No hold or seal can put one back from then
        on: a hold restores the gate it saved only while its own gate is up
        (:meth:`release_turns`), a seal only while it is the gate
        (``_unseal_when_settled``), and with no gate up neither is; one that began
        earlier and ends later finds its gate gone and restores nothing. A caller
        that restores a gate it saved with a plain :meth:`hold_turns` of its own
        (none in this repository) gets that gate as written after such a moment.
        """

        gate = _unspent(gate, self._retired_gates)
        if gate is None:
            self._retired_gates = None
        return gate

    @contextlib.contextmanager
    def watch_steering(self) -> Iterator[asyncio.Future[None]]:
        """Subscribe to the next steer on this harness before checking its queue."""

        wake = asyncio.get_running_loop().create_future()
        self._steering_waiters.add(wake)
        try:
            yield wake
        finally:
            self._steering_waiters.discard(wake)
            wake.cancel()

    def has_pending_steering(self) -> bool:
        """Whether this harness can deliver a queued steer to the active turn."""

        return (
            bool(self._steering_queue._messages)
            and not self.abort_pending
            and not self._disposed
            and not isinstance(self._turn_gate, TurnSeal)
        )

    def _wake_steering_waiters(self) -> None:
        for wake in self._steering_waiters:
            if not wake.done():
                wake.set_result(None)

    def _enqueue_steer(self, message: AgentMessage) -> None:
        self._steering_queue.enqueue(message)
        self._wake_steering_waiters()



# === AgentEvent → HookEvent mapping ===


# Snapshot the implementation identities before an embedder can replace a dispatch point.
_BASE_INPUT_METHODS = {
    "prompt": AgentHarness.prompt,
    "steer": AgentHarness.steer,
    "follow_up": AgentHarness.follow_up,
}
_BASE_INPUT_PERSIST = AgentHarness._persist_observed_message


def _to_hook_event(event: AgentEvent) -> HookEvent:
    """Project a low-level :class:`AgentEvent` onto its observational hook event.

    This is the single, canonical translation point between the loop's
    stream-level :class:`AgentEvent` union and the harness's lifecycle
    :class:`HookEvent` union (ADR-0036). After Sprint 3a, projects 10 loop
    names into the 28-name HookEvent union; the 18 own-events are emitted
    directly by the harness, not via projection.

    ADR-0030: this function uses ``match event.type:`` + ``assert_never`` so
    pyright fails the build if a new :data:`AgentEvent` variant is added
    without a corresponding case here. The return type is :class:`HookEvent`
    (not ``HookEvent | None``) — every :data:`AgentEvent` has a 1:1 hook
    projection.
    """

    match event.type:
        case "agent_start":
            return AgentStartHookEvent()
        case "agent_end":
            return AgentEndHookEvent(messages=list(event.messages))
        case "turn_start":
            return TurnStartHookEvent()
        case "turn_end":
            return TurnEndHookEvent(message=event.message)
        case "message_start":
            return MessageStartHookEvent(message=event.message)
        case "message_update":
            return MessageUpdateHookEvent(message=event.message)
        case "message_end":
            return MessageEndHookEvent(message=event.message)
        case "tool_execution_start":
            return ToolExecutionStartHookEvent(
                tool_call_id=event.tool_call_id,
                tool_name=event.tool_name,
                args=event.args,
            )
        case "tool_execution_update":
            return ToolExecutionUpdateHookEvent(
                tool_call_id=event.tool_call_id,
                partial_result=event.partial_result,
                tool_name=event.tool_name,
                args=event.args,
            )
        case "tool_execution_end":
            return ToolExecutionEndHookEvent(
                tool_call_id=event.tool_call_id,
                tool_name=event.tool_name,
                is_error=event.is_error,
                result=event.result,
            )
        case "auto_retry_start" | "auto_retry_end":
            # Sprint 6h₂₀ (ADR-0128) — UI-only events skipped at the caller
            # (the ``emit`` closure in ``_run``) before this projection runs;
            # explicit cases here only to satisfy the match-exhaustiveness
            # contract. Unreachable at runtime.
            raise RuntimeError(
                f"auto_retry event {event.type!r} reached _to_hook_event "
                "(should have been skipped by the UI-only-events guard)"
            )
        case "compaction_start" | "compaction_end":
            # Issue #4 (FU3) — listener-only UI events emitted via
            # ``_emit_to_subscribers`` (NOT the hook bus), so like auto_retry they
            # never reach this hook projection at runtime; the case exists only to
            # keep the match exhaustive.
            raise RuntimeError(
                f"compaction event {event.type!r} reached _to_hook_event "
                "(should have been skipped by the UI-only-events guard)"
            )
        case "input_withdrawn":
            return InputWithdrawnHookEvent(
                messages=list(event.messages),
                prompt_withdrawn=event.prompt_withdrawn,
            )
        case _ as unreachable:
            assert_never(unreachable)


def _refusing_stream_fn(reason: str) -> StreamFn:
    """#367 verify round 5 — the stream of a turn the turn gate refused.

    Raises before it yields, so the loop builds no request and ``_run``'s
    failure close-out ends the turn with ``reason`` as its error.
    """

    async def refuse(
        model: Model, context: LlmContext, options: SimpleStreamOptions
    ) -> AsyncIterator[AssistantMessageEvent]:
        raise AgentHarnessError("invalid_state", reason)
        yield  # pragma: no cover — makes this an async generator

    return refuse


def _extract_message_text(message: Any) -> str:
    """Sprint 5b §F.2 helper: best-effort text extraction.

    Handles: bare str / UserMessage / AssistantMessage / list of content
    blocks / fallback ``str(...)``. Used by ``send_message`` /
    ``send_user_message`` to populate ``prompt()`` / ``steer()`` / etc.
    """

    if isinstance(message, str):
        return message
    content = getattr(message, "content", None)
    if content is not None:
        return _extract_text_content(content)
    if isinstance(message, list):
        return _extract_text_content(message)
    return str(message)


def _coerce_agent_message(message: Any) -> AgentMessage:
    """Best-effort coercion of arbitrary input to :class:`AgentMessage`."""

    if isinstance(message, str):
        return UserMessage(content=[TextContent(text=message)])
    role = getattr(message, "role", None)
    if role is not None:
        return message  # already an AgentMessage variant
    return UserMessage(content=[TextContent(text=_extract_message_text(message))])


def _extract_text_content(content: Any) -> str:
    """Pi parity (``agent-harness.ts:760-780``): extract text from message content.

    Pi: ``typeof content === "string" ? content : content.filter(c => c.type
    === "text").map(c => c.text).join("")``.
    """

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return ""


__all__ = [
    "AgentHarness",
    "AgentHarnessError",
    "AgentHarnessOptions",
    "AgentHarnessPhase",
    "HarnessListener",
    "NavigateTreeOptions",
    "NavigateTreeResult",
    "PendingCustomMessageWrite",
    "PendingCustomWrite",
    "PendingLabelWrite",
    "PendingLeafWrite",
    "PendingMessageWrite",
    "PendingModelChangeWrite",
    "PendingSessionInfoWrite",
    "PendingSessionWrite",
    "PendingThinkingLevelChangeWrite",
]


# === #408 — the turn auto-retry reads settings.json ``retry`` =================
#
# Kept at the end of the module on purpose: about a hundred gated citations across
# the repo name lines of this file, and helpers inserted above them would move them.
#
# pi reads ``settingsManager.getRetrySettings()`` at every retry
# (``_prepareRetry``, ``agent-session.ts:3792-3830`` @ 3daa20280) and its
# ``autoRetryEnabled`` getter / ``setAutoRetryEnabled`` setter ARE
# ``getRetryEnabled()`` / ``setRetryEnabled()`` (``:3846-3856``). Before #408
# the harness used the module constants and its own toggle whatever the
# settings said (ADR-0128, amendment 2026-10-14).


# pi ``DEFAULT_MAX_AGENT_RETRY_DELAY_MS`` (``packages/ai/src/utils/retry.ts:127``): the
# fallback for ``retry.maxAgentDelayMs``, the longest single backoff wait.
_AUTO_RETRY_MAX_DELAY_MS = 60_000
# pi ``retryDelayMs`` never returns more than ``Number.MAX_SAFE_INTEGER`` (``:131``).
_MAX_SAFE_INTEGER = 2**53 - 1


@dataclass(frozen=True)
class _AutoRetryPolicy:
    """The ``retry.*`` values one retry decision runs on (#408).

    ``enabled`` is ``None`` when the settings do not say (no manager, no
    ``retry.enabled``, or a value that is not a boolean): the harness's own
    toggle (:attr:`AgentState.auto_retry_enabled`) then answers.
    """

    enabled: bool | None
    max_retries: int
    base_delay_ms: float
    max_delay_ms: float

    def delay_ms(self, attempt: int) -> int:
        """pi ``retryDelayMs`` (``packages/ai/src/utils/retry.ts:129-133``).

        ``baseDelayMs * 2^(attempt-1)``, capped at ``maxAgentDelayMs``, rounded
        to whole milliseconds half to even (Python ``round``: a base of 1.5
        waits 2, 3, 6; 2.5 waits 2, 5, 10). pi sends a non-integer product to
        the cap instead (its ``Number.isSafeInteger`` overflow guard); a
        fractional ``baseDelayMs`` is not worth reproducing that for (ADR-0128
        amendment). Never above pi's ``Number.MAX_SAFE_INTEGER`` either.

        #408 review round 2: ``math.ldexp`` instead of ``base * 2 ** n`` - with
        a float base (JSON ``1.0``) the product raised OverflowError inside the
        turn after 1024 retries. A product too large for a float is past any
        cap, so it is the cap.
        """

        import math  # here, not at the top: a new top line would move ~100 citations

        try:
            delay = math.ldexp(self.base_delay_ms, max(0, attempt - 1))
        except OverflowError:
            delay = math.inf
        return round(min(delay, self.max_delay_ms, _MAX_SAFE_INTEGER))


def _retry_number(value: object) -> float | None:
    """A ``retry.*`` number from settings, or ``None`` to use the fallback.

    The settings loader keeps whatever JSON the file holds, so a string, a
    boolean, ``null``, a container or a non-finite number is ignored here (the
    fallback applies) rather than raising inside the turn. A negative number
    counts as ``0``: that is what pi ends up doing with it (no retry for
    ``maxRetries``, no wait for a delay).
    """

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN, ±inf
        return None
    return max(0, value)


def _auto_retry_policy(settings_manager: SettingsManager | None) -> _AutoRetryPolicy:
    """Read settings.json's ``retry`` block for one retry decision (#408).

    Read at the decision, as pi does, so a settings reload (``/reload`` runs
    ``settings_manager.reload()``) applies to the next retry. A value the
    settings do not carry falls back to the module constant as it is NOW - the
    values equal ``get_retry_settings()``'s defaults, and a test that writes
    ``{}`` and monkeypatches a constant keeps governing the retry. A ``retry``
    that is not an object (``"retry": true``) is ignored as a whole.
    """

    retry: object = None
    if settings_manager is not None:
        retry = settings_manager.get_settings().retry
    enabled = getattr(retry, "enabled", None)
    max_retries = _retry_number(getattr(retry, "max_retries", None))
    base_delay = _retry_number(getattr(retry, "base_delay_ms", None))
    max_delay = _retry_number(getattr(retry, "max_agent_delay_ms", None))
    return _AutoRetryPolicy(
        enabled=enabled if isinstance(enabled, bool) else None,
        # pi stops at ``attempt > maxRetries``; for a fractional value that is
        # the same stop as its floor, which keeps ``max_attempts`` an int.
        max_retries=(
            int(max_retries // 1) if max_retries is not None else _AUTO_RETRY_MAX_ATTEMPTS
        ),
        base_delay_ms=(
            base_delay if base_delay is not None else _AUTO_RETRY_BASE_DELAY_MS
        ),
        max_delay_ms=max_delay if max_delay is not None else _AUTO_RETRY_MAX_DELAY_MS,
    )


def _retry_enabled(policy: _AutoRetryPolicy, state: AgentState) -> bool:
    """settings.json ``retry.enabled`` when it says, else the harness's toggle."""

    if policy.enabled is not None:
        return policy.enabled
    return state.auto_retry_enabled


def _set_retry_enabled(
    state: AgentState, settings_manager: SettingsManager | None, enabled: bool
) -> None:
    """:meth:`AgentHarness.set_auto_retry_enabled` (rpc ``set_auto_retry``).

    pi's setter is ``settingsManager.setRetryEnabled(enabled)``, which writes
    ``retry.enabled`` into the GLOBAL settings.json - the toggle outlasts the
    session. Same here when a manager is attached; the harness's own toggle is
    set either way, for a harness without one. As in pi, a project
    settings.json that sets ``retry.enabled`` itself still wins in the merged
    view (:attr:`AgentHarness.auto_retry_enabled` reports what applies).

    #408 review round 2: the settings write goes FIRST. When it raises, rpc
    ``set_auto_retry`` answers ``success: false`` and the toggle has not moved -
    a reply of "failed" with the retry already switched is the one outcome
    that must not happen.
    """

    if settings_manager is not None:
        settings_manager.set_retry_enabled(enabled)
    state.auto_retry_enabled = enabled


async def _retry_backoff_aborted(
    harness: AgentHarness, event: asyncio.Event, delay_ms: float
) -> bool:
    """Wait ``delay_ms`` for the retry's abort event; True when the retry is cancelled.

    #408 review round 2. ``asyncio.wait_for(event.wait(), timeout=0)`` cancels
    the waiter before it runs and raises TimeoutError even when the event is
    already set, so with a 0 ms wait (``baseDelayMs`` or ``maxAgentDelayMs`` 0,
    or a negative one) an ``abort()`` / ``abort_retry()`` made while
    ``auto_retry_start`` was emitted was lost and the turn was sent again. The
    event is read here, not inferred from how the wait ended; a 0 ms wait
    still yields once, so an abort already scheduled lands as it would in a
    1 ms wait. Then, as pi re-checks ``_agentRunAbortRequested`` after
    ``_prepareRetry`` (``agent-session.ts:1954-1957`` @ 3daa20280), an abort of
    the turn that did not reach the event cancels the retry too: an extension's
    ``ctx.abort()`` made while ``auto_retry_start`` was emitted, before the event
    existed. One made during the wait sets the event (``_mark_abort``, review
    round 3) and so ends the wait at once. Review round 4: the flag is read
    before the wait as well, so that emit-window ``ctx.abort()`` also ends it
    at once instead of after the whole configured delay (pi, whose emit is
    sync, sleeps the full delay there before its ``:1954`` check).
    """

    if event.is_set() or harness._abort_requested:
        return True
    if delay_ms > 0:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=delay_ms / 1000.0)
    else:
        await asyncio.sleep(0)
    return event.is_set() or harness._abort_requested


def _mark_abort_and_wake_backoff(harness: AgentHarness) -> None:
    """:meth:`AgentHarness._mark_abort` - an extension's ``ctx.abort()``.

    #408 review round 3. It set only ``_abort_requested``, which
    :func:`_retry_backoff_aborted` reads after the wait, so a ``ctx.abort()``
    made during a backoff cancelled the retry only once the whole configured
    wait (up to 2^53-1 ms) had run. In pi ``ctx.abort()`` is ``this.abort()``
    (``agent-session.ts:3472-3478`` @ 3daa20280), whose ``abortRetry()`` wakes
    the sleep (``:2464-2473``, ``:3837-3839``): here it sets the retry's abort
    event while a backoff is in progress.
    """

    harness._abort_requested = True
    if harness._retry_abort_event is not None:
        harness._retry_abort_event.set()


# === #409 — compaction and branch summaries retry as the turn does ============
#
# pi gives every compaction and branch-summary request the session's
# ``settings.retry`` and ``isRetryableAssistantError`` (``_runDefaultCompaction``
# and ``_summarizationRetryCallbacks``, ``agent-session.ts:2749-2772``,
# ``:3745-3774``; ``retryAssistantCall`` and ``isRetryableAssistantError``,
# ``packages/ai/src/utils/retry.ts:204-254``, ``:265-270`` @ fdce48eb4). Before #409 aelix sent each once, so a provider's ``502`` or a
# transient OAuth refresh failure (#379) failed ``/compact``, the threshold and
# overflow compactions and a ``/tree`` summary at once, while the turn itself
# retried the same failure (ADR-0128, amendment 2026-10-21).

if TYPE_CHECKING:
    from aelix_agent_core.session.compaction import SummaryAttempt


class _SummaryRetry:
    """The turn's retry, for the summarization requests of one compaction or
    one branch summary (#409).

    The same decision as the turn's, read at each failure: the classification
    (:meth:`AgentHarness._is_retryable_error` on the provider's failed message,
    the one the turn's loop classifies - an aborted stream, a context overflow
    and a TLS verification failure (#551) are not retried here; an auth callback raise only when it
    carries a ``retry_reason``, as #379 retries the turn; the auth snapshot's
    closing check never), and settings.json ``retry`` with the module
    constants as fallback (``_auto_retry_policy``, ``_retry_enabled``: #408).
    What subscribers see is what the turn's retry emits:
    ``auto_retry_start`` before each wait, one ``auto_retry_end`` when a
    sequence ends (``success`` true when a later request produced the
    summary; ``Retry cancelled`` for a wait that was aborted). pi sends its
    own ``summarization_retry_*`` events instead, which its TUI draws with the
    turn's retry indicator; aelix's TUI, ``--mode json`` and rpc already show
    the turn's events, so a summary's retry looks the same everywhere
    (ADR-0128, amendment 2026-10-21).

    Each request has its own budget, as pi's ``retryAssistantCall`` gives each
    call its own (a split turn's two summaries run concurrently). One abort
    event serves them all: it is :attr:`AgentHarness._retry_abort_event` from
    construction to :meth:`close` (:func:`_with_summary_retry`), so ``abort()``,
    ``abort_retry()`` and an extension's ``ctx.abort()`` made while a summary
    request is in flight or waiting set it - a wait in progress ends at once,
    and no request is sent again after it. Nothing else runs a retry wait
    while a compaction or a branch summary holds the harness. An abort made
    earlier counts too: ``_abort_requested`` is this compaction's or branch
    summary's, or under a prompt's claim that prompt's (#347: a public ``compact()``
    and ``navigate_tree()`` clear it on entry, and each reads it before the request;
    an abort landing after that read still reaches this). Once a request fails and
    is not retried, its own failure propagates unchanged, exactly as before #409,
    unless an abort stopped it (:func:`_stopped_by_abort`, which also cuts a
    request in flight, #347).
    """

    def __init__(self, harness: AgentHarness) -> None:
        self._harness = harness
        self.abort = asyncio.Event()
        if harness._abort_requested:
            self.abort.set()
        harness._retry_abort_event = self.abort

    def close(self) -> None:
        if self._harness._retry_abort_event is self.abort:
            self._harness._retry_abort_event = None

    async def _end(self, retries: int, success: bool, final_error: str | None) -> None:
        """``auto_retry_end`` for a sequence that started (none when ``retries`` is 0)."""

        if retries > 0:
            from aelix_agent_core.types import AutoRetryEndEvent

            await self._harness._emit_to_subscribers(
                AutoRetryEndEvent(success=success, attempt=retries, final_error=final_error)
            )

    def _stopped_text(self, stop: BaseException) -> str:
        """What ``auto_retry_end`` says for a sequence a raise ended: an abort's cancel
        (#347) reads as an aborted wait does, and anything else as its own words."""

        return "Retry cancelled" if self.abort.is_set() else str(stop) or type(stop).__name__

    async def __call__(self, request: Callable[[SummaryAttempt], Awaitable[str]]) -> str:
        from aelix_agent_core.session.compaction import SummaryAttempt
        from aelix_agent_core.types import AutoRetryStartEvent

        harness = self._harness
        retries = 0
        while True:
            attempt = SummaryAttempt()
            try:
                summary = await request(attempt)
            except Exception as exc:
                # The provider message's own text when there is one, as the turn's
                # events carry it; else the raise's (an auth callback's).
                message_text = getattr(attempt.provider_message, "error_message", None)
                text = str(message_text or exc) or type(exc).__name__
                policy = _auto_retry_policy(harness._settings_manager)
                if (
                    self.abort.is_set()
                    or not _summary_failure_retryable(harness, attempt)
                    or not _retry_enabled(policy, harness._state)
                    or retries >= policy.max_retries
                ):
                    await self._end(retries, False, text)
                    raise
                retries += 1
                delay_ms = policy.delay_ms(retries)
                try:
                    await harness._emit_to_subscribers(
                        AutoRetryStartEvent(
                            attempt=retries,
                            max_attempts=policy.max_retries,
                            delay_ms=delay_ms,
                            error_message=text,
                        )
                    )
                    aborted = await _summary_backoff_aborted(self.abort, delay_ms)
                except BaseException as stop:
                    await self._end(retries, False, self._stopped_text(stop))
                    raise
                if aborted:
                    await self._end(retries, False, "Retry cancelled")
                    raise
                continue
            except BaseException as stop:
                # A cancel (a sibling summary failed, the caller was cancelled, or an
                # abort, #347): close the sequence so the TUI's countdown and interrupt
                # handler are restored, as #379 review round 2 closes the turn's.
                await self._end(retries, False, self._stopped_text(stop))
                raise
            await self._end(retries, True, None)
            return summary


async def _with_summary_retry(
    harness: AgentHarness,
    summarize: Callable[..., Awaitable[Any]],
    *args: Any,
    **kwargs: Any,
) -> Any:
    """``summarize(model, get_api_key_and_headers, *args, retry=..., thinking_level=..., **kwargs)``.

    :func:`session.compaction.compact` or
    :func:`session.branch_summarization.generate_branch_summary`, called by
    :meth:`AgentHarness.compact` / :meth:`AgentHarness.navigate_tree` with the
    model and auth callback as before, plus a :class:`_SummaryRetry` whose abort
    event is registered for the call and released after it (#409), and the
    session's thinking level (#506), as pi's ``_getSummarizationRequestAuth``
    hands ``this.thinkingLevel`` to every summary (``agent-session.ts:573-608``
    @ fdce48eb4). Before #506 none was passed, so each summary asked with
    reasoning off while the turns ran at the session's level.
    """

    retry = _SummaryRetry(harness)
    try:
        return await summarize(
            harness._state.model,
            harness._options.get_api_key_and_headers,
            *args,
            retry=retry,
            thinking_level=harness._state.thinking_level,
            **kwargs,
        )
    finally:
        retry.close()


def _summary_failure_retryable(harness: AgentHarness, attempt: SummaryAttempt) -> bool:
    """Whether the failure ``attempt`` recorded is one the turn would retry (#409)."""

    if attempt.validate_failed:
        return False  # #365: a closing auth check that fails is fatal, never retried
    if attempt.auth_failed:
        return attempt.auth_retry_reason is not None  # #379: the callback's answer
    if attempt.provider_message is None:
        return False  # an empty summary, or a raise that is not the provider's answer
    # The message the turn's loop classifies for the same answer (an error event's
    # ``error``, or the done message), through the turn's own classifier: its
    # ``stop_reason`` must be ``"error"`` (an aborted stream is never retried, as
    # the turn and pi's ``retryAssistantCall`` never retry one) and its
    # ``error_message`` is what the pattern reads (#409 review round 2).
    return harness._is_retryable_error(attempt.provider_message)


async def _summary_backoff_aborted(event: asyncio.Event, delay_ms: float) -> bool:
    """Wait ``delay_ms`` for the summary retry's abort event; True when aborted.

    :func:`_retry_backoff_aborted` without its read of ``_abort_requested``: every
    abort made during a compaction or a branch summary sets this event, and
    :class:`_SummaryRetry` sets it for one made earlier. A 0 ms wait still yields
    once (#408 review round 2).
    """

    if event.is_set():
        return True
    if delay_ms > 0:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(event.wait(), timeout=delay_ms / 1000.0)
    else:
        await asyncio.sleep(0)
    return event.is_set()


# === #469 — compaction reads settings.json's ``compaction`` block =============
#
# pi reads ``settingsManager.getCompactionSettings(model)`` at every threshold check,
# overflow recovery and compaction (``agent-session.ts`` ``_checkCompaction``,
# ``_runAutoCompaction``, ``compact`` @ fdce48eb4). aelix read none of it: the reserve,
# the kept tail and ``enabled`` were module constants and an in-memory toggle. Same
# shape as #408's retry - read at the decision, the module constant AS IT IS NOW when
# the settings do not carry a usable value. Here at the end of the module so that no
# locked citation of this file moves.

if TYPE_CHECKING:
    from aelix_ai.settings.types import CompactionSettings


@dataclass(frozen=True)
class _CompactionPolicy:
    """settings.json ``compaction`` for one check or one compaction (#469)."""

    enabled: bool | None  # ``None``: the settings do not say; the harness's toggle answers
    reserve_tokens: int
    keep_recent_tokens: int


def _compaction_tokens(value: object) -> int | None:
    """A ``compaction.*`` token count from settings, or ``None`` to use the fallback.

    pi takes a non-negative safe integer and throws on anything else
    (``getCompactionTokenSetting``, ``settings-manager.ts:833-859`` @ fdce48eb4). aelix
    ignores such a value instead: the settings loader keeps whatever JSON the file holds,
    and a raise here would fail the turn that just succeeded (#408's rule for
    ``retry.*``). ``20000.0`` counts as ``20000``, the number JavaScript reads.
    """

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not value.is_integer():  # 1.5, NaN, ±inf
        return None
    if not 0 <= value <= _MAX_SAFE_INTEGER:
        return None
    return int(value)


def _compaction_policy(settings_manager: SettingsManager | None) -> _CompactionPolicy:
    """Read settings.json's ``compaction`` block for one decision (#469).

    Read when it is needed, as pi does, so a ``/reload`` (or any change the manager
    holds) applies to the next check. A ``compaction`` that is not an object
    (``"compaction": false``) is ignored as a whole, a non-boolean ``enabled`` too; a
    token count the settings do not carry falls back to ``_AUTO_COMPACT_RESERVE_TOKENS``
    or ``session.compaction.KEEP_RECENT_TOKENS``, read now.
    """

    from aelix_agent_core.session import compaction  # lazy: it imports this module

    block: object = None
    if settings_manager is not None:
        block = settings_manager.get_settings().compaction
    enabled = getattr(block, "enabled", None)
    reserve = _compaction_tokens(getattr(block, "reserve_tokens", None))
    keep = _compaction_tokens(getattr(block, "keep_recent_tokens", None))
    return _CompactionPolicy(
        enabled=enabled if isinstance(enabled, bool) else None,
        reserve_tokens=reserve if reserve is not None else _AUTO_COMPACT_RESERVE_TOKENS,
        keep_recent_tokens=keep if keep is not None else compaction.KEEP_RECENT_TOKENS,
    )


def _compaction_enabled(policy: _CompactionPolicy, state: AgentState) -> bool:
    """settings.json ``compaction.enabled`` when it says, else the harness's toggle."""

    if policy.enabled is not None:
        return policy.enabled
    return state.auto_compaction_enabled


def _compaction_settings(harness: AgentHarness) -> CompactionSettings:
    """The resolved settings one compaction runs with (#469).

    pi hands ``prepareCompaction`` its ``getCompactionSettings(model)`` and the result
    carries them as ``preparation.settings``, which a ``session_before_compact`` handler
    reads; here the same three values, resolved as :func:`_compaction_policy` does.
    """

    from aelix_ai.settings.types import CompactionSettings

    policy = _compaction_policy(harness._settings_manager)
    return CompactionSettings(
        enabled=_compaction_enabled(policy, harness._state),
        reserve_tokens=policy.reserve_tokens,
        keep_recent_tokens=policy.keep_recent_tokens,
    )


def _set_compaction_enabled(
    state: AgentState, settings_manager: SettingsManager | None, enabled: bool
) -> None:
    """:meth:`AgentHarness.set_auto_compaction_enabled` (rpc ``set_auto_compaction``).

    pi's setter is ``settingsManager.setCompactionEnabled(enabled)``
    (``agent-session.ts`` ``setAutoCompactionEnabled`` @ fdce48eb4), which writes
    ``compaction.enabled`` into the GLOBAL settings.json, so the toggle outlasts the
    session. Same here when a manager is attached; the harness's own toggle is set
    either way. The settings write goes first, as #408's does: when it raises, rpc
    answers ``success: false`` and the toggle has not moved. A project settings.json
    that sets ``compaction.enabled`` itself still wins in the merged view, as in pi.
    """

    if settings_manager is not None:
        settings_manager.set_compaction_enabled(enabled)
    state.auto_compaction_enabled = enabled


# === #546 — an automatic compaction that fails is told, never raised ===========
#
# pi's ``_runAutoCompaction`` (``agent-session.ts:3127-3274`` @ fdce48eb4) catches every
# failure of a threshold or overflow compaction, emits ``compaction_end`` with
# ``errorMessage: "Auto-compaction failed: <message>"`` (``Context overflow recovery
# failed: …`` for an overflow; none, with ``aborted: true``, when it was aborted or an
# extension cancelled it) and returns ``false``: the turn keeps its result. Aelix raised
# the failure out of ``prompt()`` after a turn that had succeeded, so ``-p`` printed the
# error instead of the answer and exited 1. Here at the end of the module so that no
# locked citation of the file moves.


class _CompactionCancelled(AgentHarnessError):
    """A ``session_before_compact`` handler cancelled the compaction (#546), or an abort did (#347).

    Raised where ``AgentHarnessError("compaction", …)`` was, and still one, so a caller
    that catches the base class or reads ``code`` sees what it saw before. Only
    :func:`_compaction_end_failure` tells it apart, as pi's ``cancelledByExtension``.
    """


def _stop_compaction_if_aborted(harness: AgentHarness) -> None:
    """#347 — an abort made since this compaction began writes nothing and asks for nothing.

    ``_abort_requested`` is this compaction's: a public ``compact()`` or ``navigate_tree()``
    clears it on entry, and a nested one runs under the prompt that does. Pi's check before
    its write is ``agent-session.ts:2969-2971`` @ 469d8651b.
    """

    if harness._abort_requested:
        raise _CompactionCancelled("compaction", "Compaction cancelled")


async def _stopped_by_abort(harness: AgentHarness, work: Awaitable[Any]) -> Any:
    """``await work`` in a task :meth:`AgentHarness.abort` cancels, read as a cancelled compaction (#347).

    pi hands its summary request an abort signal (``agent-session.ts:2959`` @ 469d8651b).
    Here the request takes the cancel a turn's request takes, so its connection drops on the way out
    (``tests/harness/test_abort_stops_a_compaction_347.py``), and the caller, not being the
    task cancelled, lives on to end the compaction: ``compaction_end``, the phase, on an
    overflow the prompt's tail. A cancel of the caller is the caller's: asyncio hands it on
    to this task, and the count on the caller's own task, read against what it was, tells
    the two apart (ADR-0290 §1), so it goes on up as the cancel it is. So does one that
    lands after the task ended, whose raise the count alone can explain.

    Any other raise after an abort is that abort's too. The way out is not always the cancel:
    a retry wait the abort also woke raises the failed request's error, which on 3.11 alone
    (``wait_for`` returns a wait that ended and eats the cancel), and an adapter may turn the
    cancel into something else. The caller reads one thing on every version.
    """

    current = asyncio.current_task()
    cancels = current.cancelling() if current is not None else 0
    task = asyncio.ensure_future(work)
    harness._summary_task = task
    try:
        return await task
    except asyncio.CancelledError:
        if current is None or current.cancelling() <= cancels:
            raise _CompactionCancelled("compaction", "Compaction cancelled") from None
        raise
    except Exception:
        _stop_compaction_if_aborted(harness)
        raise
    finally:
        harness._summary_task = None


def _compaction_end_failure(
    harness: AgentHarness, reason: str, exc: Exception, written: bool
) -> tuple[bool, str | None]:
    """``(aborted, error_message)`` for the ``compaction_end`` of a compaction that raised.

    "Nothing to compact" is a no-op on every path and keeps its own words. One an abort
    stopped before its entry was written reads as pi's, ``aborted`` with no message, whatever
    its reason (:func:`_stop_compaction_if_aborted` says whose the flag is); once ``written``,
    an abort says nothing about what raised and the failure reports as itself. Else a
    manual compaction's end is as before #546, ``(False, str(exc))``: its caller raises the
    error itself (``/compact``, rpc ``compact``). An automatic compaction (``threshold``,
    ``overflow``) reads as pi's: ``aborted`` with no message when an extension cancelled
    it, else pi's prefix and the failure's words.
    """

    if (
        isinstance(exc, AgentHarnessError)
        and exc.code == "invalid_state"
        and "Nothing to compact" in str(exc)
    ):
        return False, str(exc)
    if harness._abort_requested and not written:
        return True, None
    if reason == "manual":
        return False, str(exc)
    if isinstance(exc, _CompactionCancelled):
        return True, None
    prefix = "Context overflow recovery failed" if reason == "overflow" else "Auto-compaction failed"
    return False, f"{prefix}: {str(exc) or type(exc).__name__}"


def _auto_compaction_failed(reason: str, exc: Exception) -> None:
    """Log an automatic compaction that failed, at DEBUG (#546).

    Its ``compaction_end`` is the report. Not WARNING: the tree installs no logging
    handler, so a WARNING reaches ``logging.lastResort`` - stderr - where it would paint
    over a live TUI and land on the stderr that ``--mode json`` keeps clean for a
    delegation parent (ADR-0268 §3). ``-p`` writes the event's line itself.
    """

    _log.debug("%s compaction failed: %r", reason, exc, exc_info=True)


# === #391 — an overflow recovery that does not re-run keeps the failed answer =====
#
# The overflow recovery drops the failed answer from the live context before its
# compaction, so that the re-run does not send it again (pi ``:1862-1867``). When no
# re-run follows - nothing to compact, the compaction failed, was cancelled or aborted,
# or the prompt was cancelled during it - the answer used to stay dropped: the live
# context ended on the user's message while the session file still held the answer, so
# ``-p`` printed nothing and exited 0, ``--mode json`` exited 0 and rpc ``get_messages``
# ended on the prompt. pi does the same (it persists the omission, ``_omitRecoveryAttempt``
# @ fdce48eb4); aelix puts the answer back, so the run is judged on it (ADR-0268) and the
# live context is again what the session file holds (ADR-0176, amendment 2026-10-22).
# Here at the end of the module so that no locked citation of the file moves.


def _drop_failed_answer(state: AgentState) -> AssistantMessage | None:
    """Pop the live context's trailing assistant message and return it (``None``: none)."""

    last = state.messages[-1] if state.messages else None
    if not isinstance(last, AssistantMessage):
        return None
    state.messages.pop()
    return last


def _restore_failed_answer(
    state: AgentState,
    failed: AssistantMessage | None,
    context_window: int,
    *,
    harness: AgentHarness | None = None,
) -> None:
    """Put back the answer :func:`_drop_failed_answer` took, unless the context has it (#391).

    A compaction that rebuilt the context from the session branch and raised after it
    (a ``session_compact`` hook) left the answer there already, the branch's last entry:
    the same object, or an overflow in its place. Anything else ends without it, and it
    goes back at the end - where it was, since nothing is appended to the live context
    while a compaction runs. The overflow test reads the message as its adapter
    described it when ``harness`` kept the adapter's text (#572, :func:`_as_described`).
    """

    from aelix_ai.utils.overflow import is_context_overflow

    if failed is None:
        return
    last = state.messages[-1] if state.messages else None
    if last is failed or (
        isinstance(last, AssistantMessage)
        and is_context_overflow(last if harness is None else _as_described(harness, last), context_window)
    ):
        return
    state.messages.append(failed)


# === #565 — the staleness guards compare in one unit ==========================
#
# pi stamps messages with ``Date.now()`` and reads the compaction boundary with
# ``new Date(entry.timestamp).getTime()``: both milliseconds. aelix stamps a turn's
# messages with ``time.time()``, seconds (``loop.py``), and a rebuilt summary with its
# entry's milliseconds (``session/context.py``), while
# ``get_latest_compaction_boundary_ms`` is milliseconds. The guards compared the raw
# numbers, so after a session's first compaction every answer read as older than the
# boundary and no automatic compaction ran again. Sessions on disk keep their seconds:
# the reading converts, nothing is rewritten. Here at the end of the module so that
# no locked citation of the file moves.

_SECONDS_EPOCH_LIMIT = 1e11
"""Below this a timestamp is seconds, at or above it milliseconds (#565).

The rule ``aelix_ai.providers._token_estimate._as_ms`` already applies (#563): 1e11
seconds is the year 5138 and 1e11 milliseconds is 1973, so the ranges cannot meet.
"""


def _timestamp_ms(timestamp: Any) -> float | None:
    """A message's ``timestamp`` in unix milliseconds, or ``None`` without one (#565)."""

    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return None
    value = float(timestamp)
    return value * 1000.0 if value < _SECONDS_EPOCH_LIMIT else value


def _overflow_case(harness: AgentHarness) -> bool:
    """Is the live context's last answer one the overflow recovery owns? (#391 review round 2)

    pi's ``_checkCompaction`` takes a context overflow on the last answer as its
    case 1 or 2 and returns from there - a compaction without a re-run, a
    compact-and-retry, the refusal of a second one, a failed compaction - so its
    threshold case 3 never runs on that answer (``agent-session.ts:3040-3077`` @
    fdce48eb4). aelix splits the two cases between
    :meth:`AgentHarness._try_overflow_recovery` and
    :meth:`AgentHarness._check_auto_compaction`, which runs after it in the same
    pass of :meth:`AgentHarness.prompt`; this is the overflow recovery's own test,
    so the threshold check passes over what it took. Without it, an overflow whose
    compaction failed - its failed answer put back since #391 - tripped the
    threshold on the error-path estimate (the last good usage plus the long
    prompt) and a second compaction ran at once: a second summary request with its
    own retries, a second ``session_before_compact``, a second failure line.

    The same tests as the overflow recovery's, in its order: a message from
    another model (explicit provenance) or #379's setup failure is not its case.
    Here, at the end of the module, so that no locked citation moves.
    """

    from aelix_ai.utils.overflow import is_context_overflow

    model = harness._state.model
    last = next(
        (m for m in reversed(harness._state.messages) if isinstance(m, AssistantMessage)),
        None,
    )
    if model is None or last is None:
        return False
    msg_provider = getattr(last, "provider", None)
    msg_model = getattr(last, "model", None)
    if (
        msg_provider is not None
        and msg_model is not None
        and (msg_provider != getattr(model, "provider", None) or msg_model != getattr(model, "id", None))
    ):
        return False
    failure = harness._setup_failure
    if failure is not None and last is failure.message:
        return False
    return is_context_overflow(_as_described(harness, last), getattr(model, "context_window", 0) or 0)


def _retry_verdict(error_message: Any) -> RetryVerdict | None:
    """The adapter's verdict on sending this failed answer again (#551, #572).

    :meth:`AgentHarness._is_retryable_error` asks it before the retry pattern,
    and so do the compaction and branch-summary retries (#409), which call that
    method. aelix-additive: pi decides on the text alone. ``describe_provider_error``
    gives a TLS certificate verification failure one of two
    (:func:`aelix_ai.utils.overflow.retry_verdict`):

    * ``"repeats"`` (#551) - the next attempt verifies the same chain against
      the same trust store and fails the same way, while its ``Connection
      error.`` matched the pattern and the TUI showed the remedy once per
      attempt - five times. Not retried.
    * ``"resend"`` (#572) - the session's strict relaxation answers it: the next
      attempt builds a new client, without ``VERIFY_X509_STRICT``, and passes
      (#184). Retried whatever the text matches: the Codex adapter's words for
      it match nothing, so before #572 that prompt ended in the error and the
      next one passed.

    Any other failure has none, and the pattern decides. The verdict is read off
    the text the adapter described (:func:`_as_described`), so a ``message_end``
    hook that rebuilds the message keeps it. Only aelix's retry is decided here:
    the OpenAI and Anthropic SDKs' own connection retries inside the one request
    (``max_retries`` 2) still run, so it makes 3 handshakes, not 1.

    Here, at the end of the module, so that no locked citation of the lines
    above moves.
    """

    from aelix_ai.utils.overflow import retry_verdict

    return retry_verdict(error_message)


@dataclass
class _ProviderErrorRecord:
    """The harness's own copy of the error text an adapter described (#572).

    An adapter's error text carries what its display text cannot: the text the
    classifiers read before #186's quoting (``classifier_text``) and the retry
    verdict (#551, #572), on a :class:`~aelix_ai.utils.overflow.ClassifiedErrorText`.
    A ``message_end`` hook that rebuilds the message - a JSON round trip, a
    message built anew from its fields - leaves a plain ``str``, and before #572
    the harness classified that: an untrusted certificate's ``Connection error.``
    was retried 2, 4 and 8 s apart again, and a ``502`` or an overflow past the
    512-character cut was not seen. #379 met the same problem for an auth
    callback's failure and kept its answer on the harness (:class:`_SetupFailure`);
    this does the same for the provider's answer.

    Set at every assistant ``message_end``, before the hooks run, from the
    message the loop hands over (:func:`_record_provider_error`; ``None`` when
    its error text carries nothing beyond its words), and pointed at the message
    the hooks leave. The retry decision and the overflow recovery classify that
    message as the adapter described it (:func:`_as_described`). A message the
    harness did not see end - a compaction's summary request, a resumed
    session's answer - is read as it is.
    """

    message: Any
    text: ClassifiedErrorText


def _record_provider_error(message: AssistantMessage) -> _ProviderErrorRecord | None:
    """The record of ``message``'s error text, when it carries more than its words (#572).

    A plain ``str`` is not recorded: a hook that rewrites it is classified on its
    new words, as pi classifies the message its hooks leave.
    """

    text = message.error_message
    if isinstance(text, ClassifiedErrorText):
        return _ProviderErrorRecord(message=message, text=text)
    return None


def _as_described(harness: AgentHarness, message: Any) -> Any:
    """``message`` with the error text its adapter described, when the harness kept it (#572).

    The message the hooks left (its stop reason, its content) with the adapter's
    text back in it, for classification only; nothing stores it.
    """

    record = harness._error_record
    if record is None or message is not record.message or not isinstance(message, AssistantMessage):
        return message
    if message.error_message is record.text:
        return message
    return replace(message, error_message=record.text)


class TurnSeal(str):
    """A turn gate under which a triggered send is queued (#800, ADR-0307 D3).

    ``AgentSessionRuntime``'s step 0 holds the outgoing harness's turns with one
    (:meth:`AgentHarness.hold_turns`). It refuses :meth:`AgentHarness.prompt`, a
    manual compaction and a notice turn as any gate does, but an extension's
    ``send_message(..., trigger_turn=True)`` under it is queued on the
    ``next_turn`` queue, as it was while that harness's turn still ran, and a
    session change hands what is queued back after the teardown (#681; a quit
    leaves it): it claims no prompt and runs no ``before_agent_start`` handler
    (Codex review C-3 of #800; verify round 2 F6 of #800 for the quit).
    The refused turn of :meth:`AgentHarness.hold_turns` is for the CLI's holds,
    whose ``session_start`` handlers may await their turn. Defined here, after the
    code the repository's line citations point at, so that none of them moves.

    #849 (ADR-0307 D3): a seal kept past its swap's end is lifted when its settle
    ends (``AgentSessionRuntime``'s ``_unseal_when_settled``), which then marks it
    spent (:meth:`spend`). A hold that saved the gate while the seal was up and
    restores it after that (``LateRouteHold.apply``) puts back a spent seal, and
    :meth:`AgentHarness.hold_turns` puts back the gate the seal replaced instead
    (:func:`_unspent`): on ``0436193c`` such a harness refused every prompt with
    the seal's reason until the next swap. A seal that is not spent is put back as
    itself and refuses until its settle ends. When the gate it replaced was a hold
    that has ended since (:meth:`AgentHarness.release_turns`), the gate that hold
    saved goes up instead (fix round 1, Codex C4: in round 1 the expired hold
    came back and refused every prompt).
    """

    #: Set by :meth:`spend`, once: the settle this seal waited for has ended.
    spent: bool = False
    #: The gate this seal replaced, which a restore of the spent seal puts back.
    replaced: str | None = None

    def spend(self, replaced: str | None) -> None:
        """The seal's settle ended: a restore of it from now on puts back ``replaced``."""

        self.replaced = replaced
        self.spent = True


def _unspent(
    gate: str | None, retired: dict[int, tuple[str, str | None]] | None = None
) -> str | None:
    """#849 — the gate :meth:`AgentHarness.hold_turns` puts up for ``gate``.

    ``gate`` itself, unless its owner has ended: a spent :class:`TurnSeal` stands for
    the gate it replaced, and a hold's gate in ``retired`` (:meth:`AgentHarness.release_turns`)
    for the gate that hold saved, followed through every ended gate under it (a cycle,
    which no path makes, stops at the gate it comes back to).
    """

    seen: set[int] = set()
    while gate is not None and id(gate) not in seen:
        seen.add(id(gate))
        if isinstance(gate, TurnSeal) and gate.spent:
            gate = gate.replaced
        elif retired is not None and retired.get(id(gate), (None,))[0] is gate:
            gate = retired[id(gate)][1]
        else:
            break
    return gate


def _refuses_a_trigger(gate: str | None) -> bool:
    """Whether a ``trigger_turn`` send to an idle harness held by ``gate`` is a refused turn.

    #367 verify round 5: yes for a gate; #800: not for a :class:`TurnSeal`,
    under which it is queued instead.
    """

    return gate is not None and not isinstance(gate, TurnSeal)


def _refuse_a_non_level(level: object) -> None:
    """#949 — raise unless ``level`` is one of the seven thinking levels, exactly as written.

    :meth:`AgentHarness.set_thinking_level` calls it first, before it assigns, fires
    ``thinking_level_select`` or records anything. Measured on ``45a7753e`` before it: RPC
    ``set_thinking_level`` and an extension's ``set_thinking_level`` with ``banana`` (or
    ``HIGH``, ``5``, ``null``) answered success, wrote it to the session as a
    ``thinking_level_change`` and sent it as the next request's ``reasoning``. The
    extension binding (:meth:`AgentHarness._action_set_thinking_level`) calls it too, before
    it schedules the setter: that task's exception is only logged (``_pin_task``,
    ADR-0239), so an extension would never see the refusal.

    The vocabulary is :data:`aelix_ai.models.EXTENDED_THINKING_LEVELS`, case included:
    ``HIGH`` is refused here, and the TUI's ``/thinking`` folds what a person types before
    it calls the setter (#582). A level the live model does not offer (``xhigh`` where it
    has none) is not refused: it is stored and clamped on the way out, as before; refusing
    or clamping that one is #255's question. pi's ``setThinkingLevel`` clamps a non-level
    to the model's first level and records that; ADR-0239's #949 amendment records the
    divergence.

    The message quotes a string with its steering characters removed and at most 64 of its
    characters (:func:`aelix_ai.utils.terminal_text.safe_for_terminal`), names a value
    that is not a string by its type, and lists the levels.
    """

    from aelix_ai.models import EXTENDED_THINKING_LEVELS

    if isinstance(level, str) and level in EXTENDED_THINKING_LEVELS:
        return
    from aelix_ai.utils.terminal_text import safe_for_terminal

    if isinstance(level, str):
        named = f'Unknown thinking level "{safe_for_terminal(level, max_chars=64)}"'
    else:
        kind = safe_for_terminal(type(level).__name__, max_chars=64)
        named = f"A thinking level is a string, not {kind}"
    valid = ", ".join(EXTENDED_THINKING_LEVELS)
    raise AgentHarnessError("invalid_argument", f"{named}. Valid levels: {valid}")
