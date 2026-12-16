"""Test ids mutmut must find again in every process (slow: runs mutmut)

mutmut lists the tests once and selects them by id in every later session, each of which
imports the test modules again. An id pytest escapes differently in a later session, one
built at import from the clock, or one computed by the code under mutation, must still
give the real verdict: the launcher finds such a test by its parametrize indices, and
every result names it by the rule map's id. A test whose number of cases changes too is
left out of every session and reported (``test_not_run``) under the default
``unrunnable_tests = "skip"``; under ``"stop"`` it fails the baseline
(``test_baseline_cause_e2e.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mutineer.rules import collect_rule_map

pytestmark = pytest.mark.slow

ESCAPED_ID_TESTS = """\
import pytest
from pkg.m import f, g


@pytest.mark.rule("PKG-001")
@pytest.mark.parametrize(("x", "unit"), [(1, "μ")], ids=str)
def test_f(x, unit):
    assert f(x) == 2


def test_g():
    assert g(2) == 4


def test_g_again():
    assert g(3) == 6
"""

MUTANT_CHANGED_ID_TESTS = """\
import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [f(1)])
def test_f(x):
    assert x == 2


def test_g():
    assert g(2) == 4
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_escaped_test_ids_get_a_verdict(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str
) -> None:
    """pytest escapes the ``μ`` in test_f's id (``\\u03bc``) and escapes it again in every
    later session in the same process; with two stats children test_f is in a chunk of its
    own, so its child is given the listing's id. Under ``forkserver`` every mutant's session
    is the second in its process, after the fork server's warm-up collection."""
    root = pkg_repo(ESCAPED_ID_TESTS, rules=("PKG-001",), isolation=isolation)
    assert any("test_f[" in t and "\\u03bc" in t for t in collect_rule_map(root))
    ran = shape(root, status="pass", children=2)
    assert ran.code == 0
    assert ran.report["rule_score"] == {"killed": 2, "total": 2}
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}


@pytest.mark.parametrize("rule", [False, True], ids=["impl-test", "rule-test"])
def test_test_ids_a_mutant_changes_kill_it(
    pkg_repo: Callable[..., Path], shape: Any, rule: bool
) -> None:
    """test_f's id is computed by f, so every mutant of f changes it; test_f runs under the
    mutant by its index, with the mutated value, and fails: a kill, by the rule test when
    test_f is one. Under ``forkserver`` the test module is imported before a mutant is set,
    so the ids don't change there."""
    tests = MUTANT_CHANGED_ID_TESTS
    if rule:
        tests = tests.replace("def test_f", '@pytest.mark.rule("PKG-001")\ndef test_f')
    root = pkg_repo(tests, rules=("PKG-001",) if rule else ())
    ran = shape(root, status="pass", children=2)
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}
    assert ran.report["rule_score"] == ({"killed": 2, "total": 2} if rule else None)


def survived(finding: dict[str, Any]) -> list[str]:
    """The mutated lines of a survivor finding's surviving mutants."""
    evidence = finding["evidence"]
    if finding["kind"] == "survivor_rule":
        return [evidence["mutated"]]
    return [m["mutated"] for m in evidence["mutants"]]


CLOCK_ID_TESTS = """\
import time

import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [time.time_ns()])
def test_f(x):
    assert f(x) > x


def test_g():
    assert g(3) == 6
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
@pytest.mark.parametrize("rule", [False, True], ids=["impl-test", "rule-test"])
def test_test_ids_built_from_the_clock_are_measured(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str, rule: bool
) -> None:
    """test_f gets a new id on every import. It covers f in the stats run and runs under
    each mutant of f: ``x - 1`` fails it, ``x + 2`` survives it. As a rule test it owns f,
    so the survivor is the rule's."""
    tests = CLOCK_ID_TESTS
    if rule:
        tests = tests.replace("def test_f", '@pytest.mark.rule("PKG-001")\ndef test_f')
    root = pkg_repo(tests, rules=("PKG-001",) if rule else (), isolation=isolation)
    if rule:
        ran = shape(
            root,
            status="warn",
            kinds=("survivor_rule",),
            next_command="mutineer recheck --format agent",
            children=2,
        )
    else:
        ran = shape(root, status="pass", kinds=("survivor_unowned",), children=2)
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 3, "total": 4}
    (finding,) = ran.report["findings"]
    assert survived(finding) == ["return x + 2"]
    if rule:
        assert ran.report["rule_score"] == {"killed": 1, "total": 2}
        assert finding["rules"] == ["PKG-001"]


