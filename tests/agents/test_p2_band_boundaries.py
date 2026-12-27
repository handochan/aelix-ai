"""ADR-0197 (P2) — the machine gate for the 3-band rule.

P2's whole architecture is a placement claim: ``aelix-agent-core`` (kernel) gets
**zero** delegation surface, ``aelix_coding_agent`` (product-core) gets the
CONTRACT and nothing that spawns or consents, and every process-creating and
consent-taking line lives in the bundled ``aelix_agents`` extension. Reviews
cannot hold that line across six workstreams; these tests can.

P3 (ADR-0199) adds the two cap assertions S9 asks for. Fan-out multiplies the
number of numbers involved — concurrency, wall clock, task size, per-prompt
budget — and every one of them is a bound the EXTENSION chose, so every one of
them is a fresh chance to put policy one band too low.

Deliberately structural, not behavioural — they read the source tree, so they
stay meaningful in any checkout and after the branch merges (finding I6, which
retired the earlier ``main...HEAD`` gate: ``.github/workflows/ci.yml:40-41``
checks out shallow with no ``with:`` block, so that gate ERRORED on CI and went
vacuous once merged).
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KERNEL_SRC = REPO_ROOT / "packages" / "aelix-agent-core" / "src"
PRODUCT_CORE_SRC = (
    REPO_ROOT / "packages" / "aelix-coding-agent" / "src" / "aelix_coding_agent"
)

# Every spelling of the P2 seam. ``subagent`` is matched case-INSENSITIVELY so
# one entry covers ``SubagentRuntime``, ``bind_subagents`` and
# ``AELIX_SUBAGENT_DEPTH``; ``aelix_agents`` is the extension package itself.
_KERNEL_FORBIDDEN_CI = ("subagent",)
_KERNEL_FORBIDDEN = ("aelix_agents",)

# The three product-core files that legitimately create processes today, all of
# them pre-P2 and none of them delegation: the RPC client's server launcher and
# the two bash/tool executors. Re-verified against the tree — these are the ONLY
# files with a hit, so any NEW entry is a band violation by construction.
_SPAWN_ALLOWLIST = (
    "rpc/rpc_client.py",
    "tools/",
    # #124 (ADR-0323), amended deliberately: ``aelix --update`` and the TUI's
    # "Update now" run the installer (or ``uv tool``/``pipx``/``pip``) for aelix
    # itself. No agent, no child argv, no delegation: nothing in ``aelix_agents``
    # could own it, and the update has no subagent runtime to choose.
    "self_update.py",
)

# ``create_subprocess_exec`` / ``subprocess.Popen`` / ``os.fork``.
#
# Matched on the DOTTED path, not the final attribute: product-core already has
# six unrelated ``.fork(...)`` calls (session forking — ``tui/shell.py:1742``,
# ``rpc/rpc_mode.py:1688``, ``extensions/command_context.py:116``), so a
# bare-name match would fire on them and this gate would have to be weakened
# the first time it ran. Receiverless spellings are accepted for the two names
# that can legitimately be imported directly.
_SPAWN_CALL_SUFFIXES = (
    "create_subprocess_exec",
    "subprocess.Popen",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.posix_spawnp",
)
_SPAWN_CALL_EXACT = frozenset({"create_subprocess_exec", "Popen", "fork"})

# KNOWN GAP, stated rather than hidden: ``asyncio.create_subprocess_shell`` is
# NOT in the set. ``extensions/subprocess_hooks.py:178`` already calls it and is
# outside the allowlist, so including it would make this gate red on arrival.
# The P2 spawner uses ``create_subprocess_exec`` (argv, never a shell string),
# so the gate covers the real drift path; widening it means first re-homing or
# allowlisting that pre-existing call.

# ADR-0197 §(i): consent is EXTENSION policy. Product-core may surface a refusal
# the extension already made; it may never author one.
_CONSENT_TOKENS = ("SpawnGrant", "request_spawn_consent")

# === S9 — the cap allowlist ==================================================
#
# ADR-0197 verbatim: "Explicitly NOT done ... any spawn behaviour, CAP, registry
# or consent policy in product-core". Nothing gated that until P3, and
# ``MAX_SUBAGENT_DEPTH`` sits in ``subagent_contract.py`` as the precedent a
# future author would cite for putting ``MAX_CONCURRENCY`` beside it. This is
# the largest un-gated drift path in the phase, so it is an EXACT-SET assertion
# rather than a prefix rule: adding a cap to product-core has to be a deliberate
# edit to this list, made while reading the reason below.
#
# Measured against the whole package: these thirteen and nothing else.
_PRODUCT_CORE_CAP_ALLOWLIST = frozenset(
    {
        "MAX_SUBAGENT_DEPTH",  # subagent_contract.py — the P2 depth guard
        "MIN_SUPPORTED_CONTRACT_VERSION",  # subagent_contract.py — a version, not a cap
        "MAX_CATALOG_BYTES",  # cli/extension_catalog.py — pre-P2, unrelated
        "MAX_CATALOG_ENTRIES",  # cli/extension_catalog.py — pre-P2, unrelated
        "GIT_CLONE_TIMEOUT",  # cli/extension_catalog.py — pre-P2, unrelated
        "MAX_METADATA_BYTES",  # cli/extension_catalog.py — #68 index generator, a
        # decompression-bomb OOM guard on a dist's METADATA read; same category as
        # its three siblings above, NOT a delegation cap (governance-reviewed).
        "MAX_FEED_BYTES",  # update_check.py — the same posture toward a remote
        # document as the four catalog constants above: a read bound on ONE
        # first-party JSON file so a broken or hostile host cannot stream
        # forever. Not a delegation cap, and nothing in ``aelix_agents`` can act
        # on it. Amended deliberately rather than renamed: the ADR-0201 note
        # below rejects both the leading underscore and the euphemism, and the
        # escape it chose instead (make it the extension's number) has no
        # meaning for a constant no extension participates in.
        "APPROVAL_REQUEST_MAX_BYTES",  # modes/print_inbox.py — #612 (ADR-0308, contract
        # r5 §7.1): a FRAMING bound on one line of the child's approval protocol (1 MiB),
        # kept under ``aelix_agents.stream.MAX_LINE_BYTES`` so the parent never drops a
        # request silently. It is the CHILD's wire, in product core because print mode
        # writes it; it bounds no delegation (not concurrency, time, task size or budget),
        # and no subagent runtime chooses it. Amended deliberately.
        "MAX_INSTALLER_BYTES",  # self_update.py — #124 (ADR-0323): a read bound on
        # the one installer script ``aelix --update`` downloads, the same posture as
        # ``MAX_FEED_BYTES`` above toward a remote document. Not a delegation cap.
        "MAX_PROMPT_FILE_BYTES",  # cli/system_prompt_files.py — #287's regular
        # local prompt-file read bound, shared with explicit prompt-file flags.
        # It cannot limit delegated tasks or spawn behavior; it prevents a
        # directory/device/oversized file from wedging discovery at startup.
        "DEFAULT_MAX_BYTES",  # tools/_truncate.py — pre-P2, tool output
        "DEFAULT_MAX_LINES",  # tools/_truncate.py — pre-P2, tool output
        "GREP_MAX_LINE_LENGTH",  # tools/_truncate.py — pre-P2, tool output
        "STDERR_MAX_BYTES",  # rpc/rpc_client.py — pre-P2, rpc plumbing
        "DEFAULT_SEND_TIMEOUT_MS",  # rpc/rpc_client.py — pre-P2, rpc plumbing
        "DEFAULT_WAIT_FOR_IDLE_MS",  # rpc/rpc_client.py — pre-P2, rpc plumbing
        "SHUTDOWN_SIGTERM_TIMEOUT_MS",  # rpc/rpc_client.py — pre-P2, rpc plumbing
        "STARTUP_GRACE_MS",  # rpc/rpc_client.py — pre-P2, rpc plumbing
        # ADR-0293, #722 (#611 S1b). ADR-0008's gate as ADR-0293 amends it names
        # these two as "the expressly allowed host-safety invariants": one
        # immutable hard maximum per kind and one across kinds, which no
        # ``backgroundJobs`` setting can exceed. They bound EVERY kind the
        # kind-agnostic job service admits — not delegation's own default, which
        # stays its client's declaration (``KindCapabilities.default_bound``).
        "HARD_MAX_PER_KIND",  # jobs/admission.py
        "HARD_MAX_TOTAL",  # jobs/admission.py
        # The bound on one fully framed notice (16 KiB, ADR-0293): a framing
        # bound on what the model reads, of the same category as the RPC
        # framing budgets ADR-0201 discusses below, applied to every kind alike.
        "NOTICE_MAX_BYTES",  # jobs/notice.py
        # ADR-0309 D4 (#655): framing bounds for a CLI-RPC transcript reply
        # and the raw bytes of its one optional message fragment.
        "TRANSCRIPT_REPLY_MAX_BYTES",  # rpc/control_transcript.py
        "TRANSCRIPT_PART_MAX_BYTES",  # rpc/control_transcript.py
        # ADR-0201 added NO entry here, deliberately. The RPC sprint needed a
        # per-line framing budget and a reader limit, and every idiomatic name
        # for either trips ``_CAP_NAME_RE``. Both workarounds are wrong: a name
        # that hides what the constant is defeats the gate that exists to catch
        # exactly that drift, and a leading underscore exempts it silently
        # (see the ``startswith('_')`` skip below). So both are PARAMETERS with
        # ``None`` defaults and the numbers live in the bundled extension
        # (``stream.MAX_LINE_BYTES``, ``print_channel.STREAM_LIMIT_BYTES``),
        # which is where the band rule wants a policy number anyway.
        #
        # A FRAMING cap is not a DELEGATION cap — but this list cannot tell
        # them apart, so the right move was to not need an entry.
        #
        # #434 (ADR-0264 §4.3, §4.6): the hosted model catalog's client. Read and
        # wait bounds on ONE first-party document and its local cache, the
        # posture ``MAX_FEED_BYTES`` above has toward the update feed; none bounds
        # delegation, and nothing in ``aelix_agents`` can act on them. Their
        # values are the ADR's, which a different subagent runtime has no reason
        # to choose.
        "MAX_REDIRECTS",  # hosted_catalog_source.py — HTTPS redirects followed
        "REQUEST_TIMEOUT",  # hosted_catalog_source.py — httpx's own bound
        "MAX_REMOVED",  # hosted_catalog_source.py — ids a hold's bookkeeping keeps
        "TRIGGER_TIMEOUT",  # model_refresh.py — how long a refresh trigger waits
        "LOCK_TIMEOUT",  # models_store.py — the store's sidecar lock retry bound
        # #511 round 2 (ADR-0279 D1): the bounds of the settings-list glob
        # matcher — how far one ``!glob`` entry's braces may expand, how many of
        # those may still be globs, how long it may be and how deep its groups
        # nest — so that no entry in a settings file can stall a launch. Read
        # bounds on ONE settings value, the posture of the catalog and feed
        # bounds above; nothing in ``aelix_agents`` can act on them.
        "BRACE_LIMIT",  # core/resource_filter.py
        "GLOB_ALTERNATIVE_LIMIT",  # core/resource_filter.py
        "PATTERN_LIMIT",  # core/resource_filter.py
        "NESTING_LIMIT",  # core/resource_filter.py
        # #951 (ADR-0328): the longest saved name or first message one entry of
        # the resume pickers' list cache keeps (1,024 characters), so a 300 KB
        # first prompt stays out of ``.aelix-list-cache.json``. A bound on a
        # display row's text in a local cache file; it bounds no delegation and
        # nothing in ``aelix_agents`` can act on it. Amended deliberately.
        "TEXT_CAP",  # cli/session_index.py
    }
)

# What counts as "cap-like": the NAME, not the value. ``= 2 * 2``,
# ``= int(os.environ[...])`` and ``= MAX_LIVE_CHILDREN`` are all caps, and
# ``MAX_CATALOG_BYTES`` in the shipped tree is already a non-literal, so a
# literal-only rule would be wrong against today's code, never mind tomorrow's.
#
# WIDENED after a review demonstrated the holes in the first spelling
# (``^(MAX|MIN)_|_(CAP|LIMIT|BUDGET|CEILING)$``), which let
# ``PARALLEL_TASKS = 8`` into ``subagent_contract.py`` with this file still
# green — a public, importable, cap-shaped name, and exactly the spelling a P4
# author reaching for "the number of tasks" picks. Two changes:
#
#   * ``(^|_)(MAX|MIN)_`` instead of ``^(MAX|MIN)_``, because the infix form is
#     not exotic — ``DEFAULT_MAX_BYTES`` and ``DEFAULT_MAX_LINES`` are already
#     in the tree, so ``DEFAULT_MAX_CONCURRENCY`` would have sailed through;
#   * the units and nouns a delegation bound is actually spelled in. Every one
#     of ``_TIMEOUT``, ``_MS``, ``_BYTES``, ``_TASKS``, ``_CHILDREN`` and
#     ``_CONCURRENCY`` is a suffix P3's own nine caps use.
#
# STILL A HEURISTIC, and a bare ``FANOUT = 8`` defeats it. That is why the seam
# file — the one place a delegation cap would plausibly land, because
# ``MAX_SUBAGENT_DEPTH`` is already there as the precedent — gets an exact-set
# rule below instead of a name pattern.
_CAP_NAME_RE = re.compile(
    r"(^|_)(MAX|MIN)_|_(CAP|LIMIT|BUDGET|CEILING|TIMEOUT|MS|BYTES|TASKS|CHILDREN|CONCURRENCY)$"
)

# Every public module-level constant ``subagent_contract.py`` declares today.
# NOT a cap rule: the seam is the CONTRACT, so the set of names it exports is
# small, deliberate and reviewable, and holding it exact catches a cap under any
# name at all — including the ones no pattern anticipates. Adding a genuine new
# contract constant is a one-line edit here, made while reading this paragraph.
_SEAM_CONSTANTS = frozenset(
    {
        "CONTRACT_VERSION",
        "MIN_SUPPORTED_CONTRACT_VERSION",
        "MAX_SUBAGENT_DEPTH",
        "DEPTH_ENV_VAR",
        "SUBAGENT_START",
        "SUBAGENT_TOOL",
        "SUBAGENT_END",
        # #612 (ADR-0307): the ``aelix_child`` event's closed value set, a wire
        # vocabulary like the three channel names above — not a cap.
        "CHILD_EVENTS",
    }
)

# The caps P3 introduces that still exist, every one of which belongs to
# ``aelix_agents``. (a) above catches a NEW cap invented in product-core; this
# catches one of OURS being moved there — the likelier accident, because ADR-0199
# tells the reader these numbers exist and ``subagent_contract.py`` looks like
# where constants go. All nine P3 caps were verified absent from product-core
# before this gate was written; #604 (ADR-0276) then deleted two of them,
# ``MAX_BATCH_WALL_MS`` and ``MAX_TIMEOUT_MS``, with every other delegation time
# limit, so seven remain.
_P3_CAP_NAMES = frozenset(
    {
        "MAX_CONCURRENCY",
        "MAX_PARALLEL_TASKS",
        "MAX_TASK_BYTES",
        "MAX_DELEGATIONS_PER_PROMPT",
        "MAX_LIVE_CHILDREN",
        "PARTIAL_MIN_INTERVAL_MS",
        "BATCH_TASK_PREVIEW_CHARS",
    }
)


def _python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    # ``encoding="utf-8"``, not the locale's (#333): ``_is_prose_only`` reads
    # FILE CONTENTS through ``git show``, and a Windows runner decodes with
    # cp1252, which has no ``0x81`` — the last byte of the ``₁`` in
    # ``_extension_runner.py``'s docstrings ("Sprint 6h₁"). The reader thread
    # died on it, ``stdout`` came back ``None`` and ``ast.parse`` raised
    # ``TypeError`` (CI 35952181466, both windows legs) the first time a
    # citation repair touched that file with the windows leg running.
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


# === Band 1 — the kernel =====================================================


def test_kernel_has_no_subagent_surface() -> None:
    """Zero bytes of delegation vocabulary under ``aelix-agent-core``.

    This is the content form of "kernel untouched". Unlike a git-range check it
    works in a shallow checkout, needs no remote, and stays true after the merge
    — and it was measured green before a line of P2 was written.
    """

    hits: list[str] = []
    for path in _python_files(KERNEL_SRC):
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        rel = path.relative_to(REPO_ROOT)
        hits.extend(
            f"{rel}: {token!r} (case-insensitive)"
            for token in _KERNEL_FORBIDDEN_CI
            if token in lowered
        )
        hits.extend(f"{rel}: {token!r}" for token in _KERNEL_FORBIDDEN if token in text)

    assert hits == [], (
        "the kernel must carry NO subagent surface (ADR-0008 as amended by "
        f"ADR-0197 — delegation is an extension concern): {hits}"
    )


# The kernel is frozen EXCEPT where an accepted ADR authorises a change, and
# each exception is listed here with the ADR that bought it. This is not a
# weakening: the gate below still fires on every kernel file that is not on
# this list, which is the unreviewed edit it exists to catch.
#
# ``harness/core.py`` — RPC sprint, ADR-0201 §D3. The turn terminator: an
# aborted turn emitted
# NO terminal event, so every ``agent_end``-waiting parent (``RpcClient.
# prompt_and_wait``) hung for its full 60 s, and any exception that was not an
# ``AgentHarnessError`` escaped the closure block the file already contained.
# Both are Aelix regressions against pi, whose closure block is already ported
# here and whose own comment reads "Pi parity: synthesize failure assistant
# message + emit closure events" — so this is parity RESTORATION, and it carries
# no delegation surface (``test_kernel_has_no_subagent_surface`` still guards
# that, and still passes).
#
# ``harness/core.py``, SECOND hunk — ``prompt(images=...)`` never reached the
# model. Pi builds every user message through one helper,
# ``createUserMessage(text, images)`` (``agent-harness.ts:43-45``), and uses it
# for ``prompt``, ``steer``, ``followUp`` and ``nextTurn`` alike; aelix ported
# its behaviour into ``steer`` / ``follow_up`` only, so a prompt's image was
# accepted at the signature, threaded through the input hook, and dropped one
# line later. Parity RESTORATION again, and again no delegation surface.
#
# ``pyproject.toml`` — #111 B-7, the pre-beta packaging-hygiene batch. NOT a code
# change and not an ADR-bearing one: it adds ``exclude`` lists (``.omc``,
# ``__pycache__``, ``*.pyc``, ``CLAUDE.md``, ``AGENTS.md``,
# ``aelix-session-*.html``) to this package's wheel and sdist build targets, and
# touches nothing else in the file. The hole being closed was repo-wide — a
# root-anchored ``.gitignore`` rule let a nested ``.omc/state/`` escape, and
# hatchling swept maintainer ``agent-replay-*.jsonl`` session transcripts into
# published artifacts. Every published package needs the same two stanzas or the
# fix has a hole exactly where a package was skipped, so the kernel's own
# distribution metadata is in scope for the same reason its own maintenance is:
# the band rule isolates delegation POLICY, and build-file selection is not
# policy. It adds no import, no runtime behaviour and no delegation surface —
# ``test_kernel_has_no_subagent_surface`` is unaffected and still passes.
# tests/packaging_gate/test_build_hygiene.py is the standing guard.
#
# LISTED SEPARATELY ON PURPOSE. This entry is path-based, so a second hunk in an
# already-allowlisted file passes the gate silently. The list is the record of
# WHY the kernel was opened, and a reason that is not written down is a reason
# that stops existing — which is the failure mode the RPC sprint spent itself on.
#
# ``contracts/manifest.py`` — ADR-0205, the issue #91 capability-gate family.
# DOCSTRING AND ``Field(description=...)`` ONLY: the nine ``Capabilities`` flags
# keep their names, types and ``False`` defaults, so the parsed model and every
# validator are byte-for-byte unchanged (``tests/contracts`` and the schema
# generator both confirm it — regenerating ``docs/contracts/*.schema.json``
# rewrites nothing but the new ``description`` keys).
#
# The kernel is the only place this text CAN live. Three of the nine flags are
# now enforced (``shell_exec``, ``net``, ``ui_tui_trusted``) and six remain
# documentation of intent, but all nine are identical ``= false`` lines in a
# plugin's TOML — so ``fs_write = false`` reads as a sandbox guarantee it has
# never made. ``description`` is the ONLY per-flag prose that reaches
# ``docs/contracts/manifest.schema.json``, i.e. the only channel a non-Python
# consumer (an editor's TOML schema, the web UI, a third-party packer) has for
# telling a refusal apart from a promise. Putting it in the product layer would
# leave the published contract still silent.
#
# In scope for the same reason the kernel's own maintenance is: the band rule
# isolates delegation POLICY from the kernel, and the manifest contract
# documenting its own enforcement status is not delegation policy. It adds no
# import, no runtime behaviour and no delegation surface —
# ``test_kernel_has_no_subagent_surface`` is unaffected and still passes.
# ``session/*`` — ADR-0208, the session-durability track. The JSONL session
# store lives in the kernel band and had three reproduced data-integrity
# defects: a crash-truncated line bricked ``--continue``, a valid-but-unterminated
# tail silently fused with the next append (losing the last committed turn), and
# session files were world-readable 0644 while ``auth.json`` is 0600. The
# defective code IS the kernel session layer, so the fix can live nowhere else.
# It adds no ``aelix_agents`` import, no spawn behaviour, no cap and no delegation
# surface — ``test_kernel_has_no_subagent_surface`` is unaffected and still passes
# (an independent governance review confirmed the diffs carry no delegation
# vocabulary). The single-writer lock (#46) is a follow-up and is NOT authorised here.
#
# ``README.md`` — ADR-0212, #144. THE ONLY DOCUMENTATION-ONLY ENTRY IN THIS LIST.
# The file said ``pip install aelix`` with no caveat, which is false in the
# expensive direction: measured in a clean venv, that command SUCCEEDS, installs
# five ``aelix-0.0.0a0.dist-info/*`` files and nothing else, leaves no ``aelix``
# executable, and ``import aelix`` then fails. It is this package's
# ``readme = "README.md"``, i.e. its PyPI long description, so the one README
# still carrying the false line was the one served to strangers, while its two
# siblings had already been corrected. The text can live nowhere else.
#
# This gate is path-scoped with no file-type filter, so prose trips it exactly as
# code does — which is right (a README is where delegation policy would be
# *described*), but it means the question has to be asked rather than assumed.
# Asked and answered: the change adds no import, no symbol, no runtime behaviour,
# no spawn site, no cap, no consent path and no registry, and changes no byte that
# Python parses. Delegation did not create the requirement — PyPI name reservation
# did. ``test_kernel_has_no_subagent_surface`` is unaffected and still passes.
#
# ``harness/core.py``, THIRD hunk — ADR-0306, #123. The final-steer latch:
# ``steer(final=True)`` remembers its message, ``_drain_steering`` marks it
# consumed when a drain returns it, ``_without_tools_after_final`` wraps the
# chosen stream function so the next model call carries no tools, and
# ``_request_response_is_terminal`` ends the run after it; ``abort`` clears the
# latch with the queue, every run start (``prompt``, ``prompt_notices``) lowers the consumed flag and the read-only ``final_consumed`` says it (F5). The kernel
# knows the word "final" and nothing of who asked or why: the wording, the
# child identity and the result policy stay in ``aelix_agents``
# (``command_wire.WRAP_UP_TEXT``, ``envelope._wrap_up_verdict``). No
# ``aelix_agents`` import, no spawn site, no cap, no consent path, no registry —
# ``test_kernel_has_no_subagent_surface`` is unaffected and still passes.
_KERNEL_CHANGE_ALLOWLIST = frozenset(
    {
        "packages/aelix-agent-core/src/aelix_agent_core/harness/core.py",
        "packages/aelix-agent-core/pyproject.toml",
        "packages/aelix-agent-core/src/aelix_agent_core/contracts/manifest.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/jsonl_storage.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/fs.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/jsonl_repo.py",
        # ADR-0208 amendment, #417: the loader's parse/recovery is shared with
        # resume labels, and invalid session names are skipped as schema errors.
        # No public API or delegation policy is added to jsonl_storage.py.
        # ADR-0242, #294. The three ADR-0208 session paths just above changed
        # AGAIN, and the change is recorded here for the reason the ADR-0211
        # note below gives: a path that is already listed would otherwise let a
        # second behavioural change through with no written reason. Measured on
        # ``main``: a fork interrupted part-way left a truncated session that
        # ``--continue`` resumed, and one failed append cost every turn after it
        # on the next load. ``session/fs.py`` — ``rename_file`` on the
        # ``FileSystem`` Protocol, a write-all loop for short ``os.write``
        # returns, ``O_BINARY`` descriptors (Windows session files become
        # LF-only), ``copy_file`` staged in a per-call temp and renamed over its
        # destination (the store's one fsync), and a rename refused with
        # ``PermissionError`` retried for about a second on Windows only (a
        # scanner holding the just-closed temp). ``session/jsonl_storage.py`` —
        # serialize before writing (``invalid_entry``), re-arm the healing
        # newline after ANY failed append, and ``create(entries=...)`` publishes
        # the whole file atomically. ``session/jsonl_repo.py`` —
        # ``fork``/``fork_from`` publish through that ``create`` instead of
        # looping ``append_entry``. ``entries.py``, ``storage.py`` and
        # ``session_cwd.py`` changed docstrings and comments only, which this
        # gate's prose filter already passes. Session I/O correctness only: no
        # ``aelix_agents`` import, no spawn site, no cap, no consent path, no
        # registry — ``test_kernel_has_no_subagent_surface`` is unaffected and
        # still passes. Child-session records (#199) are the first consumer of
        # the ADR's record rules and are NOT authorised by this entry.
        #
        # ADR-0092 amendment (2026-09-20), #297. ``session/jsonl_repo.py`` —
        # already listed twice above — changed a THIRD time, and the reason is
        # written here for the same reason the ADR-0242 note gives: a listed path
        # would otherwise let a behavioural change through unrecorded.
        # ``_is_valid_session_file`` read a fixed ``f.read(512)``; a fork's header
        # carries ``cwd`` AND ``parentSession`` (which embeds the encoded cwd
        # again), so under a deep directory it ran past 512 bytes, the truncated
        # first line failed ``json.loads``, and ``find_most_recent`` dropped the
        # fork — so ``--continue`` resumed the file the user had just forked away
        # from. Measured live: a 143-character cwd, a 557-byte fork header, the
        # turn in the original. It now reads the whole first line, capped at 64
        # KiB, refusing a line that reaches the cap unterminated. One private
        # module constant and one method body in the session layer: no
        # ``aelix_agents`` import, no spawn site, no cap on delegation, no consent
        # path, no registry — ``test_kernel_has_no_subagent_surface`` is
        # unaffected and still passes. The single-writer lock (#137) and the
        # empty-fork sentinel (#300) are the rest of this lane and are NOT
        # authorised by this entry.
        #
        # ADR-0079 amendment (2026-09-20), #300 — the empty-fork sentinel the
        # #297 note above explicitly withheld. ``session/repo_utils.py`` is NEW
        # to this list; ``session/__init__.py``, ``session/jsonl_repo.py`` and
        # ``runtime/agent_session_runtime.py`` are already listed and changed
        # again here, which is recorded for the reason the ADR-0242 note gives.
        # ``ForkOptions.entry_id=None`` carried two meanings at once: the
        # documented "copy the whole source session", and — arriving from
        # ``selected_entry.parent_id`` — "this entry has no parent". Forking
        # before a session's FIRST user message therefore reproduced the whole
        # session instead of starting an empty one (#300; a print-mode session
        # begins ``header → user → assistant``, so its first user message is the
        # first entry). ``FORK_FROM_ROOT`` is now the empty branch and
        # ``fork_at_leaf`` is the one conversion every "fork where I am" caller
        # makes; ``entry_id=None`` keeps meaning the whole session. Pi separates
        # the same two meanings on a different axis (``scope: "branch"`` vs
        # ``scope: "tree"``, ``session/fork-policy.ts``) and pins the same
        # outcome for the root case. A sentinel, a helper and one call site in
        # the session layer: no ``aelix_agents`` import, no spawn site, no cap on
        # delegation, no consent path, no registry —
        # ``test_kernel_has_no_subagent_surface`` is unaffected and still
        # passes. The single-writer lock (#137) is still NOT authorised here.
        #
        # ADR-0244 (2026-09-20), #137 — the single-writer lock the three notes
        # above each withheld, and the last of this lane. THE DEFECT IS REAL
        # DATA LOSS and it lives in the kernel session layer: ``append_entry``
        # reparents every entry onto a PROCESS-LOCAL ``_current_leaf_id``
        # (``session/jsonl_storage.py``), so two terminals on one session both
        # write valid JSON and one terminal's entire turn becomes an orphan
        # branch no replay ever shows again. Measured on this branch's parent:
        # appends ``A-1``, ``B-1``, ``A-2`` all land, all four lines parse, and
        # the reload replays ``['A-turn-1', 'A-turn-2']``.
        #
        # ``session/session_lock.py`` (NEW) — ``SessionWriterLock``, an OS lock
        # on a ``<session>.jsonl.lock`` sidecar. ``session/read_only.py`` (NEW)
        # — a ``SessionStorage`` wrapper whose two writes raise.
        # ``session/storage.py`` — one Literal widened with ``read_only``
        # (ADR-0035's rule; ADR-0244 is the owning ADR).
        # ``runtime/agent_session_runtime.py`` (already listed below, changed
        # again here) — two injection setters and the lock handoff across the
        # four replace APIs, so ``/new`` and ``/fork`` let go of the file they
        # leave and ``/resume`` and ``/import`` do not land on one somebody
        # else owns. ``pyproject.toml`` (already listed above, changed again
        # here) — one dependency line, ``filelock>=3.12,<5``: MIT, zero
        # transitive dependencies, one pure-python wheel, and a floor measured
        # against twelve releases rather than guessed.
        #
        # It is a kernel change because the defective code IS the kernel
        # session layer and the mechanism cannot live above it. The POLICY —
        # what the second terminal is asked, in what words, and what a
        # non-interactive run is told instead — stays in ``aelix-coding-agent``
        # and is injected through setters; the kernel learns only "a file can
        # be owned, and someone else decides what to do about it". No
        # ``aelix_agents`` import, no spawn site, no cap on delegation, no
        # consent path, no registry — ``test_kernel_has_no_subagent_surface``
        # is unaffected and still passes. Delegated child sessions (#199) are
        # locked by this same code with no special case, which is not a new
        # delegation surface: it is the absence of one.
        "packages/aelix-agent-core/src/aelix_agent_core/session/repo_utils.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/__init__.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/session_lock.py",
        # ADR-0316 (#868): add attribution only for a held session-file lock.
        "packages/aelix-agent-core/src/aelix_agent_core/session/_lock_fork.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/_lock_proof.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/_lock_proof_posix.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/_lock_proof_windows.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/read_only.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/storage.py",
        #
        # ADR-0245 (2026-09-20), #301 — ADR-0242's rule ("a failed append must
        # not break the next append") applied one layer up, in the harness.
        # ``harness/core.py`` is already listed at the top and changed again
        # here, which is recorded for the reason the ADR-0242 note gives:
        # ``flush_pending_session_writes`` detached the whole queue before
        # writing it, so one refused write ended the drain and every
        # already-detached write behind it was gone with no log, no event and
        # no exception naming it. Measured on the branch base ``91eeb12``
        # (``.omc/specs/301-measure.py``): 8 queued, 1 written, 1 refused, 6
        # COLLATERAL — and the storage error came out of ``prompt()``, so a
        # full disk cost the user's turn as well. The drain now attempts every
        # item, logs a refusal at WARNING with the variant and the exception,
        # counts it, and returns the count; ``BaseException`` stays uncaught so
        # an abort still aborts.
        #
        # ``harness/hooks.py`` is NEW to this list, for one defaulted field:
        # ``SavePointHookEvent.failed_writes: int = 0``. ``save_point`` is the
        # event that says "the pending mutations are committed now", and on the
        # base build it said ``had_pending_mutations=False`` immediately after
        # throwing six records away. The field is how it stops lying. It is
        # Aelix-additive (pi ``types.ts:480-483`` has no counterpart), defaulted
        # so a handler written against the pi shape is unaffected, and read only
        # at the one emit site in ``harness/core.py``.
        #
        # Session-write durability only: no ``aelix_agents`` import, no spawn
        # site, no cap on delegation, no consent path, no registry —
        # ``test_kernel_has_no_subagent_surface`` is unaffected and still
        # passes. The ``message_end`` append that swallows its failure at DEBUG,
        # and the ``_pin_task`` done-callback that does the same, are the same
        # silence in a different shape and are NOT authorised by this entry.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/hooks.py",
        # ADR-0209, #122. A resumed session's persisted history must seed
        # ``_state.messages`` so ``get_session_stats``/``_get_context_usage_safe``
        # do not read zero after ``/resume``. The fix moves an existing
        # message-hydration rebuild out of ``if setup is not None:`` so it runs on
        # every replacement. Replace-assignment (idempotent, counted once), no
        # ``aelix_agents`` import, no spawn/cap/consent/delegation surface —
        # ``test_kernel_has_no_subagent_surface`` still passes (independently
        # reviewed non-delegation). Same category as the ADR-0208 session entries.
        "packages/aelix-agent-core/src/aelix_agent_core/runtime/agent_session_runtime.py",
        # ADR-0210. ``/stats`` reported ``$0.0000`` for every main session: no
        # aelix adapter calls ``calculate_cost`` (pi prices inside the adapter), so
        # a persisted ``usage`` carries no ``cost`` key and the sum was structurally
        # zero — and ``_message_from_dict`` never read back the four provenance
        # fields ``asdict`` wrote, so a message could not be priced at all. Both
        # fixes have to live where the defective code is. Additive ``cost_known``
        # marks a floor rather than a bill (a compacted branch renders ``>= $X``);
        # no ``aelix_agents`` import, no spawn/cap/consent/registry surface —
        # ``test_kernel_has_no_subagent_surface`` passes (independently reviewed
        # non-delegation). ``harness/core.py`` is already allowlisted above; it
        # changed again here for ``get_session_stats``'s completeness check.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/_session_stats.py",
        # ADR-0213, #140. The pyright gate analysed 8 of 247 files because
        # `packages/*/src` matched nothing, so the product had never been
        # type-checked; `loop.py` is where two of that triage's findings live.
        # `event.type in ("end","done")` -> `== ... or == ...` is identical at
        # runtime for a Literal field (pyright narrows on `==`, not on `in`), and
        # `create_task` -> `ensure_future` is what the sink's declared
        # `Awaitable` actually permits. No import, symbol, spawn site, cap,
        # consent path or registry is added; delegation did not create the
        # requirement — a repo-wide tooling gate did.
        # `test_kernel_has_no_subagent_surface` is unaffected.
        "packages/aelix-agent-core/src/aelix_agent_core/loop.py",
        # ADR-0213. PEP 561 marker, packaging metadata rather than code.
        "packages/aelix-agent-core/src/aelix_agent_core/py.typed",
        # ADR-0223, #163. Not code and not a delegation surface: this is the
        # kernel package's copy of the repo-root legal notices, which
        # ``test_license_sync.py`` requires to be byte-identical across all five
        # published packages. Removing the `[images]` extra dropped `rich-pixels`
        # from the runtime closure, so the paragraph naming it as a redistribution
        # obligation became false in every copy at once — reverting this one would
        # ship a legal file that lies AND break the sync gate. Nothing here can be
        # imported; delegation did not create the requirement, a dependency
        # removal did.
        "packages/aelix-agent-core/THIRD-PARTY-NOTICES.md",
        # ADR-0210 (above) opened ``session/entries.py`` for the four provenance
        # fields. ADR-0211, #135 is the reason it changed AGAIN, and is recorded
        # here because this path is ALREADY listed — so the gate would otherwise
        # let a second, unrelated kernel change through with no written reason,
        # which is exactly the failure the allowlist comment warns about ("a
        # reason that is not written down is a reason that stops existing").
        # ``_message_to_dict`` is ``asdict`` and writes every field; the
        # field-by-field reader read back only some, so nine more values died at
        # the reload boundary — ``ImageContent.mime_type``/``.data``,
        # ``TextContent.text_signature``, ``ToolCallContent.thought_signature``,
        # and ``ThinkingContent`` as a whole type (it returned as a raw dict).
        # The image pair is real breakage rather than lost fidelity: the Read
        # tool populates ONLY those two fields, so a resumed session re-sent an
        # empty base64 payload and the provider answered HTTP 400. Nothing was
        # lost on disk — the same JSONL measured 32853 bytes before and after —
        # so 149 existing session files recover on next load with no migration.
        # Decoding JSON into dataclasses adds no ``aelix_agents`` import, no
        # spawn behaviour, no cap, no registry and no consent surface;
        # ``test_kernel_has_no_subagent_surface`` still passes.
        "packages/aelix-agent-core/src/aelix_agent_core/session/entries.py",
        # ADR-0212, #144 — documentation only; see the note above.
        "packages/aelix-agent-core/README.md",
        # ADR-0236. The skills loader read a skill's identity off its path with
        # three helpers that split on a literal "/", so on Windows the parent
        # directory name came out empty and ``_validate_name`` rejected EVERY
        # skill in every tier — packaged, project and user — with `name "x" does
        # not match parent directory ""`. The subsystem was not degraded there,
        # it was off. This is the case this gate's own docstring anticipates
        # ("repairing a pi-parity regression the kernel itself claims in a
        # comment to implement"), and ADR-0069 had already booked it as
        # "P-230 (Windows path normalisation — Linux-target sprint)", so the
        # defective code IS the kernel's skills loader and the fix can live
        # nowhere else. Three private path helpers and one import line; no
        # ``aelix_agents`` import, no spawn site, no cap, no consent path and no
        # registry surface — ``test_kernel_has_no_subagent_surface`` is
        # unaffected and still passes. A platform created the requirement;
        # delegation did not.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/skills.py",
        # ADR-0239, #198. The thinking level a session ran at was never written
        # down when it changed outside a turn (measured: state ``high``, entry
        # types ``[]``, ``build_context`` ``off``), and neither resume seam read
        # it back, so ``--continue`` and ``/resume`` always started at ``off``.
        # ``resolve_resumed_thinking_level`` is a pure last-wins fold over
        # session entries — the same fold ``build_session_context`` already does
        # one function below, separated only so "recorded ``off``" and "never
        # recorded" stop collapsing. The derivation belongs beside the function
        # it disambiguates and nowhere else. No ``aelix_agents`` import, no
        # spawn site, no cap, no consent path and no registry surface —
        # ``test_kernel_has_no_subagent_surface`` still passes. A session-format
        # question created the requirement; delegation did not.
        "packages/aelix-agent-core/src/aelix_agent_core/session/context.py",
        # ADR-0256, #403. ``get_settings`` aggregates extension-owned boolean
        # contributions under stable owner/name keys, like the existing command
        # and shortcut registries. It calls no owner callback and uses only duck
        # typing: no coding-agent or memory import, no persistence/consent policy,
        # and no subagent runtime surface. The host menu consumes the current
        # runner after each rebuild. Generic extension settings created this
        # requirement; delegation did not.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/_extension_runner.py",
        # ADR-0262, #365, decisions 5 and "Approved repair 3": generic auth
        # snapshots carry a pure closing validator. The two summary paths must
        # forward it, including compaction's turn-prefix request. types.py adds
        # only the optional, appended should_stop_after_response predicate;
        # loop.py (already listed) asks it after message_end, before tools or
        # queues. harness/core.py (already listed) binds the typed setup-failure
        # identity and preserves fatal classification across adapter events.
        # Route/auth policy remains in coding-agent; these lower-layer callback
        # boundaries add no registry import, spawn/cap/consent policy or subagent
        # surface. ADR-0262's "Kernel boundary" authorizes these specific paths.
        "packages/aelix-agent-core/src/aelix_agent_core/session/compaction.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/branch_summarization.py",
        "packages/aelix-agent-core/src/aelix_agent_core/types.py",
        # ADR-0243, #199. ``harness/core.py`` and ``harness/_session_stats.py``
        # (both listed above) changed AGAIN, and it is recorded here for the
        # reason the ADR-0211 note gives: an already-listed path would otherwise
        # let a behavioural change through with no written reason.
        # ``get_session_stats`` reads the branch ONCE — the read
        # ``_cost_is_complete`` already made, now shared with it — and hands the
        # ``data`` of the branch's ``aelix.usage`` custom entries to the
        # aggregator. ``_session_stats.fold_usage_records`` folds them (last line
        # per key wins; a key left ``pending`` adds nothing and clears
        # ``cost_known``; a missing, non-finite or negative number is ignored and
        # clears it; flows only, never a context level) into the totals every
        # consumer already reads, and breaks them out as an Aelix-only
        # ``SessionStats.tool_usage`` that stays off the RPC wire. Before it,
        # stats summed ``_state.messages`` alone, so spend a tool incurred
        # outside the session's own model calls could never be counted — no
        # message carries it. This is the one entry where delegation created the
        # requirement (a delegated child's spend, #199), but not the vocabulary:
        # the kernel learns "usage a tool reported", a neutral ADR-0242 rule-1
        # record any tool may write. No ``aelix_agents`` import, no spawn site, no
        # cap, no consent path and no registry surface —
        # ``test_kernel_has_no_subagent_surface`` still passes.
        #
        # ADR-0264 §4.4 and §4.7, #434. ``runtime/_types.py`` is NEW to this list,
        # for one defaulted field: ``ReloadSeed.model``, the harness's current
        # model at ``/reload``, which the factory keeps when a hold removed its
        # id from the published model catalog (pi's ``/reload`` keeps its
        # session and model). ``runtime/agent_session_runtime.py`` (listed above)
        # changed again to fill it: one read of ``current_model`` before the
        # teardown, passed in the seed. ``harness/hooks.py`` (listed above)
        # changed again for one observational event, ``model_catalog_refresh``
        # (a frozen dataclass, its name in the two Literals, its table entries,
        # a handler alias and one ``on`` overload): the first event pi lacks,
        # which the hosted catalog's refresher emits. No ``aelix_agents``
        # import, no spawn site, no cap, no consent path, no registry surface.
        "packages/aelix-agent-core/src/aelix_agent_core/runtime/_types.py",
        # ADR-0283, #510. ``harness/tool_policy.py`` is NEW: the frozen
        # ``ToolPolicy`` the harness commits every registry and active-set write
        # through (``_commit_tools``) — ``--exclude-tools`` kept out of the
        # registry, the tool flags' run locks, and the names the ``defaultTools``
        # setting turns off — plus pi's ``*`` name matcher. Pure data and string
        # matching: no ``aelix_agents`` import, no spawn site, no cap, no consent
        # path, no registry surface. ``harness/core.py`` and
        # ``runtime/agent_session_runtime.py`` (listed above) changed again to
        # route the constructor seed, ``set_active_tools``, the ``register_tool``
        # refresh, ``set_tools`` and ``/reload``'s round trip through it, and to
        # re-chain a ``before_agent_start`` prompt onto a mid-hook rebuild. A tool
        # selection created the requirement; delegation did not —
        # ``test_kernel_has_no_subagent_surface`` still passes.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/tool_policy.py",
        # ADR-0286, #654. ``session/session.py`` is NEW: ``Session.withdraw_tail``,
        # a leaf move plus re-appends of what its caller keeps, so a user's Esc can
        # take input the model never answered off the session path with no new
        # entry type. ``harness/core.py``, ``harness/hooks.py`` and ``types.py``
        # (listed above) changed again: ``abort``/``abort_retry`` take
        # ``withdraw_unanswered``, a per-prompt tracker follows the commits, and one
        # observational event says what left, because no context change goes
        # unobserved. A user cancelling created the requirement; delegation did
        # not, and a stopped child keeps its task because it never passes True —
        # ``test_kernel_has_no_subagent_surface`` still passes.
        # ADR-0331 (#865): native admission, request and settlement checkpoints.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/_input_observation.py",
        # ADR-0309 D1–D4 (#655): the JSONL projector, read-only snapshot,
        # commit coordinates, per-occurrence sink and outgoing writer
        # settlement are native session mechanics used by the RPC reader.
        "packages/aelix-agent-core/src/aelix_agent_core/session/transcript.py",
        "packages/aelix-agent-core/src/aelix_agent_core/session/session.py",
        # ADR-0289, #663. ``runtime/__init__.py`` is NEW to this list, for three
        # re-exports: ``RebuildFailedError``, ``RebuildState`` and
        # ``STOPPED_MESSAGE``. ``runtime/_types.py`` (listed above) changed again
        # to define them and a defaulted ``ReloadSeed.restore``;
        # ``runtime/agent_session_runtime.py`` (listed above) changed again so a
        # settings re-read or build that raises after the teardown builds the
        # session again on its previous settings or stops the runtime
        # (``stopped``, the turn gate); ``harness/core.py`` (listed above)
        # changed again so a disposed harness blocks every tool call. A rebuild's
        # failure path created the requirement; delegation did not. No
        # ``aelix_agents`` import, no spawn site, no cap, no consent path, no
        # registry surface — ``test_kernel_has_no_subagent_surface`` still passes.
        "packages/aelix-agent-core/src/aelix_agent_core/runtime/__init__.py",
        # ADR-0242 rule 5, #721 (#611 S1a). ``session/memory_storage.py`` is NEW
        # to this list: the in-memory store implements the ``SessionStorage``
        # methods rule 5 adds — ``append_to_leaf``, ``place_entry`` (storing a
        # copy of what it placed), ``withdraw_tail`` and a ``resolve_pending``
        # with nothing to settle — because every backend must pass
        # ``tests/session/test_storage_conformance.py`` unchanged.
        # ``session/storage.py``, ``session/jsonl_storage.py``, ``session/fs.py``,
        # ``session/read_only.py``, ``session/session.py``, ``session/__init__.py``
        # and ``harness/hooks.py`` (listed above) changed again: a write whose
        # outcome is unknown is settled from the file before the next parent is
        # chosen, ``NotAttempted`` tells "nothing written" apart, the leaf a
        # reader takes is settled, an interrupted withdrawal is finished before
        # any other write, and ``before_agent_start`` carries a ``source``. A
        # session line that landed and then raised created the requirement;
        # delegation did not. No ``aelix_agents`` import, no spawn site, no cap,
        # no consent path, no registry — ``test_kernel_has_no_subagent_surface``
        # still passes.
        "packages/aelix-agent-core/src/aelix_agent_core/session/memory_storage.py",
        # ADR-0293, #722 (#611 S1b). ``harness/inbox.py`` is NEW to this list:
        # the kind-agnostic notice inbox ADR-0008's amended gate lets the kernel
        # own — a notice is placed as a ``custom_message`` under an id derived
        # from its ``notice_id`` (``place_entry``, ADR-0242 rule 5) before the
        # model sees it, at most 64 KiB of bodies per boundary, and nothing that
        # clears the user's queues touches it. ``harness/core.py`` (listed above)
        # changed again: ``post_notice``, ``prompt_notices`` (a turn with
        # ``source="notice"``), ``unanswered_notice_at_leaf`` and the inbox's
        # listeners, the steering and follow-up boundaries taking pending
        # notices, ``message_end`` neither appending a placed notice again nor
        # counting it as the user's input, and the prompt's run tail and release
        # moved unchanged into two methods both turns share. Background work in
        # product-core created the requirement; the inbox names no kind of work,
        # has no ``aelix_agents`` import, no spawn site, no cap, no consent path
        # and no registry — ``test_kernel_has_no_subagent_surface`` still passes.
        "packages/aelix-agent-core/src/aelix_agent_core/harness/inbox.py",
    }
)


def _porcelain_path(line: str) -> str:
    """Normalise one ``git status --porcelain`` / ``diff --name-only`` line.

    Porcelain prefixes a two-column status code (`` M path``); renames arrive as
    ``R  old -> new`` and we take the destination, since that is the file whose
    content is now in the tree.
    """

    stripped = line[3:] if len(line) > 3 and line[2] == " " else line
    stripped = stripped.strip()
    if " -> " in stripped:
        stripped = stripped.split(" -> ", 1)[1]
    return stripped.strip().strip('"')


def _code_only(source: str) -> str | None:
    """The file's CODE, with every comment and docstring removed.

    ``ast.parse`` drops comments outright; docstrings survive as string
    expressions, so they are stripped explicitly. ``ast.dump`` of the result is
    a normal form — two sources with the same code and different prose produce
    the same string. ``None`` when the source does not parse, which the caller
    treats as "not prose-only": a file that stopped parsing is worth failing on
    whatever else is true about it.
    """

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    def _is_prose(stmt: ast.stmt) -> bool:
        # EVERY bare string statement, not just the first. This codebase
        # documents dataclass fields PEP-258 style — a string literal on the
        # line after the assignment — and those are not first in any body, so a
        # docstring-only rule that looked at ``body[0]`` missed them and called
        # a comment repair a band violation. A bare string statement is
        # evaluated and discarded; it can never be behaviour.
        return (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        )

    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list) or not body:
                continue
            kept = [stmt for stmt in body if not _is_prose(stmt)]
            if len(kept) != len(body):
                body[:] = kept or [ast.Pass()]
    return ast.dump(tree)


def _is_prose_only(path: str, base: str) -> bool:
    """Did this file change in its comments and docstrings and nowhere else?"""

    if not path.endswith(".py"):
        return False
    before = _git("show", f"{base}:{path}")
    if before.returncode != 0:
        return False
    try:
        after = (REPO_ROOT / path).read_text(encoding="utf-8")
    except OSError:
        return False
    old = _code_only(before.stdout)
    return old is not None and old == _code_only(after)


def test_kernel_untouched_vs_merge_base() -> None:
    """No kernel file changed on this branch except those an ADR authorises.

    Skipped rather than failed when the ref is unavailable (shallow clone, no
    remote, detached tarball) — an unrunnable gate must announce itself, not
    pass silently. ``test_kernel_has_no_subagent_surface`` is the always-armed
    half; this one additionally catches a NON-subagent kernel edit.

    Originally this asserted the kernel did not change AT ALL, which was right
    for P2 and P3 — both were pure delegation-policy sprints whose kernel delta
    was legitimately byte-empty. It is wrong as a permanent rule: it also forbids
    the kernel's own maintenance, including repairing a pi-parity regression the
    kernel itself claims in a comment to implement. The band rule isolates
    delegation POLICY from the kernel; it does not make the kernel unmaintainable.
    So the freeze is now by exception, and each exception names its ADR above.

    AND A CHANGE THAT ALTERS NO CODE IS NOT A KERNEL CHANGE. The check was byte
    based, so repairing a stale ``file.py:NNN`` in a kernel comment counted as a
    band violation while a real behavioural change inside an already-allowlisted
    file counted as nothing. Prose-only edits are now compared by AST with
    comments and docstrings stripped — which makes the gate STRICTER where it
    matters, not looser: the allowlist no longer has to absorb documentation
    maintenance, so every name on it still means "an ADR bought a behavioural
    change here". ADR-0224 (#171) is what walked into this: 5 of the 551
    re-derived citations live in kernel comments.
    """

    base = _git("merge-base", "origin/main", "HEAD")
    if base.returncode != 0 or not base.stdout.strip():
        pytest.skip(
            "cannot resolve `git merge-base origin/main HEAD` "
            f"(shallow checkout or no remote): {base.stderr.strip() or 'no output'}"
        )

    kernel_path = "packages/aelix-agent-core"
    committed = _git("diff", "--name-only", base.stdout.strip(), "HEAD", "--", kernel_path)
    assert committed.returncode == 0, committed.stderr
    changed = [line for line in committed.stdout.splitlines() if line.strip()]

    # Uncommitted work counts too — the kernel edit that matters most is the one
    # still sitting in the working tree.
    worktree = _git("status", "--porcelain", "--", kernel_path)
    assert worktree.returncode == 0, worktree.stderr
    changed.extend(line for line in worktree.stdout.splitlines() if line.strip())

    base_sha = base.stdout.strip()
    unauthorised = sorted(
        {
            path
            for path in (_porcelain_path(line) for line in changed)
            if path
            and path not in _KERNEL_CHANGE_ALLOWLIST
            and not _is_prose_only(path, base_sha)
        }
    )
    assert unauthorised == [], (
        "the kernel changed in a file no ADR authorises — add it to "
        "`_KERNEL_CHANGE_ALLOWLIST` with the ADR that bought it, or revert: "
        f"{unauthorised}"
    )


#: A kernel file whose source a cp1252 codec cannot decode (#333). Any file
#: works as long as the precondition below holds for it.
_NON_CP1252_KERNEL_FILE = (
    "packages/aelix-agent-core/src/aelix_agent_core/harness/_extension_runner.py"
)


def test_prose_only_survives_a_cp1252_locale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prose-only check survives a Windows locale (#333).

    ``subprocess.run(text=True)`` with no ``encoding`` decodes with the locale's
    codec, cp1252 on the windows runners. On a byte cp1252 does not define, the
    reader thread dies and ``stdout`` comes back ``None`` — measured on both
    windows legs of CI 35952181466, where ``ast.parse(None)`` then raised
    ``TypeError`` out of ``test_kernel_untouched_vs_merge_base``. A POSIX host
    decodes UTF-8 either way, so this plays the Windows runner: the stand-in
    decodes with the ``encoding`` it is handed, and with cp1252 when it is
    handed none, exactly as that runner does.
    """

    raw = (REPO_ROOT / _NON_CP1252_KERNEL_FILE).read_bytes()
    try:
        raw.decode("cp1252")
    except UnicodeDecodeError:
        pass
    else:  # pragma: no cover - the guard must not go vacuous silently
        pytest.fail(
            f"{_NON_CP1252_KERNEL_FILE} now decodes as cp1252, so this case "
            "proves nothing — point _NON_CP1252_KERNEL_FILE at a kernel file "
            "that still carries a byte cp1252 lacks (0x81, 0x8D, 0x8F, 0x90, 0x9D)"
        )

    real_run = subprocess.run

    def _as_a_cp1252_runner(argv: list[str], **kwargs: object) -> object:
        done = real_run(argv, capture_output=True, check=False)
        codec = str(kwargs.get("encoding") or "cp1252")
        try:
            out: str | None = done.stdout.decode(codec)
        except UnicodeDecodeError:
            out = None
        return subprocess.CompletedProcess(
            argv, done.returncode, out, done.stderr.decode(codec, "replace")
        )

    monkeypatch.setattr(subprocess, "run", _as_a_cp1252_runner)
    # HEAD against the working tree: the same code, so a helper that can read
    # the file says "prose-only" and one that cannot raises.
    assert _is_prose_only(_NON_CP1252_KERNEL_FILE, "HEAD") is True


