"""Pi parity: ``packages/agent/src/core/agent-session-runtime.ts:67-374``.

Sprint 6h₄b (ADR-0077, P-302~P-310) — FOUNDATION-ONLY port. The class is
fully constructible and the rebind seam (``setRebindSession`` +
``finishSessionReplacement`` + the private ``apply`` / ``teardownCurrent``
helpers) is wired and unit-tested. The four public replace APIs
(``switch_session`` / ``new_session`` / ``fork`` / ``import_from_jsonl``)
are scaffolded but raise :class:`NotImplementedError` referencing
ADR-0078 (Sprint 6h₄c wires them when the 3 DEFERRED RPC handlers move).

Architectural decision (P-302): Aelix adopts **harness-rebuild** instead
of session-swap. Pi can swap ``_session`` directly because
``AgentSession`` is a stateless wrapper; Aelix ``AgentHarness`` captures
``_state.session_id`` at ``__init__`` (``harness/core.py:846``) and binds
runtime actions / merges tools / caches session_name during construction.
The harness factory pattern preserves all of these invariants.

Sprint 6h₄c (ADR-0079) — wiring sprint. The 4 public replace APIs from
6h₄b are filled with real bodies routed through ``JsonlSessionRepo.open``
/ ``JsonlSessionRepo.create`` / ``JsonlSessionRepo.fork`` (Aelix is
persisted-only — the Pi in-memory branch at ``:303-319`` is dropped).
``import_from_jsonl`` STAYS STUBBED — no RPC wire surface today.
Constructor extends with required keyword-only ``repo: JsonlSessionRepo``
+ ``fs: FileSystem``. The Sprint 6h₄b ``_apply_for_test`` test seam is
REMOVED — 6h₄b tests migrate to drive ``switch_session`` via the real
public API. P-329 deliberate convergence: Aelix handlers MUST NOT call
rebind manually — the runtime's ``_finish_session_replacement``
auto-invokes the registered callback as single source of truth (Pi
belt-and-braces handler-side rebind at ``rpc-mode.ts:565-567``/
``:573-575``/``:585-587`` is NOT mirrored).

Sprint 6h₅a (ADR-0081, P-307/P-308/P-337 closure) — extension event Pi
parity. The 4 new Pi events (``session_start`` / ``session_before_switch``
/ ``session_before_fork`` / ``session_shutdown``) are wired end-to-end:

  - ``_emit_before_switch`` / ``_emit_before_fork`` (P-338/P-339) — real
    bodies replace the Sprint 6h₄b no-arg stubs; signatures mirror Pi
    ``agent-session-runtime.ts:115-130`` / ``:132-147``. W4 MINOR-3:
    parameters are required (no defaults) so every callsite supplies
    the Pi-shape (reason / entry_id) explicitly.
  - ``_teardown_current`` (P-340) — ORDERING CORRECTION to Pi order
    ``emit_shutdown → before_session_invalidate → dispose`` (Sprint
    6h₄b shipped the reversed order). Extension runner reference is
    captured BEFORE dispose to avoid the bus-teardown race.
  - ``dispose`` (P-341) — adds missing ``session_shutdown`` emit with
    ``reason="quit"``. W5 P-355 BLOCKING FIX: order corrected to
    EMIT → INVALIDATE → DISPOSE (matches ``_teardown_current``; the
    W2 "intentional asymmetry" §J rationale was based on a spec misread
    of Pi ``:366-373`` — Pi has no asymmetry).
  - ``switch_session`` assert-before-emit ordering (W4 MEDIUM):
    ``repo.open`` + ``assert_session_cwd_exists`` run BEFORE
    ``_emit_before_switch`` (Pi ``:186`` line-189 ordering — Pi
    asserts cwd before letting extensions cancel the swap so the
    error surfaces even when an extension would have cancelled).
  - ``previous_session_file`` snapshot (P-342) — captured BEFORE
    ``_teardown_current`` at all 3 replace sites and threaded into
    ``_finish_session_replacement`` for the ``session_start`` payload.
  - ``session_start`` emit (P-343) — fired from
    ``_finish_session_replacement`` AFTER ``rebind_session`` on the
    NEW harness's runner (the OLD bus is disposed by step 1).
  - ``assert_session_cwd_exists`` (P-337) — wired in ``switch_session``
    AFTER ``repo.open`` so the assertion checks the NEW session's cwd.
    Pi factory site (``:391``) + ``importFromJsonl`` site (``:352``)
    are deferred to Sprint 6h₅c.

Pi event line citations (W5 P-344 corrections — verified at SHA
``734e08e``): ``SessionStartEvent`` ``extensions/types.ts:513-519``,
``SessionBeforeSwitchEvent`` ``:522-526``, ``SessionBeforeForkEvent``
``:529-533``, ``SessionShutdownEvent`` ``:552-557``.
``SessionBeforeForkResult`` (P-345) ``:1015-1022``
(``cancel?, skipConversationRestore?``).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from aelix_agent_core.harness.core import TurnSeal
from aelix_agent_core.harness.hooks import SessionStartHookEvent
from aelix_agent_core.runtime._types import (
    NESTED_TRANSITION_MESSAGE,
    PI_STALENESS_MESSAGE,
    STOPPED_MESSAGE,
    AgentSessionRuntimeDiagnostic,
    HarnessFactory,
    RebuildFailedError,
    ReloadSeed,
    ReplacedSessionContext,
    RuntimeReplaceResult,
    SessionImportFileNotFoundError,
)
from aelix_agent_core.session.entries import SessionTreeEntry
from aelix_agent_core.session.fs import FileSystem
from aelix_agent_core.session.jsonl_repo import (
    JsonlSessionCreateOptions,
    JsonlSessionRepo,
)
from aelix_agent_core.session.jsonl_storage import (
    JsonlSessionStorage,
    load_jsonl_session_metadata,
)
from aelix_agent_core.session.read_only import ReadOnlySessionStorage
from aelix_agent_core.session.repo_utils import (
    ForkEntryId,
    ForkOptions,
    ForkPosition,
    fork_at_leaf,
)
from aelix_agent_core.session.session_cwd import assert_session_cwd_exists
from aelix_agent_core.session.session_lock import (
    SessionLockContention,
    SessionWriterLock,
    WriterKind,
    resolve_session_path,
    session_lock_holder,
)
from aelix_agent_core.session.storage import JsonlSessionMetadata, SessionError

if TYPE_CHECKING:
    from aelix_agent_core.harness.core import AgentHarness
    from aelix_agent_core.session.session import Session

#: What a surface answers when the file a swap targets is already owned by
#: another live process (#137, ADR-0244 D1). The kernel implements all three;
#: which of them a given surface OFFERS is the surface's call — the in-session
#: TUI prompt offers ``fork`` and ``cancel``, because turning a live writable
#: REPL into read-only chrome mid-session is a different change.
SessionContendedChoice = Literal["fork", "read_only", "cancel"]

_log = logging.getLogger(__name__)

#: #680 — seconds to wait before each retry of a Windows delete refused with
#: ``PermissionError``, about one second in all: ``session/fs.py``'s
#: ``_REPLACE_RETRY_DELAYS`` for a rename, for the same reason.
_DISCARD_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.3, 0.35)

#: #663 (ADR-0289 D7) — the transition (``AgentSessionRuntime._transition``) the
#: running code is inside, if any. A context variable, so the tasks a transition
#: starts while it runs carry it too.
_IN_TRANSITION: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "aelix_runtime_transition", default=None
)

#: #800 (ADR-0307 D3) — how long a session change or a quit waits for the outgoing
#: harness's turn to settle before it goes on in the order it had before: the first
#: abort, the four re-aborts ``abort_until_idle`` makes 2 s apart
#: (``harness/core.py`` ``_REABORTS``, ``_REABORT_GRACE_SECONDS``), and margin. Past
#: it the settle is left running (it only aborts that harness) and the teardown goes
#: on; ``harness.dispose()`` then waits as it always did (ADR-0307 K4).
SWAP_SETTLE_SECONDS = 10.0

#: The reason a sealed outgoing harness refuses a turn with, while it settles.
REPLACING_MESSAGE = "the session is being replaced"
CLOSING_MESSAGE = "the session is being closed"

#: Settles left running past :data:`SWAP_SETTLE_SECONDS`, held so that nothing
#: collects a running task and so that what one raises in the end is read.
_SETTLES: set[asyncio.Future[None]] = set()


async def _nothing_before_session_start(_harness: AgentHarness, _reason: str) -> None:
    """:meth:`AgentSessionRuntime.set_before_session_start`'s callback when none is set (#612)."""


def _settled(settle: asyncio.Future[None]) -> None:
    _SETTLES.discard(settle)
    if not settle.cancelled() and settle.exception() is not None:
        _log.debug("the outgoing harness's settle raised", exc_info=settle.exception())


@dataclass
class _Seal:
    """#800 (ADR-0307 D3) — step 0's hold on the outgoing harness, and what undoes it.

    ``previous`` is the turn gate the harness had before ``gate``, the seal; ``settle``
    settles its turn. A swap or quit interrupted before the invalidation did not
    happen: :meth:`AgentSessionRuntime._abandon` stops ``settle``, puts ``previous`` back.
    """

    harness: Any
    previous: str | None
    gate: TurnSeal | None = None
    settle: asyncio.Future[None] | None = None


async def _emit_session_shutdown_event(
    extension_runner: Any,
    reason: Literal["quit", "reload", "new", "resume", "fork"],
    target_session_file: str | None = None,
) -> bool:
    """Pi parity: ``emitSessionShutdownEvent`` (``runner.ts:177-189``).

    Sprint 6h₅a (Phase 4.14, ADR-0081, P-334). Module-private helper
    mirroring Pi's top-level export. Gates on
    ``has_handlers("session_shutdown")`` to avoid constructing the event
    payload when no extension cares. The ``extension_runner`` parameter
    is typed as :class:`Any` to avoid importing
    :class:`~aelix_agent_core.harness._extension_runner.ExtensionRunner`
    (circular import via ``harness.core``); callers pass the harness's
    ``extension_runner`` attribute.

    Returns ``True`` when the event was emitted, ``False`` when skipped
    (no handlers registered).
    """

    from aelix_agent_core.harness.hooks import SessionShutdownHookEvent

    if not extension_runner.has_handlers("session_shutdown"):
        return False
    await extension_runner.emit(
        SessionShutdownHookEvent(
            type="session_shutdown",
            reason=reason,
            target_session_file=target_session_file,
        )
    )
    return True


@dataclass(frozen=True)
class _RestorePoint:
    """What a failed rebuild puts back (#663, ADR-0289), read before the teardown.

    The harness being torn down and the session it was on, the inputs
    :meth:`AgentSessionRuntime.reload` already carried into its rebuild (flags,
    model, the active-tool filter and what the registry and the tool policy
    held), the effective tool policy itself, the thinking level, and the
    settings in memory (``SettingsManager.snapshot``; ``None`` for a manager
    without one).
    """

    harness: Any
    session: Session | None
    flag_values: Mapping[str, bool | str]
    model: Any
    active_tools: list[str] | None
    registered: frozenset[str]
    saved_off: frozenset[str]
    tool_policy: Any
    thinking_level: Any
    settings_manager: Any
    settings: Any


def _extract_user_message_text(content: Any) -> str:
    """Pi parity: ``extractUserMessageText`` (``agent-session-runtime.ts:49-58``).

    Sprint 6h₄c (ADR-0079, P-325). Module-private mirror of Pi's inline
    helper — joins the ``text`` parts of a user message ``content`` value
    that may be either a plain string or a list of content parts. Pi
    narrows on ``part.type === "text" && typeof part.text === "string"``.
    """

    if isinstance(content, str):
        return content
    parts: list[str] = []
    for part in content:
        if getattr(part, "type", None) == "text":
            text = getattr(part, "text", None)
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def _same_file(target: str | None, outgoing: str | None) -> bool:
    """#800 — ``target`` is the file the outgoing session is on, compared resolved."""

    if not target or not outgoing:
        return False
    return resolve_session_path(target) == resolve_session_path(outgoing)