MUTANT_VALUE_TESTS = """\
import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [f(1)])
def test_f(x):
    assert x > 0
    assert f(0) > 0


def test_g():
    assert g(2) == 4
"""


def test_a_parametrize_value_a_mutant_computes_gets_a_real_result(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """Each mutant of f changes test_f's value and so its id. test_f runs under it with the
    mutated value: ``x - 1`` gives 0 and fails it, ``x + 2`` gives 3 and survives it."""
    root = pkg_repo(MUTANT_VALUE_TESTS)
    ran = shape(root, status="pass", kinds=("survivor_unowned",), children=2)
    assert ran.report["diff_score"] == {"killed": 3, "total": 4}
    assert survived(ran.report["findings"][0]) == ["return x + 2"]


SET_TESTS = """\
import pytest
from pkg.m import f, g

NAMES = {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"}


@pytest.mark.parametrize("name", NAMES)
def test_f(name, request):
    assert request.node.name == f"test_f[{name}]"
    assert f(len(name)) == len(name) + 1


def test_g():
    assert g(3) == 6
"""


def test_a_test_over_a_set_runs_the_case_its_id_names(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """A set's order, and so each case's index, differs between processes (the hash seed);
    its ids don't, so each id finds its own case."""
    root = pkg_repo(SET_TESTS)
    ran = shape(root, status="pass", children=2)
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}


CHANGING_CASES_TESTS = """\
import os
import time

import pytest
from pkg.m import f, g

CASES = [1] if os.environ.get("MUTANT_UNDER_TEST") == "stats" else [1, 2]


@pytest.mark.parametrize("x", CASES, ids=lambda x: f"{x}-{time.time_ns()}")
def test_f(x):
    assert f(x) == x + 1


def test_f_runs():
    assert f(1) > 0


def test_g():
    assert g(3) == 6
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
@pytest.mark.parametrize("rule", [False, True], ids=["impl-test", "rule-test"])
def test_a_test_no_session_finds_is_left_out_and_reported(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str, rule: bool
) -> None:
    """test_f's ids change on every import, and it has one case in the stats run but two in
    the rule-map collection, so no session finds it by its id or its indices. The default
    ``unrunnable_tests = "skip"`` leaves it out of every session: f is measured with
    test_f_runs alone, so ``x + 2``, which test_f would kill, survives and names test_f.
    As a rule test, test_f never ran, so it owns nothing and its rule has a test that never
    runs: WARN."""
    tests = CHANGING_CASES_TESTS
    if rule:
        tests = tests.replace("def test_f(", '@pytest.mark.rule("PKG-001")\ndef test_f(')
    root = pkg_repo(tests, rules=("PKG-001",) if rule else (), isolation=isolation)
    ran = shape(
        root,
        status="warn" if rule else "pass",
        kinds=("survivor_unowned", "test_not_run"),
        children=2,
    )
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 3, "total": 4}
    by_kind = {f["kind"]: f for f in ran.report["findings"]}
    survivor, not_run = by_kind["survivor_unowned"], by_kind["test_not_run"]
    assert survived(survivor) == ["return x + 2"]
    assert survivor["evidence"]["tests_not_run"] == ["tests/test_m.py::test_f"]
    assert not_run["severity"] == ("warn" if rule else "info")
    assert not_run["rules"] == (["PKG-001"] if rule else [])
    assert not_run["evidence"]["test"] == "tests/test_m.py::test_f"
    assert not_run["evidence"]["missing"].startswith("tests/test_m.py::test_f[")
