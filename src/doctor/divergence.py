"""Compare the same concept across ADK implementations.

Two things learned while building this, both of which shape what it reports:

1. **Name matching is not enough.** Python and Kotlin call it `LlmAgent`, Java
   calls it `LlmAgent`, Go calls it `llmagent.Config`. A comparison keyed on
   class name silently drops Go. Concepts therefore need an explicit mapping,
   which is a small hand-maintained file, not something to infer.

2. **A missing field is usually a roadmap, not a bug.** Python's `RunConfig` has
   28 fields where Kotlin has 3, because Kotlin has not shipped streaming. Fifty
   rows saying "Kotlin is missing X" is noise, and an implementation team told us
   as much. So the default report covers only fields that exist EVERYWHERE and
   behave differently — the cases where someone made a decision.

Usage: python3 divergence.py <concepts.json> [--include-missing]
"""

import json
import sys
from pathlib import Path

LANGS = ["python", "java", "kotlin", "go"]


def load(path):
    return json.loads(Path(path).read_text()) if Path(path).exists() else None


def find_class(cmap, name):
    if not cmap:
        return None
    hits = [s for s in cmap["symbols"] if s["kind"] == "class" and s["name"] == name]
    return hits[0] if hits else None


def norm(field_name):
    """snake_case and camelCase are the same concept spelled two ways."""
    out, up = [], False
    for ch in field_name:
        if ch == "_":
            up = True
            continue
        out.append(ch.upper() if up else ch.lower())
        up = False
    return "".join(out).lower()


def python_required_at(f):
    """The Python indexer stores a boolean; translate to the shared vocabulary."""
    if f.get("required_at"):
        return f["required_at"], f.get("fallback")
    return ("construction", "none") if f["required"] else ("never", "sentinel")


def compare(concept, maps, include_missing=False):
    per_lang = {}
    for lang in LANGS:
        cls = find_class(maps.get(lang), concept["classes"].get(lang, ""))
        if cls is None:
            continue
        fields = {}
        for f in cls["fields"]:
            ra, fb = (
                python_required_at(f)
                if lang == "python"
                else (f.get("required_at"), f.get("fallback"))
            )
            fields[norm(f["name"])] = {
                "name": f["name"],
                "required_at": ra,
                "fallback": fb,
                "type": f.get("annotation", ""),
                "line": f.get("line"),
                "file": f.get("file") or cls.get("file"),
            }
        per_lang[lang] = {"class": cls, "fields": fields}

    present = sorted(per_lang)
    if len(present) < 2:
        return None

    everywhere = set.intersection(*(set(per_lang[lang_]["fields"]) for lang_ in present))
    rows = []
    for key in sorted(everywhere):
        variants = {lang_: per_lang[lang_]["fields"][key] for lang_ in present}
        kinds = {v["required_at"] for v in variants.values()}
        if len(kinds) > 1:
            rows.append({"field": key, "kind": "enforcement", "variants": variants})

    missing = []
    if include_missing:
        union = set.union(*(set(per_lang[lang_]["fields"]) for lang_ in present))
        for key in sorted(union - everywhere):
            have = [lang_ for lang_ in present if key in per_lang[lang_]["fields"]]
            missing.append(
                {
                    "field": key,
                    "in": have,
                    "not_in": [lang_ for lang_ in present if lang_ not in have],
                }
            )

    return {
        "concept": concept["name"],
        "languages": present,
        "fields_compared": len(everywhere),
        "divergences": rows,
        "missing": missing,
    }


def main():
    concepts = json.loads(Path(sys.argv[1]).read_text())
    include_missing = "--include-missing" in sys.argv

    # Maps are given as lang=path pairs. Hardcoding filenames in the working
    # directory only worked from one specific checkout.
    maps = {}
    for arg in sys.argv[2:]:
        if "=" in arg and not arg.startswith("--"):
            lang, _, path = arg.partition("=")
            maps[lang] = load(path)
    if not maps:
        for lang, default in (("python", "code_map.json"),
                              ("kotlin", "code_map_kotlin.json"),
                              ("java", "code_map_java.json"),
                              ("go", "code_map_go.json")):
            m = load(default)
            if m:
                maps[lang] = m

    total = 0
    for concept in concepts:
        r = compare(concept, maps, include_missing)
        if not r:
            print(f"\n{concept['name']}: fewer than two implementations found")
            continue
        print(f"\n{'=' * 68}\n{r['concept']}   ({', '.join(r['languages'])})")
        print(f"  fields present in every implementation: {r['fields_compared']}")
        if not r["divergences"]:
            print("  no enforcement differences")
        for d in r["divergences"]:
            total += 1
            print(f"\n  ** {d['field']} — enforced differently")
            for lang, v in d["variants"].items():
                print(
                    f"       {lang:8} {v['name']:24} {v['required_at']:12} "
                    f"fallback={v['fallback'] or '-':16} {v['type'][:26]}"
                )
        if include_missing and r["missing"]:
            print(
                f"\n  not present everywhere ({len(r['missing'])} fields, "
                f"usually a roadmap difference rather than a defect):"
            )
            for m in r["missing"][:8]:
                print(f"       {m['field']:26} only in {', '.join(m['in'])}")

    print(
        f"\n{'=' * 68}\n{total} enforcement divergences across {len(concepts)} concepts"
    )


if __name__ == "__main__":
    main()
