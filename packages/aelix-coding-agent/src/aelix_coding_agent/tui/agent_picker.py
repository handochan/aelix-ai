"""The identity picker a bare ``/agents use`` opens.

``/agents use <name>`` swaps the session's identity to a profile, and the way
back was ``/agents use --none``, a spelling only the usage line of an error
showed. The bare ``/agents`` panel turns profiles on and off for delegation and
never changed the identity. So a user on another profile found no option that
returns to the one the session started with.

This picker is that option: its first row is the default identity, the rest are
the discovered profiles, and ``✱`` marks the one in force. Shaped after
:mod:`aelix_coding_agent.tui.thinking_picker`: pure label helpers, and one
dependency-injected flow that ``tui/shell.py`` wires to the live
``AelixTUIContext.select`` and ``AgentProfileService.use``, so the whole flow
runs in a unit test with no prompt-toolkit application.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aelix_coding_agent.tui.width import wrap_cells

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from aelix_coding_agent.agents.discovery import ProfileDiscoveryResult

#: What the default row is called, in the picker, the usage line and the hint.
DEFAULT_LABEL = "default"

#: The description of the default row. "No agent profile", not "the identity
#: the session started with": a session launched with ``--agent x`` started as
#: x, and the default row drops every profile, x included
#: (``AgentProfileService.use(None)`` restores the launch flags under it).
DEFAULT_DESCRIPTION = "no agent profile"

#: The line a successful switch to a profile ends with.
RETURN_HINT = "/agents default switches back to no agent profile."

#: The detail rows under the list wrap at the terminal width less the picker's
#: frame, and at this many cells where no width is known.
_DETAIL_CELLS = 76

#: The picker's frame takes this many cells of the terminal's width.
_FRAME_CELLS = 4


def is_default_request(name: str) -> bool:
    """Whether ``/agents use <name>`` asks for the default identity.

    ``--none`` and ``--default`` only: a profile name takes no ``-`` first, so
    neither can name one. The bare word ``default`` is NOT one of them. It was,
    for one review round, whenever no listed profile had that name; but the
    listing leaves out what the service refuses for a reason, and a project
    profile called ``default`` in an untrusted folder then cleared the identity
    where the service would have said the folder is not trusted (Codex review
    of #945). ``default`` goes to the service like any other name, and the
    handler adds the way back under its refusal.
    """

    return name in ("--none", "--default")


def agent_picker_rows(
    result: ProfileDiscoveryResult, active: str | None
) -> tuple[list[str], list[str | None], list[str]]:
    """The picker's labels and, at the same index, each row's target and description.

    The default row is first and switches to ``None``. A profile's label is
    its number, name and scope and nothing longer, so no row is cut; its
    description is drawn whole under the list while its row is highlighted. ``N.``
    makes every label unique, so the caller finds the chosen row by its exact
    label; ``✱`` leads the row in force.
    """

    targets: list[str | None] = [None]
    # The default row says what it is in the row itself: it is the one a user
    # on another profile is looking for, and a row is read before its detail.
    heads = [f"{DEFAULT_LABEL} ({DEFAULT_DESCRIPTION})"]
    descriptions = [""]
    for profile in sorted(result.profiles, key=lambda p: p.name):
        targets.append(profile.name)
        heads.append(f"{profile.name} ({profile.scope})")
        descriptions.append(profile.description or "")
    labels = [
        f"{'✱ ' if target == active else ''}{number}. {head}"
        for number, (target, head) in enumerate(zip(targets, heads, strict=True), start=1)
    ]
    return labels, targets, descriptions


async def run_agent_picker(
    *,
    profiles: Callable[[], ProfileDiscoveryResult],
    active: Callable[[], str | None],
    select: Callable[..., Awaitable[str | None]],
    use: Callable[[str | None], Awaitable[str]],
    commit: Callable[[Any], None],
    width: Callable[[], int] | None = None,
) -> None:
    """Drive the bare ``/agents use`` picker end to end.

    Esc changes nothing. The default row while the default is already in
    force changes nothing either and says so: re-applying it would resolve the
    launch model again over a later ``/model`` choice. A profile's row
    re-applies it even when it is the one in force, as typing its name does
    (the file may have been edited). A failure is committed in red; the caller
    repaints the footer.
    """

    from rich.text import Text  # local: keeps the module import-light

    try:
        result = profiles()
        current = active()
    except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
        commit(Text(f"✖ agents failed: {exc}", style="bold red"))
        return
    labels, targets, descriptions = agent_picker_rows(result, current)
    initial = targets.index(current) if current in targets else 0

    def detail(index: int) -> list[str]:
        cells = _DETAIL_CELLS if width is None else width() - _FRAME_CELLS
        return wrap_cells(descriptions[index], cells)

    # The title names the identity in force: one that is not a listed profile
    # (``--agent-file`` of a file outside the profile folders) has no row to
    # carry the mark.
    title = f"Agent identity (now: {current or DEFAULT_LABEL})"
    choice = await select(title, labels, None, detail, initial)
    if choice is None or choice not in labels:
        return
    target = targets[labels.index(choice)]
    if target is None and current is None:
        commit(Text("This session already runs with no agent profile.", style="dim"))
        return
    try:
        status = await use(target)
    except Exception as exc:  # noqa: BLE001 — surface, never crash the REPL
        commit(Text(f"✖ agents use failed: {exc}", style="bold red"))
        return
    commit(Text(status, style="green"))
    if target is not None:
        commit(Text(RETURN_HINT, style="dim"))


__all__ = [
    "DEFAULT_DESCRIPTION",
    "DEFAULT_LABEL",
    "RETURN_HINT",
    "agent_picker_rows",
    "is_default_request",
    "run_agent_picker",
]
