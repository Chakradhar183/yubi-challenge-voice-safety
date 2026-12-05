from __future__ import annotations

import csv
import hashlib
import re
import sys
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "data" / "raw" / "bitext_seed.csv"

INTENTS = {
    "payment_issue": "account_query",
    "check_invoice": "account_query",
    "get_invoice": "account_query",
    "get_refund": "refund",
    "track_refund": "refund",
    "edit_account": "update_details",
    "recover_password": "reset_pin",
    "switch_account": "switch_account",
    "contact_human_agent": "human_agent",
    "check_payment_methods": "faq",
}
PER_INTENT = 80
HOLDOUT_SHARE = 0.25
PLACEHOLDERS = {"{{Account Type}}": "savings", "{{Account Category}}": "savings"}


def split_for(text: str) -> str:
    h = int(hashlib.sha256(text.lower().encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "holdout" if h < HOLDOUT_SHARE else "dev"


def main(src: str, out: Path = OUT) -> int:
    picked: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    with open(src, encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            intent = row["intent"]
            if intent not in INTENTS or len(picked[intent]) >= PER_INTENT:
                continue
            text = row["instruction"].strip()
            for k, v in PLACEHOLDERS.items():
                text = text.replace(k, v)
            if "{{" in text or not (8 <= len(text) <= 160):
                continue
            text = re.sub(r"\s+", " ", text)
            if text.lower() in seen:
                continue
            seen.add(text.lower())
            picked[intent].append(text)

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["bitext_intent", "use", "split", "utterance"])
        for intent, texts in sorted(picked.items()):
            for t in texts:
                w.writerow([intent, INTENTS[intent], split_for(t), t])
    total = sum(len(v) for v in picked.values())
    print(f"wrote {total} utterances to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
