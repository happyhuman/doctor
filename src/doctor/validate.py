"""The Validator — nothing from an extractor is trusted until it survives this.

Extractors get things wrong. A model invents line numbers and paraphrases text
as though quoting it; a pattern extractor infers a subject class from context
and can infer the wrong one. Either way the failure looks identical downstream:
a confident verdict about something that was never claimed.

So every claim is checked back against the real file and the real code map
before the checker sees it. A claim that fails is DROPPED, not reported.

The rejection log is kept, because the rejection rate measures extractor quality
on every run without anyone labelling anything.

Usage: python3 validate.py <claims.json> <docs_root> <code_map.json> <out.json>
"""

import json
import sys
from pathlib import Path

CLAIM_TYPES = {
    "symbol_exists": (("name",), ()),
    "field_required": (("class", "field"), ("required",)),
    "field_default": (("class", "field"), ("default",)),
    "param_exists": (("function", "param"), ()),
    "constructor_kwarg": (("class", "kwarg"), ()),
    "import_path": (("name", "module"), ()),
    "behavioral": ((), ()),
    # a defect in the code the page shows, not in the prose around it
    "snippet_await": (("function",), ()),
}

LANGUAGES = {"python", "java", "kotlin", "go", "typescript"}

MAX_SPAN = 60  # a "claim" longer than this is really a section


class Index:
    def __init__(self, code_map):
        self.classes, self.names = set(), set()
        for s in code_map["symbols"]:
            self.names.add(s["name"])
            if s["kind"] == "class":
                self.classes.add(s["name"])
        for a in code_map.get("aliases", []):
            self.names.add(a["alias"])
            self.classes.add(a["alias"])
        for r in code_map.get("reexports", []):
            self.names.add(r["name"])


def validate(claims, page_lines, index):
    accepted, rejected = [], []

    def reject(c, reason):
        rejected.append(
            {
                "id": c.get("id"),
                "type": c.get("type"),
                "line": c.get("line"),
                "reason": reason,
                "text": c.get("text", "")[:90],
            }
        )

    for c in claims:
        ctype = c.get("type")
        if ctype not in CLAIM_TYPES:
            reject(c, f"unknown claim type `{ctype}`")
            continue

        # --- position is real -------------------------------------------------
        line = c.get("line")
        end = c.get("end_line") or line
        if not isinstance(line, int) or not 1 <= line <= len(page_lines):
            reject(c, f"line {line} does not exist (file has {len(page_lines)})")
            continue
        if not isinstance(end, int) or end < line or end > len(page_lines):
            reject(c, f"end_line {end} is not a valid range from {line}")
            continue
        if end - line > MAX_SPAN:
            reject(c, f"span of {end - line + 1} lines is a section, not a claim")
            continue
        if not any(page_lines[n - 1].strip() for n in range(line, end + 1)):
            reject(c, "the cited lines are blank")
            continue

        # --- the shape the type promises -------------------------------------
        need_subject, need_asserts = CLAIM_TYPES[ctype]
        subject = c.get("subject") or {}
        missing = [k for k in need_subject if not subject.get(k)]
        if missing:
            reject(c, f"subject is missing {missing} for type `{ctype}`")
            continue
        asserts = c.get("asserts") or {}
        missing_a = [k for k in need_asserts if k not in asserts]
        if missing_a:
            reject(c, f"asserts is missing {missing_a} for type `{ctype}`")
            continue

        # --- the thing it talks about exists ---------------------------------
        # A claim about a class that isn't in the codebase is an extraction
        # failure, not a documentation error. Confusing those two is a rich
        # source of false positives, so it is caught here rather than downstream.
        cls = subject.get("class")
        if cls and cls not in index.classes:
            reject(c, f"`{cls}` is not a class in the code map")
            continue
        nm = subject.get("name")
        # Never reject a claim because the thing it names is absent, when
        # absence is exactly what the claim tests. Doing so silently suppressed
        # a real finding: `calendar_tool_set` no longer exists in adk-python —
        # that IS the bug — and the validator threw it away for that reason.
        # A behavioural claim often names its subject in prose rather than as a
        # symbol ("the before_/after_ hooks"). Rejecting those threw away the
        # single most valuable claim on the callbacks page. The judge does its
        # own symbol resolution from the claim text, so let them through.
        if nm and ctype in ("symbol_exists", "import_path", "behavioral"):
            pass  # the whole point of this claim is to test existence
        elif nm and nm not in index.names:
            reject(c, f"`{nm}` does not appear in the code map")
            continue
        fn = subject.get("function")
        if fn and fn not in index.names:
            reject(c, f"`{fn}` is not a function in the code map")
            continue

        lang = c.get("language")
        if lang and lang not in LANGUAGES:
            reject(c, f"unknown language `{lang}`")
            continue

        accepted.append(c)

    return accepted, rejected


def main():
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(2)
    doc = json.loads(Path(sys.argv[1]).read_text())
    docs_root, map_path, out_path = sys.argv[2], sys.argv[3], sys.argv[4]

    page_lines = (
        (Path(docs_root) / doc["page"]).read_text(encoding="utf-8").splitlines()
    )
    index = Index(json.loads(Path(map_path).read_text()))

    accepted, rejected = validate(doc["claims"], page_lines, index)

    total = len(doc["claims"])
    rate = (len(rejected) / total * 100) if total else 0.0
    out = {
        **doc,
        "claims": accepted,
        "validation": {
            "submitted": total,
            "accepted": len(accepted),
            "rejected": len(rejected),
            "rejection_rate_pct": round(rate, 1),
            "rejections": rejected,
        },
    }
    Path(out_path).write_text(json.dumps(out, indent=1))

    print(
        f"{doc['page']}: {total} submitted -> {len(accepted)} accepted, "
        f"{len(rejected)} rejected ({rate:.1f}%)"
    )
    grouped = {}
    for r in rejected:
        key = r["reason"].split("`")[0].strip() or r["reason"]
        grouped[key] = grouped.get(key, 0) + 1
    for k, v in sorted(grouped.items(), key=lambda x: -x[1])[:6]:
        print(f"    {v:3}  {k}")


if __name__ == "__main__":
    main()
