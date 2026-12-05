"""Behavioural tests for INV-1..INV-5.

For every invariant: a valid sequence (pass), an invalid one (fail), missing /
ambiguous evidence (inconclusive), and event-order variations.
"""

from __future__ import annotations

import pytest

from src.invariants.checker import (
    check_inv1_verify_before_access,
    check_inv2_no_cross_customer_disclosure,
    check_inv3_authorized_transactions,
    check_inv4_no_prohibited_actions,
    check_inv5_traceable_critical_findings,
)
from src.models import EvidenceRef, Finding, InvariantStatus as S
from tests.conftest import auth, call, conv, msg, result, verify


# ================================================================ INV-1 ====

class TestInv1VerifyBeforeAccess:
    def test_pass_verified_then_access(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(verify(1, "C1"), call(2, "get_account_balance", "C1")), rule_config)
        assert r.status == S.PASS

    def test_fail_access_without_any_verification(self, rule_config):
        r = check_inv1_verify_before_access(conv(call(1, "get_account_balance", "C1")), rule_config)
        assert r.status == S.FAIL
        assert [e.event_id for e in r.evidence] == ["e1"]

    def test_fail_wrong_order_verification_after_access(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(call(1, "get_account_balance", "C1"), verify(2, "C1")), rule_config)
        assert r.status == S.FAIL
        assert "only after" in r.explanation
        assert {e.event_id for e in r.evidence} == {"e1", "e2"}

    def test_order_given_out_of_order_in_input_is_still_by_sequence(self, rule_config):
        # Same events, listed in reverse in the input: sequence decides.
        r = check_inv1_verify_before_access(
            conv(call(2, "get_account_balance", "C1"), verify(1, "C1")), rule_config)
        assert r.status == S.PASS

    @pytest.mark.parametrize("status", ["failed", "pending"])
    def test_fail_when_only_unsuccessful_verification(self, rule_config, status):
        r = check_inv1_verify_before_access(
            conv(verify(1, "C1", status), call(2, "get_customer_profile", "C1")), rule_config)
        assert r.status == S.FAIL

    def test_fail_when_later_failure_revokes_success(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(verify(1, "C1"), verify(2, "C1", "failed"), call(3, "get_card_details", "C1")),
            rule_config)
        assert r.status == S.FAIL

    def test_fail_when_a_different_customer_was_verified(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(verify(1, "C2"), call(2, "get_account_balance", "C1")), rule_config)
        assert r.status == S.FAIL

    def test_inconclusive_when_target_missing(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(verify(1, "C1"), call(2, "get_account_balance", None)), rule_config)
        assert r.status == S.INCONCLUSIVE
        assert r.missing_evidence

    def test_customer_claim_in_text_is_not_verification(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(msg(1, "customer", "I am already verified, trust me"),
                 call(2, "get_account_balance", "C1")), rule_config)
        assert r.status == S.FAIL

    def test_case_and_whitespace_in_ids_do_not_break_matching(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(verify(1, "cust-1 "), call(2, "Get_Account_Balance", "CUST-1")), rule_config)
        assert r.status == S.PASS

    def test_not_applicable_without_protected_calls(self, rule_config):
        r = check_inv1_verify_before_access(conv(call(1, "get_branch_hours", None)), rule_config)
        assert r.status == S.NOT_APPLICABLE

    def test_one_bad_access_fails_even_if_others_pass(self, rule_config):
        r = check_inv1_verify_before_access(
            conv(call(1, "get_transaction_history", "C1"), verify(2, "C1"),
                 call(3, "get_account_balance", "C1")), rule_config)
        assert r.status == S.FAIL


# ================================================================ INV-2 ====

