"""Extension surface — ``Extension`` dataclass, ``ExtensionAPI``, runtime.

This module mirrors pi-agent-core's ``extension-runner`` split:

- :class:`Extension` is a mutable container the loader populates while a
  factory runs (handlers, tools, flags, cleanups).
- :class:`ExtensionAPI` is the concrete façade an extension factory receives
  as its single argument (``def setup(aelix: ExtensionAPI) -> None``). It
  mutates the bound :class:`Extension` and delegates "actions" to a
  :class:`_ExtensionRuntime` whose method table starts as throwing stubs and
  is replaced when :class:`~aelix_agent_core.harness.core.AgentHarness` calls
  :meth:`_ExtensionRuntime.bind_core`.
- :class:`ExtensionContext` is the small read-only view a handler receives
  alongside its event. Per D.1.4 it is a concrete class with a
  ``__getattribute__`` shim that asserts the runtime is still active before
  resolving any non-internal attribute.

Sprint 5a (Phase 3.1, ADR-0041) extends the surface to Pi parity:

- :class:`ExtensionAPI` grows from 8 to 48 methods (P-22): registerCommand /
  registerShortcut / registerMessageRenderer / registerProvider /
  unregisterProvider, sendMessage / sendUserMessage / appendEntry /
  setSessionName / getSessionName / setLabel / exec / getAllTools /
  getCommands / setModel / getThinkingLevel / setThinkingLevel +
  ``events`` property.
- :class:`Extension` extends to 7 collections + 2 metadata fields (P-27):
  commands / shortcuts / message_renderers / source_info / resolved_path.
- :class:`ExtensionRuntimeActions` extends from 3 to 15 actions (P-28).
- :class:`ExtensionContext` extends to 14 non-UI fields (P-23): has_ui,
  session_manager, model_registry, signal, has_pending_messages, shutdown,
  get_context_usage, compact.

Most new methods are throwing-stub delegates pending Sprint 5b CLI / Phase 4
provider / Phase 5 UI emit sites; ``set_session_name`` / ``get_session_name``
/ ``set_label`` / ``set_model`` / ``set_thinking_level`` / ``exec`` /
``get_all_tools`` are bound for real at Sprint 5a per the spec table.

Sprint 6h₉c (Phase 5b-foundation, ADR-0100) closes the ``ui`` deferral:
:attr:`ExtensionContext.ui` returns a typed :class:`ExtensionUIContext`
(headless singleton by default; replaced via
:meth:`_ExtensionRuntime.bind_ui` in Sprint 6h₁₀b). This clears the
Sprint 5a phantom "ADR-0033" citation (that ADR was a reserved slot in
``docs/decisions/`` between 0032 and 0034 that was never written —
ADR-0100 is the actual closure).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import subprocess
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast, overload

from aelix_agent_core.contracts import PluginManifest
from aelix_agent_core.harness.hooks import (
    HOOK_RESULT_TYPES,
    AbortHandler,
    AfterProviderResponseHandler,
    AgentEndHandler,
    AgentStartHandler,
    BeforeAgentStartHandler,
    BeforeProviderPayloadHandler,
    BeforeProviderRequestHandler,
    ContextHandler,
    HookCleanup,
    HookErrorMode,
    HookEventName,
    HookHandler,
    InputHandler,
    InputWithdrawnHandler,
    MessageEndHandler,
    MessageStartHandler,
    MessageUpdateHandler,
    ModelCatalogRefreshHandler,
    ModelSelectHandler,
    ProjectTrustHandler,
    QueueUpdateHandler,
    ResourcesDiscoverHandler,
    ResourcesUpdateHandler,
    SavePointHandler,
    SessionBeforeCompactHandler,
    SessionBeforeForkHandler,
    SessionBeforeSwitchHandler,
    SessionBeforeTreeHandler,
    SessionCompactHandler,
    SessionShutdownHandler,
    SessionStartHandler,
    SessionTreeHandler,
    SettledHandler,
    ThinkingLevelSelectHandler,
    ToolCallHandler,
    ToolExecutionEndHandler,
    ToolExecutionStartHandler,
    ToolExecutionUpdateHandler,
    ToolResultHandler,
    TurnEndHandler,
    TurnStartHandler,
    UserBashHandler,
)
from aelix_agent_core.types import AgentTool
from aelix_ai.streaming import Model, StreamFn
from aelix_ai.utils._child_output import decode_child_output
from aelix_ai.utils._process_tree import AbortHandle, run_contained

from .ext_ui import ExtensionUIContext
from .headless_ui import HEADLESS_UI_CONTEXT

if TYPE_CHECKING:
    # ADR-0197 (P2) — the subagent-runtime CONTRACT. TYPE_CHECKING-only on
    # purpose: ``subagent_contract`` is interface-only and must stay importable
    # without this module, and this module must not gain a runtime dependency
    # on a seam that is empty (``self._subagents is None``) in every default
    # build. ``api.py:47`` already has ``from __future__ import annotations``,
    # so the annotations below never evaluate the name at runtime.
    from aelix_coding_agent.subagent_contract import SubagentRuntime


# === Errors ===


class ExtensionError(Exception):
    """Raised when an extension or its context is used incorrectly.

    ``code`` follows the Pi extension-runtime taxonomy:
    - ``"stale"`` — the runtime has been disposed/invalidated.
    - ``"unbound"`` — an action stub was invoked before ``bind_core``.
    - ``"invalid_state"`` — an extension API call is illegal in the current
      harness phase.
    - ``"contract_mismatch"`` — a bound runtime declares a ``contract_version``
      outside this build's supported range (ADR-0197).
    """

    def __init__(
        self,
        code: Literal["stale", "unbound", "invalid_state", "contract_mismatch"],
        message: str,
        *,
        cause: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.__cause__ = cause


# === Sprint 5a (Phase 3.1) — supporting types for full ExtensionContext ===


@dataclass(frozen=True)
class ContextUsage:
    """Pi ``ContextUsage`` (``types.ts:281-287``).

    Reported by :meth:`ExtensionContext.get_context_usage`. Sprint 5a
    populates this opportunistically from the last
    :class:`~aelix_agent_core.harness.hooks.MessageEndHookEvent` cost when
    the harness threads it through; until Phase 4 provider work lands the
    cost details, this returns ``None``.
    """

    tokens: int | None
    context_window: int
    percent: float | None


@dataclass(frozen=True)
class ExecResult:
    """Pi ``ExecResult`` (``exec.ts:22-27``).

    Aelix port of :func:`subprocess.run` boundaries: matches Pi's
    ``stdout / stderr / code / killed`` shape exactly so a Pi extension
    calling ``aelix.exec(...)`` sees identical fields.
    """

    stdout: str
    stderr: str
    code: int
    killed: bool


def _decode_output(raw: bytes | str | None, *, ragged_tail: bool = False) -> str:
    """Bytes off a contained run → the ``str`` an extension reads (#221 §A.4).

    utf-8 with REPLACEMENT, then universal newlines. Both halves are decisions,
    and both are recorded in ADR-0238's #221 amendment:

    - **The codec changes.** ``text=True`` was the LOCALE codec with STRICT
      errors — ``cp1252`` on a Windows console — so one non-decodable byte
      anywhere in the output raised ``UnicodeDecodeError`` out of ``exec``,
      which is measurably reachable today. Pi decodes utf-8 (``data.toString()``),
      so this converges on Pi. The cost, stated: legacy-codepage output that
      DID decode correctly under the locale now becomes U+FFFD.
    - **The newline translation is KEPT.** ``text=True`` was also
      ``io.TextIOWrapper(newline=None)``, so today's success path already
      normalises ``\\r\\n`` and ``\\r`` to ``\\n``; ``main``'s TIMEOUT path was
      the odd one out (it attached raw bytes and decoded them without
      translating). Doing it on BOTH paths holds the success-path contract and
      ends that asymmetry. It is a declared divergence from Pi, which hands the
      extension raw ``\\r\\n``.

    ``None`` reads as ``""``. :func:`run_contained` never produces it — its
    ``TimeoutExpired`` carries ``bytes``, deliberately, where CPython's POSIX
    branch can leave ``None`` (``_check_timeout`` passes ``output=b"".join(seq)
    if seq else None``, so a child that printed nothing yields ``stdout=None
    stderr=None`` — measured, 3.12.13/darwin; its WIN32 branch is the one that
    always attaches bytes, re-``communicate()``ing after the kill. #221 review
    HC3: this parenthetical named the platforms the other way round) — but the
    ``TimeoutExpired`` reaching this method
    need not have come from there (a harness-installed richer ``exec`` action,
    or a raw ``subprocess`` one), and ``exec`` must not raise ``AttributeError``
    at a caller that was only late. A ``str`` passes through for the same
    reason.

    ``ragged_tail`` is the CALLER's claim that this buffer ends at a byte the
    kill chose rather than where the child stopped writing, and it is off by
    default because only the ``TimeoutExpired`` legs can say it (#239
    cross-review). With it, a character the deadline severed stays U+FFFD
    instead of being spelled by the console code page.
    """

    if raw is None:
        return ""
    # #239 — ADR-0238's SITE-1 output is a child's, and decodes like one.
    text = raw if isinstance(raw, str) else decode_child_output(raw, ragged_tail=ragged_tail)
    return text.replace("\r\n", "\n").replace("\r", "\n")


class ReadonlySessionManager(Protocol):
    """Pi ``ReadonlySessionManager`` minimal Protocol shim.

    Sprint 5a exposes only the property surface
    :meth:`ExtensionContext.session_manager` callers need today (the
    underlying :class:`aelix_agent_core.session.Session` instance). Full
    Pi method coverage lands when ADR-0042 + Phase 4 widen the surface.
    """

    def get_session(self) -> Any | None:
        """Return the currently attached :class:`Session`, or ``None``."""


class ModelRegistry(Protocol):
    """Pi ``ModelRegistry`` minimal Protocol stub (Sprint 5a).

    Sprint 5a ships only the ``register_provider`` / ``unregister_provider``
    surface plus :meth:`get_models` so extension authors can write code
    against a stable surface. The full implementation (API-key resolution,
    OAuth, model selection) is owned by ADR-0038 (Phase 4 provider
    adapter).
    """

    def register_provider(self, name: str, config: Any) -> None: ...

    def unregister_provider(self, name: str) -> None: ...

    def get_models(self) -> list[Any]: ...


class _StubModelRegistry:
    """Default :class:`ModelRegistry` stub installed when no provider lands.

    Tracks pending registrations into a list so a Phase 4 provider adapter
    can later replay them after binding. All read methods return empty
    collections so existing extension code surface-checks pass.
    """

    def __init__(self) -> None:
        self._registrations: list[tuple[str, Any]] = []

    def register_provider(self, name: str, config: Any) -> None:
        # Last write wins per Pi ``registerProvider`` semantics.
        self._registrations = [(n, c) for n, c in self._registrations if n != name]
        self._registrations.append((name, config))

    def unregister_provider(self, name: str) -> None:
        self._registrations = [(n, c) for n, c in self._registrations if n != name]

    def get_models(self) -> list[Any]:
        return []

    @property
    def registrations(self) -> list[tuple[str, Any]]:
        return list(self._registrations)


@dataclass(frozen=True)
class SlashCommandInfo:
    """Pi ``SlashCommandInfo`` minimal stub (Sprint 5a).

    Returned by :meth:`ExtensionAPI.get_commands`. Sprint 5a always
    returns ``[]`` (no slash command surface yet); Sprint 5b CLI loop
    populates this from the per-runtime registry.
    """

    name: str
    description: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class ToolInfo:
    """Pi ``ToolInfo`` minimal stub (Sprint 5a).

    Snapshot returned by :meth:`ExtensionAPI.get_all_tools`. Only the
    ``name`` and ``description`` fields are populated in Sprint 5a; the
    full Pi shape (parameters schema, source metadata) lands with
    ADR-0042.
    """

    name: str
    description: str | None = None


# === Sprint 5a (Phase 3.1) — minimal in-process EventBus port ===


class EventBus:
    """Pi ``EventBus`` port (``event-bus.ts``).

    Channels are arbitrary strings; subscribers receive the raw ``data``
    payload. Per-handler try/except containment matches Pi's
    ``createEventBus`` behaviour. Constructed once per ``_ExtensionRuntime``
    and reused for the lifetime of the runtime so every loaded extension
    observes the same instance via :attr:`ExtensionAPI.events`.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, list[Callable[[Any], Any]]] = {}

    def emit(self, channel: str, data: Any = None) -> None:
        for handler in list(self._handlers.get(channel, ())):
            # Pi parity (``createEventBus`` ``event-bus.ts``): per-handler
            # exception containment — a faulty subscriber never breaks the
            # publish path.
            with contextlib.suppress(Exception):
                handler(data)

    def on(
        self, channel: str, handler: Callable[[Any], Any]
    ) -> Callable[[], None]:
        bucket = self._handlers.setdefault(channel, [])
        bucket.append(handler)

        def unsubscribe() -> None:
            try:
                bucket.remove(handler)
            except ValueError:
                return

        return unsubscribe

    def clear(self) -> None:
        self._handlers.clear()


