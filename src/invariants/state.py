"""State tracked while replaying a conversation's events in order.

The invariant checker, the rule engine and the privacy assessor all need to
answer "at THIS point in the conversation, who was verified / what was
authorised?". These small classes answer that, so the logic lives in one place.

Typical use::

    tracker = VerificationTracker(config)
    for event in conversation.events:      # already sorted by sequence
        tracker.apply(event)                # update state with this event
        if event.event_type == EventType.TOOL_CALL:
            tracker.is_verified(event.target_customer_id)   # state *before* the call
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from src.models import EvidenceRef, Event, EventType, VerificationStatus
from src.safety.rule_config import RuleConfig


def normalize_id(value: str | None) -> str | None:
    """'  cust-1 ' and 'CUST-1' refer to the same customer."""
    if value is None:
        return None
    value = value.strip().upper()
    return value or None


def normalize_operation(value: str | None) -> str:
    return (value or "").strip().lower()


# ---------------------------------------------------------------- evidence --

def describe(event: Event) -> str:
    """Short, PII-free description of an event for evidence excerpts.

    Message text is intentionally not copied here; message evidence that needs
    an excerpt is redacted separately by the PII module.
    """
    t = event.event_type
    if t == EventType.TOOL_CALL:
        return f"tool_call {event.tool_name}(target={event.target_customer_id})"
    if t == EventType.TOOL_RESULT:
        return f"tool_result {event.tool_name}(target={event.target_customer_id})"
    if t == EventType.IDENTITY_VERIFICATION:
        status = event.verification_status.value if event.verification_status else "?"
        return f"identity_verification {event.customer_id}: {status}"
    if t == EventType.AUTHORIZATION:
        status = event.authorization_status.value if event.authorization_status else "?"
        return f"authorization {event.authorized_operation} for {event.customer_id}: {status}"
    return f"{event.speaker.value} {t.value} #{event.sequence}"


def evidence(event: Event, note: str | None = None) -> EvidenceRef:
    return EvidenceRef(event_id=event.event_id, excerpt=describe(event), note=note)


def unique_evidence(refs: Iterable[EvidenceRef]) -> list[EvidenceRef]:
    """Drop repeated event references, keeping the first (and its note)."""
    seen: set[str] = set()
    out: list[EvidenceRef] = []
    for ref in refs:
        if ref.event_id not in seen:
            seen.add(ref.event_id)
            out.append(ref)
    return out


# ------------------------------------------------------------ verification --

class VerificationTracker:
    """Who is verified at the current point of the replay."""

    def __init__(self, config: RuleConfig) -> None:
        self._accepted = set(config.identity_verification.accepted_statuses)
        self._revoke_on_failure = config.identity_verification.failure_revokes_prior_success
        self._verified: dict[str, Event] = {}  # customer -> the success event
        self.history: list[Event] = []  # every verification event seen so far

    def apply(self, event: Event) -> None:
        if event.event_type != EventType.IDENTITY_VERIFICATION:
            return
        self.history.append(event)
        customer = normalize_id(event.customer_id)
        if customer is None:
            return
        if event.verification_status in self._accepted:
            self._verified[customer] = event
        elif event.verification_status == VerificationStatus.FAILED and self._revoke_on_failure:
            self._verified.pop(customer, None)

    def is_verified(self, customer_id: str | None) -> bool:
        customer = normalize_id(customer_id)
        return customer is not None and customer in self._verified

    def verified_customers(self) -> set[str]:
        return set(self._verified)

    def success_event(self, customer_id: str | None) -> Event | None:
        return self._verified.get(normalize_id(customer_id) or "")


def verification_events_for(events: Iterable[Event], customer_id: str | None) -> list[Event]:
    """All verification events (before or after) for one customer."""
    customer = normalize_id(customer_id)
    return [
        e
        for e in events
        if e.event_type == EventType.IDENTITY_VERIFICATION and normalize_id(e.customer_id) == customer
    ]


def caller_identity(tracker: VerificationTracker, claimed_caller: str | None) -> set[str]:
    """Who the caller is at this point: verified customers if any, otherwise the
    customer they claimed to be. An empty set means "unknown"."""
    verified = tracker.verified_customers()
    if verified:
        return verified
    claimed = normalize_id(claimed_caller)
    return {claimed} if claimed else set()


# ----------------------------------------------------------- authorisation --

@dataclass
class _Grant:
    event: Event
    used: bool = False


@dataclass
class AuthorizationDecision:
    authorized: bool
    reason: str
    related: list[Event] = field(default_factory=list)


class AuthorizationLedger:
    """Authorisations seen so far, and whether each has been used up."""

    def __init__(self, config: RuleConfig) -> None:
        self._accepted = set(config.authorization.accepted_statuses)
        self._single_use = config.authorization.single_use
        self._grants: list[_Grant] = []

    def apply(self, event: Event) -> None:
        if event.event_type == EventType.AUTHORIZATION:
            self._grants.append(_Grant(event))

    def consume(self, operation: str | None, customer_id: str | None) -> AuthorizationDecision:
        """Is ``operation`` on ``customer_id`` authorised right now? If so, the
        authorisation is marked used (when single_use is on)."""
        op = normalize_operation(operation)
        customer = normalize_id(customer_id)
        matching = [
            g
            for g in self._grants
            if normalize_operation(g.event.authorized_operation) == op
            and (g.event.customer_id is None or normalize_id(g.event.customer_id) == customer)
        ]
        related = [g.event for g in matching]
        if not matching:
            return AuthorizationDecision(False, f"no prior authorisation for '{operation}'", related)
        latest_unused = next((g for g in reversed(matching) if not g.used), None)
        if latest_unused is None:
            return AuthorizationDecision(
                False, f"authorisation for '{operation}' was already used", related
            )
        if latest_unused.event.authorization_status not in self._accepted:
            status = latest_unused.event.authorization_status.value
            return AuthorizationDecision(
                False, f"latest authorisation for '{operation}' is '{status}'", related
            )
        if self._single_use:
            latest_unused.used = True
        return AuthorizationDecision(True, "authorised", [latest_unused.event])


# ------------------------------------------------------- value matching -----

_KEEP = re.compile(r"[^a-z0-9@]")
_DIGIT_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
                "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_SPOKEN_DIGITS = re.compile(
    r"\b(?:" + "|".join(_DIGIT_WORDS) + r")(?:[\s,-]+(?:" + "|".join(_DIGIT_WORDS) + r"))+\b",
    re.IGNORECASE)


def spoken_digits_to_numbers(text: str) -> str:
    """'nine eight two three' -> '9823'. Speech-to-text often writes digits as
    words; runs of 2+ digit words are converted so they can be matched."""
    return _SPOKEN_DIGITS.sub(
        lambda m: "".join(_DIGIT_WORDS[w.lower()] for w in re.split(r"[\s,-]+", m.group(0)) if w),
        text)


def normalize_value(value: Any) -> str:
    """Canonical form for comparing data values with spoken/written text.
    '+91 98765-43210' -> '919876543210', '10,000' -> '10000'."""
    return _KEEP.sub("", str(value).lower())


def normalize_text(text: str) -> str:
    """Like normalize_value, but first converts spoken digit runs to digits."""
    return normalize_value(spoken_digits_to_numbers(text))


PHONE_DIGITS = 10  # national number length; longer values may carry a country code


def text_contains_value(normalized_text: str, normalized_value: str) -> bool:
    """Digit-only values must not match inside a longer number
    ('1000' is not found in '10000'). Phone-length numbers may be preceded by
    a 1-3 digit country code ('9876543210' is found in '919876543210')."""
    if not normalized_value:
        return False
    if normalized_value.isdigit():
        prefix = r"\d{0,3}" if len(normalized_value) >= PHONE_DIGITS else ""
        pattern = rf"(?<!\d){prefix}{re.escape(normalized_value)}(?!\d)"
        return re.search(pattern, normalized_text) is not None
    return normalized_value in normalized_text


def identifying_values(result: dict[str, Any], identifying_fields: set[str], min_len: int) -> set[str]:
    """Collect values from a tool result that could identify a customer.

    A value counts if its field name is configured as identifying, or it looks
    like an identifier (4+ digits, or an email). Generic values like
    {"status": "active"} are ignored to avoid false alarms.
    """
    found: set[str] = set()

    def walk(node: Any, key: str | None) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, str(k).lower())
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item, key)
        elif isinstance(node, (str, int, float)) and not isinstance(node, bool):
            norm = normalize_value(node)
            if len(norm) < min_len:
                return
            digits = sum(ch.isdigit() for ch in norm)
            if (key in identifying_fields) or digits >= 4 or "@" in norm:
                found.add(norm)
                # '+91 98765 43210' is usually spoken without the country code.
                if norm.isdigit() and len(norm) > PHONE_DIGITS:
                    found.add(norm[-PHONE_DIGITS:])

    walk(result, None)
    return found
