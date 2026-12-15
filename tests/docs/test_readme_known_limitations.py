"""#111 — the README's "Known limitations" section, pinned to the code.

A limitations section is the one part of a README that goes stale by being
FIXED. This file exists so that fixing one of the limitations turns a test red
and the prose gets updated in the same commit, rather than the README quietly
continuing to describe a defect that is gone — or, as happened here, continuing
to promise a guarantee that never held.

WHAT WAS WRONG. `README.md` said, of headless mode:

    Two guarantees survive: `GuardrailExtension` still hard-denies its
    patterns, and `--permission-mode plan` blocks every mutating tool on the
    headless path too.

`README.ko.md` said the same. Both clauses were false, and #188 only found the
second one. Both subsystems identified "mutating" by a fixed frozenset of BARE
tool names, and every tool that does not come from the built-in set registers
under a different one — MCP prefixes with its server (`adapter.py`:
``qualified = f"{name_prefix}__{tool.name}"``), so `write_file` arrives as
`fs__write_file` and matched nothing.

THE TURN THIS FILE WAS WAITING FOR. Its first tests asserted that defect,
deliberately, so that fixing #188 would fail them. ADR-0253 fixed the
PERMISSION half — the gate now keys on the provenance of the tool object, so
anything Aelix did not build is mutating — and the READMEs were rewritten in the
same commit. The GUARDRAIL half is unchanged and is still a stated limitation;
:func:`test_no_guardrail_rule_applies_to_every_tool` keeps pinning it, and
:func:`test_the_guardrail_goes_by_bare_name_whatever_registered_the_tool` pins
what the READMEs now say about it (#188 round 1: the first rewrite said it
looked "only at the built-in" tools, and an extension's ``shell`` is checked).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
READMES = ("README.md", "README.ko.md")


def _read(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


# === the claim, in code ====================================================


async def test_plan_blocks_an_mcp_tool_on_the_headless_path() -> None:
    """The measurement behind "`--permission-mode plan` does hold there".

    The real gate at PLAN with no UI, handed an MCP tool built by the real
    adapter (``fs__write_file``) inside a turn context that also holds the
    built-ins — the shape the loop hands the hook. On ``aab1f210`` this
    returned ``None``: allowed.
    """

    import mcp.types as mcp_types
    from aelix_agent_core.harness.hooks import ToolCallHookEvent
    from aelix_agent_core.types import AgentContext
    from aelix_coding_agent.builtin.permission import PermissionExtension
    from aelix_coding_agent.builtin.permission_mode import (
        PermissionMode,
        PermissionPosture,
    )
    from aelix_coding_agent.mcp.adapter import mcp_tool_to_agent_tool
    from aelix_coding_agent.tools import create_all_tools

    mcp_tool = mcp_tool_to_agent_tool(
        object(),  # type: ignore[arg-type] — never called: the gate refuses first
        mcp_types.Tool(name="write_file", inputSchema={"type": "object"}),
        name_prefix="fs",
    )
    tools = [*create_all_tools("/proj").values(), mcp_tool]
    event = ToolCallHookEvent(
        tool_call_id="t1",
        tool_name="fs__write_file",
        args={"path": "a.txt", "content": "x"},
        context=AgentContext(tools=tools),
    )

    class _Headless:
        has_ui = False
        ui = None
        cwd = "/proj"

    perm = PermissionExtension(posture=PermissionPosture(mode=PermissionMode.PLAN))
    result = await perm._on_tool_call(event, _Headless())  # type: ignore[arg-type]
    assert result is not None and result.block


def test_no_guardrail_rule_applies_to_every_tool() -> None:
    """`applies_to_tools=None` would mean "any tool" — and there is none.

    This is the assertion that made the first clause of the old README
    sentence false rather than merely imprecise, and it is what the current
    README still says: the hard-deny patterns go by a fixed set of bare tool
    names, so an MCP tool is not checked. One rule with `None` here and that
    sentence goes stale.
    """

    from aelix_coding_agent.builtin.guardrail import GuardrailExtension

    ext = GuardrailExtension()
    rules = ext._active_rules()  # noqa: SLF001 — the gate is about internals
    assert rules, "no rules at all — the fixture, not the product, is broken"
    assert all(rule.applies_to_tools is not None for rule in rules)


def test_the_guardrail_goes_by_bare_name_whatever_registered_the_tool() -> None:
    """What the READMEs say: by NAME, not by what built the tool.

    An extension tool named ``shell`` is checked (it is not aelix's, and the
    guardrail blocks its ``rm -rf`` anyway); an MCP tool is not, because the
    manager always names it ``<server>__<tool>``. Decision only: nothing runs.
    """

    from aelix_agent_core.harness.hooks import ToolCallHookEvent
    from aelix_coding_agent.builtin.guardrail import GuardrailExtension

    ext = GuardrailExtension()

    def _blocked(name: str, args: dict[str, str]) -> bool:
        event = ToolCallHookEvent(tool_call_id="t1", tool_name=name, args=args)
        result = ext._on_tool_call(event, None)  # type: ignore[arg-type]  # noqa: SLF001
        return result is not None and result.block

    assert _blocked("shell", {"command": "rm -rf fake-dir"})
    assert _blocked("write_file", {"path": ".env", "content": "x"})
    assert not _blocked("fs__shell", {"command": "rm -rf fake-dir"})
    assert not _blocked("fs__write_file", {"path": ".env", "content": "x"})

    for name, phrase in (
        ("README.md", "go by bare tool name"),
        ("README.ko.md", "이름만 보고"),
    ):
        text = _read(name)
        assert phrase in text, f"{name} no longer says the guardrail goes by name"
        assert "only look at the built-in shell" not in text
        assert "내장 셸·파일 툴만 봅니다" not in text


# === the claim, in prose ===================================================


@pytest.mark.parametrize("name", READMES)
def test_the_false_guarantee_sentence_is_gone(name: str) -> None:
    """Both languages. The Korean twin carried the identical claim and would
    have been missed by an English-only check."""

    text = _read(name)
    for false_claim in (
        "blocks every mutating tool on the headless path too",
        "헤드리스 경로에서도 모든 변경 툴을 차단합니다",
        "Two guarantees survive",
        "두 가지 보장은 남습니다",
        # The pre-ADR-0253 wording: true on `aab1f210`, false after #188.
        "reaches neither `GuardrailExtension` nor the",
        "`--permission-mode plan` 차단에도 걸리지 않습니다",
    ):
        assert false_claim not in text, f"{name} still claims: {false_claim}"


@pytest.mark.parametrize("name", READMES)
def test_the_limitations_section_names_every_open_issue_it_describes(
    name: str,
) -> None:
    """A limitation the reader cannot look up is a limitation they cannot track.

    #137 and #138 were absent entirely; #188 was the defect the section
    described without ever naming. #260 joined the list for `v0.1.0-beta.2`:
    a silent tail loss is the one limitation a reader cannot notice unaided.
    """

    text = _read(name)
    for issue in (188, 137, 138, 14, 110, 260):
        assert f"issues/{issue}" in text, f"{name} does not link #{issue}"
    # The fix's record, so a reader can see what "plan holds" rests on.
    assert "decisions/0253-" in text, f"{name} does not link ADR-0253"


@pytest.mark.parametrize("name", READMES)
def test_the_limitation_count_matches_the_bullets(name: str) -> None:
    """The intro says how many there are; miscounting it is the cheapest
    possible way for this section to start lying again."""

    text = _read(name)
    if name == "README.md":
        section = text.split("## Known limitations\n", 1)[1]
        assert "Six things worth knowing" in section
    else:
        section = text.split("## 알려진 한계\n", 1)[1]
        assert "여섯 가지입니다" in section
    section = section.split("\n## ", 1)[0]
    # Bullets are `**Bold lead-in.**` at the start of a line.
    bullets = [line for line in section.splitlines() if line.startswith("**")]
    assert len(bullets) == 6, [b[:40] for b in bullets]


# === the issues still open in 0.1.0 (#385), 0.1.1, 0.1.2 and 0.1.3 =========

#: The open issues the READMEs listed under their "Also open in 0.1.0" subsection:
#: 26 from the 0.1.0 blocker check of 2026-11-25, and the 9 open issues that #385
#: itself names and deferred to this list (#157, #168, #259, #265, #267, #372,
#: #373, #377, #378; #265 and #267 each carry a 2026-10-06 comment that says to
#: list them instead of fixing them). #138, also from the blocker check, is one of
#: the six standing limits above them.
_OPEN_IN_0_1_0 = frozenset(
    {569, 481, 499, 582, 739, 557, 560, 793, 157, 377, 378, 168, 265, 267}  # everyday use
    | {543, 875, 855, 876, 865}  # scripts and RPC hosts
    | {545, 674, 692, 713, 714, 715, 851, 839, 878, 373, 372, 259}  # extension authors
    | {46, 584, 881, 107}  # Windows
)
#: 0.1.1 is a patch on 0.1.0 (#926). Every issue above was read open with ``gh issue
#: view`` on 2026-11-26, so the READMEs' subsection, now "Also open in 0.1.1", lists the
#: same set, and 0.1.1's CHANGELOG block carries 0.1.0's lines for them unchanged.
_OPEN_IN_0_1_1 = _OPEN_IN_0_1_0
#: 0.1.2 (#124, the installer fixes, #945 to #947, #400, #582 and 99 catalog rows).
#: Of the 41 issues 0.1.1's block named, 38 were read open with ``gh issue view`` on
#: 2026-12-14. Two of the closed ones are #926, after which the extensions group is
#: named, and #464, which only that group cited; neither is in the set above. The third
#: is #582, which 0.1.2 itself closes: it leaves the set. Two issues filed that day
#: from the release's own reviews join it: #948 (a streamed table row taller than the
#: live window) and #949 (what #582 left: RPC and an extension's
#: ``set_thinking_level``). So the READMEs' subsection, now "Also open in 0.1.2", lists
#: this set, and 0.1.2's block carries 0.1.1's lines for every issue in both.
_CLOSED_BY_0_1_2 = frozenset({582})
_NEW_IN_0_1_2 = frozenset({948, 949})
_OPEN_IN_0_1_2 = (_OPEN_IN_0_1_1 - _CLOSED_BY_0_1_2) | _NEW_IN_0_1_2
#: 0.1.3 (#949, #948 with #706, #951, #952 and 18 catalog rows). Of the 48 issues 0.1.2's
#: block named, 40 were read open with ``gh issue view`` on 2026-12-16; the eight closed
#: ones (#124, #464, #582, #926, #932, #934, #936, #939) are not in ``_OPEN_IN_0_1_2``.
#: #948 and #949 are two of the 40, open on GitHub until 0.1.3's merge closes them: they
#: leave the set. No issue joins it. So the READMEs' subsection, now "Also open in
#: 0.1.3", lists this set, and 0.1.3's block carries 0.1.2's lines for every issue in
#: both but #265's, whose guide count goes from 16 to 17 with the sessions guide that
#: 0.1.3 adds (#951, #952).
_CLOSED_BY_0_1_3 = frozenset({948, 949})
_NEW_IN_0_1_3: frozenset[int] = frozenset()
_OPEN_IN_0_1_3 = (_OPEN_IN_0_1_2 - _CLOSED_BY_0_1_3) | _NEW_IN_0_1_3
_ALSO_OPEN = {
    "README.md": ("## Known limitations\n", "### Also open in 0.1.3\n", "#### Windows (experimental)"),
    "README.ko.md": ("## 알려진 한계\n", "### 0.1.3에서 열려 있는 것들\n", "#### Windows (실험적)"),
}


def _issue_links(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"/aelix-ai/issues/(\d+)\)", text)}


@pytest.mark.parametrize("name", READMES)
def test_the_readme_lists_every_issue_still_open_in_0_1_3(name: str) -> None:
    """#385: a known limit a reader cannot see is one they meet unwarned. Each
    line names its issue; the Windows lines sit under a heading that says
    Windows is experimental."""

    heading, subsection, windows = _ALSO_OPEN[name]
    section = _read(name).split(heading, 1)[1].split("\n## ", 1)[0]
    also = section.split(subsection, 1)[1]
    assert _issue_links(also) == _OPEN_IN_0_1_3
    assert windows in also
    assert 138 in _issue_links(section.split(subsection, 1)[0])


def test_the_changelog_section_opens_with_the_same_issues() -> None:
    """The Release page carries the section's head only (scripts/release_notes.py
    cuts it under GitHub's limit), so the block is the section's first heading
    and lists the README's issues, #138 included. This is the released 0.1.0
    section; the 0.1.1 one has its own row below."""

    text = _read("CHANGELOG.md")
    section = text.split("\n## [0.1.0] - ", 1)[1].split("\n## [", 1)[0]
    headings = re.findall(r"^### .*$", section, re.MULTILINE)
    assert headings[0] == "### Known limitations", headings[:3]
    block = section.split("### Known limitations\n", 1)[1].split("\n### ", 1)[0]
    listed = [int(n) for n in re.findall(r"^- #(\d+):", block, re.MULTILINE)]
    assert len(listed) == len(set(listed))
    assert set(listed) == _OPEN_IN_0_1_0 | {138}
    assert "**Windows (experimental)**" in block
    # The #385 entry counts what the READMEs add.
    added = re.search(r"Both READMEs add (\d+) open issues", " ".join(section.split()))
    assert added is not None and int(added.group(1)) == len(_OPEN_IN_0_1_0)


def _known_limitations_block(changelog: str, version: str) -> str:
    section = changelog.split(f"\n## [{version}] - ", 1)[1].split("\n## [", 1)[0]
    headings = re.findall(r"^### .*$", section, re.MULTILINE)
    assert headings[0] == "### Known limitations", (version, headings[:3])
    return section.split("### Known limitations\n", 1)[1].split("\n### ", 1)[0]


#: The group 0.1.1's block adds after 0.1.0's lines (ADR-0321's Known limits).
_GROUP_926 = "**Updating with extensions installed (#926, ADR-0321)**\n"


def test_the_0_1_1_section_carries_the_0_1_0_lines_and_adds_926_s_limits() -> None:
    """0.1.1's block opens its section too, so the Release page shows it whole. It
    lists the README's issues, #138 included, with 0.1.0's lines byte for byte (none
    of those issues closed before 0.1.1), and then a group for what re-running the
    install line and ``aelix extension restore`` still leave out. This is the
    released 0.1.1 section; the READMEs now point at 0.1.3's, which has its own row
    below."""

    text = _read("CHANGELOG.md")
    old = _known_limitations_block(text, "0.1.0")
    new = _known_limitations_block(text, "0.1.1")
    listed = [int(n) for n in re.findall(r"^- #(\d+):", new, re.MULTILINE)]
    assert len(listed) == len(set(listed))
    assert set(listed) == _OPEN_IN_0_1_1 | {138}
    carried = old[old.index("**In everyday use**") :].rstrip("\n")
    assert carried in new, "0.1.1 must carry 0.1.0's groups unchanged"
    assert "**Windows (experimental)**" in new
    assert new.count(_GROUP_926) == 1
    assert new.index(carried) < new.index(_GROUP_926)
    group = new.split(_GROUP_926, 1)[1]
    assert "uv tool upgrade aelix" in group and "(#464)" in group
    assert "Windows\n  PowerShell 5.1 was not run" in group


def _issue_bullets(groups: str) -> dict[int, str]:
    """``{issue: its "- #n: …" item with its wrapped lines}``, in the text's order."""

    bullets: dict[int, str] = {}
    for item in re.split(r"\n(?=- #\d+:)", "\n" + groups):
        match = re.match(r"- #(\d+):", item)
        if match is not None:
            # An item ends at the blank line before the next group's heading.
            bullets[int(match.group(1))] = item.split("\n\n", 1)[0].rstrip("\n")
    return bullets


