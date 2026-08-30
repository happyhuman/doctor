"""Command line entry point.

    doctor index <src_root> -o code_map.json
    doctor index <src_root> -o map.json --language kotlin
    doctor extract <page.md> --docs <root> --map code_map.json -o claims.json
    doctor check claims.json --map code_map.json -o results.json
    doctor report results.json --docs <root> -o report.html
    doctor diverge concepts.json --maps code_map.json code_map_kotlin.json
    doctor run <page.md> --docs <root> --map code_map.json --src <src_root>

`run` is the whole pipeline for one page: extract, validate, check, judge.
"""

import argparse
import json
import sys
from pathlib import Path


def _load(path):
    return json.loads(Path(path).read_text())


def cmd_index(args):
    if args.language == "python":
        from doctor.indexers import python as idx

        index = idx.build(Path(args.src_root))
    else:
        from doctor.indexers import jvm_go

        symbols = jvm_go.INDEXERS[args.language](Path(args.src_root))
        index = {
            "revision": jvm_go.revision(Path(args.src_root)),
            "language": args.language,
            "modules": sorted({s["module"] for s in symbols}),
            "symbols": symbols,
            "exports": {},
            "aliases": [],
            "reexports": [],
            "parse_failures": [],
        }
    Path(args.out).write_text(json.dumps(index, indent=1))
    print(
        f"{args.out}: {len(index['symbols'])} symbols, revision {index.get('revision')}"
    )


def cmd_extract(args):
    code_map = _load(args.map)
    if args.model:
        from doctor.extract import llm

        doc = llm.extract(args.page, args.docs, code_map)
    else:
        from doctor.extract import patterns

        doc = patterns.extract(args.page, args.docs)
    Path(args.out).write_text(json.dumps(doc, indent=1))
    print(f"{args.out}: {len(doc['claims'])} claims")


def cmd_check(args):
    from doctor import check, validate

    raw = _load(args.map)
    doc = _load(args.claims)
    lines = (Path(args.docs) / doc["page"]).read_text(encoding="utf-8").splitlines()
    accepted, rejected = validate.validate(doc["claims"], lines, validate.Index(raw))
    results = check.run(check.CodeMap(raw), accepted)
    Path(args.out).write_text(
        json.dumps(
            {
                "page": doc["page"],
                "revision": raw.get("revision"),
                "coverage": doc.get("coverage"),
                "validation": {
                    "submitted": len(doc["claims"]),
                    "accepted": len(accepted),
                    "rejected": len(rejected),
                },
                "results": results,
            },
            indent=1,
        )
    )
    tally = {}
    for r in results:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    print(f"{args.out}: {len(accepted)} checked, {len(rejected)} rejected — {tally}")


def cmd_report(args):
    from doctor import report

    sys.argv = ["report", args.results, args.docs, args.out]
    report.main()


def cmd_diverge(args):
    from doctor import divergence

    sys.argv = (
        ["divergence", args.concepts]
        + list(args.maps)
        + (["--include-missing"] if args.include_missing else [])
    )
    divergence.main()


def cmd_run(args):
    """Whole pipeline for one page."""
    from doctor import check, judge, validate
    from doctor.extract import llm, patterns

    raw = _load(args.map)
    doc = (
        llm.extract(args.page, args.docs, raw)
        if args.model
        else patterns.extract(args.page, args.docs)
    )
    lines = (Path(args.docs) / args.page).read_text(encoding="utf-8").splitlines()
    accepted, rejected = validate.validate(doc["claims"], lines, validate.Index(raw))
    results = check.run(check.CodeMap(raw), accepted)

    if args.src and args.model:
        cl = judge.client()
        tests_root = args.tests
        for r in results:
            if r["verdict"] != "UNRESOLVED" or r.get("type") != "behavioral":
                continue
            lo, hi = max(0, r["line"] - 40), min(len(lines), r["line"] + 20)
            code, files = judge.gather_code(
                raw["symbols"],
                r.get("subject"),
                args.src,
                claim_text=r.get("text", ""),
                hints=r.get("code_hints"),
                behavioral=True,
                page_context="\n".join(lines[lo:hi]),
                tests_root=tests_root,
            )
            if not code:
                r["judge"] = {"skipped": "no source found"}
                continue
            votes = judge.judge_one(
                cl,
                r,
                args.page,
                "\n".join(lines[max(0, r["line"] - 3) : r["line"] + 2]),
                code,
            )
            verdict, why = judge.settle(votes)
            r["verdict"] = verdict
            r["note"] = why + (f" | evidence: {', '.join(files[:3])}" if files else "")
            r["judge"] = votes

    Path(args.out).write_text(
        json.dumps(
            {
                "page": args.page,
                "revision": raw.get("revision"),
                "coverage": doc.get("coverage"),
                "results": results,
            },
            indent=1,
        )
    )
    tally = {}
    for r in results:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    print(f"{args.page}: {len(accepted)} claims checked, {len(rejected)} rejected")
    for k in ("MATCH", "MISMATCH", "UNRESOLVED", "NOT_CHECKED"):
        if tally.get(k):
            print(f"  {k:14} {tally[k]}")
    for r in results:
        if r["verdict"] == "MISMATCH":
            print(f"\n  MISMATCH line {r['line']}: {r['text']}")
            print(f"    {r['note']}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="doctor", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("index", help="read a codebase into a Code Map")
    p.add_argument("src_root")
    p.add_argument("-o", "--out", default="code_map.json")
    p.add_argument(
        "--language", default="python", choices=["python", "kotlin", "java", "go"]
    )
    p.set_defaults(fn=cmd_index)

    p = sub.add_parser("extract", help="pull claims out of a page")
    p.add_argument("page")
    p.add_argument("--docs", required=True)
    p.add_argument("--map", required=True)
    p.add_argument("-o", "--out", default="claims.json")
    p.add_argument(
        "--model",
        action="store_true",
        help="use the LLM extractor instead of deterministic patterns",
    )
    p.set_defaults(fn=cmd_extract)

    p = sub.add_parser("check", help="settle claims against a Code Map")
    p.add_argument("claims")
    p.add_argument("--map", required=True)
    p.add_argument("--docs", required=True)
    p.add_argument("-o", "--out", default="results.json")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("report", help="render results as HTML")
    p.add_argument("results")
    p.add_argument("--docs", required=True)
    p.add_argument("-o", "--out", default="report.html")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("diverge", help="compare implementations to each other")
    p.add_argument("concepts")
    p.add_argument("maps", nargs="*", metavar="LANG=PATH",
                   help="e.g. python=code_map.json kotlin=map_kotlin.json")
    p.add_argument("--include-missing", action="store_true")
    p.set_defaults(fn=cmd_diverge)

    p = sub.add_parser("run", help="extract, validate, check and judge one page")
    p.add_argument("page")
    p.add_argument("--docs", required=True)
    p.add_argument("--map", required=True)
    p.add_argument("--src", help="source root, enables the judge")
    p.add_argument("--tests", help="test root, used as evidence")
    p.add_argument("--model", action="store_true")
    p.add_argument("-o", "--out", default="results.json")
    p.set_defaults(fn=cmd_run)

    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
