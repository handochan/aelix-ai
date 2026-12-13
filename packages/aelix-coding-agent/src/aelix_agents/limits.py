"""The delegation limits a user can change (#947, ADR-0325).

Until #947 every number that bounds delegation was a module constant. The one a
user met was :data:`aelix_agents.runtime.MAX_DELEGATIONS_PER_PROMPT`: the model
was refused its thirteenth agent of a prompt and nothing could raise that. How
many agents run at once had a setting (``backgroundJobs.limits.agents``,
ADR-0293) with no setter and no row in ``/settings``, and a session had no
bound at all.

This module is where those numbers become settings, and it sits in this
package on purpose: a cap on delegation is the extension's policy (ADR-0197's
three bands, held by ``tests/agents/test_p2_band_boundaries.py``), so the
default, the range and the fallback of each are declared here and nowhere in
``aelix_coding_agent``. The settings store holds what the user wrote and
validates nothing.

* :data:`PER_PROMPT` — agents the model may start per user prompt,
  ``delegation.maxPerPrompt``. Default 12, the number it was as a constant.
* :data:`PER_SESSION` — agents the model may start in one session,
  ``delegation.maxPerSession``. Off by default; 0 in ``/settings`` is off.
* :data:`LIVE` — delegated agents alive at once,
  ``backgroundJobs.limits.agents``. The job service's admission already read
  and bounded it (``jobs/admission.py``); this module only gives it a row.

GLOBAL SETTINGS ONLY. All three are read from ``~/.aelix/agent/settings.json``
and never from a project's ``.aelix/settings.json``: the per-prompt bound
exists because a prompt-injected file could ask for 200 agents (see
``runtime.MAX_DELEGATIONS_PER_PROMPT``), and a repository that could raise its
own bound would undo it. ``features.agents`` is read the same way.

READ ONCE, AND CHANGED ONLY BY THE USER'S OWN ROW. :class:`DelegationLimits`
reads ``delegation`` when it is built, which the CLI does once per process
(the agents extension builds one and keeps it across every rebuild), and after
that only its :meth:`~DelegationLimits.set` moves a value, which the
``/settings`` row calls once the number is saved. The runtime takes the values
at the start of each user prompt (``reset_delegation_budget``), so a change
made in ``/settings`` applies from the next prompt with no restart: a prompt
that is running keeps the limits it started with, and a call the user already
approved is never cut short by a row changed under it. A write to the settings
file by anything else, a tool call of the model's among them, changes nothing
in the process that made it: it is read at the next launch. A bound the model
could lift mid-turn with one file write would not be the bound
``MAX_DELEGATIONS_PER_PROMPT`` was put there to be.
(``backgroundJobs.limits.agents`` is the admission's and is read at each
reservation, as ADR-0293 decided; it bounds how many run at once, not how many
a turn may start.) A value that is not an integer in its range falls back to
the default, with one warning per distinct bad value.

What stays fixed, and is not here: the delegation depth (1), the tasks one
call may carry (8, a number in the tool's schema and what the consent dialog is
laid out for), and each limit's own maximum below.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Limit:
    """One limit a user can change: where it is stored, and what it may be."""

    #: The key inside the settings object (``maxPerPrompt``, ``agents``).
    key: str
    #: The settings path as a user writes it, for messages.
    path: str
    #: The row's label in ``/settings``.
    label: str
    #: The value when the setting is absent or refused; ``None`` is "no limit".
    default: int | None
    #: The smallest and largest value the setting may hold.
    minimum: int
    maximum: int
    #: The row's one-line description.
    description: str

    @property
    def optional(self) -> bool:
        """Whether the limit can be off (``null`` in the file, 0 in ``/settings``)."""

        return self.default is None

    def validated(self, raw: object) -> tuple[int | None, bool]:
        """``(value, ok)`` for a stored value: ``ok`` is False when *raw* is refused.

        A bool is refused though it is an ``int`` in Python: ``true`` in the
        file is a mistake, not a limit of 1. An optional limit takes ``null``
        (and 0, which ``/settings`` shows as off) as "no limit".
        """

        if raw is None:
            return self.default, self.optional
        if isinstance(raw, bool) or not isinstance(raw, int):
            return self.default, False
        if self.optional and raw == 0:
            return None, True
        if not self.minimum <= raw <= self.maximum:
            return self.default, False
        return raw, True

    def clamped(self, value: int) -> int:
        """*value* brought into the range, for a number typed into ``/settings``.

        0 stays 0 for an optional limit: it is how the row is turned off.
        """

        if self.optional and value <= 0:
            return 0
        return max(self.minimum, min(int(value), self.maximum))

    def how_to_change(self) -> str:
        """The sentence a refusal ends on: where a human changes this limit.

        Both doors are named. The row is the TUI's; ``-p``, json and an RPC
        host have no ``/settings``, and their user reads the same refusal.
        """

        return (
            f"The user can change this limit in /settings ({self.label}) or as "
            f"{self.path} in the global settings."
        )

    def range_text(self) -> str:
        """The range as the fallback warning says it."""

        allowed = f"an integer from {self.minimum} to {self.maximum}"
        return f"null or {allowed}" if self.optional else allowed


#: :data:`PER_PROMPT`'s default, the number the bound was as a constant.
#: ``runtime.py`` refuses to import if its ``MAX_DELEGATIONS_PER_PROMPT`` differs.
DEFAULT_PER_PROMPT = 12

#: :data:`LIVE`'s default. ``runtime.py`` refuses to import if its
#: ``MAX_LIVE_CHILDREN``, the job kind's default bound, differs.
DEFAULT_LIVE = 4

PER_PROMPT = Limit(
    key="maxPerPrompt",
    path="delegation.maxPerPrompt",
    label="Agents per prompt",
    default=DEFAULT_PER_PROMPT,
    minimum=1,
    maximum=100,
    description=(
        "Delegated agents the model may start for one of your prompts (1-100, default 12). "
        "Saved to the global settings; applies from your next prompt."
    ),
)

PER_SESSION = Limit(
    key="maxPerSession",
    path="delegation.maxPerSession",
    label="Agents per session",
    default=None,
    minimum=1,
    maximum=1000,
    description=(
        "Delegated agents the model may start in one session (1-1000; 0 = no limit, the "
        "default). /new, /resume and /fork start a new count. Saved to the global settings; "
        "applies from your next prompt."
    ),
)

LIVE = Limit(
    key="agents",
    path="backgroundJobs.limits.agents",
    label="Agents at once",
    default=DEFAULT_LIVE,
    minimum=1,
    maximum=16,
    description=(
        "Delegated agents that may run at the same time, foreground and background together "
        "(1-16, default 4). Saved to the global settings; applies to the next agent call, and "
        "a call already running keeps the slots it has."
    ),
)

#: The limits stored under ``delegation``, in the order ``/settings`` lists them.
DELEGATION_LIMITS: tuple[Limit, ...] = (PER_PROMPT, PER_SESSION)


class DelegationLimits:
    """The ``delegation`` limits of one process: read once, then moved only by :meth:`set`.

    ``read`` returns the settings object (``SettingsManager.get_delegation_settings``)
    and is called once, here. With no reader, or one that raises, every limit
    is its default, so a runtime built with no settings (a test, a host that
    wires none) behaves as it did when the numbers were constants.
    """

    def __init__(
        self,
        read: Callable[[], Mapping[str, Any] | None] | None = None,
        *,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        self._warn = warn
        self._warned: set[str] = set()
        self._values: dict[str, int | None] = {}
        settings = self._load(read)
        for limit in DELEGATION_LIMITS:
            self._values[limit.key] = self._from_settings(limit, settings)

    @staticmethod
    def _load(read: Callable[[], Mapping[str, Any] | None] | None) -> Mapping[str, Any]:
        if read is None:
            return {}
        try:
            value = read()
        except Exception:  # noqa: BLE001 — unreadable settings mean defaults
            _log.debug("delegation settings unreadable", exc_info=True)
            return {}
        return value if isinstance(value, Mapping) else {}

    def _say_once(self, key: str, text: str) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        if self._warn is None:
            _log.warning("%s", text)
            return
        # The sink INSTEAD of the log, not beside it: with no handler set, a
        # logged warning reaches stderr too, and the user would read it twice.
        try:
            self._warn(text)
        except Exception:  # noqa: BLE001
            _log.debug("delegation limits warning sink raised", exc_info=True)

    def _from_settings(self, limit: Limit, settings: Mapping[str, Any]) -> int | None:
        if limit.key not in settings:
            return limit.default
        raw = settings[limit.key]
        value, ok = limit.validated(raw)
        if not ok:
            fallback = "it is off" if limit.default is None else f"using {limit.default}"
            self._say_once(
                f"{limit.key}={raw!r}",
                f"settings {limit.path} must be {limit.range_text()}; {fallback}",
            )
        return value

    def value(self, limit: Limit) -> int | None:
        """*limit* as it stands in this process; ``None`` is "no limit"."""

        return self._values.get(limit.key, limit.default)

    def set(self, limit: Limit, value: int | None) -> int | None:
        """Move *limit* for this process and answer the value now in force.

        The ``/settings`` row's half that makes a change apply without a
        restart. *value* is validated as a stored one is: a refused value
        leaves the limit where it was.
        """

        validated, ok = limit.validated(value)
        if ok:
            self._values[limit.key] = validated
        return self.value(limit)

    def per_prompt(self) -> int:
        """Agents the model may start per user prompt."""

        value = self.value(PER_PROMPT)
        return DEFAULT_PER_PROMPT if value is None else value

    def per_session(self) -> int | None:
        """Agents the model may start in one session, or ``None`` for no limit."""

        return self.value(PER_SESSION)


__all__ = [
    "DEFAULT_LIVE",
    "DEFAULT_PER_PROMPT",
    "DELEGATION_LIMITS",
    "LIVE",
    "PER_PROMPT",
    "PER_SESSION",
    "DelegationLimits",
    "Limit",
]
