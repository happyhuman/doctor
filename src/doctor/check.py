"""Settle documentation claims against a code map.

Deterministic only. Every verdict comes from a lookup in the code map, never
from a language model. Anything the map cannot settle is returned as UNVERIFIED
with a reason, which is a result in its own right — not a failure.

Usage: python3 check.py <code_map.json> <claims.json> <out_results.json>
"""

import json
import re
import sys
from pathlib import Path

NO_DEFAULT = "\x00NO_DEFAULT\x00"

MATCH = "MATCH"
MISMATCH = "MISMATCH"
UNRESOLVED = "UNRESOLVED"
NOT_CHECKED = "NOT_CHECKED"


class CodeMap:
    def __init__(self, data):
        self.symbols = data["symbols"]
        self.aliases = {a["alias"]: a for a in data["aliases"]}
        self.exports = data["exports"]
        self.modules = set(data.get("modules", []))
        self.reexports = {}
        self.reexports_all = {}
        for r in data.get("reexports", []):
            self.reexports.setdefault(r["name"], r)
            self.reexports_all.setdefault(r["name"], []).append(r)

        self.by_name = {}
        for s in self.symbols:
            self.by_name.setdefault(s["name"], []).append(s)

        self.classes = {}
        for s in self.symbols:
            if s["kind"] == "class":
                self.classes.setdefault(s["name"], []).append(s)

    def resolve_class(self, name):
        """Return (class, note). Follows aliases. None if missing or ambiguous."""
        note = None
        if name in self.aliases and name not in self.classes:
            note = f"`{name}` is an alias for `{self.aliases[name]['target']}`"
            name = self.aliases[name]["target"]

        hits = self.classes.get(name, [])
        if not hits:
            return None, note or f"no class named `{name}` in the codebase"
        if len(hits) > 1:
            # Refuse rather than pick. Choosing the "canonical-looking" module is
            # a guess, and a guess that produces a verdict is worse than silence.
            mods = ", ".join(sorted(h["module"] for h in hits)[:4])
            return None, (
                f"`{name}` is ambiguous \u2014 {len(hits)} classes share "
                f"this name ({mods}). Refusing to guess which one the "
                f"page means."
            )
        return hits[0], note

    def fields_of(self, cls, _depth=0):
        """All fields of a class including inherited ones, nearest first."""
        if _depth > 6:
            return []
        out = list(cls["fields"])
        seen = {f["name"] for f in out}
        for base in cls["bases"]:
            base_name = base.split("[")[0].split(".")[-1].strip()
            parent, _ = self.resolve_class(base_name)
            if parent and parent is not cls:
                for f in self.fields_of(parent, _depth + 1):
                    if f["name"] not in seen:
                        seen.add(f["name"])
                        out.append(
                            {
                                **f,
                                "inherited_from": parent["name"],
                                "file": parent["file"],
                            }
                        )
        return out

    def find_field(self, cls, field_name):
        for f in self.fields_of(cls):
            if f["name"] == field_name:
                return f
        return None

    def open_to_unknown_kwargs(self, cls, _depth=0):
        """Can this class accept a keyword that is not a declared field?

        True when the class (or any ancestor) sets `extra` to allow/ignore, or
        defines a `mode="before"` validator that can rewrite its own input.
        Either way the declared fields are not the full story, and a
        kwarg-not-found result means nothing.
        """
        if _depth > 6 or cls is None:
            return None
        if cls.get("config_extra") in ("allow", "ignore"):
            return (
                f'`{cls["name"]}` sets extra="{cls["config_extra"]}", so it '
                f"accepts keywords that are not declared fields"
            )
        if cls.get("has_before_validator"):
            return (
                f'`{cls["name"]}` has a mode="before" validator, which can '
                f"route keywords that are not declared fields"
            )
        for base in cls.get("bases", []):
            bn = base.split("[")[0].split(".")[-1].strip()
            parent, _ = self.resolve_class(bn)
            if parent and parent is not cls:
                why = self.open_to_unknown_kwargs(parent, _depth + 1)
                if why:
                    return why + f" (inherited via `{parent['name']}`)"
        return None

    def methods_of(self, class_name):
        return [
            s
            for s in self.symbols
            if s["kind"] == "method" and s.get("owner") == class_name
        ]


def evidence(file, line, detail):
    return {"file": file, "line": line, "detail": detail}


