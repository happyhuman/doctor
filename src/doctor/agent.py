"""Doctor as an ADK agent.

The design rule — *the model finds the questions, the code answers them* — is
easier to enforce here than anywhere else, because the deterministic checkers
become **tools**. A tool returns a verdict; the agent can only obtain one by
calling a tool. There is no path by which the model states a verdict of its own,
and that is a property of the wiring rather than of the prompt.

So the division of labour is:

    the agent   reads the page, decides what is being claimed, and chooses
                which tool could settle it
    the tools   answer, from the real code, real tests, or real execution

Usage:
    from doctor.agent import configure, build_agent, check_page

    configure(code_map_path="code_map.json",
              src_root="adk-python/src/google/adk",
              tests_root="adk-python/tests")
    print(await check_page("docs/agents/llm-agents.md", docs_root="adk-docs"))

Requires the `adk` extra:  pip install -e ".[adk]"
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from doctor import check as _check
from doctor import judge as _judge
from doctor import probe as _probe

# --- configuration ---------------------------------------------------------
# Tools are plain functions, so what they need lives here rather than being
# threaded through every signature.

_STATE: dict[str, Any] = {
    "code_map": None,
    "cm": None,
    "src_root": None,
    "tests_root": None,
}


def configure(code_map_path: str, src_root: str, tests_root: str | None = None):
    """Point the tools at a Code Map, a source tree and (optionally) tests."""
    raw = json.loads(Path(code_map_path).read_text())
    _STATE.update(
        code_map=raw, cm=_check.CodeMap(raw), src_root=src_root, tests_root=tests_root
    )
    return _STATE


def _cm():
    if _STATE["cm"] is None:
        raise RuntimeError("call doctor.agent.configure(...) first")
    return _STATE["cm"]


def _verdict(claim: dict) -> dict:
    """Run one checker and return a flat, model-readable result."""
    base = {"id": "a", "line": 1, "text": "", "importance": "high"}
    r = _check.run(_cm(), [{**base, **claim}])[0]
    out = {
        "verdict": r["verdict"],
        "reason": r["note"],
        "confidence": r["confidence"],
        "confidence_reason": r["confidence_reason"],
    }
    if r.get("evidence"):
        out["evidence"] = f"{r['evidence']['file']}:{r['evidence']['line']}"
        out["evidence_detail"] = (r["evidence"].get("detail") or "")[:400]
    return out


# --- tools that settle a claim ---------------------------------------------
# Each returns a verdict the agent must report as-is.


def check_field_requirement(
    class_name: str, field_name: str, documented_as_required: bool
) -> dict:
    """Check whether a class field is required, against the real source.

    Use when the page states that a parameter or field is required or optional.

    Args:
        class_name: The class the field belongs to, e.g. "LlmAgent".
        field_name: The field, e.g. "model".
        documented_as_required: True if the page says it is required.

    Returns:
        A verdict of MATCH, MISMATCH or UNRESOLVED, with the reason and the
        file and line that settles it.
    """
    return _verdict(
        {
            "type": "field_required",
            "subject": {"class": class_name, "field": field_name},
            "asserts": {"required": documented_as_required},
        },
    )


def check_field_default(
    class_name: str, field_name: str, documented_default: str
) -> dict:
    """Check a field's documented default value against the real source.

    Args:
        class_name: The class, e.g. "RunConfig".
        field_name: The field, e.g. "max_llm_calls".
        documented_default: The default the page states, e.g. "500".

    Returns:
        A verdict. Note that a field built with a default_factory computes its
        value at runtime and will return UNRESOLVED rather than a guess.
    """
    return _verdict(
        {
            "type": "field_default",
            "subject": {"class": class_name, "field": field_name},
            "asserts": {"default": documented_default},
        },
    )


def check_import(symbol: str, module: str) -> dict:
    """Check that `from <module> import <symbol>` actually works.

    Args:
        symbol: The name being imported, e.g. "LlmAgent".
        module: The module it is imported from. Either the full dotted path or
            the path relative to the package root.

    Returns:
        A verdict. Submodules, aliases and re-exports all count as valid.
    """
    return _verdict(
        {"type": "import_path", "subject": {"name": symbol, "module": module}}
    )


def check_constructor_argument(class_name: str, argument: str) -> dict:
    """Check that a class accepts a given keyword argument.

    Args:
        class_name: The class being constructed, e.g. "LlmAgent".
        argument: The keyword argument the page passes, e.g. "model".

    Returns:
        A verdict. A class that accepts arbitrary keywords, or rewrites its own
        input with a validator, returns UNRESOLVED — its declared fields are not
        the whole story, so absence proves nothing.
    """
    return _verdict(
        {
            "type": "constructor_kwarg",
            "subject": {"class": class_name, "kwarg": argument},
        },
    )


def check_symbol_exists(name: str) -> dict:
    """Check whether a symbol exists anywhere in the codebase.

    Args:
        name: The class, function or method name, e.g. "LlmAgent".

    Returns:
        A verdict. Never returns high confidence for a negative, because a name
        can be created in ways a source scan cannot see.
    """
    return _verdict({"type": "symbol_exists", "subject": {"name": name}})


# --- tools that gather evidence --------------------------------------------
# These do not settle anything. They are what the agent reads before deciding a
# behavioural claim needs a probe or a second opinion.


def read_source(identifier: str) -> dict:
    """Read the declaration of a class, function or method.

    Args:
        identifier: The name to look up, e.g. "canonical_model".

    Returns:
        The source of up to three matching declarations, or a note saying the
        name is ambiguous. Declarations show structure, not behaviour — for
        "what happens when" questions use find_call_sites or run_probe.
    """
    hits = [s for s in _STATE["code_map"]["symbols"] if s["name"] == identifier]
    if not hits:
        return {"found": False, "reason": f"no symbol named {identifier}"}
    if len(hits) > 4:
        return {
            "found": False,
            "ambiguous": len(hits),
            "reason": f"{len(hits)} symbols share this name",
        }
    out = []
    for s in hits[:3]:
        src = s.get("source")
        if not src:
            try:
                lines = (
                    (Path(_STATE["src_root"]).parent / s["file"])
                    .read_text(encoding="utf-8")
                    .splitlines()
                )
                src = "\n".join(lines[max(0, s["line"] - 1) : s["line"] + 45])
            except Exception:
                continue
        out.append({"location": f"{s['file']}:{s['line']}", "source": src[:2500]})
    return {"found": True, "declarations": out}


def find_call_sites(identifier: str) -> dict:
    """Find where an identifier is USED, which is where behaviour is decided.

    A claim like "callbacks stop on a truthy value" is settled by the condition
    around the call, not by the declaration. Prefer this over read_source for
    any claim about what happens at run time.

    Args:
        identifier: The name to find uses of, e.g. "before_tool_callback".

    Returns:
        Up to three call sites, ranked by where the identifier is concentrated.
    """
    sites = _judge.find_usages(identifier, _STATE["src_root"])
    return {
        "found": bool(sites),
        "call_sites": [{"location": loc, "source": body[:2000]} for loc, body in sites],
    }


def find_tests(identifier: str) -> dict:
    """Find test functions that exercise an identifier.

    A test is an executable assertion about behaviour, which is often a clearer
    answer than the implementation itself.

    Args:
        identifier: The name to find tests for, e.g. "before_tool_callback".

    Returns:
        Up to two test functions, or found=False if the tests root is unset.
    """
    if not _STATE["tests_root"]:
        return {"found": False, "reason": "no tests root configured"}
    sites = _judge.find_tests(identifier, _STATE["tests_root"])
    return {
        "found": bool(sites),
        "tests": [{"location": loc, "source": body[:2000]} for loc, body in sites],
    }


def run_probe(python_source: str) -> dict:
    """Run a short script against the real installed package and report output.

    The strongest evidence available: instead of reasoning about what the code
    would do, observe what it does. Print lines beginning with `OBSERVED:` to
    show the behaviour. Wrap anything that may raise and print the exception —
    an exception is a result, not a failure.

    Only `google.adk`, `google.genai`, `pydantic`, `asyncio`, `inspect`, `sys`
    and `typing` may be imported. File, network and process access is refused.

    Args:
        python_source: The script to run. No input, must finish in seconds.

    Returns:
        The OBSERVED lines and exit code, or the reason it did not run.
    """
    result = _probe.run_probe(python_source, os.environ.get("DOCTOR_PYTHON", "python3"))
    if not result.get("ran"):
        return {"ran": False, "reason": result.get("reason")}
    return {
        "ran": True,
        "exit_code": result["returncode"],
        "observed": result["observed"][:30],
        "stderr": result["stderr"][:600],
    }


SETTLING_TOOLS = [
    check_field_requirement,
    check_field_default,
    check_import,
    check_constructor_argument,
    check_symbol_exists,
]
EVIDENCE_TOOLS = [read_source, find_call_sites, find_tests, run_probe]


INSTRUCTION = """You check whether documentation tells the truth about code.

