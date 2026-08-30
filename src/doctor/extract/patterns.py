"""Deterministic claim extractor.

Doctor's design says a model reads a page and produces claims. That component
needs model access we don't have yet. But a large share of the checkable claims
in ADK's docs live in highly regular structures — import lines, constructor
calls, parameter bullets — and those need no model at all.

Measured over adk-docs: 147 of 241 pages contain `from google.adk…` imports,
700 import lines, 338 constructor calls with keyword arguments. So this covers
real ground rather than a toy slice, and it lets the whole pipeline run
end-to-end today.

This is not a replacement for the LLM extractor. It is the cheap first pass:
deterministic patterns here, prose left for the model. Everything it emits uses
the same claim schema, so downstream components cannot tell the difference.

Usage: python3 extract_patterns.py <page.md> <docs_root> <out.json>
"""

import ast
import json
import re
import sys
import textwrap
from pathlib import Path

# `=== "Python"` opens a language tab in mkdocs-material.
TAB = re.compile(r'^(\s*)===\s+"([^"]+)"')
FENCE = re.compile(r"^(\s*)```+\s*([A-Za-z0-9_+-]*)")
IMPORT = re.compile(
    r"^\s*from\s+(google\.adk[A-Za-z0-9_.]*)\s+import\s+([A-Za-z_][A-Za-z0-9_,\s]*)"
)
# `- **`name` (Required):** …` and friends
# The leading "- " is optional: llm-agents.md:654 starts a parameter bullet
# with bare bold text, and requiring the dash silently dropped it. Missing
# one bullet in eleven is the recall gap that makes a clean report meaningless.
BULLET = re.compile(
    r"^\s*(?:[-*]\s+)?\*\*`([A-Za-z_][A-Za-z0-9_]*)`\s*\((Required|Optional)([^)]*)\)"
)
DEFAULT_IN_BULLET = re.compile(r"Default:\s*`([^`]*)`")
# `LlmAgent(name=…, model=…)` — a constructor call with keyword arguments
CTOR = re.compile(r"\b([A-Z][A-Za-z0-9_]*)\s*\(")
KWARG = re.compile(r"([a-z_][a-z0-9_]*)\s*=")

TAB_TO_LANG = {
    "python": "python",
    "py": "python",
    "java": "java",
    "kotlin": "kotlin",
    "kt": "kotlin",
    "go": "go",
    "golang": "go",
    "typescript": "typescript",
    "ts": "typescript",
    "javascript": "typescript",
}

LANG_TO_SOURCE = {
    "python": "adk-python",
    "java": "adk-java",
    "kotlin": "adk-kotlin",
    "go": "adk-go",
    "typescript": "adk-typescript",
}


def scan_context(lines):
    """For each line, which language tab and which fence language it sits in.

    A claim inside a Python tab is a Python claim. A claim in shared prose
    applies to every language the page documents — which is exactly the case
    that made `model (Required)` right for Kotlin and wrong for Python.
    """
    tab_lang = [None] * len(lines)
    fence_lang = [None] * len(lines)

    cur_tab = None
    fence, fence_indent = None, None

    for i, ln in enumerate(lines):
        f = FENCE.match(ln)
        if f:
            indent, lang = len(f.group(1)), f.group(2).lower()
            if fence is None:
                fence, fence_indent = (lang or "text"), indent
                fence_lang[i] = fence
                continue
            if indent == fence_indent:
                fence_lang[i] = fence
                fence = None
                continue

        if fence is not None:
            fence_lang[i] = fence
        else:
            t = TAB.match(ln)
            if t:
                cur_tab = TAB_TO_LANG.get(t.group(2).strip().lower())
            elif cur_tab and ln.strip() and not ln.startswith((" ", "\t")):
                cur_tab = None  # dedented out of the tab block

        tab_lang[i] = cur_tab

    return tab_lang, fence_lang


