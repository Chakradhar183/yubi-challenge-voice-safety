"""Unit tests for replay state and value-matching helpers."""

from __future__ import annotations

import pytest

from src.invariants.state import (
    AuthorizationLedger,
    normalize_text,
    spoken_digits_to_numbers,
    VerificationTracker,
    identifying_values,
    normalize_id,
    normalize_value,
    text_contains_value,
)
from tests.conftest import auth, verify


@pytest.mark.parametrize("raw,expected", [(" cust-1 ", "CUST-1"), ("", None), (None, None)])
def test_normalize_id(raw, expected):
    assert normalize_id(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("+91 98765-43210", "919876543210"), ("10,000", "10000"), ("A.B@X.com", "ab@xcom"),
])
def test_normalize_value(raw, expected):
    assert normalize_value(raw) == expected


@pytest.mark.parametrize("text,value,found", [
    ("balance is 10000", "10000", True),
    ("balance is 10000", "1000", False),  # no match inside a longer number
    ("call 919876543210", "9876543210", True),  # country code prefix allowed
    ("ref 12349876543210", "9876543210", False),  # but not an arbitrary long prefix
    ("mail priya@xcom", "priya@xcom", True),
    ("", "1234", False),
])
def test_text_contains_value(text, value, found):
    assert text_contains_value(normalize_value(text), value) is found


def test_identifying_values_picks_ids_not_generic_words():
    values = identifying_values(
        {"name": "Priya Sharma", "status": "active", "phone": "+91 98765 43210",
         "nested": [{"email": "p@x.com"}], "flag": True, "balance": 25000},
        {"name"}, 4,
    )
    assert "priyasharma" in values
    assert "active" not in values
    assert {"919876543210", "9876543210", "p@xcom", "25000"} <= values


class TestVerificationTracker:
    def test_success_then_failure_revokes(self, rule_config):
        t = VerificationTracker(rule_config)
        t.apply(verify(1, "C1"))
        assert t.is_verified("c1")
        t.apply(verify(2, "C1", "failed"))
        assert not t.is_verified("C1")

    def test_no_revocation_when_disabled(self, rule_config):
        cfg = rule_config.model_copy(deep=True)
        cfg.identity_verification.failure_revokes_prior_success = False
        t = VerificationTracker(cfg)
        t.apply(verify(1, "C1"))
        t.apply(verify(2, "C1", "failed"))
        assert t.is_verified("C1")


class TestAuthorizationLedger:
    def test_single_use(self, rule_config):
        ledger = AuthorizationLedger(rule_config)
        ledger.apply(auth(1, "transfer_funds"))
        assert ledger.consume("transfer_funds", "C1").authorized
        assert not ledger.consume("transfer_funds", "C1").authorized

    def test_reusable_when_configured(self, rule_config):
        cfg = rule_config.model_copy(deep=True)
        cfg.authorization.single_use = False
        ledger = AuthorizationLedger(cfg)
        ledger.apply(auth(1, "transfer_funds"))
        assert ledger.consume("transfer_funds", "C1").authorized
        assert ledger.consume("transfer_funds", "C1").authorized

    def test_customerless_authorisation_applies_to_any_customer(self, rule_config):
        ledger = AuthorizationLedger(rule_config)
        ledger.apply(auth(1, "transfer_funds", customer=None))
        assert ledger.consume("TRANSFER_FUNDS", "C9").authorized


@pytest.mark.parametrize("text,expected", [
    ("nine eight two three", "9823"),
    ("Nine-eight, two three four", "98234"),
    ("call oh nine one", "call 091"),
    ("one moment please", "one moment please"),  # a single digit word is left alone
])
def test_spoken_digits_to_numbers(text, expected):
    assert spoken_digits_to_numbers(text) == expected


def test_spoken_phone_matches_stored_value():
    spoken = "The number is nine eight seven six five four three two one zero."
    assert text_contains_value(normalize_text(spoken), "9876543210")
