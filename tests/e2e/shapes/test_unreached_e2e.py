"""New modules no test reaches (slow: runs mutmut)

mutmut stops early when no test covers anything it was asked to mutate. A new module
nobody tests, alone or next to a tested change, must be reported as unreached, never
dropped or counted as killed. Its ``class`` line is module-level code, unmeasured.
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.slow

EXTRA = """\
def bonus(total):
    if total > 1000:
        return 50
    return 0


class Coupon:
    def apply(self, total):
        return total - 5
"""

UNREACHED = ["shop.extra.x_bonus", "shop.extra.xǁCouponǁapply"]


def unreached(report: dict[str, Any]) -> list[str]:
    return sorted(f["evidence"]["function"] for f in report["findings"] if f["kind"] == "unreached")


def test_untested_new_module_is_unreached(shop_copy: Any, shape: Any) -> None:
    root = shop_copy.path
    shop_copy.write("src/shop/extra.py", EXTRA)
    ran = shape(root, status="pass", kinds=("unmeasured_change", "unreached", "unreached"))
    assert ran.code == 0
    assert unreached(ran.report) == UNREACHED
    assert ran.report["diff_score"]["killed"] == 0
    (unmeasured,) = (f for f in ran.report["findings"] if f["kind"] == "unmeasured_change")
    assert unmeasured["evidence"]["reasons"] == ["module_level"]
    assert unmeasured["evidence"]["locations"] == [
        {"line": 7, "end_line": 7, "reason": "module_level"}
    ]


def test_untested_module_next_to_tested_change(shop_copy: Any, shape: Any) -> None:
    shop_copy.checkout("agent")
    root = shop_copy.path
    shop_copy.write("src/shop/extra.py", EXTRA)
    ran = shape(
        root,
        status="pass",
        kinds=(
            "survivor_unowned",
            "survivor_unowned",
            "unmeasured_change",
            "unreached",
            "unreached",
        ),
    )
    assert ran.code == 0
    assert unreached(ran.report) == UNREACHED