# --- one handler per claim type -------------------------------------------


def check_field_required(cm, claim):
    subj = claim["subject"]
    cls, note = cm.resolve_class(subj["class"])
    if cls is None:
        return UNRESOLVED, note, None

    field = cm.find_field(cls, subj["field"])
    if field is None:
        methods = {m["name"] for m in cm.methods_of(cls["name"])}
        if subj["field"] in methods:
            return (
                UNRESOLVED,
                f"`{subj['field']}` is a method on `{cls['name']}`, not a field",
                None,
            )
        return (
            UNRESOLVED,
            f"`{cls['name']}` has no field named `{subj['field']}`",
            None,
        )

    src = field.get("file", cls["file"])
    asserts = claim.get("asserts") or {}
    if "required" not in asserts:
        # Nothing to compare against. A missing assertion is an extraction
        # failure, not a documentation error, and must never become a verdict.
        return (
            UNRESOLVED,
            "the claim carries no `asserts.required`, so there is nothing "
            "to compare \u2014 treated as an extraction failure",
            None,
        )
    asserted = asserts["required"]

    if field["required"] == asserted:
        return (
            MATCH,
            note,
            evidence(
                src,
                field["line"],
                f"{cls['name']}.{field['name']}: {field['annotation']}"
                + ("" if field["default"] == NO_DEFAULT else f" = {field['default']}"),
            ),
        )

    # Name both sides. We found a disagreement; we are not ruling on who is wrong.
    doc_side = "required" if asserted else "optional"
    code_side = (
        "required" if field["required"] else f"optional, defaults to {field['default']}"
    )
    src_name = claim.get("source", "the source")
    return (
        MISMATCH,
        (note or "") + f" The page says {doc_side}. {src_name} says {code_side}.",
        evidence(
            src,
            field["line"],
            f"{cls['name']}.{field['name']}: {field['annotation']}"
            + ("" if field["default"] == NO_DEFAULT else f" = {field['default']}"),
        ),
    )


def check_field_default(cm, claim):
    subj = claim["subject"]
    cls, note = cm.resolve_class(subj["class"])
    if cls is None:
        return UNRESOLVED, note, None
    field = cm.find_field(cls, subj["field"])
    if field is None:
        return (
            UNRESOLVED,
            f"`{cls['name']}` has no field `{subj['field']}`",
            None,
        )

    want = str(claim["asserts"]["default"]).strip().strip("'\"")
    raw = str(field["default"]).strip()

    if raw.startswith("Field("):
        m = re.search(r"\bdefault\s*=\s*([^,)]+)", raw)
        if m:
            raw = m.group(1).strip()
        elif "default_factory" in raw:
            return (UNRESOLVED,
                    f"`{cls['name']}.{field['name']}` uses a default_factory, so "
                    f"its value is computed at runtime and cannot be compared "
                    f"with a literal by reading the declaration",
                    evidence(field.get("file", cls["file"]), field["line"], raw[:120]))
    got = raw.strip().strip("'\"")
    ev = evidence(
        field.get("file", cls["file"]),
        field["line"],
        f"{cls['name']}.{field['name']} = {field['default']}",
    )
    if got == want:
        return MATCH, note, ev
    return MISMATCH, f"documented default `{want}`, actual default `{got}`", ev


def check_symbol_exists(cm, claim):
    name = claim["subject"]["name"]
    hits = cm.by_name.get(name, [])
    if hits:
        s = sorted(hits, key=lambda x: len(x["module"]))[0]
        note = f"{len(hits)} symbols share this name" if len(hits) > 1 else None
        return (
            MATCH,
            note,
            evidence(s["file"], s["line"], f"{s['kind']} {s['qualname']}"),
        )
    if name in cm.aliases:
        a = cm.aliases[name]
        return (
            MATCH,
            f"alias for `{a['target']}`",
            evidence(a["file"], a["line"], f"{name} = {a['target']}"),
        )
    if name in cm.reexports:
        r = cm.reexports[name]
        return (
            MATCH,
            f"re-exported by `{r['module']}`",
            evidence(r["file"], r["line"], f"from ... import {r['origin']}"),
        )
    return MISMATCH, f"`{name}` does not exist anywhere in the codebase", None


