"""What a test left out of every session becomes (``unrunnable_tests = "skip"``)

One ``test_not_run`` per left-out test, for a human: INFO for an implementation test, WARN
for a rule test. Its function's mutants are triaged as usual, and a survivor names the
left-out tests that may cover it, so the agent writes a test that runs. The agent report
gives the usual ``next_command``.
"""

from __future__ import annotations

from typing import Any

import pytest

from mutineer.models import Audience, EngineRun, Finding, LeftOutTest, Rule, RulesFile, Severity
from mutineer.reporters import agent, markdown
from mutineer.triage import triage
from mutineer.verdict import decide

LEFT_OUT = "tests/test_params.py::test_cases"
CASE = f"{LEFT_OUT}[1-1797366798]"


def left_out(covers: list[str] | None = None) -> LeftOutTest:
    return LeftOutTest(test=LEFT_OUT, missing=CASE, covers=covers)


def run_leaving_out(build: Any, left: list[LeftOutTest], **parts: Any) -> EngineRun:
    """``build.run(**parts)`` with ``left`` as the tests the engine left out."""
    run: EngineRun = build.run(**parts)
    return run.model_copy(update={"tests_not_run": left})


def not_run_findings(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.kind == "test_not_run"]


@pytest.mark.parametrize(
    ("rule_map", "severity", "rules"),
    [
        ({}, Severity.INFO, []),
        (
            {CASE: ["SHIP-003"], f"{LEFT_OUT}[2-1797366798]": ["SHIP-003"]},
            Severity.WARN,
            ["SHIP-003"],
        ),
    ],
    ids=["implementation-test", "rule-test"],
)
def test_one_finding_per_left_out_test(
    build: Any,
    ship_rules: RulesFile,
    rule_map: dict[str, list[str]],
    severity: Severity,
    rules: list[str],
) -> None:
    run = run_leaving_out(build, [left_out()])
    (f,) = triage(run, rule_map, ship_rules).findings
    assert (f.kind, f.check, f.severity, f.audience) == (
        "test_not_run",
        "mutation",
        severity,
        Audience.HUMAN,
    )
    assert f.rules == rules
    assert LEFT_OUT in f.message
    assert f.location is not None and f.location.file == "tests/test_params.py"
    assert f.evidence == {"test": LEFT_OUT, "missing": CASE, "covers": None}
    assert f.next_action is not None and 'unrunnable_tests = "stop"' in f.next_action


@pytest.mark.rule("VERDICT-003")
def test_a_left_out_implementation_test_leaves_the_verdict_unchanged(
    build: Any, ship_rules: RulesFile
) -> None:
    run = run_leaving_out(build, [left_out()])
    result = triage(run, {}, ship_rules)
    assert decide(result.findings, base="b", head="h").status == "pass"


def test_no_left_out_test_no_finding(build: Any, ship_rules: RulesFile) -> None:
    assert not_run_findings(triage(build.run(), {}, ship_rules).findings) == []


@pytest.mark.parametrize(
    ("covers", "named"),
    [(None, True), (["shop.shipping.x_quote"], True), (["shop.other.x_f"], False)],
    ids=["did-not-run-in-stats", "covers-it", "covers-another-function"],
)
def test_a_survivor_rule_names_the_left_out_tests_that_may_cover_it(
    build: Any, ship_rules: RulesFile, covers: list[str] | None, named: bool
) -> None:
    q = build.quote
    run = run_leaving_out(
        build,
        [left_out(covers)],
        functions=[build.fn(q, "src/shop/shipping.py", 6, 13)],
        results=[build.mutant(q, 1, "survived", "survived", 8)],
        tests={q: [build.rule_test]},
    )
    findings = triage(run, build.rule_map, ship_rules).findings
    (survivor,) = [f for f in findings if f.kind == "survivor_rule"]
    assert survivor.severity == Severity.WARN and survivor.audience == Audience.AGENT
    assert survivor.next_action is not None
    if named:
        assert survivor.evidence["tests_not_run"] == [LEFT_OUT]
        assert survivor.next_action.startswith(
            f"Mutineer couldn't run `{LEFT_OUT}` (its parametrize cases change between "
            "imports), so it may be why this survived: write a test that runs instead of "
            "changing that one."
        )
    else:
        assert "tests_not_run" not in survivor.evidence
        assert LEFT_OUT not in survivor.next_action
    assert len(not_run_findings(findings)) == 1


def test_a_survivor_unowned_names_the_left_out_test(build: Any, ship_rules: RulesFile) -> None:
    d = build.discount
    run = run_leaving_out(
        build,
        [left_out([d])],
        functions=[build.fn(d)],
        results=[build.mutant(d, 1, "survived")],
        tests={d: [build.impl_test]},
    )
    (unowned,) = [f for f in triage(run, {}, ship_rules).findings if f.kind == "survivor_unowned"]
    assert unowned.evidence["tests_not_run"] == [LEFT_OUT]
    assert f"Mutineer couldn't run `{LEFT_OUT}`" in unowned.message


