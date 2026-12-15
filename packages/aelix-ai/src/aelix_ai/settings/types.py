"""Settings dataclass tree — Sprint 6h₇b · Phase 5a-iii-β · §B.

Pi parity: ``packages/coding-agent/src/core/settings-manager.ts:8-113``
(SHA ``734e08edf82ff315bc3d96472a6ebfa69a1d8016``).

Mirrors the Pi ``Settings`` interface + 10 nested type interfaces +
``PackageSource`` union (total 11 nested types) as Python dataclasses.

Conventions (Sprint 6h₇b §B):

- All dataclasses are ``@dataclass`` (mutable per Pi parity — Pi uses
  plain TypeScript object literals which are mutable).
- Every field defaults to ``None`` (the Pi ``?:`` optional marker maps
  to ``Optional[T] = None``).
- Enumerated strings use :data:`typing.Literal`.
- :data:`PackageSource` is :data:`typing.Union` of :class:`str` and
  :class:`PackageSourceObject` (Pi line 66-74).
- ``DEFAULT_THINKING_LEVEL`` is ``"medium"`` (Pi ``defaults.ts``).
- The ``snake_case`` field names map to Pi's ``camelCase`` via the
  :func:`settings_to_dict` / :func:`settings_from_dict` boundary
  helpers in :mod:`aelix_ai.settings.settings_manager`. Internal Python
  code uses ``snake_case``; on-disk JSON stays Pi-shaped ``camelCase``
  for parity.

Aelix-retained env vars (NOT renamed in 6h₇b — Phase 5b TUI surface
concern):

- ``PI_CLEAR_ON_SHRINK`` — fallback for ``terminal.clearOnShrink``.
- ``PI_HARDWARE_CURSOR`` — fallback for ``showHardwareCursor``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal

#: Pi parity ``defaults.ts``: ``DEFAULT_THINKING_LEVEL: ThinkingLevel = "medium"``.
DEFAULT_THINKING_LEVEL: Final[str] = "medium"

#: Cap on the NORMAL tool-card output body (issue #66, aelix-original). It has
#: exactly two consumers and they must agree, which is why the number lives
#: here and not in either of them: ``SettingsManager.get_tool_card_max_lines``
#: (what an unset ``toolCardMaxLines`` returns) and the ``EventRenderer`` seed
#: in ``aelix_coding_agent.tui.render`` (what governs when that getter is
#: unavailable). 5, lowered from 12 by #247 (owner decision, beta.2): measured
#: on an 80-column terminal, a 40-line result went from 14 screen rows to 7.
#: NOT a repo-wide pattern — most defaults are still spelled where they are
#: used; this one is shared because it was two literals in two packages with
#: nothing holding them together. They had not in fact diverged — both were
#: born 12 in ``8f27bf1`` and were still 12 when #247 moved them — but no gate
#: could have noticed if they had. The separate 40-line diff/error cap is
#: unrelated and stays 40 (ADR-0112).
DEFAULT_TOOL_CARD_MAX_LINES: Final[int] = 5

# === String-literal types (Pi `settings-manager.ts:80-105` and Aelix additions) ===
ThinkingLevel = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]

DefaultProjectTrust = Literal["ask", "always", "never"]
"""Pi parity: ``settings-manager.ts:61`` ``DefaultProjectTrust``. The persisted
``defaultProjectTrust`` GLOBAL setting (issue #5) — how to resolve trust for a
project with no stored decision and no extension vote: ``"ask"`` (default,
interactive prompt), ``"always"`` (auto-trust), ``"never"`` (auto-deny)."""
SteeringMode = Literal["all", "one-at-a-time"]
FollowUpMode = Literal["all", "one-at-a-time"]
DoubleEscapeAction = Literal["fork", "tree", "none"]
TreeFilterMode = Literal[
    "default", "no-tools", "user-only", "labeled-only", "all"
]
TransportSetting = Literal["auto", "sse", "websocket"]
CompletedThinkingDisplay = Literal["full", "collapsed"]
ResumeTranscript = Literal["recent", "all"]
"""``resumeTranscript`` (#951, ADR-0328): what a resumed session paints in the
TUI — ``"recent"`` (default) the last messages of the active branch since the
last compaction, ``"all"`` every one of them. Display only: the model's context
is the same either way."""


# === 11 nested types (Pi `settings-manager.ts:8-74`) ===


@dataclass
class CompactionSettings:
    """Pi parity: ``settings-manager.ts:8-12`` ``CompactionSettings``."""

    enabled: bool | None = None
    reserve_tokens: int | None = None
    keep_recent_tokens: int | None = None


@dataclass
class BranchSummarySettings:
    """Pi parity: ``settings-manager.ts:14-17`` ``BranchSummarySettings``."""

    reserve_tokens: int | None = None
    skip_prompt: bool | None = None


@dataclass
class ProviderRetrySettings:
    """Pi parity: ``settings-manager.ts:19-23`` ``ProviderRetrySettings``."""

    timeout_ms: int | None = None
    max_retries: int | None = None
    max_retry_delay_ms: int | None = None


@dataclass
class RetrySettings:
    """Pi parity: ``settings-manager.ts:25-30`` ``RetrySettings``."""

    enabled: bool | None = None
    max_retries: int | None = None
    base_delay_ms: int | None = None
    provider: ProviderRetrySettings | None = None
    max_agent_delay_ms: int | None = None  # #408, pi @ 3daa20280: the backoff's cap


@dataclass
class TerminalSettings:
    """Pi parity: ``settings-manager.ts:32-37`` ``TerminalSettings``."""

    show_images: bool | None = None
    image_width_cells: int | None = None
    clear_on_shrink: bool | None = None
    show_terminal_progress: bool | None = None


@dataclass
class ImageSettings:
    """Pi parity: ``settings-manager.ts:39-42`` ``ImageSettings``."""

    auto_resize: bool | None = None
    block_images: bool | None = None


@dataclass
class ThinkingBudgetsSettings:
    """Pi parity: ``settings-manager.ts:44-49`` ``ThinkingBudgetsSettings``.

    Plus ``xhigh`` (#250) — aelix's fifth budget tier, which pi does not
    have. The block is a settings *shape* today: nothing reads it. All five
    fields are equally unread — ``get_thinking_budgets()`` has no PRODUCT
    caller (its five call sites are all in ``tests/settings_manager/``) and
    neither provider passes ``custom_budgets`` — so the fifth field exists to
    let the shape express the tier, not to plumb it.

    The key is *accepted*, never *written*: absent means ``None`` and ``None``
    is dropped on serialize, so no ``settings.json`` — fresh or existing —
    grows an ``xhigh`` entry from this change. (#250 Codex cross-review caught
    the CHANGELOG claiming it did; the round trip is pinned in
    ``tests/settings_manager/test_settings_types.py``.)

    No ``max`` field (#433): pi's budgets stop at ``high`` too, and the budget
    path sends ``max`` with ``xhigh``'s budget (``_anthropic_transforms.
    clamp_reasoning``), so there is no sixth tier for a key to name. A
    ``thinkingBudgets.max`` in ``settings.json`` is dropped on load like any
    other key this table does not list.
    """

    minimal: int | None = None
    low: int | None = None
    medium: int | None = None
    high: int | None = None
    xhigh: int | None = None


@dataclass
class MarkdownSettings:
    """Pi parity: ``settings-manager.ts:51-53`` ``MarkdownSettings``."""

    code_block_indent: str | None = None


@dataclass
class WarningSettings:
    """Pi parity: ``settings-manager.ts:55-57`` ``WarningSettings``."""

    anthropic_extra_usage: bool | None = None


@dataclass
class FeaturesSettings:
    """Aelix-original (ADR-0197, P2): per-feature kill switches.

    GLOBAL scope only in practice — every field here gates a capability that a
    repo must not be able to switch ON for a user who never asked for it, so the
    matching getter reads ``_global_settings`` directly instead of the merged
    view. Same rule, same reason, as ``default_project_trust`` (issue #5). See
    :meth:`aelix_ai.settings.settings_manager.SettingsManager.get_features_agents`.

    ``agents`` gates agent delegation (the ``agent`` tool + ``/agents run``,
    which spawn a second aelix process). Default ``False`` through Phase 3 of
    the multi-agent spec; the getter — not this dataclass — applies it.
    """

    agents: bool | None = None


@dataclass
class PackageSourceObject:
    """Pi parity: ``settings-manager.ts:66-74`` ``PackageSource`` object form.

    Object form of the :data:`PackageSource` union — used when callers
    want to filter which sub-resources (extensions / skills / prompts /
    themes) load from the package.
    """

    source: str = ""
    extensions: list[str] | None = None
    skills: list[str] | None = None
    prompts: list[str] | None = None
    themes: list[str] | None = None


@dataclass
class ExtensionSourceObject:
    """Aelix-original (#32-A, ADR-0186): a registered extension install source.

    ``spec`` is the exact string a later ``pip install`` consumes — a git URL
    (``git+https://…``), a pip index URL (``https://pypi.example/simple``), or a
    local path. ``kind`` is one of ``"index"`` / ``"git"`` / ``"path"``. ``name``
    is the best-effort distribution / entry-point name captured after a
    successful install (``None`` until known), so ``extension update <name>`` can
    locate the source that produced ``<name>`` and reinstall it with
    ``--upgrade``.

    Deliberately DISTINCT from :class:`PackageSourceObject`: pi's ``packages`` is
    an npm-package model that bundles sub-resources
    (extensions/skills/prompts/themes) from one installed package; an aelix
    extension source describes only WHERE to install FROM. The two never merge —
    conflating them would put a ``kind`` on the npm shape and a sub-resource
    filter on the pip-source shape, both nonsensical.
    """

    spec: str = ""
    kind: str = ""
    name: str | None = None


#: Pi parity: ``settings-manager.ts:66-74`` ``PackageSource`` union.
PackageSource = str | PackageSourceObject


# === Top-level `Settings` dataclass (Pi `:76-113`) ===
# 51 optional fields — every field defaults to ``None`` so unset →
# ``None`` and getters apply per-method defaults (Pi pattern). Pi's original
# interface has 33; aelix adds a handful more (e.g. extension_sources,
# tool_card_max_lines, render_max_width, session_dir, default_project_trust,
# hide_compaction_summary, features, respect_gitignore, check_model_catalog) —
# all 51 are covered by SETTINGS_PY_TO_JSON.
# (This count has been wrong before — it read 42 while the dataclass held 41,
# then 42 while it held 43. Re-measured 2026-09-07 under #238: 43 before this
# field, 44 after, and ``len(SETTINGS_PY_TO_JSON)`` the same; 45 after #609's
# ``check_model_catalog``; 46 after #722's ``background_jobs`` — but 47 were
# there at 69e43857 when #795 recounted, 48 after its ``agents``, 49
# after #909 added ``completedThinkingDisplay``, 50 after #947's
# ``delegation``, and 51 after #951's ``resumeTranscript``;
# ``tests/core/test_agent_selection_795.py`` now recounts it.)


@dataclass
class Settings:
    """Pi parity: ``settings-manager.ts:76-113`` ``Settings`` interface.

    51 optional top-level fields (Pi's original 33 + aelix-original
    additions). Defaults are applied in the per-getter methods on
    :class:`SettingsManager` (NOT here) — this dataclass is the
    structural shape only.
    """

    last_changelog_version: str | None = None
    default_provider: str | None = None
    default_model: str | None = None
    default_thinking_level: ThinkingLevel | None = None
    transport: TransportSetting | None = None
    steering_mode: SteeringMode | None = None
    follow_up_mode: FollowUpMode | None = None
    theme: str | None = None
    compaction: CompactionSettings | None = None
    branch_summary: BranchSummarySettings | None = None
    retry: RetrySettings | None = None
    hide_thinking_block: bool | None = None
    completed_thinking_display: CompletedThinkingDisplay | None = None
    shell_path: str | None = None
    quiet_startup: bool | None = None
    shell_command_prefix: str | None = None
    npm_command: list[str] | None = None
    collapse_changelog: bool | None = None
    # AELIX-ORIGINAL, not a pi key. Pi gates its version check on the
    # ``PI_SKIP_VERSION_CHECK`` env var; ``cli/entry.py`` argues against adding
    # any new environment name (every ``os.environ`` read is a consumer a
    # hostile cwd ``.env`` may try to drive), so the off switch is a setting.
    # ``None`` means "not configured" and reads as ON — see
    # ``SettingsManager.get_check_for_updates``.
    #
    # Distinct from the telemetry decision recorded below: this sends nothing
    # about the user. It is a GET of a static public file; the server learns an
    # IP and nothing else. It creates no sink, and it must never acquire one —
    # no version, no OS, no install id in the request.
    check_for_updates: bool | None = None
    # AELIX-ORIGINAL, not a pi key (pi has no gitignore setting at all). Whether
    # the ``@`` file menu's fuzzy search asks ``fd`` to honour the ignore files.
    # ``None`` = "not configured" and reads as ON — see
    # ``SettingsManager.get_respect_gitignore``, which reads the GLOBAL cell only
    # so the ``/settings`` row cannot show a project override it failed to change.
    respect_gitignore: bool | None = None
    # AELIX-ORIGINAL (#609, ADR-0264 §10): whether the published model catalog is
    # checked at its automatic triggers (start-up, the model pickers, a ``/model``
    # miss, ``/login``). Off leaves ``aelix update --models`` as the only check.
    # ``None`` reads as ON (pi's triggers, the owner's choice of 2026-10-19), and
    # the getter reads the GLOBAL cell only, as ``respect_gitignore``'s does: a
    # project file must not decide what the global model store fetches.
    check_model_catalog: bool | None = None
    # NOTE (#111 B-2): Pi's ``enableInstallTelemetry`` is deliberately NOT
    # ported. Aelix has no telemetry sink of any kind, so carrying the key
    # advertised a capability that does not exist. An existing settings.json
    # containing ``enableInstallTelemetry`` still loads unchanged: unknown JSON
    # keys are dropped by ``_json_dict_to_settings`` (settings_manager.py:112)
    # and left untouched on disk by the merge-based persist path
    # (``_persist_scoped_settings``).
    packages: list[PackageSource] | None = None
    # Aelix-original (#32-A, ADR-0186): registered extension install sources
    # (pip index / git repo / local path). Distinct from ``packages`` (pi's
    # npm-package model). GLOBAL-scope only in practice (user-level install
    # sources), mirroring ``enabled_models``.
    extension_sources: list[ExtensionSourceObject] | None = None
    extensions: list[str] | None = None
    skills: list[str] | None = None
    prompts: list[str] | None = None
    themes: list[str] | None = None
    # Aelix-original (#795, ADR-0304): which agent profiles the model may
    # delegate to, in ADR-0279 D1's per-item grammar (``+name`` / ``-name`` /
    # ``!glob`` / ``±path``). NOT ``features.agents`` (whether delegation exists
    # at all) and not ``backgroundJobs.limits.agents`` (a job count).
    agents: list[str] | None = None
    # pi's ``defaultTools`` (``settings-manager.ts``), with the aelix base of
    # every tool on (#510, ADR-0283): plain names replace the BUILT-IN set,
    # ``+name`` / ``-name`` turn any tool on or off, in order; a project list
    # with a plain name replaces the global one, one of only ``±`` entries
    # adds to it. ``None`` (absent) is every tool on; ``[]`` is pi's "no
    # built-ins" and is kept distinct — the evaluator is
    # ``aelix_coding_agent.core.tool_selection``.
    default_tools: list[str] | None = None
    enable_skill_commands: bool | None = None
    terminal: TerminalSettings | None = None
    images: ImageSettings | None = None
    enabled_models: list[str] | None = None
    double_escape_action: DoubleEscapeAction | None = None
    tree_filter_mode: TreeFilterMode | None = None
    thinking_budgets: ThinkingBudgetsSettings | None = None
    editor_padding_x: int | None = None
    autocomplete_max_visible: int | None = None
    # Issue #66 (TUI polish) — aelix-original: configurable cap on the NORMAL
    # tool-card output body (the separate 40-line diff/error cap is unaffected).
    # Clamped to ``[3, 40]`` in the setter; when unset the getter applies
    # ``DEFAULT_TOOL_CARD_MAX_LINES`` (5 since #247).
    tool_card_max_lines: int | None = None
    render_max_width: int | None = None
    show_hardware_cursor: bool | None = None
    markdown: MarkdownSettings | None = None
    warnings: WarningSettings | None = None
    session_dir: str | None = None
    # Issue #5 — pi ``settings-manager.ts:96`` ``defaultProjectTrust`` (GLOBAL
    # setting only; read GLOBAL-scope, never merged — a project must not be able
    # to self-elevate via its own settings.json). Default applied in the getter.
    # "GLOBAL scope" is a LOCATION as much as a scope: it holds only while a
    # repo cannot repoint the global file, which is what ``_DOTENV_LOCKED`` in
    # ``cli/runtime_bootstrap.py`` enforces (ADR-0203).
    default_project_trust: DefaultProjectTrust | None = None
    # Aelix-original (TUI): hide the post-compaction summary from the transcript.
    # When True, ``/compact`` shows only a terse confirmation line instead of the
    # full summary panel, and the persisted compaction-summary message is
    # collapsed to a one-line marker on transcript replay. The summary ALWAYS
    # stays in the LLM context (this only gates DISPLAY). Default applied in the
    # getter (False = visible, matching prior behavior).
    hide_compaction_summary: bool | None = None
    # Aelix-original (#951, ADR-0328): what a resumed session paints in the TUI,
    # ``"recent"`` (the default, applied in the getter) or ``"all"``. Gates
    # DISPLAY only; the model's context is the whole branch either way.
    resume_transcript: ResumeTranscript | None = None
    # Aelix-original (#76, ADR-0192): default-catalog opt-out tombstone — the
    # list of normalized default-catalog URL identities the user has suppressed
    # via ``source remove``. GLOBAL-only (a project must not silently opt a user
    # out of the built-in catalog). Identity-scoped so an env repoint escapes a
    # stale tombstone. Default applied in the getter (empty list = none opted out).
    suppressed_default_catalogs: list[str] | None = None
    # Aelix-original (ADR-0197, P2): per-feature kill switches. Read GLOBAL-scope
    # only (never merged) for the same self-elevation reason as
    # ``default_project_trust`` above — a cloned repo shipping its own
    # ``.aelix/settings.json`` must not be able to switch a gated capability ON.
    # Same precondition as above: the repo must also be unable to choose WHICH
    # file is global (``_DOTENV_LOCKED``, ADR-0203).
    # Defaults applied in the getters.
    features: FeaturesSettings | None = None
    # AELIX-ORIGINAL (#722, ADR-0293): background-job admission bounds,
    # ``{"limits": {"<kind settings key>": int}, "maxTotal": int | null}``,
    # and (#778) the off switch ``"enabled": bool``, read once at start.
    # A plain dict, not a nested class: the keys under ``limits`` are the
    # settings keys kinds register, which this module cannot list. Read from the
    # GLOBAL scope only (``SettingsManager.get_background_jobs_settings``), as
    # ``features`` is — a trusted repo must not raise its own limits — and only
    # while background jobs are active (``jobs/activation.py``).
    background_jobs: dict[str, Any] | None = None
    # AELIX-ORIGINAL (#947, ADR-0325): how many delegated agents the model may
    # start, ``{"maxPerPrompt": int, "maxPerSession": int | null}``. A plain
    # dict for the reason ``background_jobs`` is one: the keys, their defaults
    # and their ranges belong to the ``aelix_agents`` extension
    # (``aelix_agents/limits.py``), which validates what it reads. Read from
    # the GLOBAL scope only (``SettingsManager.get_delegation_settings``): a
    # trusted repo must not raise its own limits.
    delegation: dict[str, Any] | None = None


SettingsScope = Literal["global", "project"]
"""Pi parity: ``settings-manager.ts:146`` ``SettingsScope``."""


@dataclass(frozen=True)
class SettingsError:
    """Pi parity: ``settings-manager.ts:152-155`` ``SettingsError``.

    Carries the scope (``"global"`` / ``"project"``) plus the underlying
    exception so :meth:`SettingsManager.drain_errors` consumers can
    triage load/save failures by source.
    """

    scope: SettingsScope
    error: BaseException


# === camelCase <-> snake_case maps for JSON boundary ===
# Pi JSON files use camelCase verbatim; Aelix internals use snake_case
# per project convention. Boundary translation happens at JSON read /
# write points only — never inside the dataclass tree.

#: Mapping of dataclass attribute -> Pi JSON key (camelCase).
SETTINGS_PY_TO_JSON: Final[dict[str, str]] = {
    "last_changelog_version": "lastChangelogVersion",
    "default_provider": "defaultProvider",
    "default_model": "defaultModel",
    "default_thinking_level": "defaultThinkingLevel",
    "transport": "transport",
    "steering_mode": "steeringMode",
    "follow_up_mode": "followUpMode",
    "theme": "theme",
    "compaction": "compaction",
    "branch_summary": "branchSummary",
    "retry": "retry",
    "hide_thinking_block": "hideThinkingBlock",
    "completed_thinking_display": "completedThinkingDisplay",
    "shell_path": "shellPath",
    "quiet_startup": "quietStartup",
    "shell_command_prefix": "shellCommandPrefix",
    "npm_command": "npmCommand",
    "collapse_changelog": "collapseChangelog",
    "check_for_updates": "checkForUpdates",
    "respect_gitignore": "respectGitignore",
    "check_model_catalog": "checkModelCatalog",
    "packages": "packages",
    "extension_sources": "extensionSources",
    "extensions": "extensions",
    "skills": "skills",
    "prompts": "prompts",
    "themes": "themes",
    # #795 (ADR-0304): the agent-profile on/off list; without this entry the
    # loader drops the key silently, as it does any key absent from this table.
    "agents": "agents",
    "default_tools": "defaultTools",
    "enable_skill_commands": "enableSkillCommands",
    "terminal": "terminal",
    "images": "images",
    "enabled_models": "enabledModels",
    "double_escape_action": "doubleEscapeAction",
    "tree_filter_mode": "treeFilterMode",
    "thinking_budgets": "thinkingBudgets",
    "editor_padding_x": "editorPaddingX",
    "autocomplete_max_visible": "autocompleteMaxVisible",
    "tool_card_max_lines": "toolCardMaxLines",
    "render_max_width": "renderMaxWidth",
    "show_hardware_cursor": "showHardwareCursor",
    "markdown": "markdown",
    "warnings": "warnings",
    "session_dir": "sessionDir",
    "default_project_trust": "defaultProjectTrust",
    "hide_compaction_summary": "hideCompactionSummary",
    "resume_transcript": "resumeTranscript",
    "suppressed_default_catalogs": "suppressedDefaultCatalogs",
    # Aelix-original (ADR-0197): already a single lowercase word, so the
    # camelCase boundary is an identity mapping — it still MUST be listed here,
    # because ``_json_dict_to_settings`` (settings_manager.py:112) drops any JSON
    # key absent from this table SILENTLY.
    "features": "features",
    # Aelix-original (#722, ADR-0293): a plain dict, see the field.
    "background_jobs": "backgroundJobs",
    # Aelix-original (#947, ADR-0325): a plain dict, see the field.
    "delegation": "delegation",
}


SETTINGS_JSON_TO_PY: Final[dict[str, str]] = {
    v: k for k, v in SETTINGS_PY_TO_JSON.items()
}


#: Mapping for nested dataclass attribute names -> Pi JSON keys.
#: Keyed by dataclass type name to keep the boundary table compact.
NESTED_PY_TO_JSON: Final[dict[str, dict[str, str]]] = {
    "CompactionSettings": {
        "enabled": "enabled",
        "reserve_tokens": "reserveTokens",
        "keep_recent_tokens": "keepRecentTokens",
    },
    "BranchSummarySettings": {
        "reserve_tokens": "reserveTokens",
        "skip_prompt": "skipPrompt",
    },
    "ProviderRetrySettings": {
        "timeout_ms": "timeoutMs",
        "max_retries": "maxRetries",
        "max_retry_delay_ms": "maxRetryDelayMs",
    },
    "RetrySettings": {
        "enabled": "enabled",
        "max_retries": "maxRetries",
        "base_delay_ms": "baseDelayMs",
        "provider": "provider",
        "max_agent_delay_ms": "maxAgentDelayMs",
    },
    "TerminalSettings": {
        "show_images": "showImages",
        "image_width_cells": "imageWidthCells",
        "clear_on_shrink": "clearOnShrink",
        "show_terminal_progress": "showTerminalProgress",
    },
    "ImageSettings": {
        "auto_resize": "autoResize",
        "block_images": "blockImages",
    },
    "ThinkingBudgetsSettings": {
        "minimal": "minimal",
        "low": "low",
        "medium": "medium",
        "high": "high",
        # #250: identity mapping, but it MUST be listed — ``_json_dict_to_nested``
        # drops any JSON key absent from this table SILENTLY.
        "xhigh": "xhigh",
    },
    "MarkdownSettings": {
        "code_block_indent": "codeBlockIndent",
    },
    "WarningSettings": {
        "anthropic_extra_usage": "anthropicExtraUsage",
    },
    "FeaturesSettings": {
        "agents": "agents",
    },
    "PackageSourceObject": {
        "source": "source",
        "extensions": "extensions",
        "skills": "skills",
        "prompts": "prompts",
        "themes": "themes",
    },
    "ExtensionSourceObject": {
        "spec": "spec",
        "kind": "kind",
        "name": "name",
    },
}


NESTED_JSON_TO_PY: Final[dict[str, dict[str, str]]] = {
    cls: {v: k for k, v in m.items()}
    for cls, m in NESTED_PY_TO_JSON.items()
}


# === Top-level field -> nested dataclass class map ===
# Used by the JSON boundary converter to know which fields are objects
# that need recursive hydration into nested dataclasses.
SETTINGS_NESTED_CLASSES: Final[dict[str, type]] = {
    "compaction": CompactionSettings,
    "branch_summary": BranchSummarySettings,
    "retry": RetrySettings,
    "terminal": TerminalSettings,
    "images": ImageSettings,
    "thinking_budgets": ThinkingBudgetsSettings,
    "markdown": MarkdownSettings,
    "warnings": WarningSettings,
    # Aelix-original (ADR-0197): without this row ``features`` would hydrate as a
    # raw ``dict`` and ``SettingsManager.get_features_agents``'s attribute read
    # would raise on load.
    "features": FeaturesSettings,
}


__all__ = [
    "DEFAULT_THINKING_LEVEL",
    "DEFAULT_TOOL_CARD_MAX_LINES",
    "NESTED_JSON_TO_PY",
    "NESTED_PY_TO_JSON",
    "SETTINGS_JSON_TO_PY",
    "SETTINGS_NESTED_CLASSES",
    "SETTINGS_PY_TO_JSON",
    "BranchSummarySettings",
    "CompactionSettings",
    "CompletedThinkingDisplay",
    "DefaultProjectTrust",
    "ResumeTranscript",
    "DoubleEscapeAction",
    "ExtensionSourceObject",
    "FeaturesSettings",
    "FollowUpMode",
    "ImageSettings",
    "MarkdownSettings",
    "PackageSource",
    "PackageSourceObject",
    "ProviderRetrySettings",
    "RetrySettings",
    "Settings",
    "SettingsError",
    "SettingsScope",
    "SteeringMode",
    "TerminalSettings",
    "ThinkingBudgetsSettings",
    "ThinkingLevel",
    "TransportSetting",
    "TreeFilterMode",
    "WarningSettings",
]