# === Band 2 — product-core is INTERFACE ONLY =================================


def test_product_core_never_spawns() -> None:
    """No NEW process-creation site anywhere under ``aelix_coding_agent``.

    P2's central risk is exactly this drift: a "just one helper" that builds
    child argv or calls ``create_subprocess_exec`` from the product layer. The
    spawn lives in ``aelix_agents/print_channel.py`` and nowhere else.
    """

    offenders: list[str] = []
    for path in _python_files(PRODUCT_CORE_SRC):
        rel = path.relative_to(PRODUCT_CORE_SRC).as_posix()
        if any(rel.startswith(allowed) for allowed in _SPAWN_ALLOWLIST):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute | ast.Name):
                continue
            dotted = ast.unparse(node.func)
            spawns = dotted in _SPAWN_CALL_EXACT or any(
                dotted == suffix or dotted.endswith(f".{suffix}")
                for suffix in _SPAWN_CALL_SUFFIXES
            )
            if spawns:
                offenders.append(f"{rel}:{node.lineno}: {dotted}(...)")

    assert offenders == [], (
        "product-core is INTERFACE ONLY — every spawn belongs in the bundled "
        f"aelix_agents extension (ADR-0197 §1.2): {offenders}"
    )

    # The seam file itself is held to the stricter rule its own docstring
    # states: it declares types and a Protocol, so it has no business importing
    # the process or task machinery at all. Scoped to this one file because
    # seven pre-P2 product-core modules legitimately `import subprocess`.
    seam = ast.parse(
        (PRODUCT_CORE_SRC / "subagent_contract.py").read_text(encoding="utf-8")
    )
    banned = {"subprocess", "asyncio"}
    seam_imports: list[str] = []
    for node in ast.walk(seam):
        if isinstance(node, ast.Import):
            seam_imports.extend(
                a.name for a in node.names if a.name.split(".")[0] in banned
            )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in banned:
                seam_imports.append(node.module or "")

    assert seam_imports == [], (
        "subagent_contract.py is interface-only: no subprocess, no asyncio, no "
        f"task creation (ADR-0197 §4): {seam_imports}"
    )


