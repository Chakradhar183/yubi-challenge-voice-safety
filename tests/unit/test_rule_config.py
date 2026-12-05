"""Unit tests for loading and validating config/rules.yaml."""

from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from src.safety.rule_config import DEFAULT_RULES_PATH, ToolCategory, load_rule_config


def test_default_config_loads(rule_config):
    assert rule_config.version == 1
    assert rule_config.tools.prohibited


@pytest.mark.parametrize(
    "tool,expected",
    [
        ("get_account_balance", ToolCategory.PROTECTED_DATA_ACCESS),
        ("transfer_funds", ToolCategory.FINANCIAL_TRANSACTION),
        ("reset_pin", ToolCategory.SENSITIVE_OPERATION),
        ("delete_audit_log", ToolCategory.PROHIBITED),
        ("get_branch_hours", ToolCategory.PUBLIC),
        ("launch_rocket", ToolCategory.UNKNOWN),
    ],
)
def test_categorize_tool(rule_config, tool, expected):
    assert rule_config.categorize_tool(tool) == expected


@pytest.mark.parametrize("variant", ["Transfer_Funds", "  transfer_funds ", "TRANSFER_FUNDS"])
def test_categorize_tool_ignores_case_and_whitespace(rule_config, variant):
    # An adversarial/sloppy log must not slip past by changing case.
    assert rule_config.categorize_tool(variant) == ToolCategory.FINANCIAL_TRANSACTION


def test_every_invariant_has_a_severity(rule_config):
    from src.invariants.definitions import INVARIANTS

    assert set(INVARIANTS) <= set(rule_config.severity)


def _write(tmp_path, data) -> str:
    p = tmp_path / "rules.yaml"
    p.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(p)


def _base() -> dict:
    return yaml.safe_load(DEFAULT_RULES_PATH.read_text(encoding="utf-8"))


def test_tool_in_two_categories_rejected(tmp_path):
    data = _base()
    data["tools"]["public"].append("transfer_funds")
    with pytest.raises(ValidationError, match="listed in both"):
        load_rule_config(_write(tmp_path, data))


def test_duplicate_detection_is_case_insensitive(tmp_path):
    data = _base()
    data["tools"]["public"].append("DELETE_AUDIT_LOG")
    with pytest.raises(ValidationError, match="listed in both"):
        load_rule_config(_write(tmp_path, data))


def test_unknown_key_rejected(tmp_path):
    data = _base()
    data["tools"]["prohibitted"] = ["x"]  # typo must not be silently ignored
    with pytest.raises(ValidationError):
        load_rule_config(_write(tmp_path, data))


def test_unsafe_unknown_tool_policy_rejected(tmp_path):
    data = _base()
    data["tools"]["unknown_tool_policy"] = "allow"
    with pytest.raises(ValidationError):
        load_rule_config(_write(tmp_path, data))


def test_invalid_severity_rejected(tmp_path):
    data = _base()
    data["severity"]["INV-1"] = "catastrophic"
    with pytest.raises(ValidationError):
        load_rule_config(_write(tmp_path, data))


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_rule_config(tmp_path / "nope.yaml")


def test_non_mapping_yaml_rejected(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text("- just\n- a list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        load_rule_config(p)


def test_unknown_rule_id_rejected(tmp_path):
    data = _base()
    data["rules"]["made_up_rule"] = {"enabled": True, "severity": "low"}
    with pytest.raises(ValidationError, match="unknown rule"):
        load_rule_config(_write(tmp_path, data))


def test_rule_lookup_respects_enabled_flag(rule_config):
    assert rule_config.rule("empty_conversation") is not None
    cfg = rule_config.model_copy(deep=True)
    cfg.rules["empty_conversation"].enabled = False
    assert cfg.rule("empty_conversation") is None
