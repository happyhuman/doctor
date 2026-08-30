"""The indexer's `required` derivation must agree with pydantic itself.

The indexer decides requiredness by reading source text; pydantic decides it by
constructing the model. If they ever disagree, the checker emits confident
MISMATCH verdicts against documentation that is correct — the worst failure this
tool can have.

This test exists because that happened: `x: str = Field(description="...")`
supplies no value, so pydantic treats it as required, but a naive reading sees
an assignment and calls it optional. About 60 fields were affected.

Needs the package under test importable. Skips otherwise.
"""

import importlib
import inspect
import os
import pkgutil

import pytest


def _installed_models(root_package):
    pytest.importorskip("pydantic")
    from pydantic import BaseModel

    pkg = pytest.importorskip(root_package)
    seen = {}
    for mod in pkgutil.walk_packages(pkg.__path__, root_package + "."):
        try:
            m = importlib.import_module(mod.name)
        except BaseException:
            continue  # optional dependency; the indexer covers it, we cannot
        for _, obj in vars(m).items():
            if (inspect.isclass(obj) and issubclass(obj, BaseModel)
                    and obj is not BaseModel and obj.__name__ not in seen):
                seen[obj.__name__] = obj
    return seen


def test_required_matches_pydantic(code_map_data):
    root = os.environ.get("DOCTOR_TEST_PACKAGE", "google.adk")
    models = _installed_models(root)
    if not models:
        pytest.skip(f"{root} not importable")

    ours = {}
    for s in code_map_data["symbols"]:
        if s["kind"] == "class":
            for f in s["fields"]:
                ours.setdefault(s["name"], {})[f["name"]] = f["required"]

    checked, disagreements = 0, []
    for name, obj in models.items():
        if name not in ours:
            continue
        for fname, fi in obj.model_fields.items():
            if fname not in ours[name]:
                continue
            checked += 1
            if ours[name][fname] != fi.is_required():
                disagreements.append(
                    f"{name}.{fname}: indexer={ours[name][fname]} "
                    f"pydantic={fi.is_required()}")

    assert checked > 100, f"only {checked} fields compared — is the map stale?"
    assert not disagreements, (
        f"{len(disagreements)} fields disagree with pydantic:\n  "
        + "\n  ".join(disagreements[:20]))
