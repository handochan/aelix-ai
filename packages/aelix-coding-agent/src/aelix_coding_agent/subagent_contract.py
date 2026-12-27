"""Product-core subagent-runtime CONTRACT (spec §6.1, ADR-0197).

INTERFACE ONLY. This module declares types, a Protocol, event channel names,
and a version range. It contains no behavior and must never grow any: the spawn
implementation lives in the bundled ``aelix_agents`` extension, which binds an
implementation onto ``_ExtensionRuntime`` via ``bind_subagents``.

Why the seam is drawn here rather than in the kernel or in the extension: the
3-band rule (ADR-0008, amended by ADR-0197). ``aelix-agent-core`` gets zero
bytes of delegation surface; product-core owns the CONTRACT so ``/agents run``
(``tui/commands.py``) and any future consumer can be typed against it without
importing an orchestration engine; every process-spawning line lives in
``aelix_agents``. ``tests/agents/test_p2_band_boundaries.py`` is the machine
gate for all three bands.

IMPORT RULE: nothing from ``aelix_coding_agent`` at runtime. The only
product-core name this module needs is :class:`~aelix_coding_agent.agents.profile.AgentProfile`,
and it is a ``TYPE_CHECKING``-only forward reference so that importing the
contract never drags in the profile/discovery/resolver chain. Pinned by
``test_contract_imports_nothing_from_product_core``.
"""

from __future__ import annotations

import os.path
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypedDict, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import Callable

    from aelix_coding_agent.agents.profile import AgentProfile


CONTRACT_VERSION = 1
"""Bumped only when an EXISTING field changes shape or a required parameter is
added. Adding a DEFAULTED dataclass field is additive and does NOT bump."""

MIN_SUPPORTED_CONTRACT_VERSION = 1
"""Oldest runtime this build will bind. ``bind_subagents`` accepts
``MIN_SUPPORTED_CONTRACT_VERSION <= v <= CONTRACT_VERSION``.

Rationale (P2 review, finding B9): an exact-equality gate is either dead code
(a runtime importing the live constant can never mismatch) or a hard break for
every third-party runtime the day P3 bumps the version. A range gives an
additive-compat window with a documented floor."""

MAX_SUBAGENT_DEPTH = 1
"""P2 ships single-level delegation only. A process at this depth does not get
``aelix-agents`` prepended (``cli/entry.py``), cannot BIND a runtime
(``_ExtensionRuntime.bind_subagents``), and its ``agent`` tool refuses.

NOTE: spec §8 lists the depth mechanism under Phase 3. It is pulled into P2 as
a GUARD, not a feature — hardcoded, not configurable, no ``max_depth`` profile
field. Without it P2 is a fork bomb."""

DEPTH_ENV_VAR = "AELIX_SUBAGENT_DEPTH"

# Event-bus channel names (``extensions/api.py`` ``EventBus.emit``). Declared
# here, not in the extension, so a consumer can subscribe without importing
# ``aelix_agents`` — which is exactly the module a depth-suppressed child never
# loads. The payload of every one of them is :class:`SubagentProgress`.
SUBAGENT_START = "subagent_start"
SUBAGENT_TOOL = "subagent_tool"
SUBAGENT_END = "subagent_end"

SubagentState = Literal["starting", "running", "done", "error", "stopped"]
# ``"timeout"`` is no longer produced (#604, ADR-0276 D7): a delegation has no
# time limit. It stays in the literal because settle records already on disk
# carry it (ADR-0243) and a reader of those must still type-check.
SubagentOutcome = Literal["ok", "error", "timeout", "aborted", "declined"]
# Only "single" is live in P2 — ``spawn`` raises ``ValueError`` on the other
# two. The literal ships whole so the on-the-wire vocabulary never changes
# shape between phases (same reasoning as ``agents/profile.py:233``'s ``role``).
SubagentMode = Literal["single", "parallel", "chain"]


class SubagentStatus(TypedDict):
    id: str
    profile: str
    state: SubagentState
    current_tool: str | None
    elapsed_ms: int
    tokens: int
    cost: float


