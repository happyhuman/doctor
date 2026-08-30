"""Snippet checks — every false positive this found, frozen.

Each case below was a wrong verdict the check produced against real ADK docs
before it was corrected. They are the difference between a check that finds five
real bugs with no noise and one nobody trusts.
"""

import pytest

from doctor.snippets import async_names, find_unawaited


def _claims(src, code_map):
    return find_unawaited(("```python\n" + src + "\n```").splitlines(), code_map)[0]


def test_unawaited_async_call_is_flagged(code_map_data):
    c = _claims("session = session_service.create_session(app_name='x')",
                code_map_data)
    assert any("create_session" in x["text"] for x in c)


def test_awaited_call_is_not_flagged(code_map_data):
    c = _claims("session = await session_service.create_session(app_name='x')",
                code_map_data)
    assert not c


def test_locally_defined_name_is_not_flagged(code_map_data):
    """A snippet defining its own `call_agent` is not calling the package's.

    This produced a confident false positive on llm-agents.md.
    """
    c = _claims("def call_agent(q):\n    return q\n\ncall_agent('hi')",
                code_map_data)
    assert not c


def test_third_party_import_is_not_flagged(code_map_data):
    """`build` from googleapiclient is not this package's async `build`."""
    c = _claims("from googleapiclient.discovery import build\n"
                "service = build('calendar', 'v3')", code_map_data)
    assert not c


def test_async_generator_is_never_a_mismatch(code_map_data, cm):
    """`run_async` returns an async generator — you iterate it, never await it.

    It is also genuinely ambiguous here: 52 definitions, some coroutines and
    some generators. The honest answer is to abstain, not to flag. Treating
    every one as a coroutine reported correct documentation as broken.
    """
    from doctor.check import run

    for c in _claims("events = runner.run_async(session_id='s', user_id='u')",
                     code_map_data):
        if "run_async" not in c["text"]:
            continue
        v = run(cm, [{"id": "t", "importance": "high", **c}])[0]["verdict"]
        assert v != "MISMATCH", "an async generator must not be flagged"


def test_asyncio_run_consumes_the_coroutine(code_map_data):
    c = _claims("import asyncio\n"
                "asyncio.run(session_service.create_session(app_name='x'))",
                code_map_data)
    assert not c


def test_pure_async_generators_are_not_awaitable_names(code_map_data):
    """A name that is ONLY ever an async generator must never be proposed."""
    gens = {s["name"] for s in code_map_data["symbols"]
            if s.get("is_async_generator")}
    plain = {s["name"] for s in code_map_data["symbols"]
             if s.get("is_async") and not s.get("is_async_generator")}
    pure = gens - plain
    if not pure:
        pytest.skip("no purely-generator names in this code map")
    assert not (pure & set(async_names(code_map_data)))


def test_unparseable_fence_is_counted_not_guessed(code_map_data):
    """Doc snippets are usually fragments. A fence that will not parse is
    skipped and counted, never reported as clean."""
    lines = "```python\nthis is ... not python(\n```".splitlines()
    claims, stats = find_unawaited(lines, code_map_data)
    assert claims == []
    assert stats["python_fences_unparseable"] == 1
