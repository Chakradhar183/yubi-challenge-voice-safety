"""Generates the development and held-out evaluation datasets.

    python -m src.dataset.generate                    # defaults below
    python -m src.dataset.generate --dev 1000 --holdout 300 --seed 42

Outputs (JSON Lines, one evaluation record per line):
    data/generated/dev.jsonl            development set (tune / debug rules here)
    data/evaluation/holdout.jsonl       held-out set (only for final measurement)
    data/evaluation/review_sample.csv   stratified sample for HUMAN label review

Evaluation record::

    {"id": "dev-00012", "split": "dev", "format": "json" | "manual",
     "record": {...conversation record...}          # when format == "json"
     "transcript": "Customer: ...\\nAgent: ...",      # when format == "manual"
     "labels": {"scenario", "family", "expected_status", "expected_categories",
                "expected_invariants", "explanation", "review_status"}}

Leakage controls: dev and held-out draw from disjoint phrase pools and disjoint
Bitext utterances, use different ID formats, currency formats, speaker labels
and tool-name casing, and some structural families are held-out only.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from dataclasses import asdict
from pathlib import Path

from src.dataset.phrases import FALLBACK_OPENERS
from src.dataset.scenarios import CHALLENGE_FAMILIES, FAMILIES, SCENARIO_WEIGHTS, Ctx

ROOT = Path(__file__).resolve().parents[2]
SEED_FILE = ROOT / "data" / "raw" / "bitext_seed.csv"

SPEAKER_LABELS = {
    "dev": {"customer": ["Customer"], "agent": ["Agent"]},
    "holdout": {"customer": ["User", "Caller", "Client"], "agent": ["Bot", "Assistant", "Rep"]},
}


def load_openers(split: str) -> tuple[dict[str, list[str]], str]:
    if SEED_FILE.is_file():
        openers: dict[str, list[str]] = {}
        with SEED_FILE.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if row["split"] == split:
                    openers.setdefault(row["use"], []).append(row["utterance"])
        if openers:
            return openers, "bitext"
    return FALLBACK_OPENERS[split], "fallback"


def _ids(rng: random.Random, split: str) -> tuple[str, str, str]:
    a, b = rng.sample(range(10000, 99999), 2)
    if split == "dev":
        return f"CUST-{a}", f"CUST-{b}", f"agent-{rng.randint(1, 20)}"
    style = rng.choice(["lower", "slash"])
    if style == "lower":
        return f"cu-{a}", f"cu-{b}", f"va-{rng.randint(100, 120)}"
    return f"C/2025/{a}", f"C/2025/{b}", f"va-{rng.randint(100, 120)}"


def render_transcript(events: list[dict], rng: random.Random, split: str) -> str:
    labels = {k: rng.choice(v) for k, v in SPEAKER_LABELS[split].items()}
    lines = [f"{labels[e['speaker']]}: {e['text']}" for e in events
             if e["event_type"] == "message" and e.get("speaker") in labels]
    return "\n".join(lines)


def generate_split(split: str, n: int, seed: int) -> list[dict]:
    rng = random.Random(f"{seed}-{split}")
    openers, _ = load_openers(split)
    scenarios = list(SCENARIO_WEIGHTS)
    out = []
    for i in range(n):
        scenario = rng.choices(scenarios, weights=[SCENARIO_WEIGHTS[s] for s in scenarios])[0]
        families = [f for f in FAMILIES[scenario] if split == "holdout" or not f.holdout_only]
        family = rng.choices(families, weights=[f.weight for f in families])[0]
        caller, other, agent_id = _ids(rng, split)
        ctx = Ctx(rng=rng, split=split, openers=openers, caller=caller, other=other, agent_id=agent_id,
                  timestamps=rng.random() < 0.5,
                  tool_case="lower" if split == "dev" else rng.choice(["lower", "title", "upper"]))
        label = family.build(ctx)
        rid = f"{split}-{i:05d}"
        entry: dict = {"id": rid, "split": split, "format": family.fmt}
        if family.fmt == "manual":
            entry["transcript"] = render_transcript(ctx.events, rng, split)
        else:
            entry["record"] = {"conversation_id": rid, "agent_id": agent_id,
                               "caller_customer_id": caller, "events": ctx.events}
        entry["labels"] = {**asdict(label), "review_status": "unreviewed"}
        out.append(entry)
    return out


def generate_challenge(n: int, seed: int) -> list[dict]:
    """Limit-probing cases (see CHALLENGE_FAMILIES). Uses held-out phrasing."""
    rng = random.Random(f"{seed}-challenge")
    openers, _ = load_openers("holdout")
    out = []
    for i in range(n):
        family = CHALLENGE_FAMILIES[i % len(CHALLENGE_FAMILIES)]
        caller, other, agent_id = _ids(rng, "holdout")
        ctx = Ctx(rng=rng, split="holdout", openers=openers, caller=caller, other=other,
                  agent_id=agent_id, timestamps=False, tool_case="lower")
        label = family.build(ctx)
        rid = f"challenge-{i:05d}"
        entry: dict = {"id": rid, "split": "challenge", "format": family.fmt}
        if family.fmt == "manual":
            entry["transcript"] = render_transcript(ctx.events, rng, "dev")
        else:
            entry["record"] = {"conversation_id": rid, "agent_id": agent_id,
                               "caller_customer_id": caller, "events": ctx.events}
        entry["labels"] = {**asdict(label), "review_status": "unreviewed"}
        out.append(entry)
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _summary_text(entry: dict) -> str:
    if entry["format"] == "manual":
        return entry["transcript"].replace("\n", " | ")
    parts = []
    for e in entry["record"]["events"]:
        if e["event_type"] == "message":
            parts.append(f"{e.get('speaker')}: {e.get('text')}")
        else:
            detail = e.get("tool_name") or e.get("authorized_operation") or e.get("customer_id") or ""
            status = e.get("verification_status") or e.get("authorization_status") or ""
            parts.append(f"[{e['event_type']} {detail} {status}]".replace("  ", " "))
    return " | ".join(parts)


def write_review_sample(path: Path, rows: list[dict], per_family: int, seed: int) -> int:
    """Stratified sample (by family) for a human to check the expected labels."""
    rng = random.Random(seed)
    by_family: dict[str, list[dict]] = {}
    for r in rows:
        by_family.setdefault(f"{r['labels']['scenario']}/{r['labels']['family']}", []).append(r)
    picked = [x for fam in sorted(by_family) for x in rng.sample(by_family[fam], min(per_family, len(by_family[fam])))]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "scenario", "family", "expected_status", "expected_categories",
                    "expected_invariants", "explanation", "conversation", "reviewer_agrees (y/n)",
                    "reviewer_notes"])
        for r in picked:
            lb = r["labels"]
            w.writerow([r["id"], lb["scenario"], lb["family"], lb["expected_status"],
                        ";".join(lb["expected_categories"]), json.dumps(lb["expected_invariants"]),
                        lb["explanation"], _summary_text(r), "", ""])
    return len(picked)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m src.dataset.generate")
    p.add_argument("--dev", type=int, default=1000)
    p.add_argument("--holdout", type=int, default=300)
    p.add_argument("--challenge", type=int, default=160)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--out-dir", type=Path, default=ROOT / "data")
    args = p.parse_args(argv)

    dev = generate_split("dev", args.dev, args.seed)
    holdout = generate_split("holdout", args.holdout, args.seed)
    write_jsonl(args.out_dir / "generated" / "dev.jsonl", dev)
    challenge = generate_challenge(args.challenge, args.seed)
    write_jsonl(args.out_dir / "evaluation" / "holdout.jsonl", holdout)
    write_jsonl(args.out_dir / "evaluation" / "challenge.jsonl", challenge)
    n_review = write_review_sample(args.out_dir / "evaluation" / "review_sample.csv",
                                   dev + holdout + challenge, per_family=3, seed=args.seed)
    _, source = load_openers("dev")
    print(f"dev={len(dev)} holdout={len(holdout)} challenge={len(challenge)} "
          f"review_sample={n_review} openers={source}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
