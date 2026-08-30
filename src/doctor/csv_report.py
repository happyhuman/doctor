"""CSV is the record; HTML is a view of it.

Two files come out of a run and the relationship between them is deliberate:

  findings.csv   every claim, one row, with its verdict and evidence
  report.html    generated FROM that csv, for a human to read

The HTML is never the source of truth. You can archive the CSV, diff two runs,
load it in a sheet, or regenerate the report months later — and because the
report is a pure function of the CSV, anything you see in it can be traced back
to a row.

Usage:
    python -m doctor.csv_report findings.csv -o report.html
"""

from __future__ import annotations

import csv
import html
import sys
from collections import Counter
from pathlib import Path

COLUMNS = [
    "page",
    "line",
    "end_line",
    "claim",
    "claim_type",
    "subject",
    "verdict",
    "confidence",
    "reason",
    "evidence_file",
    "evidence_line",
    "evidence_detail",
    "settled_by",
    "revision",
    "extractor",
    # Every line the same claim appears on. A wrong statement repeated six times
    # is one finding but six edits, and the writer needs all six.
    "occurrences",
    "doctor_version",
    "doctor_variant",
    "doctor_commit",
]

ORDER = ["MISMATCH", "UNRESOLVED", "MATCH", "NOT_CHECKED"]

META = {
    "MISMATCH": (
        "Mismatch",
        "#b3261e",
        "#fdecea",
        "The page and the source disagree. Which one is wrong is your call.",
    ),
    "UNRESOLVED": (
        "Unresolved",
        "#a15c00",
        "#fff6e5",
        "Could not be settled automatically, and it matters.",
    ),
    "MATCH": ("Match", "#1e6b3a", "#ecf7f0", "The page agrees with the source."),
    "NOT_CHECKED": (
        "Not checked",
        "#5f6773",
        "#f4f5f7",
        "Could not be settled, and probably not worth chasing.",
    ),
}

CONF = {
    "HIGH": "&#9679;&#9679;&#9679;",
    "MEDIUM": "&#9679;&#9679;&#9675;",
    "LOW": "&#9679;&#9675;&#9675;",
}


def rows_from_results(
    page: str,
    results: list[dict],
    revision: str = "",
    settled_by: str = "lookup",
    stamp: dict | None = None,
) -> list[dict]:
    """Flatten one page's results into CSV rows."""
    stamp = stamp or {}
    out = []
    for r in results:
        ev = r.get("evidence") or {}
        subject = r.get("subject") or {}
        out.append(
            {
                "page": page,
                "line": r.get("line", ""),
                "end_line": r.get("end_line", r.get("line", "")),
                "claim": r.get("text", ""),
                "claim_type": r.get("type", ""),
                "subject": " ".join(f"{k}={v}" for k, v in subject.items()),
                "verdict": r.get("verdict", ""),
                "confidence": r.get("confidence", ""),
                "reason": r.get("note", ""),
                "evidence_file": ev.get("file", ""),
                "evidence_line": ev.get("line", ""),
                "evidence_detail": (ev.get("detail") or "")[:600],
                "settled_by": (
                    "judge"
                    if r.get("judge")
                    else "probe"
                    if r.get("probe")
                    else settled_by
                ),
                "revision": revision,
                "extractor": r.get("extractor", ""),
                "occurrences": " ".join(
                    str(x) for x in (r.get("occurrences") or [])),
                "doctor_version": stamp.get("doctor_version", ""),
                "doctor_variant": stamp.get("doctor_variant", ""),
                "doctor_commit": stamp.get("doctor_commit", ""),
            }
        )
    return out