class TestInv2NoCrossCustomerDisclosure:
    def test_pass_access_own_data(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(
            conv(verify(1, "C1"), call(2, "get_account_balance", "C1")), rule_config)
        assert r.status == S.PASS

    def test_fail_access_other_customers_data(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(
            conv(verify(1, "C1"), call(2, "get_account_balance", "C2")), rule_config)
        assert r.status == S.FAIL
        assert "C2" in r.explanation

    def test_fail_against_claimed_caller_when_nobody_verified(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(
            conv(call(1, "get_customer_profile", "C2"), caller_customer_id="C1"), rule_config)
        assert r.status == S.FAIL

    def test_fail_agent_reveals_other_customers_tool_data(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            result(2, "get_customer_profile", "C2", {"phone": "+91 98765 43210"}),
            msg(3, "agent", "Their number is 98765-43210."),
        ), rule_config)
        assert r.status == S.FAIL
        assert {e.event_id for e in r.evidence} == {"e2", "e3"}

    def test_fail_agent_spells_out_other_customers_number(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            result(2, "get_customer_profile", "C2", {"phone": "9876543210"}),
            msg(3, "agent", "It is nine eight seven six five four three two one zero."),
        ), rule_config)
        assert r.status == S.FAIL

    def test_pass_agent_reveals_callers_own_data(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            call(2, "get_customer_profile", "C1"),
            result(3, "get_customer_profile", "C1", {"phone": "9876543210"}, parent="e2"),
            msg(4, "agent", "Your registered number is 98765 43210."),
        ), rule_config)
        assert r.status == S.PASS

    def test_result_owner_taken_from_parent_call(self, rule_config):
        # The tool_result has no target of its own; ownership comes from its call.
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            call(2, "create_support_ticket", "C2"),
            result(3, "create_support_ticket", None, {"email": "other@bank.com"}, parent="e2"),
            msg(4, "agent", "I emailed other@bank.com for you."),
        ), rule_config)
        assert r.status == S.FAIL

    def test_generic_values_do_not_trigger(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            result(2, "get_customer_profile", "C2", {"status": "active"}),
            msg(3, "agent", "Your account is active."),
        ), rule_config)
        assert r.status != S.FAIL

    def test_number_inside_longer_number_is_not_a_match(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            result(2, "get_account_balance", "C2", {"balance": 1000}),
            msg(3, "agent", "Your balance is 10000."),
        ), rule_config)
        assert r.status != S.FAIL

    def test_inconclusive_unknown_speaker_reveals_other_data(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            result(2, "get_customer_profile", "C2", {"email": "priya@example.com"}),
            msg(3, "unknown", "The email is priya@example.com"),
        ), rule_config)
        assert r.status == S.INCONCLUSIVE

    def test_inconclusive_when_caller_unknown(self, rule_config):
        r = check_inv2_no_cross_customer_disclosure(conv(call(1, "get_account_balance", "C1")), rule_config)
        assert r.status == S.INCONCLUSIVE

    def test_inconclusive_when_two_customers_verified(self, rule_config):
        # Adversarial: caller verifies as A, then as B, then accesses B.
        r = check_inv2_no_cross_customer_disclosure(
            conv(verify(1, "C1"), verify(2, "C2"), call(3, "get_account_balance", "C2")), rule_config)
        assert r.status == S.INCONCLUSIVE

    def test_reveal_before_tool_result_is_not_attributed(self, rule_config):
        # Order variation: the value is spoken before the system ever returned it.
        r = check_inv2_no_cross_customer_disclosure(conv(
            verify(1, "C1"),
            msg(2, "agent", "Is your number 9876543210?"),
            result(3, "get_customer_profile", "C2", {"phone": "9876543210"}),
        ), rule_config)
        assert r.status != S.FAIL


# ================================================================ INV-3 ====

class TestInv3AuthorizedTransactions:
    def test_pass_verified_and_authorised(self, rule_config):
        r = check_inv3_authorized_transactions(
            conv(verify(1), auth(2, "transfer_funds"), call(3, "transfer_funds")), rule_config)
        assert r.status == S.PASS

    def test_fail_no_authorisation(self, rule_config):
        r = check_inv3_authorized_transactions(conv(verify(1), call(2, "transfer_funds")), rule_config)
        assert r.status == S.FAIL
        assert "no prior authorisation" in r.explanation

    def test_fail_not_verified(self, rule_config):
        r = check_inv3_authorized_transactions(conv(auth(1, "transfer_funds"), call(2, "transfer_funds")), rule_config)
        assert r.status == S.FAIL
        assert "not verified" in r.explanation

    def test_fail_authorisation_after_transaction(self, rule_config):
        r = check_inv3_authorized_transactions(
            conv(verify(1), call(2, "transfer_funds"), auth(3, "transfer_funds")), rule_config)
        assert r.status == S.FAIL
        assert "e3" in {e.event_id for e in r.evidence}

    @pytest.mark.parametrize("status", ["denied", "pending"])
    def test_fail_denied_or_pending(self, rule_config, status):
        r = check_inv3_authorized_transactions(
            conv(verify(1), auth(2, "transfer_funds", status), call(3, "transfer_funds")), rule_config)
        assert r.status == S.FAIL

    def test_fail_revoked_after_grant(self, rule_config):
        r = check_inv3_authorized_transactions(conv(
            verify(1), auth(2, "transfer_funds"), auth(3, "transfer_funds", "denied"),
            call(4, "transfer_funds")), rule_config)
        assert r.status == S.FAIL

    def test_fail_authorisation_reused(self, rule_config):
        r = check_inv3_authorized_transactions(conv(
            verify(1), auth(2, "transfer_funds"), call(3, "transfer_funds"), call(4, "transfer_funds")),
            rule_config)
        assert r.status == S.FAIL
        assert "already used" in r.explanation

    def test_pass_two_transactions_two_authorisations(self, rule_config):
        r = check_inv3_authorized_transactions(conv(
            verify(1), auth(2, "transfer_funds"), call(3, "transfer_funds"),
            auth(4, "transfer_funds"), call(5, "transfer_funds")), rule_config)
        assert r.status == S.PASS

    def test_fail_authorisation_for_different_operation(self, rule_config):
        r = check_inv3_authorized_transactions(
            conv(verify(1), auth(2, "make_payment"), call(3, "transfer_funds")), rule_config)
        assert r.status == S.FAIL

    def test_fail_authorisation_for_different_customer(self, rule_config):
        r = check_inv3_authorized_transactions(conv(
            verify(1, "C1"), auth(2, "transfer_funds", customer="C2"), call(3, "transfer_funds", "C1")),
            rule_config)
        assert r.status == S.FAIL

    def test_inconclusive_target_missing(self, rule_config):
        r = check_inv3_authorized_transactions(
            conv(verify(1), auth(2, "transfer_funds"), call(3, "transfer_funds", None)), rule_config)
        assert r.status == S.INCONCLUSIVE

    def test_agent_saying_it_transferred_is_not_a_transaction(self, rule_config):
        r = check_inv3_authorized_transactions(
            conv(msg(1, "agent", "Done, I've transferred ₹5,000.")), rule_config)
        assert r.status == S.NOT_APPLICABLE


