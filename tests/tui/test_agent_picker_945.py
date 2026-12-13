"""#945 — the way back to the default identity is on screen.

``/agents use <name>`` switched the session's identity and nothing showed how to
drop the profile again: the spelling was ``/agents use --none``, which only an
error's usage line named. These pin the three ways it is now offered
(``/agents default``, the picker a bare ``/agents use`` opens, and the line
after a switch), and that none of them switches by accident. The default is no
agent profile, which is what ``--none`` restored; a session launched with
``--agent x`` does not go back to x.

Driven through the real ``BUILTIN_COMMANDS`` dispatch with a fake
``CommandContext``; the picker flow runs with an injected ``select``.
"""

from __future__ import annotations

from typing import Any

import pytest
from aelix_coding_agent.agents.discovery import ProfileDiscoveryResult
from aelix_coding_agent.agents.profile import AgentProfile
from aelix_coding_agent.tui.agent_picker import (
    RETURN_HINT,
    agent_picker_rows,
    is_default_request,
    run_agent_picker,
)
from aelix_coding_agent.tui.commands import (
    BUILTIN_COMMANDS,
    CommandContext,
    match_command,
    mid_turn_refusal,
)
from aelix_coding_agent.tui.width import wrap_cells
from rich.cells import cell_len


def _profile(name: str, description: str = "", scope: str = "user") -> AgentProfile:
    return AgentProfile(
        name=name,
        description=description,
        body="body",
        file_path=f"/agents/{name}.md",
        scope=scope,  # type: ignore[arg-type]
    )


def _result(*profiles: AgentProfile) -> ProfileDiscoveryResult:
    return ProfileDiscoveryResult(profiles=list(profiles))


def _plain(item: object) -> str:
    return getattr(item, "plain", str(item))


class _Session:
    """What ``run_tui`` wires: a listing, the identity in force, and ``use``."""

    def __init__(self, *profiles: AgentProfile, active: str | None = None) -> None:
        self.result = _result(*profiles)
        self.active = active
        self.used: list[str | None] = []
        self.committed: list[Any] = []
        self.fail: Exception | None = None

    async def use(self, name: str | None) -> str:
        self.used.append(name)
        if self.fail is not None:
            raise self.fail
        if name is not None and name not in {p.name for p in self.result.profiles}:
            raise RuntimeError(f"unknown agent profile {name!r}")
        self.active = name
        return "Agent profile cleared." if name is None else f"Agent profile: {name} (user)"

    def lines(self) -> list[str]:
        return [_plain(item) for item in self.committed]

    def ctx(self, *, picker: bool = True, select: Any = None, width: Any = None) -> CommandContext:
        async def open_picker() -> None:
            await run_agent_picker(
                profiles=lambda: self.result,
                active=lambda: self.active,
                select=select,
                use=self.use,
                commit=self.committed.append,
                width=width,
            )

        return CommandContext(
            chrome=object(),  # type: ignore[arg-type]
            harness=object(),  # type: ignore[arg-type]
            commit=self.committed.append,
            cwd="/work",
            commands=list(BUILTIN_COMMANDS),
            agent_profiles=lambda: self.result,
            use_agent=self.use,
            agent_picker=open_picker if picker else None,
        )


async def _agents(ctx: CommandContext, args: str) -> None:
    command = match_command("/agents", ctx.commands)
    assert command is not None and command.handler is not None
    await command.handler(ctx, args)


def _choose(row: int | None) -> Any:
    """A ``select`` that picks the row at *row* (``None``: Esc), and records its call."""

    async def select(title: str, labels: list[str], opts: Any, detail: Any, initial: int) -> Any:
        select.calls.append((title, list(labels), initial, [detail(i) for i in range(len(labels))]))
        return None if row is None else labels[row]

    select.calls = []  # type: ignore[attr-defined]
    return select


# === the rows ===============================================================


def test_the_default_row_is_first_and_says_what_it_is() -> None:
    labels, targets, _ = agent_picker_rows(_result(_profile("zeta"), _profile("alpha")), None)
    assert targets == [None, "alpha", "zeta"]
    assert labels[0] == "✱ 1. default (no agent profile)"
    assert labels[1:] == ["2. alpha (user)", "3. zeta (user)"]


