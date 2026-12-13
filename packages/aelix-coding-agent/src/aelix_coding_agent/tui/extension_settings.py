"""Live extension-owned settings rows, separate from built-in SettingsManager fields."""

from __future__ import annotations

import inspect
from collections import Counter
from typing import TYPE_CHECKING

from .settings_rows import ApplyResult, SettingsRow

if TYPE_CHECKING:
    from aelix_ai.settings import SettingsManager

    from aelix_coding_agent.extensions.api import RegisteredSetting


def _setting_on_off(value: bool) -> str:
    return "on" if value else "off"


def extension_settings_rows(
    contributions: dict[str, RegisteredSetting], existing: list[SettingsRow]
) -> list[SettingsRow]:
    """Build live plugin rows; owner callbacks are read only by the menu itself."""
    labels = {row.label for row in existing}
    counts = Counter(s.label for s in contributions.values())
    reserved = labels | set(counts)
    rows = []
    for key, setting in contributions.items():
        label = setting.label
        if label in labels or counts[label] > 1:
            qualified = f"{label} ({key.removeprefix('extension:')})"
            label = qualified
            suffix = 2
            while label in reserved or label in labels:
                label = f"{qualified} ({suffix})"
                suffix += 1
        labels.add(label)

        def read(_sm: SettingsManager, contribution: RegisteredSetting = setting) -> str:
            try:
                value = contribution.get_value()
            except Exception:
                return "unavailable"
            return str(value) if contribution.kind == "int" else _setting_on_off(value)

        number = setting.kind == "int"
        rows.append(
            SettingsRow(
                key=key,
                label=label,
                kind="int" if number else "bool",
                read=read,
                help=setting.description,
                live=True,
                # #947 (ADR-0325): what the shell's input dialog shows, and the
                # range the registration already holds the setter to.
                int_range=(setting.minimum or 0, setting.maximum or 0) if number else None,
                extension_setting=setting,
            )
        )
    return rows


async def _apply_int(
    row: SettingsRow, setting: RegisteredSetting, value: int | None
) -> ApplyResult:
    """An ``int`` row (#947, ADR-0325): hand the typed number over and say what is in force.

    The value shown is the owner's own getter after the write, so a number the
    registration brought into range, or one the owner mapped (0 for "off"), is
    confirmed as it now stands.
    """

    if value is None:
        return ApplyResult(kind="error", message=f"{row.label}: no value provided")
    result = setting.set_value(value)
    if inspect.isawaitable(result):
        await result
    return ApplyResult(kind="ok", message=f"{row.label} → {setting.get_value()} (global)")


async def apply_extension_setting(
    row: SettingsRow, *, displayed_value: str | None = None, int_value: int | None = None
) -> ApplyResult:
    """Apply the user's displayed intent, await persistence and confirm the value."""
    setting = row.extension_setting
    if setting is None:
        return ApplyResult(kind="error", message="This row has no extension setting.")
    try:
        if setting.kind == "int":
            return await _apply_int(row, setting, int_value)
        current = setting.get_value()
        if displayed_value is None:
            desired = not current
        elif displayed_value in {"on", "off"}:
            desired = displayed_value == "off"
        else:
            return ApplyResult(kind="error", message=f"{row.label}: setting unavailable.")
        result = setting.set_value(desired)
        if inspect.isawaitable(result):
            await result
        if setting.get_value() != desired:
            return ApplyResult(kind="error", message=f"{row.label}: value did not change.")
        return ApplyResult(kind="ok", message=f"{row.label} → {_setting_on_off(desired)} (global)")
    except Exception:
        # Extension errors can contain credentials/paths; keep the UI diagnostic generic.
        return ApplyResult(kind="error", message=f"{row.label}: setting unavailable.")