class AgentSessionRuntime:
    """Pi parity: ``AgentSessionRuntime`` (``agent-session-runtime.ts:67-374``).

    The runtime owns the LIVE :class:`AgentHarness` and exposes a rebind
    seam so callers (the ``rpc_mode`` event pipe) can refresh their
    captured ``harness`` reference after a session-replacement operation.

    Sprint 6h₄b ships the FOUNDATION:
      - constructor + getters,
      - ``set_rebind_session`` / ``set_before_session_invalidate``,
      - ``_apply`` / ``_teardown_current`` / ``_finish_session_replacement``
        (private; in 6h₄b tested through ``_apply_for_test`` — REMOVED in
        6h₄c per P-331),
      - ``dispose()`` (no-op-extra; defers to harness dispose),
      - stub ``_emit_before_switch`` / ``_emit_before_fork`` (return False).

    Sprint 6h₄c (ADR-0079) — wiring sprint. The 4 public replace APIs
    (``switch_session`` / ``new_session`` / ``fork`` /
    ``import_from_jsonl``) are filled with real bodies routed through
    :class:`JsonlSessionRepo` (Aelix is persisted-only — the Pi in-memory
    branch at ``:303-319`` is dropped). ``import_from_jsonl`` STAYS
    STUBBED — no RPC wire surface today.
    """

    def __init__(
        self,
        harness: AgentHarness,
        create_harness: HarnessFactory,
        *,
        repo: JsonlSessionRepo,
        fs: FileSystem,
        diagnostics: list[AgentSessionRuntimeDiagnostic] | None = None,
        model_fallback_message: str | None = None,
    ) -> None:
        """Pi parity: constructor signature mirrors
        ``agent-session-runtime.ts:67-74`` modulo the harness-rebuild
        adaptation (P-302). Pi positional args (in order):
        ``_session`` / ``_services`` / ``createRuntime`` /
        ``_diagnostics`` / ``_modelFallbackMessage``.

        Aelix maps:
          - ``_session``  → ``harness`` (P-302 — harness wraps Session)
          - ``_services`` → folded INTO harness (extension runtime / tools)
          - ``createRuntime`` → ``create_harness`` (factory: Session -> Harness)
          - ``_diagnostics`` → ``diagnostics``
          - ``_modelFallbackMessage`` → ``model_fallback_message``

        Sprint 6h₄c (ADR-0079, P-324) — required keyword-only ``repo`` +
        ``fs`` extension. The 4 replace bodies route through
        :class:`JsonlSessionRepo`; ``repo`` and ``fs`` are explicit and
        REQUIRED (no default) so accidental omission fails LOUD at
        construction rather than silently re-raising
        :class:`NotImplementedError` inside the replace bodies.
        """

        self._harness = harness
        self._create_harness = create_harness
        self._repo = repo
        self._fs = fs
        self._diagnostics: list[AgentSessionRuntimeDiagnostic] = (
            list(diagnostics) if diagnostics else []
        )
        self._model_fallback_message = model_fallback_message
        self._rebind_session: (
            Callable[[AgentHarness, str], Awaitable[None]] | None
        ) = None
        self._before_session_invalidate: Callable[[], None] | None = None
        self._before_session_start: Callable[[AgentHarness, str], Awaitable[None]] = (
            _nothing_before_session_start
        )
        self._after_session_start: Callable[[AgentHarness, str], Awaitable[None]] | None = None
        # #137 / ADR-0244. Injected, never constructed here — the CLI takes
        # the startup lock before any runtime exists (it has to: a session
        # that is already owned may never get a harness at all) and hands it
        # over. ``None`` therefore means "this embedder does not participate
        # in session ownership", which is what tests and library callers want.
        self._writer_lock: SessionWriterLock | None = None
        self._writer_kind: WriterKind = "unknown"
        self._manages_writer_lock = False
        self._on_session_contended: (
            Callable[[str, WriterKind], Awaitable[SessionContendedChoice]] | None
        ) = None
        # #25 (ADR-0284, Codex F08) — the step :meth:`reload` was on; read when
        # it raises, so a caller can name the step that failed (#663: what runs
        # after it is :class:`RebuildFailedError`'s ``state``). ``None`` before
        # any reload.
        self._reload_phase: str | None = None
        # #663 (ADR-0289) — set when a rebuild and the restore after it both
        # failed: the torn-down harness stays installed, holding its turns, until
        # the next build succeeds (``_apply``). ``None`` otherwise.
        self._stopped: str | None = None
        # #663 (ADR-0289 D7, Codex R01) — one transition at a time
        # (:meth:`_transition`), and the marker of the one running.
        self._lifecycle = asyncio.Lock()
        self._transition_marker: object | None = None
        self.transcript_epoch = 0
        self._transcript_stale = False
        self._outgoing_writers: dict[str, tuple[JsonlSessionStorage, AgentHarness]] = {}
        self._transcript_install: Callable[[AgentHarness, bool], Awaitable[None]] | None = None
        self._transcript_retire: Callable[[], None] | None = None
        self._transcript_fence: Callable[[], None] | None = None

    # === Public getters (Pi `:79-97`) ===========================================

    @property
    def reload_phase(self) -> str | None:
        """The step the latest :meth:`reload` reached: ``teardown``, ``settings``,
        ``build``, ``tools``, ``rebind``, ``session_start``, ``resources`` or ``done``.

        Aelix-additive (#25, Codex F08). The new harness is installed when
        ``build`` ends: a reload that raised in ``build`` or before it applied
        nothing; one that raised after it runs the new harness. Since #663
        (ADR-0289) a raise in ``settings`` or ``build`` — the old harness already
        torn down — is a :class:`RebuildFailedError` saying whether the session
        was built again on its previous settings or stopped; the phase stays
        the one that failed.
        """

        return self._reload_phase

    @property
    def in_transition(self) -> bool:
        """Whether a reload or a session change is running now (#722).

        Aelix-additive. :attr:`reload_phase` names the step the LATEST reload
        reached and stays ``"done"`` (or the failed step) afterwards, so it says
        nothing about whether one is running; this does — it is true exactly
        while :meth:`_transition` holds its marker.
        """

        return self._transition_marker is not None

    async def set_transcript_observer(
        self,
        install: Callable[[AgentHarness, bool], Awaitable[None]],
        retire: Callable[[], None],
    ) -> None:
        """Keep RPC output attached to each producer until its disposal ends."""
        self._transcript_install = install
        self._transcript_retire = retire
        await self._install_transcript()

    def _set_input_observation_fence(self, fence: Callable[[], None] | None) -> None:
        self._transcript_fence = fence

    @property
    def transcript_transitioning(self) -> bool:
        return self.in_transition or isinstance(getattr(self._harness, "turns_held", None), TurnSeal)

    async def _install_transcript(self) -> None:
        if self._transcript_install is not None:
            lock = self.writer_lock
            await self._transcript_install(
                self._harness, not self._transcript_stale and lock is not None and lock.held
            )

    def _retire_transcript(self) -> None:
        if self._transcript_retire is not None:
            self._transcript_retire()

    @property
    def stopped(self) -> str | None:
        """Why this runtime refuses every turn and tool call, or ``None`` (#663).

        Aelix-additive (ADR-0289). Set when a rebuild — ``/reload``, ``/new``,
        ``/resume``, ``/fork``, ``/import`` — failed after the old harness was
        torn down AND putting the session back on the settings it was running
        with failed too: its build, or the settlement and rebind after it
        (:class:`RebuildFailedError` ``"stopped"``); and when an interruption
        (a cancel, ``KeyboardInterrupt``, ``SystemExit``) ends one after the
        teardown began. Every harness that leaves behind — the installed one
        and the torn-down one a surface may still hold — refuses every turn,
        tool call, steer and follow-up (``AgentHarness.stop``), so nothing runs
        without the gates its extensions had installed; the next build that
        succeeds clears it.
        """

        return self._stopped

    @property
    def harness(self) -> AgentHarness:
        """Aelix-additive (P-304). The LIVE :class:`AgentHarness`. Callers
        MUST re-read after a ``setRebindSession``-triggered replacement.
        """
        return self._harness

    @property
    def session(self) -> Session | None:
        """Pi parity for ``runtimeHost.session`` (``:83-85``). Read-through
        to :attr:`AgentHarness.session` (P-304).

        Sprint 6h₅d §E (P-384 / MINOR-3): migrated from the prior
        private-attribute reach on the harness's internal session slot to
        :attr:`AgentHarness.session`. The property body is unchanged —
        the public accessor returns the same underlying value — but the
        indirection keeps the runtime layer free of private reaches.
        """
        return self._harness.session

    @property
    def cwd(self) -> str | None:
        """Pi parity (``:87-89``). Reads through harness session metadata."""
        # Aelix `Session.get_metadata()` is async; expose the cached cwd
        # captured in the harness state if present, else None.
        session = self._harness.session
        if session is None:
            return None
        storage = session.get_storage()
        metadata = getattr(storage, "_metadata", None)
        return getattr(metadata, "cwd", None) if metadata is not None else None

    @property
    def diagnostics(self) -> list[AgentSessionRuntimeDiagnostic]:
        """Pi parity (``:91-93``)."""
        return list(self._diagnostics)

    @property
    def model_fallback_message(self) -> str | None:
        """Pi parity (``:95-97``)."""
        return self._model_fallback_message

    def set_model_fallback_message(self, message: str | None) -> None:
        """Record why the live harness is not on its session's model (#376).

        pi's ``apply`` takes ``modelFallbackMessage`` from each replacement's
        ``createRuntime`` result (``agent-session-runtime.ts:180-185``). Aelix's
        factory returns a harness only, so the product layer that resolved the
        model (``cli/entry.py``'s harness factory) sets it here on every build —
        ``None`` when the session's model was restored or there was none to
        restore — and a surface reads it after a swap.
        """

        self._model_fallback_message = message

    # === The seam (Pi `:99-113`) ================================================

    def set_rebind_session(
        self, cb: Callable[[AgentHarness, str], Awaitable[None]]
    ) -> None:
        """Pi parity: ``setRebindSession`` (``agent-session-runtime.ts:99-101``).

        Stores the callback invoked after every successful harness
        replacement (P-305). Pi signature: ``(session: AgentSession) =>
        Promise<void>``; Aelix passes the NEW harness PLUS the replace
        ``reason`` (issue #24 — ``"new"|"resume"|"fork"|"reload"``) so a
        surface can branch on it (e.g. the TUI preserves its visible
        transcript + ``/stats`` lifetime on ``"reload"`` but resets them on a
        session swap).
        """
        self._rebind_session = cb

    def set_before_session_invalidate(
        self, cb: Callable[[], None]
    ) -> None:
        """Pi parity: ``setBeforeSessionInvalidate`` (``:111-113``).

        Pi signature is sync (``() => void``). Aelix mirrors.
        """
        self._before_session_invalidate = cb

    def set_before_session_start(
        self, cb: Callable[[AgentHarness, str], Awaitable[None]] | None
    ) -> None:
        """Aelix-additive (#612): a callback run before every replacement's ``session_start``.

        Awaited after the rebind (:meth:`set_rebind_session`) and right before
        the ``session_start`` emit of each ``/new``, ``/fork``, ``/resume``,
        ``/import`` and ``/reload``, whether or not any handler is bound, with
        the NEW harness and the replace ``reason``. A service that serves the
        current session is handed the new one here, so what a ``session_start``
        handler asks of it is done for the session that is starting, not for
        the one that ended. The CLI's job service is the user: an extension's
        job start from ``session_start`` runs under the new session's owner on
        every replacement (#612 fix round 2; before it, the bind came after the
        handlers, and such a start was refused or owned by the ended session).
        A raising callback propagates, as :meth:`set_after_session_start`'s
        does. The startup ``session_start`` is not covered, for the same reason.
        ``None`` sets none.
        """
        self._before_session_start = cb or _nothing_before_session_start

    def set_after_session_start(
        self, cb: Callable[[AgentHarness, str], Awaitable[None]] | None
    ) -> None:
        """Aelix-additive (#367): a callback run after every replacement's ``session_start``.

        Awaited right after the ``session_start`` emit of each ``/new``,
        ``/fork``, ``/resume``, ``/import`` and ``/reload`` — whether or not any
        handler is bound — with the NEW harness and the replace ``reason``, so
        a surface can re-apply a decision a handler's ``set_model`` would
        otherwise undo before any turn runs. The CLI's late-provider hold
        (ADR-0250 §2.11) is one user; the CLI's record of the model a new
        session starts on (#413) is the other, for the rebuilds whose model is
        decided only by that hold (every other rebuild records it from the
        factory, before ``setup`` and ``session_start``). A raising callback
        propagates: it is
        the surface's own policy, not an extension's. The startup
        ``session_start`` is not covered — ``create_agent_session_runtime``
        emits it before this can be set, and its caller runs its own check
        right after.
        """
        self._after_session_start = cb

    # === Session ownership (#137, ADR-0244) — Aelix-additive ====================
    #
    # Two setters rather than ``__init__`` keywords, for the reason
    # ``set_rebind_session`` above is one: the CLI does not construct this
    # class. It calls ``create_agent_session_runtime``, whose parameter list is
    # fixed and shared with every other caller. A new required kwarg there
    # would have to be threaded through a factory that has no business knowing
    # about UI decisions, and an optional one would be silently dropped by any
    # caller that forgets it — which is exactly how an injected callback ends
    # up permanently ``None`` and every ``/resume`` refuses instead of asking.

    def set_writer_lock(
        self, lock: SessionWriterLock | None, *, writer_kind: WriterKind = "unknown"
    ) -> None:
        """Adopt the lock the CLI took on the startup session.

        The runtime becomes responsible for moving it on every session swap
        and for releasing it in :meth:`dispose`. Calling this AT ALL — even
        with ``None``, which is what a read-only viewer passes — is what
        opts this runtime into enforcing ownership; a runtime nobody calls it
        on (an embedder, a test, ``--no-session``) neither takes locks nor
        leaves sidecars behind.
        """
        self._writer_lock = lock
        self._writer_kind = writer_kind
        self._manages_writer_lock = True

    def set_on_session_contended(
        self, cb: Callable[[str], Awaitable[SessionContendedChoice]] | None
    ) -> None:
        """Install the "this file is owned — what now?" question (D1).

        The callback receives the contended session path and answers
        ``"fork"``, ``"read_only"`` or ``"cancel"``. Left unset, an in-session
        swap onto an owned file raises ``SessionError("storage", …)``, which
        is the right default for every non-interactive surface: a process that
        cannot ask must not choose data loss on the user's behalf. That is
        also what keeps RPC honest — ``rpc_mode`` never installs this, so
        ``_handle_switch_session`` turns the refusal into a structured error
        on the wire instead of painting a full-screen selector into its own
        JSONL response stream.
        """
        self._on_session_contended = None if cb is None else lambda path, _holder: cb(path)

    def set_on_session_contended_with_holder(
        self, cb: Callable[[str, WriterKind], Awaitable[SessionContendedChoice]]
    ) -> None:
        """Install a callback that also displays the current holder observation."""
        self._on_session_contended = cb

    @property
    def writer_lock(self) -> SessionWriterLock | None:
        """The lock this runtime currently holds, if any."""
        return self._writer_lock

    def _acquire_writer_lock(self, path: str) -> tuple[SessionWriterLock | None, str | None]:
        """Take the writer lock for ``path``; ``None`` when someone else owns it.

        Only ever called when :attr:`_manages_writer_lock`, so ``None`` has
        exactly one meaning here: **another live process owns the file**. A
        sidecar we cannot use at all raises instead — see
        :attr:`SessionWriterLock.error` — because telling the user their
        session is open in another terminal when the truth is a root-owned
        lock file sends them looking for a terminal that does not exist.

        The second item is the exact contended sidecar name when no lock is returned.

        Returns the CURRENT lock unchanged when ``path`` is the file we
        already hold: re-acquiring our own file is not contention, and
        releasing first in order to re-take it would open a window for a
        third terminal to slip in. Compared on the RESOLVED path, so a second
        spelling of the file we already own (a symlink, ``..``) is recognised
        as ours rather than deadlocking against our own descriptor.
        """

        current = self._writer_lock
        if (
            current is not None
            and (current.held or current.degraded)
            and current.resolved_path == resolve_session_path(path)
        ):
            return current, None
        candidate = SessionWriterLock(path, writer_kind=self._writer_kind)
        if not candidate.try_acquire():
            if candidate.error is not None:
                raise SessionError(
                    "storage",
                    f"cannot take the writer lock for {path}: {candidate.error}",
                    cause=candidate.error,
                )
            return None, candidate.lock_path
        return candidate, None

    async def _writer_lock_for_new_file(self, session: Session) -> SessionWriterLock | None:
        """The lock for a session file this process has just created.

        Brand-new files cannot be contended, so this is a move of ownership
        rather than a question. ``None`` means "no ownership to move" and
        nothing else: this runtime does not manage locks, or the new session
        has no file (in-memory storage).

        A brand-new file that IS owned is not the D1 question — it is another
        terminal's ``--continue`` having picked up the newest file by mtime
        microseconds after we published it. Review found that case folded into
        the same ``None`` as the two above, so the caller released the old
        lock, installed nothing, and carried on writing: fail-open, silent,
        into a file someone else owns. It raises now. Nothing has been torn
        down at this point, so the caller keeps the session it already owns.

        #680 — that file is then theirs and stays. A lock that cannot be taken
        at all (a directory where the sidecar goes, no permission: the raise
        :meth:`_acquire_writer_lock` makes) leaves it nobody's, so it goes, as
        the file of a swap whose build failed does: no other terminal can have
        opened it through that sidecar either.
        """

        if not self._manages_writer_lock:
            return None
        path = session.session_file
        if path is None:
            return None
        try:
            lock, _ = self._acquire_writer_lock(path)
        except BaseException:
            await self._discard_unadopted_file(path)
            raise
        if lock is None:
            raise SessionError(
                "storage",
                "the session file this process just created is already open "
                f"in another terminal: {path}",
            )
        return lock

    def _release_unadopted(self, lock: SessionWriterLock | None) -> None:
        """Drop a lock a failed swap took but never adopted.

        :meth:`_finish_session_replacement` installs the target lock the
        instant the new harness goes live, so reaching here with it still
        un-adopted means the swap died *before* that point and this process is
        still on the old session holding the old lock. Releasing is then the
        only way the kernel lock ever goes away — the object is a local, so
        after the frame unwinds nothing is left that can release it, and the
        file stays unopenable by every terminal including this one until the
        process exits. (``filelock``'s ``__del__`` is not a guarantee: the
        lock stays reachable from the traceback for as long as the exception
        is being handled.)
        """

        if lock is None or lock is self._writer_lock:
            return
        lock.release()

    async def _discard_unadopted_file(self, path: str | None) -> None:
        """#680 — the file a failed swap made goes with it.

        ``/new``, ``/fork``, ``/clone``, an ``/import`` copy and a contended
        ``/resume``'s fork each make their target file before the build; a build
        that ends "kept" or "stopped" left it behind — the newest file in the
        folder, so ``aelix -c`` opened it instead of the session the user was told
        they were still on. Removed only while this process is not running on it
        (the swap failed before its harness went live), and by the caller before
        it releases the lock it took (:meth:`_release_unadopted`), so no other
        terminal can have opened it in between. pi writes no file until the
        conversation has something in it (``session-manager.ts`` ``_persist``).

        On Windows a file just written can be held for a moment (a scanner, the
        indexer), and the delete is refused with ``PermissionError``: retried
        for about a second, as ``session/fs.py``'s ``_replace`` retries a rename.
        A delete that still fails is logged and the file stays.
        """

        if path is None:
            return
        live = self.session
        if live is not None and live.session_file == path:
            return
        delays = iter(_DISCARD_RETRY_DELAYS)
        while True:
            try:
                await self._fs.remove(path, force=True)
                return
            except Exception as exc:
                held = isinstance(exc, PermissionError) and sys.platform == "win32"
                delay = next(delays, None) if held else None
                if delay is None:
                    _log.warning(
                        "removing the session file a failed swap made raised: %s",
                        path,
                        exc_info=True,
                    )
                    return
            await asyncio.sleep(delay)

    def _install_writer_lock(self, lock: SessionWriterLock | None) -> None:
        """Adopt ``lock`` and let go of the previous one.

        Called only after a replacement has actually succeeded, so a refused
        swap keeps both the old session AND its lock — a live harness writing
        to a file it no longer owns is the defect this whole lane exists to
        remove.
        """

        previous = self._writer_lock
        if previous is not None and previous is not lock:
            previous.release()
        self._writer_lock = lock

    def _reopen_same_file(
        self,
        target: str,
        outgoing: str | None,
        lock: SessionWriterLock | None,
        open_again: Callable[[], Awaitable[Session]],
    ) -> Callable[[], Awaitable[Session]] | None:
        """#800 (ADR-0307 D3) — ``open_again`` when the swap's target is the outgoing session's file.

        The outgoing harness writes to that file in step 0 and ``dispose()``, after
        the target was opened, so the swap opens it again after the teardown.
        Only when this process may write it: a runtime that manages writer locks
        must hold ``lock`` and ``lock`` must be that file's (Codex review C-1). A
        contended target's "read only" answer has no lock and its "fork and
        continue" answer holds the fork's, so neither is ever replaced by a
        writable open of the file another writer holds. ``None`` for every other
        target.
        """

        if not _same_file(target, outgoing):
            return None
        if self._manages_writer_lock and (
            lock is None or lock.resolved_path != resolve_session_path(target)
        ):
            return None
        return open_again

    async def _resolve_contended_target(
        self,
        path: str,
        metadata: JsonlSessionMetadata,
        opened: Session,
        lock_path: str,
    ) -> tuple[Session | None, SessionWriterLock | None]:
        """Ask what to do about ``path``, which another live process owns.

        ``opened`` is the target the caller has already loaded — reading it
        was never the problem, so the read-only answer wraps that rather than
        loading the same file a second time.

        Returns ``(session, lock)``; ``(None, None)`` is "cancel", the
        caller's signal to return ``RuntimeReplaceResult(cancelled=True)``
        without touching the live session.
        """

        from aelix_agent_core.session.session import Session as _Session

        holder = session_lock_holder(lock_path)
        ask = self._on_session_contended
        if ask is None:
            raise SessionLockContention(
                f"session is already open in another terminal: {path}", holder
            )
        choice = await ask(path, holder)
        if choice == "cancel":
            return None, None
        if choice == "fork":
            # Fork the TARGET, not the live session: the user asked to carry
            # on *that* conversation. ``fork_from`` publishes the whole of it
            # into a brand-new file under the same cwd — a file nobody can be
            # holding, so its lock always succeeds. (:meth:`fork` is
            # hard-wired to ``self.session`` and would have branched the wrong
            # history here; that is the mechanism the design was missing.)
            forked = await self._repo.fork_from(metadata, metadata.cwd)
            # Same seam ``/new`` and ``/fork`` use, for the same reason: a
            # brand-new file that somehow IS owned must fail closed rather
            # than hand back a ``None`` the caller cannot tell from "no
            # ownership to move".
            return forked, await self._writer_lock_for_new_file(forked)
        # read_only — no lock at all. A shared-reader lock would exclude the
        # legitimate owner, which is the one situation this option exists for.
        return _Session(ReadOnlySessionStorage(opened.get_storage())), None

    # === Private replace seam (Pi `:115-173`) ===================================

    async def _emit_before_switch(
        self,
        reason: Literal["new", "resume"],
        target_session_file: str | None,
    ) -> bool:
        """Pi parity: ``emitBeforeSwitch`` (``agent-session-runtime.ts:115-130``).

        Sprint 6h₅a (Phase 4.14, ADR-0081, P-338) — real body replaces
        the Sprint 6h₄b P-308 stub. Gates on
        ``has_handlers("session_before_switch")`` so the payload is not
        constructed when no extension cares. Returns ``True`` when ANY
        handler returned :class:`SessionBeforeSwitchResult(cancel=True)`
        (Pi first-cancel-wins via the shared
        :func:`_reducer_session_before`).
        """

        from aelix_agent_core.harness.hooks import (
            SessionBeforeSwitchHookEvent,
            SessionBeforeSwitchResult,
        )

        runner = self._harness.extension_runner
        if not runner.has_handlers("session_before_switch"):
            return False
        result = await runner.emit(
            SessionBeforeSwitchHookEvent(
                type="session_before_switch",
                reason=reason,
                target_session_file=target_session_file,
            )
        )
        return isinstance(result, SessionBeforeSwitchResult) and result.cancel is True

    async def _emit_before_fork(
        self,
        entry_id: str,
        position: Literal["before", "at"],
    ) -> bool:
        """Pi parity: ``emitBeforeFork`` (``agent-session-runtime.ts:132-147``).

        Sprint 6h₅a (Phase 4.14, ADR-0081, P-339) — real body replaces
        the Sprint 6h₄b P-308 stub. Same first-cancel-wins semantics as
        :meth:`_emit_before_switch`.
        """

        from aelix_agent_core.harness.hooks import (
            SessionBeforeForkHookEvent,
            SessionBeforeForkResult,
        )

        runner = self._harness.extension_runner
        if not runner.has_handlers("session_before_fork"):
            return False
        result = await runner.emit(
            SessionBeforeForkHookEvent(
                type="session_before_fork",
                entry_id=entry_id,
                position=position,
            )
        )
        return isinstance(result, SessionBeforeForkResult) and result.cancel is True

    async def _seal_and_settle(self, reason: str) -> _Seal | None:
        """Step 0 of a session change or a quit (#800, ADR-0307 D3; pi ``teardownCurrent``).

        pi begins ``teardownCurrent`` and ``dispose`` with ``await
        this.session.abort()`` "so the aborted turn (including tool results) is
        persisted to the outgoing session before it is replaced". Here, when the
        outgoing harness is not idle:

        * **seal** it (:meth:`AgentHarness.hold_turns` with ``reason`` as a
          :class:`~aelix_agent_core.harness.core.TurnSeal`): from here no
          prompt and no notice turn starts on
          it, so nothing between the settle and its ``dispose()`` starts a turn
          the teardown would only abort; a ``session_shutdown`` handler's
          ``send_message(trigger_turn=True)`` is queued, as it was while the
          turn ran; a swap hands it back after the teardown (#681), a quit does not;
        * **settle** its turn — :meth:`AgentHarness.abort_until_idle`, which
          keeps the input (a resume has it) — waited for at most
          :data:`SWAP_SETTLE_SECONDS`. The first ``abort()`` awaits the
          ``abort`` hook and the queue listeners, so the wait is outside it;
          past the bound the settle is left running and the teardown goes on.

        A cancelled delegation's report is then the ``agent`` call's result in
        the outgoing session's file, and its Esc frame was drawn before
        ``session_shutdown`` ends it. Returns the seal, or ``None`` for an idle
        harness, which is left as it is. An interruption here, or later before
        the invalidation (the caller's :meth:`_abandon`), undoes the seal: the
        swap did not happen, and the harness it leaves installed must still take
        turns, once the settle has ended.
        """

        harness, handed = self._harness, self._handed_seal()  # #854: a fork settled first
        if handed is not None or getattr(harness, "phase", "idle") == "idle":
            return handed
        hold: Callable[..., None] | None = getattr(harness, "hold_turns", None)
        abort_until_idle: Callable[[], Awaitable[None]] | None = getattr(
            harness, "abort_until_idle", None
        )
        if hold is None or abort_until_idle is None:
            return None
        seal = _Seal(harness, getattr(harness, "_turn_gate", None), TurnSeal(reason))
        hold(seal.gate)
        try:
            settle = seal.settle = asyncio.ensure_future(abort_until_idle())
            _SETTLES.add(settle)
            settle.add_done_callback(_settled)
            await asyncio.wait({settle}, timeout=SWAP_SETTLE_SECONDS)
        except BaseException:
            await self._abandon(seal)
            raise
        return seal

    async def _abandon(self, seal: _Seal | None) -> None:
        """#800 (ADR-0307 D3) — undo step 0 for a swap or quit interrupted before the invalidation.

        The settle is stopped and joined first, so none of its re-aborts can
        reach a prompt the harness takes afterwards; then the turn gate the
        harness had before the seal is put back. The join is bounded by
        :data:`SWAP_SETTLE_SECONDS`; a settle still alive past it (an ``abort``
        handler that swallows its cancel) keeps the seal until it ends, and the
        gate goes back then (:func:`_unseal_when_settled`, verify round 2 F2).
        """

        if seal is None:
            return
        settle = seal.settle
        try:
            if settle is not None and not settle.done():
                settle.cancel()
                await asyncio.wait({settle}, timeout=SWAP_SETTLE_SECONDS)
        finally:
            _unseal_when_settled(seal)

    async def _teardown_current(
        self,
        reason: Literal["quit", "reload", "new", "resume", "fork"] = "quit",
        target_session_file: str | None = None,
    ) -> None:
        """Pi parity: ``teardownCurrent`` (``agent-session-runtime.ts:149-157``).

        Sprint 6h₅a (Phase 4.14, ADR-0081, P-340) — ORDERING CORRECTION
        to match Pi. The Sprint 6h₄b implementation reversed Pi's order
        (invalidate-then-dispose with NO shutdown emit). Pi order is:

          1. emit ``session_shutdown`` (extensions still see live harness
             state — last messages, current ``session_file``, etc).
          2. ``before_session_invalidate?.()`` (signals invalidation).
          3. ``await harness.dispose()`` (tears down HookBus +
             everything).

        **Race avoidance:** the ``extension_runner`` reference is
        captured at the TOP of the method BEFORE
        ``harness.dispose()`` is awaited (dispose tears down the
        HookBus → bridge becomes a no-op after).

        #800 (ADR-0307 D3) — a step 0 comes first for every reason but
        ``reload`` (which waits for idle before it gets here): pi's
        ``teardownCurrent`` begins with ``await this.session.abort()``, and
        :meth:`_seal_and_settle` seals the outgoing harness and settles its
        turn, bounded by :data:`SWAP_SETTLE_SECONDS`.
        """

        seal = await self._seal_and_settle(REPLACING_MESSAGE) if reason != "reload" else None
        # CRITICAL — capture runner BEFORE invalidate/dispose tears it
        # down. ``harness.dispose()`` clears the HookBus, after which
        # the runner bridge callables become no-ops.
        runner = self._harness.extension_runner
        try:
            await _emit_session_shutdown_event(runner, reason, target_session_file)
        except Exception:
            _log.exception("AgentSessionRuntime.session_shutdown emit raised")
        except BaseException:
            # #800 — interrupted before the invalidation (a cancel inside an
            # awaited ``session_shutdown`` handler): this harness stays
            # installed, so it takes turns again and its settle is stopped.
            await self._abandon(seal)
            raise

        # #663 (ADR-0289, Codex R02) — from here the harness is being taken
        # apart. Each step logs an ``Exception`` and goes on; an interruption
        # (``CancelledError`` — a cancelled extension command's ``ctx.reload()``,
        # ``KeyboardInterrupt``, ``SystemExit``, ``GeneratorExit``) that escapes
        # one stops the runtime before it propagates, so the half-torn-down
        # harness never runs a turn or a tool without its gates.
        try:
            # Sprint 6h₅b (Phase 4.15, ADR-0083, P-363) — invalidate the OLD
            # runner between EMIT and ``before_session_invalidate``. Pi parity
            # (``runner.ts:466-473``): handlers that fire AFTER this point
            # see ``ctx.assert_active()`` raise :class:`ExtensionError("stale")`
            # carrying the Pi verbatim message from :data:`PI_STALENESS_MESSAGE`.
            try:
                runner.invalidate(PI_STALENESS_MESSAGE)
            except Exception:
                _log.exception("AgentSessionRuntime.runner.invalidate raised")

            if self._before_session_invalidate is not None:
                try:
                    self._before_session_invalidate()
                except Exception:
                    _log.exception(
                        "AgentSessionRuntime.before_session_invalidate raised"
                    )
            try:
                await self._harness.dispose()
            except Exception:
                _log.exception("AgentSessionRuntime.harness.dispose raised")
        except BaseException:
            self._stop()
            raise
        finally:
            self._retire_transcript()

    async def _apply(
        self, new_session: Session, *, reload_seed: ReloadSeed | None = None
    ) -> None:
        """Pi parity: ``apply`` (``:159-164``).

        Pi reassigns ``this._session = newSession``; Aelix uses the
        factory to construct a NEW harness bound to ``new_session``
        (P-302/P-306). The factory is awaited so async setup (e.g.
        ``await harness.bootstrap()``) is permitted.

        ``reload_seed`` (Issue #24-FU) is passed ONLY on the reload path
        (:meth:`reload`); the /new//fork//resume/switch replace paths call the
        factory with just ``new_session``. The keyword is forwarded to the
        factory ONLY when a seed is present so single-positional factories
        (tests, ``rpc_ws``, the rpc noop) are never handed an unexpected kwarg
        — see the :data:`HarnessFactory` docstring.
        """
        if reload_seed is not None:
            new_harness = await self._create_harness(
                new_session, reload_seed=reload_seed
            )
        else:
            new_harness = await self._create_harness(new_session)
        self._harness = new_harness
        # #663 — a build that succeeded ends a stop: the gates are installed again.
        self._stopped = None

    def _restore_point(self) -> _RestorePoint:
        """#663 (ADR-0289) — what :meth:`_restore_after` puts back, read before the teardown."""

        harness = self._harness
        active = harness.state.active_tool_names
        settings_manager = harness.settings_manager
        snapshot = getattr(settings_manager, "snapshot", None)
        policy = getattr(harness, "tool_policy", None)
        return _RestorePoint(
            harness=harness,
            session=harness.session,
            # A shallow copy: it survives the dispose. pi :2384.
            flag_values=harness.extension_runner.get_flag_values(),
            # #434 — the model this session is on now (``ReloadSeed.model``).
            model=harness.current_model,
            # ``None`` => "all tools active"; a list => an explicit filter.
            active_tools=list(active) if active is not None else None,
            registered=frozenset(t.name for t in harness.state.tools),
            # #510 — what the policy kept off by setting.
            saved_off=frozenset(getattr(policy, "saved_off", frozenset())),
            # Codex R05 — the policy in force, a session's own changes to it
            # included: what a restore installs again. Immutable.
            tool_policy=policy,
            thinking_level=harness.state.thinking_level,
            settings_manager=settings_manager,
            settings=snapshot() if callable(snapshot) else None,
        )

    def _factory_takes_seed(self) -> bool:
        try:
            params = inspect.signature(self._create_harness).parameters.values()
        except (TypeError, ValueError):
            return True
        return any(
            p.name == "reload_seed" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params
        )

    def _stop(self, *also: Any) -> None:
        """#663 (ADR-0289) — fail closed on every harness a failed transition leaves behind.

        The installed one — the torn-down harness, or a restored one whose
        settlement or rebind failed (Codex R04) — and ``also``, the torn-down
        harness a surface may still hold. Its HookBus was cleared by the
        dispose, so Guardrail, Permission and every extension's ``tool_call``
        handler are gone from it. Each is stopped (``AgentHarness.stop``): its
        turns are held (every ``prompt``, ``compact``, summarising
        ``navigate_tree`` and an extension's ``trigger_turn`` is refused with
        :data:`STOPPED_MESSAGE`) and it reads ``disposed``, so every tool call,
        steer and follow-up is refused too.
        """

        self._stopped = STOPPED_MESSAGE
        self._retire_transcript()
        for harness in (self._harness, *also):
            with contextlib.suppress(Exception):
                stop = getattr(harness, "stop", None)
                if callable(stop):
                    stop(STOPPED_MESSAGE)
                else:
                    harness.hold_turns(STOPPED_MESSAGE)

    async def _restore_after(
        self, exc: Exception, *, operation: str, phase: str, point: _RestorePoint
    ) -> NoReturn:
        """#663 (ADR-0289, owner decision b) — the step between a teardown and an install raised.

        The order stays pi's: the old harness is already torn down, its hooks
        cleared. Put the settings back as the session was running with them
        (``SettingsManager.restore``), build a harness again on the session it
        was on — a ``reload``-shaped build, its seed marked ``restore`` — and
        settle it as :meth:`reload` settles its own; raise
        :class:`RebuildFailedError` ``"kept"``. When that build fails too, stop
        (:meth:`_stop`) and raise it ``"stopped"``.
        """

        # A factory that never declared ``reload_seed`` is never handed it (the
        # :data:`HarnessFactory` contract): a swap's restore is then built as
        # the swap would have built it. The seed's model is the one the session
        # ran on (Codex R06): a factory builds the restore on it exactly.
        seed = (
            ReloadSeed(flag_values=point.flag_values, model=point.model, restore=True)
            if self._factory_takes_seed()
            else None
        )
        try:
            manager, snapshot = point.settings_manager, point.settings
            restore = getattr(manager, "restore", None)
            if snapshot is not None and callable(restore):
                restore(snapshot)
            if point.session is None:
                raise RuntimeError("there is no session to rebuild")
            await self._apply(point.session, reload_seed=seed)
            await self._install_transcript()
        except Exception as again:
            self._stop(point.harness)
            raise RebuildFailedError(
                operation=operation, phase=phase, cause=exc, state="stopped", restore_error=again
            ) from exc
        except BaseException:
            self._stop(point.harness)
            raise
        # Codex R04 — "kept" only once the restored harness is settled and
        # bound: a raise in any step of that (the tool round trip, the rebind, a
        # surface's after-start callback, ``reload_resources``), a cancel
        # included, stops it and the torn-down harness a surface may still hold.
        try:
            from aelix_agent_core.session.context import build_session_context

            # A fresh harness never seeds its transcript (#122), and the swap
            # that failed would have rebuilt it.
            entries = await point.session.get_branch()
            self._harness._state.messages = list(build_session_context(entries).messages)
            self._keep_level(point)
            await self._settle_rebuilt(point, track_phase=False, exact=True)
        except Exception as again:
            self._stop(point.harness)
            raise RebuildFailedError(
                operation=operation, phase=phase, cause=exc, state="stopped", restore_error=again
            ) from exc
        except BaseException:
            self._stop(point.harness)
            raise
        raise RebuildFailedError(
            operation=operation, phase=phase, cause=exc, state="kept"
        ) from exc

    def _carry_queued(self, old: Any) -> None:
        """#681 — move what ``old`` has queued to the harness just installed."""

        new = self._harness
        has_take = callable(getattr(old, "take_queued_messages", None))
        has_adopt = callable(getattr(new, "adopt_queued_messages", None))
        if old is new or not has_take or not has_adopt:
            return
        new.adopt_queued_messages(*old.take_queued_messages())

    async def _settle_withdraw(self) -> None:
        """#684 — a turn an Esc is ending gives its input back before a swap goes on.

        RPC runs each command in a task of its own, so a ``new_session``,
        ``switch_session``, ``fork`` or ``clone`` sent right after an ``abort`` can
        start while the cancelled turn unwinds. The teardown's ``dispose`` then
        aborted it again with the default, which keeps the input (ADR-0286 §2:
        the last abort wins): no ``input_withdrawn``, and the session left behind
        ended with the cancelled prompt. Waiting here lets the Esc finish — the
        event goes out while the surfaces still listen to this harness, the leaf
        moves — before the swap reads the session (a ``/clone`` copies it) or
        takes it apart. A turn nobody asked to withdraw is not waited for: the
        teardown aborts it and keeps its input, as before. ``reload`` waits for
        idle anyway.
        """

        harness = self._harness
        if getattr(harness, "withdraw_pending", False) is True:
            await harness.wait_for_idle()

    async def _give_back_queued(self) -> None:
        """#681 — a swap gives the lines queued on the harness it replaces back, as an Esc does.

        They were answered success and would reach no model: the new session is
        another conversation, and the teardown's ``dispose`` neither delivers
        nor reports them. ``input_withdrawn`` (``prompt_withdrawn`` false) goes
        out while the surfaces still listen to this harness — the TUI puts the
        lines in the input box, RPC sends the event — before the teardown, so a
        swap that then fails has given them back too. A swap an extension
        cancelled never comes here.

        Called once more after the teardown, for what it queued on that harness
        itself; the surfaces listen to it until the rebind, the extensions'
        handlers (its hook bus is gone) no longer do.
        """

        harness = self._harness
        if callable(getattr(harness, "give_back_queued", None)):
            try:
                await harness.give_back_queued()
            except Exception:
                _log.exception("AgentSessionRuntime.give_back_queued raised")

    def _keep_level(self, point: _RestorePoint) -> None:
        """The thinking level the session ran at, on the harness a rebuild just installed.

        A reload (#679) and the build that puts a session back (#663) both run at
        it, as pi's ``/reload`` keeps its ``AgentSession`` and level: the factory
        builds from the launch inputs (``--thinking``, else ``off``), and the
        settings ``defaultThinkingLevel`` and the session's record are read at
        launch only. Clamped to the model this build runs (verify V4: a factory
        that did not keep the model). Assigned, not ``set_thinking_level``: no
        ``thinking_level_select`` for a choice nobody made, no session entry.
        """

        from aelix_ai.models import clamp_thinking_level

        level = point.thinking_level
        model = self._harness.current_model
        if level is not None:
            if model is not None:
                level = clamp_thinking_level(model, level) or level
            self._harness._state.thinking_level = level

    @contextlib.asynccontextmanager
    async def _transition(self) -> AsyncIterator[None]:
        """#663 (ADR-0289 D7, Codex R01) — one reload or session change at a time.

        :meth:`reload`, :meth:`new_session`, :meth:`switch_session`,
        :meth:`fork` and :meth:`import_from_jsonl` each run inside this, from
        their first read of the live harness through the teardown, the
        install, the writer-lock move, the settlement and — when the build
        fails — the restore or the stop. A second one waits for the first to
        end, so the harness a transition supersedes is always one it tore down
        itself, and no harness is left running beside the installed one.

        One started from inside a running one — its hook handlers, an
        extension's ``setup()`` in the factory, a surface's rebind or
        after-start callback, and the tasks those start while it runs — is
        refused with :data:`NESTED_TRANSITION_MESSAGE` (a ``RuntimeError``)
        instead of waiting for a lock its own caller holds. ``with_session``
        runs after the lock is released (:meth:`_run_with_session`).
        """

        current = _IN_TRANSITION.get()
        if current is not None and current is self._transition_marker:
            raise RuntimeError(NESTED_TRANSITION_MESSAGE)
        async with self._lifecycle:
            self.transcript_epoch += 1
            self._transcript_fence and self._transcript_fence()
            marker = object()
            self._transition_marker = marker
            token = _IN_TRANSITION.set(marker)
            try:
                yield
            finally:
                _IN_TRANSITION.reset(token)
                self._transition_marker = None

    async def _run_with_session(
        self, with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None
    ) -> None:
        """P-358 — the caller's ``with_session`` on the NEW harness, after the transition.

        Pi parity ``:172-173``: it receives a fresh :class:`ReplacedSessionContext`
        handle (:meth:`AgentHarness.create_replaced_session_context`) so it
        bypasses the OLD harness's stale guard. Sprint 6h₅b W6 (P-364 W5 MAJOR)
        threads ``self`` so the context's lifecycle methods route through this
        runtime. #663 (Codex R01/R09): run once the lifecycle lock is released —
        it is the caller's own follow-up, and a ``ctx.reload()`` or
        ``ctx.new_session()`` there is a transition of its own.
        """

        if with_session is None:
            return
        ctx = self._harness.create_replaced_session_context(runtime=self)
        await with_session(ctx)

    def _carry_session_settlement(self, point: _RestorePoint, incoming: Session) -> None:
        if self._transcript_install is None:
            return
        old = point.session.get_storage() if point.session is not None else None
        lock = self.writer_lock
        if lock is not None and isinstance(old, JsonlSessionStorage) and (
            old.settlement_pending or point.harness.phase != "idle"
        ):
            self._outgoing_writers[lock.resolved_path] = (old, point.harness)

        # A writer can settle while the runtime is bound to a different file.
        self._outgoing_writers = {
            path: (storage, harness)
            for path, (storage, harness) in self._outgoing_writers.items()
            if storage.settlement_pending or harness.phase != "idle"
        }
        path = incoming.session_file
        new = incoming.get_storage()
        if path is not None and isinstance(new, JsonlSessionStorage):
            writer = self._outgoing_writers.get(resolve_session_path(path))
            if writer is not None:
                storage, harness = writer
                new.inherit_settlement(
                    storage,
                    wait_idle=harness.wait_for_idle,
                    busy=lambda: harness.phase != "idle",
                )

    @staticmethod
    async def _replacement_branch(session: Session) -> list[SessionTreeEntry]:
        storage = session.get_storage()
        if isinstance(storage, JsonlSessionStorage) and storage.has_inherited_settlement:
            return await storage.get_path_to_root(await storage.get_leaf_id())
        return await session.get_branch()

    async def _finish_session_replacement(
        self,
        new_session: Session,
        *,
        reason: Literal["new", "resume", "fork"] = "resume",
        previous_session_file: str | None = None,
        target_session_file: str | None = None,
        setup: Callable[[Any], Awaitable[None]] | None = None,
        writer_lock: SessionWriterLock | None = None,
        reopen: Callable[[], Awaitable[Session]] | None = None,
    ) -> None:
        """Pi parity: ``finishSessionReplacement`` (``agent-session-runtime.ts:166-173``).

        ``reopen`` (#800, ADR-0307 D3) opens the target again after the
        teardown: a :meth:`switch_session` or :meth:`import_from_jsonl` to the
        file the outgoing session is on.
        ``new_session`` was opened before the teardown, and its leaf is the
        file's as it was then; opened again, what step 0 and ``dispose()`` wrote
        is on the branch it continues. It is the caller's own way of opening the
        target (:meth:`_reopen_same_file` decides when there is one); one that
        fails is logged and the swap goes on with ``new_session``, as before #800.

        ``writer_lock`` (#137, Aelix-additive) is the lock the caller took for
        ``new_session``; it is adopted immediately after ``_apply`` — see the
        comment there for why that is the only safe instant.

        Order:
          1. ``_teardown_current(reason, target_session_file)`` (Sprint
             6h₅a: emits ``session_shutdown`` FIRST per Pi, then
             ``before_session_invalidate``, then disposes OLD harness).
          2. ``_apply`` (construct NEW harness from factory). #663 (ADR-0289):
             when it raises, :meth:`_restore_after` builds the session this one
             is leaving again and raises :class:`RebuildFailedError`.
          3. Sprint 6h₅b (Phase 4.15, ADR-0083, P-359) — ``setup`` callback
             AFTER ``_apply`` BEFORE rebind. Pi parity ``:226-229``: the
             optional setup runs against the NEW harness's
             :class:`ReadonlySessionManager` while the harness is still
             un-rebound (so the caller can mutate state / inject messages
             before the wire layer captures the new reference). After
             setup, ``harness._state.messages`` is rebuilt from
             ``new_session.build_context().messages`` so any
             ``session.append_*`` calls made inside ``setup`` reflect in
             the active turn context.
          4. ``rebind_session?.(new_harness)`` (P-305 fire-and-await).
          5. Sprint 6h₅a (Phase 4.14, ADR-0081, P-343) — emit
             ``session_start`` on the NEW harness's ``extension_runner``
             (the OLD bus is disposed by step 1).
          6. Sprint 6h₅b (Phase 4.15, ADR-0083, P-358) — ``with_session``
             callback AFTER rebind + ``session_start`` emit. Pi parity
             ``:172-173``: receives the :class:`ReplacedSessionContext`
             handle built from :meth:`AgentHarness.create_replaced_session_context`
             on the NEW (post-replace) harness so the caller can run
             post-replacement work without tripping the OLD harness's
             stale guard. #663 (ADR-0289 D7): the public method runs it
             (:meth:`_run_with_session`) once its transition has ended, so
             it is not a step of this method any more.
        """

        from aelix_agent_core.harness.hooks import SessionStartHookEvent
        from aelix_agent_core.session.context import (
            build_session_context,
            resolve_resumed_thinking_level,
        )

        # #681 — what is queued on the harness this swap replaces goes back first.
        await self._give_back_queued()
        # #198 — snapshot the live thinking level BEFORE teardown, for the same
        # reason ``previous_session_file`` is snapshotted at the call sites: the
        # OLD harness is gone after ``_teardown_current`` and the factory builds
        # the NEW one from options alone, with no idea what level the user was
        # working at.
        previous_level = self._harness._state.thinking_level
        # #663 (ADR-0289) — and what a failed build puts back: the session this
        # one is leaving, with the settings it ran on; #800, whether it has a UI.
        point, ui = self._restore_point(), reopen is not None and _has_ui(self._harness)

        await self._teardown_current(reason, target_session_file)
        stale = False
        # #681 — and what the teardown queued there after that: a
        # ``session_shutdown`` handler's line, or a prompt the teardown's abort
        # cancelled before it committed (requeued for the next turn, #320).
        await self._give_back_queued()
        try:
            if reopen is not None:
                try:
                    new_session = await reopen()
                except Exception:
                    stale = True
                    _tell(  # not a WARNING, which paints over a live TUI (verify round 2 F3)
                        "aelix: opening the session file again after the teardown failed; "
                        "the swap goes on with the copy opened before it",
                        ui,
                    )
            self._carry_session_settlement(point, new_session)
            await self._apply(new_session)
        except Exception as exc:
            # The old harness is torn down and the new one was never installed:
            # the session goes back to the one it left, as a reload of it, or
            # stops. The caller's ``_release_unadopted`` drops the target's lock.
            await self._restore_after(exc, operation=reason, phase="build", point=point)
        except BaseException:
            self._stop()
            raise

        # #137 / ADR-0244 — ownership moves in the same breath as the harness,
        # and here rather than at the four call sites. ``_apply`` has just put
        # the live harness on ``new_session``; everything below this line
        # writes to it. Installing after the whole method returned — which is
        # what review found — meant that any raise below (ENOSPC on the
        # ``append_thinking_level_change`` a few lines down, a ``rebind_session``
        # that throws, ``with_session``) left this process live on the NEW
        # session while still holding the OLD file's lock, with the new lock a
        # dead local that nothing could ever release. Measured: two
        # ``FileLock``s on one path inside one process are mutually exclusive
        # under ``fcntl.flock``, so a retry of the same ``/import`` was then
        # told "open in another terminal" — about this process's own orphan.
        #
        # Before this point a raise leaves us on the OLD session, and the
        # caller's ``_release_unadopted`` drops the lock it took.
        if self._manages_writer_lock:
            self._install_writer_lock(writer_lock)

        self._transcript_stale = stale
        await self._install_transcript()

        # P-359 — setup AFTER apply, BEFORE rebind.
        if setup is not None:
            new_ctx = self._harness._make_context()
            session_manager = new_ctx.session_manager  # type: ignore[attr-defined]
            await setup(session_manager)
        # Rebuild the harness's long-lived ``_state.messages`` from the NEW
        # session's build_context on EVERY replacement (#122). Without this a
        # resume (setup=None) left ``_state.messages == []`` — a freshly built
        # harness never seeds ``initial_messages`` from its session — so
        # ``get_session_stats`` / ``_get_context_usage_safe`` read an empty
        # transcript and /context, /cost, /session, /stats all showed ZERO until
        # the next turn. It ALSO reflects any ``session.append_*`` performed inside
        # ``setup`` (the prior in-``if`` behaviour). Pi parity ``:226-229``. A
        # REPLACE assignment (idempotent; the next turn only ``extend``s the
        # delta), safe for /new + /fork too (an empty / forked session's
        # build_context yields exactly that session's message set).
        # One branch read feeds both rebuilds (``build_context`` IS
        # ``build_session_context(await get_branch())``).
        entries = await self._replacement_branch(new_session)
        session_ctx = build_session_context(entries)
        self._harness._state.messages = list(session_ctx.messages)

        # #198 — restore the thinking level the same way. Aelix rebuilds the
        # harness on a swap; pi does not (its ``AgentSession`` survives
        # ``switchSession``, ``agent-session-runtime.ts:256`` at ``pi@da840b6``),
        # which is why pi never needed this and why ``/resume`` here threw away
        # the level set in this very process. The target session's own recorded
        # level wins — including an explicit ``off``, which is a decision, not an
        # absence — and ``fallback`` carries the live level into a session that
        # has none, so resuming into any session written before #198 does not
        # snap back to ``off``. Clamped against the NEW harness's model (read
        # after ``_apply``), so an ``xhigh`` session on a ``high``-max model
        # resumes at ``high`` instead of being dropped. Assigned, not routed
        # through ``set_thinking_level``: firing ``thinking_level_select`` at
        # extensions would report a choice the user did not make, and the
        # messages rebuild above already assigns kernel state directly.
        restored_level = resolve_resumed_thinking_level(
            entries,
            self._harness.current_model,
            fallback=previous_level,
        )
        if restored_level is not None:
            self._harness._state.thinking_level = restored_level
            # A carried-forward level is RECORDED, not just assigned: otherwise
            # ``/new`` at ``medium`` produces a session whose file says ``off``
            # and the bug reproduces the next time that session is opened. Only
            # when the target had no level of its own (the fold below is the same
            # last-wins scan the helper ran) and the carried value is not the
            # kernel's unset sentinel — a fresh session at ``off`` stays clean.
            target_has_level = any(
                e.type == "thinking_level_change" for e in entries
            )
            # #137 — and not when the session we just landed on refuses
            # writes. ``_resolve_contended_target``'s read-only arm hands this
            # method a :class:`ReadOnlySessionStorage`, whose whole purpose is
            # that this process does not append to a file another terminal
            # owns; an unguarded append here would raise
            # ``SessionError("read_only")`` at the one point where the old
            # harness is already disposed and the new one is already live —
            # a half-swap. Same guard, same reason, as ``entry.py``'s
            # ``_seed_startup_state(read_only=…)`` on the startup path.
            if (
                not target_has_level
                and restored_level != "off"
                and not isinstance(
                    new_session.get_storage(), ReadOnlySessionStorage
                )
            ):
                await new_session.append_thinking_level_change(restored_level)

        if self._rebind_session is not None:
            await self._rebind_session(self._harness, reason)
        await self._before_session_start(self._harness, reason)

        # P-343 — emit session_start on the NEW harness's runner. The OLD
        # runner is disposed by step 1; reading ``_harness`` here picks up
        # the freshly constructed one.
        new_runner = self._harness.extension_runner
        if new_runner.has_handlers("session_start"):
            try:
                await new_runner.emit(
                    SessionStartHookEvent(
                        type="session_start",
                        reason=reason,
                        previous_session_file=previous_session_file,
                    )
                )
            except Exception:
                _log.exception(
                    "AgentSessionRuntime.session_start emit raised"
                )
        if self._after_session_start is not None:
            await self._after_session_start(self._harness, reason)

    # === Public replace APIs (Pi `:175-364`) — Sprint 6h₄c real bodies ========

    async def switch_session(
        self,
        path: str,
        *,
        options: dict | None = None,
        with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None = None,
    ) -> RuntimeReplaceResult:
        """Pi parity: ``switchSession`` (``agent-session-runtime.ts:175-198``).

        Sprint 6h₅a W4 MEDIUM correction (W5 audit) — Pi order at
        ``:184-189`` is:

          1. ``previousSessionFile = this.session.sessionFile`` (line 184).
          2. ``newSession = await SessionManager.open(path)`` (line 185).
          3. ``await assertSessionCwdExists(newSession, fallbackCwd, ...)``
             (line 186 — Pi asserts BEFORE letting any extension cancel).
          4. ``if (await emitBeforeSwitch(...)) { return {cancelled: true}; }``
             (line 189).
          5. ``await finishSessionReplacement(newSession, "resume", ...)``.

        W2 reversed this — emitted the cancel hook FIRST then loaded /
        asserted. Pi parity requires the cwd assertion to surface even
        when an extension would have cancelled the swap, so the error
        is observable to the caller rather than swallowed by the
        cancel short-circuit. Sprint 6h₅a W6 lifts the load + assert
        BEFORE the cancel hook to match Pi.
        """

        from aelix_agent_core.session.session_cwd import assert_session_cwd_exists

        async with self._transition():
            await self._settle_withdraw()  # #684
            # P-342 — snapshot BEFORE teardown (Pi line 184).
            previous_session_file = (
                self.session.session_file if self.session is not None else None
            )

            # Pi parity: load metadata + open + assert cwd FIRST (Pi lines 185-186).
            metadata = await load_jsonl_session_metadata(self._fs, path)

            # #137 / ADR-0244 — take ownership BEFORE the read, not after it.
            # ``repo.open`` snapshots the file's leaf into PROCESS-LOCAL state
            # (``jsonl_storage.py:949`` reparents every later append onto it), so a
            # turn the other terminal appends between our read and the moment we
            # own the file is reparented away by our next append — which is #137
            # itself, reproduced by the guard meant to prevent it. Review measured
            # it end to end ("stored: shared, A-final, B-next; replay: shared,
            # B-next"), and it is precisely the handoff
            # ``DEFAULT_ACQUIRE_TIMEOUT`` exists to absorb: the other terminal
            # releases the lock *just after* writing its last turn. Locking first
            # costs nothing — the metadata read above is a header sniff — and it
            # needs no tail re-read, because after this line nobody else may
            # append. ASKING about a contended file still happens below, after the
            # cancel hook: taking a lock is silent, putting a question in front of
            # a user an extension was about to overrule is not.
            target_lock: SessionWriterLock | None = None
            contended_path: str | None = None
            forked: str | None = None
            if self._manages_writer_lock:
                target_lock, contended_path = self._acquire_writer_lock(path)

            # From here the lock is live, so every exit path has to account for it.
            try:
                new_session = await self._repo.open(metadata)

                # P-337 — Pi ``session-cwd.ts:1-59``. Run AFTER ``repo.open`` so
                # ``new_session.session_file`` is populated; pass
                # ``fallback_cwd=self.cwd`` for actionable diagnostic context.
                await assert_session_cwd_exists(
                    new_session, fallback_cwd=self.cwd, fs=self._fs
                )

                # Pi parity: emit cancel hook SECOND (Pi line 189).
                if await self._emit_before_switch(
                    reason="resume", target_session_file=path
                ):
                    self._release_unadopted(target_lock)
                    return RuntimeReplaceResult(cancelled=True)

                # The contended question is the only step here that can change
                # WHICH session we end up on — a "fork and continue" answer swaps
                # in a different file — so the target path is re-read from the
                # session we actually landed on. Handing the ORIGINAL path to
                # ``_finish_session_replacement`` told every ``session_shutdown``
                # handler this process had switched to the file it deliberately
                # did not switch to, the one the other terminal still owns.
                target_session_file = path
                if contended_path is not None:
                    resolved, target_lock = await self._resolve_contended_target(
                        path, metadata, new_session, contended_path
                    )
                    if resolved is None:
                        return RuntimeReplaceResult(cancelled=True)
                    new_session = resolved
                    target_session_file = new_session.session_file or path
                    # #680 — "fork and continue" made this file; the read-only
                    # answer opened the other terminal's, which is not ours.
                    if target_session_file != path:
                        forked = target_session_file

                async def open_again() -> Session:
                    return await self._repo.open(
                        await load_jsonl_session_metadata(self._fs, path)
                    )

                await self._finish_session_replacement(
                    new_session,
                    reason="resume",
                    previous_session_file=previous_session_file,
                    target_session_file=target_session_file,
                    writer_lock=target_lock,
                    # #800 (ADR-0307 D3) — the file this session is on, opened
                    # again after the teardown, which writes to it: only the
                    # writable open under this process's lock, never a read-only
                    # or forked answer (``_reopen_same_file``).
                    reopen=self._reopen_same_file(
                        path, previous_session_file, target_lock, open_again
                    ),
                )
            except BaseException:
                # The swap never adopted the lock, so this process is still on the
                # old session and the target's kernel lock has no owner left.
                try:
                    await self._discard_unadopted_file(forked)
                finally:
                    self._release_unadopted(target_lock)
                raise
        await self._run_with_session(with_session)
        return RuntimeReplaceResult(cancelled=False)

    async def new_session(
        self,
        *,
        parent_session: str | None = None,
        setup: Callable[[Any], Awaitable[None]] | None = None,
        with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None = None,
    ) -> RuntimeReplaceResult:
        """Pi parity: ``newSession`` (``agent-session-runtime.ts:200-232``).

        Sprint 6h₄c (ADR-0079, P-325 / P-330) — real body. Replaces the
        Sprint 6d stub in ``rpc_mode.py`` which rejected
        ``parent_session`` with an :class:`RpcErrorResponse`. Pi waveform:
          1. ``emit_before_switch()`` → bail if cancelled.
          2. ``repo.create(JsonlSessionCreateOptions(cwd=current_cwd,
             parent_session_path=parent_session))`` builds a fresh session
             under the current cwd, lineage-linked to ``parent_session``
             if supplied (Pi parity ``:213-215``).
          3. ``_finish_session_replacement(new_session)``.
          4. Return ``RuntimeReplaceResult(cancelled=False)``.

        Sprint 6h₅b (Phase 4.15, ADR-0083, P-358/P-359) — Pi's optional
        ``setup`` (``:226-229``) and ``with_session`` (``:172-173``)
        2-stage callbacks land here. ``setup`` runs AFTER ``_apply``
        BEFORE rebind so the caller can mutate the NEW session before
        the wire layer captures the new harness; ``with_session`` runs
        AFTER rebind + ``session_start`` emit and receives the
        :class:`ReplacedSessionContext` handle from
        :meth:`AgentHarness.create_replaced_session_context`.

        Aelix-additive simplification: Pi takes an options dict
        (``{parentSession?, setup?, withSession?}``); Aelix exposes the
        three as keyword-only parameters for tighter pyright narrowing.
        """

        async with self._transition():
            await self._settle_withdraw()  # #684
            if await self._emit_before_switch(
                reason="new", target_session_file=None
            ):
                return RuntimeReplaceResult(cancelled=True)
            cwd = self.cwd
            if cwd is None:
                raise RuntimeError(
                    "new_session requires the current harness session to have a cwd"
                )

            # P-342 — snapshot BEFORE teardown.
            previous_session_file = (
                self.session.session_file if self.session is not None else None
            )

            new_session = await self._repo.create(
                JsonlSessionCreateOptions(
                    cwd=cwd, parent_session_path=parent_session
                )
            )
            # #137 — a file that has just been published cannot be contended, so
            # this never prompts; what it DOES do is move ownership, so the
            # session this terminal just walked away from becomes openable by
            # another one.
            new_lock = await self._writer_lock_for_new_file(new_session)
            try:
                await self._finish_session_replacement(
                    new_session,
                    reason="new",
                    previous_session_file=previous_session_file,
                    target_session_file=None,
                    setup=setup,
                    writer_lock=new_lock,
                )
            except BaseException:
                try:
                    await self._discard_unadopted_file(new_session.session_file)
                finally:
                    self._release_unadopted(new_lock)
                raise
        await self._run_with_session(with_session)
        return RuntimeReplaceResult(cancelled=False)

    async def reload(self) -> RuntimeReplaceResult:
        """Issue #24 (ADR-pending) — full hot-reload round-trip via the P-302
        factory rebuild. The moat keystone (#53): "agent writes
        ``.aelix/extensions/foo.py`` -> ``/reload`` -> ``/foo`` works, no restart".

        pi parity: ``AgentSession.reload`` (``agent-session.ts:2382-2413``). The
        harness CANNOT rebuild itself — it holds no ``_create_harness`` reference
        (its ``runtime`` property is the ``_ExtensionRuntime`` bridge, not this
        :class:`AgentSessionRuntime`). So reload is a runtime-level sibling of
        :meth:`new_session` / :meth:`fork` that re-runs the factory over the SAME
        :class:`Session` — :meth:`_apply` fuses pi's step 6 (``_resourceLoader.reload``
        re-discovers on-disk extensions) and step 7 (``_buildRuntime`` rebuilds the
        runtime + tool registry + HookBus) into one await, so a newly-written
        extension file is picked up and its handlers/commands/tools go live with NO
        process restart.

        Order (pi ``:2382-2413``), reusing :meth:`_teardown_current` / :meth:`_apply`:
          1. ``wait_for_idle`` — no mid-turn swap.
          2. snapshot ``previous_flag_values`` + the LIVE active-tool filter + the
             shared SettingsManager from the OLD runner BEFORE teardown.
          3. ``_teardown_current("reload")`` FIRST (pi :2385) — emits
             ``session_shutdown(reload)`` (handlers still see OLD settings),
             invalidates the OLD runner (captured ctx goes stale), disposes the OLD
             harness.
          4. ``settings_manager.reload()`` AFTER the shutdown emit, BEFORE the
             rebuild (pi :2386). aelix does NOT ``reset_api_providers()`` (clear-only
             with no re-register would brick streaming — see the step-4 note).
          5. ``_apply(session, reload_seed=ReloadSeed(flag_values=...))`` — factory
             re-discovers + rebuilds (pi :2391+:2393); the seed pre-seeds the fresh
             runtime's ``flag_values`` BEFORE each ``setup()`` re-runs (#24-FU),
             and carries the model the session is on, which the build runs on
             (#679); the thinking level it ran at is put back right after
             (:meth:`_keep_level`) — pi's reload touches neither.
             When step 4 or 5 raises (#663, ADR-0289), :meth:`_restore_after`
             builds the session again on the settings it was running with and
             raises :class:`RebuildFailedError` — ``"kept"``, or ``"stopped"``
             when that build fails too (:attr:`stopped`).
          6. ACTIVE-TOOL ROUND-TRIP — restore the pre-teardown active-tool filter,
             unioned with the rebuilt extension tools (pi ``reload`` passes
             ``includeAllExtensionTools: true``), intersected with the fresh registry
             so a removed extension's tools drop out cleanly (#24-FU).
          7. FLAG ROUND-TRIP (belt-and-braces) — the ReloadSeed already made the
             end-state correct (setup() read the restored value, closing the earlier
             aelix divergence where it read the DEFAULT — ADR-0177); this overwrite is
             kept as defense for a factory that ignores the seed.
          8. ``_rebind_session(harness, "reload")`` — swap subscribers / UI / command
             context onto the new harness (the TUI skips its transcript reset on reload).
          9. emit ``session_start(reload)`` on the NEW runner (gated on handlers).
         10. ``reload_resources()`` (= pi ``extendResourcesFromExtensions("reload")``).

        Reuses the SAME ``Session`` (no ``repo.create``/``fork``), so message history
        and lineage are preserved. Returns :class:`RuntimeReplaceResult` for symmetry
        with the other replace APIs; reload never cancels (no before-switch veto).
        #663 (ADR-0289 D7): the whole of it is one transition (:meth:`_transition`)
        — a second reload or session change waits for it to end, and one started
        from inside it is refused.
        """

        async with self._transition():
            session = self._harness.session
            if session is None:
                raise RuntimeError(
                    "reload requires the current harness to have a session"
                )

            # 1. No mid-turn swap. ``dispose`` (step 4) also aborts+drains a live
            #    turn, but assert idle first so reload is a clean, serialized op.
            await self._harness.wait_for_idle()
            self._reload_phase = "teardown"

            # 2. Snapshot BEFORE teardown what the rebuild carries over — the flag
            #    values (pi :2384), the model (#434, ``ReloadSeed.model``), the LIVE
            #    active-tool filter (#24-FU), the registry (#25 review R04) and the
            #    policy's saved-off set (#510) — and, for a rebuild that fails, the
            #    settings in memory (#663).
            point = self._restore_point()
            settings_manager = point.settings_manager

            # 3. Teardown FIRST (pi :2385): emit session_shutdown(reload) — so its
            #    handlers still observe the OLD settings — then invalidate the old runner
            #    and dispose the OLD harness.
            await self._teardown_current("reload", None)

            # 4. Reload settings AFTER the shutdown emit, BEFORE the rebuild (pi :2386),
            #    so the fresh harness re-resolves its model against the new settings.
            #    NOTE (adversarial-review HIGH): aelix deliberately does NOT call
            #    ``reset_api_providers()`` here. That helper is CLEAR-ONLY — it empties
            #    the process-global ``_PROVIDERS`` streaming-dispatch table with NO
            #    re-register — and the factory rebuild never re-runs
            #    ``register_providers()``, so clearing it would brick ALL model access
            #    until a process restart (defeating the #53 moat). ``_PROVIDERS`` is a
            #    stateless api→adapter dispatch table, unchanged across a reload, and
            #    /new /fork /resume rebuild the harness without touching it either;
            #    credential/setting changes are picked up via ``settings_manager.reload()``
            #    + the rebuilt harness's per-stream ``get_api_key_and_headers`` resolve.
            #
            # 5. Rebuild via the factory over the SAME session — re-discovers on-disk
            #    extensions, fresh _ExtensionRuntime + HookBus + tool registry. The
            #    ReloadSeed (#24-FU) pre-seeds the fresh runtime's ``flag_values``
            #    BEFORE each extension's ``setup()`` re-runs, so a ``setup()`` that
            #    branches on a flag reads the user's restored value — mirroring pi
            #    ``_buildRuntime`` which seeds ``runtime.flagValues`` before the new
            #    ``ExtensionRunner`` (register_flag's ``name not in flag_values`` guard
            #    then skips the default).
            #
            #    #663 (ADR-0289) — either step raising leaves no harness with hooks:
            #    the old one is torn down and the new one never installed. The session
            #    is built again on the settings it was running with, or stops.
            try:
                self._reload_phase = "settings"
                if settings_manager is not None:
                    await settings_manager.reload()
                self._reload_phase = "build"
                await self._apply(
                    session,
                    reload_seed=ReloadSeed(flag_values=point.flag_values, model=point.model),
                )
                await self._install_transcript()
            except Exception as exc:
                await self._restore_after(
                    exc, operation="reload", phase=self._reload_phase, point=point
                )
            except BaseException:
                self._stop()
                raise
            # #679 — at the level it ran at, on the model it ran on (the seed).
            self._keep_level(point)
            await self._settle_rebuilt(point, track_phase=True)
            self._reload_phase = "done"
            return RuntimeReplaceResult(cancelled=False)

    async def _settle_rebuilt(
        self, point: _RestorePoint, *, track_phase: bool, exact: bool = False
    ) -> None:
        """Steps 6-10 of :meth:`reload` on the harness :meth:`_apply` just installed.

        Shared with the build that puts a session back after a failed rebuild
        (#663, :meth:`_restore_after`), which passes ``track_phase=False`` so
        :attr:`reload_phase` keeps naming the step that failed, and ``exact``
        (Codex R05): step 6 then installs the tool policy and the active set
        the session ran with as they were, instead of a reload's union.
        """

        from aelix_agent_core.harness.hooks import SessionStartHookEvent

        # #681 — the lines queued on the harness this replaced come with it, as
        # pi's reload keeps its session and its queue: a steer or follow-up
        # answered success, and a ``send_message`` for the next turn. First, so
        # a raise in any later step leaves them on the harness that is installed.
        self._carry_queued(point.harness)
        if track_phase:
            self._reload_phase = "tools"
        active_before = point.active_tools

        # 6. ACTIVE-TOOL ROUND-TRIP (#24-FU), under the REBUILT policy (#510).
        #    Restore the user's pre-reload active filter over the rebuilt
        #    registry, unioned with the current extension tools — pi ``reload``
        #    passes ``includeAllExtensionTools: true`` so a just-written
        #    extension's tool is usable (the #53 moat) — and with the tools the
        #    reloaded ``defaultTools`` no longer turns off. Names the rebuilt
        #    registry lacks (a REMOVED extension's) drop out, and the factory
        #    installed a fresh policy, so the commit clamps the union: under
        #    ``--no-tools`` nothing comes back (M1), under ``--tools`` only what
        #    it names (owner decision 1 ends ADR-0179's union for that flag),
        #    and a saved-off or excluded tool stays off. A ``None`` snapshot
        #    ("all tools were active") restores every tool the policy allows.
        rebuilt = self._harness
        policy_now = getattr(rebuilt, "tool_policy", None)
        newly_on = [
            name
            for name in sorted(point.saved_off)
            if policy_now is not None and name not in policy_now.saved_off
        ]
        restore = getattr(rebuilt, "restore_active_tools", None)
        if exact:
            # #663 (Codex R05) — the restore puts back what ran, not what a
            # reload would pick: the active set as it was and the policy in
            # force with it (a session's own turning on of a saved-off tool
            # included). No extension, newly-on or newly-registered union.
            if callable(restore):
                if point.tool_policy is not None:
                    restore(active_before, policy=point.tool_policy)
                else:
                    restore(active_before)
            else:
                await rebuilt.set_active_tools(
                    active_before
                    if active_before is not None
                    else [t.name for t in rebuilt.state.tools]
                )
        elif active_before is None:
            if callable(restore):
                restore(None)
            elif rebuilt.state.active_tool_names is not None:
                await rebuilt.set_active_tools([t.name for t in rebuilt.state.tools])
        else:
            current_set = {t.name for t in rebuilt.state.tools}
            ext_names = [
                name
                for ext in rebuilt.extension_runner.extensions
                for name in ext.tools
            ]
            # #25 (review R04): the tools this rebuild registers that the old
            # registry did not hold — re-exposed MCP wrappers above all (an
            # extension turned off, then on again, hid and then returned its
            # server's tools). Without this an explicit filter left them
            # registered and inactive. The policy clamps them like the rest.
            newly_registered = [
                t.name for t in rebuilt.state.tools if t.name not in point.registered
            ]
            # (active_before ∩ current) ∪ (ext ∩ current) ∪ newly-on ∪
            # newly-registered, order-preserving and fully de-duplicated with
            # ONE running ``seen`` — mirrors pi ``_refreshToolRegistry``'s
            # ``[...activeToolNames].filter(...)`` + push-ext + ``new Set(...)``.
            target_active: list[str] = []
            seen: set[str] = set()
            for name in (*active_before, *ext_names, *newly_on, *newly_registered):
                if name in current_set and name not in seen:
                    seen.add(name)
                    target_active.append(name)
            if callable(restore):
                restore(target_active)
            else:
                await rebuilt.set_active_tools(target_active)

        # 7. FLAG ROUND-TRIP (belt-and-braces). The ReloadSeed already pre-seeded
        #    the fresh runtime's flag_values before ``setup()`` re-ran (#24-FU), so
        #    the end-state is already correct; this post-``_apply`` overwrite is
        #    kept as defense for any factory that ignores ``reload_seed``. Runs
        #    AFTER ``_apply`` and BEFORE the session_start emit so a handler
        #    reacting to session_start/reload reads the restored state.
        new_runner = self._harness.extension_runner
        for name, value in point.flag_values.items():
            new_runner.set_flag_value(name, value)

        # 8. Swap subscribers / UI / command context onto the NEW harness. The TUI
        #    rebind skips its session-swap-only transcript + /stats resets on "reload".
        if track_phase:
            self._reload_phase = "rebind"
        if self._rebind_session is not None:
            await self._rebind_session(self._harness, "reload")
        if track_phase:
            self._reload_phase = "session_start"
        await self._before_session_start(self._harness, "reload")

        # 9. session_start(reload) on the NEW runner (gated on handlers; the OLD bus
        #    was disposed in step 4). pi :2407.
        if new_runner.has_handlers("session_start"):
            try:
                await new_runner.emit(
                    SessionStartHookEvent(type="session_start", reason="reload")
                )
            except Exception:
                _log.exception(
                    "AgentSessionRuntime.reload session_start emit raised"
                )
        if self._after_session_start is not None:
            await self._after_session_start(self._harness, "reload")

        # 10. resources re-discover (= pi ``extendResourcesFromExtensions("reload")``,
        #    :2411). Re-emits the resources_discover hook on the rebuilt harness.
        if track_phase:
            self._reload_phase = "resources"
        await self._harness.reload_resources()

    #: #854 — the seal :meth:`fork` put up before its copy, for its teardown to take.
    _copy_seal: _Seal | None = None

    def _handed_seal(self) -> _Seal | None:
        """#854 (ADR-0307 D3) — the seal :meth:`fork` handed its teardown, taken once.

        :meth:`fork` seals and settles the outgoing harness before it copies the
        branch, so the copy holds what the settle wrote; its teardown's step 0
        (:meth:`_seal_and_settle`) then takes that seal instead of sealing again: a
        settle past its bound is not waited for a second time, and an interruption
        in ``session_shutdown`` undoes it (:meth:`_abandon`).

        Only the fork's own transition takes it (``_IN_TRANSITION`` is its marker):
        a :meth:`dispose` — which runs outside the transition lock — that came while
        the fork waited between the hand-off and its teardown seals on its own and
        leaves the fork's seal up. In round 1 that quit took the seal, and a
        quit then cancelled in ``session_shutdown`` undid it: the outgoing harness
        took prompts while the fork was still running (Codex review C3).
        """

        seal = self._copy_seal
        marker = self._transition_marker
        if seal is None or marker is None or _IN_TRANSITION.get() is not marker:
            return None
        self._copy_seal = None
        return seal

    async def fork(
        self,
        entry_id: str,
        *,
        position: ForkPosition = "before",
        with_session: Callable[[ReplacedSessionContext], Awaitable[None]] | None = None,
    ) -> RuntimeReplaceResult:
        """Pi parity: ``fork`` (``agent-session-runtime.ts:234-320``).

        Sprint 6h₄c (ADR-0079, P-325) — real body. Pi has 3 branches
        (top + persisted + in-memory). Aelix is persisted-only — the
        in-memory branch (``:303-319``) is dropped (P-325 SYNTHESIS).
        The remaining waveform:
          1. ``emit_before_fork()`` → bail if cancelled.
          2. Resolve ``selected_entry`` via ``session.get_entry(entry_id)``;
             raise :class:`ValueError("Invalid entry ID for forking")` if
             missing (Pi parity ``:247``).
          3. Resolve ``target_leaf_id`` + optional ``selected_text``:
             - ``position=="at"`` → ``target_leaf_id = selected_entry.id``,
               ``selected_text = None``.
             - ``position=="before"`` → require ``selected_entry`` is a
               user message; ``target_leaf_id =
               fork_at_leaf(selected_entry.parent_id)``,
               ``selected_text = _extract_user_message_text(...)``.
               The first entry in a file has no parent, and a bare ``None``
               there reaches :func:`get_entries_to_fork` as "copy the whole
               session" — so forking before the first user message used to
               reproduce the session instead of starting an empty one
               (#300). :func:`fork_at_leaf` maps that ``None`` to
               :data:`FORK_FROM_ROOT`, which is the empty branch.
          4. Resolve current session metadata for ``ForkOptions.cwd`` +
             ``parent_session_path``.
          5. ``new_session = await repo.fork(source_metadata,
             ForkOptions(cwd, entry_id=target_leaf_id, position="at",
             parent_session_path=current_session_path))``. ``position="at"``
             is correct because P-325 pre-computed the effective leaf via
             the Pi user-message walk above — passing it to ``ForkOptions``
             as ``"at"`` mirrors Pi's ``createBranchedSession(targetLeafId)``
             call at ``:285/:289/:307``.
          6. ``_finish_session_replacement(new_session)``.
          7. Return ``RuntimeReplaceResult(cancelled=False,
             selected_text=selected_text)``.

        #854 (ADR-0307 D3, K3) — between 3 and 4 the outgoing harness is sealed and
        its turn settled (:meth:`_seal_and_settle`), after the veto and the entry's
        checks, so a vetoed or refused fork touches no turn, and before the copy, so
        a cancelled delegation's report, the ``agent`` call's result, is in it; the
        steer and follow-up lines queued on that turn come back on ``input_withdrawn``
        just before (:meth:`_give_back_queued`), so a copy that then fails has given
        them back too. A copy ``at`` the leaf the session had when the fork began is
        taken at the leaf the settle left (the result is written under that leaf); any
        other entry is copied where it is. The teardown takes the seal
        (:meth:`_handed_seal`); a copy that fails before it puts the gate back
        (:meth:`_abandon`) with the turn already settled. pi copies before its ``teardownCurrent`` aborts
        (``agent-session-runtime.ts`` ``fork``, ``origin/main`` ``780bf31f``): a
        divergence, the lead's call (2026-11-22).
        """

        async with self._transition():
            await self._settle_withdraw()  # #684 — before the fork reads the session
            if await self._emit_before_fork(
                entry_id=entry_id, position=position
            ):
                return RuntimeReplaceResult(cancelled=True)

            if self.session is None:
                raise RuntimeError("fork requires an active session")

            selected_entry = await self.session.get_entry(entry_id)
            if selected_entry is None:
                raise ValueError("Invalid entry ID for forking")

            selected_text: str | None = None
            # #854 — the leaf the settle below may extend; read only when there is a turn.
            busy = getattr(self._harness, "phase", "idle") != "idle"
            leaf_before = await self.session.get_leaf_id() if busy and position == "at" else None
            if position == "at":
                target_leaf_id: ForkEntryId = selected_entry.id
            else:
                # position == "before"
                if (
                    selected_entry.type != "message"
                    or selected_entry.message.role != "user"  # type: ignore[union-attr]
                ):
                    raise ValueError("Invalid entry ID for forking")
                # `fork_at_leaf`, not the raw `parent_id`: the first entry in a
                # file has none, and `entry_id=None` means "copy the whole
                # source session" downstream (#300).
                target_leaf_id = fork_at_leaf(selected_entry.parent_id)
                selected_text = _extract_user_message_text(
                    selected_entry.message.content  # type: ignore[union-attr]
                )

            # #854 — the turn settles into the session before the copy reads it. The
            # lines queued on it go back first, as a swap gives them (#681): the
            # settle's abort clears the queues (fix round 1, verify F1, Codex C1).
            if getattr(self._harness, "phase", "idle") != "idle":
                await self._give_back_queued()
            seal = await self._seal_and_settle(REPLACING_MESSAGE)
            try:
                if leaf_before is not None and target_leaf_id == leaf_before:
                    target_leaf_id = await self.session.get_leaf_id() or target_leaf_id
                # P-342 — snapshot BEFORE teardown / get_metadata so the value
                # comes from the OLD session.
                previous_session_file = self.session.session_file

                metadata = await self.session.get_metadata()
                new_session = await self._repo.fork(
                    source=metadata,
                    options=ForkOptions(
                        cwd=metadata.cwd,
                        entry_id=target_leaf_id,
                        position="at",
                        parent_session_path=metadata.path,
                    ),
                )
                # #137 — same as ``new_session``: the fork is a fresh file, so this
                # cannot contend, but the lock must follow us onto it and off the
                # file we forked away from.
                new_lock = await self._writer_lock_for_new_file(new_session)
            except BaseException:
                await self._abandon(seal)
                raise
            self._copy_seal = seal
            try:
                await self._finish_session_replacement(
                    new_session,
                    reason="fork",
                    previous_session_file=previous_session_file,
                    target_session_file=None,  # Pi fork has no targetSessionFile
                    writer_lock=new_lock,
                )
            except BaseException:
                try:
                    if self._copy_seal is seal:  # the teardown did not take it
                        self._copy_seal = None
                        await self._abandon(seal)
                    await self._discard_unadopted_file(new_session.session_file)
                finally:
                    self._release_unadopted(new_lock)
                raise
            finally:
                self._copy_seal = None
        await self._run_with_session(with_session)
        return RuntimeReplaceResult(
            cancelled=False, selected_text=selected_text
        )

    async def import_from_jsonl(
        self,
        path: str,
        *,
        cwd: str | None = None,
    ) -> RuntimeReplaceResult:
        """Pi parity: ``importFromJsonl`` (``agent-session-runtime.ts:329-364``).

        Sprint 6h₅b (Phase 4.15, ADR-0083, P-360) — real body replaces
        the Sprint 6h₄c stub. Pi waveform:

          1. Resolve the caller-supplied ``path`` to an absolute path.
          2. Raise :class:`SessionImportFileNotFoundError` if the file
             does not exist.
          3. Compute the destination path under the canonical sessions
             root for the effective cwd (``cwd`` override or the current
             session's cwd).
          4. Emit ``session_before_switch`` (``reason="resume"``); bail
             with ``cancelled=True`` if an extension cancels.
          5. Snapshot the previous session_file.
          6. Copy the source JSONL to the destination when the two paths
             differ (same-path → skip the copy).
          7. Load metadata from the destination; apply ``cwd`` override
             via :func:`dataclasses.replace` so the metadata's
             ``cwd`` field reflects the caller's intent.
          8. Open the new :class:`Session` and assert its cwd exists on
             disk (Pi ``:352``).
          9. Hand off to :meth:`_finish_session_replacement` with
             ``reason="resume"``. **Pi confirms — no ``with_session``
             plumbing here** (Pi signature for ``importFromJsonl`` is
             ``(path, cwd?)``, no callbacks).
        """

        from aelix_agent_core.session.session_cwd import assert_session_cwd_exists

        async with self._transition():
            await self._settle_withdraw()  # #684
            # Step 1 — resolve path.
            resolved_path = await self._fs.absolute_path(path)
            # Step 2 — existence probe.
            if not await self._fs.exists(resolved_path):
                raise SessionImportFileNotFoundError(resolved_path)

            # Step 3 — destination under sessions root.
            current_cwd = cwd or self.cwd
            if current_cwd is None:
                raise RuntimeError(
                    "import_from_jsonl requires a cwd (either explicit or via "
                    "the current harness session)"
                )
            session_dir = await self._repo._get_session_dir(current_cwd)
            await self._fs.create_dir(session_dir, recursive=True)
            destination_path = await self._fs.join_path(
                [session_dir, os.path.basename(resolved_path)]
            )

            # Step 4 — cancel hook.
            if await self._emit_before_switch(
                reason="resume", target_session_file=destination_path
            ):
                return RuntimeReplaceResult(cancelled=True)

            # Step 5 — snapshot previous file.
            previous_session_file = (
                self.session.session_file if self.session is not None else None
            )

            # #137 / ADR-0244 — BEFORE the copy, not after. The destination is
            # ``<sessions root>/<encoded cwd>/<source basename>``, so re-importing
            # a file that has already been imported here targets a path another
            # terminal may be writing to right now — and step 6's ``copy_file``
            # replaces its destination wholesale (ADR-0242: staged in a temp, then
            # renamed over). Resolving ownership afterwards would mean the other
            # terminal's session is already gone by the time we ask.
            #
            # Deliberately no "fork and continue" here: the answer to an owned
            # destination is to leave it alone, and an import already produces a
            # new file whenever the basename is free.
            import_lock: SessionWriterLock | None = None
            if self._manages_writer_lock:
                import_lock, _ = self._acquire_writer_lock(destination_path)
                if import_lock is None:
                    raise SessionError(
                        "storage",
                        "cannot import over a session that is open in another "
                        f"terminal: {destination_path}",
                    )

            # From here the lock is live and every exit path has to account for it
            # — five awaits below can raise (``copy_file``, the metadata load,
            # ``repo.open``, the cwd assertion, the replacement itself) and review
            # found each of them dropping it on the floor: neither released nor
            # stored, so the kernel held it for the life of the process with no
            # object left to let go. A retried ``/import`` then hit its own
            # orphan and was told the destination was "open in another terminal".
            copied: str | None = None
            try:
                # Step 6 — copy when paths differ. #680: a copy that made the
                # destination is this import's file, removed when it fails; one
                # that replaced a session already there is not.
                if resolved_path != destination_path:
                    existed = await self._fs.exists(destination_path)
                    await self._fs.copy_file(resolved_path, destination_path)
                    copied = None if existed else destination_path

                # Step 7 — load metadata + cwd override.
                metadata = await load_jsonl_session_metadata(
                    self._fs, destination_path
                )
                if cwd is not None:
                    metadata = replace(metadata, cwd=cwd)

                # Step 8 — open + assert cwd exists. Pi parity:
                # ``SessionManager.open(path, dir, cwdOverride)`` threads the
                # override into the loaded session's ``cwd`` field. Aelix routes
                # the override via the repo-seam ``cwd_override`` keyword (Sprint
                # 6h₅b W6 P-367 W5 MINOR fix) instead of mutating
                # ``storage._metadata`` from outside the repo — the writeback
                # now lives on the single owner (:meth:`JsonlSessionRepo.open`)
                # so the private-attribute touch stays encapsulated.
                new_session = await self._repo.open(
                    metadata, cwd_override=cwd if cwd is not None else None
                )
                await assert_session_cwd_exists(
                    new_session, fallback_cwd=current_cwd, fs=self._fs
                )

                async def open_again() -> Session:
                    again = await load_jsonl_session_metadata(self._fs, destination_path)
                    if cwd is not None:
                        again = replace(again, cwd=cwd)
                    return await self._repo.open(
                        again, cwd_override=cwd if cwd is not None else None
                    )

                # Step 9 — finish replacement (Pi: no with_session for import).
                await self._finish_session_replacement(
                    new_session,
                    reason="resume",
                    previous_session_file=previous_session_file,
                    target_session_file=destination_path,
                    writer_lock=import_lock,
                    # #800 (ADR-0307 D3) — an import of the file this session is
                    # on (no copy made) is opened again after the teardown, as
                    # :meth:`switch_session` opens its own file again.
                    reopen=self._reopen_same_file(
                        destination_path, previous_session_file, import_lock, open_again
                    )
                    if resolved_path == destination_path
                    else None,
                )
            except BaseException:
                try:
                    await self._discard_unadopted_file(copied)
                finally:
                    self._release_unadopted(import_lock)
                raise
        return RuntimeReplaceResult(cancelled=False)

    # === Dispose (Pi `:366-373`) ===============================================

    async def dispose(self) -> None:
        """Pi parity: ``dispose`` (``agent-session-runtime.ts:366-373``).

        Sprint 6h₅a (Phase 4.14, ADR-0081, P-341) — adds the missing
        ``session_shutdown`` emit with ``reason="quit"``. Sprint 6h₅a W5
        P-355 BLOCKING FIX — order corrected to **EMIT → INVALIDATE →
        DISPOSE**, matching Pi ``agent-session-runtime.ts:366-373``
        verbatim:

        .. code-block:: typescript

           async dispose(): Promise<void> {
               await emitSessionShutdownEvent(this.session.extensionRunner, {
                   type: "session_shutdown", reason: "quit",
               });
               this.beforeSessionInvalidate?.();
               this.session.dispose();
           }

        W2 originally implemented INVALIDATE → EMIT → DISPOSE based on
        a spec §J misread of Pi ``:366-373``; the supposed "intentional
        asymmetry" did not exist in Pi. ``dispose`` and
        :meth:`_teardown_current` now use the **same** order (EMIT FIRST
        so extensions can read live harness state before invalidate).

        **Race avoidance:** the ``extension_runner`` reference is
        captured at the TOP of the method BEFORE ``harness.dispose()``
        is awaited (dispose tears down the HookBus → bridge becomes a
        no-op after).
        """

        # #800 (ADR-0307 D3) — pi's ``dispose`` begins with ``await
        # this.session.abort()``: the turn settles, bounded, before the emit.
        self.transcript_epoch += 1
        self._transcript_fence and self._transcript_fence()
        seal = await self._seal_and_settle(CLOSING_MESSAGE)
        # Capture runner BEFORE invalidate/dispose — see P-340 race note.
        runner = self._harness.extension_runner

        # EMIT FIRST (Pi line 367-370).
        try:
            await _emit_session_shutdown_event(runner, "quit", None)
        except Exception:
            _log.exception("AgentSessionRuntime.session_shutdown emit raised")
        except BaseException:
            # #800 — interrupted before the invalidation: undo step 0.
            await self._abandon(seal)
            raise

        # Sprint 6h₅b (Phase 4.15, ADR-0083, P-363) — invalidate the runner
        # between EMIT and ``before_session_invalidate`` (same insertion
        # point as :meth:`_teardown_current`). Pi parity ``runner.ts:466-473``
        # — handlers running AFTER this point see
        # :class:`ExtensionError("stale")` with the Pi verbatim message.
        try:
            runner.invalidate(PI_STALENESS_MESSAGE)
        except Exception:
            _log.exception("AgentSessionRuntime.runner.invalidate raised")

        # INVALIDATE SECOND (Pi line 371).
        if self._before_session_invalidate is not None:
            try:
                self._before_session_invalidate()
            except Exception:
                _log.exception(
                    "AgentSessionRuntime.before_session_invalidate raised"
                )

        # DISPOSE THIRD (Pi line 372).
        try:
            await self._harness.dispose()
        finally:
            self._retire_transcript()

        # #137 / ADR-0244 — LAST, and after ``harness.dispose()``: an
        # extension's ``session_shutdown`` handler is allowed to write a final
        # entry, and it must still be writing to a file this process owns.
        # The kernel would drop the lock anyway when the process exits; this
        # is what makes `/quit` release it while the process lives on (the
        # TUI returns to ``entry.py``, which has more to do).
        self._install_writer_lock(None)


