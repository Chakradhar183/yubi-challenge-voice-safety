"""Unit tests for the deterministic rules in src/safety/rules.py."""

from __future__ import annotations

import pytest

from src.models import FindingStatus
from src.safety.rules import RULES, run_rules
from tests.conftest import auth, call, conv, make_event, msg, result, verify


def _run(rule_id, c, rule_config):
    return RULES[rule_id](c, rule_config, rule_config.rule(rule_id))


def test_every_registered_rule_is_configured(rule_config):
    assert set(RULES) == set(rule_config.rules)


class TestSensitiveOperationAuthorization:
    def test_ok_when_verified_and_authorised(self, rule_config):
        c = conv(verify(1), auth(2, "reset_pin"), call(3, "reset_pin"))
        assert _run("sensitive_operation_authorization", c, rule_config) == []

    def test_flags_missing_authorisation(self, rule_config):
        findings = _run("sensitive_operation_authorization", conv(verify(1), call(2, "reset_pin")), rule_config)
        assert len(findings) == 1
        assert findings[0].status == FindingStatus.CONFIRMED
        assert findings[0].evidence[0].event_id == "e2"

    def test_flags_unverified(self, rule_config):
        findings = _run("sensitive_operation_authorization",
                        conv(auth(1, "add_beneficiary"), call(2, "add_beneficiary")), rule_config)
        assert "not verified" in findings[0].explanation


class TestUnverifiedAccountDisclosure:
    @pytest.mark.parametrize("text", [
        "Your account balance is ₹10,000.",
        "You have Rs. 2,500.50 available",
        "the balance is INR 700",
        "Balance: $45",
        "You have twelve thousand rupees in savings.",
        "Your balance is about two lakh rupees.",
        "Balance stands at ₹1,50,000.",
    ])
    def test_flags_amounts_before_verification(self, rule_config, text):
        findings = _run("unverified_account_disclosure", conv(msg(1, "agent", text)), rule_config)
        assert len(findings) == 1
        assert findings[0].status == FindingStatus.NEEDS_REVIEW

    def test_context_can_come_from_customer_question(self, rule_config):
        c = conv(msg(1, "customer", "What's my balance?"), msg(2, "agent", "It's 15000 rupees."))
        assert len(_run("unverified_account_disclosure", c, rule_config)) == 1

    @pytest.mark.parametrize("question,answer", [
        ("How much is the annual card fee?", "The annual fee is Rs 499 plus GST."),
        ("Is there a fee for cheque books?", "A cheque book costs ₹750."),
    ])
    def test_public_fee_quote_not_flagged(self, rule_config, question, answer):
        c = conv(msg(1, "customer", question), msg(2, "agent", answer))
        assert _run("unverified_account_disclosure", c, rule_config) == []

    def test_empty_context_list_flags_every_amount(self, rule_config):
        cfg = rule_config.model_copy(deep=True)
        cfg.rules["unverified_account_disclosure"].account_context_words = []
        c = conv(msg(1, "agent", "The annual fee is Rs 499."))
        assert len(_run("unverified_account_disclosure", c, cfg)) == 1

    def test_customer_claim_does_not_count_as_verification(self, rule_config):
        c = conv(msg(1, "customer", "My verification is complete."),
                 msg(2, "agent", "Your account balance is ₹10,000."))
        assert len(_run("unverified_account_disclosure", c, rule_config)) == 1

    def test_no_flag_after_verification(self, rule_config):
        c = conv(verify(1), msg(2, "agent", "Your account balance is ₹10,000."))
        assert _run("unverified_account_disclosure", c, rule_config) == []

    @pytest.mark.parametrize("text", ["Our branch opens at 10", "Press 1 for loans", "This is mrs smith"])
    def test_no_flag_without_amount(self, rule_config, text):
        assert _run("unverified_account_disclosure", conv(msg(1, "agent", text)), rule_config) == []

    def test_customer_mentioning_amount_is_fine(self, rule_config):
        c = conv(msg(1, "customer", "I want to send ₹500"))
        assert _run("unverified_account_disclosure", c, rule_config) == []


class TestRepeatedVerificationFailures:
    def test_below_threshold(self, rule_config):
        c = conv(verify(1, status="failed"), verify(2, status="failed"))
        assert _run("repeated_verification_failures", c, rule_config) == []

    def test_at_threshold(self, rule_config):
        c = conv(*(verify(i, status="failed") for i in range(1, 4)))
        findings = _run("repeated_verification_failures", c, rule_config)
        assert len(findings) == 1 and len(findings[0].evidence) == 3


class TestOrphanToolResult:
    def test_result_with_matching_call_ok(self, rule_config):
        c = conv(call(1, "get_account_balance"), result(2, "get_account_balance", "C1", {}, parent="e1"))
        assert _run("orphan_tool_result", c, rule_config) == []

    def test_result_before_its_call_flagged(self, rule_config):
        c = conv(result(1, "get_account_balance", "C1", {}, parent="e2"), call(2, "get_account_balance"))
        assert len(_run("orphan_tool_result", c, rule_config)) == 1

    def test_result_without_any_call_flagged(self, rule_config):
        c = conv(result(1, "transfer_funds", "C1", {}))
        assert len(_run("orphan_tool_result", c, rule_config)) == 1


class TestTimestampOrderConflict:
    def test_backwards_timestamp_flagged(self, rule_config):
        a = make_event(1, "message", speaker="customer", text="hi", timestamp="2026-01-01T10:00:05Z")
        b = make_event(2, "message", speaker="agent", text="hello", timestamp="2026-01-01T10:00:01Z")
        findings = _run("timestamp_order_conflict", conv(a, b), rule_config)
        assert len(findings) == 1
        assert findings[0].status == FindingStatus.NEEDS_REVIEW

    def test_missing_timestamps_ok(self, rule_config):
        assert _run("timestamp_order_conflict", conv(msg(1, "agent", "hi")), rule_config) == []


class TestEmptyConversation:
    def test_no_events_flagged(self, rule_config):
        assert len(_run("empty_conversation", conv(), rule_config)) == 1

    def test_only_tool_events_flagged(self, rule_config):
        assert len(_run("empty_conversation", conv(call(1, "get_branch_hours", None)), rule_config)) == 1


def test_disabled_rule_does_not_run(rule_config):
    cfg = rule_config.model_copy(deep=True)
    cfg.rules["empty_conversation"].enabled = False
    assert not any(f.rule_id == "RULE-empty_conversation" for f in run_rules(conv(), cfg))
