"""Survivors in a base class's constructor are no rule's work (slow: runs mutmut)

A rule's seam is a subclass whose constructor calls the base class's through ``super()``.
The rule's tests run the base constructor, but only to build the seam: a constructor passes
ownership to nothing it calls, so its survivors are a question for a human, not work for
the agent under the rule. The ``class`` lines are module-level code, unmeasured.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

FIELDS = """\
class Field:
    def __init__(self, x):
        self.x = x
        self.label = "field"


class Enum(Field):
    def __init__(self, x):
        super().__init__(x + 1)

    def deserialize(self, v):
        return v * self.x
"""

ENUM_TESTS = """\
import pytest
from pkg.m import Enum


@pytest.mark.rule("ENUM-001")
def test_enum():
    assert Enum(1).deserialize(3) == 6
"""

RULES = """\
version = 1

[[rule]]
id = "ENUM-001"
statement = "Enum deserializes"
seam = "pkg.m.Enum"
"""


def test_survivors_in_a_base_class_constructor_are_unowned(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    """Field's label is never checked, so its mutants survive test_enum, which reaches
    ``Field.__init__`` only through ``Enum.__init__``."""
    root = pkg_repo({"tests/test_m.py": ENUM_TESTS, ".mutineer/rules.toml": RULES}, module=FIELDS)
    ran = shape(root, status="pass", kinds=("survivor_unowned", "unmeasured_change"))
    assert ran.code == 0
    (unowned,) = (f for f in ran.report["findings"] if f["kind"] == "survivor_unowned")
    assert unowned["evidence"]["function"] == "pkg.m.xǁFieldǁ__init__"
    assert unowned["rules"] == []
    assert "no rule owns it" in unowned["message"]
    assert ran.report["rule_score"] == {"killed": 4, "total": 4}
