"""The TUI's launch-time update dialog and its restart (#124, ADR-0323).

The maintainer, 2026-08-06 (#124): "aelix 실행할 때, 신규 버전 나오면 감지해서
업데이트 할껀지 물어보고 업데이트". And 2026-12-02, on the lead's recommended
option (a dialog after startup; "now" installs in the background while this
session keeps running): "지금 업데이트하면 재시작해야 적용된다고 재시작할까요? 예하면
재시작하게하면어떨까요".

So, after the banner, the transcript replay and the first-run onboarding, and
behind any dialog already open: "Update now" / "Not now" / "Skip this version",
held like a delegated child's approval: no answer by Enter, a digit or a row's
letter in its first half second on screen (navigation moves; Esc and Ctrl+C
answer "Not now" at once; ``approval_dialog.run_choice_dialog``). It is
offered only when the update's plan, made first, can run here (#124 X8).
"Update now" and "Not now" both put the dialog off for that version for a day.
"Update now" runs the install line in the background with a status line and
its output in ``<agent dir>/update.log``; on success a second dialog says the
new version takes effect after a restart and asks "Restart now" / "Later"; on
failure one line says why (and where the log is, when this run wrote it).
"Restart now" waits until the session is idle (a turn the input loop runs, or
one an extension started), then ends this aelix as Ctrl+D does, unless the
editor holds text, which is kept: then the new version starts next time.
``cli/entry.py`` starts the new one on the session the TUI ended on
(``self_update.settle_restart``, ``self_update.after_run``).

A ``uv tool``, ``pipx`` or ``pip`` install replaces the files this session runs
from, so its "Update now" first asks once more, "Update and restart" / "Not
now" (the lead's call, on the maintainer's "restart?": nothing closes the
session unasked), and only then ends the session, runs the update in the
terminal and opens the session again. Neither closes when stdin or stdout is
not a terminal; the command to run is said instead.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from rich.text import Text

from aelix_coding_agent import self_update
from aelix_coding_agent import update_check as uc

UPDATE_ROWS: tuple[tuple[str, str, str], ...] = (
    ("now", "u", "Update now"),
    ("later", "n", "Not now"),
    ("skip", "s", "Skip this version"),
)
RESTART_ROWS: tuple[tuple[str, str, str], ...] = (
    ("restart", "r", "Restart now"),
    ("later", "l", "Later"),
)
CONFIRM_ROWS: tuple[tuple[str, str, str], ...] = (
    ("update", "u", "Update and restart"),
    ("later", "n", "Not now"),
)
STATUS_KEY = "aelix-update"

#: How often the restart looks again for an idle session.
IDLE_POLL_S = 0.05


def notice_renderable(notice: Any, *, now: float | None = None) -> Any | None:
    """The launch notice line for *notice*, or ``None`` when the dialog asks or nothing is said.

    ``None`` for a skipped version and for one the dialog will ask about
    (:func:`self_update.offer_for`). Otherwise the notice as before #124, with
    ``aelix --update`` named where this install's update can run here, and the
    install command where it cannot.
    """

    from rich.console import Group

    from aelix_coding_agent.tui.chrome import SoftWrapped

    kind, plan = self_update.offer_for(notice, uc.read_cache(), time.time() if now is None else now)
    if kind != "line":
        return None
    rel = notice.release
    lines = [
        Text(f"✨ Aelix {rel.version} is available (you have {notice.current}).", style="cyan")
    ]
    if plan.refusal is None:
        lines.append(Text("   aelix --update", style="bold"))
    elif notice.command:
        lines.append(Text(f"   {notice.command}", style="bold"))
    lines.append(Text(f"   {rel.url}", style="dim"))
    return SoftWrapped(Group(*lines))


def start_update_offer(
    task: asyncio.Task[Any] | None,
    chrome: Any,
    commit: Callable[[object], None],
    runtime_host: Any,
    tasks: set[asyncio.Task[None]],
) -> asyncio.Task[None] | None:
    """Open the dialog in a task of its own when the launch check's answer asks for it.

    Reads the answer the notice already waited for (``_commit_update_notice``):
    a check still running, failed or cancelled starts nothing. The plan is made
    here, before anything is offered (#124 X8). The task joins *tasks*
    (``run_tui``'s ``mid_turn_tasks``), which the TUI's exit cancels.
    """

    try:
        if task is None or not task.done() or task.cancelled() or task.exception() is not None:
            return None
        notice = task.result()
        if notice is None:
            return None
        kind, plan = self_update.offer_for(notice, uc.read_cache(), time.time())
        if kind != "dialog":
            return None
    except Exception:  # noqa: BLE001 — never keeps a user out of the REPL
        return None
    flow = asyncio.ensure_future(
        offer_update(notice, chrome=chrome, commit=commit, runtime_host=runtime_host, plan=plan)
    )
    tasks.add(flow)
    flow.add_done_callback(tasks.discard)
    return flow


async def offer_update(
    notice: Any,
    *,
    chrome: Any,
    commit: Callable[[object], None],
    runtime_host: Any,
    ask: Callable[..., Awaitable[str]] | None = None,
    plan: self_update.UpdatePlan | None = None,
) -> None:
    """The dialog, and what each answer does."""

    ask = ask or _ask
    version = notice.release.version
    if plan is None:
        plan = self_update.plan_update(notice.method, notice.release)
    await chrome.until_no_modal()
    choice = await ask(chrome, **_update_question(notice, plan))
    if not choice:
        return  # the TUI ended with the dialog open: no answer, nothing kept
    if choice == "skip":
        self_update.skip_version(version)
        commit(
            Text(
                f"Skipped aelix {version}: aelix will not ask about it again (aelix --update still installs the newest).",
                style="dim",
            )
        )
        return
    # "Not now", and "Update now" too (#124, T12): whatever comes of it, a
    # failure, a quit before it ends, a "Not now" at the next question, the
    # next launch within a day shows the line rather than asking again.
    self_update.defer_version(version, time.time())
    if choice != "now":
        commit(_not_now_line(version))
        return
    if plan.refusal is not None:
        commit(Text(f"✖ aelix {version} was not installed: {plan.refusal}", style="bold red"))
        return
    if plan.in_place:
        await _update_in_place(notice, plan, chrome=chrome, commit=commit, runtime_host=runtime_host, ask=ask)
        return
    await _update_in_background(
        notice, plan, chrome=chrome, commit=commit, runtime_host=runtime_host, ask=ask
    )


def _not_now_line(version: str) -> Text:
    return Text(
        f"Not now: aelix --update installs {version} any time; aelix asks again in a day.",
        style="dim",
    )


async def _update_in_place(
    notice: Any,
    plan: self_update.UpdatePlan,
    *,
    chrome: Any,
    commit: Callable[[object], None],
    runtime_host: Any,
    ask: Callable[..., Awaitable[str]],
) -> None:
    """The one more question before an in-place update closes the session (#124 R6, the lead's call)."""

    version = notice.release.version
    after = " once the answer in progress ends" if _busy(chrome, runtime_host) else ""
    await chrome.until_no_modal()
    choice = await ask(
        chrome,
        title="Close aelix to update it?",
        body=[
            (
                f"This {notice.method.value} install updates the files this aelix runs from.",
                "bold",
            ),
            (
                f"So aelix closes{after}, runs `{plan.display}` in this terminal "
                "and opens this session again.",
                "",
            ),
        ],
        rows=CONFIRM_ROWS,
        cancel="later",
    )
    if not choice:
        return
    if choice != "update":
        commit(_not_now_line(version))
        return
    await _restart(
        chrome,
        commit,
        runtime_host,
        launcher=self_update.find_launcher(),
        plan=plan,
        current=notice.current,
        version=version,
    )


async def _update_in_background(
    notice: Any,
    plan: self_update.UpdatePlan,
    *,
    chrome: Any,
    commit: Callable[[object], None],
    runtime_host: Any,
    ask: Callable[..., Awaitable[str]],
) -> None:
    version = notice.release.version
    log = self_update.log_path()
    chrome.set_status(STATUS_KEY, f"⟳ Updating aelix to {version}… (log: {log})")
    try:
        ran = await self_update.run_plan_background(plan, log)
    finally:
        chrome.set_status(STATUS_KEY, None)
    launcher = (
        await asyncio.to_thread(self_update.launcher_for, version) if ran.status == 0 else None
    )
    if launcher is None:
        why = ran.why or f"`aelix --version` does not report {version} after it"
        where = f" · log: {log}" if ran.wrote_log else ""
        commit(Text(f"✖ The update to aelix {version} failed: {why}{where}", style="bold red"))
        return
    commit(Text(f"✓ aelix {version} is installed · log: {log}", style="green"))
    pending = self_update.is_pending(launcher)
    await chrome.until_no_modal()
    choice = await ask(
        chrome,
        title=f"aelix {version} is installed",
        body=[
            (f"aelix {version} takes effect after a restart. Restart now?", "bold"),
            (_restart_line(runtime_host, chrome), ""),
        ],
        rows=RESTART_ROWS,
        cancel="later",
    )
    if not choice:
        return
    if choice != "restart":
        commit(_later_line(version, notice.current, pending=pending))
        return
    await _restart(
        chrome,
        commit,
        runtime_host,
        launcher=launcher,
        current=notice.current,
        version=version,
        pending=pending,
    )


def _later_line(version: str, current: str, *, pending: bool = False) -> Text:
    """What "Later" says, and what a restart the editor's text held back says (#124 X3)."""

    if pending:
        # Windows, an install from before #934 (ADR-0322 D3): the switch waits
        # until every session of the old version has ended.
        return Text(
            f"Later: aelix {version} is installed, and `aelix` starts it once every aelix "
            f"{current} has ended; this one keeps {current}.",
            style="dim",
        )
    return Text(
        f"Later: the next aelix you start runs {version}; this one keeps {current}.", style="dim"
    )


def _update_question(notice: Any, plan: self_update.UpdatePlan) -> dict[str, Any]:
    rel = notice.release
    if plan.in_place:
        how = (
            f"A {notice.method.value} install updates the files this aelix runs from, so aelix "
            "asks once more, then closes this session, updates and opens it again."
        )
    else:
        how = "It installs in the background while this session keeps running, and takes effect after a restart."
    body = [
        (f"aelix {rel.version} is available (you have {notice.current}).", "bold"),
        (how, ""),
        (rel.url, "dim"),
    ]
    return {"title": "Update aelix?", "body": body, "rows": UPDATE_ROWS, "cancel": "later"}


def _restart_line(runtime_host: Any, chrome: Any) -> str:
    session = _session_file(runtime_host)
    where = (
        "This session opens again where it is"
        if session
        else "This session is not saved, so a new one starts"
    )
    if _busy(chrome, runtime_host):
        return f"{where}, once the answer in progress ends."
    return f"{where}."


async def _ask(chrome: Any, **question: Any) -> str:
    from aelix_coding_agent.tui.approval_dialog import run_choice_dialog
    from aelix_coding_agent.tui.overlay import show_modal
    from aelix_coding_agent.tui.width import terminal_columns

    return await run_choice_dialog(
        show_modal=show_modal,
        chrome=chrome,
        width=lambda: terminal_columns(chrome),
        **question,
    )


def _session_file(runtime_host: Any) -> str | None:
    harness = getattr(runtime_host, "harness", None)
    path = getattr(harness, "session_file", None)
    if not path:
        session = getattr(runtime_host, "session", None)
        path = getattr(session, "session_file", None)
    return path if isinstance(path, str) and path and os.path.isfile(path) else None


def _busy(chrome: Any, runtime_host: Any) -> bool:
    """A turn runs: the input loop's (``chrome.running``) or any the harness runs (an extension's)."""

    if getattr(chrome, "running", False):
        return True
    harness = getattr(runtime_host, "harness", None)
    return getattr(harness, "is_idle", True) is False


async def _until_idle(chrome: Any, runtime_host: Any) -> None:
    """Return once no turn runs, seen idle on two looks in a row (#124 X4).

    The input loop awaits only its own prompt; an extension's
    ``send_message(trigger_turn=True)`` runs one in a task of its own, which
    the TUI's teardown would abort. Two looks, because such a task is created
    idle and starts its turn on the loop's next pass.
    """

    quiet = 0
    while quiet < 2:
        await asyncio.sleep(IDLE_POLL_S)
        quiet = 0 if _busy(chrome, runtime_host) else quiet + 1


def _draft(chrome: Any) -> str:
    buffer = getattr(chrome, "buffer", None)
    text = getattr(buffer, "text", "")
    return text if isinstance(text, str) else ""


async def _restart(
    chrome: Any,
    commit: Callable[[object], None],
    runtime_host: Any,
    *,
    launcher: str | None,
    plan: self_update.UpdatePlan | None = None,
    current: str | None = None,
    version: str | None = None,
    pending: bool = False,
) -> None:
    """Record the restart, wait for the session to be idle, then end this aelix as Ctrl+D does.

    Not when stdin or stdout is not a terminal (nothing could reopen there;
    #124 X7), and not when the editor holds text then (#124 X3: Ctrl+D does not
    quit with text either, and the text would be lost): the request is dropped
    and the "Later" line says when the new version starts. What the session
    ends on is read after the input loop ended (:func:`settle_restart`).
    """

    if launcher is None:
        commit(
            Text(
                "✖ aelix cannot find its own launcher to restart; quit and start aelix again.",
                style="bold red",
            )
        )
        return
    if not self_update.is_terminal():
        if plan is not None:
            commit(
                Text(
                    "✖ aelix did not close: this is not a terminal it can reopen in. "
                    f"Quit, then run: {plan.display}",
                    style="bold red",
                )
            )
        elif version is not None and current is not None:
            commit(_later_line(version, current, pending=pending))
        return
    request = self_update.RestartRequest(
        launcher=launcher,
        plan=plan,
        current=current,
        version=None if plan is not None else version,
    )
    if not self_update.request_restart(request):
        return  # a SIGTERM or SIGHUP is ending aelix
    after = " once the answer in progress ends" if _busy(chrome, runtime_host) else ""
    doing = "Closing aelix to update it" if plan is not None else "Restarting aelix"
    commit(Text(f"{doing}{after}…", style="dim"))
    await _until_idle(chrome, runtime_host)
    if self_update.pending_restart() is not request:
        return  # dropped meanwhile (a signal)
    if _draft(chrome):
        self_update.take_restart()
        if plan is not None:
            commit(
                Text(
                    f"Not updated: the editor holds text, so aelix did not close; aelix --update "
                    f"installs {plan.release.version} after you quit.",
                    style="dim",
                )
            )
        elif version is not None and current is not None:
            commit(_later_line(version, current, pending=pending))
        return
    chrome.request_eof()


def settle_restart(runtime_host: Any) -> None:
    """After the input loop ended: the recorded restart reopens what the session is now (#124 X3, X5)."""

    harness = getattr(runtime_host, "harness", None)
    model = getattr(harness, "current_model", None)
    provider, model_id = getattr(model, "provider", None), getattr(model, "id", None)
    state = getattr(harness, "state", None)
    thinking = getattr(state, "thinking_level", None)
    cwd = getattr(runtime_host, "cwd", None)
    self_update.settle_restart(
        session_file=_session_file(runtime_host),
        cwd=cwd if isinstance(cwd, str) else None,
        model=(provider, model_id) if isinstance(provider, str) and isinstance(model_id, str) else None,
        thinking=thinking if isinstance(thinking, str) else None,
    )


__all__ = [
    "CONFIRM_ROWS",
    "RESTART_ROWS",
    "STATUS_KEY",
    "UPDATE_ROWS",
    "notice_renderable",
    "offer_update",
    "settle_restart",
    "start_update_offer",
]
