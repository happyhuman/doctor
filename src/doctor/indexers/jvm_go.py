"""Indexers for Kotlin, Java and Go, writing the SAME Code Map format as Python.

The point of this file is to test the central claim of the design: that one
schema can hold five languages, so adding a language is a new *producer* and
never a change to consumers. If that claim fails, the five-language plan fails
with it.

These are deliberately shallow — declaration-level parsing, not full compilers.
That is enough to answer "does this exist" and "must the caller supply it",
which is what documentation claims are about.

The interesting part is `required_at` / `fallback` rather than a boolean.
Reviewing the worked example showed that `LlmAgent.model` is "required" in four
different ways across four languages, and a single flag flattens that into a
coin toss:

    python  optional      inherits, then a framework default
    java    construction  throws IllegalStateException
    kotlin  compile       won't compile (but the Builder throws at build())
    go      never         no validation at all

Usage: python3 index_jvm_go.py <kotlin|java|go> <src_root> <out.json>
"""

import json
import re
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------- Kotlin ----
KT_CLASS = re.compile(
    r"^\s*(?:@\w+\s+)*(?:public\s+|internal\s+|abstract\s+|open\s+|data\s+|sealed\s+)*"
    r"class\s+([A-Z][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*(\()?"
)
KT_PARAM = re.compile(
    r"^\s*(?:@\w+\s+)*(?:override\s+)?(?:val|var)?\s*([a-zA-Z_][A-Za-z0-9_]*)\s*:"
    r"\s*([^,=]+?)\s*(=\s*(.+?))?\s*,?\s*$"
)

# ------------------------------------------------------------------ Java ----
JV_CLASS = re.compile(
    r"^\s*(?:public\s+|abstract\s+|final\s+|static\s+)*class\s+([A-Z][A-Za-z0-9_]*)"
)
JV_FIELD = re.compile(
    r"^\s*private\s+(?:final\s+)?([A-Za-z0-9_<>,?\[\]. ]+?)\s+([a-z][A-Za-z0-9_]*)\s*;"
)

# `this.x = requireNonNullElse(builder.x, false);` is a builder default. Without
# reading these, every non-Optional field looks required, which produced four
# false divergences out of five in the first cross-language report.
JV_DEFAULT = re.compile(
    r"this\.([a-z][A-Za-z0-9_]*)\s*=\s*(?:requireNonNullElse|firstNonNull)\s*\("
    r"[^,]+,\s*([^)]+)\)")
JV_OPTIONAL_OF = re.compile(
    r"this\.([a-z][A-Za-z0-9_]*)\s*=\s*Optional\.ofNullable\(")

# -------------------------------------------------------------------- Go ----
GO_STRUCT = re.compile(r"^\s*type\s+([A-Z][A-Za-z0-9_]*)\s+struct\s*\{")
GO_FIELD = re.compile(r"^\s*([A-Z][A-Za-z0-9_]*)\s+([^`/]+?)\s*(?:`.*`)?\s*$")


def revision(path):
    try:
        r = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        return r.stdout.strip() or None
    except Exception:
        return None


def field(name, annotation, default, required_at, fallback, line, file):
    """One row of the shared schema.

    `required` is kept for compatibility with the Python indexer and the
    existing checker, but `required_at` is the honest answer.
    """
    return {
        "name": name,
        "annotation": (annotation or "").strip(),
        "default": default if default is not None else "\x00NO_DEFAULT\x00",
        "required": required_at in ("compile", "construction"),
        "required_at": required_at,  # compile | construction | first-use | never
        "fallback": fallback,  # none | sentinel | framework-default | throws
        "line": line,
        "file": file,
    }


