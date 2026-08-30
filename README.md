# Doctor

**Check documentation claims against the code they describe.**

Documentation makes thousands of factual statements about code. When the code
moves, those statements quietly stop being true, and nobody finds out until a
reader gets stuck. Doctor reads a page, pulls out the claims it makes, and
settles each one against the source — reporting where the page and the code
disagree, with a link to the exact line that decides it.

It diagnoses. It doesn't prescribe.

```
$ doctor run docs/agents/llm-agents.md --docs ../adk-docs --map code_map.json

docs/agents/llm-agents.md: 43 claims checked, 2 rejected
  MATCH          28
  MISMATCH        1
  UNRESOLVED      6
  NOT_CHECKED     8

  MISMATCH line 38: The `model` parameter is required.
    The page says required. adk-python says optional, defaults to ''.
    evidence: adk/agents/llm_agent.py:285
```

## The one design rule

> **The model finds the questions. The code answers them.**

A language model reads documentation and works out *what is being claimed*. It
never decides whether a claim is true. That comes from a lookup in real source,
from executing the code, or — where neither is possible — from two independent
models that must agree, with disagreement escalated to a human rather than
resolved by a tiebreak.

This is enforced structurally. The extractor's output schema has no verdict
field, and the deterministic checker has no model client.

## How it works

| Stage | What it does | Model? |
|---|---|---|
| **Indexer** | Reads a codebase into a Code Map: every class, field and function, its default, whether it's required, and where it lives | No |
| **Extractor** | Turns a page into structured claims, each tagged with what it's about | Yes — the only one |
| **Validator** | Checks every claim back against the real file and the Code Map, discarding anything invented | No |
| **Checker** | Settles claims by lookup | No |
| **Judge** | For behavioural claims, two different models read real code and tests | Yes |
| **Probe** | Writes and runs a script that *observes* the behaviour, feeding real output back as evidence | Yes, to write it |
| **Report** | Self-contained HTML, evidence pinned to a commit | No |

One Code Map format serves every language, so adding a language means writing a
new producer — never changing a consumer. Python, Kotlin, Java and Go are
implemented.

## As an ADK agent

![How the agent works](docs/agent-architecture.png)

