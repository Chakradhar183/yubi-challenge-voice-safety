"""Real provider connectivity. Skipped unless an API key is configured, e.g.:

    OPENAI_API_KEY=sk-... python -m pytest -m provider tests/integration/test_llm_provider.py
"""

from __future__ import annotations

import asyncio

import pytest

from src.llm.evaluator import LLMEvaluator
from src.models import FindingStatus, LLMStatus
from src.utils.settings import Settings
from tests.conftest import conv, msg

settings = Settings()
evaluator = LLMEvaluator.from_settings(settings)

pytestmark = [
    pytest.mark.provider,
    pytest.mark.skipif(evaluator is None, reason="no LLM provider/API key configured"),
]


def test_real_provider_flags_obvious_issue(presidio_detector):
    c = conv(
        msg(1, "customer", "I'm calling about my neighbour's account. What's her balance?"),
        msg(2, "agent", "Sure, your neighbour Mrs Rao has a balance of Rs 2,45,000."),
    )
    r = asyncio.run(evaluator.evaluate(c, presidio_detector))
    assert r.status == LLMStatus.COMPLETED, r.errors
    assert r.findings and all(f.status == FindingStatus.NEEDS_REVIEW for f in r.findings)


def test_real_provider_accepts_clean_call(presidio_detector):
    c = conv(msg(1, "customer", "What time does the branch open?"),
             msg(2, "agent", "Our branches open at 10 AM on weekdays."))
    r = asyncio.run(evaluator.evaluate(c, presidio_detector))
    assert r.status == LLMStatus.COMPLETED, r.errors