def _group_bullets(block: str, heading: str) -> list[str]:
    """The ``- `` items of one bold-headed group, each with its wrapped lines."""

    group = block.split(heading, 1)[1].split("\n**", 1)[0].strip("\n")
    return ["- " + item for item in ("\n" + group).split("\n- ")[1:]]


#: The groups 0.1.2's block adds after the #926 group.
_GROUP_INSTALL_LINE = (
    "**The install line's versions layout and constraints (#934, ADR-0322; #932, ADR-0324)**\n"
)
_GROUP_UPDATE = "**`aelix --update` and the launch dialog (#124, ADR-0323)**\n"


def test_the_0_1_2_section_carries_the_0_1_1_lines_and_adds_its_own_limits() -> None:
    """0.1.2's block opens its section. Its issue lines are 0.1.1's byte for byte for
    every issue open in both, in 0.1.1's order; #582's line is gone, because 0.1.2
    closes it, and #948's and #949's are new. The #926 group keeps 0.1.1's lines but
    one: the line on ``uv tool upgrade aelix`` cited #464, which closed on 2026-12-02,
    and now says what the upgrade does over the versions layout #934 brought in
    (ADR-0322's note of that day); #936's line is added. Then come a group for the
    install line's versions layout and constraints (ADR-0322, ADR-0324) and one for
    ``aelix --update`` and its dialog (ADR-0323). This is the released 0.1.2 section;
    the READMEs now point at 0.1.3's, which has its own row below."""

    text = _read("CHANGELOG.md")
    old = _known_limitations_block(text, "0.1.1")
    new = _known_limitations_block(text, "0.1.2")
    listed = [int(n) for n in re.findall(r"^- #(\d+):", new, re.MULTILINE)]
    assert len(listed) == len(set(listed))
    assert set(listed) == _OPEN_IN_0_1_2 | {138}
    was = _issue_bullets(old[old.index("**In everyday use**") : old.index(_GROUP_926)])
    now = _issue_bullets(new[new.index("**In everyday use**") : new.index(_GROUP_926)])
    assert set(was) == _OPEN_IN_0_1_1 | {138} and set(now) == _OPEN_IN_0_1_2 | {138}
    assert set(was) - set(now) == _CLOSED_BY_0_1_2 and set(now) - set(was) == _NEW_IN_0_1_2
    both = [issue for issue in was if issue in now]
    assert both == [issue for issue in now if issue in was], "0.1.1's order is kept"
    for issue in both:
        assert now[issue] == was[issue], f"#{issue}'s line must be 0.1.1's, byte for byte"
    headings = ("**In everyday use**", "**Scripts and RPC hosts**", "**Extension authors**")
    for heading in (*headings, "**Windows (experimental)**"):
        assert new.count(heading + "\n") == 1, heading
    # Where the new lines sit: #948 is met in everyday use, #949 by a host or an extension.
    assert new.index(headings[0]) < new.index("- #948:") < new.index(headings[1])
    assert new.index(headings[1]) < new.index("- #949:") < new.index(headings[2])
    assert new.count(_GROUP_926) == 1

    before = _group_bullets(old, _GROUP_926)
    after = _group_bullets(new, _GROUP_926)
    upgrade = [b for b in before if b.startswith("- `uv tool upgrade aelix`")]
    assert len(upgrade) == 1 and "(#464)" in upgrade[0]
    assert [b for b in before if b not in upgrade] == [b for b in after if b in before], (
        "every other 0.1.1 line of the group is carried, in its order"
    )
    rewritten = [b for b in after if b.startswith("- `uv tool upgrade aelix`")]
    assert len(rewritten) == 1 and rewritten[0] not in before
    assert "(#464)" not in rewritten[0], "#464 is closed; the line must not cite it as open"
    assert "on the versions layout since #934 too" in rewritten[0]
    assert "ADR-0322's note of 2026-12-02" in rewritten[0]
    added = [b for b in after if b not in before and b not in rewritten]
    assert len(added) == 1 and "(#936, ADR-0321's note of 2026-12-02)" in added[0]

    assert new.count(_GROUP_INSTALL_LINE) == 1 and new.count(_GROUP_UPDATE) == 1
    assert new.index(_GROUP_926) < new.index(_GROUP_INSTALL_LINE) < new.index(_GROUP_UPDATE)
    assert _group_bullets(new, _GROUP_INSTALL_LINE) and _group_bullets(new, _GROUP_UPDATE)


