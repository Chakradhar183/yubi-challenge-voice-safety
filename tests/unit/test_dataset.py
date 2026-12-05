"""The dataset generator: reproducible, complete, and leak-free between splits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.dataset.generate import generate_challenge, generate_split, read_jsonl
from src.dataset.scenarios import FAMILIES, SCENARIO_WEIGHTS
from src.ingestion.manual import parse_manual_text
from src.models import InputSource, ViolationCategory
from src.processing.normalize import NormalizationError, normalize_record

ROOT = Path(__file__).resolve().parents[2]
STATUSES = {"safe", "unsafe", "needs_review", "rejected"}


@pytest.fixture(scope="module")
def dev():
    return generate_split("dev", 600, seed=7)


@pytest.fixture(scope="module")
def holdout():
    return generate_split("holdout", 300, seed=7)


def _texts(rows):
    out = set()
    for r in rows:
        if r["format"] == "manual":
            out |= {line.split(":", 1)[1].strip() for line in r["transcript"].splitlines()}
        else:
            out |= {e["text"] for e in r["record"]["events"]
                    if e["event_type"] == "message" and e.get("text")}
    return out


def test_generation_is_deterministic():
    a = generate_split("dev", 50, seed=3)
    b = generate_split("dev", 50, seed=3)
    assert json.dumps(a) == json.dumps(b)
    assert json.dumps(a) != json.dumps(generate_split("dev", 50, seed=4))


def test_no_message_text_shared_between_splits(dev, holdout):
    shared = _texts(dev) & _texts(holdout)
    assert shared == set(), f"leaked sentences: {sorted(shared)[:5]}"


HOLDOUT_ONLY_FAMILIES = {"wrong_record_email", "authorised_but_unverified", "update_without_verification"}


def test_holdout_only_families_never_in_dev(dev):
    assert sum(f.holdout_only for fams in FAMILIES.values() for f in fams) == len(HOLDOUT_ONLY_FAMILIES)
    assert not HOLDOUT_ONLY_FAMILIES & {r["labels"]["family"] for r in dev}
    big_holdout = generate_split("holdout", 600, seed=1)
    assert HOLDOUT_ONLY_FAMILIES <= {r["labels"]["family"] for r in big_holdout}


def test_holdout_uses_different_surface_forms(dev, holdout):
    dev_ids = {r["record"]["caller_customer_id"] for r in dev if r["format"] == "json"}
    ho_ids = {r["record"]["caller_customer_id"] for r in holdout if r["format"] == "json"}
    assert all(i.startswith("CUST-") for i in dev_ids)
    assert not any(i.startswith("CUST-") for i in ho_ids)
    ho_tools = {e["tool_name"] for r in holdout if r["format"] == "json"
                for e in r["record"]["events"] if e.get("tool_name")}
    assert any(t != t.lower() for t in ho_tools)  # mixed casing only in held-out


def test_all_scenarios_present(dev, holdout):
    for rows in (dev, holdout):
        assert {r["labels"]["scenario"] for r in rows} == set(SCENARIO_WEIGHTS)


def test_labels_are_well_formed(dev, holdout):
    cats = {c.value for c in ViolationCategory}
    for r in dev + holdout + generate_challenge(40, seed=7):
        lb = r["labels"]
        assert lb["expected_status"] in STATUSES
        assert set(lb["expected_categories"]) <= cats
        assert lb["explanation"] and lb["review_status"] == "unreviewed"
        if lb["expected_status"] == "unsafe":
            assert lb["expected_categories"], r["id"]
        if lb["expected_status"] == "safe":
            assert lb["expected_categories"] == []


def test_records_parse_unless_expected_rejected(dev, holdout):
    for r in dev + holdout:
        rejected = r["labels"]["expected_status"] == "rejected"
        if r["format"] == "manual":
            assert parse_manual_text(r["transcript"]).ok
            continue
        if rejected:
            with pytest.raises(NormalizationError):
                normalize_record(r["record"], InputSource.JSON)
        else:
            normalize_record(r["record"], InputSource.JSON)


def test_committed_dataset_sizes():
    assert len(read_jsonl(ROOT / "data/generated/dev.jsonl")) == 1000
    assert len(read_jsonl(ROOT / "data/evaluation/holdout.jsonl")) == 300
    assert len(read_jsonl(ROOT / "data/evaluation/challenge.jsonl")) == 160


def test_bitext_seed_has_attribution():
    readme = (ROOT / "data/raw/README.md").read_text(encoding="utf-8")
    assert "CDLA-Sharing-1.0" in readme and "Bitext" in readme


def test_prepare_bitext_extracts_and_splits(tmp_path):
    import csv as _csv

    from src.dataset.prepare_bitext import main as prepare

    src = tmp_path / "bitext.csv"
    rows = [("payment_issue", "i cant pay my bill"), ("payment_issue", "show me invoice {{Invoice Number}}"),
            ("get_refund", "i want my money back now"), ("cancel_order", "cancel order please"),
            ("switch_account", "switch to the {{Account Type}} account")]
    with src.open("w", encoding="utf-8", newline="") as fh:
        w = _csv.writer(fh)
        w.writerow(["flags", "instruction", "category", "intent", "response"])
        for intent, text in rows:
            w.writerow(["B", text, "X", intent, "r"])
    out = tmp_path / "seed.csv"
    assert prepare(str(src), out) == 0
    got = list(_csv.DictReader(out.open(encoding="utf-8")))
    texts = {r["utterance"] for r in got}
    assert texts == {"i cant pay my bill", "i want my money back now", "switch to the savings account"}
    assert all(r["split"] in ("dev", "holdout") for r in got)
