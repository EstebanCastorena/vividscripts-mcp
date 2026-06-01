"""Unit tests for shared model helpers (KAN-114)."""

from __future__ import annotations

import re

import pytest

from vividscripts_mcp.models import PROJECT_NAME_PATTERN, sanitize_project_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Tuesday At Noon", "Tuesday_At_Noon"),
        ("  leading and trailing  ", "leading_and_trailing"),
        ("multi  spaces", "multi_spaces"),  # collapse a run of spaces → one _
        ("Already_Valid-Name", "Already_Valid-Name"),
        ("dropped!@#$chars", "droppedchars"),
        ("Café Déjà", "Caf_Dj"),  # non-ASCII letters dropped, space → _
    ],
)
def test_sanitize_project_name_coerces_to_valid(raw: str, expected: str) -> None:
    result = sanitize_project_name(raw)
    assert result == expected
    assert re.match(PROJECT_NAME_PATTERN, result)


def test_sanitize_project_name_truncates_to_64() -> None:
    result = sanitize_project_name("a" * 200)
    assert len(result) == 64
    assert re.match(PROJECT_NAME_PATTERN, result)


def test_sanitize_project_name_underscore_suffix_stays_valid() -> None:
    """A caller-appended ``_N`` conflict suffix stays valid; ``(N)`` would not."""
    base = sanitize_project_name("Dark Forest")
    assert re.match(PROJECT_NAME_PATTERN, f"{base}_1")
    assert not re.match(PROJECT_NAME_PATTERN, f"{base} (1)")


@pytest.mark.parametrize("raw", ["", "   ", "!@#$%", "日本語"])
def test_sanitize_project_name_rejects_unsalvageable(raw: str) -> None:
    with pytest.raises(ValueError, match="cannot derive a valid project name"):
        sanitize_project_name(raw)