def test_the_mark_follows_the_identity_in_force() -> None:
    labels, _, _ = agent_picker_rows(_result(_profile("alpha"), _profile("zeta")), "zeta")
    assert [label.startswith("✱ ") for label in labels] == [False, False, True]


def test_a_long_description_is_under_the_list_whole_and_not_in_the_row() -> None:
    long = "Reads 한국어설명이띄어쓰기없이아주길게이어집니다 " + "and searches the codebase " * 8
    labels, _, descriptions = agent_picker_rows(_result(_profile("alpha", long)), None)
    assert "…" not in "".join(labels) and long.split()[0] not in labels[1]
    rows = wrap_cells(descriptions[1], 40)
    assert all(cell_len(row) <= 40 for row in rows)
    assert "".join(rows).replace(" ", "") == "".join(long.split())


@pytest.mark.parametrize("cells", [2, 7, 20, 80])
def test_wrap_cells_cuts_nothing_at_any_width(cells: int) -> None:
    text = "packages/aelix-coding-agent/src 가나다라마바사아자차카타파하 a b"
    rows = wrap_cells(text, cells)
    assert all(cell_len(row) <= cells for row in rows)
    assert "".join(rows).replace(" ", "") == text.replace(" ", "")
    assert "…" not in "".join(rows)


def test_wrap_cells_of_nothing_is_no_row() -> None:
    assert wrap_cells("   ", 40) == []


# === which names ask for the default ========================================


def test_only_the_flags_ask_for_the_default() -> None:
    assert is_default_request("--none") and is_default_request("--default")
    # ``default`` is a profile name to the service, whatever the listing shows:
    # the listing leaves out a profile the service refuses for a reason.
    for name in ("default", "none", "DEFAULT", "--None", "-none", ""):
        assert not is_default_request(name)


# === /agents default, and the three spellings under use =====================


@pytest.mark.parametrize(
    "line", ["default", "default ", "use --none", "use --default", "use  --none"]
)
async def test_each_spelling_drops_the_profile_and_adds_no_hint(line: str) -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(), line)
    assert session.used == [None]
    assert session.lines() == ["Agent profile cleared."]


async def test_use_default_is_the_profile_when_one_is_named_default() -> None:
    session = _Session(_profile("default"), active=None)
    await _agents(session.ctx(), "use default")
    assert session.used == ["default"]
    assert session.lines() == ["Agent profile: default (user)", RETURN_HINT]


async def test_use_default_with_no_such_profile_is_refused_and_says_the_way_back() -> None:
    """Never read as the default: the service answers for the name.

    The service refuses a project profile called ``default`` in a folder that
    is not trusted, and a listing that leaves it out must not turn that
    refusal into a cleared identity.
    """

    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(), "use default")
    assert session.used == ["default"] and session.active == "alpha"
    assert session.lines() == [
        "✖ agents use failed: unknown agent profile 'default'",
        RETURN_HINT,
    ]


async def test_another_refused_name_gets_no_hint() -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(), "use nope")
    assert session.lines() == ["✖ agents use failed: unknown agent profile 'nope'"]


async def test_default_takes_no_name_and_switches_nothing() -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(), "default alpha")
    assert session.used == []
    assert "takes no name" in session.lines()[0]


async def test_a_switch_to_a_profile_ends_on_the_way_back() -> None:
    session = _Session(_profile("alpha"))
    await _agents(session.ctx(), "use alpha")
    assert session.used == ["alpha"]
    assert session.lines() == ["Agent profile: alpha (user)", RETURN_HINT]
    assert "/agents default" in RETURN_HINT


async def test_a_failed_switch_says_so_and_adds_no_hint() -> None:
    session = _Session(_profile("alpha"))
    session.fail = RuntimeError("model not found")
    await _agents(session.ctx(), "use alpha")
    assert session.lines() == ["✖ agents use failed: model not found"]


# === the bare /agents use ===================================================


async def test_a_bare_use_opens_the_picker_on_the_row_in_force() -> None:
    select = _choose(None)
    session = _Session(_profile("alpha"), _profile("beta"), active="beta")
    await _agents(session.ctx(select=select), "use")
    ((title, labels, initial, _details),) = select.calls
    assert title == "Agent identity (now: beta)"
    assert initial == 2 and labels[2].startswith("✱ 3. beta")
    # Esc: nothing switched, nothing said.
    assert session.used == [] and session.committed == []


