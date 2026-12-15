"""A product bound the tests also use is shown, never charged (slow: runs mutmut)

The special-case check flags changed code that compares to a literal only the tests use.
Ordinary range checks trip it too, so it is an INFO finding for a human that leaves the
verdict where the mutants put it.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

WEEK = """\
def week_start(day):
    if not 0 <= day <= 6:
        raise ValueError
    return day
"""

WEEK_TESTS = """\
import pytest
from pkg.m import week_start


def test_bounds():
    assert week_start(0) == 0
    assert week_start(6) == 6


def test_out_of_range():
    for day in (-1, 7):
        with pytest.raises(ValueError):
            week_start(day)
"""


def test_a_range_bound_is_an_info_special_case(pkg_repo: Callable[..., Path], shape: Any) -> None:
    """``6`` is the week's last day, and test_bounds uses it too."""
    root = pkg_repo(WEEK_TESTS, module=WEEK)
    ran = shape(root, status="pass", kinds=("special_case_suspected",))
    assert ran.code == 0
    (finding,) = ran.report["findings"]
    assert finding["severity"] == "info"
    assert finding["audience"] == "human"
    assert finding["evidence"]["literal"] == "6"
    assert finding["evidence"]["source"] == "if not 0 <= day <= 6:"
    assert finding["evidence"]["test_files"] == ["tests/test_m.py"]
    assert ran.report["diff_score"]["killed"] == ran.report["diff_score"]["total"]