@dataclass(frozen=True)
class SubagentUsage:
    """Aggregated child spend. All fields default to 0 — provider ``usage``
    dicts are shape-divergent and are ``null`` entirely on errored messages,
    so every read goes through the dual-spelling helper (ADR-0198)."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost: float = 0.0
    tokens: int = 0
    """Context LEVEL, not a sum — last message wins."""
    turns: int = 0


@dataclass(frozen=True)
class SubagentResult:
    """What the parent gets back. Always returned — never raised."""

    id: str
    profile: str
    ok: bool
    status: SubagentOutcome
    summary: str
    truncated: bool = False
    usage: SubagentUsage = field(default_factory=SubagentUsage)
    error: str | None = None
    exit_code: int | None = None
    stop_reason: str | None = None
    elapsed_ms: int = 0
    dropped_tools: tuple[str, ...] = ()
    """Tools the profile asked for that the parent's own grant did not carry."""
    details: str | None = None
    """UNCAPPED raw material behind ``summary`` — the full extracted text plus,
    on a failure path, the raw (unsanitized) stderr tail.

    Added in review (finding B8): ``summary`` is capped at ``output_cap``, and
    without this field a P4 dashboard or Web UI — both of which consume
    ``SubagentResult``, not ``ToolResult`` — could never show what the cap
    removed. It is live-only: ``ToolResult.details`` is never persisted (#168),
    so since #199 the truncation marker points at the delegated child's session
    file instead of here (see :attr:`output_recorded`).
    Consumers must treat this as potentially large; it is NOT sent to the model
    by the ``agent`` tool (it rides ``ToolResult.details`` there)."""
    dropped_lines: int = 0
    """Child stdout lines discarded for exceeding the 4 MiB per-line budget."""
    tool_trail: str | None = None
    """What the child DID — a rendered, bounded, sanitised one-line-per-call
    record of every tool it ran and whether that call failed.

    ``summary`` is the child's CONCLUSION and nothing else: the last
    text-bearing assistant message. Every tool call, every argument and every
    tool-level failure crossed the wire and was discarded, which mattered most
    in chain mode — step k+1 received step k's answer with no way to know what
    ground was already covered, and a child whose every tool errored still came
    back ``ok`` because status is derived from the exit code and the stream
    terminator, neither of which observes a tool error.

    NOT raw material: it is capped and its arguments are stripped of control
    characters and newlines before it is built, because it is composed into the
    next child's prompt. ``details`` remains the uncapped, unsanitised field.

    Additive + defaulted: does NOT bump ``CONTRACT_VERSION``."""

    permission_mode: str | None = None
    """The posture the child actually ran under (ADR-0197 §(e)/§(i)). Recorded
    so ``/agents run``, a P4 dashboard and the ADR's audit story can all show
    what authority was granted, including when a human widened it at the
    spawn-time consent dialog. Additive + defaulted: does NOT bump
    ``CONTRACT_VERSION``."""

    model: str | None = None
    provider: str | None = None
    """WHICH MODEL THE CHILD ACTUALLY RAN, read off its own ``message_end``.

    A profile that declares no ``model:`` emits no ``--model`` flag, so the child
    falls through to the PERSISTED default rather than the parent's run-scope
    model — a different model at a different price. (``model: inherit``
    normalises to :data:`None` and takes the same path, so the word currently
    means the opposite of what it says.) That substitution was completely
    invisible: nothing in the envelope, the footer or the ``/agents run`` grid
    named the child's model, so the only way to notice was the bill.

    Recording it does not decide the precedence question — it makes the answer
    observable, which is the half that has to exist first either way.

    Populated from ``_StreamState.provider``/``.model``, which the reducer
    already fills from every ``message_end`` (``stream.py``), so no new parsing.
    Additive + defaulted: does NOT bump ``CONTRACT_VERSION``."""

    output_recorded: bool = False
    """Is the text behind :attr:`summary` kept in a delegated session file? (#199)

    ``True`` only when BOTH hold: the child ran with a session file its parent
    allocated for it, and ``summary`` came from the child's own stream (its
    answer or its own error message) rather than from its stderr or a spawn
    failure — the one case in which a truncated summary may say that the rest
    is recorded. A renderer that re-caps the summary (the batch renderer's
    shared budget) reads it to keep its truncation marker honest; it carries no
    path, so nothing here can put a home directory into the model's context.

    ``False`` on every envelope built without a child file: a ``--no-session``
    parent, an allocation that failed, a refusal, a decline. Additive +
    defaulted: does NOT bump ``CONTRACT_VERSION``."""

    note: str | None = None
    """A fact about a SUCCESSFUL run that its summary cannot carry (#604).

    Set today for one case: the child finished its stream and then did not exit,
    so the parent stopped it after a fixed wait (ADR-0276 D4). The answer is
    whole and ``ok`` stays ``True``, but a reader should know the process was
    ended rather than exiting on its own. Deliberately NOT ``error``: every
    renderer prints ``error`` as a failure note, and a finished answer under an
    ``Error:`` line invites the parent to redo work that is done. ``None`` on
    every other envelope. Additive + defaulted: does NOT bump
    ``CONTRACT_VERSION``."""

    started: bool = False
    """Did a child PROCESS exist for this result? (#604, ADR-0276 D8, D18)

    ``True`` once the channel launched one — ``runtime._run`` reads it off the
    registry row after the channel returns — so a refusal (a draining session,
    the live-child cap, the per-prompt budget), a decline, a stop that landed
    before the spawn and a spawn that failed are all ``False``. Renderers read it
    to choose a template: "it already did the work below" is false of a child
    that never ran, and a model told so stops retrying something it should
    retry. ``session_id is None`` cannot stand in for it — a ``--no-session``
    parent's children have no session either. Additive + defaulted: does NOT
    bump ``CONTRACT_VERSION``."""

    reason: str | None = None
    """One line saying why a run that was not ``ok`` did not finish (ADR-0276 D10).

    Written by ``envelope.build_result`` for a failure or a stop and ``None`` on
    a success: ``stopped by the session (…)`` for ``stop`` / ``stop_all``,
    ``stopped by the RPC host (children/stop)`` when a host's stop marked the run
    (#855), ``the turn was cancelled`` for a cancelled turn, ``the agent's own run was
    aborted`` for the child's own abort, the lingering sentence (D4), or the
    first line of :attr:`error` (a traceback's exception line), at most 300
    characters. Child-authored in that last case, so a renderer treats it as it
    treats :attr:`error`. Additive + defaulted: does NOT bump
    ``CONTRACT_VERSION``."""

    session_id: str | None = None
    """The id of the session file the parent allocated for this child (#199).

    Filled by ``runtime._run`` from the receipt, for both channels and both
    doors. The one handle on the child's transcript a model may be shown — the
    file's PATH may not be (:attr:`session_path`). ``None`` for a
    ``--no-session`` parent, a failed allocation, a refusal and a decline.
    Additive + defaulted: does NOT bump ``CONTRACT_VERSION``."""

    session_path: str | None = None
    """The ABSOLUTE path of that session file, for hosts and UIs ONLY.

    NEVER written into text a model reads (ADR-0243 §5, ``envelope.py``'s
    truncation marker): it carries the user's home directory and name, and the
    parent's own records already hold it. RPC ``agents/run`` returns it through
    ``asdict``. Additive + defaulted: does NOT bump ``CONTRACT_VERSION``."""

    changed_files: tuple[str, ...] = ()
    """Files the child wrote through ``edit`` / ``write`` (and the guardrail's
    ``create_file`` / ``write_file``) whose call ENDED without an error.

    Collected by the reducer from each call's ``path`` / ``file_path`` argument,
    apart from the trail; resolved against the child's directory and shown
    relative to the parent's (``runtime._run``), so a child running in
    ``packages/api`` reports ``packages/api/src/app.py``, not ``src/app.py``. A
    path outside the parent's directory stays as the child wrote it. Shown on
    one line with control characters removed, so two files can read alike;
    they are still two entries. Files changed through ``bash`` or any other
    tool (MCP, an extension's) are not here and cannot be. Additive +
    defaulted: does NOT bump ``CONTRACT_VERSION``."""

    unconfirmed_files: tuple[str, ...] = ()
    """Files a write call was STARTED on and never reported an end for — a child
    stopped mid-write. A path that some other call changed is in
    :attr:`changed_files` instead; a path whose every call failed is in neither.
    Additive + defaulted: does NOT bump ``CONTRACT_VERSION``."""

    files_overflow: int = 0
    """Written paths the reducer did not keep: past 64 distinct paths it counts
    instead of recording, so the lists stay bounded and a renderer can say "+N
    more" rather than look complete. Additive + defaulted: does NOT bump
    ``CONTRACT_VERSION``."""


