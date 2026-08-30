"""The two-model judge — for claims no lookup can settle.

Behavioural claims ("stops on a truthy value", "raises at or above N") cannot be
answered by reading a field declaration. So the checker hands them here with the
relevant source attached, and two models read the code and say whether it
matches.

Two rules make this different from asking a model whether a doc is right:

1. **The model only ever sees CODE as evidence.** It is not asked to recall how
   ADK works; it is asked whether these specific lines match this sentence.
   Self-correction without an external reference is known to make things worse;
   with one, it helps.

2. **Two different model families, and disagreement is not resolved.** Same-model
   resampling mostly reproduces the same mistake. When the two disagree, neither
   wins — the claim goes to a human, which is the honest answer.

Usage: python3 judge.py <results.json> <code_map.json> <src_root> <out.json>
"""

import json
import os
import re
import sys
from pathlib import Path

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT")  # required
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")

# Two different families would be ideal (Gemini + Claude). Only Vertex Gemini is
# reachable from this machine, so this runs two DIFFERENT Gemini generations —
# weaker than cross-family, and the report says so rather than pretending.
MODELS = os.environ.get("DOCTOR_JUDGES", "gemini-3.7-flash,gemini-3.5-flash").split(
    ","
)

PROMPT = """You are checking one sentence from documentation against the source \
code it describes.

THE CLAIM (from {page} line {line}):
  "{claim}"

THE PAGE SAYS:
{doc_context}

THE RELEVANT SOURCE CODE:
{code}

Decide whether the source code SUPPORTS or CONTRADICTS the claim.

Rules:
- Judge only from the code shown. If the code shown is not enough to decide,
  answer UNCLEAR. Do not rely on general knowledge of this library.
- A claim is CONTRADICTED only if the code clearly does something different
  from what the sentence says. Wording differences are not contradictions.
- Pay attention to exact conditions: `is not None` is not the same as truthiness,
  `==` is not the same as `>=`, and an empty dict is falsy but not None.

Answer as JSON only:
{{"verdict": "SUPPORTED" | "CONTRADICTED" | "UNCLEAR",
  "why": "<one sentence, citing the specific line or expression>"}}
"""


def client():
    from google import genai

    return genai.Client(vertexai=True, project=PROJECT, location=LOCATION)


