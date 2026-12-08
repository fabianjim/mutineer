"""Seam ownership through ``mutineer run`` and ``recheck`` on the fixture's ``owners-*``
branches. Slow: runs mutmut.

GIFT-001's seam is the class ``shop.cards.GiftCard``. Its tests construct a ``GiftCard``
(whose ``__init__`` calls ``Item.__init__``) and call ``redeem`` (which calls ``fee``).
"""

from __future__ import annotations

from typing import Any

import pytest

pytestmark = pytest.mark.slow

FEE_DIRECTLY = """\
import pytest
from shop.cards import fee


@pytest.mark.rule("GIFT-001")
def test_fee_is_a_tenth():
    assert fee(105) == 115
"""

FEE_THROUGH_REDEEM = """\
import pytest
from shop.cards import GiftCard


@pytest.mark.rule("GIFT-001")
def test_redeem_takes_a_tenth():
    assert GiftCard(200).redeem(105) == 85
"""


def of_kind(report: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [f for f in report["findings"] if f["kind"] == kind]


def survivor_functions(report: dict[str, Any]) -> list[str]:
    return sorted({f["evidence"]["function"] for f in of_kind(report, "survivor_rule")})


def test_a_base_constructor_the_seam_only_constructs_is_unowned(
    shop_repo: Any, mutineer: Any
) -> None:
    shop_repo.checkout("agent-base-ctor")
    code, report = mutineer(shop_repo.path, "run", "--base", "owners-base")
    assert (report["status"], code) == ("pass", 0)
    assert of_kind(report, "survivor_rule") == []
    (unowned,) = of_kind(report, "survivor_unowned")
    assert unowned["evidence"]["function"] == "shop.cards.xǁItemǁ__init__"
    assert "no rule owns it" in unowned["message"]
    assert "tests/rules/test_cards_rules.py::" in unowned["message"]
    assert report["rule_score"] is None


def test_seam_constructor_and_helper_survivors_go_to_the_agent(
    shop_repo: Any, mutineer: Any
) -> None:
    shop_repo.checkout("agent-seam-ctor")
    code, report = mutineer(shop_repo.path, "run", "--base", "owners-base")
    assert (report["status"], code) == ("warn", 0)
    survivors = of_kind(report, "survivor_rule")
    assert {tuple(f["rules"]) for f in survivors} == {("GIFT-001",)}
    assert survivor_functions(report) == ["shop.cards.x_fee", "shop.cards.xǁGiftCardǁ__init__"]
    fee = [f for f in survivors if f["evidence"]["function"] == "shop.cards.x_fee"]
    assert sorted(f["evidence"]["mutated"] for f in fee) == [
        "return amount + max(1, amount / 10)",
        "return amount + max(1, amount // 11)",
    ]
    labels = [f for f in survivors if f["location"]["line"] == 15]
    assert labels and all(f["rules"] == ["GIFT-001"] for f in labels)


def test_recheck_clears_a_survivor_only_through_the_seam(shop_copy: Any, mutineer: Any) -> None:
    shop_copy.checkout("agent-seam-ctor")
    root = shop_copy.path
    code, report = mutineer(root, "run", "--base", "owners-base")
    assert "shop.cards.x_fee" in survivor_functions(report)

    # a GIFT-001 test that calls fee directly kills its mutants, but outside the seam
    shop_copy.write("tests/rules/test_fee_rules.py", FEE_DIRECTLY)
    code, report = mutineer(root, "recheck")
    assert (report["status"], code) == ("warn", 0)
    assert "shop.cards.x_fee" in survivor_functions(report)

    shop_copy.write("tests/rules/test_redeem_fee_rules.py", FEE_THROUGH_REDEEM)
    code, report = mutineer(root, "recheck")
    assert survivor_functions(report) == ["shop.cards.xǁGiftCardǁ__init__"]