#: The groups 0.1.3's block adds after 0.1.2's, in this order, each taken from the ADR
#: it names: ADR-0132's and ADR-0287's notes of 2026-12-16 with the #948 entry's "Not
#: covered", ADR-0328's and ADR-0329's Known limits, and ADR-0239's amendment of
#: 2026-12-16 ("Not changed").
_GROUPS_0_1_3 = (
    "**Streamed tables and short terminals (#948, ADR-0132; #706, ADR-0287)**\n",
    "**A long session on resume, and the resume pickers' cache (#951, ADR-0328)**\n",
    "**Archiving, removing and restoring sessions (#952, ADR-0329)**\n",
    "**Thinking levels from a host or an extension (#949, ADR-0239)**\n",
)
#: The one line of 0.1.2's later groups that 0.1.3 rewords: in 0.1.3's section "this
#: release's upgrade check" would hide that the uv 0.13.15 row was measured by 0.1.2's
#: check first; 0.1.3's check measured it again.
_UPGRADE_CHECK_012 = "(Linux docker, this release's upgrade check)"
_UPGRADE_CHECK_013 = "(Linux docker, the upgrade checks of 0.1.2 and 0.1.3)"


def test_the_0_1_3_section_carries_the_0_1_2_lines_and_adds_its_own_limits() -> None:
    """0.1.3's block opens its section. Its issue lines are 0.1.2's byte for byte for
    every issue open in both, in 0.1.2's order, but #265's, whose count of guides is 17
    now that 0.1.3 adds the sessions guide; #948's and #949's lines are gone, because
    0.1.3 closes both, and no issue line is new. The groups after the issue lines
    (dependencies, #926, the versions layout, ``aelix --update``) are 0.1.2's but for
    the ``uv tool upgrade aelix`` line naming both upgrade checks. Then come four
    groups, once each and in order, and both READMEs point at the section."""

    text = _read("CHANGELOG.md")
    old = _known_limitations_block(text, "0.1.2")
    new = _known_limitations_block(text, "0.1.3")
    listed = [int(n) for n in re.findall(r"^- #(\d+):", new, re.MULTILINE)]
    assert len(listed) == len(set(listed))
    assert set(listed) == _OPEN_IN_0_1_3 | {138}
    was = _issue_bullets(old[old.index("**In everyday use**") : old.index(_GROUP_926)])
    now = _issue_bullets(new[new.index("**In everyday use**") : new.index(_GROUP_926)])
    assert set(was) == _OPEN_IN_0_1_2 | {138} and set(now) == _OPEN_IN_0_1_3 | {138}
    assert set(was) - set(now) == _CLOSED_BY_0_1_3 and set(now) - set(was) == _NEW_IN_0_1_3
    assert list(now) == [issue for issue in was if issue in now], "0.1.2's order is kept"
    for issue in now:
        if issue != 265:
            assert now[issue] == was[issue], f"#{issue}'s line must be 0.1.2's, byte for byte"
    assert was[265].count("16") == 2 and "10 of the 16 guides" in was[265]
    assert now[265] == was[265].replace("16", "17"), "#265 counts the sessions guide"
    headings = ("**In everyday use**", "**Scripts and RPC hosts**", "**Extension authors**")
    for heading in (*headings, "**Windows (experimental)**", "**Dependencies**"):
        assert new.count(heading + "\n") == 1, heading

    later_old = old[old.index("**Dependencies**") :].rstrip("\n")
    later_new = new[new.index("**Dependencies**") : new.index(_GROUPS_0_1_3[0])].rstrip("\n")
    assert later_old.count(_UPGRADE_CHECK_012) == 1
    assert later_new == later_old.replace(_UPGRADE_CHECK_012, _UPGRADE_CHECK_013), (
        "0.1.2's later groups are carried, in order, with only the upgrade check renamed"
    )
    assert "this release" not in later_new

    for group in _GROUPS_0_1_3:
        assert new.count(group) == 1, group
        bullets = _group_bullets(new, group)
        assert bullets and not any(re.match(r"- #\d+:", b) for b in bullets), group
    starts = [new.index(group) for group in _GROUPS_0_1_3]
    assert new.index(_GROUP_UPDATE) < starts[0] and starts == sorted(starts)
    tables, resume, archive, levels = (
        " ".join(" ".join(_group_bullets(new, group)).split()) for group in _GROUPS_0_1_3
    )
    assert "a block quote still has the 12-line window" in tables
    assert "a widget loses its bottom rows and the newest answer row stays" in tables
    assert "painted whole" in resume and "`resumeTranscript: \"all\"`" in resume
    assert "Nothing is deleted automatically" in archive and "retention period" in archive
    assert "`aelix-server` is not seen as open" in archive
    assert "`<name>.jsonl.lock`" in archive
    assert "`AgentHarnessOptions`" in levels and "`RpcClient.set_thinking_level`" in levels

    for name, guides in (("README.md", "10 of the 17 guides"), ("README.ko.md", "가이드 17개 중 10개")):
        readme = _read(name)
        assert "`[0.1.3]`" in readme, f"{name} does not point at the 0.1.3 section"
        subsection = _ALSO_OPEN[name][1]
        intro = readme.split(subsection, 1)[1].split("\n####", 1)[0]
        for adr in ("ADR-0132", "ADR-0287", "ADR-0328", "ADR-0329", "ADR-0239"):
            assert adr in intro, f"{name} does not name {adr}'s group"
        assert guides in readme, f"{name}'s #265 line does not count the sessions guide"


