"""Pi parity: ``cli/args.ts`` (354 LOC hand-rolled linear parser).

Sprint 6h₆ (Phase 5a-i, ADR-0089, P-386). Hand-rolled — NOT argparse,
NOT click. Pi parses 30+ optional flags in a single linear ``for`` loop
with manual lookahead. Three features ``argparse`` / ``click`` cannot
cleanly express:

1. ``--print`` opportunistic positional eat (peek next token; swallow
   when it does NOT start with ``@`` / ``-``).
2. ``--list-models [search]`` ambiguous optional value.
3. Unknown ``--ext-flag value`` extension passthrough → recorded on
   :attr:`Args.unknown_flags`.

Pi line citation: ``cli/args.ts:1-354`` at SHA
``734e08edf82ff315bc3d96472a6ebfa69a1d8016``.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, cast

from aelix_coding_agent.builtin.permission_mode import PermissionMode

from .config import APP_NAME, VERSION

if TYPE_CHECKING:
    from typing import TextIO

ModeLiteral = Literal["text", "json", "rpc"]
"""Pi parity: ``Args.mode`` union (``cli/args.ts``)."""

VALID_THINKING_LEVELS: tuple[str, ...] = (
    "off",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
"""Pi parity: ``cli/args.ts`` ``VALID_THINKING_LEVELS`` (``max`` since ``pi@fbdd46389``; #433)."""

VALID_MODES: tuple[str, ...] = ("text", "json", "rpc")

# Shared lexical arity for the flat parser and the root-command classifier.
# Required values deliberately include flag-shaped tokens: changing that
# existing agent grammar is outside #289 (ADR-0261).
REQUIRED_VALUE_FLAGS = frozenset(
    {
        "--mode",
        "--provider",
        "--model",
        "--models",
        "--api-key",
        "--require-registration-route",
        "--system-prompt",
        "--append-system-prompt",
        "--system-prompt-file",
        "--append-system-prompt-file",
        "--agent",
        "--agent-file",
        "--session",
        "--fork",
        "--session-dir",
        "--tools",
        "-t",
        "--exclude-tools",
        "-xt",
        "--thinking",
        "--permission-mode",
        "--extension",
        "-e",
        "--trust-extension-path",
        "--skill",
        "--prompt-template",
        "--theme",
        "--export",
    }
)
PRINT_FLAGS = frozenset({"--print", "-p"})
OPTIONAL_VALUE_FLAGS = frozenset({"--resume", "-r", "--list-models"})
FLAG_ONLY_FLAGS = frozenset(
    {
        "--help",
        "-h",
        "--version",
        "-v",
        "--continue",
        "-c",
        "--no-session",
        "--no-tools",
        "-nt",
        "--no-builtin-tools",
        "-nbt",
        "--agents",
        "--no-agents",
        "--no-extensions",
        "-ne",
        "--approve",
        "-a",
        "--no-approve",
        "-na",
        "--no-skills",
        "-ns",
        "--no-context-files",
        "-nc",
        "--offline",
    }
)
_KNOWN_FLAGS = REQUIRED_VALUE_FLAGS | PRINT_FLAGS | OPTIONAL_VALUE_FLAGS | FLAG_ONLY_FLAGS
"""Every registered option — a diagnostic may name one of these, never another token."""

RootCommand = Literal["extension", "docs", "status", "update", "sessions"]
# #434 (ADR-0264 §4.6): ``update`` (``aelix update --models``) is the fourth; until
# then ``aelix update`` was a one-word prompt. ``aelix -- update`` and
# ``aelix -p update`` still send the word. #952 (ADR-0329): ``sessions`` is the
# fifth, and ``aelix -- sessions`` still sends the word.
ROOT_COMMANDS: tuple[RootCommand, ...] = ("extension", "docs", "status", "update", "sessions")

REMOVED_FLAGS: dict[str, str] = {
    "--verbose": "it never enabled any logging",
    "--no-themes": "it never disabled any theme",
    "--no-prompt-templates": "it never disabled any prompt template",
    "-np": "it never disabled any prompt template",
}
"""Flags deleted for being inert, kept here only to fail LOUDLY.

Each was parsed into an :class:`Args` field that nothing outside this module
ever read, while ``--help`` advertised it as a working feature. Deleting the
parse arms alone would have been worse than leaving them: an unrecognised
``--name`` falls into the unknown-EXTENSION-flag branch below, which swallows
the following token as the flag's value — so ``aelix --verbose "my prompt"``
would record ``{"verbose": "my prompt"}`` and run with NO prompt at all, no
error, no output the user asked for. A hard diagnostic is the only honest
exit; it also matches what the short spelling ``-np`` already did by falling
through to the unknown-short-flag branch.
"""

VALID_PERMISSION_MODES: tuple[str, ...] = tuple(m.value for m in PermissionMode)
"""Aelix-original (ADR-0197 §(e)) — accepted ``--permission-mode`` values.

DERIVED from :class:`PermissionMode` instead of re-spelled, so the parser can
never accept a posture the gate does not know (or reject one it does): a new
cycle entry lands in both places at once. Mirrors the
:data:`VALID_THINKING_LEVELS` / :data:`VALID_MODES` house pattern.
"""


def _option_takes_value(argv: list[str], index: int) -> bool:
    """The existing parser's lookahead, without interpreting or exposing values."""
    arg = argv[index]
    if index + 1 == len(argv):
        return False
    value = argv[index + 1]
    if arg in REQUIRED_VALUE_FLAGS:
        return True
    if arg in PRINT_FLAGS:
        return not value.startswith("@") and (not value.startswith("-") or value.startswith("---"))
    if arg in ("--resume", "-r"):
        return bool(value) and not value.startswith(("-", "@"))
    if arg == "--list-models":
        return not value.startswith(("-", "@"))
    if (
        arg.startswith("--")
        and "=" not in arg
        and arg not in FLAG_ONLY_FLAGS
        and arg not in REMOVED_FLAGS
    ):
        return not value.startswith(("-", "@"))
    return False


@dataclass(frozen=True)
class RootCommandRoute:
    """A command at the first unconsumed positional, or its safe usage error."""

    command: RootCommand
    index: int
    rejected_options: tuple[str, ...]


def classify_root_command(argv: list[str]) -> RootCommandRoute | None:
    """Pure routing: only ``--offline`` may precede a root command (#289).

    Values, an explicit print message, ``@file``, a started ordinary prompt,
    and bare ``--`` belong to agent parsing. An unknown long option followed
    immediately by a command is ambiguous, so reject rather than silently
    consuming the command as an extension flag's optional value.
    """
    index = 0
    rejected: list[str] = []
    known = REQUIRED_VALUE_FLAGS | PRINT_FLAGS | OPTIONAL_VALUE_FLAGS | FLAG_ONLY_FLAGS
    while index < len(argv):
        arg = argv[index]
        if arg == "--" or arg.startswith("@"):
            return None
        if arg in ROOT_COMMANDS:
            return RootCommandRoute(cast(RootCommand, arg), index, tuple(dict.fromkeys(rejected)))
        if not arg.startswith("-") or arg == "-":
            return None
        takes_value = _option_takes_value(argv, index)
        if arg in PRINT_FLAGS and takes_value:
            return None
        if arg != "--offline":
            name = arg.split("=", 1)[0]
            # Unknown input may itself contain a path/credential. Diagnostics
            # name registered options only, never values or arbitrary tokens.
            rejected.append(name if name in known or name in REMOVED_FLAGS else "<unknown option>")
        if (
            takes_value
            and arg.startswith("--")
            and arg not in known
            and argv[index + 1] in ROOT_COMMANDS
        ):
            return RootCommandRoute(
                cast(RootCommand, argv[index + 1]), index + 1, tuple(dict.fromkeys(rejected))
            )
        index += 2 if takes_value else 1
    return None


@dataclass
class Args:
    """Pi parity: ``Args`` interface (``cli/args.ts``).

    Carries every flag from the Pi inventory. Defaults match Pi's
    ``undefined`` (Python :data:`None`) / ``false`` semantics. The
    :attr:`messages` list is mutated by :func:`build_initial_message`'s
    ``.shift()`` parity (Pi side-effect, P-388).
    """

    # Mode + IO
    mode: ModeLiteral = "text"
    """Pi parity: ``--mode <text|json|rpc>``. Default ``"text"``."""

    print_mode: bool = False
    """Pi parity: ``--print`` / ``-p``."""

    # Session
    continue_session: bool = False
    """Pi parity: ``--continue`` / ``-c``."""

    resume: bool = False
    """Pi parity: ``--resume`` / ``-r``."""

    resume_id: str | None = None
    """Optional ``--resume <id>`` session id/prefix. ``None`` = interactive
    picker (Pi ``--resume`` takes an optional value)."""

    no_session: bool = False
    """Pi parity: ``--no-session``."""

    session: str | None = None
    """Pi parity: ``--session <path>``."""

    fork: str | None = None
    """Pi parity: ``--fork <entry_id>``."""

    session_dir: str | None = None
    """Pi parity: ``--session-dir <path>``."""

    # Model
    provider: str | None = None
    """Pi parity: ``--provider <id>``; requires ``--model`` (#368, ``cli/entry.py``)."""

    model: str | None = None
    """Pi parity: ``--model <id>``."""

    models: list[str] = field(default_factory=list)
    """Pi parity: ``--models <csv>`` — comma-split."""

    api_key: str | None = None
    """Pi parity: ``--api-key <key>``."""

    thinking: str | None = None
    """Pi parity: ``--thinking <off|minimal|low|medium|high|xhigh|max>``."""

    # Prompt
    system_prompt: str | None = None
    """Pi parity: ``--system-prompt <text>``."""

    append_system_prompt: list[str] = field(default_factory=list)
    """Pi parity: ``--append-system-prompt <text>`` (repeatable)."""

    system_prompt_file: str | None = None
    """Aelix-original (ADR-0196): ``--system-prompt-file <path>`` — replace
    semantics. ``--system-prompt`` takes a LITERAL string (the parser branch
    below), which overflows ``ARG_MAX`` and leaks in ``ps`` for a long body —
    and an agent profile's body routinely IS a long body.

    Normalized into :attr:`system_prompt` by ``entry._apply_prompt_files``;
    the literal ``--system-prompt`` always wins when both are supplied."""

    append_system_prompt_files: list[str] = field(default_factory=list)
    """Aelix-original (ADR-0196): ``--append-system-prompt-file <path>``
    (repeatable). Normalized into :attr:`append_system_prompt` by
    ``entry._apply_prompt_files``, landing AFTER the string-appends."""

    # Discovery provenance, refreshed by the prompt resolvers (ADR-0257).
    system_prompt_source_path: str | None = None
    append_system_prompt_source_path: str | None = None
    profile_append_system_prompt: str | None = None
    """The profile-only chunk, distinguished from explicit CLI appends."""

    # Agent profile (aelix-original, ADR-0196)
    agent: str | None = None
    """Aelix-original (ADR-0196): ``--agent <name>`` — whole-session identity.

    Resolved against ``~/.aelix/agent/agents/`` then ``<cwd>/.aelix/agents/``
    (the latter only when the project is trusted). Mutually exclusive with
    :attr:`agent_file`; an unresolvable name is fatal, never a warning —
    running under an identity other than the one requested is a safety
    problem."""

    agent_file: str | None = None
    """Aelix-original (ADR-0196): ``--agent-file <path>``.

    Scope is decided by resolved-path containment, NOT by this flag, so a
    path under ``<cwd>`` is still a *project* profile and still faces the
    trust gate + confirmation prompt."""

    # Tools / Extensions
    no_tools: bool = False
    """Pi parity: ``--no-tools`` / ``-nt``."""

    no_builtin_tools: bool = False
    """Pi parity: ``--no-builtin-tools`` / ``-nbt``."""

    tools: list[str] = field(default_factory=list)
    """Pi parity: ``--tools <csv>``."""

    exclude_tools: list[str] = field(default_factory=list)
    """Pi ``--exclude-tools`` / ``-xt <csv>`` (#510, ADR-0283): names and ``*``
    patterns removed from the registry for this run — built-in, extension and
    MCP tools alike. Repeating the flag adds to the list (pi keeps the last)."""

    extensions: list[str] = field(default_factory=list)
    """Pi parity: ``--extension <name>`` / ``-e`` (repeatable)."""

    no_extensions: bool = False
    """Pi parity: ``--no-extensions`` / ``-ne``."""

    registration_route: str | None = None
    """Internal delegated explicit-owner requirement: only a route digest, never a URL."""

    trust_extension_paths: list[str] = field(default_factory=list)
    """Aelix-original (issue #91 provenance gate) — ``--trust-extension-path
    <dist-name>`` (repeatable).

    The ``aelix.extensions`` entry-point tier REFUSES any endpoint whose
    distribution resolves outside the interpreter's real site directories — the
    ``git clone && python -m`` / editable-``.pth`` / ``PYTHONPATH`` RCE surface,
    where a repo-committed ``.dist-info`` would otherwise be discovered and its
    ``contributes.mcp_servers`` spawned before a line of it is imported. This
    flag is the escape hatch for the legitimate ``pip install -e .`` developer:
    each value is a distribution name (PEP 503 normalised) explicitly vouched
    for. It is a CLI argument on PURPOSE — an env var could be injected by the
    very ``cwd`` ``.env`` admission-control vector ADR-0203 just closed — and it
    names SPECIFIC packs, never a blanket 'trust everything' that would reopen
    the hole."""

    studio_session_writer: bool = False
    rpc_session_lock_nonce: str | None = None

    permission_mode: str | None = None
    """Aelix-original (ADR-0197 §(e)) — seeds :class:`PermissionPosture` at
    startup. :data:`None` keeps the DEFAULT posture. A bogus value WARNS via
    :attr:`diagnostics` and drops (mirrors ``--thinking``, ``args.py:752-769``)
    — a typo must not abort a session already launching.

    SECURITY: a delegated child receives this from the spawner, which computes
    it with ``aelix_agents.posture.child_permission_mode`` — a CLAMP against the
    parent's live posture — optionally raised by ONE explicit human answer at
    the spawn-time consent dialog, never above ``auto-accept-edits`` and never
    for a project-scoped profile (ADR-0197 §(e)/§(i)). The whole child-authority
    guarantee is therefore argv-shaped, which is why
    ``tests/cli/test_permission_mode_flag.py`` pins that this exact spelling
    PARSES: the unknown-``--``-flag branch below swallows a typo into
    :attr:`unknown_flags` with NO diagnostic (contrast the ``Unknown short
    flag`` error), so a renamed flag would silently hand the child an
    auto-approving DEFAULT posture (review finding B10)."""

    agents_override: bool | None = None
    """Aelix-original (ADR-0197 §(b)) — ``--agents`` → :data:`True`,
    ``--no-agents`` → :data:`False`, absent → :data:`None`.

    :data:`None` falls through to the global ``[features] agents`` setting
    (default :data:`False` in P2). The spawner passes ``--no-agents`` to every
    child so a delegated agent cannot itself delegate even if the user's global
    flag is on — belt to the ``MAX_SUBAGENT_DEPTH`` guard, not a replacement."""

    project_trust_override: bool | None = None
    """Pi parity: ``--approve`` / ``-a`` (True), ``--no-approve`` / ``-na``
    (False) — Sprint P0 #10 Project Trust (``args.ts:180-183``).

    :data:`None` = no override (resolve via the trust store / prompt /
    deny-by-default); :data:`True` = trust project-local ``.aelix``
    resources for this run; :data:`False` = ignore them for this run.
    Short-circuits :func:`resolve_project_trusted` (no prompt, no
    persistence).

    "project-local resources" means exactly the families
    :func:`has_trust_requiring_project_resources` gates — ``.aelix/extensions``,
    ``.aelix/mcp.json``, ``.aelix/agents``, and since ADR-0214 ``.aelix/skills``
    and ``.aelix/prompt-templates``. It does **not** cover ``AGENTS.md``, which
    is ungated by design (pi parity: markdown context, not code) and suppressed
    by ``--no-context-files`` instead (#160). The ``--help`` line used to read
    "Ignore project-local files for this run", which a user wanting "do not let
    this cloned repo influence the agent" would reasonably read as covering
    AGENTS.md — measured, it does not: ``--no-approve`` still puts the repo's
    AGENTS.md into the system prompt.

    That is now SETTLED rather than open. #121 / ADR-0217 decided to keep the
    injection trust-independent (pi ``docs/security.md:27``; pi itself added
    context files to its trust manager at ``89a9220``/v0.79.0 and removed them
    again at ``5cb4f59``/v0.79.1 four days later). What did change is that the
    text is no longer injected *verbatim*: it is XML-escaped inside pi's
    ``<project_context>`` fence, so a hostile file can no longer forge its way
    out of the boundary (``agent_context.discover_context_files``)."""

    skills: list[str] = field(default_factory=list)
    """Pi parity: ``--skill <path>`` (repeatable).

    Aelix divergence (ADR-0196): entries are **paths**, not installable
    names. ``entry._resolve_skill_tiers`` (``cli/entry.py:1561-1604``) resolves
    each entry against ``cwd`` when relative and scans it as a skill
    directory (or the parent of a ``SKILL.md``); Aelix has no skill package
    manager, so a bare *name* silently resolves to a non-existent directory
    that :func:`load_skills` skips without a diagnostic. The help text said
    ``<name>`` until ADR-0196 and that lie is what produced the agent-profile
    spec's ``skills: [python-recon]`` example."""

    no_skills: bool = False
    """Pi parity: ``--no-skills`` / ``-ns``."""

    prompt_templates: list[str] = field(default_factory=list)
    """Pi ``--prompt-template``, narrowed to a PATH (repeatable) — #115.

    Pi's flag takes a template *name*, which presupposes a template package
    manager aelix does not have; ``--skill`` above takes a path for exactly the
    same reason. Read by ``entry._resolve_prompt_template_sources``. Until #115 it
    was read by NOTHING while ``--help`` advertised it as working, which is the
    same defect that got ``--no-prompt-templates`` deleted into
    :data:`REMOVED_FLAGS`.
    """

    themes: list[str] = field(default_factory=list)
    """Pi parity: ``--theme <name>`` (repeatable)."""

    no_context_files: bool = False
    """Pi parity: ``--no-context-files`` / ``-nc``."""

    # Misc
    export: str | None = None
    """Pi parity: ``--export <path>``."""

    list_models: str | bool | None = None
    """Pi parity: ``--list-models [search]``.

    :data:`None` = absent, :data:`True` = no pattern supplied,
    :class:`str` = pattern.
    """

    offline: bool = False
    """Pi parity: ``--offline``."""

    help: bool = False
    """Pi parity: ``--help`` / ``-h``."""

    version: bool = False
    """Pi parity: ``--version`` / ``-v``."""

    # Always-present collections
    messages: list[str] = field(default_factory=list)
    """Pi parity: plain positional args (Pi ``messages``).

    Side-effect: :func:`build_initial_message` mutates this list via
    ``.pop(0)`` to mirror Pi's ``.shift()`` semantics (P-388).
    """

    file_args: list[str] = field(default_factory=list)
    """Pi parity: ``@file`` positional args (Pi ``fileArgs``)."""

    unknown_flags: dict[str, str | bool] = field(default_factory=dict)
    """Pi parity: unknown ``--ext-flag`` passthrough (Pi
    ``unknownFlags: Map<string, boolean | string>``)."""

    provided: set[str] = field(default_factory=set)
    """Aelix-original (ADR-0196): names of :class:`Args` fields the user
    EXPLICITLY set on the command line.

    Required because every other field is a plain default with no "unset"
    sentinel (``--tools ''`` yields ``[]``, indistinguishable from "not
    supplied"; ``--no-tools`` yields ``False``, ditto), so the rule "an
    explicit CLI flag always wins over an agent profile" is otherwise
    unenforceable — the overlay cannot tell a user's choice from a default.

    Only branches an agent profile can overlay are recorded, plus the two
    prompt-file flags and ``--agent`` / ``--agent-file`` themselves.
    ``--thinking`` is recorded ONLY when the level validates, matching the
    parser's warn-and-drop behaviour: a rejected level leaves the field at
    its default, so claiming the user "provided" it would let a bad flag
    veto the profile's valid one.

    NOT part of the parsed-value surface — provenance, not a value. Exclude
    it from whole-``Args`` comparisons."""

    diagnostics: list[dict[str, str]] = field(default_factory=list)
    """Pi parity: ``diagnostics: Array<{type, message}>``.

    Each entry is ``{"type": "error" | "warning", "message": "..."}``.
    """

    command_inbox: str | None = None
    """Aelix-original (#123, ADR-0306): the version of the command inbox a
    delegation parent asked this process to serve on its stdin, from the hidden
    ``--command-inbox=<version>`` flag (:data:`COMMAND_INBOX_FLAG`); :data:`None`
    for every launch that did not carry it. Not in ``--help``: the flag is a
    private parent-to-child request, as ``AELIX_JOBS_PROTOCOL`` is, never a
    user's. With it, ``cli/entry.py`` reads no prompt from stdin at all and
    print mode serves JSONL commands there instead (``modes/print_inbox.py``).
    A version this build does not serve is an error diagnostic, so the child
    ends at launch with it on stderr, which the parent's fallback chain reads."""


COMMAND_INBOX_FLAG = "--command-inbox"
"""The hidden flag a delegation parent passes (#123, ADR-0306); ``=<version>``."""

COMMAND_INBOX_VERSION = "1"
"""ADR-0306's inbox version. The parent renders it into the flag for a row that does
not ask it about approvals (``aelix_agents.print_channel.build_child_argv``)."""

COMMAND_INBOX_APPROVALS = "2"
"""ADR-0306's inbox plus the approval back-channel (#612, ADR-0308): the child writes
an ``approval_request`` line where its gate would ask, and serves ``approval``. The
parent renders it for a row that asks it (``SpawnPlan.asks_parent``); with no
fallback to ``1`` (K10)."""

COMMAND_INBOX_VERSIONS = (COMMAND_INBOX_VERSION, COMMAND_INBOX_APPROVALS)
"""Every inbox version this build serves; the child refuses any other at launch."""


def _take_command_inbox(argv: list[str], parsed: Args) -> list[str]:
    """Lift ``--command-inbox=<version>`` out of ``argv`` before the main loop (#123).

    A pre-pass rather than one more ``elif`` in :func:`parse_args`, which is
    listed in ``complexity-baseline.json`` and may not rise. The last spelling
    wins; a bare ``--command-inbox`` or an unknown version is refused as an
    error diagnostic. Every other token is returned as it was, in order.
    """

    kept: list[str] = []
    for index, arg in enumerate(argv):
        if arg == "--":
            kept.extend(argv[index:])
            break
        name, sep, value = arg.partition("=")
        if name != COMMAND_INBOX_FLAG:
            kept.append(arg)
            continue
        if not sep or value not in COMMAND_INBOX_VERSIONS:
            parsed.diagnostics.append(
                {
                    "type": "error",
                    "message": (
                        f"{COMMAND_INBOX_FLAG}={value or ''} names a command inbox "
                        f"version this aelix does not serve; it serves "
                        f"{' and '.join(COMMAND_INBOX_VERSIONS)}"
                    ),
                }
            )
            continue
        parsed.command_inbox = value
    return kept


def parse_args(argv: list[str]) -> Args:
    """Pi parity: ``parseArgs`` (``cli/args.ts``).

    Hand-rolled linear loop with manual lookahead. Per P-386 the
    ``argparse`` / ``click`` ecosystems cannot cleanly express the
    three Pi-specific features (opportunistic positional eat,
    ambiguous optional ``--list-models`` value, unknown extension
    flag passthrough), so Aelix mirrors Pi byte-for-byte.
    """

    parsed = Args()
    # #123 — the hidden inbox flag, lifted out before the loop (no new branch here).
    argv = _take_command_inbox(argv, parsed)
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        takes_value = _option_takes_value(argv, i)
        if arg == "--":
            for positional in argv[i + 1 :]:
                if positional.startswith("@"):
                    parsed.file_args.append(positional[1:])
                else:
                    parsed.messages.append(positional)
            break
        elif arg in ("--help", "-h"):
            parsed.help = True
        elif arg in ("--version", "-v"):
            parsed.version = True
        elif arg == "--mode":
            i = _parse_mode(parsed, argv, i)
        elif arg.startswith(("--session-writer-kind=", "--rpc-session-lock-errors=")):
            _parse_session_lock_option(parsed, arg)
        elif arg in ("--print", "-p"):
            parsed.print_mode = True
            # Pi parity: ``args.ts:123-129`` opportunistic positional eat.
            # Peek the next token — swallow as a message UNLESS it begins
            # with ``@`` (file arg). Flags (``-``) are excluded BUT the
            # ``---`` triple-dash escape (P-396) lets messages that
            # legitimately start with ``---`` pass through positionally.
            if takes_value:
                parsed.messages.append(argv[i + 1])
                i += 1
        elif arg in ("--continue", "-c"):
            parsed.continue_session = True
        elif arg in ("--resume", "-r"):
            parsed.resume = True
            # Optional session id/prefix: opportunistically swallow the next
            # token as the id UNLESS it is a flag (``-``) or a ``@file``
            # positional (mirrors the ``--print`` peek). ``-r`` with no id →
            # interactive picker.
            if takes_value:
                parsed.resume_id = argv[i + 1]
                i += 1
        elif arg == "--provider":
            if takes_value:
                parsed.provider = argv[i + 1]
                parsed.provided.add("provider")
                i += 1
        elif arg == "--model":
            if takes_value:
                parsed.model = argv[i + 1]
                parsed.provided.add("model")
                i += 1
        elif arg == "--models":
            if takes_value:
                parsed.models = [s.strip() for s in argv[i + 1].split(",") if s.strip()]
                i += 1
        elif arg == "--api-key":
            if takes_value:
                parsed.api_key = argv[i + 1]
                i += 1
        elif arg == "--require-registration-route":
            if takes_value:
                parsed.registration_route = argv[i + 1]
                parsed.provided.add("registration_route")
                i += 1
            else:
                parsed.diagnostics.append({"type": "error", "message": "--require-registration-route requires a route digest"})
        elif arg == "--system-prompt":
            if takes_value:
                parsed.system_prompt = argv[i + 1]
                parsed.provided.add("system_prompt")
                i += 1
        elif arg == "--append-system-prompt":
            if takes_value:
                parsed.append_system_prompt.append(argv[i + 1])
                parsed.provided.add("append_system_prompt")
                i += 1
        elif arg == "--system-prompt-file":
            # Aelix-original (ADR-0196). Sibling of ``--system-prompt``: the
            # file's TEXT is normalized into ``system_prompt`` downstream
            # (``entry._apply_prompt_files``), not here, because parse_args
            # must stay pure — it has no cwd, no stderr contract and no way
            # to fail a run.
            if takes_value:
                parsed.system_prompt_file = argv[i + 1]
                parsed.provided.add("system_prompt_file")
                i += 1
        elif arg == "--append-system-prompt-file":
            # Aelix-original (ADR-0196), repeatable like its string twin.
            if takes_value:
                parsed.append_system_prompt_files.append(argv[i + 1])
                parsed.provided.add("append_system_prompt_files")
                i += 1
        elif arg == "--agent":
            # Aelix-original (ADR-0196) — named agent profile. Resolution,
            # the trust gate and the confirmation prompt all live in
            # ``cli/entry.py``; the parser only records the request.
            if takes_value:
                parsed.agent = argv[i + 1]
                parsed.provided.add("agent")
                i += 1
        elif arg == "--agent-file":
            # Aelix-original (ADR-0196) — profile at an explicit path.
            if takes_value:
                parsed.agent_file = argv[i + 1]
                parsed.provided.add("agent_file")
                i += 1
        elif arg == "--no-session":
            parsed.no_session = True
        elif arg == "--session":
            if takes_value:
                parsed.session = argv[i + 1]
                i += 1
        elif arg == "--fork":
            if takes_value:
                parsed.fork = argv[i + 1]
                i += 1
        elif arg == "--session-dir":
            if takes_value:
                parsed.session_dir = argv[i + 1]
                i += 1
        elif arg in ("--no-tools", "-nt"):
            parsed.no_tools = True
            parsed.provided.add("no_tools")
        elif arg in ("--no-builtin-tools", "-nbt"):
            parsed.no_builtin_tools = True
            parsed.provided.add("no_builtin_tools")
        elif arg in ("--exclude-tools", "-xt"):
            if takes_value:
                value = argv[i + 1]
                if value.startswith("-"):
                    # pi takes the next argument whatever it is (#510 verify V7):
                    # ``-xt --tools read`` excludes a tool named ``--tools`` —
                    # none — and ``read`` becomes the message. A safety flag
                    # that excludes nothing says so. Only a flag is named:
                    # anything else may be a value nobody should see echoed.
                    shown = f" {value}" if value in _KNOWN_FLAGS else ""
                    parsed.diagnostics.append(
                        {
                            "type": "warning",
                            "message": (
                                f"--exclude-tools took the next argument{shown} as the "
                                "tools to exclude; it starts with '-' and names no tool. "
                                "Put the names right after it: --exclude-tools bash,edit"
                            ),
                        }
                    )
                for name in (s.strip() for s in value.split(",")):
                    if name and name not in parsed.exclude_tools:
                        parsed.exclude_tools.append(name)
                parsed.provided.add("exclude_tools")
                i += 1
        elif arg in ("--tools", "-t"):
            if takes_value:
                parsed.tools = [s.strip() for s in argv[i + 1].split(",") if s.strip()]
                # Recorded even when the CSV is empty (``--tools ''`` → []):
                # provenance is about the FLAG, not the value, and that empty
                # case is precisely the one a plain default cannot express.
                parsed.provided.add("tools")
                i += 1
        elif arg == "--thinking":
            if takes_value:
                level = argv[i + 1]
                if level in VALID_THINKING_LEVELS:
                    parsed.thinking = level
                    # Only a VALID level counts as provided (ADR-0196) — the
                    # invalid branch below warns and drops, leaving the field
                    # at its default, so recording it would let a typo veto an
                    # agent profile's valid ``thinking:``.
                    parsed.provided.add("thinking")
                else:
                    parsed.diagnostics.append(
                        {
                            "type": "warning",
                            "message": f"Invalid --thinking level: {level}",
                        }
                    )
                i += 1
        elif arg == "--permission-mode":
            # Aelix-original (ADR-0197 §(e)). Seeds the startup posture. The
            # spawner ALWAYS passes this explicitly to a delegated child, so
            # this branch is the enforcement point for the child-authority
            # clamp — see the SECURITY note on ``Args.permission_mode``.
            if takes_value:
                value = argv[i + 1]
                if value in VALID_PERMISSION_MODES:
                    parsed.permission_mode = value
                    parsed.provided.add("permission_mode")
                else:
                    # Mirrors --thinking (args.py:752-768): warn + drop, never
                    # abort. A typo must not kill a session already launching,
                    # and must NOT record as "provided" — a rejected value
                    # leaves the field at its default, so claiming the user
                    # supplied it would let a bad flag veto a valid overlay.
                    parsed.diagnostics.append(
                        {
                            "type": "warning",
                            "message": f"Invalid --permission-mode: {value}",
                        }
                    )
                i += 1
        elif arg == "--agents":
            # Aelix-original (ADR-0197 §(b)) — run-scoped delegation override.
            # Precedence (applied in ``cli/entry.py``): ``--no-agents`` >
            # ``--agents`` > the global ``[features] agents`` setting.
            #
            # ``--no-agents`` IS STICKY, and this guard is what makes that
            # documented precedence true (P2 review, MEDIUM #11). The loop used
            # to assign in both branches, so the real rule was last-flag-wins:
            # measured, ``['--no-agents', '--agents']`` with the global setting
            # ON yielded ``enabled=True`` where both this comment and
            # ``entry.py::_agents_delegation_enabled`` promise ``False``. Not
            # reachable through the spawner — ``build_child_argv`` appends
            # ``--no-agents`` last and no profile field can emit ``--agents`` —
            # but a wrapper script or shell alias pinning ``--no-agents`` could
            # be silently re-opened by a later ``--agents``, and OFF is the
            # direction that must win a contradiction.
            if parsed.agents_override is not False:
                parsed.agents_override = True
        elif arg == "--no-agents":
            parsed.agents_override = False
        elif arg in ("--extension", "-e"):
            if takes_value:
                parsed.extensions.append(argv[i + 1])
                parsed.provided.add("extensions")
                i += 1
        elif arg in ("--no-extensions", "-ne"):
            parsed.no_extensions = True
            parsed.provided.add("no_extensions")
        elif arg == "--trust-extension-path":
            # Issue #91 provenance gate — name a distribution to allow despite
            # it resolving outside the environment site directories (the
            # 'pip install -e .' developer escape hatch).
            if takes_value:
                parsed.trust_extension_paths.append(argv[i + 1])
                parsed.provided.add("trust_extension_paths")
                i += 1
        elif arg in ("--approve", "-a"):
            # Pi parity: ``args.ts:180`` — trust project-local files this run.
            parsed.project_trust_override = True
        elif arg in ("--no-approve", "-na"):
            # Pi parity: ``args.ts:182`` — ignore project-local files this run.
            parsed.project_trust_override = False
        elif arg == "--skill":
            if takes_value:
                parsed.skills.append(argv[i + 1])
                parsed.provided.add("skills")
                i += 1
        elif arg in ("--no-skills", "-ns"):
            parsed.no_skills = True
            parsed.provided.add("no_skills")
        elif arg == "--prompt-template":
            if takes_value:
                parsed.prompt_templates.append(argv[i + 1])
                i += 1
        elif arg == "--theme":
            if takes_value:
                parsed.themes.append(argv[i + 1])
                i += 1
        elif arg in ("--no-context-files", "-nc"):
            parsed.no_context_files = True
            parsed.provided.add("no_context_files")
        elif arg == "--export":
            if takes_value:
                parsed.export = argv[i + 1]
                i += 1
        elif arg == "--list-models":
            # Pi parity: ``args.ts:154-160`` ambiguous optional pattern.
            # Both ``-`` AND ``@`` are excluded (P-397) so ``@file`` args
            # are NOT eaten as the search pattern — they must remain in
            # ``file_args`` for downstream processing.
            if takes_value:
                parsed.list_models = argv[i + 1]
                i += 1
            else:
                parsed.list_models = True
        elif arg == "--offline":
            parsed.offline = True
        elif arg.startswith("@"):
            # Pi parity: ``@file`` positional.
            parsed.file_args.append(arg[1:])
        elif arg.split("=", 1)[0] in REMOVED_FLAGS:
            # Checked BEFORE the unknown-extension-flag branch on purpose —
            # see :data:`REMOVED_FLAGS`. Reached by both spellings, so
            # ``--verbose`` and ``-np`` fail the same way.
            _removed = arg.split("=", 1)[0]
            parsed.diagnostics.append(
                {
                    "type": "error",
                    "message": (
                        f"{_removed} was removed: {REMOVED_FLAGS[_removed]}. "
                        "Drop it from the command line."
                    ),
                }
            )
        elif arg.startswith("--"):
            # Pi parity: ``args.ts:167-180`` unknown extension flag.
            # Three sub-cases:
            #   1. ``--key=value`` — split on first ``=``.
            #   2. ``--key value`` — peek next token, swallow when it's
            #      neither a flag (``-``) nor a file arg (``@``); the
            #      ``@`` exclusion (P-398) keeps ``@file`` arguments in
            #      ``file_args`` instead of consuming them as the value.
            #   3. ``--key`` (boolean) — record as True.
            if "=" in arg:
                key, val = arg[2:].split("=", 1)
                parsed.unknown_flags[key] = val
                if key == "exclude-tools":
                    # Pi parity keeps this an extension flag, which excludes
                    # nothing — for a safety flag, not silently (#510 verify V7).
                    parsed.diagnostics.append(
                        {
                            "type": "warning",
                            "message": (
                                "--exclude-tools=… is not read as --exclude-tools and "
                                "excludes nothing; write it with a space: --exclude-tools bash"
                            ),
                        }
                    )
            elif takes_value:
                parsed.unknown_flags[arg[2:]] = argv[i + 1]
                i += 1
            else:
                parsed.unknown_flags[arg[2:]] = True
        elif arg.startswith("-") and len(arg) > 1:
            # Unknown short flag — Pi diagnostic.
            parsed.diagnostics.append({"type": "error", "message": f"Unknown short flag: {arg}"})
        else:
            # Plain positional → message.
            parsed.messages.append(arg)
        i += 1
    _validate_session_lock_options(parsed)
    return parsed


def _parse_mode(parsed: Args, argv: list[str], index: int) -> int:
    value = argv[index + 1] if index + 1 < len(argv) else None
    if value in VALID_MODES:
        parsed.mode = cast("Literal['text', 'json', 'rpc']", value)
        return index + 1
    message = "--mode requires a value" if value is None else f"Invalid --mode value: {value}"
    parsed.diagnostics.append({"type": "error", "message": message})
    return index if value is None else index + 1


def _parse_session_lock_option(parsed: Args, arg: str) -> None:
    option, _, value = arg.partition("=")
    if option == "--session-writer-kind" and value == "studio" and not parsed.studio_session_writer:
        parsed.studio_session_writer = True
        return
    if (
        option == "--rpc-session-lock-errors"
        and re.fullmatch("[0-9a-f]{32}", value)
        and parsed.rpc_session_lock_nonce is None
    ):
        parsed.rpc_session_lock_nonce = value
        return
    parsed.diagnostics.append({"type": "error", "message": f"Invalid or duplicate {option}"})


def _validate_session_lock_options(parsed: Args) -> None:
    if parsed.mode != "rpc" and (parsed.studio_session_writer or parsed.rpc_session_lock_nonce):
        parsed.diagnostics.append(
            {"type": "error", "message": "Session writer attribution options require --mode rpc"}
        )


def print_help(out: TextIO | None = None) -> None:
    """Pi parity: ``printHelp`` (``cli/args.ts``).

    Emits ``APP_NAME``-substituted help text. Aelix-additive note:
    extension-supplied help flags are NOT yet enumerated (Pi's
    ``extensionFlags`` plumbing depends on the extension loader, which
    is wired through the harness — out of scope for Sprint 6h₆).

    ``out`` defaults to the *current* :attr:`sys.stdout` (resolved at
    call time, NOT at definition time) so test harnesses that swap
    stdout via ``capsys`` capture the help text correctly.
    """

    stream: TextIO = out if out is not None else sys.stdout

    text = f"""Usage: {APP_NAME} [options] [@file ...] [message ...]
       {APP_NAME} [--offline ...] <extension|docs|status|update|sessions> [command arguments]

Root commands:
  Only --offline may precede a command; other launch options are usage errors.
  status/docs accept --offline before the command, not after it.
  A leading --offline lets update --models run and skip the refresh.
  Use -p status or -- status for an intentional agent prompt.
  -- ends agent options; following tokens are messages or @files.

Modes:
  (default)             Interactive mode (Phase 5b — TUI carry-forward)
  --print, -p [msg]     One-shot print mode (stdout response)
  --mode text           Text output (default). On a TTY use --print for one-shot execution.
  --mode json           Line-delimited JSON event stream
  --mode rpc            Headless JSONL command/response protocol

Session:
  --continue, -c        Continue the most recent session that has a conversation
  --resume, -r [<id>]   Resume a session by id/prefix, or pick interactively
  --no-session          Run with an in-memory session (not persisted)
  --session <path|session-id-prefix>  Open a specific session
  --fork <path|session-id-prefix>     Fork an existing session
  --session-dir <path>  Override the sessions root directory
  {APP_NAME} sessions --help  List, archive, remove, restore and prune saved sessions

Model:
  --provider <id>       Provider to search for --model (requires --model)
  --model <id>          Model id
  --models <csv>        Comma-separated model id list
  --api-key <key>       Inline API key
  --thinking <level>    off | minimal | low | medium | high | xhigh | max

Prompt:
  --system-prompt <text>          Replace the default system prompt
  --append-system-prompt <text>   Append to the system prompt (repeatable)
  --system-prompt-file <path>     Replace the system prompt from a file
  --append-system-prompt-file <path>
                                  Append to the system prompt from a file (repeatable)

Agent profiles:
  --agent <name>                  Run under a named agent profile
  --agent-file <path>             Run under a profile at an explicit path

Tools / Extensions:
  --no-tools, -nt                 Disable all tools
  --no-builtin-tools, -nbt        Disable built-in tools only
  --tools, -t <csv>               Restrict tools to this comma-separated list.
                                  Built-ins (lowercase, case-sensitive): bash,
                                  edit, find, grep, ls, read, write, plus job
                                  and job_stop when background jobs are available.
                                  --no-builtin-tools covers that same set.
                                  Extension and MCP tool names are valid here too.
  --exclude-tools, -xt <csv>      Remove these tools for this run: names or
                                  patterns with * (quote them: -xt 'github__*').
                                  Applies to all tools, MCP tools included, and
                                  wins over --tools; repeatable. Delegated
                                  agents get the same list. /tool cannot turn
                                  them back on; settings "defaultTools" sets
                                  what is on by default.
  --extension, -e <path>          Load extension (repeatable)
  --no-extensions, -ne            Skip project, global and installed extension
                                  discovery. Explicit -e paths still load.
                                  Guardrail, Permission and Status stay active.
                                  Agent delegation has its own switch.
  --trust-extension-path <dist>   Allow an entry-point pack installed outside
                                  site-packages (e.g. 'pip install -e .');
                                  names one distribution (repeatable)
  --approve, -a                   Trust this project's .aelix resources for this
                                  run (extensions, MCP servers, agent profiles,
                                  skills, prompt templates)
  --no-approve, -na               Do not trust them for this run. Note AGENTS.md
                                  is NOT covered — use --no-context-files
  --permission-mode <mode>        default | auto-accept-edits | plan | yolo | auto
  --agents / --no-agents          Enable/disable agent delegation for this run
  --skill <path>                  Enable skill (repeatable)
  --no-skills, -ns                Disable all skills
  --prompt-template <path>        Enable prompt templates from a dir (repeatable)
  --theme <name>                  Enable theme (repeatable)
  --no-context-files, -nc         Skip auto-discovered AGENTS.md context

Misc:
  --export <session.jsonl> [out.html]  Export the named session file to HTML
  --list-models [pattern]         List available catalog rows (optional fuzzy filter)
  --offline                       Skip the rg/fd binary download, the HTTP(S)
                                  catalog fetch, index-less pypi installs, and
                                  update checks (same as PI_OFFLINE=1).
                                  Registered Git-over-SSH catalogs can still
                                  refresh. Explicit Git sources can contact
                                  their remotes.
                                  Path and Git installs without an explicit or
                                  registered index resolve dependencies without
                                  package indexes.
                                  Provider/LLM calls are NOT affected.
  --update                        Install the newest release now, the way this
                                  aelix was installed, and exit (only --offline
                                  goes with it; an open aelix keeps its version
                                  until it restarts)
  --help, -h                      Show this help
  --version, -v                   Show version ({VERSION})

Subcommands:
  docs [<topic>]                  Read the user guides bundled in this install
                                  (no network); bare = list, --search/-s TERM
  status                          Report what a launch here would be: version,
                                  project trust, which extensions load;
                                  --json --no-extensions
  update --models                 Refresh the model catalogs now (the published
                                  catalog of models this release does not ship)
  extension install <target>      Install an extension via pip (path | git-url |
                                  package[==version]); --yes --index-url --offline
  extension source add <src>      Register an install source (path | git-url |
                                  index-url); register-only (add ≠ install)
  extension source list|remove    List / remove registered sources
  extension list                  List installed extensions (entry-point ledger)
  extension verify [<name>]       Report why a pack's manifest was/wasn't bound
                                  (--trust-extension-path DIST to allow one)
  extension discover [<query>]    Browse / search the advisory catalogs (#65);
                                  --refresh --offline --no-default-catalog
  extension discover install      Install an extension advertised by a catalog
    <name>                        (--catalog CAT; plus the `install` flags)
  extension update [<name>]       Reinstall recorded source(s) with --upgrade
  extension remove <name>         Uninstall the extension's distribution
  extension keygen                Generate a publisher Ed25519 signing key (#67)
  extension sign <artifact>       Write a detached .aelixsig signature (--key <id>)
  extension trust add|list|       Manage trusted verification keys
    remove|revoke                 (install --require-signature to enforce provenance)

File arguments:
  @<path>                         Inline file content into the first message
"""
    print(text, file=stream)


__all__ = [
    "COMMAND_INBOX_APPROVALS",
    "COMMAND_INBOX_FLAG",
    "COMMAND_INBOX_VERSION",
    "COMMAND_INBOX_VERSIONS",
    "Args",
    "ModeLiteral",
    "VALID_MODES",
    "VALID_PERMISSION_MODES",
    "VALID_THINKING_LEVELS",
    "parse_args",
    "print_help",
]