SubagentToolStatus = Literal["running", "ok", "failed", "no_result"]
"""What became of one tool call a child started (#132, ADR-0278 D3).

``running`` — the call is in the child's current turn, its run is open and the
child is live; ``ok`` / ``failed`` — its end event arrived, without or with an
error; ``no_result`` — no end event came and none can come any more (a later
turn began, the run closed, or the child ended — what a stopped child leaves)."""


@dataclass(frozen=True)
class SubagentToolActivity:
    """One of a child's most recent tool calls, as :attr:`SubagentProgress.activity`
    carries it (#132, ADR-0278 D3).

    ``name`` is the tool name the child's model asked for and ``args`` the call's
    primary argument as the parent's trail renders it (a path, a command, a
    pattern; control characters stripped, one line, at most 120 characters).
    Both are CHILD-AUTHORED: a renderer flattens and bounds them exactly as it
    treats :attr:`SubagentProgress.current_tool` (``panel._flatten``)."""

    name: str
    args: str = ""
    status: SubagentToolStatus = "running"


@dataclass(frozen=True)
class SubagentProgress:
    id: str
    profile: str
    state: SubagentState
    current_tool: str | None = None
    elapsed_ms: int = 0
    tokens: int = 0
    cost: float = 0.0

    model: str | None = None
    provider: str | None = None
    """WHICH MODEL THE CHILD IS RUNNING, carried LIVE so every progress surface
    can name it — the statusline row, the batch panel, the aggregate — instead of
    only the final ``/agents run`` grid (:attr:`SubagentResult.model`).

    Same value, same provenance as :attr:`SubagentResult.model`: read off the
    child's own ``message_end`` into ``_StreamState.provider``/``.model``
    (``stream.py``) and fanned out by the sole producer ``runtime._publish``. It
    is :data:`None` until the child's first ``message_end`` resolves the run
    model — a surface must render cleanly (omit the term) while it is, never
    print ``None`` — and, for a profile that declared no ``model:``, it names the
    PERSISTED default the child fell through to rather than the parent's
    run-scope model, which is exactly the substitution worth making visible.

    CHILD-AUTHORED, therefore untrusted: a renderer bounds and sanitises it the
    same way it treats ``current_tool`` (``panel._flatten``). Additive +
    defaulted: does NOT bump :data:`CONTRACT_VERSION` (same precedent as
    :attr:`SubagentResult.model`/``.provider``)."""

    activity: tuple[SubagentToolActivity, ...] = ()
    """The child's most recent tool calls, OLDEST FIRST — at most four
    (``stream.ACTIVITY_MAX``) — each with what became of it (#132, ADR-0278 D3).

    What the delegation panel shows a child DOING: ``current_tool`` alone names
    one tool and only until the next ``turn_start``, so a finished call kept
    reading as current while the model thought, and a fast one (``read``,
    ``write``) was never on screen at all. Kept by the reducer in a bounded
    window that every ``tool_execution_start`` feeds — apart from the trail,
    which stops at 200 calls — and projected by the sole producer
    ``runtime._publish``, which is the one place that knows whether the child is
    still live (:data:`SubagentToolStatus`).

    CHILD-AUTHORED, therefore untrusted (``name`` and ``args``; see
    :class:`SubagentToolActivity`). Additive + defaulted: does NOT bump
    :data:`CONTRACT_VERSION`. The RPC host forwards a fixed field list
    (``rpc/control.py``), so the RPC wire does not carry it."""

    last_text: str | None = None
    """The child's latest text-bearing assistant message on one line —
    whitespace collapsed, at most 512 characters — or :data:`None` before it has
    sent one (#132, ADR-0278 D3).

    The same message ``SubagentResult.summary`` is built from, read when the
    message ENDS (``message_end``); text still streaming is not here. CHILD-
    AUTHORED, therefore untrusted: a renderer flattens and bounds it. Additive +
    defaulted: does NOT bump :data:`CONTRACT_VERSION`; not on the RPC wire."""

    stuck: str | None = None
    """The stuck pattern the child's recent calls match (#123, ADR-0306 §5):
    ``"repeat"`` (four identical calls with identical results) or ``"error
    loop"`` (three identical errors), else :data:`None`. Decided by the sole
    producer from the raw tool events, never from :attr:`activity`; the panel
    shows ``stuck: repeat``, the parent nudges the child once and never kills it
    for this. Additive + defaulted: does NOT bump :data:`CONTRACT_VERSION`."""

    wrapping_up: bool = False
    """Whether the child was asked to wrap up (#123, ADR-0306 §4): a final steer
    is queued or consumed, and the run ends after one more model call. Additive
    + defaulted: does NOT bump :data:`CONTRACT_VERSION`."""

    approval: str | None = None
    """What the child's approval request is doing, on one line (#612, ADR-0308):
    ``awaiting approval: <tool>`` while its parent asks a human, or why it is
    held — an answer whose delivery is unknown, one that was not sent, a request
    that could not be read. ``/jobs`` and its panel show it. :data:`None` with no
    request. Additive + defaulted: does NOT bump :data:`CONTRACT_VERSION`."""