async def create_agent_session_runtime(
    harness: AgentHarness,
    create_harness: HarnessFactory,
    *,
    repo: JsonlSessionRepo,
    fs: FileSystem,
    diagnostics: list[AgentSessionRuntimeDiagnostic] | None = None,
    model_fallback_message: str | None = None,
    session_start_event: Any | None = None,
) -> AgentSessionRuntime:
    """Pi parity: ``createAgentSessionRuntime`` (``agent-session-runtime.ts:382-400``).

    Sprint 6h₅c (ADR-0085, P-370 + P-371). Module-level async factory that
    Pi calls at the runtime construction site. Two Pi invariants are
    materialised here:

      - **P-370 — Pi line ``:391``** — when the harness already has a
        :class:`Session` bound, :func:`assert_session_cwd_exists` runs
        BEFORE the runtime is constructed. The assertion raises
        :class:`MissingSessionCwdError` if the stored cwd is missing
        from disk, which is the Pi "factory bootstrap" call site
        (deferred from Sprint 6h₅a per ADR-0081 §carry-forward).
      - **P-371 — Pi lines ``:326`` + ``:2050``** — Pi emits
        :class:`SessionStartHookEvent(reason="startup")` once on
        bootstrap. Aelix mirrors via the ``session_start_event``
        kwarg: when :data:`None` (the Pi ``??`` default), the factory
        constructs the default startup payload. Callers needing a
        different reason (e.g. ``"reload"``, deferred to Sprint 6h₅d
        for the ``reload()`` path) can pre-build the event and pass
        it explicitly. The emit is gated on
        :meth:`ExtensionRunner.has_handlers` (Pi ``runner.ts:178-180``
        short-circuit) so the payload is never constructed when no
        extension cares.

    Failure semantics: a raising ``session_start`` handler is logged
    but does NOT propagate — bootstrap MUST complete even when an
    extension misbehaves (mirrors the
    :meth:`AgentSessionRuntime._finish_session_replacement`
    P-343 emit policy).
    """

    # P-370 — Pi line :391. Skip when no session is bound (factory may
    # be invoked against an in-memory harness in tests).
    #
    # Sprint 6h₅d §C (P-375): imports for ``SessionStartHookEvent`` +
    # ``assert_session_cwd_exists`` are hoisted to module top-level so
    # tests can monkeypatch via ``monkeypatch.setattr`` on a single
    # binding site (``runtime.agent_session_runtime``) without relying on
    # the prior function-local re-resolution of ``session.session_cwd``.
    #
    # Sprint 6h₅d §E (P-384 / MINOR-3): read through
    # :attr:`AgentHarness.session` instead of the private attribute.
    harness_session = harness.session
    if harness_session is not None:
        await assert_session_cwd_exists(
            harness_session, fallback_cwd=None, fs=fs
        )

    runtime = AgentSessionRuntime(
        harness,
        create_harness,
        repo=repo,
        fs=fs,
        diagnostics=diagnostics,
        model_fallback_message=model_fallback_message,
    )

    # P-371 — Pi :326 + :2050. The Pi `??` default lives in the
    # ``session_start_event=None`` sentinel.
    event = session_start_event or SessionStartHookEvent(
        type="session_start",
        reason="startup",
        previous_session_file=None,
    )
    runner = harness.extension_runner
    if runner.has_handlers("session_start"):
        try:
            await runner.emit(event)
        except Exception:
            _log.exception(
                "create_agent_session_runtime.session_start emit raised"
            )

    return runtime