def check_import_path(cm, claim):
    """Can you write `from <module> import <name>`?

    In Python that succeeds if the name is DEFINED in the module, or imported
    into it. `__all__` only governs `import *` — it is not a whitelist for
    named imports. An earlier version checked `__all__` alone and reported 288
    false mismatches across the corpus, including gems like "`Runner` is not
    exported from `runners`; it lives in `runners`".
    """
    subj = claim["subject"]
    name, module = subj["name"], subj["module"]
    # Normalise: extractors write "google.adk.agents.run_config", the map keys
    # "agents.run_config".
    for prefix in ("google.adk.", "google.adk", "adk."):
        if module.startswith(prefix):
            module = module[len(prefix):].lstrip(".")
            break
    module = module or "__init__"

    # 1. listed in __all__
    if name in cm.exports.get(module, []):
        return (
            MATCH,
            None,
            evidence(
                module.replace(".", "/") + "/__init__.py",
                0,
                f"`{name}` is in __all__ of {module}",
            ),
        )

    # 2. defined in that module
    for s_ in cm.by_name.get(name, []):
        if s_["module"] == module:
            return (
                MATCH,
                None,
                evidence(
                    s_["file"], s_["line"], f"{s_['kind']} {s_['qualname']} in {module}"
                ),
            )

    # 3. an alias bound in that module
    a = cm.aliases.get(name)
    if a and a["module"] == module:
        return (
            MATCH,
            f"alias for `{a['target']}`",
            evidence(a["file"], a["line"], f"{name} = {a['target']}"),
        )

    # 4. imported into that module (a re-export)
    for r in cm.reexports_all.get(name, []):
        if r["module"] == module:
            return (
                MATCH,
                "re-exported by this module",
                evidence(r["file"], r["line"], f"from ... import {r['origin']}"),
            )

    # 5. `from package import submodule` — importing a module, not a symbol.
    #    The map only tracked classes and functions, so three pages doing
    #    `from google.adk.tools import agent_tool` were reported as errors.
    if f"{module}.{name}" in cm.modules or name in cm.modules:
        return (MATCH, "a submodule of that package",
                evidence(f"{module}.{name}".replace(".", "/") + ".py", 0,
                         f"module {module}.{name}"))

    # Not reachable from that module. Say where it does live.
    hits = cm.by_name.get(name, [])
    if hits:
        real = sorted(hits, key=lambda x: len(x["module"]))[0]
        return (
            MISMATCH,
            f"The page imports `{name}` from `{module}`. adk-python defines "
            f"it in `{real['module']}`.",
            evidence(real["file"], real["line"], f"{real['kind']} {real['qualname']}"),
        )
    if name in cm.aliases or name in cm.reexports:
        return (
            UNRESOLVED,
            f"`{name}` exists but not in `{module}`; could not resolve where "
            f"it is meant to be imported from",
            None,
        )
    return (MISMATCH, f"`{name}` does not exist anywhere in adk-python.", None)


def check_param_exists(cm, claim):
    subj = claim["subject"]
    fname, pname = subj["function"], subj["param"]
    hits = [s for s in cm.by_name.get(fname, []) if s["kind"] in ("function", "method")]
    if not hits:
        return UNRESOLVED, f"no function named `{fname}`", None
    if len(hits) > 3:
        return (
            UNRESOLVED,
            f"`{fname}` is ambiguous — {len(hits)} definitions in the codebase",
            None,
        )
    for s in hits:
        for p in s["params"]:
            if p["name"] == pname:
                return (
                    MATCH,
                    None,
                    evidence(
                        s["file"],
                        s["line"],
                        f"{s['qualname']}({pname}: {p['annotation']})",
                    ),
                )
    got = ", ".join(p["name"] for p in hits[0]["params"])
    return (
        MISMATCH,
        f"`{fname}` has no parameter `{pname}` (has: {got})",
        evidence(hits[0]["file"], hits[0]["line"], hits[0]["qualname"]),
    )


def check_behavioral(cm, claim):
    """Cannot be settled by a lookup. Attach the code a human should read."""
    subj = claim.get("subject", {})
    target = subj.get("function") or subj.get("name")
    hits = [
        s for s in cm.by_name.get(target, []) if s["kind"] in ("function", "method")
    ]
    level = UNRESOLVED if claim.get("importance") == "high" else NOT_CHECKED
    if not hits:
        return level, "behavioural claim; no matching code found to read", None
    if len(hits) > 3:
        return (
            level,
            f"behavioural claim; `{target}` is ambiguous ({len(hits)} definitions)",
            None,
        )
    s = hits[0]
    return (
        level,
        "behavioural claim — needs a human to read the implementation",
        evidence(s["file"], s["line"], (s.get("source") or "")[:1200]),
    )