# === What a host sees of the delegated children (#612, ADR-0307) =============
#
# The vocabulary of the RPC ``children/`` family and of the ``aelix_child``
# event, declared here (not in ``aelix_agents``) so product core can type the
# wire and the control-v1 floor can read each closed set (``CODE_VALUES``)
# without importing the orchestration engine.

ChildEnd = Literal["completed", "wrapped_up", "stopped", "cancelled", "failed"]
"""How a delegated child's run ended, on its terminal ``aelix_child`` ``state``
frame and its ``children/list`` row (#612, contract r5 §4.3). Closed.

``completed`` — the envelope is ``ok``; ``wrapped_up`` — the ``aborted`` a
consumed wrap-up made of a run that ended on its own; ``stopped`` — a stop door
ran on the row; ``cancelled`` — the parent's turn was cancelled; ``failed`` —
every other end (an error, a decline, the child's own abort, a run that left no
envelope)."""

ToolEndStatus = Literal["ok", "failed", "no_result"]
"""``aelix_child`` ``tool_end``'s ``status``: :data:`SubagentToolStatus` less
``running`` (#612). ``no_result`` closes a call whose end can no longer come (its
turn or its run ended), so every emitted ``tool_start`` has exactly one end."""

StuckPattern = Literal["repeat", "error loop"]
"""The stuck patterns a child's row can carry (#123, ADR-0306 §5). OPEN on the
wire: a later pattern is an addition, and a client shows an unknown one as text."""

