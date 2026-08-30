"""Compare two variants statistically, on the same seeded errors.

Every variant is scored against the *same* mutations, so the comparison is
paired: for each error, did variant A catch it, and did variant B? That makes
McNemar's test the right one — it looks only at the errors the two disagree
about, which is where the information is.

Why not just compare the two percentages: with 64 errors, moving from 93.8% to
96.9% is two errors. A raw percentage makes that look like progress. McNemar
asks whether a difference that size is distinguishable from noise, and with
numbers this small the honest answer is usually no. Better to know that than to
ship a change on a coin flip.

Also reported:
  false alarms      on unmodified pages, compared with Fisher's exact test.
                    A change that lifts detection while adding false alarms is
                    not an improvement, and this is where that shows up.
  net              caught by B but not A, and the reverse. The concrete list of
                    what actually changed.

Usage:
    python tools/compare_variants.py evaluation/results/*.json
    python tools/compare_variants.py A.json B.json --detail
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from itertools import combinations
from pathlib import Path


def binom_two_sided(b: int, c: int) -> float:
    """Exact McNemar. p = P(|X - n/2| >= |b - n/2|) for X ~ Binomial(n, 0.5).

    The exact form rather than the chi-square approximation, because with a
    handful of discordant pairs the approximation is not trustworthy.
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2**n)
    return min(1.0, 2 * tail)


def fisher_exact_2x2(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher's exact test on [[a, b], [c, d]]."""

    def p_table(a_, b_, c_, d_):
        n = a_ + b_ + c_ + d_
        return math.comb(a_ + b_, a_) * math.comb(c_ + d_, c_) / math.comb(n, a_ + c_)

    observed = p_table(a, b, c, d)
    row1, col1 = a + b, a + c
    n = a + b + c + d
    total = 0.0
    for x in range(max(0, col1 - (n - row1)), min(row1, col1) + 1):
        p = p_table(x, row1 - x, col1 - x, n - row1 - col1 + x)
        if p <= observed * (1 + 1e-9):
            total += p
    return min(1.0, total)


def wilson_ci(k: int, n: int, z: float = 1.96):
    """Wilson interval — sane at small n, unlike the normal approximation."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n * n)) / d
    return (max(0.0, centre - half), min(1.0, centre + half))


def load(path):
    d = json.loads(Path(path).read_text())
    d["_path"] = str(path)
    return d


def caught_set(res):
    """Ids of the errors this variant caught. A mutation is identified by page
    and line, which is stable across runs."""
    missed = {(m["page"], m["line"]) for m in res.get("missed", [])}
    allm = {(m["page"], m["line"]) for m in res.get("all_mutations", [])}
    if not allm:
        # older result files only recorded misses; reconstruct from counts
        return None, missed
    return allm - missed, missed


def compare(a, b, detail=False):
    a_all, a_missed = caught_set(a)
    b_all, b_missed = caught_set(b)

    print(f"\n{'=' * 72}")
    print(f"  A: {a['label']:32} {a.get('commit', '?')}")
    print(f"  B: {b['label']:32} {b.get('commit', '?')}")
    print(f"{'=' * 72}")

    for name, r in (("A", a), ("B", b)):
        n, k = r["seeded"], r["detected"]
        lo, hi = wilson_ci(k, n)
        print(
            f"  {name}  detection {k}/{n} = {k / n * 100:5.1f}%"
            f"   95% CI [{lo * 100:.1f}%, {hi * 100:.1f}%]"
            f"   false alarms {r.get('false_alarms', '?')}"
        )

    if a_all is None or b_all is None:
        print(
            "\n  (result files lack the full mutation list; "
            "rerun the scorer to enable the paired test)"
        )
        return

    only_a = a_all - b_all
    only_b = b_all - a_all
    both = len(a_all & b_all)
    neither = len(a_missed & b_missed)

    print(f"\n  paired outcomes over {a['seeded']} errors")
    print(f"    both caught          {both}")
    print(f"    only A caught        {len(only_a)}")
    print(f"    only B caught        {len(only_b)}")
    print(f"    neither              {neither}")

    p = binom_two_sided(len(only_a), len(only_b))
    print(f"\n  McNemar exact, two-sided:  p = {p:.4f}")
    if len(only_a) + len(only_b) == 0:
        print("    -> the two variants caught exactly the same errors.")
    elif p < 0.05:
        better = "B" if len(only_b) > len(only_a) else "A"
        print(f"    -> {better} is better, and the difference survives the test.")
    else:
        print("    -> not distinguishable from noise at this sample size.")
        need = 0
        d = abs(len(only_b) - len(only_a))
        if d:
            need = math.ceil(d * (10 / max(d, 1)))
        print(
            f"       {len(only_a) + len(only_b)} discordant pairs is too few; "
            f"you would want roughly {max(need, 25)}+."
        )

    fa_a, fa_b = a.get("false_alarms"), b.get("false_alarms")
    cl_a, cl_b = a.get("clean_claims"), b.get("clean_claims")
    if None not in (fa_a, fa_b, cl_a, cl_b):
        pf = fisher_exact_2x2(fa_a, cl_a - fa_a, fa_b, cl_b - fa_b)
        print(
            f"\n  false alarms  A {fa_a}/{cl_a}   B {fa_b}/{cl_b}   Fisher p = {pf:.4f}"
        )
        if fa_b > fa_a and pf < 0.05:
            print("    -> B raises false alarms significantly. Not an improvement.")
        elif fa_b > fa_a:
            print("    -> B raises false alarms, though not significantly. Watch it.")

    if detail:
        if only_b:
            print(f"\n  newly caught by B ({len(only_b)}):")
            for pg, ln in sorted(only_b)[:15]:
                print(f"    {pg}:{ln}")
        if only_a:
            print(f"\n  REGRESSIONS — caught by A, missed by B ({len(only_a)}):")
            for pg, ln in sorted(only_a)[:15]:
                print(f"    {pg}:{ln}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results", nargs="+")
    ap.add_argument("--detail", action="store_true")
    a = ap.parse_args()

    loaded = [load(p) for p in a.results]
    if len(loaded) < 2:
        r = loaded[0]
        lo, hi = wilson_ci(r["detected"], r["seeded"])
        print(
            f"{r['label']}: {r['detected']}/{r['seeded']} "
            f"= {r['detected'] / r['seeded'] * 100:.1f}%  "
            f"95% CI [{lo * 100:.1f}%, {hi * 100:.1f}%]"
        )
        return 0

    loaded.sort(key=lambda d: d.get("order", 0))
    for x, y in combinations(loaded, 2):
        compare(x, y, a.detail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
