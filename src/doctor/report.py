"""Render check results as a self-contained HTML report.

Design rule: the wording of every claim is read LIVE from the markdown file at
render time. Nothing is copied from the claim record. A quote in this report
therefore cannot drift from what the page actually says.

Usage: python3 report.py <results.json> <docs_root> <out.html>
"""

import html
import json
import sys
from pathlib import Path

DOC_REPO = "https://github.com/google/adk-docs/blob/main/"
CODE_REPO = "https://github.com/google/adk-python/blob/{rev}/src/google/"

ORDER = [
    "MISMATCH",
    "UNRESOLVED",
    "MATCH",
    "NOT_CHECKED",
]

# "Mismatch" rather than "wrong": we found two artifacts that disagree. Deciding
# which one is at fault is a human's job — sometimes it's the code, sometimes we
# checked the wrong source.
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
    "MATCH": (
        "Match",
        "#1e6b3a",
        "#ecf7f0",
        "The page agrees with the source. Evidence shown — judge for yourself.",
    ),
    "NOT_CHECKED": (
        "Not checked",
        "#5f6773",
        "#f4f5f7",
        "Could not be settled, and probably not worth chasing.",
    ),
}

# Confidence is a different axis from the verdict, so it gets a deliberately
# different visual language: neutral grey dots, never the red/amber/green used
# for the verdict itself.
CONF = {
    "HIGH": ("&#9679;&#9679;&#9679;", "#3f4753"),
    "MEDIUM": ("&#9679;&#9679;&#9675;", "#8a6d3b"),
    "LOW": ("&#9679;&#9675;&#9675;", "#9a4b3f"),
}

CSS = """
*{box-sizing:border-box}
body{font:15px/1.55 -apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;
     margin:0;padding:30px 26px 80px;color:#1f2933;background:#fff;max-width:1120px}
h1{font-size:23px;margin:0 0 4px}
a{color:#3d5a99}
.sub{color:#5c6773;font-size:14px;margin-bottom:20px}
code,.mono{font-family:ui-monospace,Menlo,Consolas,monospace}
.sub code{background:#f0f2f5;padding:1px 5px;border-radius:3px}

.tiles{display:flex;gap:9px;flex-wrap:wrap;margin-bottom:14px}
.tile{border:1px solid #e2e5ea;border-radius:9px;padding:10px 15px;min-width:142px;
      text-decoration:none;color:inherit;display:block}
.tile:hover{filter:brightness(.97)}
.tile .n{font-size:24px;font-weight:700;line-height:1.1}
.tile .l{font-size:12px;color:#5c6773;margin-top:2px}
.note{background:#f7f8fa;border:1px solid #e2e5ea;border-radius:9px;
      padding:11px 15px;font-size:13.5px;color:#4b5563;margin-bottom:22px}

.idx{border:1px solid #e2e5ea;border-radius:9px;padding:6px 0;margin-bottom:30px}
.idx a{display:flex;gap:10px;align-items:baseline;padding:5px 15px;
       text-decoration:none;color:#1f2933;font-size:13.5px}
.idx a:hover{background:#f5f7fa}
.idx .dot{width:8px;height:8px;border-radius:50%;flex:0 0 8px;position:relative;top:-1px}
.idx .ln{margin-left:auto;color:#8a929c;font-size:12px;white-space:nowrap}

h2{font-size:14px;letter-spacing:.9px;text-transform:uppercase;margin:34px 0 3px;
   scroll-margin-top:14px}
.blurb{font-size:13px;color:#5c6773;margin:0 0 12px}

.claim{border:1px solid #e2e5ea;border-left-width:4px;border-radius:8px;
       padding:14px 16px;margin-bottom:12px;scroll-margin-top:14px}
.hd{display:flex;justify-content:space-between;gap:14px;align-items:baseline;
    margin-bottom:2px}
.text{font-weight:600;font-size:15.5px}
.badge{font-size:11px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;
       white-space:nowrap;padding:2px 8px;border-radius:20px;color:#fff}
.hdr{display:flex;gap:7px;align-items:center;flex-shrink:0}
.conf{font-size:11px;font-weight:600;letter-spacing:.5px;white-space:nowrap;
      padding:2px 9px;border-radius:20px;border:1px solid currentColor;
      background:#fff;opacity:.85}
.conf .d{letter-spacing:1px;font-size:9px;position:relative;top:-1px}
.creason{font-size:12.5px;color:#6b7280;margin-top:4px}
.idx .cf{font-size:9px;letter-spacing:1px;color:#9aa1aa;flex:0 0 auto}

.lbl{font-size:11px;letter-spacing:.7px;text-transform:uppercase;color:#78818d;
     margin:13px 0 5px;display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.lbl .path{text-transform:none;letter-spacing:0;font-size:12px}

.src{background:#fffdf7;border:1px solid #e6e2d6;border-radius:6px;overflow:hidden}
.src table{border-collapse:collapse;width:100%}
.src td{padding:2px 0;vertical-align:top}
.src td.g{width:46px;text-align:right;padding-right:11px;color:#b3aa95;
          font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;
          user-select:none;background:#faf7ee;border-right:1px solid #eee7d8}
.src td.t{padding:2px 12px;font-family:ui-monospace,Menlo,Consolas,monospace;
          font-size:12.5px;white-space:pre-wrap;word-break:break-word;color:#3a3226}

.find{display:flex;align-items:stretch;margin-top:7px;border:1px solid #dde1e6;
      border-radius:6px;overflow:hidden;background:#fff}
.find .q{flex:1;padding:7px 11px;font-family:ui-monospace,Menlo,Consolas,monospace;
         font-size:12px;color:#414a55;white-space:nowrap;overflow:hidden;
         text-overflow:ellipsis}
.find button{border:0;border-left:1px solid #dde1e6;background:#f4f6f8;
             padding:0 14px;cursor:pointer;font-size:12px;font-weight:600;
             color:#3d5a99;white-space:nowrap}
.find button:hover{background:#e9edf2}
.find button.done{color:#1e6b3a}

.why{font-size:14px}
.ev{background:#f7f8fa;border:1px solid #e6e9ed;border-radius:6px;
    padding:9px 12px;font-size:12.5px}
.ev a{font-family:ui-monospace,Menlo,Consolas,monospace}
pre{margin:6px 0 0;white-space:pre-wrap;font-family:ui-monospace,Menlo,Consolas,monospace;
    font-size:12.5px;color:#1f2933}
details summary{cursor:pointer;color:#5c6773;font-size:13.5px;padding:6px 0;user-select:none}
.totop{position:fixed;right:20px;bottom:18px;background:#fff;border:1px solid #dde1e6;
       border-radius:20px;padding:7px 15px;font-size:12.5px;text-decoration:none;
       color:#3d5a99;box-shadow:0 1px 4px #0001}
"""

