"""The benchmark script runs and labels every result honestly."""

from __future__ import annotations

import json

import pytest

from src.benchmarks.run import main

pytestmark = pytest.mark.performance


def test_benchmark_smoke(tmp_path):
    out = tmp_path / "bench.json"
    assert main(["--records", "60", "--skip-db", "--skip-external", "--skip-processes", "--llm-sample", "6",
                 "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    kinds = {r["benchmark"].split()[0]: r["kind"] for r in report["results"]}
    assert kinds["B2"] == "measured" and kinds["B7"] == "simulation"
    assert kinds["B6"] == "not measured" and kinds["B3"] == "not measured"
    assert all("external_api_latency_included" in r or r["kind"] == "not measured" for r in report["results"])
    assert report["environment"]["logical_cores"] and "estimate" in report["scale_estimate"]["kind"]
    assert all(r.get("error_rate") in (0, 0.0, None) for r in report["results"])
