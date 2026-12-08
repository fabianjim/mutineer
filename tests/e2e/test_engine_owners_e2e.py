"""``MutmutEngine.run`` and ``rerun`` with seams: rule coverage from seam ownership. Slow.

The diff adds a base class reached only through a seam subclass's constructor, the seam
class itself and a helper its method calls. Mutants are identified by their function and
mutated text, never by mutmut's numbering.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mutineer.engine.mutmut_engine import MutmutEngine
from mutineer.models import Diff, EngineRun, MutantStatus, RuleMap

pytestmark = pytest.mark.slow

DiffOf = Callable[..., Diff]
K, S = MutantStatus.KILLED, MutantStatus.SURVIVED

CARDS = """\
class Item:
    def __init__(self, name, price):
        self.name = name
        self.price = price


def fee(amount):
    return amount + 1


class GiftCard(Item):
    def __init__(self, value):
        super().__init__("gift", value)
        self.balance = value

    def redeem(self, amount):
        self.balance = self.balance - fee(amount)
        return self.balance
"""

# the rule test pins the constructors' attributes but lets fee's mutants through
RULE_TESTS = """\
import pytest
from pkg.cards import GiftCard


@pytest.mark.rule("GIFT-001")
def test_redeem_lowers_the_balance():
    card = GiftCard(10)
    assert (card.name, card.price, card.balance) == ("gift", 10, 10)
    assert card.redeem(3) < 10
"""

IMPL_TESTS = """\
from pkg.cards import Item


def test_item():
    assert Item("a", 2).price == 2
"""

RULE_TEST = "tests/test_rules.py::test_redeem_lowers_the_balance"
RULE_MAP: RuleMap = {RULE_TEST: ["GIFT-001"]}
SEAMS = {"GIFT-001": "pkg.cards.GiftCard"}

ITEM_INIT = "pkg.cards.xǁItemǁ__init__"
CARD_INIT = "pkg.cards.xǁGiftCardǁ__init__"
REDEEM = "pkg.cards.xǁGiftCardǁredeem"
FEE = "pkg.cards.x_fee"


def cards_repo(git_repo: Any) -> Path:
    git_repo.write(
        "pyproject.toml",
        '[tool.mutmut]\nsource_paths = ["src/pkg"]\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("tests/test_rules.py", RULE_TESTS)
    git_repo.write("tests/test_impl.py", IMPL_TESTS)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/cards.py", CARDS)
    return Path(git_repo.path)


def rule_functions(run: EngineRun) -> set[str]:
    return {r.function for r in run.results if r.run == "rule"}


def test_a_base_constructor_reached_only_through_the_seam_is_not_rule_covered(
    git_repo: Any, diff_of: DiffOf
) -> None:
    root = cards_repo(git_repo)
    run = MutmutEngine().run(diff_of(root), RULE_MAP, root, seams=SEAMS)

    assert not run.baseline_failed
    assert {f.mutmut_name for f in run.functions} == {ITEM_INIT, CARD_INIT, REDEEM, FEE}
    assert RULE_TEST in run.tests_by_function[ITEM_INIT]  # it runs it, but doesn't own it
    owned = {RULE_TEST: ["GIFT-001"]}
    assert run.rule_owners == {CARD_INIT: owned, REDEEM: owned, FEE: owned}
    assert rule_functions(run) == {CARD_INIT, REDEEM, FEE}


def test_without_seams_every_function_a_rule_test_covers_is_rule_covered(
    git_repo: Any, diff_of: DiffOf
) -> None:
    root = cards_repo(git_repo)
    run = MutmutEngine().run(diff_of(root), RULE_MAP, root)

    assert not run.baseline_failed
    covered = {fn for fn, tests in run.tests_by_function.items() if RULE_TEST in tests}
    assert covered == {ITEM_INIT, CARD_INIT, REDEEM, FEE}
    assert run.rule_owners == {fn: {RULE_TEST: ["GIFT-001"]} for fn in covered}
    assert rule_functions(run) == covered


FEE_DIRECT = """\
import pytest
from pkg.cards import fee


@pytest.mark.rule("GIFT-001")
def test_fee_directly():
    assert fee(3) == 4
"""

FEE_THROUGH_SEAM = """\
import pytest
from pkg.cards import GiftCard


@pytest.mark.rule("GIFT-001")
def test_redeem_takes_the_fee():
    assert GiftCard(10).redeem(3) == 6
"""


def test_rerun_counts_only_a_new_rule_test_through_the_seam(git_repo: Any, diff_of: DiffOf) -> None:
    root = cards_repo(git_repo)
    engine = MutmutEngine()
    first = engine.run(diff_of(root), RULE_MAP, root, seams=SEAMS)
    fee_rule = {r.name: r.status for r in first.results if r.run == "rule" and r.function == FEE}
    fee_survivors = sorted(fee_rule)
    assert fee_survivors and set(fee_rule.values()) == {S}

    git_repo.write("tests/test_fee_rule.py", FEE_DIRECT)
    rule_map = {**RULE_MAP, "tests/test_fee_rule.py::test_fee_directly": ["GIFT-001"]}
    again = engine.rerun(fee_survivors, rule_map, root, seams=SEAMS)
    assert not again.baseline_failed
    assert {r.name: r.status for r in again.results} == dict.fromkeys(fee_survivors, S)

    git_repo.write("tests/test_redeem_rule.py", FEE_THROUGH_SEAM)
    rule_map["tests/test_redeem_rule.py::test_redeem_takes_the_fee"] = ["GIFT-001"]
    again = engine.rerun(fee_survivors, rule_map, root, seams=SEAMS)
    assert not again.baseline_failed
    assert {r.name: r.status for r in again.results} == dict.fromkeys(fee_survivors, K)