def test_product_core_never_prompts_for_spawn_consent() -> None:
    """OC-1 — consent policy lives in ``aelix_agents/consent.py`` only.

    Product-core may SURFACE a refusal the extension already made (rendering a
    ``status="declined"`` envelope); it may never author one. If ``SpawnGrant``
    ever appears here, the posture rules have leaked across the band and
    ``tui/commands.py`` has started deciding what a child is allowed to do.
    """

    hits: list[str] = []
    for path in _python_files(PRODUCT_CORE_SRC):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(PRODUCT_CORE_SRC).as_posix()
        hits.extend(f"{rel}: {token}" for token in _CONSENT_TOKENS if token in text)

    assert hits == [], (
        "spawn consent is extension policy, not product-core policy "
        f"(ADR-0197 §(i), ADR-0008 as amended): {hits}"
    )


def _importable_assignments(tree: ast.Module) -> list[ast.Assign | ast.AnnAssign]:
    """Every assignment reachable from the MODULE namespace.

    Descends through ``if`` / ``try`` / ``with`` and into class bodies — a cap
    can be conditional (``if sys.platform == "linux": MAX_X = 4``) or a class
    attribute and still be importable, and a body-only scan of ``tree.body``
    would miss both. Stops at function boundaries, for the same principled
    reason the rule skips ``_``-prefixed names: a function-local UPPER_SNAKE is
    unreachable from outside the module, so it cannot be a policy surface the
    extension band reads.
    """

    found: list[ast.Assign | ast.AnnAssign] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        if isinstance(node, ast.Assign | ast.AnnAssign):
            found.append(node)
            continue
        stack.extend(ast.iter_child_nodes(node))
    return found


