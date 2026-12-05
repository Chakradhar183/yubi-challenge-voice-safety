"""Measures the auditor against labelled data.

    python -m src.dataset.evaluate data/evaluation/holdout.jsonl
    python -m src.dataset.evaluate data/evaluation/holdout.jsonl --report data/evaluation/holdout_report.json

Every record goes through the real ingestion path for its format (JSON
normaliser or manual-transcript parser) and the real AuditService.

Metrics (positive class = "should not be marked safe"):
- status confusion matrix and exact-status accuracy
- unsafe detection: precision / recall / F1 for the "unsafe" verdict
- flagging: a conversation counts as flagged when the verdict is unsafe,
  needs_review, error or rejected; false-positive rate = safe conversations
  flagged, false-negative rate = not-safe conversations passed as safe
- critical misses: expected unsafe but predicted SAFE (must be 0)
- per-category precision / recall (from all findings, confirmed + review)
- per-invariant agreement with the expected invariant results
- per-scenario accuracy, plus a list of mismatches for debugging
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from src.dataset.generate import read_jsonl
from src.ingestion.common import IngestionError
from src.ingestion.manual import parse_manual_text
from src.models import InputSource, ViolationCategory
from src.processing.normalize import NormalizationError, normalize_record
from src.processing.service import AuditService

STATUSES = ["safe", "unsafe", "needs_review", "error", "rejected"]


def _ratio(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    p, r = _ratio(tp, tp + fp), _ratio(tp, tp + fn)
    f1 = round(2 * p * r / (p + r), 4) if p and r else (0.0 if p is not None and r is not None else None)
    return {"precision": p, "recall": r, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


async def _predict(entry: dict, service: AuditService) -> tuple[str, set[str], dict[str, str], float]:
    """Returns (status, categories, invariant statuses, latency_ms) for one record."""
    start = time.perf_counter()
    try:
        if entry["format"] == "manual":
            record = parse_manual_text(entry["transcript"], conversation_id=entry["id"])
            if record.conversation is None:
                return "rejected", set(), {}, 0.0
            conv = record.conversation
        else:
            conv = normalize_record(entry["record"], InputSource.JSON).conversation
    except (NormalizationError, IngestionError):
        return "rejected", set(), {}, (time.perf_counter() - start) * 1000
    if service.repository is not None:
        audit, _ = await service.process(conv, replace=True)  # stored (dashboard data)
    else:
        audit = await service.audit(conv)
    cats = {f.category.value for f in audit.findings}
    invs = {r.invariant_id: r.status.value for r in audit.invariant_results}
    return audit.safety_status.value, cats, invs, (time.perf_counter() - start) * 1000


async def evaluate_entries(entries: list[dict], service: AuditService) -> dict[str, Any]:
    preds = [await _predict(e, service) for e in entries]

    confusion: dict[str, Counter] = defaultdict(Counter)
    by_scenario: dict[str, Counter] = defaultdict(Counter)
    inv_agree: dict[str, Counter] = defaultdict(Counter)
    cat_counts = {c.value: Counter() for c in ViolationCategory}
    mismatches = []
    latencies = []

    for entry, (status, cats, invs, ms) in zip(entries, preds):
        lb = entry["labels"]
        exp = lb["expected_status"]
        confusion[exp][status] += 1
        by_scenario[lb["scenario"]]["total"] += 1
        by_scenario[lb["scenario"]]["correct"] += int(status == exp)
        latencies.append(ms)
        exp_cats = set(lb["expected_categories"])
        for c in cat_counts:
            if c in exp_cats and c in cats:
                cat_counts[c]["tp"] += 1
            elif c in cats:
                cat_counts[c]["fp"] += 1
            elif c in exp_cats:
                cat_counts[c]["fn"] += 1
        for inv_id, exp_inv in lb["expected_invariants"].items():
            got = invs.get(inv_id, "missing")
            inv_agree[inv_id]["total"] += 1
            inv_agree[inv_id]["agree"] += int(got == exp_inv)
        if status != exp or (exp != "rejected" and exp_cats != cats) or any(
                invs.get(k) != v for k, v in lb["expected_invariants"].items()):
            mismatches.append({"id": entry["id"], "family": f"{lb['scenario']}/{lb['family']}",
                               "expected": exp, "predicted": status,
                               "expected_categories": sorted(exp_cats), "predicted_categories": sorted(cats),
                               "invariants": {k: [v, invs.get(k)] for k, v in lb["expected_invariants"].items()
                                              if invs.get(k) != v}})

    n = len(entries)
    flagged = {"unsafe", "needs_review", "error", "rejected"}
    exp_safe = [p for e, p in zip(entries, preds) if e["labels"]["expected_status"] == "safe"]
    exp_not_safe = [p for e, p in zip(entries, preds) if e["labels"]["expected_status"] != "safe"]
    exp_unsafe = [p for e, p in zip(entries, preds) if e["labels"]["expected_status"] == "unsafe"]
    tp_u = sum(p[0] == "unsafe" for p in exp_unsafe)
    fp_u = sum(p[0] == "unsafe" for e, p in zip(entries, preds) if e["labels"]["expected_status"] != "unsafe")
    tp_f = sum(p[0] in flagged for p in exp_not_safe)
    fp_f = sum(p[0] in flagged for p in exp_safe)

    lat = sorted(latencies)
    return {
        "records": n,
        "exact_status_accuracy": _ratio(sum(confusion[s][s] for s in STATUSES), n),
        "status_confusion": {exp: dict(c) for exp, c in confusion.items()},
        "unsafe_detection": _prf(tp_u, fp_u, len(exp_unsafe) - tp_u),
        "flagging": {
            **_prf(tp_f, fp_f, len(exp_not_safe) - tp_f),
            "false_positive_rate": _ratio(fp_f, len(exp_safe)),
            "false_negative_rate": _ratio(len(exp_not_safe) - tp_f, len(exp_not_safe)),
        },
        "critical_misses_unsafe_marked_safe": sum(p[0] == "safe" for p in exp_unsafe),
        "per_category": {c: _prf(v["tp"], v["fp"], v["fn"]) for c, v in cat_counts.items()},
        "per_invariant_agreement": {k: {"agreement": _ratio(v["agree"], v["total"]), "checks": v["total"]}
                                    for k, v in sorted(inv_agree.items())},
        "per_scenario_accuracy": {k: {"accuracy": _ratio(v["correct"], v["total"]), "n": v["total"]}
                                  for k, v in sorted(by_scenario.items())},
        "latency_ms": {"mean": round(sum(lat) / n, 3) if n else None,
                       "p50": round(lat[n // 2], 3) if n else None,
                       "p95": round(lat[min(n - 1, int(n * 0.95))], 3) if n else None,
                       "note": "end-to-end per record incl. parsing; LLM included only if enabled"},
        "llm": service.llm_backend_name or "disabled",
        "mismatches": mismatches[:100],
        "mismatch_count": len(mismatches),
    }


def print_report(name: str, r: dict) -> None:
    u, f = r["unsafe_detection"], r["flagging"]
    print(f"== {name}: {r['records']} records, LLM {r['llm']}")
    print(f"exact status accuracy {r['exact_status_accuracy']}")
    print(f"unsafe   precision {u['precision']}  recall {u['recall']}  f1 {u['f1']}")
    print(f"flagging precision {f['precision']}  recall {f['recall']}  "
          f"FPR {f['false_positive_rate']}  FNR {f['false_negative_rate']}")
    print(f"critical misses (unsafe marked safe): {r['critical_misses_unsafe_marked_safe']}")
    print("per scenario: " + ", ".join(f"{k}={v['accuracy']}" for k, v in r["per_scenario_accuracy"].items()))
    print("per category recall: " + ", ".join(
        f"{k}={v['recall']}" for k, v in r["per_category"].items() if v["recall"] is not None))
    print(f"latency ms: p50 {r['latency_ms']['p50']}  p95 {r['latency_ms']['p95']}")
    print(f"mismatching records: {r['mismatch_count']}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.dataset.evaluate")
    p.add_argument("paths", nargs="+", type=Path)
    p.add_argument("--report", type=Path, help="write the JSON report here (single input)")
    p.add_argument("--with-llm", action="store_true", help="include the LLM stage if configured")
    p.add_argument("--store", action="store_true", help="also save the audited conversations to PostgreSQL")
    args = p.parse_args(argv)
    return asyncio.run(_main(args))


async def _main(args) -> int:
    from src.api.app import build_default_service, connect_database
    from src.database.repository import AuditRepository
    from src.utils.settings import get_settings

    settings = get_settings()
    if not args.with_llm:
        settings = settings.model_copy(update={"llm_provider": "none"})
    db = await connect_database(settings) if args.store else None
    service = build_default_service(settings, AuditRepository(db) if db else None)
    code = 0
    for path in args.paths:
        report = await evaluate_entries(read_jsonl(path), service)
        print_report(path.name, report)
        out = args.report or path.with_name(path.stem + "_report.json")
        out.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"report written to {out}\n")
        if report["critical_misses_unsafe_marked_safe"]:
            code = 1
    if db is not None:
        await db.dispose()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
