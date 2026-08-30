"""Every false positive found so far, frozen as a test.

The rule this file exists to enforce: *a false positive is not fixed until a
test would catch it coming back.* Each case below was a real, confident, wrong
verdict produced against Google's ADK documentation. Together they took one
corpus run from 304 mismatches to 3 without losing a true finding.

The comments say what the tool used to get wrong, because that is the part worth
remembering.
"""

import pytest

# --- fail closed: a guess must never become a verdict ----------------------


def test_ambiguous_class_name_abstains(cm):
    """`resolve_class` used to pick the shortest module path and rule on it.

    Nineteen class names are shared in adk-python. Choosing among candidates is
    a guess, and a guess that produces a verdict is worse than silence.
    """
    ambiguous = [n for n, hits in cm.classes.items() if len(hits) > 1]
    if not ambiguous:
        pytest.skip("no ambiguous class names in this code map")
    assert cm.resolve_class(ambiguous[0])[0] is None


def test_claim_without_asserts_is_unresolved(verdict):
    """A missing assertion used to default to `required=True`, inventing a
    doc-side claim the page never made."""
    assert (
        verdict(
            {
                "type": "field_required",
                "subject": {"class": "LlmAgent", "field": "model"},
            }
        )
        == "UNRESOLVED"
    )


# --- imports: __all__ is not a whitelist for named imports -----------------


@pytest.mark.parametrize(
    "name,module,expected",
    [
        ("Runner", "runners", "MATCH"),
        ("LlmAgent", "agents", "MATCH"),
        ("LlmAgent", "agents.llm_agent", "MATCH"),
        ("Agent", "agents", "MATCH"),
        # a submodule is a legitimate import target, not a missing symbol
        ("agent_tool", "tools", "MATCH"),
        ("google_cloud", "telemetry", "MATCH"),
        # extractors write the full dotted path; the map keys it relative
        ("RunConfig", "google.adk.agents.run_config", "MATCH"),
        ("Runner", "google.adk.runners", "MATCH"),
        # genuinely wrong
        ("CodeExecutionInput", "code_executors", "MISMATCH"),
        ("calendar_tool_set", "tools.google_api_tool", "MISMATCH"),
    ],
)
def test_import_paths(verdict, name, module, expected):
    """Checking `__all__` alone produced 288 false mismatches in one run,
    including "`Runner` is not exported from `runners`; it lives in `runners`".
    """
    assert (
        verdict({"type": "import_path", "subject": {"name": name, "module": module}})
        == expected
    )


# --- kwargs: a class that rewrites its input cannot be contradicted --------


@pytest.mark.parametrize(
    "cls,kwarg,expected",
    [
        # Event has a mode="before" validator routing these to nested fields
        ("Event", "message", "UNRESOLVED"),
        ("Event", "route", "UNRESOLVED"),
        ("Event", "state", "UNRESOLVED"),
        # AuthCredential inherits extra="allow" and accepts anything
        ("AuthCredential", "google_credentials_config", "UNRESOLVED"),
        # real fields still resolve
        ("LlmAgent", "model", "MATCH"),
        ("LlmAgent", "name", "MATCH"),
    ],
)
def test_open_classes_abstain(verdict, cls, kwarg, expected):
    """Declared fields are not the truth about what a class accepts. Eight of
    ten mismatches in one run were this: `Event(route=...)` is valid because a
    validator routes it to `actions.route`."""
    assert (
        verdict(
            {"type": "constructor_kwarg", "subject": {"class": cls, "kwarg": kwarg}}
        )
        == expected
    )


# --- required: a pydantic Field() with no default IS required --------------


def test_field_with_no_default_is_required(verdict):
    """`x: str = Field(description="...")` supplies no value, so pydantic treats
    it as required. Reading it as optional marked ~60 fields wrongly and would
    have produced HIGH-confidence mismatches against correct documentation."""
    assert (
        verdict(
            {
                "type": "field_required",
                "subject": {"class": "BaseAgentConfig", "field": "name"},
                "asserts": {"required": True},
            }
        )
        == "MATCH"
    )


def test_documented_required_but_defaulted_is_a_mismatch(verdict):
    """The one true finding on that page — must never be suppressed."""
    assert (
        verdict(
            {
                "type": "field_required",
                "subject": {"class": "LlmAgent", "field": "model"},
                "asserts": {"required": True},
            }
        )
        == "MISMATCH"
    )


def test_default_factory_cannot_be_compared_to_a_literal(verdict):
    """`Field(default_factory=...)` computes its value at runtime. Comparing the
    documented "500" against the literal string "Field(default_factory=...)" is
    meaningless, so abstain."""
    assert (
        verdict(
            {
                "type": "field_default",
                "subject": {"class": "RunConfig", "field": "max_llm_calls"},
                "asserts": {"default": "500"},
            }
        )
        == "UNRESOLVED"
    )


# --- the validator must not suppress the findings ---------------------------


def test_absent_symbol_survives_validation_for_import_claims(index):
    """A validator may reject a malformed claim, but never one whose subject is
    *absent* when absence is what the claim tests. This rule was learned by
    watching it silently discard a real bug: `calendar_tool_set` no longer
    exists, which IS the finding."""
    from doctor.validate import validate

    accepted, _ = validate(
        [
            {
                "id": "a",
                "line": 1,
                "type": "import_path",
                "subject": {
                    "name": "calendar_tool_set",
                    "module": "tools.google_api_tool",
                },
            }
        ],
        ["x"] * 10,
        index,
    )
    assert len(accepted) == 1


def test_malformed_claims_are_rejected(index):
    from doctor.validate import validate

    _, rejected = validate(
        [
            {"id": "b", "line": 999, "type": "symbol_exists", "subject": {"name": "X"}},
            {"id": "c", "line": 1, "type": "made_up_type", "subject": {}},
            {
                "id": "d",
                "line": 1,
                "type": "field_required",
                "subject": {"class": "NotARealClass", "field": "x"},
                "asserts": {"required": True},
            },
        ],
        ["x"] * 10,
        index,
    )
    assert len(rejected) == 3


# --- confidence -------------------------------------------------------------


def test_absence_is_never_high_confidence(cm):
    """Proving something does NOT exist is weaker than finding it — names can be
    created in ways a scanner cannot see, which is exactly how the first false
    alarm (`Agent`, a TypeAlias) happened."""
    from doctor.check import run

    r = run(
        cm,
        [
            {
                "id": "t",
                "line": 1,
                "text": "t",
                "importance": "high",
                "type": "symbol_exists",
                "subject": {"name": "DefinitelyNotARealSymbolXyz"},
            }
        ],
    )[0]
    assert r["confidence"] != "HIGH"
