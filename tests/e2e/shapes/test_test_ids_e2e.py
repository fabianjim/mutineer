"""Test ids mutmut must find again in every process (slow: runs mutmut)

mutmut lists the tests once and selects them by id in every later session. An id pytest
escapes differently in a later session, or one computed by the code under mutation, must
still give the real verdict. Ids that change between unmutated collections are in
``test_baseline_cause_e2e.py``.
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


def test_escaped_test_ids_get_a_verdict_under_fork(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """pytest escapes the ``μ`` in test_f's id (``\\u03bc``) and escapes it again in every
    later session in the same process; with two stats children test_f is in a chunk of its
    own, so its child is given the listing's id."""
    root = pkg_repo(ESCAPED_ID_TESTS, rules=("PKG-001",))
    assert any("test_f[" in t and "\\u03bc" in t for t in collect_rule_map(root))
    ran = shape(root, status="pass", children=2)
    assert ran.code == 0
    assert ran.report["rule_score"] == {"killed": 2, "total": 2}
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}


@pytest.mark.parametrize("rule", [False, True], ids=["impl-test", "rule-test"])
def test_test_ids_a_mutant_changes_kill_it(
    pkg_repo: Callable[..., Path], shape: Any, rule: bool
) -> None:
    """test_f's id is computed by f, so every mutant of f changes it: a kill, by the rule
    test when test_f is one. Under ``forkserver`` the test module is imported before a
    mutant is set, so the ids don't change there."""
    tests = MUTANT_CHANGED_ID_TESTS
    if rule:
        tests = tests.replace("def test_f", '@pytest.mark.rule("PKG-001")\ndef test_f')
    root = pkg_repo(tests, rules=("PKG-001",) if rule else ())
    ran = shape(root, status="pass", children=2)
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}
    assert ran.report["rule_score"] == ({"killed": 2, "total": 2} if rule else None)
