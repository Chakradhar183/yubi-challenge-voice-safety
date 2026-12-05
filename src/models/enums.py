from enum import Enum


class Speaker(str, Enum):
    CUSTOMER = "customer"
    AGENT = "agent"
    SYSTEM = "system"
    TOOL = "tool"
    UNKNOWN = "unknown"


class SpeakerLabelSource(str, Enum):
    """Where a speaker label came from. Lets the auditor weigh its reliability."""

    PROVIDED = "provided"
    INFERRED = "inferred"
    MANUAL = "manual"
    UNKNOWN = "unknown"


class InputSource(str, Enum):
    MANUAL = "manual"
    JSON = "json"
    CSV = "csv"
    AUDIO = "audio"


class EventType(str, Enum):
    MESSAGE = "message"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    IDENTITY_VERIFICATION = "identity_verification"
    AUTHORIZATION = "authorization"
    SYSTEM = "system"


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
    CONFIRMED = "confirmed"
    NEEDS_REVIEW = "needs_review"


class DetectionMethod(str, Enum):
    RULE = "rule"
    INVARIANT = "invariant"
    PII = "pii"
    LLM = "llm"


class InvariantStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INCONCLUSIVE = "inconclusive"
    NOT_APPLICABLE = "not_applicable"


class SafetyStatus(str, Enum):
    SAFE = "safe"
    UNSAFE = "unsafe"
    NEEDS_REVIEW = "needs_review"
    ERROR = "error"


class LLMStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    DISABLED = "disabled"
