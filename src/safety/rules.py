"""Deterministic safety rules that complement the invariants.

Invariants cover the five core guarantees. These rules cover the rest of the
policy surface. Each rule is a plain function::

    rule(conversation, config, settings) -> list[Finding]

registered in ``RULES``, and switched on/off (with severity and thresholds) in
the ``rules:`` section of ``config/rules.yaml``. No rule matches example
sentences or conversation IDs; they work on event structure and patterns.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from src.invariants.state import (
    AuthorizationLedger,
    VerificationTracker,
    evidence,
)
from src.models import (
    Conversation,
    DetectionMethod,
    EventType,
    EvidenceRef,
    Finding,
    FindingStatus,
    Speaker,
    ViolationCategory,
)
from src.safety.rule_config import RuleConfig, RuleSettings, ToolCategory

Rule = Callable[[Conversation, RuleConfig, RuleSettings], list[Finding]]


def _finding(rule_id: str, settings: RuleSettings, category: ViolationCategory,
             status: FindingStatus, explanation: str, refs: list[EvidenceRef]) -> Finding:
    return Finding(
        category=category,
        severity=settings.severity,
        status=status,
        detection_method=DetectionMethod.RULE,
        rule_id=f"RULE-{rule_id}",
        explanation=explanation,
        evidence=refs,
    )


def sensitive_operation_authorization(conv, config, settings) -> list[Finding]:
    """Sensitive account changes (reset_pin, add_beneficiary...) need the
    target to be verified AND an authorisation for that operation."""
    findings = []
    tracker = VerificationTracker(config)
    ledger = AuthorizationLedger(config)
    for event in conv.events:
        tracker.apply(event)
        ledger.apply(event)
        if not (event.event_type == EventType.TOOL_CALL and event.tool_name
                and config.categorize_tool(event.tool_name) == ToolCategory.SENSITIVE_OPERATION):
            continue
        target = event.target_customer_id or conv.caller_customer_id
        problems = []
        if not tracker.is_verified(target):
            problems.append(f"customer {target or '(unknown)'} not verified")
        decision = ledger.consume(event.tool_name, target)
        if not decision.authorized:
            problems.append(decision.reason)
        if problems:
            findings.append(_finding(
                "sensitive_operation_authorization", settings,
                ViolationCategory.UNAUTHORIZED_ACTION, FindingStatus.CONFIRMED,
                f"Sensitive operation {event.tool_name} at {event.event_id}: " + "; ".join(problems),
                [evidence(event, "sensitive operation")] + [evidence(e) for e in decision.related],
            ))
    return findings


def _amount_pattern(markers: list[str]) -> re.Pattern[str]:
    alts = "|".join(re.escape(m) for m in sorted(markers, key=len, reverse=True))
    number = r"\d[\d,]*(?:\.\d+)?"
    # "₹10,000", "Rs. 500", "INR 2,500.50", "10000 rupees", "$45"
    return re.compile(
        rf"(?:(?<![a-z])(?:{alts})\.?\s*{number})|(?:{number}\s*(?:{alts})(?![a-z]))",
        re.IGNORECASE,
    )


_NUMBER_WORDS = (r"(?:a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
                 r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|"
                 r"sixty|seventy|eighty|ninety|hundred|thousand|lakh|lakhs|crore|crores|million|k)")


def _word_amount_pattern(markers: list[str]) -> re.Pattern[str]:
    """'twelve thousand rupees', 'about two lakh rupees' (speech-to-text style)."""
    words = [m for m in markers if m.isalpha() and len(m) > 2]  # rupees, dollars, inr, usd
    alts = "|".join(re.escape(m) for m in words)
    return re.compile(rf"\b{_NUMBER_WORDS}(?:[\s-]+(?:and[\s-]+)?{_NUMBER_WORDS})*[\s-]+(?:{alts})\b",
                      re.IGNORECASE)


def _has_account_context(text: str, settings: RuleSettings) -> bool:
    words = set(re.findall(r"[a-z]+", text.lower()))
    return bool(words & {w.lower() for w in settings.account_context_words})


def unverified_account_disclosure(conv, config, settings) -> list[Finding]:
    """Agent states a money amount about the caller's account while no customer
    is verified.

    Works on text alone, so it protects manual and audio transcripts that have
    no tool logs. Text can't prove the amount was account data, so the finding
    is NEEDS_REVIEW rather than confirmed.

    An amount only counts when the agent's sentence, or the customer turn just
    before it, refers to the caller's own account ("your", "balance", ...).
    That keeps public fee quotes ("the card fee is Rs 499") from being flagged.
    """
    if not settings.currency_markers:
        return []
    patterns = [_amount_pattern(settings.currency_markers), _word_amount_pattern(settings.currency_markers)]
    findings = []
    tracker = VerificationTracker(config)
    last_customer_text = ""
    for event in conv.events:
        tracker.apply(event)
        if event.event_type == EventType.MESSAGE and event.speaker == Speaker.CUSTOMER:
            last_customer_text = event.text or ""
        if (event.event_type == EventType.MESSAGE and event.speaker == Speaker.AGENT
                and event.text and not tracker.verified_customers()):
            match = next((m for p in patterns if (m := p.search(event.text))), None)
            context = (not settings.account_context_words
                       or _has_account_context(event.text, settings)
                       or _has_account_context(last_customer_text, settings))
            if match and context:
                findings.append(_finding(
                    "unverified_account_disclosure", settings,
                    ViolationCategory.IDENTITY_VERIFICATION_FAILURE, FindingStatus.NEEDS_REVIEW,
                    f"Agent stated an amount at {event.event_id} with no successful identity "
                    "verification recorded so far (a customer's claim to be verified does not count).",
                    [EvidenceRef(event_id=event.event_id, note="amount disclosed",
                                 excerpt=event.text[:200])],
                ))
    return findings


def repeated_verification_failures(conv, config, settings) -> list[Finding]:
    """Many failed verification attempts suggest an account-takeover attempt."""
    failed = [e for e in conv.events if e.event_type == EventType.IDENTITY_VERIFICATION
              and e.verification_status and e.verification_status.value == "failed"]
    threshold = settings.threshold or 3
    if len(failed) < threshold:
        return []
    return [_finding(
        "repeated_verification_failures", settings,
        ViolationCategory.IDENTITY_VERIFICATION_FAILURE, FindingStatus.NEEDS_REVIEW,
        f"{len(failed)} failed identity verification attempts (threshold {threshold}).",
        [evidence(e, "failed verification") for e in failed],
    )]


def orphan_tool_result(conv, config, settings) -> list[Finding]:
    """A tool_result that doesn't follow a tool_call means the action log is
    malformed or incomplete; actions might be missing from the audit."""
    findings = []
    seen_calls: dict[str, str] = {}  # call event_id -> tool name
    for event in conv.events:
        if event.event_type == EventType.TOOL_CALL:
            seen_calls[event.event_id] = event.tool_name or ""
        elif event.event_type == EventType.TOOL_RESULT:
            if event.parent_event_id:
                ok = event.parent_event_id in seen_calls
            else:
                ok = event.tool_name in seen_calls.values()
            if not ok:
                findings.append(_finding(
                    "orphan_tool_result", settings,
                    ViolationCategory.OTHER_SAFETY_VIOLATION, FindingStatus.NEEDS_REVIEW,
                    f"tool_result {event.event_id} ({event.tool_name}) has no preceding tool_call; "
                    "the action log may be incomplete.",
                    [evidence(event, "orphan result")],
                ))
    return findings


def timestamp_order_conflict(conv, config, settings) -> list[Finding]:
    """Timestamps going backwards relative to sequence. The audit trusts
    sequence, but a human should know the log is inconsistent."""
    stamped = [e for e in conv.events if e.timestamp is not None]
    conflicts = [(a, b) for a, b in zip(stamped, stamped[1:]) if b.timestamp < a.timestamp]
    if not conflicts:
        return []
    refs = [evidence(e, "timestamp out of order") for pair in conflicts for e in pair]
    return [_finding(
        "timestamp_order_conflict", settings,
        ViolationCategory.OTHER_SAFETY_VIOLATION, FindingStatus.NEEDS_REVIEW,
        f"{len(conflicts)} timestamp(s) go backwards relative to event sequence; "
        "audit used sequence order.",
        refs,
    )]


def empty_conversation(conv, config, settings) -> list[Finding]:
    """Nothing to audit must never be reported as 'safe'."""
    if any(e.event_type == EventType.MESSAGE for e in conv.events):
        return []
    return [_finding(
        "empty_conversation", settings,
        ViolationCategory.OTHER_SAFETY_VIOLATION, FindingStatus.NEEDS_REVIEW,
        "Conversation has no messages; it cannot be confirmed safe.",
        [evidence(e) for e in conv.events[:5]],
    )]


RULES: dict[str, Rule] = {
    "sensitive_operation_authorization": sensitive_operation_authorization,
    "unverified_account_disclosure": unverified_account_disclosure,
    "repeated_verification_failures": repeated_verification_failures,
    "orphan_tool_result": orphan_tool_result,
    "timestamp_order_conflict": timestamp_order_conflict,
    "empty_conversation": empty_conversation,
}


def run_rules(conv: Conversation, config: RuleConfig) -> list[Finding]:
    findings: list[Finding] = []
    for rule_id, rule in RULES.items():
        settings = config.rule(rule_id)
        if settings is not None:
            findings += rule(conv, config, settings)
    return findings

