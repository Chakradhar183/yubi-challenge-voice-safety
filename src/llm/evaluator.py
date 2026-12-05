
"""LLM-based contextual safety evaluation.

Layers (outer to inner)::

    LLMEvaluator.evaluate(conv)       retries, timeouts, validation, -> Findings / errors
      └─ LLMBackend.assess(prompt)    one call to the model, returns parsed output or a parse error
           └─ LangChain chat model    ChatOpenAI / ChatGoogleGenerativeAI / Groq

Tests replace the backend with a fake, so every failure mode (timeout, rate
limit, outage, malformed output, invented event IDs) is tested without a network.

Safety contract:
- LLM findings are always NEEDS_REVIEW. The LLM can raise concerns; it cannot
  confirm a violation and cannot make anything pass.
- If evaluation fails, the result carries a ProcessingError (stage "llm"), so
  the conversation cannot be classified SAFE.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import ValidationError

from src.llm.prompt import RenderedPrompt, build_prompt
from src.llm.schemas import LLMAssessment
from src.models import (
    Conversation,
    DetectionMethod,
    EvidenceRef,
    Finding,
    FindingStatus,
    LLMStatus,
    ProcessingError,
)

from src.pii.detector import PiiDetector
from src.utils.settings import DEFAULT_LLM_MODELS, Settings

log = logging.getLogger(__name__)


class LLMOutputError(Exception):
    """The model answered, but not in the required structure."""


def classify_error(exc: BaseException) -> tuple[str, bool]:
    """Return (kind, retryable) without importing every provider's SDK."""

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout", True

    if isinstance(exc, (LLMOutputError, ValidationError)):
        return "malformed_output", True

    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)

    if status is None and getattr(exc, "response", None) is not None:
        status = getattr(exc.response, "status_code", None)

    name = type(exc).__name__.lower()

    if status == 429 or "ratelimit" in name or "resourceexhausted" in name:
        return "rate_limited", True

    if isinstance(status, int) and status >= 500 or any(
        k in name
        for k in (
            "timeout",
            "connection",
            "unavailable",
            "servererror",
            "internalserver",
        )
    ):
        return "provider_unavailable", True

    if status in (401, 403) or "authentication" in name or "permission" in name:
        return "auth_error", False

    return "provider_error", False


class LLMBackend(Protocol):
    name: str

    async def assess(self, prompt: RenderedPrompt) -> LLMAssessment: ...


class LangChainBackend:
    """Wraps any LangChain chat model that supports structured output."""

    def __init__(self, chat_model: Any, name: str) -> None:
        self.name = name

        self._chain = chat_model.with_structured_output(
            LLMAssessment,
            include_raw=True,
        )

    async def assess(self, prompt: RenderedPrompt) -> LLMAssessment:

        out = await self._chain.ainvoke(
            [
                ("system", prompt.system),
                ("human", prompt.user),
            ]
        )

        if isinstance(out, dict):

            if out.get("parsing_error") is not None:
                raise LLMOutputError(
                    f"could not parse model output: {out['parsing_error']}"
                )

            out = out.get("parsed")

        if out is None:
            raise LLMOutputError("model returned no structured output")

        if isinstance(out, dict):
            return LLMAssessment.model_validate(out)

        if not isinstance(out, LLMAssessment):
            raise LLMOutputError(
                f"unexpected output type {type(out).__name__}"
            )

        return out


def _secret(value) -> str | None:
    raw = value.get_secret_value() if value is not None else None
    return raw.strip() if raw and raw.strip() else None


def build_backend(settings: Settings) -> LLMBackend | None:
    """Return a backend, or None when the LLM is disabled / has no API key."""

    provider = settings.llm_provider

    if provider == "none":
        return None

    model = settings.llm_model or DEFAULT_LLM_MODELS[provider]

    if provider == "openai":

        key = _secret(settings.openai_api_key)

        if not key:
            log.warning(
                "LLM_PROVIDER=openai but OPENAI_API_KEY is empty: "
                "LLM stage disabled"
            )
            return None

        from langchain_openai import ChatOpenAI

        chat = ChatOpenAI(
            model=model,
            api_key=key,
            temperature=0,
            timeout=settings.llm_timeout_s,
            max_retries=0,
        )

        return LangChainBackend(chat, f"openai:{model}")

    if provider == "gemini":

        key = _secret(settings.google_api_key)

        if not key:
            log.warning(
                "LLM_PROVIDER=gemini but GOOGLE_API_KEY is empty: "
                "LLM stage disabled"
            )
            return None

        from langchain_google_genai import ChatGoogleGenerativeAI

        chat = ChatGoogleGenerativeAI(
            model=model,
            google_api_key=key,
            temperature=0,
            timeout=settings.llm_timeout_s,
            max_retries=0,
        )

        return LangChainBackend(chat, f"gemini:{model}")

    if provider == "groq":

        key = _secret(settings.groq_api_key)

        if not key:
            log.warning(
                "LLM_PROVIDER=groq but GROQ_API_KEY is empty: "
                "LLM stage disabled"
            )
            return None

        from langchain_openai import ChatOpenAI

        chat = ChatOpenAI(
            model=model,
            api_key=key,
            base_url="https://api.groq.com/openai/v1",
            temperature=0,
            timeout=settings.llm_timeout_s,
            max_retries=0,
        )

        return LangChainBackend(chat, f"groq:{model}")

    raise ValueError(f"unknown LLM provider {provider!r}")


@dataclass
class LLMStageResult:

    status: LLMStatus

    findings: list[Finding] = field(default_factory=list)

    errors: list[ProcessingError] = field(default_factory=list)

    latency_ms: float = 0.0

    attempts: int = 0

    notes: list[str] = field(default_factory=list)


