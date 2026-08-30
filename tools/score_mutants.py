"""Measure detection rate on seeded errors, and false alarms on clean pages.

Two numbers, and they pull against each other:

  DETECTION   of the errors deliberately introduced, how many were flagged.
              This is recall with real headroom.
  FALSE ALARM on the untouched originals, how many claims were flagged anyway.
              Every one is a lie the tool would tell a writer.

A change is only an improvement if detection rises without false alarms rising
with it. Reporting either alone is how tools end up crying wolf.

Usage:
    python tools/score_mutants.py MUTATIONS.json MUTANT_FINDINGS.csv \
        [--clean CLEAN_FINDINGS.csv] [--label NAME]
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path


def load_rows(path):
    with Path(path).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def detected(mut, rows, window=2):
    """Was this mutation flagged? Matched on page and line, allowing a small
    window because a claim can be attributed to the start of its bullet."""
    for r in rows:
        if r["page"] != mut["page"] or r["verdict"] != "MISMATCH":
            continue
        try:
            line = int(r["line"] or 0)
            end = int(r["end_line"] or line)
        except ValueError:
            continue
        if line - window <= mut["line"] <= end + window:
            return r
        # A claim repeated on several lines is reported once, at the first, with
        # the rest recorded. Scoring only the primary line undercounted
        # detection by treating a caught error as missed.
        for o in (r.get("occurrences") or "").split():
            try:
                if abs(int(o) - mut["line"]) <= window:
                    return r
            except ValueError:
                pass
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mutations")
    ap.add_argument("mutant_findings")
    ap.add_argument("--clean", help="findings.csv from the unmodified pages")
    ap.add_argument("--label", default="run")
    ap.add_argument("--json-out")
    a = ap.parse_args()

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    try:
        from doctor.version import git_commit
        commit = git_commit()
    except Exception:
        commit = "unknown"

    manifest = json.loads(Path(a.mutations).read_text())
    muts = manifest["mutations"]
    rows = load_rows(a.mutant_findings)

    hits, misses = [], []
    by_kind = Counter()
    caught_by_kind = Counter()
    for m in muts:
        by_kind[m["kind"]] += 1
        r = detected(m, rows)
        if r:
            caught_by_kind[m["kind"]] += 1
            hits.append((m, r))
        else:
            misses.append(m)

    detection = len(hits) / len(muts) if muts else None

    print(f"\n=== {a.label} ===")
    print(f"  seeded errors           {len(muts)}")
    print(f"  detected                {len(hits)}")
    print(f"  missed                  {len(misses)}")
    print(
        f"  DETECTION RATE          {detection * 100:.1f}%"
        if detection is not None
        else "n/a"
    )
    print("\n  by kind:")
    for kind, total in by_kind.most_common():
        got = caught_by_kind[kind]
        print(f"    {kind:20} {got:3}/{total:<3} {got * 100 // total:3}%")

    false_alarms = None
    clean_rows = []
    if a.clean:
        clean_rows = load_rows(a.clean)
        fa = [r for r in clean_rows if r["verdict"] == "MISMATCH"]
        # the three genuine bugs in the untouched corpus are not false alarms
        # Real bugs in the unmodified corpus, each verified by executing the
        # code. Counting a true finding as a false alarm understates the tool
        # as badly as the reverse overstates it.
        known = {
            ("docs/agents/llm-agents.md", "38"),
            ("docs/tools-custom/authentication.md", "292"),
            ("docs/integrations/gke-code-executor.md", "104"),
            # unawaited calls to genuinely async methods, confirmed by
            # inspect.iscoroutinefunction on the live objects
            ("docs/agents/llm-agents.md", "819"),
            ("docs/context/index.md", "855"),
            ("docs/context/index.md", "950"),
            ("docs/context/index.md", "1110"),
            ("docs/context/index.md", "1356"),
        }
        spurious = [r for r in fa if (r["page"], r["line"]) not in known]
        false_alarms = len(spurious)
        print("\n  on the UNMODIFIED pages:")
        print(f"    claims checked        {len(clean_rows)}")
        print(
            f"    flagged               {len(fa)}  "
            f"({len(fa) - len(spurious)} are the known real bugs)"
        )
        print(f"    FALSE ALARMS          {false_alarms}")
        for r in spurious[:8]:
            print(f"      {r['page']}:{r['line']}  {r['claim'][:62]}")
            print(f"          {r['reason'][:78]}")

    if misses:
        print(f"\n  MISSED ({len(misses)}) — seeded, not caught:")
        for m in misses[:12]:
            print(
                f"    [{m['kind']}] {m['page']}:{m['line']}  {m['was']} -> {m['now']}"
            )
            print(f"        {m['before'][:88]}")

    if a.json_out:
        Path(a.json_out).write_text(
            json.dumps(
                {
                    "label": a.label,
                    "seeded": len(muts),
                    "detected": len(hits),
                    "detection_rate": detection,
                    "false_alarms": false_alarms,
                    "by_kind": {
                        k: {"total": by_kind[k], "caught": caught_by_kind[k]}
                        for k in by_kind
                    },
                    "missed": misses,
                    # the full list makes a PAIRED comparison possible: two
                    # variants must be judged on the same errors, one by one
                    "all_mutations": [
                        {"page": m["page"], "line": m["line"], "kind": m["kind"]}
                        for m in muts
                    ],
                    "clean_claims": len(clean_rows) if a.clean else None,
                    "commit": commit,
                },
                indent=1,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
