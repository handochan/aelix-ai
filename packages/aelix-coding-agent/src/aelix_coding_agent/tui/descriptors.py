"""Sprint 6h₁₀c (ADR-0106) — Tier-2 descriptor registry + 8-kind renderer.

Net-new *consumer* wiring for the cross-surface descriptor protocol (ADR-0095).
Neither the host-side ``ui:list-modules`` emitter nor any descriptor surface code
existed before this sprint; the contracts package (``DescriptorEnvelope`` + the 8
payloads, ``SLOT_MULTIPLICITY``) is byte-frozen and read-only here.

Two collaborators, owned by ``run_tui`` (``shell.py``):

- :class:`DescriptorRegistry` — a keyed, stateful store. Every descriptor is
  identified by ``(kind, namespace, id)``; ``apply`` does idempotent replace,
  ``removed=True`` drops the key and signals the renderer to clear its chrome
  state. ``many`` kinds keep all entries ordered by an emission counter;
  ``one``-per-subkey kinds (``tool-renderer-desc`` / ``command-route`` /
  ``management-modal``) dedup on the **payload discriminator**
  (``tool_name`` / ``command``), not ``id`` (``slots.py:20-24``).
- :class:`DescriptorRenderer` — per-kind dispatch onto the existing live chrome /
  overlay / footer (Sprint 6h₁₀b destinations, §1.3 table).

The probe object :class:`ListModulesProbe` is emitted once at session start over
``runtime.event_bus`` (``api.py`` ``EventBus``); T1 extensions append descriptors
during the synchronous emit (ADR-0095:130-149). :meth:`DescriptorRegistry.collect`
is the subscriber: it validates each appended item via
``DescriptorEnvelope.model_validate`` (tolerating a ``dict`` *or* a model) and
logs+drops invalid items (forward-compat, ADR-0095:162-164).

Deferred (explicit, §1.6 — NOT implemented here):

- ``ctx.ui.invalidate_descriptors()`` live re-probe (would add a contract method;
  6h₁₀c does a one-shot session-start probe only).
- ``command-route`` live autocomplete completion (autocomplete dispatch deferred
  since ADR-0105:86); the route metadata is stored but not wired to completion.
- ``ActionDescriptor`` reverse-channel (``plugin_action`` emit back to a plugin);
  ``management-modal`` actions render but do not dispatch.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from aelix_agent_core.contracts.descriptor import ActionDescriptor, DescriptorEnvelope
from aelix_agent_core.contracts.slots import SLOT_MULTIPLICITY
from rich.columns import Columns
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from aelix_coding_agent.extensions.widget_protocols import OverlayOptions
from aelix_coding_agent.tui.overlay import make_float, show_modal
from aelix_coding_agent.tui.widgets import RichComponent

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from prompt_toolkit.layout import Float
    from prompt_toolkit.layout.containers import AnyContainer

    from aelix_coding_agent.extensions.api import EventBus
    from aelix_coding_agent.tui.chrome import AelixChrome
    from aelix_coding_agent.tui.footer_data import AelixFooterData

_log = logging.getLogger(__name__)

# Discriminator field on the payload that keys ``one``-per-subkey dedup.
_SUBKEY_FIELD: dict[str, str] = {
    "tool-renderer-desc": "tool_name",
    "command-route": "command",
    "management-modal": "command",
}

# status-item / agent-metric level → theme role (themes.fg role names).
_LEVEL_STYLE: dict[str, str] = {
    "info": "",
    "success": "green",
    "warning": "yellow",
    "error": "red",
}

# toast level → Rich Panel border style.
_TOAST_BORDER: dict[str, str] = {
    "info": "blue",
    "success": "green",
    "warning": "yellow",
    "error": "red",
}

_RENDER_WIDTH = 80


@dataclass
class ListModulesProbe:
    """Mutable probe emitted on ``ui:list-modules`` (ADR-0095:130-149).

    Host emits one instance; T1 extensions append descriptors (``dict`` or
    :class:`DescriptorEnvelope`) to :attr:`modules` during the synchronous emit.
    """

    modules: list[Any] = field(default_factory=list)


@dataclass
class _Entry:
    """A stored descriptor + its emission order + its chrome key."""

    envelope: DescriptorEnvelope
    order: int
    key: str


class DescriptorRegistry:
    """Keyed, stateful store for descriptors (multiplicity / dedup / removal).

    Keyed by ``(kind, namespace, id)`` for ``many`` kinds and by
    ``(kind, namespace, <discriminator>)`` for ``one``-per-subkey kinds. ``apply``
    overwrites idempotently; ``removed=True`` drops the key and notifies the
    renderer (via :attr:`on_apply` / :attr:`on_remove`) so it can clear chrome
    state. Emission order is a monotonic counter used to render ``many`` kinds in
    arrival order.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], _Entry] = {}
        self._counter: int = 0
        # Renderer callbacks, wired by run_tui after construction. ``apply`` fires
        # on_apply(envelope, chrome_key); a removal fires on_remove(kind, key).
        self.on_apply: Callable[[DescriptorEnvelope, str], None] | None = None
        self.on_remove: Callable[[str, str], None] | None = None

    # --- subkey / chrome-key derivation ----------------------------------

    @staticmethod
    def _subkey(envelope: DescriptorEnvelope) -> str:
        """The dedup discriminator: payload field for ``one`` kinds, else ``id``."""
        field_name = _SUBKEY_FIELD.get(envelope.kind)
        if field_name is not None:
            value = getattr(envelope.payload, field_name, None)
            if value is not None:
                return str(value)
        return envelope.id

    @classmethod
    def _store_key(cls, envelope: DescriptorEnvelope) -> tuple[str, str, str]:
        return (envelope.kind, envelope.namespace, cls._subkey(envelope))

    @staticmethod
    def chrome_key(envelope: DescriptorEnvelope) -> str:
        """Stable per-descriptor key for chrome setters (``ns:id``)."""
        return f"{envelope.namespace}:{envelope.id}"

    # --- mutation ---------------------------------------------------------

    def apply(self, envelope: DescriptorEnvelope) -> None:
        """Idempotent replace or remove a descriptor by its store key.

        Unknown ``kind`` is logged + dropped (forward-compat). ``removed=True``
        drops the key and fires :attr:`on_remove`; otherwise the entry is stored
        (overwriting any prior at the same key) and :attr:`on_apply` fires.
        """
        if envelope.kind not in SLOT_MULTIPLICITY:
            _log.warning("descriptor: unknown kind %r dropped", envelope.kind)
            return

        store_key = self._store_key(envelope)
        chrome_key = self.chrome_key(envelope)

        if envelope.removed:
            prior = self._entries.pop(store_key, None)
            if prior is not None and self.on_remove is not None:
                # Contain a faulty renderer (one bad descriptor must not abort the
                # rest of a probe batch) but log it — a silently swallowed render
                # is undebuggable ("my toast didn't show").
                try:
                    self.on_remove(envelope.kind, prior.key)
                except Exception:  # noqa: BLE001 - contained + logged
                    _log.warning(
                        "descriptor: clear failed for %r", prior.key, exc_info=True
                    )
            return

        self._counter += 1
        self._entries[store_key] = _Entry(
            envelope=envelope, order=self._counter, key=chrome_key
        )
        if self.on_apply is not None:
            try:
                self.on_apply(envelope, chrome_key)
            except Exception:  # noqa: BLE001 - contained + logged
                _log.warning(
                    "descriptor: render failed for %r", chrome_key, exc_info=True
                )

    def collect(self, probe: ListModulesProbe) -> None:
        """``ui:list-modules`` subscriber: validate + apply each probe item.

        Each ``probe.modules`` item is validated via
        ``DescriptorEnvelope.model_validate`` (tolerating a ``dict`` or a model).
        Invalid items are logged + dropped (ADR-0095:162-164).
        """
        for item in list(getattr(probe, "modules", []) or []):
            try:
                envelope = DescriptorEnvelope.model_validate(item)
            except Exception as exc:  # noqa: BLE001 — forward-compat: drop bad items
                _log.warning("descriptor: invalid module dropped: %s", exc)
                continue
            self.apply(envelope)

    # --- read access (emission-ordered) -----------------------------------

    def entries(self) -> list[_Entry]:
        """All stored entries, ordered by emission counter."""
        return sorted(self._entries.values(), key=lambda e: e.order)

    def by_kind(self, kind: str) -> list[DescriptorEnvelope]:
        """Stored envelopes of ``kind``, emission-ordered."""
        return [e.envelope for e in self.entries() if e.envelope.kind == kind]


