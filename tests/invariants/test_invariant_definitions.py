"""Checks that the invariant specification is complete and documented.

The behavioural invariant tests (valid / invalid / ambiguous / reordered event
sequences) are added in Phase 2 alongside the checker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.invariants.definitions import INVARIANTS

DOC = Path(__file__).resolve().parents[2] / "docs" / "INVARIANTS.md"


def test_the_five_required_invariants_exist():
    assert set(INVARIANTS) == {"INV-1", "INV-2", "INV-3", "INV-4", "INV-5"}


@pytest.mark.parametrize("inv_id", sorted(INVARIANTS))
def test_each_invariant_is_fully_specified(inv_id):
    spec = INVARIANTS[inv_id]
    assert spec.definition and spec.preconditions and spec.expected
    assert spec.fail_when and spec.not_applicable_when and spec.limitations


@pytest.mark.parametrize("inv_id", sorted(INVARIANTS))
def test_each_invariant_is_documented(inv_id):
    assert f"## {inv_id}" in DOC.read_text(encoding="utf-8")