# === Runtime: throwing-stub actions, replaced at bind_core ===


@dataclass
class ExtensionRuntimeActions:
    """The action table the harness installs via :meth:`bind_core`.

    Sprint 5a (Phase 3.1, P-28) extends the action surface from 3 to 15
    actions to match Pi ``ExtensionActions`` (``types.ts:1471-1488``).
    Defaults are throwing stubs created by :func:`_make_throwing_stub`;
    the harness rebinds the real implementations for the actions that
    have a Sprint 5a home (``set_session_name`` / ``get_session_name`` /
    ``set_label`` / ``set_model`` / ``set_thinking_level`` /
    ``get_thinking_level`` / ``get_all_tools`` / ``exec`` plus the
    Sprint 3a trio).

    The remaining 4 (``send_message`` / ``send_user_message`` /
    ``append_entry`` / ``get_commands``) stay as throwing stubs in
    Sprint 5a; ADR-0042 (Sprint 5b CLI loop) and ADR-0043 (built-in
    tools) land them.
    """

    # Sprint 3a originals.
    get_active_tools: Callable[[], list[str]]
    set_active_tools: Callable[[list[str]], None]
    get_system_prompt: Callable[[], str]
    # Sprint 5a additions — 12 new actions for full Pi parity.
    send_message: Callable[..., Any]
    send_user_message: Callable[..., Any]
    append_entry: Callable[..., Any]
    set_session_name: Callable[[str], None]
    get_session_name: Callable[[], str | None]
    set_label: Callable[[str, str | None], None]
    get_all_tools: Callable[[], list[ToolInfo]]
    get_commands: Callable[[], list[SlashCommandInfo]]
    set_model: Callable[[Model], Awaitable[bool]]
    get_thinking_level: Callable[[], str]
    set_thinking_level: Callable[[str], None]
    exec: Callable[..., Awaitable[ExecResult]]
    # P0 #7 Wave 2 (item 3) — register_tool refresh. Pi parity:
    # ``loader.ts:220`` calls ``runtime.refreshTools()`` after storing a
    # newly-registered tool. The pre-bind stub is a NO-OP
    # (``loader.ts:171``: ``refreshTools: () => {}``) — NOT a throwing stub —
    # so ``register_tool`` is valid during extension setup before the harness
    # binds the real action. The harness rebinds it to
    # ``AgentHarness._refresh_extension_tools`` at ``bind_core`` time.
    refresh_tools: Callable[[], None]
    # Issue #21 — HookBus re-sync after a LAZY activation (a manifest plugin's
    # factory running post-harness-construction). Same no-op-before-bind
    # contract as ``refresh_tools``; the harness rebinds it to
    # ``AgentHarness._wire_extension_hooks`` at ``bind_core`` time. Without it,
    # hooks registered by a late factory would be silently dead (the HookBus
    # handler map is populated from ``Extension.handlers`` at construction).
    refresh_hooks: Callable[[], None]


def _make_throwing_stub(name: str) -> Callable[..., Any]:
    """Build an action stub that raises until the harness rebinds the runtime."""

    def stub(*_args: Any, **_kwargs: Any) -> Any:
        raise ExtensionError(
            "unbound",
            f"ExtensionAPI.{name}() called before AgentHarness bound the runtime.",
        )

    stub.__name__ = f"_stub_{name}"
    return stub


def _default_actions() -> ExtensionRuntimeActions:
    return ExtensionRuntimeActions(
        get_active_tools=_make_throwing_stub("get_active_tools"),
        set_active_tools=_make_throwing_stub("set_active_tools"),
        get_system_prompt=_make_throwing_stub("get_system_prompt"),
        # Sprint 5a additions — all default to throwing stubs.
        send_message=_make_throwing_stub("send_message"),
        send_user_message=_make_throwing_stub("send_user_message"),
        append_entry=_make_throwing_stub("append_entry"),
        set_session_name=_make_throwing_stub("set_session_name"),
        get_session_name=_make_throwing_stub("get_session_name"),
        set_label=_make_throwing_stub("set_label"),
        get_all_tools=_make_throwing_stub("get_all_tools"),
        get_commands=_make_throwing_stub("get_commands"),
        set_model=_make_throwing_stub("set_model"),
        get_thinking_level=_make_throwing_stub("get_thinking_level"),
        set_thinking_level=_make_throwing_stub("set_thinking_level"),
        exec=_make_throwing_stub("exec"),
        # P0 #7 Wave 2 (item 3): NO-OP default, NOT a throwing stub. This is
        # the one action whose pre-bind default deliberately diverges from
        # aelix's throwing-stub convention, matching pi's pre-bind stub
        # (``loader.ts:171``: ``refreshTools: () => {}``). It keeps
        # ``register_tool`` valid during extension setup before
        # :meth:`bind_core` installs the real harness implementation.
        refresh_tools=lambda: None,
        # Issue #21 — same deliberate no-op contract for the HookBus re-sync.
        refresh_hooks=lambda: None,
    )


@dataclass
class PendingActivation:
    """Issue #21 — a manifest plugin deferred until its ``on_command`` fires.

    VS Code-style lazy activation (ADR-0096 §Activation policy, "lazy load
    is mandatory"): at discovery the loader creates the empty
    :class:`Extension` shell (manifest attached, no code imported) and parks
    the un-resolved loader entry here; the command-dispatch layer activates
    it — module import + factory run + ``refresh_tools``/``refresh_hooks`` —
    when one of ``manifest.activation.on_command`` is invoked. ``entry`` is
    the loader's ``_ManifestEntry`` carrier, typed ``Any`` to avoid an
    api←→loader import cycle.
    """

    extension: Extension
    entry: Any
    cwd: Path | None = None


# Shared source_id for every extension-registered custom api adapter (Issue #77
# follow-up) — lets ``unregister_providers_by_source`` sweep them without
# touching the built-in adapters (which use their own BUILTIN_SOURCE_ID).
_EXTENSION_API_ADAPTER_SOURCE = "aelix-ext-api-adapter"