def check_constructor_kwarg(cm, claim):
    """Does `SomeClass(foo=...)` in a doc example name a real argument?

    Checks pydantic/dataclass fields first (including inherited), then the
    __init__ signature, then any `**kwargs` escape hatch — a class that accepts
    arbitrary keywords cannot contradict this claim, so we abstain rather than
    pass it, which would be a free MATCH with no evidence behind it.
    """
    subj = claim["subject"]
    cls, note = cm.resolve_class(subj["class"])
    if cls is None:
        return UNRESOLVED, note, None

    kw = subj["kwarg"]

    # Before doing anything: can this class even be contradicted? If it accepts
    # arbitrary keywords, or rewrites its own input, then "not a declared field"
    # proves nothing. This single check removed 8 of 10 false mismatches in the
    # first full-corpus run.
    why_open = cm.open_to_unknown_kwargs(cls)

    field = cm.find_field(cls, kw)
    if field is not None:
        return (
            MATCH,
            note,
            evidence(
                field.get("file", cls["file"]),
                field["line"],
                f"{cls['name']}.{field['name']}: {field['annotation']}",
            ),
        )

    init = [m for m in cm.methods_of(cls["name"]) if m["name"] == "__init__"]
    if init:
        params = init[0]["params"]
        for pm in params:
            if pm["name"] == kw:
                return (
                    MATCH,
                    note,
                    evidence(
                        init[0]["file"],
                        init[0]["line"],
                        f"{cls['name']}.__init__({kw}: {pm['annotation']})",
                    ),
                )
        if any(pm["name"].startswith("**") for pm in params):
            return (
                UNRESOLVED,
                f"`{cls['name']}` takes **kwargs, so this cannot be settled "
                f"by signature alone",
                None,
            )

    # Can this class even be contradicted? If it accepts arbitrary keywords, or
    # rewrites its own input before validation, then "not a declared field"
    # proves nothing. This single guard removed 8 of the 10 mismatches in the
    # first full-corpus run — all of them false.
    if why_open:
        return (
            UNRESOLVED,
            why_open + " — this cannot be settled by reading field declarations",
            evidence(cls["file"], cls["line"], f"class {cls['name']}"),
        )

    known = [f["name"] for f in cm.fields_of(cls)]
    if not known:
        return (UNRESOLVED, f"no fields or __init__ recorded for `{cls['name']}`", None)
    return (
        MISMATCH,
        f"The page passes `{kw}` to `{cls['name']}`. adk-python does not "
        f"define it (nearest: {', '.join(sorted(known)[:5])}).",
        evidence(cls["file"], cls["line"], f"class {cls['name']}"),
    )


from doctor.snippets import check_snippet_await  # noqa: E402

HANDLERS = {
    "snippet_await": check_snippet_await,
    "constructor_kwarg": check_constructor_kwarg,
    "field_required": check_field_required,
    "field_default": check_field_default,
    "symbol_exists": check_symbol_exists,
    "import_path": check_import_path,
    "param_exists": check_param_exists,
    "behavioral": check_behavioral,
}

# --- confidence -----------------------------------------------------------
# How much this row's LABEL should be trusted. Derived from real signals in the
# lookup, never asserted. For an UNVERIFIED row it answers a different but
# useful question: is this genuinely beyond a machine (HIGH), or is it a gap in
# our own checker that we could close (LOW)?

HIGH, MEDIUM, LOW = "HIGH", "MEDIUM", "LOW"

EXACT_TYPES = {"field_required", "field_default", "param_exists", "import_path"}


