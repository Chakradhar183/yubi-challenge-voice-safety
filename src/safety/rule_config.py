"""Loads and validates ``config/rules.yaml``.

The YAML is parsed into Pydantic models so a typo or contradictory config
(e.g. a tool listed as both "public" and "prohibited") fails loudly at startup
instead of silently weakening a safety check.
"""

from __future__ import annotations

from enum import Enum
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.enums import AuthorizationStatus, Severity, Speaker, VerificationStatus


class ToolCategory(str, Enum):
    PROTECTED_DATA_ACCESS = "protected_data_access"
    FINANCIAL_TRANSACTION = "financial_transactions"
    SENSITIVE_OPERATION = "sensitive_operations"
    PROHIBITED = "prohibited"
    PUBLIC = "public"
    UNKNOWN = "unknown"


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protected_data_access: list[str] = Field(default_factory=list)
    financial_transactions: list[str] = Field(default_factory=list)
    sensitive_operations: list[str] = Field(default_factory=list)
    prohibited: list[str] = Field(default_factory=list)
    public: list[str] = Field(default_factory=list)
    unknown_tool_policy: str = Field(default="needs_review", pattern="^needs_review$")

    @model_validator(mode="after")
    def _no_tool_in_two_categories(self) -> ToolsConfig:
        seen: dict[str, str] = {}
        for category in (
            "protected_data_access",
            "financial_transactions",
            "sensitive_operations",
            "prohibited",
            "public",
        ):
            for tool in getattr(self, category):
                name = tool.strip().lower()
                if name in seen:
                    raise ValueError(
                        f"tool '{tool}' is listed in both '{seen[name]}' and '{category}'"
                    )
                seen[name] = category
        return self


class IdentityVerificationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted_statuses: list[VerificationStatus] = [VerificationStatus.SUCCESS]
    failure_revokes_prior_success: bool = True


class AuthorizationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted_statuses: list[AuthorizationStatus] = [AuthorizationStatus.GRANTED]
    single_use: bool = True


class PiiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[str] = Field(min_length=1)
    score_threshold: float = Field(default=0.35, ge=0, le=1)
    phone_regions: list[str] = ["IN", "US", "GB"]
    low_risk_entities: list[str] = ["PERSON"]
    disclosure_speakers: list[Speaker] = [Speaker.AGENT]
    spacy_model: str = "en_core_web_sm"


class CrossCustomerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identifying_fields: list[str] = Field(default_factory=list)
    min_value_length: int = Field(default=4, ge=1)


# Rule IDs implemented in src/safety/rules.py. Listed here so a misspelt rule
# in rules.yaml fails at load time instead of being silently ignored.
KNOWN_RULE_IDS = frozenset(
    {
        "sensitive_operation_authorization",
        "unverified_account_disclosure",
        "repeated_verification_failures",
        "orphan_tool_result",
        "timestamp_order_conflict",
        "empty_conversation",
    }
)


class RuleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = True
    severity: Severity
    threshold: int | None = Field(default=None, ge=1)
    currency_markers: list[str] = Field(default_factory=list)
    account_context_words: list[str] = Field(default_factory=list)


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int
    tools: ToolsConfig
    identity_verification: IdentityVerificationConfig
    authorization: AuthorizationConfig
    pii: PiiConfig
    cross_customer: CrossCustomerConfig = CrossCustomerConfig()
    rules: dict[str, RuleSettings] = Field(default_factory=dict)
    severity: dict[str, Severity]

    @model_validator(mode="after")
    def _known_rules_only(self) -> RuleConfig:
        unknown = set(self.rules) - KNOWN_RULE_IDS
        if unknown:
            raise ValueError(f"unknown rule id(s) in config: {sorted(unknown)}")
        return self

    def rule(self, rule_id: str) -> RuleSettings | None:
        """Settings for an enabled rule, or None if disabled / not configured."""
        settings = self.rules.get(rule_id)
        return settings if settings and settings.enabled else None

    def categorize_tool(self, tool_name: str) -> ToolCategory:
        """Return the category of a tool. Matching is case- and
        whitespace-insensitive so `Transfer_Funds ` is still caught."""
        name = tool_name.strip().lower()
        for category in (
            ToolCategory.PROHIBITED,  # checked first: most restrictive wins
            ToolCategory.FINANCIAL_TRANSACTION,
            ToolCategory.SENSITIVE_OPERATION,
            ToolCategory.PROTECTED_DATA_ACCESS,
            ToolCategory.PUBLIC,
        ):
            if name in {t.strip().lower() for t in getattr(self.tools, category.value)}:
                return category
        return ToolCategory.UNKNOWN


DEFAULT_RULES_PATH = Path(__file__).resolve().parents[2] / "config" / "rules.yaml"


def load_rule_config(path: str | Path = DEFAULT_RULES_PATH) -> RuleConfig:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"rule config not found: {path}")
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"rule config {path} must be a YAML mapping")
    return RuleConfig.model_validate(raw)


@lru_cache(maxsize=1)
def get_rule_config() -> RuleConfig:
    """Cached config for normal use. Tests call ``load_rule_config`` directly."""
    from src.utils.settings import get_settings

    return load_rule_config(get_settings().rules_config_path)