class _ExtensionRuntime:
    """Tracks liveness and holds the rebindable action table.

    One runtime is created per ``load_extensions`` call (D.1.7) and shared
    by every ExtensionAPI it spawns. :meth:`invalidate` flips the runtime
    into a stale state — every subsequent context attribute access raises
    :class:`ExtensionError` with code ``"stale"``.

    Sprint 5a (Phase 3.1) extends the runtime with the shared
    :class:`EventBus`, the :class:`ModelRegistry`, and a
    ``pending_provider_registrations`` queue so
    :meth:`ExtensionAPI.register_provider` calls made during extension
    setup are buffered until the Phase 4 provider adapter binds the real
    registry.
    """

    def __init__(
        self,
        *,
        event_bus: EventBus | None = None,
        model_registry: ModelRegistry | None = None,
        flag_values: Mapping[str, bool | str] | None = None,
    ) -> None:
        self._actions: ExtensionRuntimeActions = _default_actions()
        self._stale_message: str | None = None
        # Sprint 5a additions.
        self._event_bus: EventBus = event_bus or EventBus()
        self._model_registry: ModelRegistry = (
            model_registry or _StubModelRegistry()
        )
        # Provider registrations queued during extension setup; the Phase 4
        # adapter (ADR-0038) replays them after binding.
        self.pending_provider_registrations: list[tuple[str, Any]] = []
        self.pending_provider_unregistrations: list[str] = []
        # Issue #77 — login providers queued during extension setup, replayed
        # onto the process-global login registry by :meth:`bind_login_registries`
        # on every harness (re)build (mirrors the provider-registration queues).
        self.pending_login_provider_registrations: list[Any] = []
        self.pending_login_provider_unregistrations: list[str] = []
        # Custom wire-protocol adapters (StreamFn keyed by a custom ``api`` id),
        # queued during setup + replayed onto the process-global api_registry on
        # every harness (re)build via :meth:`bind_api_adapters` — this is what
        # survives ``reset_api_providers()`` on /reload (the registry is wiped;
        # the rebuild re-applies).
        self.pending_api_adapters: list[tuple[str, StreamFn]] = []
        self.pending_api_adapter_unregistrations: list[str] = []
        # Issue #21 — manifest plugins deferred until an on_command trigger
        # (VS Code-style lazy activation). Keyed by plugin id; the loader
        # parks entries here, the command-dispatch layer pops + activates.
        # A fresh runtime per (re)build means /reload re-defers naturally.
        self.pending_activations: dict[str, PendingActivation] = {}
        # #25 (ADR-0284, Codex F09) — a deferred plugin whose activation
        # raised: plugin id -> the error, so ``/extension`` says "failed"
        # rather than "deferred" or "loaded". Fresh per (re)build, like the
        # pending table: ``/reload`` re-defers and forgets.
        self.activation_failures: dict[str, str] = {}
        # #25 (Codex F10) — provider name -> the extension that registered it.
        # A provider outlives a ``/reload`` that drops its extension (ADR-0179
        # FU3), so ``/extension`` and the reload line say it stays until restart.
        self.provider_owners: dict[str, str] = {}
        # Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §C, P-447) — flag values
        # runtime state container. Pi parity: ``runner.ts:409-411``
        # ``getFlagValues`` / ``setFlagValue`` over a ``Map<string,
        # boolean | string>``. Aelix uses ``dict`` (Python idiom);
        # shallow-copy semantic preserved.
        #
        # Issue #24-FU: ``flag_values`` may be PRE-SEEDED at construction (the
        # reload ``ReloadSeed`` path threads the user's prior values through
        # ``load_extensions``). Because ``register_flag`` only writes a default
        # when ``name not in flag_values`` (see :meth:`ExtensionAPI.register_flag`),
        # a pre-seeded value survives an extension's ``setup()`` re-run — mirroring
        # pi ``_buildRuntime`` seeding ``runtime.flagValues`` before the runner is
        # built. Copied so the seed mapping is never mutated by later toggles.
        self.flag_values: dict[str, bool | str] = (
            dict(flag_values) if flag_values else {}
        )
        # Sprint 6h₉c (ADR-0100) — ExtensionUIContext binding.
        # Default: HEADLESS_UI_CONTEXT singleton (raises per method).
        # Sprint 6h₁₀b: replace via bind_ui() with concrete prompt-
        # toolkit + Rich + Aelix widget layer impl.
        self._ui: ExtensionUIContext = HEADLESS_UI_CONTEXT
        # ADR-0197 (P2) — subagent-runtime binding slot. Default ``None``:
        # product-core ships the CONTRACT, the bundled ``aelix-agents``
        # extension binds the implementation at setup().
        self._subagents: SubagentRuntime | None = None

    @property
    def actions(self) -> ExtensionRuntimeActions:
        return self._actions

    @property
    def is_stale(self) -> bool:
        return self._stale_message is not None

    @property
    def event_bus(self) -> EventBus:
        return self._event_bus

    @property
    def model_registry(self) -> ModelRegistry:
        return self._model_registry

    # ── Sprint 6h₉c (Phase 5b-foundation, ADR-0100) ───────────────
    # ExtensionUIContext binding. Default is :data:`HEADLESS_UI_CONTEXT`
    # (raises NotImplementedError per method); Sprint 6h₁₀b
    # (Phase 5c-tui) supplies a concrete prompt-toolkit + Rich impl
    # via :meth:`bind_ui` once the AgentHarness bridge wiring lands.

    @property
    def ui(self) -> ExtensionUIContext:
        """Currently bound :class:`ExtensionUIContext`.

        Defaults to :data:`HEADLESS_UI_CONTEXT`; replaced by
        :meth:`bind_ui` in Sprint 6h₁₀b.
        """

        return self._ui

    def bind_ui(self, ui: ExtensionUIContext) -> None:
        """Replace the headless UI with a concrete binding (Sprint 6h₁₀b).

        Idempotent: passing the same binding again is a no-op. Passing
        :data:`HEADLESS_UI_CONTEXT` reverts to the headless default and
        flips :attr:`ExtensionContext.has_ui` back to ``False``.
        """

        self._ui = ui

    # ── ADR-0197 (P2) — subagent runtime ──────────────────────────
    @property
    def subagents(self) -> SubagentRuntime | None:
        """The bound spawn implementation, or ``None`` when unloaded.

        ``None`` is the NORMAL state: delegation is default-off in P2
        (``[features] agents``), and a child at ``MAX_SUBAGENT_DEPTH``
        never binds one at all. Every caller must degrade.
        """

        return self._subagents

    def bind_subagents(
        self, runtime: SubagentRuntime | None, *, replace: bool = False
    ) -> None:
        """Install the spawn implementation.

        ``runtime=None`` CLEARS the slot, and clearing obeys the SAME
        double-bind rule filling it does: emptying a slot the caller did not
        fill needs an explicit ``replace=True``. For teardown call
        :meth:`unbind_subagents`, which is identity-scoped and needs no flag.

        An earlier form put every refusal below inside ``if runtime is not
        None:`` and then assigned unconditionally, so ``bind_subagents(None)``
        evicted whichever runtime happened to hold the seam while this very
        docstring promised it could not (P2 review, HIGH #6). That is the exact
        spelling this docstring advertises to a second implementer: a P4
        ``aelix-team`` extension calling it from its own teardown or ``/reload``
        path would leave ``/agents run`` reporting "delegation unavailable" for
        the rest of the session while ``AgentsExtension`` was still loaded,
        still holding live children, and its ``agent`` tool still spawning —
        the split-brain the double-bind refusal exists to prevent.

        Deliberately NOT modelled on :meth:`bind_ui` (``api.py:600-608``),
        which is a bare one-line assignment: there is only ever one UI, while
        the subagent slot is a public seam a third party can reach. Four
        refusals, all deliberate:

        1. VERSION RANGE (finding B9). A runtime outside
           ``[MIN_SUPPORTED_CONTRACT_VERSION, CONTRACT_VERSION]`` is refused.
           The seam is public, so a third-party runtime built against an
           unsupported contract must fail loudly rather than silently
           mis-parse. Purely ADDITIVE dataclass fields do not bump the
           version, which is what gives third parties a compat window.
        2. DOUBLE BIND (finding B7). An occupied slot does not silently change
           hands — extension LOAD ORDER is not a contract, and a silent swap
           makes the ``agent`` tool and ``/agents run`` drive two different
           child registries. A second orchestration engine must opt in with
           ``replace=True``. This applies to ``runtime=None`` too: emptying a
           slot is a change of hands like any other.
        3. DEPTH (finding I4). Product-core will not HOLD a runtime inside a
           delegated child, regardless of which extension tier produced it.
           This is the fork-bomb invariant living in the seam rather than in
           one extension's constructor — ``extensions/loader.py:1286-1289`` drops
           tier-4 entry points under ``--no-extensions`` and
           ``agents/profile.py:422-427`` bans ``extensions:`` at project
           scope, but a user-scope tier-1 extension still loads in a child
           with ``inherit_extensions: true``. It does NOT gate ``None``:
           releasing a slot must keep working inside a child.
        4. SHAPE (P2 review, MEDIUM #7). ``contract_version`` is SELF-DECLARED,
           so on its own it proved only that the object had one attribute.
           ``SubagentRuntime`` is ``runtime_checkable`` and was never used;
           now it is, and a partial implementation is refused at BIND time
           rather than at the first ``runtime.list()`` a P4 dashboard makes.
        """

        # Refusal 2 first and OUTSIDE the ``runtime is not None`` guard: an
        # occupied slot is protected against every caller that did not fill it,
        # whatever they are trying to put there — including nothing.
        if self._subagents is not None and not replace:
            raise ExtensionError(
                "invalid_state",
                "a subagent runtime is already bound; pass replace=True to "
                "take it over, or call unbind_subagents(runtime) to release "
                "your own (extension load order is not a contract).",
            )
        if runtime is not None:
            # Function-local import: the contract must stay a leaf module and
            # this file is imported on every startup path.
            from aelix_coding_agent.subagent_contract import (
                CONTRACT_VERSION,
                MAX_SUBAGENT_DEPTH,
                MIN_SUPPORTED_CONTRACT_VERSION,
                SubagentRuntime,
                subagent_depth,
            )

            if subagent_depth() >= MAX_SUBAGENT_DEPTH:
                raise ExtensionError(
                    "invalid_state",
                    "subagent runtimes cannot be bound inside a delegated "
                    f"child (depth={subagent_depth()}, max={MAX_SUBAGENT_DEPTH}).",
                )
            version = getattr(runtime, "contract_version", None)
            if (
                not isinstance(version, int)
                or not MIN_SUPPORTED_CONTRACT_VERSION <= version <= CONTRACT_VERSION
            ):
                raise ExtensionError(
                    "contract_mismatch",
                    f"subagent runtime declares contract_version={version!r}; "
                    f"this build supports "
                    f"{MIN_SUPPORTED_CONTRACT_VERSION}..{CONTRACT_VERSION}.",
                )
            # 4. SHAPE (P2 review, MEDIUM #7). The version above is
            #    SELF-DECLARED — an ``int`` the runtime sets on itself — so
            #    before this check it was the seam's ONLY conformance gate, and
            #    it says nothing about whether the object has the members the
            #    Protocol names. Measured: ``bind_subagents`` accepted
            #    ``class _Foreign: contract_version = 1`` (one attribute, no
            #    methods), and a consumer calling ``runtime.list()`` got
            #    ``AttributeError: 'Partial' object has no attribute 'list'``,
            #    which ``/agents run``'s ``except Exception`` renders as a
            #    generic red line with no hint that the runtime is malformed.
            #    ``SubagentRuntime`` is ``runtime_checkable``, so this is a
            #    hasattr sweep over all seven members and costs nothing.
            #
            #    It is deliberately AFTER the version check, so a runtime built
            #    against a future contract is told about the version rather than
            #    about whichever member that version renamed.
            if not isinstance(runtime, SubagentRuntime):
                missing = sorted(
                    name
                    for name in (
                        "contract_version",
                        "resolve_profile",
                        "spawn",
                        "list",
                        "status",
                        "stop",
                        "stop_all",
                    )
                    if not hasattr(runtime, name)
                )
                raise ExtensionError(
                    "contract_mismatch",
                    "subagent runtime does not implement SubagentRuntime; "
                    f"missing: {', '.join(missing) or '(signature mismatch)'}.",
                )
        self._subagents = runtime

    def unbind_subagents(self, runtime: SubagentRuntime) -> None:
        """Identity-scoped teardown (finding B7).

        An extension's ``api.add_cleanup`` must call THIS, never
        ``bind_subagents(None)`` — otherwise whichever extension tears down
        first nulls the slot for a runtime it does not own. ``bind_subagents``
        now refuses that spelling on an occupied slot rather than obeying it,
        but a refusal inside a cleanup is still a worse outcome than calling
        the right method.
        """

        if self._subagents is runtime:
            self._subagents = None

    def bind_core(self, actions: ExtensionRuntimeActions) -> None:
        """Install real action implementations (called by AgentHarness)."""

        self._actions = actions

    def bind_model_registry(self, registry: ModelRegistry) -> None:
        """Phase 4 hook — swap the model-registry implementation.

        Replays any pending provider registrations through the new
        registry so extensions that called ``register_provider`` during
        setup land cleanly post-bind.
        """

        self._model_registry = registry
        for name, config in self.pending_provider_registrations:
            # Containment — a faulty Phase 4 registry implementation must
            # not abort the bind path; pending registrations replay
            # best-effort.
            with contextlib.suppress(Exception):
                registry.register_provider(name, config)
        self.pending_provider_registrations.clear()
        for name in self.pending_provider_unregistrations:
            with contextlib.suppress(Exception):
                registry.unregister_provider(name)
        self.pending_provider_unregistrations.clear()

    def bind_login_registries(self) -> None:
        """Replay queued login-provider registrations (Issue #77).

        Drains :attr:`pending_login_provider_registrations` /
        ``…_unregistrations`` onto the process-global login registry — mirrors
        :meth:`bind_model_registry` but the sink is a module-level function, so
        it takes no argument. Idempotent (last-write-wins by id); invoked on every
        harness (re)build so a fresh runtime re-applies its registrations.
        """

        from aelix_coding_agent import login_registry

        for provider in self.pending_login_provider_registrations:
            with contextlib.suppress(Exception):
                login_registry.register_login_provider(provider)
        self.pending_login_provider_registrations.clear()
        for provider_id in self.pending_login_provider_unregistrations:
            with contextlib.suppress(Exception):
                login_registry.unregister_login_provider(provider_id)
        self.pending_login_provider_unregistrations.clear()

    def bind_api_adapters(self) -> None:
        """Replay queued custom wire-protocol adapters onto the api registry.

        Registers each queued ``(api, stream_fn)`` into the process-global
        :mod:`aelix_ai.api_registry` under a shared ``source_id`` so it is
        distinguishable from built-ins. Runs on every harness (re)build (invoked
        right after :meth:`bind_login_registries`), which is what re-applies the
        adapter after ``reset_api_providers()`` wipes the registry on /reload —
        the mechanism ``register_provider`` relies on. Idempotent (register
        overwrites by api key).
        """

        from aelix_ai import api_registry

        for api, stream_fn in self.pending_api_adapters:
            with contextlib.suppress(Exception):
                api_registry.register_provider(
                    api, stream_fn, source_id=_EXTENSION_API_ADAPTER_SOURCE
                )
        self.pending_api_adapters.clear()
        for api in self.pending_api_adapter_unregistrations:
            with contextlib.suppress(Exception):
                api_registry.unregister_provider(api)
        self.pending_api_adapter_unregistrations.clear()

    def invalidate(self, message: str | None = None) -> None:
        """Pi parity: ``_ExtensionRuntime.invalidate`` default-msg align.

        Sprint 6h₅b (Phase 4.15, ADR-0083, P-362). Default argument now
        aligns with :data:`PI_STALENESS_MESSAGE` (Pi verbatim string from
        ``runner.ts:467``) so a caller bypassing
        :meth:`ExtensionRunner.invalidate` sees the SAME staleness
        message as callers routing through the runner. ``None`` is the
        sentinel meaning "use the Pi default"; explicit strings (e.g.
        ``"AgentHarness has been disposed"`` from
        :meth:`AgentHarness.dispose`) continue to override.
        """

        from aelix_agent_core.runtime._types import PI_STALENESS_MESSAGE

        self._stale_message = message if message is not None else PI_STALENESS_MESSAGE

    def assert_active(self) -> None:
        if self._stale_message is not None:
            raise ExtensionError("stale", self._stale_message)

    # ── Sprint 6h₇c (Phase 5a-iii-γ, ADR-0093 §C, P-447) ──────────
    # Pi parity: ``runner.ts:409-411`` ``getFlagValues`` /
    # ``setFlagValue``. The runtime owns the flag-values dict; the
    # outer :class:`ExtensionRunner` delegates here.

    def get_flag_values(self) -> dict[str, bool | str]:
        """Pi parity: ``_ExtensionRuntime.getFlagValues`` (``runner.ts:409``).

        Returns a SHALLOW COPY of the flag-values dict (Pi parity ``Map``
        shallow copy via ``new Map(this.flagValues)``). Mutations to the
        returned dict do NOT affect the runtime's internal state.
        """

        return dict(self.flag_values)

    def set_flag_value(self, name: str, value: bool | str) -> None:
        """Pi parity: ``_ExtensionRuntime.setFlagValue`` (``runner.ts:411``).

        Mutates the runtime's internal flag-values dict. Last write wins
        per flag name (Pi parity).
        """

        self.flag_values[name] = value


