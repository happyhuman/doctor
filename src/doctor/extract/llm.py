"""The Claim Extractor — a model reads a page and says what it claims.

This is the only component with a model in it, and it is deliberately given the
smallest possible job: find the claims and say what each one is ABOUT. It never
decides whether a claim is true. The schema it returns has no verdict field, so
it cannot, even if the prompt were subverted.

Everything it produces goes through validate.py before anything trusts it —
models invent line numbers and name symbols that don't exist.

Usage: python3 extract_llm.py <page.md> <docs_root> <code_map.json> <out.json>
"""

import json
import os
import re
import sys
from pathlib import Path

MODEL = os.environ.get("DOCTOR_MODEL", "gemini-3.7-flash")
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT")  # required
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")

CHUNK_LINES = 55

PROMPT = """You are reading one page of developer documentation for the Google \
Agent Development Kit (ADK). List the factual claims it makes about the ADK \
Python API, so another system can check each against the real source code.

You do NOT decide whether a claim is true. Only say what is claimed.

WHAT MATTERS MOST. Prioritise claims that state a CONDITION or a CONSEQUENCE:
  - what causes something to stop, start, skip or repeat
  - what a particular return value or argument value does
  - what happens when something is absent, empty, null or zero
  - what the default is, and what happens if you do not override it
  - boundaries: "at or above N", "only when", "unless"
These are the claims most likely to be wrong, so never skip one to spend the
budget on trivia.

WHAT TO AVOID:
  - Do not restate a list as many near-identical claims. Four classes
    inheriting from one base class is not four claims; skip it.
  - Do not emit claims about imports or class inheritance unless the page makes
    a specific point of them.
  - Skip opinions, advice to the reader, and anything about other languages or
    third-party libraries.

COVERAGE: work through the WHOLE line range in order, from {lo} to {hi}. It is
better to return two good claims from the end of the range than ten from the
start. Before finishing, check you have considered the final lines.

Return a JSON array. Each element:
{{
  "line": <first line number of the sentence making the claim>,
  "end_line": <last line number>,
  "text": "<the claim as one short sentence>",
  "type": "<one of the types below>",
  "subject": {{...}},
  "asserts": {{...}},
  "importance": "high" | "medium" | "low",
  "code_hints": ["<real identifiers from the list below whose source would settle this>"]
}}

Types and their shapes:
- behavioral         subject {{"function": "fn"}} or {{"name": "X"}}
  Anything about run-time behaviour. Most of the valuable claims are this type.
- field_required     subject {{"class": "C", "field": "f"}}  asserts {{"required": true|false}}
- field_default      subject {{"class": "C", "field": "f"}}  asserts {{"default": "value"}}
- param_exists       subject {{"function": "fn", "param": "p"}}
- constructor_kwarg  subject {{"class": "C", "kwarg": "k"}}
- import_path        subject {{"name": "X", "module": "agents.llm_agent"}}
- symbol_exists      subject {{"name": "X"}}

Rules:
- Line numbers are shown at the start of each line. Use them exactly.
- Use the exact identifier the page uses when naming a subject.
- `importance` is high if a reader who believed a wrong version would write
  broken code.
- `code_hints` is the most useful field you produce for behavioural claims. Name
  the actual functions, methods or fields whose source code someone would read
  to settle the claim — for example a claim about "before tool callbacks" should
  hint `before_tool_callback` and `handle_function_calls_async`, not the prose
  phrase. Prefer names that appear in the identifier list. Two or three is ideal.

Identifiers that exist in the codebase, for reference when naming subjects:
{symbols}

Return ONLY the JSON array. No prose, no code fences.

--- PAGE {page}, LINES {lo}-{hi} ---
{body}
"""


def client():
    from google import genai

    return genai.Client(vertexai=True, project=PROJECT, location=LOCATION)


def chunks(lines, size=CHUNK_LINES):
    """Split on blank lines near the target size so a claim is not cut in half."""
    out, start = [], 0
    while start < len(lines):
        end = min(start + size, len(lines))
        if end < len(lines):
            back = end
            while back > start + size // 2 and lines[back - 1].strip():
                back -= 1
            if back > start + size // 2:
                end = back
        out.append((start + 1, end))
        start = end
    return out


def parse_json(text):
    """Parse the array, salvaging what we can if the model was cut off.

    A truncated response used to yield zero claims for a whole chunk, silently.
    Losing the tail is acceptable; losing the chunk is not.
    """
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.S)
    start = text.find("[")
    if start < 0:
        return []
    body = text[start:]
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    # Walk the array and keep every complete top-level object.
    out, depth, obj_start, in_str, esc = [], 0, None, False, False
    for i, ch in enumerate(body):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                obj_start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and obj_start is not None:
                try:
                    out.append(json.loads(body[obj_start:i + 1]))
                except json.JSONDecodeError:
                    pass
                obj_start = None
    return out


def extract(page_rel, docs_root, code_map, verbose=True):
    lines = (Path(docs_root) / page_rel).read_text(encoding="utf-8").splitlines()

    names = sorted({s["name"] for s in code_map["symbols"] if s["kind"] == "class"})[
        :900
    ]
    symbols = ", ".join(names)

    cl = client()
    claims, n, calls = [], 0, 0

    for lo, hi in chunks(lines):
        body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(lo, hi + 1))
        prompt = PROMPT.format(symbols=symbols, page=page_rel, lo=lo, hi=hi, body=body)
        try:
            resp = cl.models.generate_content(
                model=MODEL,
                contents=prompt,
                config={"temperature": 0, "max_output_tokens": 8192},
            )
            calls += 1
            got = parse_json(resp.text or "")
        except Exception as e:
            if verbose:
                print(f"    chunk {lo}-{hi}: {type(e).__name__} {str(e)[:70]}")
            continue
        for c in got:
            if not isinstance(c, dict) or "line" not in c:
                continue
            n += 1
            c.setdefault("end_line", c["line"])
            c.setdefault("language", "python")
            c.setdefault("source", "adk-python")
            c["id"] = f"m{n:03d}"
            c["extractor"] = f"llm:{MODEL}"
            claims.append(c)
        if verbose:
            print(f"    lines {lo:4}-{hi:4}: {len(got)} claims")

    return {
        "page": page_rel,
        "extracted_by": f"llm:{MODEL}",
        "coverage": {
            "lines_total": len(lines),
            "model_calls": calls,
            "claims_raw": len(claims),
        },
        "claims": claims,
    }


def main():
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(2)
    code_map = json.loads(Path(sys.argv[3]).read_text())
    out = extract(sys.argv[1], sys.argv[2], code_map)
    Path(sys.argv[4]).write_text(json.dumps(out, indent=1))
    kinds = {}
    for c in out["claims"]:
        kinds[c.get("type", "?")] = kinds.get(c.get("type", "?"), 0) + 1
    print(
        f"  {out['page']}: {len(out['claims'])} claims "
        f"({out['coverage']['model_calls']} model calls)"
    )
    for k, v in sorted(kinds.items(), key=lambda x: -x[1]):
        print(f"    {k:20} {v}")


if __name__ == "__main__":
    main()