def page_languages(lines):
    """Which languages does this page document at all?"""
    found = set()
    for ln in lines:
        t = TAB.match(ln)
        if t:
            lang = TAB_TO_LANG.get(t.group(2).strip().lower())
            if lang:
                found.add(lang)
        f = FENCE.match(ln)
        if f:
            lang = TAB_TO_LANG.get((f.group(2) or "").lower())
            if lang:
                found.add(lang)
    return sorted(found) or ["python"]


def dominant_class(lines, fence_lang):
    """The class a page is mostly about, used to attach bare parameter bullets.

    A bullet saying "`model` (Required)" does not name its class. On a page whose
    Python examples construct LlmAgent twenty times, LlmAgent is the honest guess
    — and the Validator checks the guess before anything relies on it.
    """
    counts = {}
    for i, ln in enumerate(lines):
        if fence_lang[i] not in ("python", "py"):
            continue
        for m in CTOR.finditer(ln):
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: kv[1])[0]


def python_fences(lines, fence_lang=None):
    """Contiguous python code fences as (first_content_line, source).

    Scans fence markers directly rather than reusing the per-line language map,
    because that map also tags the ``` delimiters themselves — including them in
    the source makes every fence a syntax error.
    """
    out = []
    open_at, open_indent, body = None, None, []
    for i, ln in enumerate(lines):
        m = FENCE.match(ln)
        if m:
            indent, lang = len(m.group(1)), (m.group(2) or "").lower()
            if open_at is None:
                if lang in ("python", "py"):
                    open_at, open_indent, body = i + 2, indent, []
                else:
                    open_at, open_indent, body = None, indent, []
                    open_at = -1          # a fence we are inside but ignoring
                continue
            if indent == open_indent:     # closing delimiter
                if open_at not in (None, -1) and body:
                    out.append((open_at, "\n".join(body)))
                open_at, open_indent, body = None, None, []
                continue
        if open_at not in (None, -1):
            body.append(ln)
    if open_at not in (None, -1) and body:
        out.append((open_at, "\n".join(body)))
    return out


def constructor_calls(lines, fence_lang):
    """Real constructor calls and THEIR OWN keyword arguments, via the parser.

    A regex over `Event(author=x, actions=EventActions(escalate=y))` attributes
    `escalate` to `Event`, which is wrong and produced confident false
    mismatches. Parsing gives each call its own keywords.

    Doc snippets are often fragments, so a fence that will not parse is skipped
    and counted rather than guessed at.
    """
    calls, parsed, skipped = [], 0, 0
    for start, src in python_fences(lines, fence_lang):
        src = textwrap.dedent(src)
        try:
            tree = ast.parse(src)
            parsed += 1
        except SyntaxError:
            skipped += 1
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if not name or not name[0].isupper():
                continue
            for kw in node.keywords:
                if kw.arg:
                    calls.append((start + node.lineno - 1, name, kw.arg))
    return calls, parsed, skipped


