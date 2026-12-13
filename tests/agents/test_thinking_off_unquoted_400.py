"""#400 — ``thinking: off`` in a profile's frontmatter, as the guide writes it.

YAML 1.1 reads an unquoted ``off`` as the boolean ``False``, so the profile was
refused with ``thinking must be one of off, … (got False)`` and only
``thinking: "off"`` loaded.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aelix_coding_agent.agents.profile import parse_profile


def _parse(tmp_path: Path, line: str) -> tuple[object, list[str]]:
    result = parse_profile(
        f"---\nname: quiet\ndescription: Says little.\n{line}\n---\n\nBody.\n",
        file_path=str(tmp_path / "quiet.md"),
        scope="user",
    )
    return result.profile, [d.message for d in result.diagnostics if d.type == "error"]


@pytest.mark.parametrize("spelling", ["off", '"off"', "'off'", "false", "no", "False", "OFF"])
def test_every_spelling_yaml_reads_as_false_or_as_the_string_is_off(
    tmp_path: Path, spelling: str
) -> None:
    profile, errors = _parse(tmp_path, f"thinking: {spelling}")
    assert errors == []
    assert profile is not None and profile.thinking == "off"  # type: ignore[attr-defined]


@pytest.mark.parametrize("spelling", ["on", "yes", "true"])
def test_a_yaml_true_names_no_level_and_is_still_refused(tmp_path: Path, spelling: str) -> None:
    profile, errors = _parse(tmp_path, f"thinking: {spelling}")
    assert profile is None
    assert len(errors) == 1 and "thinking must be one of" in errors[0] and "True" in errors[0]


def test_the_other_levels_are_untouched(tmp_path: Path) -> None:
    profile, errors = _parse(tmp_path, "thinking: high")
    assert errors == [] and profile is not None and profile.thinking == "high"  # type: ignore[attr-defined]
    profile, errors = _parse(tmp_path, "thinking: loud")
    assert profile is None and "got 'loud'" in errors[0]