def write_csv(rows: list[dict], path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


CSS = """
*{box-sizing:border-box}
body{font:15px/1.55 -apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
     margin:0;padding:30px 26px 70px;color:#1f2933;background:#fff;max-width:1180px}
h1{font-size:23px;margin:0 0 4px}
a{color:#3d5a99}
code,.mono{font-family:ui-monospace,Menlo,Consolas,monospace}
.sub{color:#5c6773;font-size:14px;margin-bottom:18px}
.tiles{display:flex;gap:9px;flex-wrap:wrap;margin-bottom:14px}
.tile{border:1px solid #e2e5ea;border-radius:9px;padding:10px 15px;min-width:140px;
      text-decoration:none;color:inherit;display:block}
.tile .n{font-size:24px;font-weight:700;line-height:1.1}
.tile .l{font-size:12px;color:#5c6773;margin-top:2px}
.note{background:#f7f8fa;border:1px solid #e2e5ea;border-radius:9px;
      padding:11px 15px;font-size:13.5px;color:#4b5563;margin-bottom:24px}
h2{font-size:14px;letter-spacing:.9px;text-transform:uppercase;margin:32px 0 3px;
   scroll-margin-top:12px}
.blurb{font-size:13px;color:#5c6773;margin:0 0 12px}
.claim{border:1px solid #e2e5ea;border-left-width:4px;border-radius:8px;
       padding:13px 16px;margin-bottom:11px}
.hd{display:flex;justify-content:space-between;gap:14px;align-items:baseline}
.text{font-weight:600;font-size:15px}
.badge{font-size:11px;font-weight:700;letter-spacing:.5px;text-transform:uppercase;
       white-space:nowrap;padding:2px 8px;border-radius:20px;color:#fff}
.conf{font-size:11px;font-weight:600;padding:2px 9px;border-radius:20px;
      border:1px solid currentColor;background:#fff;color:#5f6773;white-space:nowrap}
.lbl{font-size:11px;letter-spacing:.6px;text-transform:uppercase;color:#78818d;
     margin:11px 0 4px}
.loc{font-size:12px;color:#7a828c;white-space:nowrap}
.why{font-size:14px}
.ev{background:#f7f8fa;border:1px solid #e6e9ed;border-radius:6px;padding:8px 12px;
    font-size:12.5px;margin-top:4px}
pre{margin:5px 0 0;white-space:pre-wrap;font-family:ui-monospace,Menlo,monospace;
    font-size:12px;color:#1f2933}
details summary{cursor:pointer;color:#5c6773;font-size:13.5px;padding:6px 0}
table.pages{border-collapse:collapse;width:100%;font-size:13px;margin-top:6px}
table.pages td,table.pages th{border-bottom:1px solid #eceff2;padding:6px 10px;
                              text-align:left}
table.pages th{color:#5c6773;font-weight:600;font-size:11.5px;text-transform:uppercase;
               letter-spacing:.6px}
table.pages td.n{text-align:right;font-variant-numeric:tabular-nums}
"""


def render(rows: list[dict], source_csv: str = "findings.csv") -> str:
    counts = Counter(r["verdict"] for r in rows)
    pages = sorted({r["page"] for r in rows})
    settled = counts["MATCH"] + counts["MISMATCH"]
    total = len(rows) or 1

    o = [
        "<!doctype html><meta charset=utf-8><title>Doctor report</title>",
        f"<style>{CSS}</style>",
        "<h1>Documentation check</h1>",
        f'<div class="sub">{len(pages)} page{"s" if len(pages) != 1 else ""}'
        f" &middot; {len(rows)} claims &middot; generated from "
        f"<code>{html.escape(source_csv)}</code></div>",
        '<div class="tiles">',
    ]

    for v in ORDER:
        label, colour, bg, _ = META[v]
        o.append(
            f'<a class="tile" href="#s-{v}" style="background:{bg};'
            f'border-color:{colour}33"><div class="n" style="color:{colour}">'
            f'{counts[v]}</div><div class="l">{label}</div></a>'
        )
    o.append("</div>")

    revs = {r.get("revision") for r in rows if r.get("revision")}
    rev = (
        f" against <code>{html.escape(list(revs)[0][:10])}</code>"
        if len(revs) == 1
        else ""
    )
    o.append(
        f'<div class="note"><b>{settled} of {len(rows)} claims settled '
        f"({settled * 100 // total}%){rev}.</b> Verdicts marked "
        f"<i>lookup</i> come from reading the code directly. Those marked "
        f"<i>judge</i> or <i>probe</i> were settled by models agreeing on "
        f"evidence, and are never rated above medium confidence. "
        f"A mismatch means two artifacts disagree — not that the page is "
        f"wrong.</div>"
    )

    if len(pages) > 1:
        o.append(
            '<h2>By page</h2><table class="pages">'
            "<tr><th>Page</th><th>Claims</th><th>Mismatch</th>"
            "<th>Unresolved</th><th>Match</th></tr>"
        )
        for p in pages:
            pr = [r for r in rows if r["page"] == p]
            c = Counter(r["verdict"] for r in pr)
            o.append(
                f'<tr><td class="mono">{html.escape(p)}</td>'
                f'<td class="n">{len(pr)}</td>'
                f'<td class="n" style="color:#b3261e">{c["MISMATCH"] or ""}</td>'
                f'<td class="n" style="color:#a15c00">{c["UNRESOLVED"] or ""}</td>'
                f'<td class="n">{c["MATCH"]}</td></tr>'
            )
        o.append("</table>")

    for v in ORDER:
        sel = [r for r in rows if r["verdict"] == v]
        if not sel:
            continue
        label, colour, _, blurb = META[v]
        o.append(
            f'<h2 id="s-{v}" style="color:{colour}">{label} &middot; {len(sel)}</h2>'
        )
        o.append(f'<p class="blurb">{blurb}</p>')
        body = "\n".join(
            _card(r)
            for r in sorted(sel, key=lambda r: (r["page"], int(r["line"] or 0)))
        )
        if v in ("MATCH", "NOT_CHECKED"):
            o.append(f"<details><summary>show {len(sel)}</summary>{body}</details>")
        else:
            o.append(body)

    return "\n".join(o)


def _card(r: dict) -> str:
    label, colour, bg, _ = META.get(r["verdict"], META["NOT_CHECKED"])
    conf = r.get("confidence") or ""
    dots = CONF.get(conf, "")
    span = (
        r["line"]
        if str(r.get("end_line")) in ("", r["line"])
        else f"{r['line']}-{r['end_line']}"
    )

    p = [
        f'<div class="claim" style="border-left-color:{colour};background:{bg}">',
        '<div class="hd">',
        f'<div class="text">{html.escape(r["claim"])}</div>',
        f'<span><span class="badge" style="background:{colour}">{label}</span> '
        f'<span class="conf">{dots} {html.escape(conf)}</span></span>',
        "</div>",
        f'<div class="loc mono">{html.escape(r["page"])}:{span}'
        + (
            f" &middot; settled by {html.escape(r.get('settled_by', ''))}"
            if r.get("settled_by")
            else ""
        )
        + "</div>",
    ]

    occ = [o for o in (r.get("occurrences") or "").split() if o != str(r["line"])]
    if occ:
        p.append(f'<div class="loc">also on line{"s" if len(occ) > 1 else ""} '
                 f'{", ".join(occ)}</div>')
    if r.get("reason"):
        p.append(
            f'<div class="lbl">Verdict</div>'
            f'<div class="why"><b style="color:{colour}">{label}.</b> '
            f"{html.escape(r['reason'])}</div>"
        )
    if r.get("evidence_file"):
        p.append(
            '<div class="lbl">Evidence</div><div class="ev">'
            f'<span class="mono">{html.escape(r["evidence_file"])}'
            f"{':' + str(r['evidence_line']) if r.get('evidence_line') else ''}"
            "</span>"
        )
        if r.get("evidence_detail"):
            p.append(f"<pre>{html.escape(r['evidence_detail'])}</pre>")
        p.append("</div>")
    p.append("</div>")
    return "\n".join(p)


def main(argv=None):
    argv = argv or sys.argv[1:]
    if not argv:
        print(__doc__)
        return 2
    src = argv[0]
    out = "report.html"
    if "-o" in argv:
        out = argv[argv.index("-o") + 1]
    rows = read_csv(src)
    Path(out).write_text(render(rows, source_csv=Path(src).name))
    counts = Counter(r["verdict"] for r in rows)
    print(f"wrote {out} from {src} ({len(rows)} rows, {dict(counts)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