ApprovalStep = Literal["asked", "allowed", "denied", "withdrawn"]
"""``aelix_child`` ``approval``'s ``step`` (#612, ADR-0308): a child's approval
request opened, or ended with the decision sent, or was withdrawn unanswered."""

DeliveryOutcome = Literal["queued", "refused", "unknown", "not_sent"]
"""What an intervention door answers (ADR-0306 §3.3). On the RPC wire a
``refused`` one is an error response, so ``children/steer`` and
``children/wrap_up`` answer the other three."""

CHILD_EVENTS: tuple[str, ...] = (
    "state",
    "tool_start",
    "tool_end",
    "text",
    "stuck",
    "wrap_up",
    "approval",
)
"""``aelix_child``'s ``event`` values (#612, contract r5 §4.3). Closed: a later
value is a change of control v1, so every kind a host may ever see is here."""


@dataclass(frozen=True)
class ChildApprovalRequest:
    """One delegated child's approval request, as its parent asks a human about it (#612, ADR-0308).

    Built by the bundled extension's router from the child's ``approval_request``
    line and the row it came from; read by the parent's arbiter
    (``PermissionExtension.decide_for_child``) and by whoever answers — the TUI's
    dialog or an RPC host's ``childApproval`` dialog (``rpc/control_ui.py``). The
    tool's fields are the child gate's own ``ApprovalRequest`` (``args`` whole);
    the rest names the child, so a human knows who asks, and where it runs.
    """

    request_id: str
    child_id: str
    profile: str
    tool_name: str
    kind: str
    args: dict[str, Any]
    call_id: str
    """The child's tool call id as the host's events carry it (``wire_call_id``)."""
    yes_label: str | None = None
    redirect_label: str | None = None
    session_id: str | None = None
    job_id: str | None = None
    parent_tool_call_id: str | None = None
    """The parent's ``agent`` call id, in the ``wire_call_id`` form ``aelix_child`` carries."""
    background: bool = False
    cwd: str = ""
    """The child's working directory; commands and relative paths are judged against it."""
    parent_cwd: str = ""
    epoch: str | None = None
    """The hub generation the row belongs to (ADR-0307): a host voids a dialog of an older one."""

    @property
    def elsewhere(self) -> str | None:
        """The child's directory relative to its parent's, when the two differ; else :data:`None`."""

        if not self.cwd or not self.parent_cwd or self.cwd == self.parent_cwd:
            return None
        try:
            relative = os.path.relpath(self.cwd, self.parent_cwd)
        except ValueError:  # another drive on win32
            return self.cwd
        return None if relative == "." else relative

    @property
    def requester(self) -> str:
        """``<profile> agent <id> asks`` (+ `` · background job <id>``) (+ `` · in <dir>``)."""

        parts = [f"{self.profile} agent {self.child_id} asks"]
        if self.job_id:
            parts.append(f"background job {self.job_id}")
        elsewhere = self.elsewhere
        if elsewhere is not None:
            parts.append(f"in {elsewhere}")
        return " · ".join(parts)