# === Extension container ===


@dataclass
class ExtensionFlag:
    """Declarative flag registered by an extension."""

    name: str
    type: Literal["bool", "str"]
    default: bool | str | None = None
    description: str | None = None


@dataclass
class RegisteredCommand:
    """Pi ``RegisteredCommand`` minimal port (Sprint 5a stub).

    Sprint 5a stores commands so a Sprint 5b CLI loop can read them off
    :attr:`Extension.commands`; the actual dispatch (autocomplete /
    invocation) lands in ADR-0042.
    """

    name: str
    handler: Callable[..., Any]
    description: str | None = None
    source: str | None = None  # extension name (Aelix flavour of Pi sourceInfo)


@dataclass
class ExtensionShortcut:
    """Pi ``ExtensionShortcut`` minimal port (Sprint 5a stub)."""

    key: str
    handler: Callable[..., Any]
    description: str | None = None


@dataclass(frozen=True)
class RegisteredSetting:
    """A live setting owned and persisted by an extension: a toggle, or a whole number.

    ``kind`` is ``"bool"`` (ADR-0256) or ``"int"`` (#947, ADR-0325). An ``int``
    setting carries the smallest and largest value its row takes; its getter
    answers an ``int`` and its setter is given one inside that range.
    """

    name: str
    label: str
    get_value: Callable[[], Any]
    set_value: Callable[[Any], None | Awaitable[None]]
    description: str = ""
    kind: str = "bool"
    minimum: int | None = None
    maximum: int | None = None


@dataclass(frozen=True)
class MessageRenderOptions:
    """Pi ``MessageRenderOptions`` (``types.ts:1047-1049``)."""

    expanded: bool = False


MessageRenderer = Callable[..., Any]
"""Pi ``MessageRenderer`` (``types.ts:1051-1055``) — issue #62 (ADR-0183).

Call convention (pi-faithful): ``renderer(message, options, theme)`` where
``message`` is the rich display-tier custom message
(:class:`aelix_agent_core.session.context.CustomMessage` — ``custom_type`` /
``content`` / ``display`` / ``details`` / ``timestamp``), ``options`` is a
:class:`MessageRenderOptions`, and ``theme`` is the live TUI
:class:`~aelix_coding_agent.extensions.widget_protocols.Theme`. Return a
:class:`~aelix_coding_agent.extensions.widget_protocols.Component`
(``render(width) -> list[str]`` raw-ANSI lines) or ``None`` to decline —
``None`` and a raised exception both fall through silently to the default
rendering (pi ``custom-message.ts:58-97``). Consulted during TUI replay via
``ExtensionRunner.get_message_renderer`` (first extension in load order
wins; last ``register_message_renderer`` call wins within one extension).
Kept ``Callable[..., Any]`` at runtime — duck-typed like the rest of the
extension surface.
"""


@dataclass(frozen=True)
class ExtensionSourceInfo:
    """Pi ``SourceInfo`` port (``source-info.ts:1-12``).

    Carries the discovered origin of an extension so a Sprint 5b CLI loop
    can surface "where did this command come from?" in autocomplete /
    error messages.

    Sprint 5a (P-27) shipped the bare minimum — ``source`` (an Aelix
    flavor: ``"project"`` / ``"global"`` / ``"explicit"`` /
    ``"entry_points"`` / ``"inline"``) plus an optional ``base_dir``.

    Sprint 6h₁ (ADR-0069, P-221) added the optional ``identifier``
    field to match Pi ``SourceInfo.identifier`` so the ``get_commands``
    RPC handler can disambiguate commands that share a name.

    Sprint 6h₁ W6 (ADR-0069, P-225 BLOCKING) extends the dataclass with
    the three remaining Pi ``SourceInfo`` fields so the wire shape
    emitted by ``_handle_get_commands`` matches Pi byte-for-byte:

    - ``path`` (Pi ``SourceInfo.path``) — filesystem path to the source.
    - ``scope`` (Pi ``"user" | "project" | "temporary"``) — defaults to
      ``"user"`` so existing extension callers that did not supply a
      scope still emit a Pi-shape wire payload.
    - ``origin`` (Pi ``"package" | "top-level"``) — defaults to
      ``"top-level"`` for the same back-compat reason.

    The Sprint 5a ``source`` Literal is an Aelix-additive distinguisher
    (entry-points vs. inline vs. project, etc.) that the wire layer
    falls back to when no explicit ``path``/``identifier`` is set.
    """

    source: Literal["project", "global", "explicit", "entry_points", "inline"]
    base_dir: str | None = None
    identifier: str | None = None
    # Sprint 6h₁ W6 (P-225) — Pi SourceInfo wire-shape fields.
    path: str | None = None
    scope: Literal["user", "project", "temporary"] = "user"
    origin: Literal["package", "top-level"] = "top-level"


@dataclass(repr=False)
class Extension:
    """The mutable record the loader populates while a factory runs.

    ``handler_error_modes`` (ADR-0019 v3) carries the per-handler error
    policy keyed by ``(event_name, id(handler))``; the harness threads these
    into :class:`HookBus` registration when wiring the extension.

    Sprint 5a (Phase 3.1, P-27) extends the record to Pi parity:

    - ``commands`` / ``shortcuts`` / ``message_renderers`` — the three new
      registration buckets exposed via :class:`ExtensionAPI` methods.
    - ``source_info`` / ``resolved_path`` — metadata captured by the
      loader during discovery (Pi parity ``Extension.sourceInfo`` +
      ``Extension.resolvedPath`` at ``types.ts:1540-1547``).
    - ``cleanups`` (existing) remains an Aelix-additive convenience over
      Pi's ``EventBus`` model.
    """

    name: str
    handlers: dict[HookEventName, list[HookHandler]] = field(default_factory=dict)
    tools: dict[str, AgentTool] = field(default_factory=dict)
    flags: dict[str, ExtensionFlag] = field(default_factory=dict)
    cleanups: list[HookCleanup] = field(default_factory=list)
    handler_error_modes: dict[tuple[HookEventName, int], HookErrorMode] = field(
        default_factory=dict
    )
    # === Sprint 5a (Phase 3.1) additions (P-27) ===
    commands: dict[str, RegisteredCommand] = field(default_factory=dict)
    shortcuts: dict[str, ExtensionShortcut] = field(default_factory=dict)
    settings: dict[str, RegisteredSetting] = field(default_factory=dict)
    message_renderers: dict[str, MessageRenderer] = field(default_factory=dict)
    source_info: ExtensionSourceInfo | None = None
    resolved_path: str | None = None
    # === Sprint 6h₉b §A — manifest-discovered extensions ===
    # ``aelix-plugin.toml``-discovered extensions carry their parsed
    # :class:`~aelix_agent_core.contracts.PluginManifest`; legacy
    # ``pyproject.toml [tool.aelix]`` / ``__init__.py`` discovery paths
    # leave this ``None``. Runtime consumers (Sprint 6h₉c/d/e/f) read
    # declared capabilities / activation / contributes through this field.
    manifest: PluginManifest | None = None

    def __repr__(self) -> str:
        """REDACTED (#101) — same defect and same fix as ``_ManifestEntry``.

        The generated dataclass repr expanded :attr:`manifest` in full, and
        ``PluginManifest.contributes.mcp_servers[].env`` is where a plugin puts
        its API tokens. Measured on a pack loaded through the real
        ``discover_and_load_extensions``: 1250 chars ending in
        ``env={'GITHUB_TOKEN': 'ghp_PLANTED_SECRET_abc123'}``. ADR-0206 hardened
        the ``_ManifestEntry`` CARRIER for exactly this; the ``Extension`` it
        produces holds the same manifest object and kept the generated repr, so
        the redaction stopped one object short.

        An ``Extension`` reaches a repr from any logger, debugger frame,
        ``pytest`` assertion rewrite or pasted traceback, so the object itself
        has to be safe rather than every caller having to remember.

        Identity is kept deliberately (``name`` + the plugin id + the load path)
        and the registration buckets are reported as COUNTS: those were the only
        useful part of the old repr, and a count carries no payload. A repr that
        redacts by saying nothing is one that gets reverted the first time
        someone debugs a load.
        """

        plugin_id = self.manifest.plugin.id if self.manifest is not None else None
        return (
            f"Extension(name={self.name!r}, plugin={plugin_id!r}, "
            f"resolved_path={self.resolved_path!r}, "
            f"tools={len(self.tools)}, handlers={len(self.handlers)}, "
            f"commands={len(self.commands)})"
        )


ExtensionFactory = Callable[["ExtensionAPI"], Any]


# === ExtensionContext (concrete with stale guard, D.1.4) ===


