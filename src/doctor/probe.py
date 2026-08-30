"""Settle a behavioural claim by RUNNING code, not by reading it.

Every finding we are most confident about was settled by execution: the
`sys.maxsize` boundary, the truthy-vs-`is not None` callback, `Event(route=)`.
Reading implementation left two judges answering "the provided source does not
show the execution logic" 149 times out of 150.

So: ask a model to write a small script that OBSERVES the behaviour, run it, and
feed the real output back as evidence. The model never states the verdict — it
writes an experiment. What settles the claim is what actually happened.

Safety: generated code runs in a subprocess with a timeout, and is refused if it
touches the filesystem, the network or the process table. This is a prototype
guard, not a sandbox — do not point it at untrusted documentation.

Usage: python3 probe.py  (self-test on a known-false claim)
"""

import os
import re
import subprocess
import tempfile
from pathlib import Path

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT")  # required
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
MODEL = os.environ.get("DOCTOR_PROBE_MODEL", "gemini-3.7-flash")
TIMEOUT_SEC = 45

# Refused outright rather than sandboxed. A probe needs none of these.
FORBIDDEN = [
    r"\bimport\s+(os|shutil|socket|subprocess|requests|urllib|httpx)\b",
    r"\bfrom\s+(os|shutil|socket|subprocess|requests|urllib|httpx)\b",
    r"\bopen\s*\(",
    r"\b__import__\b",
    r"\beval\s*\(",
    r"\bexec\s*\(",
    r"\brmtree\b",
    r"\bunlink\b",
    r"\bremove\s*\(",
]

PROMPT = """Write a short Python script that OBSERVES whether this documentation \
claim is true. Do not state a conclusion — just make the behaviour visible.

CLAIM: "{claim}"

CONTEXT FROM THE PAGE:
{context}

RELEVANT SOURCE:
{code}

The script runs against a real installation of `google-adk`. Requirements:
- Print lines starting with `OBSERVED:` showing what actually happens.
- Exercise the boundary the claim describes. If it says "stops on a truthy
  value", try a falsy non-None value such as `{{}}` and print whether execution
  continued. If it says "at or above N", try exactly N and N+1 separately.
- Wrap anything that may raise in try/except and print the exception type and
  message as an OBSERVED line — an exception is a result, not a failure.
- Use only `google.adk`, `google.genai`, `pydantic`, `asyncio`, `inspect`, `sys`
  and `typing`. No file, network or process access.
- No input required. Must finish in a few seconds.
- Prefer introspection (`model_fields`, `inspect.signature`) and direct calls
  over anything needing a live model.

Return ONLY the Python source. No prose, no code fences.
"""


def client():
    from google import genai

    return genai.Client(vertexai=True, project=PROJECT, location=LOCATION)


def is_safe(src):
    for pat in FORBIDDEN:
        m = re.search(pat, src)
        if m:
            return False, f"refused: probe used `{m.group(0).strip()}`"
    return True, ""


def write_probe(cl, claim_text, context, code):
    resp = cl.models.generate_content(
        model=MODEL,
        contents=PROMPT.format(
            claim=claim_text, context=context[:1500], code=(code or "")[:5000]
        ),
        config={
            "temperature": 0,
            "max_output_tokens": 4096,
            "thinking_config": {"thinking_budget": 0},
        },
    )
    src = re.sub(
        r"^```(?:python)?\s*|\s*```$", "", (resp.text or "").strip(), flags=re.S
    )
    return src


def run_probe(src, python_bin, cwd="."):
    ok, why = is_safe(src)
    if not ok:
        return {"ran": False, "reason": why}
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(src)
        path = f.name
    try:
        r = subprocess.run(
            [python_bin, path],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SEC,
            cwd=cwd,
        )
        observed = [
            line
            for line in (r.stdout or "").splitlines()
            if line.strip().startswith("OBSERVED:")
        ]
        return {
            "ran": True,
            "returncode": r.returncode,
            "observed": observed,
            "stdout": (r.stdout or "")[-2500:],
            "stderr": (r.stderr or "")[-1200:],
        }
    except subprocess.TimeoutExpired:
        return {"ran": False, "reason": f"probe timed out after {TIMEOUT_SEC}s"}
    except Exception as e:
        return {"ran": False, "reason": f"{type(e).__name__}: {e}"}
    finally:
        try:
            Path(path).unlink()
        except Exception:
            pass


def probe_evidence(cl, claim_text, context, code, python_bin):
    """Returns (evidence_text, detail) — evidence is None when nothing ran."""
    try:
        src = write_probe(cl, claim_text, context, code)
    except Exception as e:
        return None, {"ran": False, "reason": f"generation failed: {type(e).__name__}"}
    result = run_probe(src, python_bin)
    result["source"] = src
    if not result.get("ran") or not result.get("observed"):
        return None, result
    body = "\n".join(result["observed"][:25])
    return (
        f"--- OBSERVED BY RUNNING CODE ---\n{body}\n(exit code {result['returncode']})"
    ), result


if __name__ == "__main__":
    cl = client()
    claim = (
        "The before_/after_ agent, model and tool hooks stop only on a "
        "truthy value, so a callback returning an empty dict lets the next "
        "one run."
    )
    ev, detail = probe_evidence(
        cl,
        claim,
        "Callback chaining in ADK.",
        "adk/flows/llm_flows/functions.py handles tool callback dispatch.",
        "./.venv/bin/python",
    )
    print("--- generated probe ---")
    print((detail.get("source") or "")[:1400])
    print("\n--- result ---")
    if ev:
        print(ev)
    else:
        print("no observations:", detail.get("reason"))
        print((detail.get("stderr") or "")[:600])
