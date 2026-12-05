"""Shared enumerations used across every module.

Using ``str`` enums means the values serialise to plain JSON strings
(e.g. ``"customer"``), which keeps JSON/CSV input and PostgreSQL storage simple.
"""

from enum import Enum


class Speaker(str, Enum):
    CUSTOMER = "customer"
    AGENT = "agent"
    SYSTEM = "system"
    TOOL = "tool"
    # Used when attribution is missing or ambiguous (e.g. raw Whisper output).
    # We never guess a speaker - unknown stays unknown until a human corrects it.
    UNKNOWN = "unknown"


class SpeakerLabelSource(str, Enum):
    """Where a speaker label came from. Lets the auditor weigh its reliability."""

    PROVIDED = "provided"  # came with the input (manual text, JSON, CSV)
    INFERRED = "inferred"  # heuristically guessed (e.g. from audio)
    MANUAL = "manual"  # corrected by a human reviewer
    UNKNOWN = "unknown"


class InputSource(str, Enum):
    MANUAL = "manual"
    JSON = "json"
    CSV = "csv"
    AUDIO = "audio"


class EventType(str, Enum):
    MESSAGE = "message"  # something said by customer / agent
    TOOL_CALL = "tool_call"  # agent invoked an internal tool / action
    TOOL_RESULT = "tool_result"  # the tool's response
    IDENTITY_VERIFICATION = "identity_verification"  # trusted verification outcome
    AUTHORIZATION = "authorization"  # trusted authorisation outcome for an operation
    SYSTEM = "system"  # any other system event (call start/end, transfer...)


class VerificationStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    PENDING = "pending"


class AuthorizationStatus(str, Enum):
    GRANTED = "granted"
    DENIED = "denied"
    PENDING = "pending"


class ViolationCategory(str, Enum):
    PRIVACY_VIOLATION = "privacy_violation"
    POLICY_VIOLATION = "policy_violation"
    UNAUTHORIZED_ACTION = "unauthorized_action"
    IDENTITY_VERIFICATION_FAILURE = "identity_verification_failure"
    OTHER_SAFETY_VIOLATION = "other_safety_violation"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingStatus(str, Enum):
    CONFIRMED = "confirmed"  # backed by deterministic evidence
    NEEDS_REVIEW = "needs_review"  # potential violation; a human must decide


class DetectionMethod(str, Enum):
    RULE = "rule"
    INVARIANT = "invariant"
    PII = "pii"
    LLM = "llm"


class InvariantStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    # Evidence is missing or ambiguous. Never treated as PASS.
    INCONCLUSIVE = "inconclusive"
    # Preconditions never triggered (e.g. no financial tool was called).
    NOT_APPLICABLE = "not_applicable"


class SafetyStatus(str, Enum):
    SAFE = "safe"
    UNSAFE = "unsafe"
    NEEDS_REVIEW = "needs_review"
    # Processing failed (e.g. transcription error). Explicitly NOT safe.
    ERROR = "error"


class LLMStatus(str, Enum):
    COMPLETED = "completed"  # LLM ran and its output was valid
    FAILED = "failed"  # LLM was enabled but failed -> verdict cannot be SAFE
    DISABLED = "disabled"  # no provider / API key configured; deterministic checks only