def extract(page_rel, docs_root, code_map=None):
    path = Path(docs_root) / page_rel
    lines = path.read_text(encoding="utf-8").splitlines()
    tab_lang, fence_lang = scan_context(lines)
    langs = page_languages(lines)
    main_class = dominant_class(lines, fence_lang)

    claims, n = [], 0

    def add(**kw):
        nonlocal n
        n += 1
        kw.setdefault("end_line", kw["line"])
        claims.append({"id": f"p{n:03d}", "extractor": "pattern", **kw})

    for i, ln in enumerate(lines):
        lineno = i + 1
        in_fence = fence_lang[i] is not None

        # --- imports -------------------------------------------------------
        m = IMPORT.match(ln)
        if m and in_fence:
            module = m.group(1).replace("google.adk", "").lstrip(".") or "__init__"
            for name in (x.strip() for x in m.group(2).split(",")):
                if not name or not name.isidentifier():
                    continue
                add(
                    line=lineno,
                    text=f"`{name}` can be imported from `{m.group(1)}`.",
                    type="import_path",
                    subject={"name": name, "module": module},
                    language="python",
                    source="adk-python",
                    importance="high",
                )
            continue

        # --- parameter bullets --------------------------------------------
        b = BULLET.match(ln)
        if b and not in_fence:
            field, word, rest = b.group(1), b.group(2), b.group(3)
            if main_class:
                end = lineno
                while (
                    end < len(lines)
                    and lines[end].startswith(("  ", "\t"))
                    and lines[end].strip()
                ):
                    end += 1
                d = DEFAULT_IN_BULLET.search(rest)
                if d:
                    add(
                        line=lineno,
                        end_line=end,
                        text=f"`{field}` defaults to `{d.group(1)}`.",
                        type="field_default",
                        subject={"class": main_class, "field": field},
                        asserts={"default": d.group(1)},
                        language="python",
                        source="adk-python",
                        importance="medium",
                        inferred_subject=True,
                    )
                add(
                    line=lineno,
                    end_line=end,
                    text=f"The `{field}` parameter is "
                    f"{'required' if word == 'Required' else 'optional'}.",
                    type="field_required",
                    subject={"class": main_class, "field": field},
                    asserts={"required": word == "Required"},
                    language="python",
                    source="adk-python",
                    importance="high" if word == "Required" else "medium",
                    inferred_subject=True,
                    applies_to_languages=langs if len(langs) > 1 else None,
                )
            continue


    ctor_calls, fences_parsed, fences_skipped = constructor_calls(lines, fence_lang)
    for lineno, cls, kw in ctor_calls:
        add(line=min(lineno, len(lines)),
            text=f"`{cls}` accepts a `{kw}` argument.",
            type="constructor_kwarg",
            subject={"class": cls, "kwarg": kw},
            language="python", source="adk-python",
            importance="medium")

    # Snippet-level defects: the code in the page, not the prose about it.
    if code_map is not None:
        from doctor.snippets import find_unawaited
        snip, snip_stats = find_unawaited(lines, code_map)
        for c in snip:
            n += 1
            claims.append({"id": f"p{n:03d}", **c})
    else:
        snip_stats = {}

    # de-duplicate identical claims, keeping the first occurrence and counting
    seen, unique = {}, []
    for c in claims:
        key = (
            c["type"],
            json.dumps(c["subject"], sort_keys=True),
            json.dumps(c.get("asserts"), sort_keys=True),
        )
        if key in seen:
            seen[key]["occurrences"].append(c["line"])
            continue
        c["occurrences"] = [c["line"]]
        seen[key] = c
        unique.append(c)

    code_lines = sum(1 for f in fence_lang if f is not None)
    return {
        "page": page_rel,
        "extracted_by": "pattern (deterministic, no model)",
        "page_languages": langs,
        "dominant_class": main_class,
        "coverage": {
            "lines_total": len(lines),
            "lines_in_code": code_lines,
            "lines_prose": len(lines) - code_lines,
            "python_fences_parsed": fences_parsed,
            "python_fences_unparseable": fences_skipped,
            **snip_stats,
            "claims_raw": len(claims),
            "claims_unique": len(unique),
        },
        "claims": unique,
    }


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    out = extract(sys.argv[1], sys.argv[2])
    Path(sys.argv[3]).write_text(json.dumps(out, indent=1))
    c = out["coverage"]
    kinds = {}
    for cl in out["claims"]:
        kinds[cl["type"]] = kinds.get(cl["type"], 0) + 1
    print(f"{out['page']}")
    print(
        f"  languages   {out['page_languages']}  dominant class: {out['dominant_class']}"
    )
    print(f"  lines       {c['lines_total']} ({c['lines_in_code']} in code)")
    print(f"  claims      {c['claims_unique']} unique of {c['claims_raw']} raw")
    for k, v in sorted(kinds.items(), key=lambda x: -x[1]):
        print(f"    {k:22} {v}")


if __name__ == "__main__":
    main()
