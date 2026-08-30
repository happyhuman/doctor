"""Variant identity — so a measurement can be traced back to the code that produced it.

Doctor is a set of algorithms being compared, not one fixed program. Detection
rates only mean something if you can say *which* implementation produced them
and go back to it later.

Every run stamps three things onto every row of findings.csv:

    doctor_version   the semantic version, e.g. "0.2.0"
    doctor_variant   a human name for the algorithm, e.g. "probe-first"
    doctor_commit    the git commit the run was made from

The commit is the one that matters. A variant name is a label a person chose; a
commit is the code. `git checkout <commit>` reproduces any published number, and
tagging each variant makes them findable without digging through history.

Set the variant with DOCTOR_VARIANT, or let it default to the version.
"""

from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

from doctor import __version__

VARIANT_NAME = os.environ.get("DOCTOR_VARIANT", "")


@lru_cache(maxsize=1)
def git_commit(short: bool = True) -> str:
    """The commit this code is running from, plus a dirty marker.

    A number measured against uncommitted changes is not reproducible, so say so
    rather than quietly implying it is.
    """
    root = Path(__file__).resolve().parents[2]
    try:
        out = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "rev-parse",
                "--short" if short else "HEAD",
                "HEAD",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        commit = out.stdout.strip().split("\n")[0]
        if not commit:
            return "unknown"
        dirty = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return commit + ("-dirty" if dirty.stdout.strip() else "")
    except Exception:
        return "unknown"


def variant() -> str:
    return VARIANT_NAME or f"v{__version__}"


def stamp() -> dict:
    """Identity to attach to a run's output."""
    return {
        "doctor_version": __version__,
        "doctor_variant": variant(),
        "doctor_commit": git_commit(),
    }


def describe() -> str:
    s = stamp()
    return f"{s['doctor_variant']} (v{s['doctor_version']} @ {s['doctor_commit']})"
