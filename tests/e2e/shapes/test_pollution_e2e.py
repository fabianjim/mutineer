"""Suites whose tests depend on running in the same process (slow: runs mutmut)

mutmut runs each mutant's tests in a fresh process, and Mutineer may split the stats run
over several. A test that passes only after another one ran in its process, or only once
per process, then passes or fails depending on how the tests were dealt, which Mutineer
doesn't support: it must block with the cause named rather than report false kills, and a
suite that is merely run once per process must get its real verdict.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

POLLUTED_TESTS = """\
import helper
from pkg.m import f, g


def test_a():
    helper.STATE["ready"] = True
    assert g(2) == 4


def test_b():
    assert helper.STATE.get("ready")
    f(1)
"""

POLLUTED_SPLIT_TESTS = (
    POLLUTED_TESTS
    + """

def test_a2():
    assert g(3) == 6
"""
)

RULE_FIRST_POLLUTED_TESTS = """\
import helper
import pytest
from pkg.m import f


def test_a():
    helper.STATE["ready"] = True
    f(1)


@pytest.mark.rule("PKG-001")
def test_b():
    assert helper.STATE.get("ready")
    f(1)
"""

TWICE_TESTS = """\
import helper
import pytest
from pkg.m import f, g


def test_a():
    assert g(2) == 4


@pytest.mark.rule("PKG-001")
def test_b():
    helper.STATE["n"] = helper.STATE.get("n", 0) + 1
    assert helper.STATE["n"] == 1
    f(1)
"""


def baseline_output(report: dict[str, Any]) -> str:
    (finding,) = report["findings"]
    return str(finding["evidence"]["output"])


@pytest.mark.parametrize(
    ("isolation", "children", "tests"),
    [
        ("fork", 1, POLLUTED_TESTS),
        ("forkserver", 1, POLLUTED_TESTS),
        ("fork", 2, POLLUTED_SPLIT_TESTS),
    ],
    ids=["one-child-fork", "one-child-forkserver", "dealt-into-one-child-fork"],
)
def test_test_pollution_inside_one_stats_child(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str, children: int, tests: str
) -> None:
    """test_a and test_b pass together in one stats child (with two children under
    ``fork``, the sorted ids are dealt as [test_a, test_b] and [test_a2]); every mutant of
    f then runs test_b alone, where it fails whatever the mutant did."""
    root = pkg_repo(tests, isolation=isolation)
    ran = shape(root, status="block", kinds=("baseline_failed",), children=children)
    assert ran.code == 2
    out = baseline_output(ran.report)
    assert "test pollution" in out
    assert "pkg.m.x_f" in out
    assert "test_b" in out
    assert ran.agent["instruction"].startswith("Stop")


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_test_pollution_that_shows_only_rule_first(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str
) -> None:
    """test_a sorts before the rule test test_b, so they pass in the stats run, but every
    mutant runs test_b first, alone, where it fails."""
    root = pkg_repo(RULE_FIRST_POLLUTED_TESTS, isolation=isolation, rules=("PKG-001",))
    ran = shape(root, status="block", kinds=("baseline_failed",), children=1)
    assert ran.code == 2
    assert "test pollution" in baseline_output(ran.report)


@pytest.mark.parametrize(
    ("isolation", "children"), [("fork", None), ("fork", 1), ("forkserver", None)]
)
def test_suite_that_passes_only_once_per_process(
    pkg_repo: Callable[..., Path],
    shape: Any,
    mutineer: Any,
    isolation: str,
    children: int | None,
) -> None:
    """Every mutant's tests see a fresh process, where test_b passes; under ``fork`` the
    launcher every mutant forks from must never run it, even with one stats child."""
    root = pkg_repo(TWICE_TESTS, isolation=isolation, rules=("PKG-001",))
    ran = shape(
        root,
        status="warn",
        kinds=("survivor_rule", "survivor_rule"),
        next_command="mutineer recheck --format agent",
        children=children,
    )
    assert ran.code == 0
    assert {f["evidence"]["function"] for f in ran.report["findings"]} == {"pkg.m.x_f"}
    assert ran.report["diff_score"] == {"killed": 2, "total": 4}

    code, again = mutineer(root, "recheck")
    assert code == 0
    assert again["status"] == "warn"
    assert sorted(f["kind"] for f in again["findings"]) == ["survivor_rule", "survivor_rule"]