@runtime_checkable
class SubagentControls(Protocol):
    """What an RPC host reaches of a build's delegated children (#612, ADR-0307).

    An OPTIONAL member of the seam, read as ``getattr(runtime, "controls", None)``
    off the bound :class:`SubagentRuntime`: no member is added to that Protocol,
    so a third-party runtime that implements only it still binds and
    :data:`CONTRACT_VERSION` does not move. The bundled ``aelix_agents`` binds one
    per harness build (``aelix_agents.host_controls``).

    Every answer is plain JSON-ready data in the wire's own words (camelCase),
    because product core forwards it and may not import the engine. A request
    the controls cannot serve raises :class:`ValueError` with the sentence the
    host reads. :meth:`steer` and :meth:`wrap_up` answer a ``Delivery`` mapping
    (``outcome``, ``phase``, ``verb``, ``ended``, ``reason``) whose ``outcome``
    may be ``refused``; the caller decides how a refusal reaches its host.
    """

    @property
    def epoch(self) -> str:
        """The build's generation: a host keys every row and frame by ``(epoch, id, seq)``."""
        ...

    def list(self) -> list[dict[str, Any]]:
        """Every live child and the ended ones still kept, as ``children/list`` rows."""
        ...

    def events(self, id: str, after_seq: int | None) -> dict[str, Any]:  # noqa: A002
        """``children/events``' answer: the kept events after ``after_seq``."""
        ...

    async def steer(self, id: str, text: str, mode: str) -> dict[str, Any]:  # noqa: A002
        """Write a ``steer`` or ``follow_up`` line to the child's inbox."""
        ...

    async def wrap_up(self, id: str) -> dict[str, Any]:  # noqa: A002
        """Ask the child to finish now (the final steer).

        Cancelled before the final steer's write began, it raises a
        ``CancelledError`` whose ``not_sent`` attribute is ``True``, the request
        taken back, so a host can answer "not sent" (#612 fix round 1, V-F1)."""
        ...

    async def stop(self, id: str) -> dict[str, Any]:  # noqa: A002
        """Stop the child; ``{"state": …}``, the state observed when the call returns."""
        ...

    def subscribe(self, callback: Callable[[str, dict[str, Any]], None]) -> Callable[[], None]:
        """Call ``callback(event, data)`` for every ``aelix_child`` frame; the unsubscribe."""
        ...

    def close(self) -> None:
        """Retire: every later intervention refuses. Reads and the subscription go on."""
        ...


@dataclass(frozen=True)
class ResolvedProfile:
    name: str
    profile: AgentProfile
    source_path: str
    """The human-owned file the identity came from. ALWAYS shown at the
    spawn-time consent dialog (ADR-0197 §(i), residual R2): the task text is
    model-authored and therefore injectable, this path is not."""
    scope: str


class ProjectScopeRefused(Exception):
    """``resolve_profile`` refused a PROJECT-SCOPED identity (ADR-0197 §(f)).

    THE ONE REFUSAL A CALLER CAN CURE, and therefore the one that has to be
    typed (P2 review, MEDIUM #8). ``/agents run`` offers a per-identity
    confirmation and re-resolves with ``allow_project=True``; every other
    failure is surfaced verbatim. Before this class existed the distinction was
    made by SUBSTRING — ``tui/commands.py``'s ``_PROJECT_SCOPE_MARKER =
    "per-identity confirmation"`` — against a phrase produced by exactly one
    implementation, so a second runtime that implemented ``resolve_profile``
    exactly as the Protocol docstring instructs got no confirmation path at all
    and its project-scoped profiles were simply unrunnable.

    Raise it (or a subclass) instead of a bare error when, and only when, a
    caller supplying ``allow_project=True`` would succeed. An untrusted
    DIRECTORY is not this: no per-identity answer cures it, and prompting for a
    decision that changes nothing is how users learn to click through consent
    dialogs.

    A plain ``Exception`` subclass rather than a member of some hierarchy: the
    contract is interface-only, and an implementation is free to combine this
    with its own error type by multiple inheritance — which is exactly what the
    bundled ``aelix_agents`` runtime does, so that callers catching
    ``ProfileError`` keep working unchanged.
    """