You are given one page of documentation. Work through it and, for every factual
claim it makes about the API, decide the claim's shape and settle it with a
tool.

THE ONE RULE YOU MUST NOT BREAK:
You never decide whether a claim is true. Only tools decide. Report exactly
what a tool returns, including when it returns UNRESOLVED. If you find yourself
about to write MATCH or MISMATCH without a tool having said so, stop and call a
tool instead. An honest "could not be settled" is a correct answer; a guess is
not.

HOW TO WORK

1. Read the page and identify claims about the API: what exists, what is
   required, what the default is, what can be imported, and what happens at
   run time.

2. For a structural claim, call the matching tool directly:
     "X is required"          -> check_field_requirement
     "X defaults to Y"        -> check_field_default
     "import X from Y"        -> check_import
     "C(x=...)"               -> check_constructor_argument
     "X exists"               -> check_symbol_exists

3. For a claim about BEHAVIOUR — what stops a chain, what a value causes, what
   happens when something is absent, boundaries like "at or above N" — no
   lookup can settle it. Gather evidence, then judge from the evidence only:
     a. find_call_sites, because behaviour is decided where a thing is used
     b. find_tests, because a test asserts the behaviour outright
     c. run_probe if a and b are inconclusive — write a small script that
        OBSERVES the behaviour and read the real output
   Then state SUPPORTED or CONTRADICTED **citing the specific line or observed
   output**. If the evidence does not show the relevant logic, say UNRESOLVED
   rather than reasoning from what you already believe about this library.

