"""A rule test's kill counts as the rule's, whatever order the tests run in (slow: runs mutmut)

mutmut stops a mutant's session at the first failing test and runs the fastest first under
``fork``; the project may reorder tests too. Mutineer moves the owning rule tests first in
every mutant's session, so a mutant a rule test catches is never reported as caught by an
implementation test only, and a rule mark on a class or module counts as one on the test.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

SLOW_RULE_FAST_IMPL_TESTS = """\
import time

import pytest
from pkg.m import f


@pytest.mark.rule("PKG-001")
def test_rule():
    time.sleep(0.3)
    assert f(1) > 0


def test_impl():
    assert f(1) == 2
"""

REVERSING_CONFTEST = """\
def pytest_collection_modifyitems(items):
    items.reverse()
"""

CLASS_RULE_TESTS = """\
import time

import pytest
from pkg.m import f


@pytest.mark.rule("PKG-001")
class TestF:
    def test_f(self):
        time.sleep(0.3)
        assert f(1) == 2
"""

MODULE_RULE_TESTS = """\
import time

import pytest
from pkg.m import g

pytestmark = pytest.mark.rule("PKG-002")


def test_g():
    time.sleep(0.3)
    assert g(2) == 4
"""

IMPL_TESTS = """\
from pkg.m import f, g


def test_impl():
    assert f(1) == 2
    assert g(2) == 4
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
@pytest.mark.parametrize("conftest", ["", REVERSING_CONFTEST], ids=["faster-impl", "reordered"])
def test_rule_test_kill_counts_although_an_impl_test_kills_too(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str, conftest: str
) -> None:
    """The rule test is slow, so under ``fork`` mutmut's duration sort runs the
    implementation test first, and the reversing conftest does under either isolation.
    The rule test kills ``x - 1`` too, so only ``x + 2`` is caught by the implementation
    test alone; g has no test."""
    root = pkg_repo(
        SLOW_RULE_FAST_IMPL_TESTS, isolation=isolation, conftest=conftest, rules=("PKG-001",)
    )
    ran = shape(root, status="pass", kinds=("guarded_by_impl_only", "unreached"))
    assert ran.code == 0
    assert ran.report["rule_score"] == {"killed": 1, "total": 2}
    guarded = next(f for f in ran.report["findings"] if f["kind"] == "guarded_by_impl_only")
    assert guarded["evidence"]["function"] == "pkg.m.x_f"
    assert [(m["mutated"], m["all"], m["rule"]) for m in guarded["evidence"]["mutants"]] == [
        ("return x + 2", "killed", "survived")
    ]


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_class_and_module_rule_marks_count_as_rule_kills(
    pkg_repo: Callable[..., Path], shape: Any, isolation: str
) -> None:
    root = pkg_repo(
        {
            "tests/test_class_rule.py": CLASS_RULE_TESTS,
            "tests/test_module_rule.py": MODULE_RULE_TESTS,
            "tests/test_impl.py": IMPL_TESTS,
        },
        isolation=isolation,
        rules=("PKG-001", "PKG-002"),
    )
    ran = shape(root, status="pass")
    assert ran.code == 0
    assert ran.report["rule_score"] == {"killed": 4, "total": 4}
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}