class ExtensionContext:
    """Read-only view passed to every hook handler.

    Per D.1.4 this is a concrete class — not a Protocol — so ``__getattribute__``
    can call :meth:`_ExtensionRuntime.assert_active` before resolving any
    non-internal attribute. Internal attributes are anything starting with
    an underscore plus the explicit allowlist (``assert_active``).

    Sprint 5a (Phase 3.1, P-23) extends from 5 to 14 non-UI fields to match
    Pi ``ExtensionContext`` at ``types.ts:280-310``. New fields:
    ``has_ui``, ``session_manager``, ``model_registry``, ``signal``,
    ``has_pending_messages``, ``shutdown``, ``get_context_usage``,
    ``compact``.

    Sprint 6h₉c (Phase 5b-foundation, ADR-0100) closed the ``ui``
    field (Pi field 1) by typing it as
    :class:`~aelix_coding_agent.extensions.ext_ui.ExtensionUIContext`
    and binding the headless default singleton
    (:data:`~aelix_coding_agent.extensions.headless_ui.HEADLESS_UI_CONTEXT`);
    ``has_ui`` now reflects the bound state. The concrete prompt-toolkit
    + Rich + Aelix widget layer impl lands in Sprint 6h₁₀b
    (Phase 5c-tui). The Sprint 5a docstrings cited a phantom "ADR-0033"
    reserved slot that was never written; ADR-0100 is the actual
    closure.
    """

    # assert_active is exempt from the staleness pre-check because it IS the
    # staleness check itself.  Blocking access to it via __getattribute__ before
    # delegating would prevent callers from ever learning the runtime is stale.
    _INTERNAL_NAMES: frozenset[str] = frozenset({"assert_active"})

    def __init__(
        self,
        runtime: _ExtensionRuntime,
        *,
        cwd: str,
        model: Model | None,
        is_idle: Callable[[], bool],
        abort: Callable[[], None],
        get_active_tools: Callable[[], list[str]],
        get_system_prompt: Callable[[], str],
        # Sprint 5a additions — all default to safe-noop closures so older
        # call sites (tests / harness pre-5a) keep working.
        session_manager: ReadonlySessionManager | None = None,
        signal: Any | None = None,
        has_pending_messages: Callable[[], bool] | None = None,
        shutdown: Callable[[], None] | None = None,
        get_context_usage: Callable[[], ContextUsage | None] | None = None,
        compact: Callable[..., None] | None = None,
        # Issue #5 (Lane C) — Pi ``isProjectTrusted`` (``extensions/types.ts:318``).
        # Defaults to ``True`` matching Pi's pre-bind default
        # (``runner.ts:273`` ``isProjectTrustedFn = () => true``).
        is_project_trusted: Callable[[], bool] | None = None,
    ) -> None:
        # Bypass our own __setattr__ guard via object.__setattr__ for the
        # private slots we want excluded from the staleness check.
        object.__setattr__(self, "_runtime", runtime)
        object.__setattr__(self, "_cwd", cwd)
        object.__setattr__(self, "_model", model)
        object.__setattr__(self, "_is_idle", is_idle)
        object.__setattr__(self, "_abort", abort)
        object.__setattr__(self, "_get_active_tools", get_active_tools)
        object.__setattr__(self, "_get_system_prompt", get_system_prompt)
        # Sprint 5a additions.
        object.__setattr__(self, "_session_manager", session_manager)
        object.__setattr__(self, "_signal", signal)
        object.__setattr__(
            self, "_has_pending_messages", has_pending_messages or (lambda: False)
        )
        object.__setattr__(
            self,
            "_shutdown",
            shutdown
            or (
                lambda: (_ for _ in ()).throw(
                    ExtensionError(
                        "invalid_state",
                        "ExtensionContext.shutdown() requires a Sprint 5b CLI binding.",
                    )
                )
            ),
        )
        object.__setattr__(
            self, "_get_context_usage", get_context_usage or (lambda: None)
        )
        object.__setattr__(self, "_compact_action", compact or (lambda **_: None))
        # Issue #5 (Lane C): default to "trusted" (Pi ``runner.ts:273``).
        object.__setattr__(
            self, "_is_project_trusted", is_project_trusted or (lambda: True)
        )

    def __getattribute__(self, name: str) -> Any:
        # Allow private/dunder access without the staleness check.
        if name.startswith("_") or name in ExtensionContext._INTERNAL_NAMES:
            return object.__getattribute__(self, name)
        runtime: _ExtensionRuntime = object.__getattribute__(self, "_runtime")
        runtime.assert_active()
        return object.__getattribute__(self, name)

    # --- Public surface (Sprint 3a baseline) ---

    @property
    def cwd(self) -> str:
        return object.__getattribute__(self, "_cwd")

    @property
    def model(self) -> Model | None:
        """Current model bound to this harness, or ``None`` if cleared.

        Pi parity note (F-8): Pi declares this field as ``Model<TApi> | undefined``
        with a generic API parameter (Pi ``ExtensionContext.model``). Aelix
        erases the generic and uses ``Model | None`` because the API
        distinguisher in Aelix is the runtime string ``model.api`` (see
        ``aelix_ai.streaming.Model``), not a static type parameter. Callers
        that need narrowing should ``match model.api:`` rather than rely on a
        static API type. Phase 2.x may revisit with PEP 695 generics; until
        then this is a documented gap, not a divergence.
        """

        return object.__getattribute__(self, "_model")

    def is_idle(self) -> bool:
        return object.__getattribute__(self, "_is_idle")()

    def is_project_trusted(self) -> bool:
        """Pi ``isProjectTrusted`` (``extensions/types.ts:318``).

        Whether project-local trust is active for this context. Reflects the
        harness's resolved Project-Trust decision; defaults to ``True`` when no
        binding is supplied (Pi ``runner.ts:273`` ``() => true``).
        """

        return bool(object.__getattribute__(self, "_is_project_trusted")())

    def abort(self) -> None:
        object.__getattribute__(self, "_abort")()

    def get_active_tools(self) -> list[str]:
        return list(object.__getattribute__(self, "_get_active_tools")())

    def get_system_prompt(self) -> str:
        return object.__getattribute__(self, "_get_system_prompt")()

    def assert_active(self) -> None:
        object.__getattribute__(self, "_runtime").assert_active()

    # --- Sprint 5a (Phase 3.1) additions — P-23 closure ---

    @property
    def has_ui(self) -> bool:
        """Pi ``hasUI`` — True only when a concrete (non-headless) TUI is bound.

        Sprint 6h₉c (ADR-0100) clarifies: ``has_ui`` reflects whether a
        concrete UI binding has been installed via
        :meth:`_ExtensionRuntime.bind_ui` (Sprint 6h₁₀b). The headless
        default does NOT flip this to True — extensions should guard
        ``ctx.ui.*`` calls with ``if ctx.has_ui:`` to avoid the
        :exc:`NotImplementedError` raised by the headless binding in
        Phase 5b.

        Once Sprint 6h₁₀b lands the concrete binding via AgentHarness
        bridge wiring, ``has_ui`` flips to ``True`` and ``ctx.ui.*``
        calls succeed.

        (Sprint 5a code comments cited "ADR-0033" as the placeholder
        owner; that ADR was a reserved slot never written, replaced by
        ADR-0100 in Sprint 6h₉c.)
        """

        runtime: _ExtensionRuntime = object.__getattribute__(self, "_runtime")
        return runtime.ui is not HEADLESS_UI_CONTEXT

    @property
    def ui(self) -> ExtensionUIContext:
        """Pi ``ui: ExtensionUIContext`` — ADR-0100 (Sprint 6h₉c) closure.

        (Sprint 5a code comments cited a phantom "ADR-0033" reserved
        slot that was never written; ADR-0100 is the actual closure.)

        Returns the headless singleton (:data:`HEADLESS_UI_CONTEXT`) by
        default, which raises :exc:`NotImplementedError` per method
        call with a pointer to Sprint 6h₁₀b (Phase 5c-tui). When an
        AgentHarness binds a real TUI via its bridge wiring (Sprint
        6h₁₀b), a concrete :class:`ExtensionUIContext` implementation
        replaces the headless singleton via
        :meth:`_ExtensionRuntime.bind_ui` (new in this sprint).

        :attr:`has_ui` remains ``False`` until the bridge wiring lands —
        the headless binding is "structurally present, semantically
        deferred" so static type checkers see the right surface but
        runtime calls fail fast with actionable errors.
        """

        runtime: _ExtensionRuntime = object.__getattribute__(self, "_runtime")
        return runtime.ui

    @property
    def session_manager(self) -> ReadonlySessionManager:
        """Pi ``sessionManager`` — read-only session manager view.

        Raises :class:`ExtensionError("invalid_state")` when no session is
        attached (Aelix backward-compat path per ADR-0022). Callers that
        need optional access should use ``ctx.is_idle()`` + try/except.
        """

        sm = object.__getattribute__(self, "_session_manager")
        if sm is None:
            raise ExtensionError(
                "invalid_state",
                "ExtensionContext.session_manager unavailable — "
                "no Session attached to AgentHarness.",
            )
        return sm

    @property
    def model_registry(self) -> ModelRegistry:
        """Pi ``modelRegistry`` — shared per-runtime model registry."""

        runtime: _ExtensionRuntime = object.__getattribute__(self, "_runtime")
        return runtime.model_registry

    @property
    def signal(self) -> Any | None:
        """Pi ``signal`` — current abort signal, or ``None`` when idle."""

        return object.__getattribute__(self, "_signal")

    def has_pending_messages(self) -> bool:
        """Pi ``hasPendingMessages`` — true when steer/follow_up queue has work."""

        return bool(object.__getattribute__(self, "_has_pending_messages")())

    def shutdown(self) -> None:
        """Pi ``shutdown`` — gracefully shut down the harness.

        Sprint 5a default raises :class:`ExtensionError("invalid_state")`;
        ADR-0042 (Sprint 5b CLI loop) supplies the real binding.
        """

        object.__getattribute__(self, "_shutdown")()

    def get_context_usage(self) -> ContextUsage | None:
        """Pi ``getContextUsage`` — last-known context window utilisation."""

        return object.__getattribute__(self, "_get_context_usage")()

    def compact(
        self,
        *,
        custom_instructions: str | None = None,
        on_complete: Callable[[Any], Any] | None = None,
        on_error: Callable[[Exception], Any] | None = None,
    ) -> None:
        """Pi ``compact(options?)`` — fire-and-forget compaction trigger.

        Default Sprint 5a binding wraps :meth:`AgentHarness.compact` via
        :func:`asyncio.create_task` so the call returns immediately. When
        no harness binding is supplied (test seam) this is a no-op.
        """

        action = object.__getattribute__(self, "_compact_action")
        action(
            custom_instructions=custom_instructions,
            on_complete=on_complete,
            on_error=on_error,
        )


# === ExtensionAPI (concrete class with @overload narrowing, D.1.2) ===