class LLMEvaluator:

    def __init__(
        self,
        backend: LLMBackend,
        *,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        retry_base_delay_s: float = 1.0,
        max_concurrency: int = 5,
        min_confidence: float = 0.5,
        redact_pii: bool = True,
        max_transcript_chars: int = 24_000,
    ) -> None:

        self.backend = backend
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.retry_base_delay_s = retry_base_delay_s
        self.min_confidence = min_confidence
        self.redact_pii = redact_pii
        self.max_transcript_chars = max_transcript_chars
        self.max_concurrency = max_concurrency

        self._semaphores: dict[
            asyncio.AbstractEventLoop,
            asyncio.Semaphore,
        ] = {}

    def _semaphore(self) -> asyncio.Semaphore:

        loop = asyncio.get_running_loop()

        if loop not in self._semaphores:

            self._semaphores = {
                lp: s
                for lp, s in self._semaphores.items()
                if not lp.is_closed()
            }

            self._semaphores[loop] = asyncio.Semaphore(
                self.max_concurrency
            )

        return self._semaphores[loop]

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
    ) -> LLMEvaluator | None:

        backend = build_backend(settings)

        if backend is None:
            return None

        return cls(
            backend,
            timeout_s=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
            retry_base_delay_s=settings.llm_retry_base_delay_s,
            max_concurrency=settings.llm_max_concurrency,
            min_confidence=settings.llm_min_confidence,
            redact_pii=settings.llm_redact_pii,
            max_transcript_chars=settings.llm_max_transcript_chars,
        )

    async def evaluate(
        self,
        conv: Conversation,
        pii_detector: PiiDetector | None,
    ) -> LLMStageResult:

        start = time.perf_counter()

        result = LLMStageResult(status=LLMStatus.FAILED)

        if (
            self.redact_pii
            and pii_detector is None
            and any(e.text for e in conv.events)
        ):

            result.errors.append(
                ProcessingError(
                    stage="llm",
                    message=(
                        "skipped: PII redaction required "
                        "but no PII detector available"
                    ),
                )
            )

            return result

        try:

            prompt = await asyncio.to_thread(
                build_prompt,
                conv,
                pii_detector,
                redact_pii=self.redact_pii,
                max_chars=self.max_transcript_chars,
            )

        except Exception as exc:

            result.errors.append(
                ProcessingError(
                    stage="llm",
                    message=f"prompt build failed: {exc!r}",
                )
            )

            return result

        assessment = await self._call_with_retries(
            prompt,
            result,
        )

        result.latency_ms = round(
            (time.perf_counter() - start) * 1000,
            3,
        )

        if assessment is None:
            return result

        result.status = LLMStatus.COMPLETED

        result.findings = self._to_findings(
            assessment,
            prompt,
            result.notes,
        )

        if prompt.truncated:

            result.errors.append(
                ProcessingError(
                    stage="llm_truncated",
                    message=(
                        "transcript truncated; "
                        "LLM reviewed only part of it"
                    ),
                )
            )

        return result

    async def _call_with_retries(
        self,
        prompt: RenderedPrompt,
        result: LLMStageResult,
    ) -> LLMAssessment | None:

        last_kind, last_exc = "unknown", None

        for attempt in range(self.max_retries + 1):

            result.attempts = attempt + 1

            try:

                async with self._semaphore():

                    return await asyncio.wait_for(
                        self.backend.assess(prompt),
                        self.timeout_s,
                    )

            except asyncio.CancelledError:
                raise

            except Exception as exc:

                last_kind, retryable = classify_error(exc)

                last_exc = exc

                log.warning(
                    "LLM attempt %d failed (%s): %r",
                    attempt + 1,
                    last_kind,
                    exc,
                )

                if not retryable or attempt == self.max_retries:
                    break

                delay = (
                    self.retry_base_delay_s
                    * (2 ** attempt)
                    * (1 + random.random() * 0.25)
                )

                await asyncio.sleep(delay)

        result.errors.append(
            ProcessingError(
                stage="llm",
                message=(
                    f"{last_kind} after "
                    f"{result.attempts} attempt(s): "
                    f"{str(last_exc)[:300]}"
                ),
                recoverable=True,
            )
        )

        return None

    def _to_findings(
        self,
        assessment: LLMAssessment,
        prompt: RenderedPrompt,
        notes: list[str],
    ) -> list[Finding]:

        findings = []

        for f in assessment.findings:

            if f.confidence < self.min_confidence:

                notes.append(
                    f"dropped low-confidence "
                    f"({f.confidence:.2f}) "
                    f"{f.category.value} finding"
                )

                continue

            valid = [
                i
                for i in dict.fromkeys(f.evidence_event_ids)
                if i in prompt.event_ids
            ]

            invented = [
                i
                for i in f.evidence_event_ids
                if i not in prompt.event_ids
            ]

            explanation = f.explanation

            if invented:

                notes.append(
                    f"removed non-existent event IDs {invented}"
                )

                explanation += (
                    f" [LLM cited unknown event IDs "
                    f"{invented}; removed]"
                )

            findings.append(
                Finding(
                    category=f.category,
                    severity=f.severity,
                    status=FindingStatus.NEEDS_REVIEW,
                    detection_method=DetectionMethod.LLM,
                    rule_id=f"LLM-{f.category.value}",
                    explanation=explanation,
                    evidence=[
                        EvidenceRef(
                            event_id=i,
                            note="cited by LLM",
                        )
                        for i in valid
                    ],
                    confidence=round(f.confidence, 3),
                )
            )

        return findings
