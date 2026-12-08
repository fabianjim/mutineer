"""Triage with ``EngineRun.rule_owners``: a function's rules are the rules that own it

A rule test that runs a function without owning it (not beneath its rule's seam) neither
makes it rule-covered nor adds its rule to a finding. A run stored without ``rule_owners``
falls back to the rule map.
"""

from __future__ import annotations

from typing import Any

import pytest

from mutineer.models import Audience, Rule, RulesFile, Score
from mutineer.triage import triage

OTHER_TEST = "tests/rules/test_cli_rules.py::test_buy_from_the_cli"
RULE_MAP = {
    "tests/rules/test_shipping_rules.py::test_small_order_pays": ["SHIP-003"],
    OTHER_TEST: ["CLI-001"],
}
RULES = RulesFile(
    rules=[
        Rule(id="SHIP-003", statement="free", seam="shop.shipping.quote"),
        Rule(id="CLI-001", statement="buy works", seam="shop.cli.main"),
    ]
)


def quote_run(build: Any, owners: dict[str, dict[str, list[str]]] | None, *statuses: str) -> Any:
    q = build.quote
    return build.run(
        functions=[build.fn(q, "src/shop/shipping.py", 6, 13)],
        results=[
            build.mutant(q, n, a, r, 8, ("a >= b", f"a > b {n}"))
            for n, (a, r) in enumerate(zip(statuses[::2], statuses[1::2], strict=True), 1)
        ],
        tests={q: sorted([*RULE_MAP, build.impl_test])},
        rule_owners=owners,
    )


def test_a_function_rule_tests_run_but_none_owns_is_survivor_unowned(build: Any) -> None:
    # the engine gives no "rule" result to a function no rule owns
    run = quote_run(build, {}, "survived", None, "killed", None)
    result = triage(run, RULE_MAP, RULES)
    (f,) = result.findings
    assert f.kind == "survivor_unowned"
    assert f.rules == []
    assert f.message == (
        "1 mutant in quote survived; no rule owns it (rule tests "
        f"{OTHER_TEST}, {build.rule_test} run it, but not beneath their seams)."
    )
    assert result.rule_score is None
    assert result.diff_score == Score(killed=1, total=2)


def test_many_rule_tests_that_dont_own_it_are_shortened(build: Any) -> None:
    q = build.quote
    tests = [f"tests/rules/test_r.py::test_{i}" for i in range(5)]
    run = build.run(
        functions=[build.fn(q)],
        results=[build.mutant(q, 1, "survived")],
        tests={q: tests},
        rule_owners={},
    )
    (f,) = triage(run, {t: ["SHIP-003"] for t in tests}, RULES).findings
    assert f.message.endswith(
        "(rule tests tests/rules/test_r.py::test_0, tests/rules/test_r.py::test_1, "
        "tests/rules/test_r.py::test_2 and 2 more run it, but not beneath their seams)."
    )


def test_no_rule_test_at_all_keeps_the_old_message(build: Any) -> None:
    q = build.quote
    run = build.run(
        functions=[build.fn(q)],
        results=[build.mutant(q, 1, "survived")],
        tests={q: [build.impl_test]},
        rule_owners={},
    )
    (f,) = triage(run, RULE_MAP, RULES).findings
    assert f.message == "1 mutant in quote survived, and no rule test covers it."


def test_a_finding_names_only_the_owning_rules_and_tests(build: Any) -> None:
    owners = {build.quote: {build.rule_test: ["SHIP-003"]}}
    run = quote_run(build, owners, "survived", "survived")
    (f,) = triage(run, RULE_MAP, RULES).findings
    assert (f.kind, f.rules) == ("survivor_rule", ["SHIP-003"])
    assert f.evidence["rule_tests"] == [build.rule_test]
    assert f.evidence["seams"] == {"SHIP-003": {"seam": "shop.shipping.quote", "reaches": True}}
    assert f.next_action is not None
    assert f.next_action.startswith(
        "Test SHIP-003 through `shop.shipping.quote` so that this change to line 8 fails. "
        'Mark the new test @pytest.mark.rule("SHIP-003")'
    )


def test_guarded_by_impl_only_names_the_tests_that_dont_own_it(build: Any) -> None:
    from mutineer.ledger import Ledger

    owners = {build.quote: {build.rule_test: ["SHIP-003"]}}
    run = quote_run(build, owners, "killed", "survived")
    (f,) = triage(run, RULE_MAP, RULES, ledger=Ledger()).findings
    assert (f.kind, f.rules) == ("guarded_by_impl_only", ["SHIP-003"])
    assert f.message == (
        "Only tests that don't own quote catch 1 mutant in it; no SHIP-003 test that owns it does."
    )
    # the rule test that runs quote without owning it counts as an implementation test
    assert f.evidence["impl_tests"] == sorted([OTHER_TEST, build.impl_test])


@pytest.mark.rule("TRIAGE-001")
def test_a_mutant_only_tests_that_dont_own_it_catch_goes_to_a_human(build: Any) -> None:
    owners = {build.quote: {build.rule_test: ["SHIP-003"], OTHER_TEST: ["CLI-001"]}}
    run = quote_run(build, owners, "killed", "survived")
    result = triage(run, RULE_MAP, RULES)
    (f,) = result.findings
    assert (f.kind, f.audience, f.rules) == (
        "guarded_by_impl_only",
        Audience.HUMAN,
        ["CLI-001", "SHIP-003"],
    )
    assert f.message == (
        "Only tests that don't own quote catch 1 mutant in it; no CLI-001, SHIP-003 test "
        "that owns it does."
    )
    assert result.survivor_names == []


@pytest.mark.rule("TRIAGE-001")
def test_a_function_mutmut_did_not_locate_is_named_by_its_mutmut_name_to_a_human(
    build: Any,
) -> None:
    q = build.quote
    run = build.run(
        results=[build.mutant(q, 1, "killed", "survived")],
        tests={q: [build.rule_test, build.impl_test]},
        rule_owners={q: {build.rule_test: ["SHIP-003"]}},
    )
    (f,) = triage(run, RULE_MAP, RULES).findings
    assert f.kind == "guarded_by_impl_only"
    assert f.message.startswith(f"Only tests that don't own {q} catch 1 mutant in it;")


def test_without_rule_owners_the_rule_map_decides(build: Any) -> None:
    run = quote_run(build, None, "survived", "survived")
    (f,) = triage(run, RULE_MAP, RULES).findings
    assert (f.kind, f.rules) == ("survivor_rule", ["CLI-001", "SHIP-003"])
    assert f.evidence["rule_tests"] == sorted(RULE_MAP)
    assert f.evidence["seams"] == {
        "CLI-001": {"seam": "shop.cli.main", "reaches": True},
        "SHIP-003": {"seam": "shop.shipping.quote", "reaches": True},
    }
