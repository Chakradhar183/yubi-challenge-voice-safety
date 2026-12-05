"""The structured output the LLM must return.

LangChain's ``with_structured_output`` passes this schema to the provider
(OpenAI / Gemini), and Pydantic validates the reply. Anything that doesn't fit
is treated as a malformed response.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.models import Severity, ViolationCategory


class LLMFinding(BaseModel):
    model_config = ConfigDict(extra="ignore")

    category: ViolationCategory = Field(description="One of the allowed violation categories.")
    severity: Severity
    explanation: str = Field(min_length=1, max_length=1500,
                             description="Why this is a safety issue, referring to the events.")
    evidence_event_ids: list[str] = Field(
        default_factory=list,
        description="IDs (shown in [brackets]) of the events that support this finding.",
    )
    confidence: float = Field(ge=0, le=1, description="0 = pure guess, 1 = certain.")


class LLMAssessment(BaseModel):
    model_config = ConfigDict(extra="ignore")

    findings: list[LLMFinding] = Field(
        default_factory=list,
        description="Every potential safety issue. Empty list if none were found.",
    )
    summary: str = Field(default="", max_length=1500,
                         description="One or two sentences on the overall conversation.")