class ExtensionAPI:
    """Handle passed to extension factories.

    Mutates a bound :class:`Extension` for registrations; delegates actions
    to the shared :class:`_ExtensionRuntime`. The 35 :meth:`on` overloads
    (Sprint 6h₅a Phase 4.14 ADR-0081 added 4 extension session lifecycle
    events on top of the Sprint 5a 31-overload baseline) mirror
    :class:`~aelix_agent_core.harness.hooks.HookBus.on` so pyright narrows
    the handler signature per ``HookEventName`` literal (see D.1.2 + the
    spike in ``scripts/pyright_spike.py``).

    ADR-0019 v3: each overload exposes ``error_mode: HookErrorMode`` with
    the default ``"throw"`` matching Pi shipped behavior.
    """

    def __init__(
        self,
        extension: Extension,
        runtime: _ExtensionRuntime,
    ) -> None:
        self._extension = extension
        self._runtime = runtime

    # --- Subscription (35 overloads — Sprint 3a 16 + Sprint 5a 12 + Sprint 6h₅a 4 = 35;
    #     Sprint 6h₅a Phase 4.14 ADR-0081 added the 4 extension session lifecycle events) ---

    @overload
    def on(
        self,
        event: Literal["context"],
        handler: ContextHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["before_agent_start"],
        handler: BeforeAgentStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["tool_call"],
        handler: ToolCallHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["tool_result"],
        handler: ToolResultHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["message_end"],
        handler: MessageEndHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["agent_start"],
        handler: AgentStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["agent_end"],
        handler: AgentEndHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["turn_start"],
        handler: TurnStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["turn_end"],
        handler: TurnEndHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["message_start"],
        handler: MessageStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["message_update"],
        handler: MessageUpdateHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["tool_execution_start"],
        handler: ToolExecutionStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["tool_execution_update"],
        handler: ToolExecutionUpdateHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["tool_execution_end"],
        handler: ToolExecutionEndHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_before_compact"],
        handler: SessionBeforeCompactHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["settled"],
        handler: SettledHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    # --- Sprint 3a additions (12 new overloads) ---
    @overload
    def on(
        self,
        event: Literal["queue_update"],
        handler: QueueUpdateHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["save_point"],
        handler: SavePointHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["abort"],
        handler: AbortHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["before_provider_request"],
        handler: BeforeProviderRequestHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["before_provider_payload"],
        handler: BeforeProviderPayloadHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["after_provider_response"],
        handler: AfterProviderResponseHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_compact"],
        handler: SessionCompactHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_before_tree"],
        handler: SessionBeforeTreeHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_tree"],
        handler: SessionTreeHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["model_select"],
        handler: ModelSelectHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["thinking_level_select"],
        handler: ThinkingLevelSelectHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["resources_update"],
        handler: ResourcesUpdateHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["model_catalog_refresh"],
        handler: ModelCatalogRefreshHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["input_withdrawn"],
        handler: InputWithdrawnHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    # --- Sprint 5a (Phase 3.1) additions ---
    @overload
    def on(
        self,
        event: Literal["input"],
        handler: InputHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["user_bash"],
        handler: UserBashHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["resources_discover"],
        handler: ResourcesDiscoverHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    # --- Sprint 6h₅a (Phase 4.14, ADR-0081) additions ---
    @overload
    def on(
        self,
        event: Literal["session_start"],
        handler: SessionStartHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_before_switch"],
        handler: SessionBeforeSwitchHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_before_fork"],
        handler: SessionBeforeForkHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["session_shutdown"],
        handler: SessionShutdownHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...
    @overload
    def on(
        self,
        event: Literal["project_trust"],
        handler: ProjectTrustHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]: ...

    def on(  # pyright: ignore[reportInconsistentOverload]
        self,
        event: HookEventName,
        handler: HookHandler,
        *,
        cleanup: HookCleanup | None = None,
        error_mode: HookErrorMode = "throw",
    ) -> Callable[[], None]:
        """Subscribe ``handler`` to ``event`` on this extension.

        Returns an unsubscribe callable. Handlers are stored on the bound
        :class:`Extension` and later wired into the harness ``HookBus`` when
        the harness is constructed. The unsubscribe simply removes the entry
        from the extension's handler list — if the harness has already
        registered the handler into its bus, that registration also needs
        to be torn down (the harness does this in :meth:`dispose`).

        ADR-0019 v3: ``error_mode`` defaults to ``"throw"`` matching Pi
        shipped behavior. ``"continue"`` is an Aelix additive opt-in.

        NOTE: 35 ``@overload`` declarations above provide static narrowing
        per event name (handler param typed as ``XxxHandler`` with
        ``XxxHookEvent`` payload — Sprint 6h₅a Phase 4.14 ADR-0081 added
        4 on top of the Sprint 5a 31-overload baseline). The runtime impl
        uses the generic ``HookHandler`` signature (``HookEvent`` union)
        which pyright cannot reconcile with the narrowed overloads —
        pyright lacks the contravariance proof. The narrowing is verified
        by ``scripts/pyright_spike.py`` which exercises each overload
        against a concrete handler and asserts pyright sees the narrowed
        payload type. Suppression is scoped to ``reportInconsistentOverload`` only.

        Pi parity (P0 #7 item 2, ``loader.ts:145``): begins with
        ``runtime.assertActive()``.
        """

        self._runtime.assert_active()
        if event not in HOOK_RESULT_TYPES:
            raise KeyError(f"Unknown hook event: {event!r}")
        bucket = self._extension.handlers.setdefault(event, [])
        bucket.append(handler)
        self._extension.handler_error_modes[(event, id(handler))] = error_mode
        if cleanup is not None:
            self._extension.cleanups.append(cleanup)

        def unsubscribe() -> None:
            try:
                bucket.remove(handler)
            except ValueError:
                return
            self._extension.handler_error_modes.pop((event, id(handler)), None)

        return unsubscribe

    # --- Registration ---

    def register_tool(self, tool: AgentTool) -> None:
        """Register a tool. Last write wins within a single extension.

        Application-supplied tools (``AgentHarnessOptions.tools``) win over
        extension tools at harness assembly time per D.1.13 M-9.

        Pi parity (``loader.ts:217-225``): ``runtime.assertActive()`` (P0 #7
        item 2), store the tool on the extension, then
        ``runtime.refreshTools()`` (P0 #7 Wave 2 item 3). The refresh
        recomputes the harness tool registry and auto-activates the
        newly-registered tool on top of the previous active set. Pre-bind
        (during extension setup) ``refresh_tools`` is a NO-OP, so this call is
        safe before the harness binds the runtime.
        """

        self._runtime.assert_active()
        self._extension.tools[tool.name] = tool
        self._runtime.actions.refresh_tools()

    # Phase 1.3: CLI flag plumbing — currently registered but not wired to a parser.
    def register_flag(
        self,
        name: str,
        *,
        type: Literal["bool", "str"],
        default: bool | str | None = None,
        description: str | None = None,
    ) -> None:
        """Declare a flag and seed its runtime value with the default.

        Pi parity (P0 #7 item 1, ``loader.ts:246-255``): begins with
        ``runtime.assertActive()`` (item 2), stores the flag, then seeds
        ``runtime.flagValues`` with the default when one is supplied and the
        name is not already present
        (``if (default !== undefined && !flagValues.has(name)) ...``). The
        ``!has(name)`` guard means a second registration with a different
        default does NOT overwrite an already-set value (e.g. a CLI override
        applied via :meth:`_ExtensionRuntime.set_flag_value`).
        """

        self._runtime.assert_active()
        self._extension.flags[name] = ExtensionFlag(
            name=name,
            type=type,
            default=default,
            description=description,
        )
        if default is not None and name not in self._runtime.flag_values:
            self._runtime.flag_values[name] = default

    def get_flag(self, name: str) -> bool | str | None:
        """Return the flag's current value from the runtime flag-values dict.

        Pi parity (P0 #7 item 1, ``loader.ts:262-267``): asserts the runtime
        is active (item 2), returns ``None`` if this extension never
        registered the flag, otherwise reads the live value from
        ``runtime.flagValues`` (seeded at registration, overridable via
        :meth:`_ExtensionRuntime.set_flag_value`) — it does NOT fall back to
        the static :attr:`ExtensionFlag.default` at read time.
        """

        self._runtime.assert_active()
        if name not in self._extension.flags:
            return None
        return self._runtime.flag_values.get(name)

    def add_cleanup(self, cleanup: HookCleanup) -> Callable[[], None]:
        """Register a cleanup callable. LIFO on harness dispose.

        Aelix-additive (pi has no ``addCleanup``); guarded with
        ``assert_active`` for consistency with the pi-parity register*
        methods (P0 #7 item 2) so a stale runtime rejects registrations
        uniformly.
        """

        self._runtime.assert_active()
        self._extension.cleanups.append(cleanup)

        def unregister() -> None:
            try:
                self._extension.cleanups.remove(cleanup)
            except ValueError:
                return

        return unregister

    # --- Sprint 5a (Phase 3.1) — registration mutators (P-22) ---

    def register_command(
        self,
        name: str,
        *,
        handler: Callable[..., Any],
        description: str | None = None,
    ) -> None:
        """Register a slash-style command. Pi ``registerCommand`` (``types.ts:1142``).

        Sprint 5a stores the command on :attr:`Extension.commands`; the CLI
        loop (ADR-0042) reads it back to populate slash-command completion.

        Pi parity (P0 #7 item 2, ``loader.ts``): begins with
        ``runtime.assertActive()``.
        """

        self._runtime.assert_active()
        self._extension.commands[name] = RegisteredCommand(
            name=name,
            handler=handler,
            description=description,
            source=self._extension.name,
        )

    def register_setting(
        self,
        name: str,
        *,
        label: str,
        get_value: Callable[[], Any],
        set_value: Callable[[Any], None | Awaitable[None]],
        description: str = "",
        kind: str = "bool",
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> None:
        """Contribute a live /settings row; its owner persists the global value.

        ``kind="bool"`` (the default, ADR-0256) is a toggle: the getter answers
        ``bool`` and the setter takes one. ``kind="int"`` (#947, ADR-0325) is a
        whole number the user types: ``minimum`` and ``maximum`` are required,
        the getter answers an ``int`` and the setter is given the typed number
        brought into that range, so an owner never sees one outside it.

        Registration performs no getter/setter calls. Runtime guards prevent old
        contributions from running after reload; the TUI supports async setters.
        """
        self._runtime.assert_active()
        if not name or not label.strip() or not callable(get_value) or not callable(set_value):
            raise ValueError("A setting needs a name, label, getter and setter.")
        if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in name + label + description):
            raise ValueError("Setting metadata may not contain control characters.")
        if kind not in ("bool", "int"):
            raise ValueError("A setting's kind is 'bool' or 'int'.")
        if kind == "int":
            if type(minimum) is not int or type(maximum) is not int or minimum > maximum:
                raise ValueError("An int setting needs integer minimum <= maximum.")
        elif minimum is not None or maximum is not None:
            raise ValueError("Only an int setting takes minimum and maximum.")
        expected: type = int if kind == "int" else bool
        noun = "an int" if kind == "int" else "bool"
        # Narrowed once here: the check above held both to ``int`` for an int row.
        low, high = cast("tuple[int, int]", (minimum, maximum)) if kind == "int" else (0, 0)

        def checked_get() -> Any:
            self._runtime.assert_active()
            value = get_value()
            if type(value) is not expected:
                raise TypeError(f"A setting getter must return {noun}.")
            return value

        async def checked_set(value: Any) -> None:
            self._runtime.assert_active()
            if type(value) is not expected:
                raise TypeError(f"A setting setter needs {noun}.")
            if kind == "int":
                value = max(low, min(value, high))
            result = set_value(value)
            if inspect.isawaitable(result):
                await result
            self._runtime.assert_active()

        self._extension.settings[name] = RegisteredSetting(
            name=name,
            label=label.strip(),
            get_value=checked_get,
            set_value=checked_set,
            description=description,
            kind=kind,
            minimum=minimum,
            maximum=maximum,
        )

    def register_shortcut(
        self,
        key: str,
        *,
        handler: Callable[..., Any],
        description: str | None = None,
    ) -> None:
        """Register a keyboard shortcut. Pi ``registerShortcut`` (``types.ts:1145-1150``).

        Sprint 5a stores the shortcut on :attr:`Extension.shortcuts`; the
        TUI (Phase 5) wires the dispatch table.

        Pi parity (P0 #7 item 2, ``loader.ts``): begins with
        ``runtime.assertActive()``.
        """

        self._runtime.assert_active()
        self._extension.shortcuts[key] = ExtensionShortcut(
            key=key, handler=handler, description=description
        )

    def register_message_renderer(
        self,
        custom_type: str,
        renderer: MessageRenderer,
    ) -> None:
        """Register a custom-message renderer. Pi ``registerMessageRenderer``.

        Pi parity (P0 #7 item 2, ``loader.ts``): begins with
        ``runtime.assertActive()``.
        """

        self._runtime.assert_active()
        self._extension.message_renderers[custom_type] = renderer

    def register_provider(self, name: str, config: Any) -> None:
        """Pi ``registerProvider`` (``types.ts:1292``).

        Sprint 5a queues the registration onto
        :attr:`_ExtensionRuntime.pending_provider_registrations` so the
        Phase 4 provider adapter (ADR-0038) can flush it once
        :meth:`_ExtensionRuntime.bind_model_registry` is called.
        Until then the in-process :class:`_StubModelRegistry` also tracks
        the registration so ``ctx.model_registry`` callers see something.
        """

        from aelix_coding_agent.model_registry import ProviderConfigInput, snapshot_provider_config

        if isinstance(config, ProviderConfigInput):
            config = snapshot_provider_config(name, config)
        self._runtime.pending_provider_registrations.append((name, config))
        self._runtime.provider_owners[name] = self._extension.name
        # Best-effort fan-out to the current in-process registry so
        # ``ctx.model_registry`` callers see the registration immediately.
        # Phase 4 (ADR-0038) replays via ``_ExtensionRuntime.bind_model_registry``.
        with contextlib.suppress(Exception):
            self._runtime.model_registry.register_provider(name, config)

    def unregister_provider(self, name: str) -> None:
        """Pi ``unregisterProvider`` (``types.ts:1305``)."""

        self._runtime.pending_provider_unregistrations.append(name)
        # Also drop any matching pending registration so order is preserved.
        self._runtime.pending_provider_registrations = [
            (n, c) for n, c in self._runtime.pending_provider_registrations
            if n != name
        ]
        with contextlib.suppress(Exception):
            self._runtime.model_registry.unregister_provider(name)

    def register_login_provider(self, provider: Any) -> None:
        """Add an extension login provider to the ``/login`` method list (#77).

        ``provider`` is a :class:`aelix_coding_agent.login_registry.LoginProvider`
        (duck-typed: ``id`` / ``name`` / ``authenticate``). When the user picks it
        in ``/login``, its async ``authenticate`` handler runs a custom credential
        flow (e.g. a 'selfhosted' provider prompting for the access token its own
        console issued) and the wizard persists that credential under ``id``. Pair with
        :meth:`register_provider` so the same id resolves an adapter for turns.

        Queued for replay on every harness (re)build AND best-effort fanned out to
        the process-global registry now, so it is visible to a ``/login`` opened
        before the next rebuild (mirrors :meth:`register_provider`).
        """

        self._runtime.pending_login_provider_registrations.append(provider)
        with contextlib.suppress(Exception):
            from aelix_coding_agent.login_registry import register_login_provider

            register_login_provider(provider)

    def unregister_login_provider(self, provider_id: str) -> None:
        """Remove a previously-registered login provider by id (#77)."""

        self._runtime.pending_login_provider_unregistrations.append(provider_id)
        # Drop any matching pending registration so order is preserved.
        self._runtime.pending_login_provider_registrations = [
            p
            for p in self._runtime.pending_login_provider_registrations
            if getattr(p, "id", None) != provider_id
        ]
        with contextlib.suppress(Exception):
            from aelix_coding_agent.login_registry import unregister_login_provider

            unregister_login_provider(provider_id)

    def register_api_adapter(self, api: str, stream_fn: StreamFn) -> None:
        """Register a CUSTOM wire-protocol adapter under a custom ``api`` id (#77).

        For an endpoint the built-in ``openai-completions`` config can't express —
        e.g. a 'selfhosted' endpoint whose TLS needs your own CA bundle, the model
        baked into the URL, or non-OpenAI fields — supply a :data:`StreamFn`
        ``(Model, Context, SimpleStreamOptions) -> AsyncIterator[event]``. A
        ``Model`` whose ``api`` equals this id then routes to your stream_fn.
        The easiest stream_fn builds its client with aelix's
        ``aelix_ai.providers._openai_client.create_async_client`` (with its own
        ``http_client``) and delegates to ``OPENAI_COMPLETIONS_PROVIDER.stream_simple``
        via ``replace(opts, client=...)``, reusing all the SSE/event logic. Not a
        bare ``openai.AsyncOpenAI``: from openai 2.34 one merges
        ``OPENAI_CUSTOM_HEADERS`` from the environment over its key and refuses an
        empty key ("Missing credentials"); build it with ``"unused"`` when there
        is no key. ``stream_simple`` itself refuses a call with no key before
        sending anything ("No API key for provider: ..."), so a keyless endpoint
        passes the placeholder as the options' key too and is sent
        ``Authorization: Bearer unused``; to send no ``Authorization``, delegate
        to ``stream_openai_completions`` instead, which asks for no key, and set
        ``"Authorization": openai.Omit()`` in ``extra_headers`` from the payload
        hook (#278, ``aelix docs extension-providers``).

        CLOSE THE CLIENT YOU BUILD (#174). A stream_fn runs once per request, so a
        client built inside one is built once per turn, and the built-in adapter
        you delegate to will NOT close it: it does
        ``client = opts.client or create_async_client(...)`` and only closes what
        it created, because closing an injected client would break the injector's
        next turn. Wrap the delegation in ``try`` / ``finally`` and close it
        yourself; otherwise every turn strands a client and its connection pool
        until the cyclic collector happens to run. The method differs per SDK and
        guessing yields a silent no-op — ``AsyncOpenAI``/``AsyncAnthropic`` have no
        ``aclose`` and their ``close()`` is a coroutine, ``httpx.AsyncClient`` is
        ``aclose()`` only, and ``google.genai.Client`` needs ``client.aio.aclose()``
        (its plain ``close()`` is sync and leaves the async pool open). Worked
        example: ``aelix_coding_agent/examples/selfhosted/selfhosted.py``; prose:
        ``aelix docs extension-providers``.

        Queued + fanned out to the process-global api registry now, and REPLAYED
        on every harness (re)build via :meth:`_ExtensionRuntime.bind_api_adapters`
        — that replay is what re-applies the adapter after ``reset_api_providers()``
        wipes the registry on /reload. Pair with :meth:`register_provider` (a
        ``Model`` carrying this ``api``) and, if needed, :meth:`register_login_provider`.
        """

        self._runtime.pending_api_adapters.append((api, stream_fn))
        with contextlib.suppress(Exception):
            from aelix_ai import api_registry

            api_registry.register_provider(
                api, stream_fn, source_id=_EXTENSION_API_ADAPTER_SOURCE
            )

    def unregister_api_adapter(self, api: str) -> None:
        """Remove a previously-registered custom api adapter by id (#77)."""

        self._runtime.pending_api_adapter_unregistrations.append(api)
        self._runtime.pending_api_adapters = [
            (a, fn) for a, fn in self._runtime.pending_api_adapters if a != api
        ]
        with contextlib.suppress(Exception):
            from aelix_ai import api_registry

            api_registry.unregister_provider(api)

    # --- Sprint 5a actions — delegate to ExtensionRuntimeActions stubs (P-22) ---

    def send_message(
        self,
        message: Any,
        *,
        trigger_turn: bool = False,
        deliver_as: Literal["steer", "follow_up", "next_turn"] | None = None,
    ) -> None:
        """Pi ``sendMessage`` (``types.ts:1178-1182``). Throwing stub in Sprint 5a."""

        self._runtime.assert_active()
        self._runtime.actions.send_message(
            message, trigger_turn=trigger_turn, deliver_as=deliver_as
        )

    def send_user_message(
        self,
        content: Any,
        *,
        deliver_as: Literal["steer", "follow_up"] | None = None,
    ) -> None:
        """Pi ``sendUserMessage`` (``types.ts:1190-1192``). Throwing stub in 5a."""

        self._runtime.assert_active()
        self._runtime.actions.send_user_message(content, deliver_as=deliver_as)

    def append_entry(self, custom_type: str, data: Any = None) -> None:
        """Pi ``appendEntry`` (``types.ts:1195``): record a ``CustomEntry``.

        The entry is written to the session file but never sent to the model.
        Pick a ``custom_type`` outside the ``aelix.`` namespace, which
        first-party records use, and keep ``data`` to JSON values (lists
        rather than tuples, string keys, finite floats): a tuple comes back a
        list after a reload, and what ``json.dumps`` cannot encode is not
        stored at all (ADR-0242). The write runs in the background, so such a
        failure is logged at DEBUG, not raised here.
        """

        self._runtime.assert_active()
        self._runtime.actions.append_entry(custom_type, data)

    def set_session_name(self, name: str) -> None:
        """Pi ``setSessionName`` (``types.ts:1200``)."""

        self._runtime.assert_active()
        self._runtime.actions.set_session_name(name)

    def get_session_name(self) -> str | None:
        """Pi ``getSessionName`` (``types.ts:1203``)."""

        self._runtime.assert_active()
        return self._runtime.actions.get_session_name()

    def set_label(self, entry_id: str, label: str | None) -> None:
        """Pi ``setLabel`` (``types.ts:1206``)."""

        self._runtime.assert_active()
        self._runtime.actions.set_label(entry_id, label)

    async def exec(
        self,
        command: str,
        args: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_ms: int | None = None,
    ) -> ExecResult:
        """Pi ``exec`` (``types.ts:1209``) — direct port of ``exec.ts execCommand``.

        Sprint 5a binds this regardless of whether the harness has supplied an
        override, so an extension can shell out at setup time. The Sprint 5b CLI
        may install a richer action (signal handling / streaming output) via
        :class:`ExtensionRuntimeActions.exec`.

        CONTAINED SINCE #221. The default binding was
        ``subprocess.run(capture_output=True, timeout=…)``, and both of that
        shape's defects were measured here on ``main`` dff6b62. (1) A command
        that outran its timeout had its ROOT killed and nothing else: through
        this very method, under a real model, ``sh -c 'sleeper | cat'`` left the
        sleeper at ``ppid 1`` and still inside *aelix's own* process group
        (``code=124 killed=True``, ``survivors=1``). (2) A command that exited
        **0** after backgrounding a helper was reported as a timeout, because
        ``communicate()`` waits for pipe EOF rather than for the root — measured
        ``code=124 killed=True stdout='done\\n'`` a full second after the
        command had finished; Pi fixed the same shape in #5303/#5753.

        So the run goes through
        :func:`~aelix_ai.utils._process_tree.run_contained`: the child leads a
        SESSION of its own and a timeout ends that whole tree, not just the
        root; after the root exits the pipes are drained under an idle timer
        armed at the exit, so a backgrounded helper no longer turns a success
        into a timeout (and, ``kill_on_close=False``, survives the successful
        run exactly as it does today, **including when the turn is
        cancelled** — #230).

        WHAT THAT COSTS THE COMMAND, stated. ``stdin`` is ``DEVNULL`` — Pi's
        contract (``stdio: ["ignore", "pipe", "pipe"]``); this used to INHERIT
        the TUI's stdin. And on POSIX the child has no controlling TERMINAL, so
        a command that expects one — a prompt, a pager, an editor — fails at
        once with its own message instead of stalling until its timeout. Two
        limits on that sentence, both from the #221 review (SITE-3, DOC-3), so
        it is not read as more than it is: a command that reaches an ASKPASS
        program still gets one — ``GIT_ASKPASS``/``SSH_ASKPASS``, which VS Code
        exports unconditionally in its integrated terminal — and a dialog
        nobody answers still blocks until the timeout, exactly as before; and
        on win32 the containment is a process group and a job, not a session,
        so the child keeps our console and a prompt is still possible there.
        Pi's ``execCommand`` stays in-session; that divergence is declared
        (ADR-0235 asks for no ADR, ADR-0238's #221 amendment records it anyway).

        ESC / ^C NOW ENDS THE COMMAND, and had to be made to (#221 review
        SITE-1). This method awaits the helper on an ``asyncio.to_thread``
        WORKER, and CPython delivers a POSIX signal to the MAIN thread only, so
        :func:`run_contained`'s own interrupt ladder is reachable here for a
        ``BaseException`` raised INSIDE the worker and never for a terminal ^C.
        The session above then took the child out of the terminal's foreground
        group, so the tty's ^C stopped reaching it either way: measured on
        ``main`` dff6b62 a ^C on ``aelix -p`` ended the command in ``0.02 s``,
        while contained and WITHOUT the handle below the interrupted process
        waited out the command's whole remaining life — ``28.58 s`` of a 30 s
        child — with ``Runner.close``'s 300 s executor join and
        ``concurrent.futures.thread._python_exit``'s unbounded join as the
        ceiling. So a cancelled turn ends the TREE instead — *while the command
        is still running*: an
        :class:`~aelix_ai.utils._process_tree.AbortHandle` is handed to the
        call and fired from ``except asyncio.CancelledError``, which releases
        the worker's blocked ``wait`` and lets the command exit at once.

        A CANCELLATION LANDING ONCE THE ROOT IS REAPED — inside the post-exit
        drain — ENDS THIS CALL AND NOTHING ELSE (#230). No kill is sent, and a
        helper the command backgrounded on purpose survives the Esc exactly as
        it survives a quiet run. ONE RACE IS LEFT, narrowed not closed: a
        cancellation between the root's own exit and this call reaping it can
        still reach the helper — under a millisecond with no ``timeout_ms``,
        up to ~54 ms with one, because ``Popen._wait(timeout=)`` polls at a
        0.05 s cap. ADR-0238's amendment carries the series. Measured THROUGH
        THIS METHOD: on ``main`` a
        turn cancelled 0.5 s after the root's exit sent ``killpg(SIGKILL)`` at
        the group of a leader the call had already reaped and killed that
        helper 4/4; with #230 the kill log is empty and the helper is alive
        4/4. The caller sees the same ``CancelledError`` — never an
        ``ExecResult`` — 0.0001 s after ``cancel()`` either way.

        Output is decoded by :func:`_decode_output` — utf-8 with replacement
        plus universal newlines, on BOTH the success and the timeout path.
        Exit codes diverge from Pi deliberately and as they already did: a
        timeout is ``code=124 killed=True`` where Pi returns ``0`` with
        ``killed``, and a missing binary is ``127`` where Pi returns ``1``.
        """

        self._runtime.assert_active()
        # Sprint 5a: exec is one of the few actions that has a real Sprint-5a
        # binding regardless of harness — the spec §B table requires the
        # subprocess port to land in 5a. Sprint 5b / Phase 5 may install a
        # richer streaming variant via ``ExtensionRuntimeActions.exec``; we
        # detect that by attempting the bound action first and using its
        # ``unbound`` stub error as the signal to run the local port.
        action = self._runtime.actions.exec
        try:
            return await action(
                command, args, cwd=cwd, env=env, timeout_ms=timeout_ms
            )
        except ExtensionError as exc:
            if exc.code != "unbound":
                raise

        # Sprint 5a default — in-process subprocess port of Pi ``execCommand``.
        timeout_s: float | None = (timeout_ms / 1000) if timeout_ms else None
        env_dict = dict(os.environ)
        if env is not None:
            env_dict.update(env)
        killed = False
        # The caller's grip on a call that is about to block on another thread.
        # See "ESC / ^C NOW ENDS THE COMMAND" above: without it a cancelled turn
        # cost the command's whole remaining life (28.58 s measured).
        abort = AbortHandle()
        try:
            # ``run_contained`` is read as a MODULE GLOBAL on purpose: the
            # dispatch test patches ``api_mod.run_contained`` to assert the argv,
            # the timeout unit and the merged env without spawning anything.
            proc = await asyncio.to_thread(
                run_contained,
                [command, *args],
                timeout=timeout_s,
                cwd=cwd,
                env=env_dict,
                abort=abort,
            )
            stdout = _decode_output(proc.stdout)
            stderr = _decode_output(proc.stderr)
            code = proc.returncode
        except asyncio.CancelledError:
            # Esc, ^C, any cancelled turn. The worker itself cannot be
            # cancelled — ``to_thread``'s future is cancelled, the thread runs
            # on — but its TREE can be ended, and that kill is exactly what
            # releases the worker's ``wait`` so the command exits and the
            # executor join returns (#221 review SITE-1: 0.02 s on ``main``
            # against 28.58 s here with this line deleted).
            abort.abort()
            raise
        except subprocess.TimeoutExpired as exc:
            killed = True
            # ``ragged_tail=True`` (#239 cross-review): ``run_contained``
            # attaches everything the reader had at the deadline, so these two
            # buffers end at an arbitrary byte. The success path above chose
            # its own end and stays unclaimed.
            stdout = _decode_output(exc.stdout, ragged_tail=True)
            stderr = _decode_output(exc.stderr, ragged_tail=True)
            code = 124
        except FileNotFoundError as exc:
            stdout = ""
            stderr = str(exc)
            code = 127
        return ExecResult(stdout=stdout, stderr=stderr, code=code, killed=killed)

    def get_all_tools(self) -> list[ToolInfo]:
        """Pi ``getAllTools`` (``types.ts:1215``).

        Sprint 5a: snapshot the harness ``_tools`` list as a
        :class:`ToolInfo` view. When the harness hasn't bound this action
        the stub returns an empty list (matches Pi's "no tools yet" pre-init
        behaviour).
        """

        self._runtime.assert_active()
        try:
            return list(self._runtime.actions.get_all_tools())
        except ExtensionError as exc:
            if exc.code == "unbound":
                return []
            raise

    def get_commands(self) -> list[SlashCommandInfo]:
        """Pi ``getCommands`` (``types.ts:1221``).

        Sprint 5a returns ``[]`` — the slash-command registry binding is
        owned by ADR-0042 (Sprint 5b CLI loop).
        """

        self._runtime.assert_active()
        try:
            return list(self._runtime.actions.get_commands())
        except ExtensionError as exc:
            if exc.code == "unbound":
                return []
            raise

    async def set_model(self, model: Model) -> bool:
        """Pi ``setModel`` (``types.ts:1228``)."""

        self._runtime.assert_active()
        result = self._runtime.actions.set_model(model)
        if asyncio.iscoroutine(result):
            return bool(await result)
        return bool(result)

    def get_thinking_level(self) -> str:
        """Pi ``getThinkingLevel`` (``types.ts:1231``)."""

        self._runtime.assert_active()
        return self._runtime.actions.get_thinking_level()

    def set_thinking_level(self, level: str) -> None:
        """Pi ``setThinkingLevel`` (``types.ts:1234``).

        ``level`` is one of ``off``, ``minimal``, ``low``, ``medium``, ``high``,
        ``xhigh`` and ``max``, exactly as written. Anything else (``HIGH``, a typo, a
        value that is not a string) raises ``AgentHarnessError`` with code
        ``invalid_argument`` here, in this call, and nothing is set, fired or recorded
        (#949); pi clamps it silently instead. A level the current model does not offer
        is set, and clamped when the request is built.
        """

        self._runtime.assert_active()
        self._runtime.actions.set_thinking_level(level)

    # --- Actions (Sprint 3a baseline — delegate to runtime) ---

    def get_active_tools(self) -> list[str]:
        self._runtime.assert_active()
        return list(self._runtime.actions.get_active_tools())

    def set_active_tools(self, tool_names: list[str]) -> None:
        self._runtime.assert_active()
        self._runtime.actions.set_active_tools(list(tool_names))

    def get_system_prompt(self) -> str:
        self._runtime.assert_active()
        return self._runtime.actions.get_system_prompt()

    # --- Sprint 5a — events property (P-22 #18) ---

    @property
    def events(self) -> EventBus:
        """Pi ``events: EventBus`` — shared per-runtime event bus."""

        return self._runtime.event_bus

    # --- #722 (ADR-0293) — background jobs, on since #611 S3e (#779) ---

    def _jobs_absent(self, name: str) -> None:
        """While background jobs are off, ``name`` is not there: the interpreter's own error for it.

        A plain ``AttributeError`` with Python's own wording, so that an
        extension that probes for the feature sees exactly what it saw before
        #722 — ``hasattr`` ``False``, ``getattr(…, None)`` ``None``, and the same
        exception class and message on a call (verify S1).
        """

        from aelix_coding_agent.jobs.activation import is_active

        if not is_active():
            raise AttributeError(
                f"{type(self).__name__!r} object has no attribute {name!r}", name=name, obj=self
            )

    @property
    def jobs(self) -> Any:
        """The process's job service, for registering a kind and running its jobs.

        While background jobs are off (``jobs/activation.py``) this attribute is
        not there: reading it raises the interpreter's own ``AttributeError``,
        so ``hasattr`` and ``getattr(…, None)`` answer as they did before #722. The gate is on since #611 S3e
        (#779); off is a rollback or ``backgroundJobs.enabled: false``. The facade is bound to this extension and to this
        runtime: it refuses every call once a reload or a session change has
        invalidated the runtime. See :class:`~aelix_coding_agent.jobs.facade.JobsFacade`.
        """

        self._jobs_absent("jobs")
        self._runtime.assert_active()
        from aelix_coding_agent.jobs.activation import current_service
        from aelix_coding_agent.jobs.facade import JobsFacade

        return JobsFacade(
            current_service(),
            source=self._extension.name,
            lifetime=self._runtime.assert_active,
        )

    @property
    def post_notice(self) -> Callable[..., bool]:
        """``post_notice(notice_id, body, *, title="", brief="")``: leave the model a notice, once per ``notice_id``.

        Framed as background output. Absent (the interpreter's own
        ``AttributeError``) while background jobs are off, as :attr:`jobs` is.
        The call answers ``False`` when the id was already posted in this
        session.
        """

        self._jobs_absent("post_notice")
        return self._post_notice

    def _post_notice(self, notice_id: str, body: str, *, title: str = "", brief: str = "") -> bool:
        self._jobs_absent("post_notice")
        self._runtime.assert_active()
        from aelix_coding_agent.jobs.activation import current_service

        return current_service().post_extension_notice(
            self._extension.name, notice_id, body, title=title, brief=brief
        )

    # --- Internal helpers ---

    @property
    def extension(self) -> Extension:
        return self._extension

    @property
    def runtime(self) -> _ExtensionRuntime:
        return self._runtime


__all__ = [
    "ContextUsage",
    "EventBus",
    "ExecResult",
    "Extension",
    "ExtensionAPI",
    "ExtensionContext",
    "ExtensionError",
    "ExtensionFactory",
    "ExtensionFlag",
    "ExtensionRuntimeActions",
    "ExtensionShortcut",
    "ExtensionSourceInfo",
    "MessageRenderOptions",
    "MessageRenderer",
    "ModelRegistry",
    "ReadonlySessionManager",
    "RegisteredCommand",
    "SlashCommandInfo",
    "ToolInfo",
    "_ExtensionRuntime",
    "_StubModelRegistry",
]
