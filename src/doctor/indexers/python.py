"""Build a map of a Python codebase: every public symbol, where it lives, and
what it looks like. Pure stdlib AST — no imports of the target package, so
optional dependencies can't break the scan.

Usage: python3 index_code.py <src_root> <out.json>
"""

import ast
import json
import subprocess
import sys
from pathlib import Path

# Sentinel for "this parameter/field has no default", distinct from a None default.
NO_DEFAULT = "\x00NO_DEFAULT\x00"


def literal(node):
    """Render a default-value expression back to readable source."""
    if node is None:
        return NO_DEFAULT
    try:
        return ast.unparse(node)
    except Exception:
        return "<unparseable>"


def annotation(node):
    if node is None:
        return None
    try:
        return ast.unparse(node)
    except Exception:
        return None


def is_required_field(value):
    """Is a class-level annotated field required?

    Required means "the caller must supply it" — i.e. there is no usable default.

    The subtle case is pydantic's `Field(...)`. `x: str = Field(description='..')`
    looks like it has a default because there is an assignment, but it supplies
    no value, so pydantic treats it as REQUIRED. Getting this backwards marks
    ~60 fields in adk-python as optional and produces confident false mismatches
    against documentation that is actually correct.

    Note `Optional[X]` does NOT imply a default under pydantic v2 — optionality
    of the *type* and optionality of the *argument* are different things.
    """
    if value is None:
        return True  # bare annotation
    if isinstance(value, ast.Constant) and value.value is Ellipsis:
        return True  # x: str = ...

    if isinstance(value, ast.Call):
        fn = value.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", "")
        if name in ("Field", "PrivateAttr"):
            for kw in value.keywords:
                if kw.arg in ("default", "default_factory"):
                    # default=... is still required
                    if (
                        kw.arg == "default"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is Ellipsis
                    ):
                        return True
                    return False
            # a positional first argument is the default, unless it is `...`
            if value.args:
                a = value.args[0]
                return isinstance(a, ast.Constant) and a.value is Ellipsis
            return True  # Field() with no default
        return False  # some other call = a value

    return False  # a literal default


def params_of(fn):
    """Extract parameters of a FunctionDef with defaults and required-ness."""
    a = fn.args
    out = []

    posonly = list(a.posonlyargs)
    regular = list(a.args)
    positional = posonly + regular
    # defaults align to the TAIL of positional args
    pad = [None] * (len(positional) - len(a.defaults))
    pos_defaults = pad + list(a.defaults)

    for arg, dflt in zip(positional, pos_defaults, strict=False):
        out.append(
            {
                "name": arg.arg,
                "annotation": annotation(arg.annotation),
                "default": literal(dflt),
                "required": dflt is None,
                "kind": "positional",
            }
        )

    if a.vararg:
        out.append(
            {
                "name": "*" + a.vararg.arg,
                "annotation": annotation(a.vararg.annotation),
                "default": NO_DEFAULT,
                "required": False,
                "kind": "vararg",
            }
        )

    for arg, dflt in zip(a.kwonlyargs, a.kw_defaults, strict=False):
        out.append(
            {
                "name": arg.arg,
                "annotation": annotation(arg.annotation),
                "default": literal(dflt),
                "required": dflt is None,
                "kind": "keyword-only",
            }
        )

    if a.kwarg:
        out.append(
            {
                "name": "**" + a.kwarg.arg,
                "annotation": annotation(a.kwarg.annotation),
                "default": NO_DEFAULT,
                "required": False,
                "kind": "kwarg",
            }
        )

    return out


def decorator_names(node):
    names = []
    for d in node.decorator_list:
        try:
            names.append(ast.unparse(d))
        except Exception:
            pass
    return names