JS = """
function cp(btn, text){
  navigator.clipboard.writeText(text).then(function(){
    var o = btn.textContent; btn.textContent='copied'; btn.classList.add('done');
    setTimeout(function(){ btn.textContent=o; btn.classList.remove('done'); }, 1400);
  });
}
"""

REVISION = None
_DOC_CACHE = {}


def doc_lines(docs_root, page, start, end):
    """Read exact lines from the markdown file. Never trust a stored quote."""
    key = (docs_root, page)
    if key not in _DOC_CACHE:
        try:
            _DOC_CACHE[key] = (
                (Path(docs_root) / page).read_text(encoding="utf-8").splitlines()
            )
        except Exception:
            _DOC_CACHE[key] = None
    lines = _DOC_CACHE[key]
    if lines is None:
        return None
    start = max(1, start)
    end = min(len(lines), end or start)
    return [(n, lines[n - 1]) for n in range(start, end + 1)]


def search_key(rows):
    """The one line to paste into a find box to land exactly on this claim."""
    for _, text in rows or []:
        t = text.strip()
        if len(t) > 12:
            return t
    return rows[0][1].strip() if rows else ""


def render_claim(r, docs_root):
    label, colour, bg, _ = META[r["verdict"]]
    start, end = r["line"], r.get("end_line") or r["line"]
    span = str(start) if start == end else f"{start}-{end}"
    page = r.get("page", "")
    anchor = f"#L{start}" + (f"-L{end}" if end != start else "")
    rows = doc_lines(docs_root, page, start, end)

    conf = r.get("confidence", "HIGH")
    dots, ccol = CONF.get(conf, CONF["HIGH"])

    p = [
        f'<div class="claim" id="{r["id"]}" '
        f'style="border-left-color:{colour};background:{bg}">',
        '<div class="hd">',
        f'<div class="text">{html.escape(r["text"])}</div>',
        '<span class="hdr">',
        f'<span class="badge" style="background:{colour}">{label}</span>',
        f'<span class="conf" style="color:{ccol}" '
        f'title="{html.escape(r.get("confidence_reason", ""))}">'
        f'<span class="d">{dots}</span> {conf}</span>',
        "</span></div>",
    ]

    p.append(
        '<div class="lbl">What the page says'
        f'<a class="path mono" href="{DOC_REPO}{page}{anchor}">'
        f"{html.escape(page)}:{span} &nearr;</a></div>"
    )

    if rows:
        cells = "".join(
            f'<tr><td class="g">{n}</td>'
            f'<td class="t">{html.escape(t) if t.strip() else "&nbsp;"}</td></tr>'
            for n, t in rows
        )
        p.append(f'<div class="src"><table>{cells}</table></div>')
        key = search_key(rows)
        js_arg = html.escape(key.replace("\\", "\\\\").replace("'", "\\'"))
        p.append(
            '<div class="find">'
            f'<div class="q" title="{html.escape(key)}">{html.escape(key)}</div>'
            f"<button onclick=\"cp(this,'{js_arg}')\">copy to search</button>"
            "</div>"
        )
    else:
        p.append(
            '<div class="src"><table><tr><td class="t">'
            "(could not read the source file)</td></tr></table></div>"
        )

    p.append('<div class="lbl">Verdict</div>')
    note = f" {html.escape(r['note'])}" if r.get("note") else ""
    p.append(f'<div class="why"><b style="color:{colour}">{label}.</b>{note}</div>')
    if r.get("confidence_reason"):
        p.append(
            f'<div class="creason"><b style="color:{ccol}">Confidence {conf}</b> '
            f"&mdash; {html.escape(r['confidence_reason'])}</div>"
        )

    ev = r.get("evidence")
    if ev:
        p.append('<div class="lbl">Evidence in the source of truth</div>')
        base = CODE_REPO.format(rev=REVISION or "main")
        link = f"{base}{ev['file']}" + (f"#L{ev['line']}" if ev["line"] else "")
        p.append(
            f'<div class="ev"><a href="{link}">{html.escape(ev["file"])}'
            f"{':' + str(ev['line']) if ev['line'] else ''} &nearr;</a>"
        )
        detail = ev.get("detail") or ""
        if detail:
            if len(detail) > 200 or "\n" in detail:
                p.append(
                    "<details><summary>show code</summary>"
                    f"<pre>{html.escape(detail)}</pre></details>"
                )
            else:
                p.append(f"<pre>{html.escape(detail)}</pre>")
        p.append("</div>")

    p.append("</div>")
    return "\n".join(p)


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    data = json.loads(Path(sys.argv[1]).read_text())
    docs_root, out_path = sys.argv[2], sys.argv[3]
    global REVISION
    REVISION = data.get("revision")
    page = data["page"]
    results = [{**r, "page": page} for r in data["results"]]
    results.sort(key=lambda r: (ORDER.index(r["verdict"]), r["line"]))

    counts = {v: sum(1 for r in results if r["verdict"] == v) for v in ORDER}
    settled = counts["MATCH"] + counts["MISMATCH"]

    o = [
        "<!doctype html><meta charset=utf-8>",
        f"<title>Doc check — {html.escape(page)}</title>",
        f"<style>{CSS}</style><script>{JS}</script>",
        "<h1>Documentation check</h1>",
        f'<div class="sub"><code>{html.escape(page)}</code> checked against '
        f"<code>google/adk-python</code>"
        + (f' @ <code>{REVISION[:10]}</code>' if REVISION else "")
        + "  <span style='color:#8a929c'>&#183; evidence links are pinned to this commit</span></div>",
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

    cov = data.get("coverage") or {}
    val = data.get("validation") or {}
    bits = []
    if cov.get("lines_total"):
        bits.append(f"{cov['lines_total']} lines read "
                    f"({cov.get('lines_in_code', 0)} of them code)")
    if cov.get("python_fences_parsed") is not None:
        bits.append(f"{cov['python_fences_parsed']} python blocks parsed"
                    + (f", {cov['python_fences_unparseable']} could not be parsed"
                       if cov.get("python_fences_unparseable") else ""))
    if val.get("submitted"):
        bits.append(f"{val['submitted']} claims proposed, "
                    f"{val.get('rejected', 0)} discarded as unverifiable before checking")

    o.append(
        f'<div class="note"><b>{len(results)} claims checked. {settled} settled '
        f'automatically ({settled * 100 // max(len(results), 1)}%).</b> '
        "Every verdict comes from looking up the real code, not from asking a "
        "language model. The page wording shown below is read straight from the "
        "file, so it always matches what is really there."
        + ("<br><span style='color:#6b7280'>Coverage: " + " &middot; ".join(bits)
           + ". A clean report means everything above was looked at — not that "
             "nothing was looked at.</span>" if bits else "")
        + "</div>")

    o.append('<div class="idx">')
    for r in results:
        _, colour, _, _ = META[r["verdict"]]
        e = r.get("end_line") or r["line"]
        span = str(r["line"]) if e == r["line"] else f"{r['line']}-{e}"
        o.append(
            f'<a href="#{r["id"]}"><span class="dot" style="background:{colour}">'
            f"</span><span>{html.escape(r['text'])}</span>"
            f'<span class="cf" title="confidence: {r.get("confidence", "")}">'
            f"{CONF.get(r.get('confidence', 'HIGH'), CONF['HIGH'])[0]}</span>"
            f'<span class="ln">line {span}</span></a>'
        )
    o.append("</div>")

    for v in ORDER:
        rs = [r for r in results if r["verdict"] == v]
        if not rs:
            continue
        label, colour, _, blurb = META[v]
        o.append(
            f'<h2 id="s-{v}" style="color:{colour}">{label} &middot; {len(rs)}</h2>'
        )
        o.append(f'<p class="blurb">{blurb}</p>')
        body = "\n".join(render_claim(r, docs_root) for r in rs)
        if v in ("MATCH", "NOT_CHECKED"):
            o.append(f"<details><summary>show {len(rs)}</summary>{body}</details>")
        else:
            o.append(body)

    o.append('<a class="totop" href="#">back to top</a>')
    Path(out_path).write_text("\n".join(o))
    print(f"wrote {out_path}  ({len(results)} claims, {settled} settled)")


if __name__ == "__main__":
    main()