def grade(cm, claim, verdict, note, ev):
    ctype = claim.get("type")
    note = (note or "").lower()

    if verdict in (UNRESOLVED, NOT_CHECKED):
        if ctype == "behavioral":
            return (
                HIGH,
                "behaviour cannot be settled by a lookup — a human must read the code",
            )
        if "no checker" in note:
            return (
                LOW,
                "our checker has no rule for this claim type — a gap we could close",
            )
        if "ambiguous" in note or "share this name" in note:
            return MEDIUM, "the name is ambiguous; a smarter resolver might settle it"
        if "checker error" in note:
            return LOW, "the checker crashed — treat as unknown, not as a finding"
        return MEDIUM, "the referenced thing was not found in the code map"

    # --- settled verdicts ---
    reasons, level = [], HIGH

    # Absence of evidence is weaker than presence. This is the exact class that
    # produced our first false positive (`Agent`, a TypeAlias the scan missed).
    if ctype == "symbol_exists" and verdict == MISMATCH:
        level = MEDIUM
        reasons.append(
            "proving something does NOT exist is weaker than finding it; "
            "dynamically created names can be missed"
        )

    if "alias" in note:
        level = max(level, MEDIUM, key=[HIGH, MEDIUM, LOW].index)
        reasons.append("an alias had to be followed")
    if "re-exported" in note:
        level = max(level, MEDIUM, key=[HIGH, MEDIUM, LOW].index)
        reasons.append("found only as a re-export, not a definition")

    # Ambiguity in the subject name.
    subj = claim.get("subject", {})
    target = subj.get("class") or subj.get("function") or subj.get("name")
    n = len(cm.by_name.get(target, [])) if target else 0
    if n > 3:
        level = LOW
        reasons.append(f"`{target}` matches {n} symbols")
    elif n > 1:
        level = max(level, MEDIUM, key=[HIGH, MEDIUM, LOW].index)
        reasons.append(f"`{target}` matches {n} symbols")

    # An inherited field is one more hop of reasoning than a declared one.
    if ctype in ("field_required", "field_default") and subj.get("class"):
        cls, _ = cm.resolve_class(subj["class"])
        if cls:
            f = cm.find_field(cls, subj.get("field", ""))
            if f and f.get("inherited_from"):
                level = max(level, MEDIUM, key=[HIGH, MEDIUM, LOW].index)
                reasons.append(f"field is inherited from `{f['inherited_from']}`")

    if level == HIGH and not reasons:
        kind = "an exact lookup" if ctype in EXACT_TYPES else "a direct lookup"
        return HIGH, f"{kind} with a single unambiguous match"
    return level, "; ".join(reasons)


def run(cm, claims):
    results = []
    for c in claims:
        handler = HANDLERS.get(c.get("type"))
        if handler is None:
            level = UNRESOLVED if c.get("importance") == "high" else NOT_CHECKED
            verdict, note, ev = (
                level,
                f"no checker for claim type `{c.get('type')}`",
                None,
            )
        else:
            try:
                verdict, note, ev = handler(cm, c)
            except Exception as e:  # a crash must never become a verdict
                verdict, note, ev = UNRESOLVED, f"checker error: {e}", None

        # An unverifiable claim marked high importance is escalated.
        if verdict == NOT_CHECKED and c.get("importance") == "high":
            verdict = UNRESOLVED

        conf, conf_reason = grade(cm, c, verdict, note, ev)

        results.append(
            {
                **c,
                "verdict": verdict,
                "note": (note or "").strip(),
                "evidence": ev,
                "confidence": conf,
                "confidence_reason": conf_reason,
            }
        )
    return results


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    raw = json.loads(Path(sys.argv[1]).read_text())
    cm = CodeMap(raw)
    doc = json.loads(Path(sys.argv[2]).read_text())
    results = run(cm, doc["claims"])
    Path(sys.argv[3]).write_text(
        json.dumps(
            {
                "page": doc["page"],
                "source": doc.get("source"),
                "revision": raw.get("revision"),
                "coverage": doc.get("coverage"),
                "validation": doc.get("validation"),
                "results": results,
            },
            indent=1,
        )
    )

    tally = {}
    for r in results:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    print(f"{doc['page']}: {len(results)} claims")
    for k in (MATCH, MISMATCH, UNRESOLVED, NOT_CHECKED):
        print(f"  {k:24} {tally.get(k, 0)}")

    conf = {}
    for r in results:
        conf[r["confidence"]] = conf.get(r["confidence"], 0) + 1
    print(
        "  confidence: "
        + "  ".join(f"{k} {conf.get(k, 0)}" for k in (HIGH, MEDIUM, LOW))
    )
    for r in results:
        if r["verdict"] == MISMATCH:
            print(f"\n  MISMATCH  line {r['line']}: {r['text']}")
            print(f"         -> {r['note']}")
            print(f"         confidence {r['confidence']}: {r['confidence_reason']}")


if __name__ == "__main__":
    main()
