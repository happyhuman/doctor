"""Check the code inside documentation, not just the prose around it.

A page's snippets make claims too — that this import works, that this call is
spelled this way, that this example runs. None of that is currently checked, and
it is the one category Doctor scores zero on.

The first check here is unawaited async calls. `session_service.create_session(...)`
without `await` returns a coroutine and the example raises on the first line.
This is a real bug in ADK's own docs (llm-agents.md:819) and a whole class of
seeded errors none of which the deterministic checker caught.

It is done by parsing, not by running. The code map already records `is_async`
for every function, so a call to a known-async name that is not inside an
`await` is decidable from the syntax tree. That means no sandbox, no
dependencies, and no confusion between "this snippet is wrong" and "this snippet
is a fragment" — which is what makes executing doc snippets unreliable.

Fragments are the normal case in documentation, so anything that cannot be
parsed is skipped and counted, never guessed at.
"""

from __future__ import annotations

import ast
import re
import textwrap

FENCE = re.compile(r"^(\s*)```+\s*([A-Za-z0-9_+-]*)")

# Async in name only — these are not the ADK coroutines we care about, and
# flagging them would be noise.
IGNORE = {"main", "run", "get", "post", "call", "send", "close", "start",
          # Too generic to attribute to this package with any confidence. Every
          # one of these is also a method on something third-party.
          "build", "refresh", "execute", "list", "create", "update", "delete",
          "connect", "invoke", "process", "handle", "load", "save", "read",
          "write", "fetch", "query", "search", "add", "remove", "append"}


def python_fences(lines):
    """(first_content_line, source) for each python fence."""
    out, open_at, indent, body = [], None, None, []
    for i, ln in enumerate(lines):
        m = FENCE.match(ln)
        if m:
            ind, lang = len(m.group(1)), (m.group(2) or "").lower()
            if open_at is None:
                open_at = i + 2 if lang in ("python", "py") else -1
                indent, body = ind, []
                continue
            if ind == indent:
                if open_at not in (None, -1) and body:
                    out.append((open_at, "\n".join(body)))
                open_at, indent, body = None, None, []
                continue
        if open_at not in (None, -1):
            body.append(ln)
    if open_at not in (None, -1) and body:
        out.append((open_at, "\n".join(body)))
    return out


def async_names(code_map) -> dict[str, str]:
    """Names of functions declared `async def`, mapped to where they live."""
    out = {}
    for s in code_map.get("symbols", []):
        if (s.get("is_async") and not s.get("is_async_generator")
                and s["name"] not in IGNORE):
            out.setdefault(s["name"], f"{s['file']}:{s['line']}")
    return out


class _AwaitScan(ast.NodeVisitor):
    """Find calls to async functions that are not awaited.

    A call is fine if it sits inside an `await`, is passed to something that
    consumes a coroutine (`asyncio.run`, `gather`, `create_task`), or is
    iterated with `async for`. Anything else is a bug in the example.
    """

    CONSUMERS = {
        "run",
        "gather",
        "create_task",
        "ensure_future",
        "wait",
        "wait_for",
        "run_until_complete",
        "as_completed",
        "to_thread",
    }

    def __init__(self, names):
        self.names = names
        self.found = []
        self._ok: set[int] = set()

    def visit_Await(self, node):
        self._mark(node.value)
        self.generic_visit(node)

    def visit_AsyncFor(self, node):
        self._mark(node.iter)
        self.generic_visit(node)

    def visit_Call(self, node):
        fn = node.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if name in self.CONSUMERS:
            for arg in node.args:
                self._mark(arg)
        self.generic_visit(node)

    def _mark(self, node):
        if isinstance(node, ast.Call):
            self._ok.add(id(node))

    def collect(self, tree):
        self.visit(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or id(node) in self._ok:
                continue
            fn = node.func
            name = getattr(fn, "attr", None) or getattr(fn, "id", None)
            if name in self.names:
                self.found.append((node.lineno, name))
        return self.found


def find_unawaited(lines, code_map):
    """Claims of type `snippet_await`, one per unawaited async call.

    Returns (claims, stats). Stats record how many fences parsed, because a
    clean result has to be distinguishable from having looked at nothing.
    """
    names = async_names(code_map)
    claims, parsed, skipped = [], 0, 0

    for start, src in python_fences(lines):
        try:
            tree = ast.parse(textwrap.dedent(src))
            parsed += 1
        except SyntaxError:
            skipped += 1  # a fragment, which is normal in docs
            continue
        # A snippet that defines its own `call_agent` is not calling ADK's.
        # Without this, a name collision with an unrelated internal function
        # produces a confident false positive — which is how these tools die.
        # Names the snippet imports from somewhere that is not this package
        # belong to that library, not to us. `build` from googleapiclient and
        # `refresh` from google.auth were both flagged as unawaited ADK calls.
        foreign = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module:
                if not n.module.startswith("google.adk"):
                    foreign |= {a.asname or a.name for a in n.names}
            elif isinstance(n, ast.Import):
                for a in n.names:
                    if not a.name.startswith("google.adk"):
                        foreign.add((a.asname or a.name).split(".")[0])

        local = {n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        local |= {t.id for n in ast.walk(tree)
                  if isinstance(n, ast.Assign)
                  for t in n.targets if isinstance(t, ast.Name)}
        visible = {k: v for k, v in names.items()
                   if k not in local and k not in foreign}

        for rel_line, name in _AwaitScan(visible).collect(tree):
            line = min(start + rel_line - 1, len(lines))
            claims.append(
                {
                    "line": line,
                    "end_line": line,
                    "text": f"The example calls `{name}(...)` without awaiting it.",
                    "type": "snippet_await",
                    "subject": {"function": name},
                    "language": "python",
                    "source": "adk-python",
                    "importance": "high",
                    "extractor": "snippet",
                }
            )
    return claims, {
        "python_fences_parsed": parsed,
        "python_fences_unparseable": skipped,
    }


def check_snippet_await(cm, claim):
    """Settle a `snippet_await` claim from the code map.

    A MISMATCH here says the example as written will raise, which is about as
    unambiguous as a documentation defect gets.
    """
    from doctor.check import MISMATCH, UNRESOLVED, evidence

    name = (claim.get("subject") or {}).get("function")
    hits = [s for s in cm.symbols
            if s["name"] == name and s.get("is_async")
            and not s.get("is_async_generator")]
    if not hits:
        return UNRESOLVED, f"`{name}` is not a known async function", None

    # Counting definitions is the wrong guard here, and it blocked every true
    # finding: `create_session` has 11 definitions and all 11 are `async def`.
    # Not knowing WHICH one the page means says nothing about WHETHER to await
    # it. The only ambiguity that matters is a name that is async in one place
    # and sync in another.
    same = [x for x in cm.symbols if x["name"] == name]
    sync = [x for x in same
            if not x.get("is_async") or x.get("is_async_generator")]
    if sync:
        return (
            UNRESOLVED,
            f"`{name}` has both async ({len(hits)}) and sync ({len(sync)}) "
            f"definitions, so a bare call cannot be judged",
            None,
        )

    s = sorted(hits, key=lambda h: len(h["module"]))[0]
    where = (f"all {len(hits)} definitions of it are async"
             if len(hits) > 1 else "it is declared `async def`")
    return (
        MISMATCH,
        f"The example calls `{name}(...)` without `await`, but {where}, so it "
        f"returns a coroutine and the example raises.",
        evidence(s["file"], s["line"], f"async def {s['qualname']}(...)"),
    )
