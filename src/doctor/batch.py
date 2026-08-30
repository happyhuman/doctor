"""Check several pages and write findings.csv + report.html.

Pages are checked concurrently. The CSV is written first and the HTML is
generated from it, so the report is always a view of the data rather than a
second, subtly different rendering of it.

Usage:
    python -m doctor.batch PAGE [PAGE...] --docs DIR --map FILE -o OUTDIR
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

from doctor import check as _check
from doctor import csv_report, validate
from doctor import version as _version
from doctor.extract import patterns


def _check_one(page: str, docs_root: str, raw_map: dict) -> tuple[list[dict], dict]:
    """Deterministic path: extract, validate, check. No model, no network."""
    doc = patterns.extract(page, docs_root, code_map=raw_map)
    lines = (Path(docs_root) / page).read_text(encoding="utf-8").splitlines()
    accepted, rejected = validate.validate(
        doc["claims"], lines, validate.Index(raw_map)
    )
    results = _check.run(_check.CodeMap(raw_map), accepted) if accepted else []
    stats = {
        "extracted": len(doc["claims"]),
        "accepted": len(accepted),
        "rejected": len(rejected),
    }
    return results, stats


async def _check_one_with_agent(
    page: str,
    docs_root: str,
    raw_map: dict,
    src_root: str,
    tests_root: str | None,
    model: str | None,
    max_lines: int,
):
    """Agent path: the ADK agent reads the page and calls tools."""
    from doctor import agent as _agent

    report = await _agent.check_page(page, docs_root, model=model, max_lines=max_lines)
    return report


async def run(
    pages: list[str],
    docs_root: str,
    map_path: str,
    out_dir: str,
    src_root: str | None = None,
    tests_root: str | None = None,
    use_agent: bool = False,
    model: str | None = None,
    max_lines: int = 400,
    concurrency: int = 8,
) -> dict:
    raw_map = json.loads(Path(map_path).read_text())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    print(f"  variant: {_version.describe()}")
    started = time.time()
    all_rows: list[dict] = []
    per_page = []

    if use_agent:
        from doctor import agent as _agent

        _agent.configure(map_path, src_root or "", tests_root)
        # ParallelAgent fans the pages out; batched so a large run does not open
        # hundreds of concurrent model calls at once.
        reports = {}
        for i in range(0, len(pages), concurrency):
            chunk = pages[i : i + concurrency]
            print(f"  agent batch {i // concurrency + 1}: {len(chunk)} pages")
            reports.update(
                await _agent.check_pages(
                    chunk, docs_root, model=model, max_lines=max_lines
                )
            )
        for page, text in reports.items():
            (out / (page.replace("/", "__") + ".md")).write_text(text or "")
        print(f"  wrote {len(reports)} agent reports to {out}")

    # The deterministic pass always runs: it is what produces structured rows,
    # and it needs no credentials.
    loop = asyncio.get_running_loop()

    async def one(page):
        return page, await loop.run_in_executor(
            None, _check_one, page, docs_root, raw_map
        )

    for page, (results, stats) in await asyncio.gather(*(one(p) for p in pages)):
        rows = csv_report.rows_from_results(
            page, results, revision=raw_map.get("revision", "")
        )
        all_rows.extend(rows)
        per_page.append({"page": page, **stats, "rows": len(rows)})
        print(
            f"  {page:52} {stats['accepted']:4} claims ({stats['rejected']} rejected)"
        )

    csv_path = out / "findings.csv"
    html_path = out / "report.html"
    csv_report.write_csv(all_rows, csv_path)
    # Render from the CSV we just wrote, not from the rows in memory. If the
    # report were generated from memory it could quietly disagree with the file
    # — different types, different formatting — and the claim that the HTML is
    # a view of the CSV would stop being true.
    html_path.write_text(
        csv_report.render(csv_report.read_csv(csv_path), source_csv=csv_path.name))

    elapsed = time.time() - started
    summary = {
        "pages": len(pages),
        "claims": len(all_rows),
        "elapsed_sec": round(elapsed, 1),
        "per_page": per_page,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1))

    from collections import Counter

    counts = Counter(r["verdict"] for r in all_rows)
    print(
        f"\n{len(pages)} pages, {len(all_rows)} claims, {elapsed:.0f}s "
        f"({elapsed / max(len(pages), 1):.0f}s per page)"
    )
    for k in csv_report.ORDER:
        if counts[k]:
            print(f"  {k:14} {counts[k]}")
    for r in all_rows:
        if r["verdict"] == "MISMATCH":
            print(f"\n  MISMATCH {r['page']}:{r['line']}")
            print(f"    {r['claim']}")
            print(f"    {r['reason'][:110]}")
    print(f"\n  {csv_path}")
    print(f"  {html_path}")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(prog="doctor-batch", description=__doc__)
    ap.add_argument("pages", nargs="+")
    ap.add_argument("--docs", required=True, help="documentation root")
    ap.add_argument("--map", required=True, help="code map json")
    ap.add_argument("-o", "--out", default="doctor-out", help="output directory")
    ap.add_argument("--src", help="source root (enables the agent)")
    ap.add_argument("--tests", help="test root, used as evidence")
    ap.add_argument(
        "--agent", action="store_true", help="also run the ADK agent over each page"
    )
    ap.add_argument("--model")
    ap.add_argument("--max-lines", type=int, default=400)
    ap.add_argument("--concurrency", type=int, default=8)
    a = ap.parse_args(argv)

    asyncio.run(
        run(
            a.pages,
            a.docs,
            a.map,
            a.out,
            src_root=a.src,
            tests_root=a.tests,
            use_agent=a.agent,
            model=a.model,
            max_lines=a.max_lines,
            concurrency=a.concurrency,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
