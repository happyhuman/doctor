"""Build a labelled gold set by EXECUTING the package, not by parsing it.

Everything Doctor claims about its own accuracy has rested on samples of three
and five. This builds the measuring stick.

The important property is that ground truth comes from a *different mechanism*
than the thing being measured. Doctor's checker reads source text with an AST
parser. This resolves the same claims by importing the package and asking the
live objects — `model_fields[...].is_required()`, `inspect.signature`, an actual
`import` statement. Two independent oracles, so agreement means something.

Claims the runtime cannot settle (behavioural ones, mostly) are labelled
UNKNOWN and excluded from precision and recall. They are not guessed at.

Usage:
    python tools/build_gold_set.py PAGES.txt --docs DIR --map FILE -o gold.json
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from doctor import validate  # noqa: E402
from doctor.extract import patterns  # noqa: E402

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"


def _resolve_class(root_pkg: str, name: str):
    """Find a class by name in the live package. Returns (obj, how_many_found)."""
    import inspect
    import pkgutil

    found = []
    pkg = importlib.import_module(root_pkg)
    for mod in pkgutil.walk_packages(pkg.__path__, root_pkg + "."):
        try:
            m = importlib.import_module(mod.name)
        except BaseException:
            continue
        obj = getattr(m, name, None)
        if inspect.isclass(obj) and obj not in found:
            found.append(obj)
    return (found[0] if found else None), len(found)


class Oracle:
    """Answers claims by asking the running package."""

    def __init__(self, root_pkg: str):
        self.root = root_pkg
        self._classes: dict[str, tuple] = {}

    def cls(self, name):
        if name not in self._classes:
            self._classes[name] = _resolve_class(self.root, name)
        return self._classes[name]

    def field_required(self, class_name, field_name, asserted):
        obj, n = self.cls(class_name)
        if obj is None:
            return UNKNOWN, f"class {class_name} not importable"
        if n > 1:
            return UNKNOWN, f"{n} classes named {class_name}"
        fields = getattr(obj, "model_fields", None)
        if fields is None:
            return UNKNOWN, f"{class_name} is not a pydantic model"
        if field_name not in fields:
            # Could be inherited as a plain attribute, or not exist at all.
            return (
                UNKNOWN if hasattr(obj, field_name) else FALSE
            ), f"{field_name} not in model_fields"
        actual = fields[field_name].is_required()
        return (
            TRUE if actual == asserted else FALSE,
            f"pydantic is_required()={actual}",
        )

    def field_default(self, class_name, field_name, asserted):
        obj, n = self.cls(class_name)
        if obj is None or n > 1:
            return UNKNOWN, "class not uniquely importable"
        fields = getattr(obj, "model_fields", None)
        if not fields or field_name not in fields:
            return UNKNOWN, "field not on the model"
        fi = fields[field_name]
        if fi.default_factory is not None:
            return UNKNOWN, "default computed by a factory at runtime"
        actual = fi.default
        want = str(asserted).strip().strip("'\"")
        got = str(actual).strip().strip("'\"")
        return (TRUE if got == want else FALSE, f"actual default {actual!r}")

    def import_path(self, name, module):
        mod = module
        for prefix in ("google.adk.", "google.adk", "adk."):
            if mod.startswith(prefix):
                mod = mod[len(prefix) :].lstrip(".")
                break
        full = f"{self.root}.{mod}" if mod and mod != "__init__" else self.root
        try:
            m = importlib.import_module(full)
        except BaseException as e:
            return FALSE, f"cannot import {full}: {type(e).__name__}"
        if hasattr(m, name):
            return TRUE, f"{full}.{name} exists"
        # a submodule is a legitimate import target
        try:
            importlib.import_module(f"{full}.{name}")
            return TRUE, f"{full}.{name} is a submodule"
        except BaseException:
            pass
        return FALSE, f"{full} has no attribute {name}"

    def constructor_kwarg(self, class_name, kwarg):
        obj, n = self.cls(class_name)
        if obj is None or n > 1:
            return UNKNOWN, "class not uniquely importable"
        fields = getattr(obj, "model_fields", None)
        if fields is not None:
            if kwarg in fields:
                return TRUE, "declared field"
            extra = (getattr(obj, "model_config", {}) or {}).get("extra")
            if extra in ("allow", "ignore"):
                return UNKNOWN, f'model_config extra="{extra}" accepts anything'
            # try it for real
            try:
                obj(**{kwarg: None})
                return TRUE, "accepted at construction"
            except TypeError as e:
                if "unexpected keyword" in str(e):
                    return FALSE, "rejected as an unexpected keyword"
                return UNKNOWN, f"TypeError: {str(e)[:60]}"
            except Exception:
                # a validation error means the kwarg was accepted, then failed
                return UNKNOWN, "accepted but failed validation on a dummy value"
        import inspect

        try:
            sig = inspect.signature(obj)
        except (TypeError, ValueError):
            return UNKNOWN, "no inspectable signature"
        if kwarg in sig.parameters:
            return TRUE, "in __init__ signature"
        if any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
            return UNKNOWN, "takes **kwargs"
        return FALSE, "not in the signature"

    def symbol_exists(self, name):
        obj, n = self.cls(name)
        if obj is not None:
            return TRUE, f"resolved to {obj.__module__}.{name}"
        try:
            root = importlib.import_module(self.root)
            if hasattr(root, name):
                return TRUE, "exported from the package root"
        except BaseException:
            pass
        return UNKNOWN, "not found as a class; may be a function or alias"

    def settle(self, claim):
        t = claim.get("type")
        s = claim.get("subject") or {}
        a = claim.get("asserts") or {}
        try:
            if t == "field_required":
                return self.field_required(
                    s.get("class"), s.get("field"), a.get("required")
                )
            if t == "field_default":
                return self.field_default(
                    s.get("class"), s.get("field"), a.get("default")
                )
            if t == "import_path":
                return self.import_path(s.get("name"), s.get("module"))
            if t == "constructor_kwarg":
                return self.constructor_kwarg(s.get("class"), s.get("kwarg"))
            if t == "symbol_exists":
                return self.symbol_exists(s.get("name"))
        except Exception as e:
            return UNKNOWN, f"oracle error: {type(e).__name__}: {str(e)[:60]}"
        return UNKNOWN, f"runtime cannot settle a {t} claim"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pages_file")
    ap.add_argument("--docs", required=True)
    ap.add_argument("--map", required=True)
    ap.add_argument("--package", default="google.adk")
    ap.add_argument("-o", "--out", default="gold.json")
    a = ap.parse_args()

    raw_map = json.loads(Path(a.map).read_text())
    index = validate.Index(raw_map)
    oracle = Oracle(a.package)

    pages = [
        ln.strip()
        for ln in Path(a.pages_file).read_text().splitlines()
        if ln.strip() and not ln.startswith("#")
    ]

    entries, tally = [], Counter()
    for page in pages:
        doc = patterns.extract(page, a.docs)
        lines = (Path(a.docs) / page).read_text(encoding="utf-8").splitlines()
        accepted, _ = validate.validate(doc["claims"], lines, index)
        for c in accepted:
            label, why = oracle.settle(c)
            tally[label] += 1
            entries.append(
                {
                    "page": page,
                    "line": c["line"],
                    "type": c["type"],
                    "subject": c.get("subject"),
                    "asserts": c.get("asserts"),
                    "text": c["text"],
                    "label": label,
                    "oracle_reason": why,
                }
            )
        print(f"  {page:52} {len(accepted):4} claims")

    Path(a.out).write_text(
        json.dumps(
            {
                "package": a.package,
                "revision": raw_map.get("revision"),
                "pages": pages,
                "counts": dict(tally),
                "claims": entries,
            },
            indent=1,
        )
    )

    settleable = tally[TRUE] + tally[FALSE]
    print(f"\n{len(entries)} claims from {len(pages)} pages")
    print(f"  TRUE     {tally[TRUE]}")
    print(f"  FALSE    {tally[FALSE]}   <- the doc bugs the runtime can prove")
    print(f"  UNKNOWN  {tally[UNKNOWN]}  (excluded from scoring)")
    print(f"\nscoreable: {settleable} claims")
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