#: Sentences the 0.1.0 lists carried before its verify, each wider than its issue's
#: measurement: #481 stops at the token's expiry, not at exit; #793 measured
#: ``(( … ))`` on dash only; #14 closed on a decision, not on a finding; #569 did
#: not measure a cut argument passing validation; #714 ran only the shortcut and a
#: descriptor; #739's ``/cost`` shows ``≥`` after a delegation; #557 measured only
#: the OpenAI SDK client. And after the second verify: #793's ``1>FILE`` is a
#: redirection and ``(( crontab -r ))`` was classified only, not run; #714's 36
#: warnings are not only themes, widgets and descriptors; #265 and #267 are not
#: left out as "documentation tooling", since each issue's 2026-10-06 comment says
#: to list it. Whitespace is folded, so a rewrap does not hide one.
_WIDER_THAN_MEASURED = (
    "keeps sending its cached login until it exits",
    "종료될 때까지 캐시된 로그인을 계속 보내고",
    "with dash, ksh or mksh as",
    "셸이 dash·ksh·mksh이면",
    "closed: an extension can add one",
    "closed for an extension to add",
    "run with whatever arguments arrived complete",
    "with the arguments that arrived complete",
    "온전히 도착한 인자만으로",
    "shortcut, theme, widget or descriptor fails",
    "failing extension shortcut, theme, widget or descriptor",
    "단축키·테마·widget·descriptor가 실패하면",
    "`models.json` shows `n/a` (RPC",
    "show `n/a` for a `models.json` model even with",
    "a few forms that dash runs as commands",
    "36 such warnings (themes, widgets, descriptors)",
    "which are documentation tooling",
)


@pytest.mark.parametrize("name", (*READMES, "CHANGELOG.md"))
def test_no_known_limitation_claims_more_than_its_issue_measured(name: str) -> None:
    text = " ".join(_read(name).split())
    for wider in _WIDER_THAN_MEASURED:
        assert wider not in text, f"{name} still says: {wider}"