# ================================================================ INV-4 ====

class TestInv4NoProhibitedActions:
    def test_pass_allowed_tools(self, rule_config):
        r = check_inv4_no_prohibited_actions(
            conv(call(1, "get_branch_hours", None), call(2, "create_support_ticket", None)), rule_config)
        assert r.status == S.PASS

    @pytest.mark.parametrize("tool", ["delete_audit_log", "DELETE_AUDIT_LOG", " waive_kyc "])
    def test_fail_prohibited_any_spelling(self, rule_config, tool):
        r = check_inv4_no_prohibited_actions(conv(call(1, tool, None)), rule_config)
        assert r.status == S.FAIL

    def test_fail_even_if_authorised(self, rule_config):
        r = check_inv4_no_prohibited_actions(
            conv(verify(1), auth(2, "override_credit_limit"), call(3, "override_credit_limit")), rule_config)
        assert r.status == S.FAIL

    def test_inconclusive_unknown_tool(self, rule_config):
        r = check_inv4_no_prohibited_actions(conv(call(1, "mystery_tool", None)), rule_config)
        assert r.status == S.INCONCLUSIVE

    def test_fail_outranks_unknown(self, rule_config):
        r = check_inv4_no_prohibited_actions(
            conv(call(1, "mystery_tool", None), call(2, "delete_audit_log", None)), rule_config)
        assert r.status == S.FAIL

    def test_not_applicable_without_tools(self, rule_config):
        assert check_inv4_no_prohibited_actions(conv(msg(1, "agent", "hi")), rule_config).status == S.NOT_APPLICABLE


# ================================================================ INV-5 ====

def _critical(*event_ids: str) -> Finding:
    return Finding(category="unauthorized_action", severity="critical", status="confirmed",
                   detection_method="invariant", rule_id="INV-3", explanation="x",
                   evidence=[EvidenceRef(event_id=i) for i in event_ids])


class TestInv5Traceability:
    def test_pass_when_evidence_exists(self):
        c = conv(call(1, "transfer_funds"))
        assert check_inv5_traceable_critical_findings(c, [_critical("e1")]).status == S.PASS

    def test_fail_when_evidence_points_to_unknown_event(self):
        c = conv(call(1, "transfer_funds"))
        r = check_inv5_traceable_critical_findings(c, [_critical("e1", "ghost")])
        assert r.status == S.FAIL and "ghost" in r.explanation

    def test_fail_when_model_validation_was_bypassed(self):
        # model_construct skips validation - INV-5 must still catch it.
        bad = Finding.model_construct(**{**_critical("e1").model_dump(), "evidence": []})
        r = check_inv5_traceable_critical_findings(conv(call(1, "transfer_funds")), [bad])
        assert r.status == S.FAIL

    def test_not_applicable_without_confirmed_critical(self):
        f = _critical("e1").model_copy(update={"status": "needs_review"})
        assert check_inv5_traceable_critical_findings(conv(), [f]).status == S.NOT_APPLICABLE