def test_scores_count_the_mutants_only_the_left_out_test_could_kill(
    build: Any, ship_rules: RulesFile
) -> None:
    q = build.quote
    run = run_leaving_out(
        build,
        [left_out([q])],
        functions=[build.fn(q)],
        results=[
            build.mutant(q, 1, "survived", "survived"),
            build.mutant(q, 2, "killed", "killed"),
        ],
        tests={q: [build.rule_test]},
    )
    result = triage(run, build.rule_map, ship_rules)
    assert result.diff_score is not None and result.rule_score is not None
    assert (result.diff_score.killed, result.diff_score.total) == (1, 2)
    assert (result.rule_score.killed, result.rule_score.total) == (1, 2)
    assert result.survivor_names == [f"{q}__mutmut_1"]


@pytest.mark.rule("TRIAGE-001")
@pytest.mark.parametrize("survives", [False, True], ids=["nothing-survives", "a-survivor"])
def test_the_agent_report_gives_the_usual_next_command(
    build: Any, ship_rules: RulesFile, survives: bool
) -> None:
    q = build.quote
    run = run_leaving_out(
        build,
        [left_out([q])],
        functions=[build.fn(q)],
        results=[
            build.mutant(
                q, 1, "survived" if survives else "killed", "survived" if survives else "killed"
            )
        ],
        tests={q: [build.rule_test]},
    )
    rule_map = {**build.rule_map, CASE: ["SHIP-003"]}
    result = triage(run, rule_map, ship_rules)
    verdict = decide(result.findings, base="b", head="h")
    assert verdict.status == "warn"
    report = agent.report(verdict)
    assert not report.instruction.startswith("Stop")
    assert [f.kind for f in report.findings] == (["survivor_rule"] if survives else [])
    assert report.next_command == (agent.RECHECK_COMMAND if survives else None)


def test_the_markdown_report_names_the_test_pytest_did_not_find(
    build: Any, ship_rules: RulesFile
) -> None:
    run = run_leaving_out(build, [left_out()])
    verdict = decide(triage(run, {}, ship_rules).findings, base="b", head="h")
    assert f"not found: `{CASE}`" in markdown.render(verdict)


@pytest.mark.rule("TRIAGE-001")
def test_a_left_out_rule_test_is_a_question_for_a_human_not_work_for_the_agent(
    build: Any,
) -> None:
    """The finding says what went wrong and which rules lose a test, and points at the file
    the test is in, even for a test in a class."""
    test = "tests/test_params.py::TestCases::test_cases"
    rules = RulesFile(
        rules=[
            Rule(id="SHIP-003", statement="Orders of $50 or more ship free", seam=None),
            Rule(id="SHIP-004", statement="Express costs extra", seam=None),
        ]
    )
    rule_map = {f"{test}[1-1797366798]": ["SHIP-004", "SHIP-003"]}
    run = run_leaving_out(build, [LeftOutTest(test=test, missing=f"{test}[1-1797366798]")])
    (f,) = triage(run, rule_map, rules).findings
    assert (f.kind, f.severity, f.audience, f.rules) == (
        "test_not_run",
        Severity.WARN,
        Audience.HUMAN,
        ["SHIP-003", "SHIP-004"],
    )
    assert f.message == (
        f"Mutineer couldn't run {test}: its number of parametrize cases changes between "
        "imports, so no later pytest session finds it by its id or its parametrize index, "
        "and the change was measured without it. It tests SHIP-003, SHIP-004, which then has "
        "a test that never runs."
    )
    assert f.next_action == (
        "Give the test the same number of cases on every import: don't build them from the "
        "network, a database, the environment, files tests create or randomness. To block "
        'instead, set unrunnable_tests = "stop" in [tool.mutineer].'
    )
    assert f.location is not None and f.location.file == "tests/test_params.py"
    report = agent.report(decide([f], base="b", head="h"))
    assert (report.status, report.findings, report.next_command) == ("warn", [], None)


@pytest.mark.rule("TRIAGE-001")
def test_a_survivor_names_every_left_out_test_that_may_cover_it(
    build: Any, ship_rules: RulesFile
) -> None:
    q = build.quote
    other = "tests/test_more.py::test_more"
    run = run_leaving_out(
        build,
        [left_out([q]), LeftOutTest(test=other, missing=f"{other}[x]")],
        functions=[build.fn(q)],
        results=[build.mutant(q, 1, "survived", "survived", 8)],
        tests={q: [build.rule_test]},
    )
    findings = triage(run, build.rule_map, ship_rules).findings
    report = agent.report(decide(findings, base="b", head="h"))
    (survivor,) = report.findings
    assert survivor.evidence["tests_not_run"] == [other, LEFT_OUT]
    assert survivor.next_action is not None
    assert survivor.next_action.startswith(
        f"Mutineer couldn't run `{other}`, `{LEFT_OUT}` (its parametrize cases change between "
        "imports), so it may be why this survived: write a test that runs instead of "
        "changing that one."
    )
