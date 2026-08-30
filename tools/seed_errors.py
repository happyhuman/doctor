"""Seed known-wrong statements into copies of real pages, then see what is caught.

Why this exists: the first gold set scored the baseline at 100% precision and
100% recall, which sounds excellent and measures nothing. It contained only
claims the checker already handles, so there was no headroom — any change would
score the same and no improvement could be detected.

Seeding fixes that. Take real pages, introduce mutations that are *definitely*
wrong, and measure what fraction is caught. Every mutant carries its own ground
truth, so recall is exact rather than estimated.

The honest limitation, stated up front: seeded errors are not real drift. A tool
can score well here and still miss the errors that actually occur. Detection
rate on mutants is a *lower bound on capability*, not a prediction of field
performance — the real gold set measures the other half.

Mutations mirror how documentation actually rots:
    required <-> optional         a field's contract changes and the doc lags
    default value changed         a default is tuned and the doc keeps the old
    symbol renamed                a near-miss name, the classic stale reference
    module moved                  code reorganised, import line left behind
    constructor argument renamed  a parameter is renamed upstream

Usage:
    python tools/seed_errors.py PAGES.txt --docs DIR -o mutants/
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

REQ = re.compile(r"(\*\*`[A-Za-z_][A-Za-z0-9_]*`\s*\()(Required|Optional)(\))")
DEFAULT = re.compile(r"(Default:\s*`)([^`]+)(`)")
IMPORT = re.compile(
    r"^(\s*from\s+google\.adk[A-Za-z0-9_.]*\s+import\s+)"
    r"([A-Za-z_][A-Za-z0-9_]*)"
)
FROM_MOD = re.compile(r"^(\s*from\s+)(google\.adk[A-Za-z0-9_.]*)(\s+import\s+)")


def mutate_page(text: str, page: str, limit_per_kind: int = 3):
    """Return (mutated_text, [mutations]). Each mutation is a known-wrong edit."""
    lines = text.splitlines()
    muts = []
    counts = {
        "required_flip": 0,
        "default_changed": 0,
        "symbol_renamed": 0,
        "module_moved": 0,
    }

    for i, ln in enumerate(lines):
        # required <-> optional
        m = REQ.search(ln)
        if m and counts["required_flip"] < limit_per_kind:
            flipped = "Optional" if m.group(2) == "Required" else "Required"
            lines[i] = (
                ln[: m.start()] + m.group(1) + flipped + m.group(3) + ln[m.end() :]
            )
            muts.append(
                {
                    "kind": "required_flip",
                    "line": i + 1,
                    "was": m.group(2),
                    "now": flipped,
                    "before": ln.strip()[:110],
                }
            )
            counts["required_flip"] += 1
            continue

        # a default value that is now wrong
        d = DEFAULT.search(ln)
        if d and counts["default_changed"] < limit_per_kind:
            bogus = "'doctor_seeded_wrong_value'"
            lines[i] = ln[: d.start()] + d.group(1) + bogus + d.group(3) + ln[d.end() :]
            muts.append(
                {
                    "kind": "default_changed",
                    "line": i + 1,
                    "was": d.group(2),
                    "now": bogus,
                    "before": ln.strip()[:110],
                }
            )
            counts["default_changed"] += 1
            continue

        # a symbol that no longer exists
        im = IMPORT.match(ln)
        if im and counts["symbol_renamed"] < limit_per_kind:
            renamed = im.group(2) + "Xyzzy"
            lines[i] = im.group(1) + renamed + ln[im.end() :]
            muts.append(
                {
                    "kind": "symbol_renamed",
                    "line": i + 1,
                    "was": im.group(2),
                    "now": renamed,
                    "before": ln.strip()[:110],
                }
            )
            counts["symbol_renamed"] += 1
            continue

        # an import from a module that does not exist
        fm = FROM_MOD.match(ln)
        if fm and counts["module_moved"] < limit_per_kind:
            moved = fm.group(2) + ".relocated_xyzzy"
            lines[i] = fm.group(1) + moved + fm.group(3) + ln[fm.end() :]
            muts.append(
                {
                    "kind": "module_moved",
                    "line": i + 1,
                    "was": fm.group(2),
                    "now": moved,
                    "before": ln.strip()[:110],
                }
            )
            counts["module_moved"] += 1

    for m in muts:
        m["page"] = page
    return "\n".join(lines) + "\n", muts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pages_file")
    ap.add_argument("--docs", required=True)
    ap.add_argument(
        "-o",
        "--out",
        required=True,
        help="directory to write the mutated docs tree into",
    )
    ap.add_argument("--per-kind", type=int, default=3)
    a = ap.parse_args()

    docs = Path(a.docs)
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    pages = [
        ln.strip()
        for ln in Path(a.pages_file).read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]

    all_muts, mutated_pages = [], []
    for page in pages:
        src = docs / page
        text = src.read_text(encoding="utf-8")
        new_text, muts = mutate_page(text, page, a.per_kind)
        dest = out / page
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(new_text)
        # snippet includes and assets are resolved relative to the docs root
        all_muts.extend(muts)
        if muts:
            mutated_pages.append(page)
        print(f"  {page:52} {len(muts)} mutations")

    manifest = out / "_mutations.json"
    manifest.write_text(
        json.dumps(
            {"docs_root": str(docs), "pages": mutated_pages, "mutations": all_muts},
            indent=1,
        )
    )

    from collections import Counter

    kinds = Counter(m["kind"] for m in all_muts)
    print(f"\n{len(all_muts)} mutations across {len(mutated_pages)} pages")
    for k, v in kinds.most_common():
        print(f"  {k:20} {v}")
    print(f"\nwrote {out}/ and {manifest}")


if __name__ == "__main__":
    main()