def test_product_core_declares_only_the_allowlisted_caps() -> None:
    """S9 — the exact set of cap-like constants product-core may declare.

    ADR-0197 verbatim: "Explicitly **NOT** done ... any spawn behaviour, **cap**,
    registry or consent policy in product-core." Until this test, nothing
    enforced it — and ``MAX_SUBAGENT_DEPTH`` living in ``subagent_contract.py``
    is precisely the precedent a P4 author would cite for dropping
    ``MAX_CONCURRENCY`` beside it. P3's caps (concurrency, wall clock, task
    bytes, per-prompt budget) are the extension's policy: they exist because
    ``aelix_agents`` chose them and a different runtime may choose others.

    Matched on the NAME, not the value: ``= 2 * 2`` and
    ``= int(os.environ[...])`` are caps too, and both ``ast.Assign`` and
    ``ast.AnnAssign`` count — ``MAX_CONCURRENCY: Final[int] = 4`` is the
    idiomatic modern spelling and an ``Assign``-only rule would pass vacuously
    against it.
    """

    declared: dict[str, list[str]] = {}
    for path in _python_files(PRODUCT_CORE_SRC):
        rel = path.relative_to(PRODUCT_CORE_SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in _importable_assignments(tree):
            targets = (
                [t for t in node.targets if isinstance(t, ast.Name)]
                if isinstance(node, ast.Assign)
                else ([node.target] if isinstance(node.target, ast.Name) else [])
            )
            for target in targets:
                name = target.id
                # PUBLIC UPPER_SNAKE only, and the reason is principled rather
                # than convenient: a constant that governs the extension band
                # has to be importable to BE a policy surface, and a
                # module-private ``_STDOUT_CAP`` cannot be read by
                # ``aelix_agents`` at all.
                if name.startswith("_") or name != name.upper():
                    continue
                if _CAP_NAME_RE.search(name):
                    declared.setdefault(name, []).append(f"{rel}:{node.lineno}")

    unexpected = {n: locs for n, locs in declared.items() if n not in _PRODUCT_CORE_CAP_ALLOWLIST}
    missing = sorted(_PRODUCT_CORE_CAP_ALLOWLIST - declared.keys())

    assert not unexpected, (
        "product-core declared a cap-like constant that is not on the "
        "allowlist. ADR-0197: 'Explicitly NOT done ... any spawn behaviour, "
        "CAP, registry or consent policy in product-core' — the caps that "
        "bound delegation (concurrency, wall clock, task size, per-prompt "
        "budget) are aelix_agents' policy, and a different subagent runtime "
        "gets to choose different ones. Put it in the extension, or amend "
        f"_PRODUCT_CORE_CAP_ALLOWLIST deliberately: {unexpected}"
    )
    # The other direction, so the allowlist cannot quietly rot into a list of
    # names nothing declares any more and stop discriminating.
    assert missing == [], (
        f"_PRODUCT_CORE_CAP_ALLOWLIST names constants that no longer exist: {missing}"
    )


def _public_module_constants(path: Path) -> dict[str, str]:
    """Every public UPPER_SNAKE name a module binds at import time."""

    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for node in _importable_assignments(tree):
        targets = (
            [t for t in node.targets if isinstance(t, ast.Name)]
            if isinstance(node, ast.Assign)
            else ([node.target] if isinstance(node.target, ast.Name) else [])
        )
        for target in targets:
            name = target.id
            if name.startswith("_") or name != name.upper():
                continue
            found[name] = f"{path.name}:{node.lineno}"
    return found


def test_the_seam_declares_exactly_its_contract_constants_and_nothing_more() -> None:
    """S9, closed at the one file a delegation cap would actually land in.

    :data:`_CAP_NAME_RE` is a heuristic and a review demonstrated its holes:
    appending ``PARALLEL_TASKS = 8`` to ``subagent_contract.py`` left this file
    green, and ``FANOUT = 8`` still evades the widened pattern. A pattern cannot
    be finished, because the drift is a NAME someone has not thought of yet.

    So the seam is held to an exact set instead. It can afford one: it is the
    CONTRACT — types, a Protocol, a version and three event names — and its own
    docstring already forbids it machinery (``test_product_core_never_spawns``
    asserts it imports neither ``subprocess`` nor ``asyncio``). Any new public
    constant here is a deliberate edit to :data:`_SEAM_CONSTANTS`, and a cap
    lands as a red test whatever it is called.
    """

    declared = _public_module_constants(PRODUCT_CORE_SRC / "subagent_contract.py")

    unexpected = {n: loc for n, loc in declared.items() if n not in _SEAM_CONSTANTS}
    assert not unexpected, (
        "subagent_contract.py declared a new public constant. The seam carries "
        "the CONTRACT and no policy of its own (ADR-0197 §1.2): the caps that "
        "bound delegation are aelix_agents' (ADR-0199 §2), and MAX_SUBAGENT_DEPTH "
        "sitting here is the precedent a future author would cite for putting "
        "one beside it. Add it to _SEAM_CONSTANTS deliberately, or put it in the "
        f"extension: {unexpected}"
    )
    missing = sorted(_SEAM_CONSTANTS - declared.keys())
    assert missing == [], (
        f"_SEAM_CONSTANTS names constants subagent_contract.py no longer has: {missing}"
    )


def test_the_p3_cap_names_never_appear_in_product_core() -> None:
    """S9's other half — none of OUR caps migrates across the band.

    An AST scan for the name in a BINDING position (an assignment target, a
    function parameter, an imported alias, or a load), deliberately NOT a raw
    substring scan the way ``SpawnGrant`` is scanned above. Naming the grant
    type *is* how consent policy leaks; naming a cap is not.
    ``subagent_contract.py`` narrates what the extension does — its
    ``MAX_SUBAGENT_DEPTH`` docstring is exactly that — so a future sentence like
    "the extension bounds fan-out with ``MAX_CONCURRENCY``" would go red for
    documentation that is correct and desirable, and the cheapest fix would be
    to delete the signpost ADR-0199 wanted.
    """

    hits: list[str] = []
    for path in _python_files(PRODUCT_CORE_SRC):
        rel = path.relative_to(PRODUCT_CORE_SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # ``ast.Name`` covers Store (an ``Assign``/``AnnAssign`` target) and
            # Load (a use) in one; ``ast.arg`` covers a parameter; ``ast.alias``
            # covers ``from aelix_agents.batch import MAX_CONCURRENCY``, which
            # binds the name here even though no ``Name`` node mentions it.
            if isinstance(node, ast.Name):
                bound = node.id
            elif isinstance(node, ast.arg):
                bound = node.arg
            elif isinstance(node, ast.alias):
                bound = (node.asname or node.name).rsplit(".", 1)[-1]
            else:
                continue
            if bound in _P3_CAP_NAMES:
                hits.append(f"{rel}:{node.lineno}: {bound}")

    assert hits == [], (
        "a P3 delegation cap has moved into product-core. These seven numbers "
        "are aelix_agents' policy (ADR-0199); product-core carries the "
        f"CONTRACT and no bounds of its own (ADR-0197 §1.2): {hits}"
    )