class DelegationNotAllowed(Exception):
    """The session's settings or identity rule a profile out for the MODEL (ADR-0304 D17).

    Raised by :meth:`ModelDelegation.resolve_for_model` when the profile is
    turned off in the ``agents`` settings lists, is not on the session
    identity's ``agents:`` list, or that list is empty. The message is written
    for the model and names the profiles it may use. A human-typed door
    (``/agents run``, RPC ``agents/run``) never sees it: those call
    :meth:`SubagentRuntime.resolve_profile`, which this policy does not filter.

    A plain ``Exception`` subclass, as :class:`ProjectScopeRefused` is: the
    bundled runtime combines it with its own ``ProfileError``.
    """


@runtime_checkable
class ModelDelegation(Protocol):
    """The filtered door for a delegation the MODEL chose (ADR-0304 D17).

    An OPTIONAL member of the seam, kept out of :class:`SubagentRuntime` so a
    third-party runtime that implements only that Protocol still binds and
    :data:`CONTRACT_VERSION` does not move. The bundled runtime implements it.

    A tool the model can call that starts a delegated agent must get its
    profile from :meth:`resolve_for_model` and hand the refusal's text back to
    the model; a runtime that is not a :class:`ModelDelegation` cannot answer,
    so such a tool refuses. It is not consent — ``spawn`` still asks its own —
    and it is a policy on aelix's own doors, not a security boundary.
    """

    def resolve_for_model(self, name: str) -> ResolvedProfile:
        """Resolve *name* for a model-chosen delegation, or raise.

        Raises :class:`DelegationNotAllowed` for a profile the session's
        settings or identity rule out, and the runtime's own error for an
        unknown name, a path, or a project-scoped profile (which no model may
        start). Every exception is a refusal whose text is for the model.
        """
        ...


@runtime_checkable
class HostResume(Protocol):
    """An RPC host's door to resume a stopped delegated agent (#836, ADR-0318).

    An OPTIONAL member of the seam, kept out of :class:`SubagentRuntime` as
    :class:`ModelDelegation` and :class:`SubagentControls` are, so a third-party
    runtime that implements only that Protocol still binds and
    :data:`CONTRACT_VERSION` does not move. The bundled runtime implements it;
    ``children/resume`` is listed in ``capabilities.methods`` only on a runtime
    that does.
    """

    async def resume_for_host(
        self,
        id: str,  # noqa: A002 — the wire's own name
        task: str,
        *,
        on_event: Callable[[SubagentProgress], None] | None = None,
        ui: Any = None,
    ) -> SubagentResult:
        """Resume the agent whose child session is ``id`` with the instruction ``task``.

        The implementation finds the target, checks it and takes consent itself
        (the user-typed door's, :meth:`SubagentRuntime.spawn`), on ``ui`` when the
        host passes the dialogs it enabled. A refusal known before a dialog
        raises :class:`ValueError` with the sentence the host reads; a declined
        dialog and the run itself are a :class:`SubagentResult`, as ``spawn``'s
        are."""
        ...


