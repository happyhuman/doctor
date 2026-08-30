"""Shared fixtures.

Most tests need a Code Map. Building one needs a checkout of the codebase under
test, so tests that require it skip cleanly when it is absent rather than
failing — this repo should be clonable and testable without first cloning ADK.

Point DOCTOR_TEST_MAP at a prebuilt map, or DOCTOR_TEST_SRC at a source tree and
one will be built on the fly.
"""

import json
import os
from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def code_map_data():
    prebuilt = os.environ.get("DOCTOR_TEST_MAP")
    if prebuilt and Path(prebuilt).exists():
        return json.loads(Path(prebuilt).read_text())

    src = os.environ.get("DOCTOR_TEST_SRC")
    if src and Path(src).exists():
        from doctor.indexers import python as idx

        return idx.build(Path(src))

    pytest.skip(
        "set DOCTOR_TEST_MAP or DOCTOR_TEST_SRC to run "
        "(e.g. DOCTOR_TEST_SRC=/path/to/adk-python/src/google/adk)"
    )


@pytest.fixture(scope="session")
def cm(code_map_data):
    from doctor.check import CodeMap

    return CodeMap(code_map_data)


@pytest.fixture(scope="session")
def index(code_map_data):
    from doctor.validate import Index

    return Index(code_map_data)


@pytest.fixture
def verdict(cm):
    """Run one claim through the checker and return just the verdict."""
    from doctor.check import run

    def _verdict(claim):
        base = {"id": "t", "line": 1, "text": "t", "importance": "high"}
        return run(cm, [{**base, **claim}])[0]["verdict"]

    return _verdict