class Indexer(ast.NodeVisitor):
    def __init__(self, module, relpath, source_lines):
        self.module = module
        self.relpath = relpath
        self.lines = source_lines
        self.symbols = []
        self.exports = []
        self.aliases = []
        self.reexports = []
        self._class_stack = []

    def _loc(self, node):
        return {"file": self.relpath, "line": node.lineno}

    def _source_slice(self, node, max_lines=40):
        start = node.lineno - 1
        end = min(getattr(node, "end_lineno", node.lineno), start + max_lines)
        return "".join(self.lines[start:end])

    def visit_ClassDef(self, node):
        qual = ".".join([c["name"] for c in self._class_stack] + [node.name])
        bases = []
        for b in node.bases:
            try:
                bases.append(ast.unparse(b))
            except Exception:
                pass

        # Two things make a class's declared fields a LIE about what it accepts,
        # and both are why the first corpus run produced 8 false positives out of
        # 10 mismatches:
        #   * model_config = ConfigDict(extra="allow"/"ignore") -> takes anything
        #   * @model_validator(mode="before")  -> rewrites its own input, so a
        #     kwarg that is not a field can still be valid (Event(message=...)
        #     is routed to .content by exactly such a validator)
        config_extra = None
        has_before_validator = False
        for st in node.body:
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    if getattr(t, "id", None) == "model_config" and isinstance(
                            st.value, ast.Call):
                        for kw in st.value.keywords:
                            if kw.arg == "extra" and isinstance(kw.value, ast.Constant):
                                config_extra = kw.value.value
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in st.decorator_list:
                    try:
                        txt = ast.unparse(d)
                    except Exception:
                        continue
                    if "model_validator" in txt and "before" in txt:
                        has_before_validator = True

        entry = {
            "kind": "class",
            "config_extra": config_extra,
            "has_before_validator": has_before_validator,
            "name": node.name,
            "qualname": qual,
            "module": self.module,
            "bases": bases,
            "docstring": ast.get_docstring(node),
            "fields": [],
            "decorators": decorator_names(node),
            **self._loc(node),
        }

        # Class-level annotated assignments = pydantic / dataclass fields
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                fname = stmt.target.id
                if fname.startswith("_"):
                    continue
                entry["fields"].append(
                    {
                        "name": fname,
                        "annotation": annotation(stmt.annotation),
                        "default": literal(stmt.value),
                        "required": is_required_field(stmt.value),
                        "line": stmt.lineno,
                    }
                )

        self.symbols.append(entry)
        self._class_stack.append(entry)
        self.generic_visit(node)
        self._class_stack.pop()

    def _visit_fn(self, node, is_async):
        qual = ".".join([c["name"] for c in self._class_stack] + [node.name])
        self.symbols.append(
            {
                "kind": "method" if self._class_stack else "function",
                "name": node.name,
                "qualname": qual,
                "module": self.module,
                "owner": self._class_stack[-1]["name"] if self._class_stack else None,
                "is_async": is_async,
                # An `async def` with a `yield` is an async generator: you
                # iterate it with `async for` and must NOT await the call.
                # Treating one as a coroutine produced a false positive on
                # `runner.run_async(...)`, which the docs use correctly.
                "is_async_generator": is_async and any(
                    isinstance(x, (ast.Yield, ast.YieldFrom))
                    for x in ast.walk(node)),
                "params": params_of(node),
                "returns": annotation(node.returns),
                "docstring": ast.get_docstring(node),
                "decorators": decorator_names(node),
                "source": self._source_slice(node),
                **self._loc(node),
            }
        )
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self._visit_fn(node, False)

    def visit_AsyncFunctionDef(self, node):
        self._visit_fn(node, True)

    def _record_alias(self, name, value, node):
        """Module-level `X = Y` where Y is a bare name -> X is an alias for Y."""
        if self._class_stack or not isinstance(value, ast.Name):
            return
        self.aliases.append(
            {
                "alias": name,
                "target": value.id,
                "module": self.module,
                **self._loc(node),
            }
        )

    def visit_Assign(self, node):
        for t in node.targets:
            if isinstance(t, ast.Name) and t.id == "__all__":
                try:
                    for v in ast.literal_eval(node.value):
                        self.exports.append(v)
                except Exception:
                    pass
            elif isinstance(t, ast.Name):
                # CallbackContext = Context
                self._record_alias(t.id, node.value, node)
        self.generic_visit(node)

    def visit_AnnAssign(self, node):
        # Agent: TypeAlias = LlmAgent  — annotated, so it is NOT an ast.Assign.
        # Missing this is a classic source of false "symbol does not exist" reports.
        if isinstance(node.target, ast.Name) and node.value is not None:
            self._record_alias(node.target.id, node.value, node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node):
        # Re-exports:  from .agents.llm_agent import Agent
        if not self._class_stack:
            for a in node.names:
                if a.name != "*":
                    self.reexports.append(
                        {
                            "name": a.asname or a.name,
                            "origin": a.name,
                            "module": self.module,
                            **self._loc(node),
                        }
                    )
        self.generic_visit(node)


def git_revision(path: Path):
    """The commit the map was built from. Evidence links pin to this, never to
    `main` — line numbers move fast (LlmAgent.model moved 251 -> 285 in a day)."""
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=15)
        return out.stdout.strip() or None
    except Exception:
        return None


def build(src_root: Path):
    symbols, exports, aliases, reexports, failures = [], {}, [], [], []
    modules = []

    for path in sorted(src_root.rglob("*.py")):
        rel = str(path.relative_to(src_root.parent))
        module = str(path.relative_to(src_root).with_suffix("")).replace("/", ".")
        module = module.removesuffix(".__init__")
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except Exception as e:
            failures.append({"file": rel, "error": str(e)})
            continue

        modules.append(module)
        ix = Indexer(module, rel, text.splitlines(keepends=True))
        ix.visit(tree)
        symbols.extend(ix.symbols)
        aliases.extend(ix.aliases)
        reexports.extend(ix.reexports)
        if ix.exports:
            exports[module] = ix.exports

    # name -> list of symbols with that name (this is where ambiguity shows up)
    by_name = {}
    for s in symbols:
        by_name.setdefault(s["name"], []).append(len(by_name))

    return {
        "revision": git_revision(src_root),
        "indexed_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc).isoformat(timespec="seconds"),
        "language": "python",
        "modules": sorted(set(modules)),
        "symbols": symbols,
        "exports": exports,
        "aliases": aliases,
        "reexports": reexports,
        "parse_failures": failures,
    }


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    src_root = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2])
    index = build(src_root)
    out.write_text(json.dumps(index, indent=1))

    syms = index["symbols"]
    kinds = {}
    for s in syms:
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
    names = {}
    for s in syms:
        names.setdefault(s["name"], []).append(s)
    ambiguous = sum(1 for v in names.values() if len(v) > 1)

    print(f"wrote {out}")
    print(f"  revision       {index['revision']}")
    print(f"  symbols        {len(syms)}  {kinds}")
    print(f"  unique names   {len(names)}  (ambiguous: {ambiguous})")
    print(f"  modules        {len(index['modules'])}")
    print(f"  aliases        {len(index['aliases'])}")
    print(f"  re-exports     {len(index['reexports'])}")
    print(f"  __all__ blocks {len(index['exports'])}")
    print(f"  parse failures {len(index['parse_failures'])}")


if __name__ == "__main__":
    main()