def index_kotlin(root):
    """Primary-constructor parameters. A parameter with no `=` must be supplied,
    and the compiler enforces it — the strongest form of required there is."""
    symbols = []
    for path in sorted(Path(root).rglob("*.kt")):
        if "/test" in str(path).lower():
            continue
        rel = str(path.relative_to(Path(root).parent))
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        i = 0
        while i < len(lines):
            m = KT_CLASS.match(lines[i])
            if not m:
                i += 1
                continue
            cls, has_ctor = m.group(1), m.group(2)
            entry = {
                "kind": "class",
                "name": cls,
                "qualname": cls,
                "module": rel,
                "file": rel,
                "line": i + 1,
                "bases": [],
                "fields": [],
                "language": "kotlin",
            }
            if has_ctor:
                depth, j = 1, i + 1
                while j < len(lines) and depth > 0:
                    ln = lines[j]
                    depth += ln.count("(") - ln.count(")")
                    if depth <= 0:
                        break
                    p = KT_PARAM.match(ln)
                    if p:
                        nm, typ, _, dflt = p.groups()
                        entry["fields"].append(
                            field(
                                nm,
                                typ,
                                dflt,
                                "never" if dflt else "compile",
                                "sentinel" if dflt else "none",
                                j + 1,
                                rel,
                            )
                        )
                    j += 1
                i = j
            symbols.append(entry)
            i += 1
    return symbols


def index_java(root):
    """Private fields. `Optional<T>` marks a value the framework tolerates being
    absent at construction — but see the LlmAgent case: absent at *use* time it
    throws, so the declaration alone does not settle requiredness."""
    symbols = []
    for path in sorted(Path(root).rglob("*.java")):
        if "/test" in str(path).lower():
            continue
        rel = str(path.relative_to(Path(root).parent))
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        # Defaults assigned in the constructor, keyed by field name.
        defaults = {m.group(1): m.group(2).strip()
                    for m in JV_DEFAULT.finditer(text)}
        nullable = {m.group(1) for m in JV_OPTIONAL_OF.finditer(text)}
        cur = None
        for n, ln in enumerate(lines):
            m = JV_CLASS.match(ln)
            if m:
                cur = {
                    "kind": "class",
                    "name": m.group(1),
                    "qualname": m.group(1),
                    "module": rel,
                    "file": rel,
                    "line": n + 1,
                    "bases": [],
                    "fields": [],
                    "language": "java",
                }
                symbols.append(cur)
                continue
            if cur is None:
                continue
            f = JV_FIELD.match(ln)
            if f:
                typ, nm = f.group(1).strip(), f.group(2)
                dflt = defaults.get(nm)
                if dflt is not None:
                    required_at, fallback = "never", "sentinel"
                elif typ.startswith("Optional<") or nm in nullable:
                    # Tolerated at construction. Whether it throws later is a
                    # runtime question this parser cannot answer — say so rather
                    # than guess, because LlmAgent.model does throw at use.
                    required_at, fallback = "never", "unknown-at-use"
                else:
                    required_at, fallback = "construction", "none"
                cur["fields"].append(
                    field(nm, typ, dflt, required_at, fallback, n + 1, rel))
    return symbols


def index_go(root):
    """Struct fields. Go has no required fields at all — a zero value is always
    available — so `required_at` is `never` and any enforcement is hand-written."""
    symbols = []
    for path in sorted(Path(root).rglob("*.go")):
        if "_test.go" in str(path):
            continue
        rel = str(path.relative_to(Path(root).parent))
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        cur = None
        for n, ln in enumerate(lines):
            m = GO_STRUCT.match(ln)
            if m:
                cur = {
                    "kind": "class",
                    "name": m.group(1),
                    "qualname": m.group(1),
                    "module": rel,
                    "file": rel,
                    "line": n + 1,
                    "bases": [],
                    "fields": [],
                    "language": "go",
                }
                symbols.append(cur)
                continue
            if cur is None:
                continue
            if ln.strip().startswith("}"):
                cur = None
                continue
            f = GO_FIELD.match(ln)
            if f and not ln.strip().startswith("//"):
                cur["fields"].append(
                    field(f.group(1), f.group(2), None, "never", "none", n + 1, rel)
                )
    return symbols


INDEXERS = {"kotlin": index_kotlin, "java": index_java, "go": index_go}


def main():
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    lang, root, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    symbols = INDEXERS[lang](root)
    index = {
        "revision": revision(root),
        "language": lang,
        "modules": sorted({s["module"] for s in symbols}),
        "symbols": symbols,
        "exports": {},
        "aliases": [],
        "reexports": [],
        "parse_failures": [],
    }
    out.write_text(json.dumps(index, indent=1))
    nf = sum(len(s["fields"]) for s in symbols)
    print(f"wrote {out}")
    print(f"  revision   {index['revision']}")
    print(f"  classes    {len(symbols)}")
    print(f"  fields     {nf}")


if __name__ == "__main__":
    main()
