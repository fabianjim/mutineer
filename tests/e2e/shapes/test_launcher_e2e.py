"""Suites that trip the launcher's own steps around mutmut (slow: runs mutmut)

Around mutmut's run the launcher lists the tests, splits the stats run over children, scopes
the forced-fail run to the covering tests and checks unmutated the covering tests of each
function with no survivor. When one of those steps fails, the report must show why, with
the failing process's own output; when it falls back, the verdict must be the real one.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

CRASHING_STATS_TESTS = """\
import os

from pkg.m import f, g


def test_crash(capsys):
    if os.environ.get("MUTANT_UNDER_TEST") == "stats":
        with capsys.disabled():
            print("leaving the stats child early")
        os._exit(3)
    assert f(1) == 2


def test_g():
    assert g(2) == 4
"""

LISTING_ONLY_COLLECTION_ERROR = """\
import os

from pkg.m import f, g

if os.path.basename(os.getcwd()) == "mutants":
    raise RuntimeError("this module can't be collected")


def test_f():
    assert f(1) == 2
"""

STATS_ONLY_COLLECTION_ERROR = """\
import os

if os.environ.get("MUTANT_UNDER_TEST") == "stats":
    raise RuntimeError("only mutmut's stats run sees this")


def test_fine():
    pass
"""

FG_TESTS = """\
from pkg.m import f, g


def test_f():
    assert f(1) == 2


def test_g():
    assert g(2) == 4
"""

CRASHING_CHECK_TESTS = """\
import os

from pkg.m import f, g


def test_f():
    f(1)


def test_g(capsys):
    if os.environ.get("MUTANT_UNDER_TEST") == "":
        with capsys.disabled():
            print("leaving the unmutated check early")
        os._exit(3)
    assert g(2) == 4
    assert g(3) == 6
"""

SWALLOW_TESTS = """\
from pkg.m import f, g


def test_a():
    assert g(2) == 4


def test_b():
    try:
        f(1)
    except Exception:
        pass
"""

MIXED_TESTS = """\
import time

from pkg.m import f, g


def test_a():
    time.sleep(0.3)
    assert g(2) == 4


def test_b():
    f(1)


def test_c():
    assert g(0) == 0
"""


PLAIN_PYTEST_PASSES = ("baseline_failed_fails_plain_pytest",)
"""These suites fail only under mutmut by design, and the launcher names no cause the
oracle could exempt, so the oracle that plain pytest fails too can't hold for them."""


def baseline_output(report: dict[str, Any]) -> str:
    (finding,) = report["findings"]
    return str(finding["evidence"]["output"])


def test_crashed_stats_child_shows_its_own_output_under_fork(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """test_crash ends its process only in mutmut's stats run, so plain pytest passes and
    the stats child running it sends no result; the other child, running test_g, succeeds
    and its output stays out of the report."""
    root = pkg_repo(CRASHING_STATS_TESTS)
    ran = shape(
        root,
        status="block",
        kinds=("baseline_failed",),
        next_command="mutineer run --format agent",
        children=2,
        skip=PLAIN_PYTEST_PASSES,
    )
    assert ran.code == 2
    out = baseline_output(ran.report)
    assert "leaving the stats child early" in out
    assert "(exit 3)" in out
    assert "test pollution" not in out
    assert "tests/test_m.py::test_g" not in out


def test_failed_listing_child_shows_its_output_under_fork(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """The test module can be collected in the project root, where Mutineer collects the
    rule map, but not in ``mutants/``, where the listing child collects it."""
    root = pkg_repo(LISTING_ONLY_COLLECTION_ERROR)
    ran = shape(
        root,
        status="block",
        kinds=("baseline_failed",),
        next_command="mutineer run --format agent",
        children=2,
        skip=PLAIN_PYTEST_PASSES,
    )
    assert ran.code == 2
    out = baseline_output(ran.report)
    assert "this module can't be collected" in out
    assert "listing the tests for mutmut's stats run failed" in out


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_collection_error_in_stats_run_blocks(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str
) -> None:
    """A test module only mutmut's stats run can't import; plain pytest passes.
    Under ``forkserver`` pytest's output stays in mutmut's child."""
    root = pkg_repo(
        {"tests/test_m.py": FG_TESTS, "tests/test_stats_only.py": STATS_ONLY_COLLECTION_ERROR},
        isolation=isolation,
    )
    ran = shape(
        root,
        status="block",
        kinds=("baseline_failed",),
        next_command="mutineer run --format agent",
        children=2,
        skip=PLAIN_PYTEST_PASSES,
    )
    assert ran.code == 2
    if isolation == "fork":
        assert "only mutmut's stats run sees this" in baseline_output(ran.report)


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_crashed_unmutated_check_shows_its_output(
    pkg_repo: Callable[..., Path], mutineer: Any, isolation: str
) -> None:
    """Every mutant of g is killed, so its covering tests are rerun unmutated, and test_g
    ends that process: Mutineer can't tell, so it can't run."""
    root = pkg_repo(CRASHING_CHECK_TESTS, isolation=isolation)
    code, error = mutineer(root, "run")
    assert code == 4
    assert "leaving the unmutated check early" in error
    assert "the unmutated check of pkg.m.x_g crashed (exit 3)" in error


def test_forced_fail_falls_back_when_covering_tests_swallow_it(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """test_b, the only test covering f, swallows the forced failure; the unscoped fallback
    still raises it in test_a, so f's mutants run."""
    root = pkg_repo(SWALLOW_TESTS)
    ran = shape(root, status="pass", kinds=("survivor_unowned",))
    assert ran.code == 0
    (finding,) = ran.report["findings"]
    assert finding["evidence"]["function"] == "pkg.m.x_f"
    assert finding["evidence"]["tests"] == ["tests/test_m.py::test_b"]
    assert {m["all"] for m in finding["evidence"]["mutants"]} == {"survived"}


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_unmutated_check_only_for_functions_without_survivors(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str
) -> None:
    """f's mutants survive test_b; g's are all killed, so only g's tests are checked
    unmutated, and they pass."""
    root = pkg_repo(MIXED_TESTS, isolation=isolation)
    ran = shape(root, status="pass", kinds=("survivor_unowned",))
    assert ran.code == 0
    (finding,) = ran.report["findings"]
    assert finding["evidence"]["function"] == "pkg.m.x_f"
    assert ran.report["diff_score"] == {"killed": 2, "total": 4}