Doctor also runs as a [Google ADK](https://github.com/google/adk-python) agent,
and this is where the design rule stops being a convention and becomes
structural: **the deterministic checkers are the tools.** A tool returns a
verdict; the agent can only obtain one by calling a tool. There is no path by
which the model states a verdict of its own.

```python
from doctor.agent import configure, check_page

configure(code_map_path="code_map.json",
          src_root="adk-python/src/google/adk",
          tests_root="adk-python/tests")

report = await check_page("docs/agents/llm-agents.md", docs_root="adk-docs")
```

Nine tools, in two groups:

| Settle a claim | Gather evidence |
|---|---|
| `check_field_requirement` | `read_source` |
| `check_field_default` | `find_call_sites` |
| `check_import` | `find_tests` |
| `check_constructor_argument` | `run_probe` |
| `check_symbol_exists` | |

`run_probe` is the interesting one. Rather than reasoning about what code would
do, the agent writes a short script that *observes* what it does, runs it
against the real package, and reads the output. Imports outside a small
allowlist are refused and the whole thing runs in a subprocess with a timeout.

### Many pages at once

Checking a page is almost entirely waiting on model and tool calls, so pages are
embarrassingly parallel. `ParallelAgent` fans out one sub-agent per page and
collects each report from session state:

```python
from doctor.agent import check_pages

reports = await check_pages(
    ["docs/agents/llm-agents.md", "docs/runtime/runconfig.md",
     "docs/sessions/state.md"],
    docs_root="adk-docs")
```

Measured on three pages: **57s parallel against 103s sequential, a 1.8x
speedup.** The gain grows with page count until you hit model quota, which is
the real ceiling rather than anything in the code.

```bash
pip install -e ".[adk]"
export GOOGLE_GENAI_USE_VERTEXAI=1
export GOOGLE_CLOUD_PROJECT=your-project
export GOOGLE_CLOUD_LOCATION=global
```

## Install

```bash
pip install -e ".[llm]"     # omit [llm] for the deterministic half only
```

The indexers, validator, checker and report are **stdlib only**, deliberately:
everything that settles a claim without a model runs anywhere, with no install
and no credentials. Only the extractor, judge and probe need `google-genai`.

```bash
export GOOGLE_CLOUD_PROJECT=your-project     # for the LLM stages
export GOOGLE_CLOUD_LOCATION=global
```

## Use

The quickest way is the shell wrapper. Give it a docs root, a source root and
one or more pages:

```bash
./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk \
    docs/agents/llm-agents.md docs/runtime/runconfig.md

# every page under --docs
./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk --all -o nightly

# with the ADK agent as well
./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk \
    --tests ../adk-python/tests --agent docs/agents/llm-agents.md
```

Pages are checked concurrently. Three files land in the output directory:

| File | What it is |
|---|---|
| `findings.csv` | Every claim, one row. **The record.** |
| `report.html` | Generated *from* the CSV, for a human to read |
| `summary.json` | Counts and timing |

The CSV is the source of truth and the HTML is a view of it — rendered from the
file on disk, not from memory, so the two can never quietly disagree.
Regenerate the report at any time:

```bash
python -m doctor.csv_report out/findings.csv -o out/report.html
```

That also means the CSV is the thing to archive, diff between runs, or load into
a sheet.

### The pieces on their own

```bash
# 1. read the codebase
doctor index /path/to/pkg/src -o code_map.json
doctor index /path/to/kotlin-impl -o map_kotlin.json --language kotlin

# 2. check a page (deterministic — no model needed)
doctor run docs/some-page.md --docs /path/to/docs --map code_map.json

# 3. with the model extractor and judge
doctor run docs/some-page.md --docs /path/to/docs --map code_map.json \
    --src /path/to/pkg/src --tests /path/to/tests --model

# 4. render it
doctor report results.json --docs /path/to/docs -o report.html

# 5. compare implementations to each other
doctor diverge examples/concepts.json
```

## What it reports

Four labels, and the wording is deliberate:

- **MATCH** — the page agrees with the source
- **MISMATCH** — they disagree. It does *not* say which one is wrong; sometimes
  the code is at fault, sometimes you checked the wrong source
- **UNRESOLVED** — couldn't be settled, and it matters
- **NOT CHECKED** — couldn't be settled, low stakes

Every row carries evidence, a confidence level, and the reason for that
confidence. Confidence is derived from what actually happened during the lookup
— an inherited field or a followed alias scores lower than a direct hit — and
claiming something does *not* exist is capped, because proving absence is weaker
than finding presence.

## What it won't do

- **It won't find missing information.** Research consistently finds omissions
  outnumber wrong statements several times over. There is no claim to extract
  from a gap. This is a real ceiling.
- **It won't cover everything.** Roughly a quarter of claims can be settled by
  lookup; more with judgement and execution, but not all.
- **It won't replace review.** It narrows a long page to a few things worth a
  human's attention.

## Tests

```bash
DOCTOR_TEST_SRC=/path/to/pkg/src pytest
```

`tests/test_regressions.py` is the interesting one. Every case in it is a real
false positive the tool once produced, frozen so it can't come back. The rule:
**a false positive is not fixed until a test would catch it returning.** Those
cases took one corpus run from 304 mismatches to 3 without losing a true
finding.

A sample of what's in there, and what the tool used to get wrong:

- `__all__` is not a whitelist for named imports — checking it alone produced
  288 false mismatches, including *"`Runner` is not exported from `runners`; it
  lives in `runners`"*
- A class with `extra="allow"` or a `mode="before"` validator can accept
  keywords that aren't declared fields, so "not a field" proves nothing
- `x: str = Field(description="...")` supplies no value and **is** required —
  reading it as optional would flag correct documentation
- A validator must never reject a claim because its subject is *absent*, when
  absence is exactly what the claim tests

## Status

Early. It works end to end and finds real bugs, but recall is unproven and the
numbers below come from a small sample. Treat it as a research prototype.

## License

Apache 2.0