def find_usages(identifier, src_root, max_sites=3, window=30):
    """Find where an identifier is USED, ranked by where it is concentrated.

    Ranking matters as much as finding: taking the first three files in
    directory order returned `cli/dev_server.py` for a claim about callback
    dispatch. Files mentioning an identifier many times are where its behaviour
    lives, so rank by count and prefer a site sitting next to a branch.
    """
    if not identifier or len(identifier) < 8:
        return []
    root = Path(src_root)
    scored = []
    for path in root.rglob("*.py"):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        hits = [n for n, ln in enumerate(lines)
                if identifier in ln
                and not re.match(rf"\s*(def|class)\s+{re.escape(identifier)}\b", ln)
                and not ln.strip().startswith("#")]
        if not hits:
            continue
        best = hits[0]
        for n in hits:
            near = "\n".join(lines[max(0, n - 3):n + 6])
            if re.search(r"\b(if|return|raise|break|continue)\b", near):
                best = n
                break
        scored.append((len(hits), path, best, lines))

    out = []
    for _, path, n, lines in sorted(scored, key=lambda x: -x[0])[:max_sites]:
        lo, hi = max(0, n - window // 3), min(len(lines), n + window)
        out.append((f"{path.relative_to(root.parent)}:{n + 1}",
                    "\n".join(lines[lo:hi])))
    return out


def find_tests(identifier, tests_root, max_sites=2, window=34):
    """Test functions that exercise an identifier.

    A test is an executable assertion about behaviour — which is exactly what a
    behavioural claim is. adk-python has 10,725 of them. Where implementation
    code left both judges answering "the provided source does not show the
    execution logic", an assertion usually says outright what the behaviour is.
    """
    if not identifier or len(identifier) < 8:
        return []
    root = Path(tests_root)
    if not root.exists():
        return []
    scored = []
    for path in root.rglob("test_*.py"):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        hits = [n for n, ln in enumerate(lines) if identifier in ln]
        if not hits:
            continue
        # prefer a hit inside a test that also asserts something
        best = hits[0]
        for n in hits:
            if any("assert" in x for x in lines[max(0, n - 12):n + 12]):
                best = n
                break
        # widen to the enclosing test function
        start = best
        while start > 0 and not re.match(r"\s*(async )?def test_", lines[start]):
            start -= 1
            if best - start > 60:
                start = best
                break
        # Raw mention count picks the wrong file: `test_bigquery_analytics_plugin`
        # mentions before_tool_callback 19 times, `test_tool_callbacks` 12 — but
        # the second is the one testing the behaviour. Boost files whose NAME
        # shares words with the identifier.
        tokens = [t for t in identifier.split("_") if len(t) > 3]
        name = path.stem
        relevance = sum(3 for t in tokens if t in name)
        scored.append((len(hits) + relevance * 4, path, start, lines))

    out = []
    for _, path, n, lines in sorted(scored, key=lambda x: -x[0])[:max_sites]:
        out.append((f"{path.name}:{n + 1}",
                    "\n".join(lines[n:min(len(lines), n + window)])))
    return out


def gather_code(cm_symbols, subject, src_root, max_chars=6000, claim_text="",
                hints=None, behavioral=False, page_context="",
                tests_root=None):
    """Collect the source a human would read to settle this claim.

    Three sources of candidate identifiers, because none alone is enough:
      * the structured subject, when the extractor produced one;
      * `code_hints` — the extractor naming what would settle it;
      * identifiers mined from the claim text, backticked or bare snake_case,
        because models write `before_tool_callbacks` as prose.

    Declarations first, then CALL SITES for behavioural claims. Behaviour is
    decided where a thing is used, not where it is declared: handed the
    `BaseAgent` class body for a claim about callback dispatch, both judges
    correctly said UNCLEAR.
    """
    candidates = []
    for key in ("function", "name", "class"):
        v = (subject or {}).get(key)
        if v:
            candidates.append(v)
    candidates.extend(hints or [])
    candidates.extend(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", claim_text or ""))
    # Identifiers from the surrounding PAGE, not just the sentence. Asked what
    # would settle a claim about callback dispatch, the model offers class names
    # — but the page itself names `before_tool_callback` seventeen lines above.
    # The document is a better source of candidate symbols than the model is.
    candidates.extend(re.findall(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`",
                                 page_context or ""))
    for ident in re.findall(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+){1,})\b", claim_text or ""):
        candidates.append(ident)
        if ident.endswith("s"):
            candidates.append(ident[:-1])
    if not candidates:
        return None, []

    out, files = [], []

    # For a behavioural claim, CALL SITES come first and declarations are capped.
    # Otherwise three class bodies fill the evidence budget and the judge sees
    # only field declarations — both models then correctly answer UNCLEAR, and
    # a real contradiction is scored as "cannot tell".
    max_decls = 1 if behavioral else 3
    if behavioral:
        for target in sorted(dict.fromkeys(candidates), key=len, reverse=True)[:5]:
            for loc, body in find_usages(target, src_root, max_sites=2):
                if loc in files:
                    continue
                out.append(f"--- {loc} (use of `{target}`) ---\n{body}")
                files.append(loc)
            if len(files) >= 4:
                break

    # Tests first for behavioural claims: an assertion states the behaviour
    # directly, where implementation code often does not.
    if behavioral and tests_root:
        for target in sorted(dict.fromkeys(candidates), key=len, reverse=True)[:4]:
            for loc, body in find_tests(target, tests_root):
                if loc in files:
                    continue
                out.append(f"--- TEST {loc} (exercises `{target}`) ---\n{body}")
                files.append(loc)
            if len([f for f in files if f.startswith("test_")]) >= 2:
                break

    # 1. declarations
    for target in dict.fromkeys(candidates):
        hits = [s for s in cm_symbols if s["name"] == target]
        if not hits or len(hits) > 4:
            continue
        for s in hits[:2]:
            src = s.get("source")
            if not src:
                try:
                    lines = (Path(src_root).parent / s["file"]).read_text(
                        encoding="utf-8").splitlines()
                    src = "\n".join(lines[max(0, s["line"] - 1):s["line"] + 59])
                except Exception:
                    continue
            loc = f"{s['file']}:{s['line']}"
            if loc in files:
                continue
            out.append(f"--- {loc} ---\n{src}")
            files.append(loc)
        if len([f for f in files if "(use of" not in f]) >= max_decls:
            break

    text = "\n\n".join(out)[:max_chars]
    return (text or None), files


def parse(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def judge_one(cl, claim, page, doc_context, code):
    prompt = PROMPT.format(
        page=page,
        line=claim["line"],
        claim=claim["text"],
        doc_context=doc_context,
        code=code,
    )
    votes = {}
    for model in MODELS:
        try:
            r = cl.models.generate_content(
                model=model,
                contents=prompt,
                config={
                    "temperature": 0,
                    "max_output_tokens": 2048,
                    "thinking_config": {"thinking_budget": 0},
                },
            )
            got = parse(r.text) or {}
            votes[model] = {
                "verdict": got.get("verdict", "UNCLEAR"),
                "why": got.get("why", ""),
            }
        except Exception as e:
            votes[model] = {"verdict": "ERROR", "why": f"{type(e).__name__}"}
    return votes


def settle(votes):
    """Agreement decides. Disagreement goes to a human — never a tiebreak."""
    verdicts = [v["verdict"] for v in votes.values()]
    if "ERROR" in verdicts or "UNCLEAR" in verdicts:
        return "UNRESOLVED", "at least one judge could not decide"
    if len(set(verdicts)) == 1:
        v = verdicts[0]
        return (
            "MISMATCH" if v == "CONTRADICTED" else "MATCH",
            f"both judges said {v.lower()}",
        )
    return "UNRESOLVED", (
        "the two judges disagreed — "
        + "; ".join(f"{m.split('-')[1]}:{v['verdict']}" for m, v in votes.items())
    )


def main():
    results_path, map_path, src_root, out_path = sys.argv[1:5]
    data = json.loads(Path(results_path).read_text())
    cm = json.loads(Path(map_path).read_text())
    page_lines = None
    docs_root = os.environ.get("DOCTOR_DOCS_ROOT", "repos/adk-docs")
    try:
        page_lines = (Path(docs_root) / data["page"]).read_text().splitlines()
    except Exception:
        pass

    cl = client()
    judged = 0
    for r in data["results"]:
        if r["verdict"] != "UNRESOLVED" or r.get("type") != "behavioral":
            continue
        ctx, section = "", ""
        if page_lines:
            lo = max(0, r["line"] - 3)
            hi = min(len(page_lines), (r.get("end_line") or r["line"]) + 2)
            ctx = "\n".join(page_lines[lo:hi])
            # a wider window purely for mining candidate identifiers
            section = "\n".join(page_lines[max(0, r["line"] - 40):
                                           min(len(page_lines), r["line"] + 20)])

        code, files = gather_code(cm["symbols"], r.get("subject"), src_root,
                                  claim_text=r.get("text", ""),
                                  hints=r.get("code_hints"),
                                  behavioral=r.get("type") == "behavioral",
                                  page_context=section)
        if not code:
            r["judge"] = {"skipped": "no unambiguous source found"}
            continue
        votes = judge_one(cl, r, data["page"], ctx, code)
        verdict, why = settle(votes)
        r["verdict"] = verdict
        r["note"] = why + (f" | evidence: {', '.join(files)}" if files else "")
        r["judge"] = votes
        r["confidence"] = (
            "MEDIUM" if verdict in ("MATCH", "MISMATCH") else r["confidence"]
        )
        r["confidence_reason"] = (
            "settled by two models agreeing, not by a lookup — never higher than MEDIUM"
        )
        judged += 1
        print(f"  L{r['line']:4} {verdict:11} {r['text'][:62]}")

    Path(out_path).write_text(json.dumps(data, indent=1))
    tally = {}
    for r in data["results"]:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    print(f"\njudged {judged} behavioural claims")
    for k, v in sorted(tally.items()):
        print(f"  {k:14} {v}")


if __name__ == "__main__":
    main()