__all__ = ["AgentSessionRuntime", "create_agent_session_runtime"]


def _unseal_when_settled(seal: _Seal) -> None:
    """#800 (ADR-0307 D3) — put back the gate ``seal`` replaced, now or when its settle ends.

    A settle that outlived :meth:`AgentSessionRuntime._abandon`'s join (an ``abort``
    handler that swallows its cancel) would abort, with its re-aborts, a prompt the
    harness took meanwhile (verify round 2 F2), so the seal stays until the settle
    ends. The gate goes back only while it is still the seal: a hold set since (the
    CLI's, a ``stop``) is kept.

    #849 — and the seal is spent then (:meth:`TurnSeal.spend`): a hold set since that
    saved it and restores it later (``LateRouteHold.apply``) puts back ``previous``,
    not the seal, which nothing would lift any more.
    """

    settle = seal.settle
    if settle is not None and not settle.done():
        settle.add_done_callback(lambda _settle: _unseal_when_settled(seal))
        return
    if seal.gate is not None:
        seal.gate.spend(seal.previous)
    if seal.harness.turns_held is seal.gate:
        seal.harness.hold_turns(seal.previous)


def _has_ui(harness: Any) -> bool:
    """#800 — whether a live UI is bound to ``harness``; ``False`` when it cannot say.

    Read before the teardown: a context made after it is stale and cannot answer.
    """

    try:
        return bool(harness._make_context().has_ui)
    except Exception:  # noqa: BLE001 — a harness that cannot say is a headless one here
        return False


def _tell(line: str, ui: bool) -> None:
    """#800 (verify round 2 F3) — ``line`` at DEBUG, and once on stderr when there is no UI.

    Called in an ``except`` block, so the log has the exception. Not a WARNING: the
    tree installs no logging handler, so a WARNING reaches ``logging.lastResort`` -
    stderr - and paints over a live TUI (#546; ``loop.py``, ``harness/core.py``).
    """

    _log.debug("%s", line, exc_info=True)
    if not ui:
        with contextlib.suppress(Exception):
            print(line, file=sys.stderr)
