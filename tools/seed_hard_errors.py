"""Seed errors of the kind Doctor actually misses.

The easy mutations — renamed symbols, moved modules — are caught at 98.4%. The
deterministic checker is saturated on them, so measuring there cannot show
whether anything has improved.

These target the gap instead. Every one is a real class of documentation bug we
have seen in ADK's docs, and none can be settled by a symbol lookup:

  truthiness      "stops on a truthy value" when the code tests `is not None`.
                  Exactly the types-of-callbacks.md bug, and the reason an empty
                  dict behaves differently from what the page says.
  boundary        "at or above N" when the code tests `== N`. The runconfig.md
                  sys.maxsize bug.
  inverted        a condition stated backwards — "if X then Y" when the code
                  does the opposite.
  missing_await   an async call written without await in a snippet. Raises on
                  the first line, and today is not even extracted as a claim.
  wrong_order     two steps described in the wrong sequence.

A lookup cannot answer any of these. Settling them needs the extractor to find
the claim, the judge to read the right code, or a probe to observe the
behaviour — which is precisely the machinery whose value is unproven.

Expect a low baseline. That is the point: this is where the headroom is.

Usage:
    python tools/seed_hard_errors.py PAGES.txt --docs DIR -o mutants_hard/
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

# Each rule: (name, pattern, replacement, why_it_is_now_wrong)
RULES = [
    (
        "truthiness",
        re.compile(r"\bis not `?None`?\b"),
        "is truthy",
        "the code tests identity against None, not truthiness",
    ),
    (
        "truthiness",
        re.compile(r"\breturns? `?None`?\b"),
        "returns a falsy value",
        "None is not the same as any falsy value",
    ),
    (
        "boundary",
        re.compile(r"\bgreater than or equal to\b"),
        "greater than",
        "the boundary value itself is included in the code",
    ),
    (
        "boundary",
        re.compile(r"\bat or above\b"),
        "above",
        "the code includes the boundary value",
    ),
    (
        "boundary",
        re.compile(r"\bmore than 0\b"),
        "0 or more",
        "zero is excluded by the code",
    ),
    (
        "inverted",
        re.compile(r"\bstops? the (\w+) chain\b"),
        r"continues the \1 chain",
        "the code stops rather than continues",
    ),
    (
        "inverted",
        re.compile(r"\bis not executed\b"),
        "is executed",
        "the code skips it",
    ),
    (
        "inverted",
        re.compile(r"\bwill be skipped\b"),
        "will still run",
        "the code skips it",
    ),
    (
        "inverted",
        re.compile(r"\boverrides?\b"),
        "is ignored by",
        "the value does override",
    ),
]

# `x = obj.async_method(...)` with no await — raises when the snippet is run.
AWAIT_CALL = re.compile(
    r"^(\s*)(\w+)\s*=\s*await\s+([\w.]+\((?![^)]*\bawait\b)[^)]*\))\s*$"
)
BARE_AWAIT = re.compile(r"^(\s*)await\s+([\w.]+\(.*\))\s*$")


def mutate(text: str, page: str, per_kind: int = 2):
    lines = text.splitlines()
    muts = []
    counts: dict[str, int] = {}

    for i, ln in enumerate(lines):
        # prose rules
        for kind, pat, repl, why in RULES:
            if counts.get(kind, 0) >= per_kind:
                continue
            m = pat.search(ln)
            if not m:
                continue
            new = (
                ln[: m.start()] + pat.sub(repl, ln[m.start() : m.end()]) + ln[m.end() :]
            )
            if new == ln:
                continue
            lines[i] = new
            muts.append(
                {
                    "kind": kind,
                    "line": i + 1,
                    "was": m.group(0),
                    "now": pat.sub(repl, m.group(0)),
                    "why_wrong": why,
                    "before": ln.strip()[:120],
                }
            )
            counts[kind] = counts.get(kind, 0) + 1
            break
        else:
            # snippet rule: drop an await so the example raises
            if counts.get("missing_await", 0) < per_kind:
                m = AWAIT_CALL.match(ln) or BARE_AWAIT.match(ln)
                if m:
                    lines[i] = ln.replace("await ", "", 1)
                    muts.append(
                        {
                            "kind": "missing_await",
                            "line": i + 1,
                            "was": "await " + m.group(len(m.groups())),
                            "now": m.group(len(m.groups())),
                            "why_wrong": "the call is async; without await "
                            "this returns a coroutine and the "
                            "example raises",
                            "before": ln.strip()[:120],
                        }
                    )
                    counts["missing_await"] = counts.get("missing_await", 0) + 1

    for m in muts:
        m["page"] = page
    return "\n".join(lines) + "\n", muts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pages_file")
    ap.add_argument("--docs", required=True)
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--per-kind", type=int, default=2)
    a = ap.parse_args()

    docs, out = Path(a.docs), Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    pages = [
        ln.strip()
        for ln in Path(a.pages_file).read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]

    all_muts, touched = [], []
    for page in pages:
        text = (docs / page).read_text(encoding="utf-8")
        new_text, muts = mutate(text, page, a.per_kind)
        dest = out / page
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(new_text)
        all_muts.extend(muts)
        if muts:
            touched.append(page)
        print(f"  {page:52} {len(muts)} mutations")

    (out / "_mutations.json").write_text(
        json.dumps(
            {
                "docs_root": str(docs),
                "difficulty": "hard",
                "pages": touched,
                "mutations": all_muts,
            },
            indent=1,
        )
    )

    from collections import Counter

    kinds = Counter(m["kind"] for m in all_muts)
    print(f"\n{len(all_muts)} hard mutations across {len(touched)} pages")
    for k, v in kinds.most_common():
        print(f"  {k:16} {v}")
    print(f"\nwrote {out}/_mutations.json")


if __name__ == "__main__":
    main()
