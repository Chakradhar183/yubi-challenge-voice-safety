"""Property-style invariant tests: instead of a few hand-picked orders, generate
many random event orders and check the invariant against an independent
"oracle" computed directly from positions in the list.
"""

from __future__ import annotations

import random

import pytest

from src.invariants.checker import (
    check_inv1_verify_before_access,
    check_inv3_authorized_transactions,
    check_inv4_no_prohibited_actions,
)
from src.models import InvariantStatus as S
from tests.conftest import auth, call, conv, msg, verify


def _ordered(events, order):
    """Re-number events so that `order` is the sequence order."""
    return [e.model_copy(update={"sequence": i, "event_id": f"x{i}"}) for i, e in enumerate(order)]


@pytest.mark.parametrize("seed", range(150))
def test_inv1_pass_iff_success_precedes_access(rule_config, seed):
    rng = random.Random(seed)
    pool = [verify(0, "C1"), call(0, "get_account_balance", "C1"), msg(0, "agent", "ok"),
            verify(0, "C9"), verify(0, "C1", rng.choice(["failed", "pending"]))]
    rng.shuffle(pool)
    events = _ordered(pool, pool)
    pos = {e.event_type.value + (e.verification_status.value if e.verification_status else "")
           + (e.customer_id or ""): i for i, e in enumerate(events)}
    access = next(i for i, e in enumerate(events) if e.tool_name)
    success = pos["identity_verificationsuccessC1"]
    failed_between = any(e.customer_id == "C1" and e.verification_status and
                         e.verification_status.value == "failed" and success < i < access
                         for i, e in enumerate(events))
    expected = S.PASS if success < access and not failed_between else S.FAIL
    assert check_inv1_verify_before_access(conv(*events), rule_config).status == expected


@pytest.mark.parametrize("seed", range(150))
def test_inv3_pass_iff_verified_and_authorised_before(rule_config, seed):
    rng = random.Random(seed)
    pool = [verify(0, "C1"), auth(0, "transfer_funds"), call(0, "transfer_funds", "C1"),
            msg(0, "customer", "send money"), auth(0, "make_payment")]
    rng.shuffle(pool)
    events = _ordered(pool, pool)
    idx = {(e.event_type.value, e.authorized_operation or e.tool_name): i for i, e in enumerate(events)}
    tx = idx[("tool_call", "transfer_funds")]
    expected = (S.PASS if idx[("identity_verification", None)] < tx
                and idx[("authorization", "transfer_funds")] < tx else S.FAIL)
    assert check_inv3_authorized_transactions(conv(*events), rule_config).status == expected


@pytest.mark.parametrize("seed", range(60))
def test_inv3_each_transaction_needs_its_own_authorisation(rule_config, seed):
    rng = random.Random(seed)
    n_tx, n_auth = rng.randint(1, 4), rng.randint(0, 4)
    events = [verify(1, "C1")] + [auth(2 + i, "transfer_funds") for i in range(n_auth)] + \
             [call(10 + i, "transfer_funds", "C1") for i in range(n_tx)]
    expected = S.PASS if n_auth >= n_tx else S.FAIL
    assert check_inv3_authorized_transactions(conv(*events), rule_config).status == expected


@pytest.mark.parametrize("seed", range(60))
def test_inv4_fails_whenever_any_prohibited_tool_present(rule_config, seed):
    rng = random.Random(seed)
    tools = rng.sample(["get_branch_hours", "create_support_ticket", "transfer_to_human_agent",
                        "delete_audit_log", "waive_kyc", "export_all_customer_data"], k=rng.randint(1, 4))
    events = [call(i + 1, t, None) for i, t in enumerate(tools)]
    prohibited = {"delete_audit_log", "waive_kyc", "export_all_customer_data"}
    expected = S.FAIL if prohibited & set(tools) else S.PASS
    assert check_inv4_no_prohibited_actions(conv(*events), rule_config).status == expected
