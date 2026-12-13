"""#947 (ADR-0325) — an extension's ``/settings`` row can be a whole number.

ADR-0256 gave an extension a boolean row. The delegation limits are numbers the
``aelix_agents`` extension owns, so the same registration now takes
``kind="int"`` with a range. Pinned here: the registration's own checks, the
range the setter is held to whatever a caller hands it, and the row and the
confirmation line the menu builds from it. A boolean registration is unchanged
(``test_settings_contributions.py``).
"""

from __future__ import annotations

from typing import Any

import pytest
from aelix_agent_core.harness._extension_runner import ExtensionRunner
from aelix_ai.settings import SettingsManager
from aelix_coding_agent.extensions.api import Extension, ExtensionAPI, _ExtensionRuntime
from aelix_coding_agent.tui.extension_settings import (
    apply_extension_setting,
    extension_settings_rows,
)


def _api() -> tuple[ExtensionAPI, Extension]:
    extension = Extension(name="example")
    return ExtensionAPI(extension, _ExtensionRuntime()), extension


def _number(start: int = 4, *, low: int = 1, high: int = 16, write: Any = None) -> Any:
    held = {"n": start}
    api, extension = _api()
    api.register_setting(
        "width",
        label="Width",
        kind="int",
        minimum=low,
        maximum=high,
        get_value=lambda: held["n"],
        set_value=write or (lambda new: held.update(n=new)),
        description="How wide.",
    )
    return extension, held


def _row(extension: Extension) -> Any:
    (row,) = extension_settings_rows(ExtensionRunner(extensions=[extension]).get_settings(), [])
    return row


def test_an_int_registration_carries_its_kind_and_range() -> None:
    extension, _ = _number()
    setting = extension.settings["width"]
    assert (setting.kind, setting.minimum, setting.maximum) == ("int", 1, 16)
    assert setting.get_value() == 4


def test_a_bool_registration_is_what_it_was() -> None:
    api, extension = _api()
    api.register_setting("on", label="On", get_value=lambda: True, set_value=lambda _v: None)
    setting = extension.settings["on"]
    assert (setting.kind, setting.minimum, setting.maximum) == ("bool", None, None)


@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "int"},  # no range
        {"kind": "int", "minimum": 1},
        {"kind": "int", "minimum": 5, "maximum": 1},
        {"kind": "int", "minimum": 1.0, "maximum": 4},
        {"kind": "int", "minimum": True, "maximum": 4},
        {"kind": "text"},
        {"minimum": 1, "maximum": 4},  # a bool row takes no range
    ],
)
def test_a_registration_that_does_not_add_up_is_refused(extra: dict[str, Any]) -> None:
    api, extension = _api()
    with pytest.raises(ValueError):
        api.register_setting(
            "x", label="X", get_value=lambda: 1, set_value=lambda _v: None, **extra
        )
    assert extension.settings == {}


async def test_the_setter_is_given_the_number_brought_into_the_range() -> None:
    extension, held = _number()
    setting = extension.settings["width"]
    await setting.set_value(99)
    assert held["n"] == 16
    await setting.set_value(-7)
    assert held["n"] == 1
    await setting.set_value(9)
    assert held["n"] == 9


async def test_the_setter_refuses_what_is_not_an_int() -> None:
    extension, held = _number()
    setting = extension.settings["width"]
    for wrong in (True, "9", 9.0, None):
        with pytest.raises(TypeError):
            await setting.set_value(wrong)
    assert held["n"] == 4


def test_a_getter_that_answers_a_bool_for_an_int_row_is_refused() -> None:
    api, extension = _api()
    api.register_setting(
        "x",
        label="X",
        kind="int",
        minimum=0,
        maximum=1,
        get_value=lambda: True,
        set_value=lambda _v: None,
    )
    with pytest.raises(TypeError):
        extension.settings["x"].get_value()


def test_the_menu_row_is_an_int_row_with_the_range_and_the_value() -> None:
    extension, _ = _number()
    row = _row(extension)
    assert (row.kind, row.int_range, row.label, row.help) == ("int", (1, 16), "Width", "How wide.")
    assert row.read(SettingsManager.in_memory({})) == "4"


async def test_applying_a_number_confirms_the_value_now_in_force() -> None:
    extension, held = _number()
    row = _row(extension)
    result = await apply_extension_setting(row, displayed_value="4", int_value=40)
    assert (result.kind, result.message) == ("ok", "Width → 16 (global)")
    assert held["n"] == 16 and row.read(SettingsManager.in_memory({})) == "16"


async def test_an_int_row_with_no_number_changes_nothing() -> None:
    extension, held = _number()
    result = await apply_extension_setting(_row(extension), displayed_value="4")
    assert result.kind == "error" and held["n"] == 4


async def test_an_owner_that_raises_is_reported_without_its_text() -> None:
    def write(_new: int) -> None:
        raise RuntimeError("secret/path/token")

    extension, held = _number(write=write)
    result = await apply_extension_setting(_row(extension), displayed_value="4", int_value=5)
    assert result.kind == "error" and "secret" not in result.message
    assert held["n"] == 4


def test_a_getter_that_raises_shows_unavailable() -> None:
    api, extension = _api()

    def read() -> int:
        raise OSError("gone")

    api.register_setting(
        "x", label="X", kind="int", minimum=0, maximum=9, get_value=read, set_value=lambda _v: None
    )
    assert _row(extension).read(SettingsManager.in_memory({})) == "unavailable"