class DescriptorRenderer:
    """Per-kind dispatch of descriptors onto the live chrome / overlay / footer.

    Wired to the live components by ``run_tui``. ``render(envelope, key)`` is the
    apply path; ``clear(kind, key)`` is the removal path. The §1.3 mapping:

    - ``footer-segment`` (FULL) → ``footer.set_status`` + recompose →
      ``chrome.set_footer_line``; emission-ordered. Tooltip ignored (no hover).
    - ``status-item`` (FULL) → ``chrome.set_status``; level → color.
    - ``toast`` (FULL) → ``chrome.add_float`` (non-capturing Float) + auto-dismiss
      via ``loop.call_later(auto_dismiss_ms/1000, ...)``; level → border color.
    - ``tool-renderer-desc`` (FULL renderer) → Rich Table/Columns/form/Panel →
      ``RichComponent.render(width)`` → ``chrome.print_above`` via
      :meth:`render_tool_result`. Live tool-result interception is out of scope
      this sprint; the descriptor is stored and the renderer is exercisable.
    - ``management-modal`` (FULL render+open) → ``show_modal``. ``ActionDescriptor``
      actions dispatch via :meth:`dispatch_action` → ``plugin_action`` (6h₁₀e §A).
    - ``command-route`` (FULL) → metadata stored + surfaced via the input
      completer (6h₁₀d) and management-modal command-trigger (6h₁₀e §C).
    - ``breadcrumb`` → dedicated breadcrumb chrome row
      (``chrome.set_breadcrumb_line(chain)``; 6h₁₀e §D).
    - ``agent-metric`` → ONE composed horizontal metric strip via a single
      ``chrome.set_widget`` slot (6h₁₀e §E).
    """

    def __init__(
        self,
        chrome: AelixChrome,
        footer: AelixFooterData,
        registry: DescriptorRegistry,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        spawn: Callable[[Any], Any] | None = None,
        refresh_footer: Callable[[], None] | None = None,
        event_bus: EventBus | None = None,
        confirm: Callable[[str], Awaitable[bool]] | None = None,
        width: int = _RENDER_WIDTH,
    ) -> None:
        self._chrome = chrome
        self._footer = footer
        self._registry = registry
        self._loop = loop
        # §A — ActionDescriptor reverse-channel. ``event_bus`` (run_tui injects the
        # runtime EventBus) receives ``plugin_action`` emits; ``confirm`` is the
        # ExtensionUIContext confirm dialog, awaited before emit when the action
        # carries a ``confirm`` prompt. Both optional → standalone tests / no bus.
        self._event_bus = event_bus
        self._confirm = confirm
        # The footer line is composed by ONE owner (``context._refresh_footer``:
        # ``⎇ branch`` + all extension statuses). footer-segment descriptors land
        # in ``footer.set_status`` like any status, so we trigger that shared
        # composer rather than overwriting the line (which would drop the branch).
        # Falls back to a descriptor-only recompose when unwired (standalone tests).
        self._refresh_footer_cb = refresh_footer
        # ``spawn`` schedules a coroutine (modal open / print_above). Defaults to
        # ``asyncio.ensure_future``; injectable for headless tests.
        self._spawn = spawn if spawn is not None else asyncio.ensure_future
        self._width = width
        # Active toast Floats keyed by chrome_key, so a removal/replace can drop
        # the prior Float before adding the new one.
        self._toast_floats: dict[str, Float] = {}
        # Stored command-route metadata (PARTIAL: not wired to completion yet).
        self.command_routes: dict[str, Any] = {}

    @property
    def registry(self) -> DescriptorRegistry:
        """The backing :class:`DescriptorRegistry` (read access for the shell §C)."""
        return self._registry

    def _loop_now(self) -> asyncio.AbstractEventLoop | None:
        if self._loop is not None:
            return self._loop
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    # --- dispatch entry points (wired as registry callbacks) --------------

    def render(self, envelope: DescriptorEnvelope, key: str) -> None:
        handler = getattr(self, f"_render_{envelope.kind.replace('-', '_')}", None)
        if handler is None:
            _log.warning("descriptor: no renderer for kind %r", envelope.kind)
            return
        handler(envelope, key)

    def clear(self, kind: str, key: str) -> None:
        if kind == "footer-segment":
            self._footer.set_status(key, None)
            self._do_refresh_footer()
        elif kind == "status-item":
            self._chrome.set_status(key, None)
        elif kind == "agent-metric":
            # All metrics share one slot (§E) → recompose from the survivors;
            # the removed entry is already gone from the registry at this point.
            self._recompose_agent_metrics()
        elif kind == "toast":
            self._dismiss_toast(key)
        elif kind == "command-route":
            self.command_routes.pop(key, None)
        elif kind == "breadcrumb":
            self._recompose_breadcrumbs()
        # tool-renderer-desc / management-modal hold no standing chrome state.

    # --- footer-segment (FULL) --------------------------------------------

    def _render_footer_segment(self, envelope: DescriptorEnvelope, key: str) -> None:
        payload = envelope.payload
        icon = getattr(payload, "icon", None)
        text = getattr(payload, "text", "")
        segment = f"{icon} {text}".strip() if icon else text
        self._footer.set_status(key, segment)
        self._do_refresh_footer()

    def _do_refresh_footer(self) -> None:
        # Prefer the single shared footer composer (preserves branch + non-descriptor
        # statuses); fall back to a descriptor-only recompose when unwired.
        if self._refresh_footer_cb is not None:
            self._refresh_footer_cb()
        else:
            self._recompose_footer()

    def _recompose_footer(self) -> None:
        # Emission-ordered compose: walk the registry's footer-segment entries in
        # order, joining their footer-store text.
        statuses = self._footer.get_extension_statuses()
        parts: list[str] = []
        for env in self._registry.by_kind("footer-segment"):
            key = self._registry.chrome_key(env)
            if key in statuses:
                parts.append(statuses[key])
        self._chrome.set_footer_line("  ".join(parts))

    # --- status-item (FULL) -----------------------------------------------

    def _render_status_item(self, envelope: DescriptorEnvelope, key: str) -> None:
        payload = envelope.payload
        text = getattr(payload, "text", "")
        level = getattr(payload, "level", "info")
        self._chrome.set_status(key, self._style(text, level))

    @staticmethod
    def _style(text: str, level: str) -> str:
        color = _LEVEL_STYLE.get(level, "")
        if not color:
            return text
        return "".join(RichComponent(Text(text, style=color)).render(_RENDER_WIDTH))

    # --- toast (FULL) -----------------------------------------------------

    def _render_toast(self, envelope: DescriptorEnvelope, key: str) -> None:
        payload = envelope.payload
        text = getattr(payload, "text", "")
        level = getattr(payload, "level", "info")
        auto_dismiss_ms = getattr(payload, "auto_dismiss_ms", 4000)

        # Replace any prior toast at this key.
        self._dismiss_toast(key)

        border = _TOAST_BORDER.get(level, "blue")
        panel = Panel(Text(text), border_style=border, expand=False)
        content = self._float_content(panel)
        options = OverlayOptions(anchor="top-right", offset_x=1, offset_y=1, non_capturing=True)
        float_ = make_float(content, options)
        self._toast_floats[key] = float_
        self._chrome.add_float(float_)

        if auto_dismiss_ms and auto_dismiss_ms > 0:
            loop = self._loop_now()
            if loop is not None:
                loop.call_later(auto_dismiss_ms / 1000.0, lambda: self._dismiss_toast(key))

    def _dismiss_toast(self, key: str) -> None:
        float_ = self._toast_floats.pop(key, None)
        if float_ is not None:
            self._chrome.remove_float(float_)

    def _float_content(self, renderable: object, *, focusable: bool = False) -> AnyContainer:
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.layout import Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        lines = RichComponent(renderable).render(self._width)
        return Window(
            FormattedTextControl(ANSI("\n".join(lines)), focusable=focusable),
            dont_extend_height=True,
        )

    # --- tool-renderer-desc (FULL renderer) -------------------------------

    def _render_tool_renderer_desc(self, envelope: DescriptorEnvelope, key: str) -> None:  # noqa: ARG002
        # Stored in the registry on apply; live tool-result interception is out of
        # scope this sprint. The renderable build is exercised via render_tool_result.
        return

    def render_tool_result(self, envelope: DescriptorEnvelope, rows: Any = None) -> None:
        """Build a Rich renderable for a tool-renderer-desc + commit it above.

        ``view``: ``table`` → Rich ``Table``; ``grid`` → Rich ``Columns``; ``form``
        → a label/value ``Table`` (no header); ``text`` → Rich ``Panel``. The
        renderable is rendered to ANSI lines and committed via ``print_above``.
        """
        renderable = self.build_tool_renderable(envelope, rows)
        self._spawn(self._chrome.print_above(renderable))

    @staticmethod
    def project_tool_result(envelope: DescriptorEnvelope, result_text: str) -> Any:
        """Project a ``ToolResult``'s text into ``build_tool_renderable`` rows (§B).

        MINIMAL projection (full JSONPath DEFERRED, spec §2):

        - ``text`` view → ``[result_text]`` (the raw content, shown in the Panel).
        - ``table`` / ``grid`` / ``form`` → JSON-parse ``result_text``; honor
          ``rows_path`` only as a simple dotted-key lookup into parsed objects,
          else use the parsed value itself. A ``list`` parses to rows; a single
          ``dict`` wraps to ``[dict]``. On parse failure / non-collection, fall
          back to the raw text as a single-cell row.
        """
        payload = envelope.payload
        view = getattr(payload, "view", "text")
        if view == "text":
            text_path = getattr(payload, "text_path", None)
            extracted = _dotted_lookup_text(result_text, text_path)
            return [extracted if extracted is not None else result_text]

        rows_path = getattr(payload, "rows_path", None)
        try:
            parsed = json.loads(result_text)
        except (ValueError, TypeError):
            # Not JSON → can't build structured rows; fall back to the raw text.
            return [result_text]

        if rows_path:
            parsed = _dotted_lookup(parsed, rows_path)

        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            return [parsed]
        # Scalar / unresolved path → single raw-text row.
        return [result_text]

    @staticmethod
    def build_tool_renderable(
        envelope: DescriptorEnvelope,
        rows: Any = None,
        *,
        heading: Callable[[str], str] = str,
        value: Callable[[str], str] = str,
    ) -> object:
        """Build the Rich renderable for a ``tool-renderer-desc`` view.

        #177 — every string this draws goes through one of two callables.
        ``heading`` gets what the EXTENSION wrote into the descriptor: the title
        and the column headers (a column without a header shows its key).
        ``value`` gets what the TOOL RESULT holds: a cell, a form field's name
        and its value, a grid item, the text body. Both default to ``str``,
        which is what the chrome callers (``render_tool_result``,
        ``open_modal``) draw; the transcript passes its terminal-safe shapes
        (``render.EventRenderer._render_with_descriptor``).

        #390 — wrap the shaped display strings in ``Text`` so Rich draws markup
        literally, including link targets and malformed tags. The shared chrome
        callers also get literal text; their default shapes remain ``str``.

        They run on what is DRAWN, after every lookup. A column's ``key`` is
        matched against the row's keys exactly as they arrived, and a form row
        is drawn entry by entry, so two field names that clean to the same
        text are still two rows. Review round 2 of #177 measured the other
        order: rewriting the row's keys first blanked a column keyed
        ``part<ZWSP>no`` and merged two such fields into one.
        """
        payload = envelope.payload
        view = getattr(payload, "view", "text")
        raw_title = getattr(payload, "title", None)
        title = None if raw_title is None else Text(heading(str(raw_title)))
        columns = getattr(payload, "columns", None) or []
        row_data = rows if isinstance(rows, list) else []

        if view == "table":
            table = Table(title=title)
            headers = [Text(heading(str(c.get("header", c.get("key", ""))))) for c in columns]
            for header in headers:
                table.add_column(header, overflow="fold")
            keys = [str(c.get("key", c.get("header", ""))) for c in columns]
            for row in row_data:
                if isinstance(row, dict):
                    table.add_row(*[Text(value(str(row.get(k, "")))) for k in keys])
                else:
                    table.add_row(Text(value(str(row))))
            return table

        if view == "grid":
            cells = [Text(value(str(item))) for item in row_data]
            return (
                Columns(cells, title=title)
                if cells
                else Columns([title if title is not None else Text("")])
            )

        if view == "form":
            form = Table(show_header=False, box=None, title=title)
            form.add_column("field", overflow="fold")
            form.add_column("value", overflow="fold")
            for row in row_data:
                if isinstance(row, dict):
                    for label, item in row.items():
                        form.add_row(Text(value(str(label))), Text(value(str(item))))
            return form

        # text
        body = "\n".join(value(str(r)) for r in row_data) if row_data else ""
        return Panel(Text(body), title=title)

    # --- management-modal (FULL render + open) ----------------------------

    def _render_management_modal(self, envelope: DescriptorEnvelope, key: str) -> None:  # noqa: ARG002
        # Stored in the registry on apply; opened on demand via open_modal (the
        # session-start probe must not pop a blocking modal). The modal's actions
        # dispatch back to the plugin via dispatch_action (§A reverse-channel).
        return

    def open_modal(self, envelope: DescriptorEnvelope) -> None:
        """Open the management-modal for ``envelope`` in the in-flow modal slot.

        The modal's ``actions`` (``ManagementModalPayload.actions``) are bound to
        number keys ``1``–``9`` and an actions hint line is rendered; pressing a
        key closes the modal and then dispatches that :class:`ActionDescriptor`
        back to its plugin via :meth:`dispatch_action` (§A reverse-channel).
        ``Esc`` / ``Ctrl-C`` close without dispatching.

        #671 — the content window is focusable. It was not, so ``show_modal``'s
        focus failed, the keys stayed with the hidden input and none of these
        bindings ever ran: the modal could not be closed, and what was typed
        under it went to the model. The action is dispatched after the modal is
        unmounted, because an action with ``confirm`` opens a dialog in the same
        single slot, and the closing modal's unmount would take it down (until
        #701: an unmount names its modal now, and the slot stacks).
        """
        renderable = self.build_tool_renderable(envelope)
        actions = list(getattr(envelope.payload, "actions", None) or [])

        def build(_result: asyncio.Future[Any]) -> AnyContainer:
            from prompt_toolkit.layout import HSplit

            def _choose(action: ActionDescriptor | None) -> None:
                _resolve(_result, action)

            kb = self._build_modal_keybindings(actions, _choose)
            parts: list[AnyContainer] = [
                self._float_content(renderable, focusable=True),
                self._hint_row(actions),
            ]
            return HSplit(parts, key_bindings=kb)

        async def _run() -> None:
            chosen = await show_modal(self._chrome, build)
            if isinstance(chosen, ActionDescriptor):
                self.dispatch_action(chosen)

        self._spawn(_run())

    def _build_modal_keybindings(
        self,
        actions: list[ActionDescriptor],
        choose: Callable[[ActionDescriptor | None], None],
    ) -> Any:
        """Esc/Ctrl-C close (``None``); number keys 1–9 choose the matching action.

        Enter is taken and does nothing: the chrome's Enter would submit the
        input line the modal hides (as the confirm dialog's, ADR-0121).
        """
        from prompt_toolkit.key_binding import KeyBindings

        kb = KeyBindings()
        kb.add("escape")(lambda _e: choose(None))
        kb.add("c-c")(lambda _e: choose(None))
        kb.add("enter")(lambda _e: None)
        kb.add("c-j")(lambda _e: None)
        for index, action in enumerate(actions[:9], start=1):

            def _handler(_e: Any, _action: ActionDescriptor = action) -> None:
                choose(_action)

            kb.add(str(index))(_handler)
        return kb

    @staticmethod
    def _render_action_hints(actions: list[ActionDescriptor], width: int = _RENDER_WIDTH) -> Text:
        """``[1] action  [2] action  [Esc] close``: the modal's keys, cut to ``width``.

        #671 — the owner's call: the cancel key is shown, as every pi dialog
        does, with or without actions. The line breaks between hints only, so a
        hint is never split or cut off.
        """
        from rich.cells import cell_len

        items = [f"[{i}] {action.action}" for i, action in enumerate(actions[:9], start=1)]
        items.append("[Esc] close")
        lines: list[str] = []
        for item in items:
            if lines and cell_len(f"{lines[-1]}  {item}") <= width:
                lines[-1] = f"{lines[-1]}  {item}"
            else:
                lines.append(item)
        return Text("\n".join(lines))

    def _hint_row(self, actions: list[ActionDescriptor]) -> AnyContainer:
        """The hint line(s), laid out again at the terminal's width on each render."""
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.layout import Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        def _text() -> ANSI:
            width = self._live_width()
            hint = self._render_action_hints(actions, width=width)
            return ANSI("\n".join(RichComponent(hint).render(width)))

        return Window(FormattedTextControl(_text), dont_extend_height=True)

    def _live_width(self) -> int:
        """The terminal's columns, at most the render width (that, when unknown)."""
        try:
            columns = int(self._chrome.app.output.get_size().columns)
        except Exception:  # noqa: BLE001 — no app yet / a duck-typed chrome
            return self._width
        return max(1, min(self._width, columns))

    # --- ActionDescriptor reverse-channel (§A) ----------------------------

    def dispatch_action(self, action: ActionDescriptor) -> None:
        """Route an :class:`ActionDescriptor` back to its plugin (``plugin_action``).

        When ``action.confirm`` is set, spawn an async path that awaits the
        confirm dialog (``ctx.confirm``) and only emits if the user accepts;
        otherwise emit synchronously. The EventBus payload is the wire-safe
        ``action.model_dump(mode="json")`` (no function refs cross the channel).
        Emit failures are contained + logged — a faulty reverse-channel must not
        abort the modal or the session.
        """
        if action.confirm and self._confirm is not None:
            self._spawn(self._dispatch_with_confirm(action))
            return
        self._emit_action(action)

    async def _dispatch_with_confirm(self, action: ActionDescriptor) -> None:
        confirm = self._confirm
        if confirm is None:  # pragma: no cover — guarded by dispatch_action
            return
        try:
            ok = await confirm(action.confirm or "")
        except Exception:  # noqa: BLE001 — a faulty dialog must not crash the loop
            _log.warning("descriptor: confirm failed for action %r", action.action, exc_info=True)
            return
        if ok:
            self._emit_action(action)

    def _emit_action(self, action: ActionDescriptor) -> None:
        if self._event_bus is None:
            _log.debug("descriptor: no event_bus; dropping action %r", action.action)
            return
        try:
            self._event_bus.emit("plugin_action", action.model_dump(mode="json"))
        except Exception:  # noqa: BLE001 — contained + logged (EventBus swallows
            # handler exc, but the emit call itself / model_dump must not bubble).
            _log.warning("descriptor: plugin_action emit failed for %r", action.action, exc_info=True)

    # --- command-route (PARTIAL — store only) -----------------------------

    def _render_command_route(self, envelope: DescriptorEnvelope, key: str) -> None:
        # Store route metadata; live autocomplete completion is DEFERRED
        # (ADR-0105:86 autocomplete dispatch deferred). The registry dedups
        # command-route on the `command` discriminator (not id), so a same-command
        # re-emit under a different id replaces one store entry — drop any prior
        # render-side route for the same command (keyed here by ns:id) so a stale
        # description/keybind can't linger for a re-pointed command.
        command = getattr(envelope.payload, "command", None)
        if command is not None:
            stale = [
                k
                for k, p in self.command_routes.items()
                if k != key and getattr(p, "command", None) == command
            ]
            for k in stale:
                del self.command_routes[k]
        self.command_routes[key] = envelope.payload

    # --- breadcrumb (→ dedicated breadcrumb row, §D) ----------------------

    def _render_breadcrumb(self, envelope: DescriptorEnvelope, key: str) -> None:  # noqa: ARG002
        self._recompose_breadcrumbs()

    def _recompose_breadcrumbs(self) -> None:
        labels = [
            str(getattr(env.payload, "label", "")) for env in self._registry.by_kind("breadcrumb")
        ]
        self._chrome.set_breadcrumb_line(" › ".join(p for p in labels if p))

    # --- agent-metric (composed metric row, §E) ---------------------------

    # All agent-metrics share ONE widget slot — a single horizontal strip — so
    # they render as a metric ROW (inline ``full_screen=False`` model, ADR-0105),
    # not per-metric lines / a VSplit sidebar (the true ``slot:agent-metric``
    # sidebar is a Web Phase 6 concern; documented divergence, spec §1.E).
    _AGENT_METRIC_SLOT = "__agent_metrics__"

    def _render_agent_metric(self, envelope: DescriptorEnvelope, key: str) -> None:  # noqa: ARG002
        self._recompose_agent_metrics()

    def _recompose_agent_metrics(self) -> None:
        cells: list[Text] = []
        for env in self._registry.by_kind("agent-metric"):
            payload = env.payload
            label = getattr(payload, "label", "")
            value = getattr(payload, "value", "")
            delta = getattr(payload, "delta", None)
            level = getattr(payload, "level", "info")
            segment = f"{label}: {value}"
            if delta:
                segment = f"{segment} ({delta})"
            color = _LEVEL_STYLE.get(level, "")
            cells.append(Text(segment, style=color) if color else Text(segment))
        if not cells:
            self._chrome.set_widget(self._AGENT_METRIC_SLOT, None)
            return
        lines = RichComponent(Columns(cells)).render(self._width)
        self._chrome.set_widget(self._AGENT_METRIC_SLOT, lines)


def _dotted_lookup(value: Any, path: str) -> Any:
    """Walk a simple dotted-key path into nested ``dict``s (§B; not full JSONPath).

    ``"a.b"`` → ``value["a"]["b"]``. A missing/non-dict step returns ``None`` so
    the caller falls back to the raw content (full JSONPath DEFERRED, spec §2).
    """
    current = value
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def _dotted_lookup_text(result_text: str, path: str | None) -> str | None:
    """Resolve ``text_path`` against JSON-parsed ``result_text`` (dotted key)."""
    if not path:
        return None
    try:
        parsed = json.loads(result_text)
    except (ValueError, TypeError):
        return None
    found = _dotted_lookup(parsed, path)
    return None if found is None else str(found)


def _resolve(result: asyncio.Future[Any], value: Any) -> None:
    if not result.done():
        result.set_result(value)


__all__ = ["DescriptorRegistry", "DescriptorRenderer", "ListModulesProbe"]
