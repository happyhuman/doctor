"""Score Doctor against the gold set.

Reports the numbers that decide whether a change helped:

  precision   of the claims flagged MISMATCH, how many are genuinely wrong.
              This is the one users feel — a bad number here means the tool
              cries wolf and gets ignored.
  recall      of the genuinely wrong claims, how many were flagged.
  abstain     how much was left UNRESOLVED. Not a failure, but coverage.
  accuracy    over everything the tool settled either way.

Claims the runtime oracle could not settle are excluded, never guessed at.

Usage:
    python tools/score.py gold.json findings.csv [--label NAME]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def key(page, line, ctype, subject):
    if isinstance(subject, dict):
        subject = " ".join(f"{k}={v}" for k, v in subject.items())
    return (page, str(line), ctype, subject or "")


def load_gold(path):
    g = json.loads(Path(path).read_text())
    return {
        key(c["page"], c["line"], c["type"], c.get("subject")): c for c in g["claims"]
    }, g


def load_findings(path):
    with Path(path).open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return {key(r["page"], r["line"], r["claim_type"], r["subject"]): r for r in rows}


def score(gold, found, label="run"):
    tp = fp = fn = tn = 0
    abstained = unmatched = 0
    fp_rows, fn_rows = [], []

    for k, g in gold.items():
        if g["label"] == "UNKNOWN":
            continue
        r = found.get(k)
        if r is None:
            unmatched += 1
            continue
        v = r["verdict"]
        truth_is_wrong = g["label"] == "FALSE"

        if v in ("UNRESOLVED", "NOT_CHECKED"):
            abstained += 1
            if truth_is_wrong:
                fn_rows.append((k, g, r))
                fn += 1
            continue
        flagged = v == "MISMATCH"
        if flagged and truth_is_wrong:
            tp += 1
        elif flagged and not truth_is_wrong:
            fp += 1
            fp_rows.append((k, g, r))
        elif not flagged and truth_is_wrong:
            fn += 1
            fn_rows.append((k, g, r))
        else:
            tn += 1

    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    settled = tp + fp + tn
    accuracy = (tp + tn) / settled if settled else None
    scoreable = sum(1 for g in gold.values() if g["label"] != "UNKNOWN")

    return {
        "label": label,
        "scoreable": scoreable,
        "matched": scoreable - unmatched,
        "unmatched": unmatched,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "abstained": abstained,
        "precision": precision,
        "recall": recall,
        "accuracy": accuracy,
        "fp_rows": fp_rows,
        "fn_rows": fn_rows,
    }


def show(s, verbose=True):
    def pct(x):
        return f"{x * 100:.1f}%" if x is not None else "n/a"

    print(f"\n=== {s['label']} ===")
    print(f"  gold claims scoreable   {s['scoreable']}")
    print(
        f"  matched in findings     {s['matched']}"
        + (f"  ({s['unmatched']} not produced by this run)" if s["unmatched"] else "")
    )
    print(f"  flagged correctly  TP   {s['tp']}")
    print(f"  false alarms       FP   {s['fp']}")
    print(f"  bugs missed        FN   {s['fn']}")
    print(f"  correctly quiet    TN   {s['tn']}")
    print(f"  abstained               {s['abstained']}")
    print("  ---")
    print(f"  PRECISION               {pct(s['precision'])}")
    print(f"  RECALL                  {pct(s['recall'])}")
    print(f"  accuracy (settled)      {pct(s['accuracy'])}")

    if verbose and s["fp_rows"]:
        print(
            f"\n  FALSE ALARMS ({len(s['fp_rows'])}) — flagged, but the runtime says fine:"
        )
        for k, g, r in s["fp_rows"][:10]:
            print(f"    {k[0]}:{k[1]}  {g['text'][:66]}")
            print(f"        tool: {r['reason'][:78]}")
            print(f"        gold: {g['oracle_reason'][:78]}")
    if verbose and s["fn_rows"]:
        print(f"\n  MISSED ({len(s['fn_rows'])}) — genuinely wrong, not flagged:")
        for k, g, r in s["fn_rows"][:10]:
            print(f"    {k[0]}:{k[1]}  {g['text'][:66]}")
            print(f"        tool said {r['verdict']}; gold: {g['oracle_reason'][:56]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("gold")
    ap.add_argument("findings")
    ap.add_argument("--label", default="run")
    ap.add_argument("--json-out")
    a = ap.parse_args()

    gold, _ = load_gold(a.gold)
    s = score(gold, load_findings(a.findings), a.label)
    show(s)
    if a.json_out:
        Path(a.json_out).write_text(
            json.dumps(
                {k: v for k, v in s.items() if not k.endswith("_rows")}, indent=1
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