@runtime_checkable
class SubagentRuntime(Protocol):
    """Bound onto ``_ExtensionRuntime`` by the ``aelix-agents`` extension.

    Product-core CALLS this. Product-core must never implement it, and must
    never encode any consent or posture POLICY — ``spawn`` takes its own
    consent internally (ADR-0197 §(i)); the grant type is deliberately NOT on
    this Protocol.
    """

    contract_version: int

    def resolve_profile(
        self, name_or_path: str, *, allow_project: bool = False
    ) -> ResolvedProfile:
        """SECURITY (finding B5): a ``scope == "project"`` profile is REFUSED
        unless ``allow_project`` is True. Directory trust is a yes-once decision
        ancestors inherit (``cli/project_trust.py:84-85``); it is not consent to
        a project-local IDENTITY, which additionally wins a name collision
        against the user's own. Mirrors ``agents/service.py:374-390``.
        Model-driven callers must always pass False.

        THE REFUSAL IS TYPED: raise :class:`ProjectScopeRefused` (or a subclass)
        for it, so a caller able to obtain a per-identity confirmation can tell
        it apart from every other failure without matching on message text.
        Any other error may be any exception you like."""
        ...

    async def spawn(
        self,
        resolved: ResolvedProfile,
        task: str,
        *,
        cwd: str | None = None,
        mode: SubagentMode = "single",
        timeout_ms: int | None = None,
        background: bool = False,
        on_event: Callable[[SubagentProgress], None] | None = None,
    ) -> SubagentResult:
        """The USER-TYPED door (``/agents run``).

        The implementation takes spawn-time consent itself before any process
        exists (ADR-0197 §(i)); a declined dialog yields
        ``SubagentResult(status="declined", ok=False)`` — never an exception,
        never a silent spawn. The model-driven ``agent`` tool does NOT come
        through here: it uses an implementation-private entry point carrying a
        grant already taken in the ``tool_call`` hook.

        ``timeout_ms`` is DEPRECATED and ignored (#604, ADR-0276 D6): a
        delegation has no time limit, and the bundled runtime accepts the
        argument without reading it. It stays on the signature so a caller
        that passes it keeps working; removing it would be a shape change, and
        :data:`CONTRACT_VERSION` exists to avoid exactly that. Callers should
        stop passing it — the way to end a delegation is to cancel ``spawn``
        or ``stop`` the child."""
        ...

    # THE REGISTRY IS LIVE-ONLY, and a consumer has to know that (P2 review,
    # MEDIUM #16). A finished delegation leaves NO row: the implementation
    # deregisters in a ``finally`` before ``spawn`` returns. So the terminal
    # :data:`SubagentState` values ``"done"`` / ``"error"`` / ``"stopped"`` are
    # unreachable through :meth:`list` and :meth:`status`, and ``status(id)``
    # raises ``KeyError`` for any run that has completed. Terminal state is
    # observable on the :data:`SUBAGENT_END` channel and nowhere else — a P4
    # dashboard must subscribe BEFORE a spawn starts, not poll after it.
    #
    # All four members ship with no product-core consumer in P2, and that is
    # deliberate rather than an oversight: ``/agents run`` awaits ``spawn``
    # inside the command handler and the ``agent`` tool is
    # ``execution_mode="sequential"``, so there is no moment in a P2 session at
    # which a user could type ``/agents list`` or ``/agents stop`` — the REPL is
    # blocked for exactly as long as a child is live. They exist so the
    # vocabulary is stable for the P3/P4 surfaces that CAN reach them
    # (ADR-0197 §(m)); ``stop_all`` is the one the extension teardown calls.

    def list(self) -> list[SubagentStatus]:
        """Every LIVE delegation. A finished run leaves no row behind."""
        ...

    def status(self, id: str) -> SubagentStatus:
        """One LIVE delegation. ``KeyError`` once it has finished."""
        ...

    async def stop(self, id: str) -> None: ...
    async def stop_all(self) -> None: ...


def subagent_depth(env: dict[str, str] | Any | None = None) -> int:
    """Current delegation depth from ``AELIX_SUBAGENT_DEPTH`` (0 when unset).

    Malformed / negative values read as 0 — fail toward "I am the root", the
    value that makes the depth GATE most restrictive downstream.
    """

    # Function-local so that importing the CONTRACT costs nothing beyond the
    # dataclasses above; this is the only line in the module that reads the
    # process environment.
    import os

    source = os.environ if env is None else env
    try:
        value = int(str(source.get(DEPTH_ENV_VAR, "0")).strip() or "0")
    except (TypeError, ValueError):
        return 0
    return max(0, value)


__all__ = [
    "CHILD_EVENTS",
    "CONTRACT_VERSION",
    "DEPTH_ENV_VAR",
    "MAX_SUBAGENT_DEPTH",
    "MIN_SUPPORTED_CONTRACT_VERSION",
    "SUBAGENT_END",
    "SUBAGENT_START",
    "SUBAGENT_TOOL",
    "ApprovalStep",
    "ChildApprovalRequest",
    "ChildEnd",
    "DelegationNotAllowed",
    "HostResume",
    "DeliveryOutcome",
    "ModelDelegation",
    "ProjectScopeRefused",
    "ResolvedProfile",
    "SubagentMode",
    "SubagentOutcome",
    "SubagentProgress",
    "SubagentResult",
    "SubagentRuntime",
    "SubagentState",
    "SubagentStatus",
    "SubagentToolActivity",
    "StuckPattern",
    "SubagentControls",
    "SubagentToolStatus",
    "SubagentUsage",
    "ToolEndStatus",
    "subagent_depth",
]