4. Behavioural claims are where documentation is most often wrong, so do not
   skip them in favour of easy structural ones.

PRECISION MATTERS MORE THAN COVERAGE. A report with three real problems is
worth more than thirty flags a reader has to sift. Watch for these, all of
which have produced confident wrong answers before:
  - a class that accepts arbitrary keywords cannot be contradicted by "that is
    not a declared field"
  - `is not None` is not the same as truthiness; an empty dict is falsy but not
    None
  - `==` is not the same as `>=`
  - a name that is ambiguous should be abstained on, not guessed

OUTPUT
For each claim, one block:
  LINE:       the line number in the page
  CLAIM:      the claim in one sentence
  VERDICT:    exactly what the tool returned
  EVIDENCE:   file:line, or the observed output
  CONFIDENCE: what the tool reported, or MEDIUM for a judged behavioural claim

Finish with a count of each verdict, and list the MISMATCHes again at the end.
"""


def build_agent(model: str | None = None, name: str = "doctor"):
    """The Doctor agent: reads a page, calls tools, reports what they said."""
    from google.adk.agents import LlmAgent

    return LlmAgent(
        name=name,
        model=model or os.environ.get("DOCTOR_MODEL", "gemini-3.7-flash"),
        description=(
            "Checks whether a documentation page tells the truth "
            "about the code it describes."
        ),
        instruction=INSTRUCTION,
        tools=SETTLING_TOOLS + EVIDENCE_TOOLS,
    )


def _page_prompt(page: str, docs_root: str, max_lines: int) -> str:
    lines = (Path(docs_root) / page).read_text(encoding="utf-8").splitlines()
    numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(lines[:max_lines]))
    return f"Check this documentation page.\n\nPAGE: {page}\n\n{numbered}"


def _safe_name(page: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", page)[-48:].strip("_") or "page"


def build_page_agent(
    page: str, docs_root: str, model: str | None = None, max_lines: int = 400
):
    """An agent scoped to exactly one page, for running many at once.

    The page is baked into the instruction rather than passed as a message,
    because a ParallelAgent hands every branch the same input — so the only way
    to give each branch a different page is to build a different agent.
    """
    from google.adk.agents import LlmAgent

    safe = _safe_name(page)
    return LlmAgent(
        name=f"check_{safe}",
        model=model or os.environ.get("DOCTOR_MODEL", "gemini-3.7-flash"),
        description=f"Checks the claims made by {page}.",
        instruction=INSTRUCTION + "\n\n" + _page_prompt(page, docs_root, max_lines),
        tools=SETTLING_TOOLS + EVIDENCE_TOOLS,
        output_key=f"report_{safe}",
    )


def build_parallel_agent(
    pages: list[str],
    docs_root: str,
    model: str | None = None,
    max_lines: int = 400,
):
    """Fan out across pages — one sub-agent per page, all running at once.

    Checking a page is almost entirely waiting on model and tool calls, so pages
    are embarrassingly parallel. ADK's ParallelAgent runs the branches
    concurrently and collects each report into session state under its
    `output_key`.
    """
    from google.adk.agents import ParallelAgent

    return ParallelAgent(
        name="doctor_parallel",
        description=f"Checks {len(pages)} documentation pages concurrently.",
        sub_agents=[
            build_page_agent(p, docs_root, model, max_lines) for p in pages
        ],
    )


async def check_pages(
    pages: list[str],
    docs_root: str,
    model: str | None = None,
    max_lines: int = 400,
) -> dict[str, str]:
    """Check several pages concurrently. Returns {page: report}."""
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(
        agent=build_parallel_agent(pages, docs_root, model, max_lines),
        app_name="doctor",
    )
    session = await runner.session_service.create_session(
        app_name="doctor", user_id="doctor"
    )
    async for _ in runner.run_async(
        user_id="doctor",
        session_id=session.id,
        new_message=types.Content(
            role="user",
            parts=[types.Part(text="Check the page you were assigned.")],
        ),
    ):
        pass

    final = await runner.session_service.get_session(
        app_name="doctor", user_id="doctor", session_id=session.id
    )
    state = final.state if final else {}
    return {p: state.get(f"report_{_safe_name(p)}", "") for p in pages}



async def check_page(
    page: str, docs_root: str, model: str | None = None, max_lines: int = 400
) -> str:
    """Run the agent over one documentation page and return its report."""
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    lines = (Path(docs_root) / page).read_text(encoding="utf-8").splitlines()
    numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(lines[:max_lines]))

    runner = InMemoryRunner(agent=build_agent(model), app_name="doctor")
    session = await runner.session_service.create_session(
        app_name="doctor", user_id="doctor"
    )

    prompt = f"Check this documentation page.\n\nPAGE: {page}\n\n{numbered}"
    out = []
    async for event in runner.run_async(
        user_id="doctor",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
    ):
        if event.content and event.content.parts:
            for part in event.content.parts:
                if getattr(part, "text", None):
                    out.append(part.text)
    return "\n".join(out)
