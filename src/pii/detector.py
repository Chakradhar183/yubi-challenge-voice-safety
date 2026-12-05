"""PII detection with Microsoft Presidio.

``PiiDetector`` is a small interface (a Protocol). The real implementation
wraps Presidio; tests can pass a fake detector so the privacy *logic* can be
tested without loading spaCy.

Presidio defaults were measured and are NOT sufficient for Indian data:
- IN_PAN / IN_AADHAAR / IN_PASSPORT recognizers are not loaded by default.
- The default phone recognizer doesn't cover the IN region.
Both are fixed explicitly in ``PresidioPiiDetector._build_engine``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from src.safety.rule_config import PiiConfig


@dataclass(frozen=True)
class PiiMatch:
    entity_type: str
    start: int
    end: int
    score: float


class PiiDetector(Protocol):
    def detect(self, text: str) -> list[PiiMatch]: ...


def resolve_overlaps(matches: list[PiiMatch], low_risk: set[str]) -> list[PiiMatch]:
    """When two detections cover the same characters keep one.

    Example: the small spaCy model tags the PAN 'ABCDE1234F' as PERSON (0.85)
    while the PAN recognizer says IN_PAN (0.45). The specific, sensitive type
    must win, so low-risk types lose first, then lower scores.
    """
    ranked = sorted(matches, key=lambda m: (m.entity_type in low_risk, -m.score, m.start))
    kept: list[PiiMatch] = []
    for m in ranked:
        if all(m.end <= k.start or m.start >= k.end for k in kept):
            kept.append(m)
    return sorted(kept, key=lambda m: m.start)


def redact(text: str, matches: list[PiiMatch]) -> str:
    """'Call 98765 43210' -> 'Call <PHONE_NUMBER>'. Used for evidence excerpts."""
    out, last = [], 0
    for m in sorted(matches, key=lambda m: m.start):
        if m.start < last:
            continue
        out.append(text[last:m.start])
        out.append(f"<{m.entity_type}>")
        last = m.end
    out.append(text[last:])
    return "".join(out)


class PresidioPiiDetector:
    def __init__(self, config: PiiConfig) -> None:
        self._config = config
        self._entities = list(config.entities)
        self._low_risk = set(config.low_risk_entities)
        self._engine = self._build_engine(config)
        # spaCy pipelines aren't guaranteed thread-safe; the audit runs PII
        # detection from worker threads, so calls are serialised.
        self._lock = threading.Lock()
        # The privacy check and LLM redaction detect the same texts; cache them.
        self._cached = lru_cache(maxsize=4096)(self._analyze)

    @staticmethod
    def _build_engine(config: PiiConfig):
        # Imported here so modules that only need the interface stay light.
        from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
        from presidio_analyzer import predefined_recognizers as pr
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        nlp_engine = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "en", "model_name": config.spacy_model}],
            }
        ).create_engine()
        registry = RecognizerRegistry(supported_languages=["en"])
        registry.load_predefined_recognizers(nlp_engine=nlp_engine, languages=["en"])
        registry.remove_recognizer("PhoneRecognizer")
        registry.add_recognizer(pr.PhoneRecognizer(supported_regions=tuple(config.phone_regions)))
        for name in ("InPanRecognizer", "InAadhaarRecognizer", "InPassportRecognizer"):
            registry.add_recognizer(getattr(pr, name)())

        supported = set(registry.get_supported_entities(languages=["en"]))
        missing = set(config.entities) - supported
        if missing:
            # Fail loudly: a configured entity that is never detected would
            # silently weaken the privacy checks.
            raise ValueError(f"PII entities not supported by Presidio setup: {sorted(missing)}")
        return AnalyzerEngine(nlp_engine=nlp_engine, registry=registry, supported_languages=["en"])

    def _analyze(self, text: str) -> tuple[PiiMatch, ...]:
        with self._lock:
            results = self._engine.analyze(
                text=text,
                language="en",
                entities=self._entities,
                score_threshold=self._config.score_threshold,
            )
        matches = [PiiMatch(r.entity_type, r.start, r.end, float(r.score)) for r in results]
        return tuple(resolve_overlaps(matches, self._low_risk))

    # Presidio's run time grows roughly with the square of the text length
    # (measured: 20 KB -> 0.9 s, 100 KB -> 15.7 s). Long texts are analysed in
    # overlapping windows, which keeps the cost linear. The overlap is longer
    # than any entity we detect, so nothing is lost at a window edge.
    CHUNK_CHARS = 2000
    OVERLAP_CHARS = 120

    def detect(self, text: str) -> list[PiiMatch]:
        if not text or not text.strip():
            return []
        if len(text) <= self.CHUNK_CHARS:
            return list(self._cached(text))
        found: list[PiiMatch] = []
        start = 0
        while start < len(text):
            end = min(len(text), start + self.CHUNK_CHARS)
            if end < len(text):  # don't cut a word in half
                space = text.rfind(" ", start + self.CHUNK_CHARS // 2, end)
                end = space if space > 0 else end
            for m in self._cached(text[start:end]):
                found.append(PiiMatch(m.entity_type, m.start + start, m.end + start, m.score))
            if end >= len(text):
                break
            start = max(end - self.OVERLAP_CHARS, start + 1)
        unique = {(m.entity_type, m.start, m.end): m for m in found}
        return resolve_overlaps(list(unique.values()), self._low_risk)


@lru_cache(maxsize=1)
def get_pii_detector() -> PresidioPiiDetector:
    """Loading spaCy takes ~2-3 s, so build the detector once per process."""
    from src.safety.rule_config import get_rule_config

    return PresidioPiiDetector(get_rule_config().pii)