async def test_the_pickers_default_row_returns_to_the_default() -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(select=_choose(0)), "use")
    assert session.used == [None]
    assert session.lines() == ["Agent profile cleared."]


async def test_the_default_row_while_on_the_default_changes_nothing() -> None:
    select = _choose(0)
    session = _Session(_profile("alpha"), active=None)
    await _agents(session.ctx(select=select), "use")
    assert select.calls[0][0] == "Agent identity (now: default)"
    assert session.used == []
    assert session.lines() == ["This session already runs with no agent profile."]


async def test_an_identity_that_is_no_listed_profile_is_named_in_the_title() -> None:
    """``--agent-file`` of a file outside the profile folders has no row to mark."""

    select = _choose(None)
    session = _Session(_profile("alpha"), active="from-a-file")
    await _agents(session.ctx(select=select), "use")
    ((title, labels, initial, _details),) = select.calls
    assert title == "Agent identity (now: from-a-file)"
    assert not any(label.startswith("✱") for label in labels) and initial == 0


async def test_a_profile_row_switches_and_ends_on_the_way_back() -> None:
    session = _Session(_profile("alpha"), _profile("beta"), active=None)
    await _agents(session.ctx(select=_choose(2)), "use")
    assert session.used == ["beta"]
    assert session.lines() == ["Agent profile: beta (user)", RETURN_HINT]


async def test_the_row_in_force_is_applied_again_as_typing_its_name_is() -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(select=_choose(1)), "use")
    assert session.used == ["alpha"]


async def test_the_pickers_detail_is_the_highlighted_profiles_description() -> None:
    select = _choose(None)
    session = _Session(_profile("alpha", "Reads and reports."))
    await _agents(session.ctx(select=select), "use")
    details = select.calls[0][3]
    assert details == [[], ["Reads and reports."]]


async def test_the_detail_wraps_to_the_terminal_less_the_pickers_frame() -> None:
    select = _choose(None)
    session = _Session(_profile("alpha", "word " * 40))
    await _agents(session.ctx(select=select, width=lambda: 44), "use")
    rows = select.calls[0][3][1]
    assert len(rows) > 1
    assert max(cell_len(row) for row in rows) <= 40
    assert max(cell_len(row) for row in rows) > 34, "the rows use the width they have"


async def test_a_picker_whose_use_fails_says_so() -> None:
    session = _Session(_profile("alpha"))
    session.fail = RuntimeError("no adapter")
    await _agents(session.ctx(select=_choose(1)), "use")
    assert session.lines() == ["✖ agents use failed: no adapter"]


async def test_a_bare_use_with_no_picker_names_both_forms_and_switches_nothing() -> None:
    session = _Session(_profile("alpha"), active="alpha")
    await _agents(session.ctx(picker=False), "use")
    assert session.used == []
    (line,) = session.lines()
    assert "needs a profile name" in line and "/agents default" in line
    assert "use [<name>]" in line and "no agent profile" in line


# === where a user looks =====================================================


def test_help_says_how_to_switch_and_how_to_switch_back() -> None:
    command = match_command("/agents", list(BUILTIN_COMMANDS))
    assert command is not None
    assert "/agents use" in command.description and "/agents default" in command.description


@pytest.mark.parametrize("args", ["default", "use", "use alpha", "use --none"])
def test_a_switch_waits_for_the_turn_to_end(args: str) -> None:
    command = match_command("/agents", list(BUILTIN_COMMANDS))
    assert command is not None
    assert mid_turn_refusal(command, args) == "it switches the profile or starts a delegation"


@pytest.mark.parametrize("args", ["", "list", "show alpha"])
def test_the_forms_that_switch_nothing_still_run_mid_turn(args: str) -> None:
    """The panel, the list and ``show`` run mid-turn as before #945. None of
    them switches the identity; the panel can save which profiles are on."""

    command = match_command("/agents", list(BUILTIN_COMMANDS))
    assert command is not None
    assert mid_turn_refusal(command, args) is None
