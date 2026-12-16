"""The oracles in ``tests/oracles.py`` catch a hand-made bad call, and name themselves

The e2e ``mutineer`` fixture runs every ``run`` and ``recheck`` through ``assert_holds``,
so a call that breaks an oracle fails its test with the oracle's name.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from oracles import CORPUS_ORACLES, Call, assert_holds, check, commands_in, git_status

POLLUTION_OUTPUT = (
    "mutineer: the stats run was split over processes; a test may depend on another test "
    "having run first in the same process (test pollution), which Mutineer doesn't support"
)
STALE_IDS_OUTPUT = (
    "mutineer: a test's parametrize ids change between collections: tests/test_t.py::test_t "
    "(pytest found no tests/test_t.py::test_t[12:00:01])"
)


def call(
    root: Path,
    *argv: str,
    code: int = 0,
    report: dict[str, Any] | None = None,
    output: str = "",
    error: str = "",
    before: tuple[str, ...] = (),
) -> Call:
    if report is not None:
        output = json.dumps(report)
    return Call(root, argv, code, output, error, before)


def broken(c: Call) -> list[str]:
    return [v.oracle for v in check(c)]


def finding(kind: str, **fields: Any) -> dict[str, Any]:
    return {"kind": kind, **fields}


@pytest.fixture
def repo(git_repo: Any) -> Any:
    git_repo.write("app.py", "x = 1\n")
    git_repo.commit()
    return git_repo


@pytest.fixture
def green(git_repo: Any) -> Any:
    git_repo.write("tests/test_ok.py", "def test_ok():\n    pass\n")
    git_repo.commit()
    return git_repo


def test_a_write_outside_mutants_and_mutineer_breaks_the_writes_oracle(repo: Any) -> None:
    before = git_status(repo.path)
    repo.write("mutants/src/app.py", "x = 2\n")
    repo.write(".mutineer/last-run.json", "{}")
    repo.write("app.py", "x = 3\n")
    repo.write("notes.txt", "hi\n")
    c = call(repo.path, "run", report={"status": "pass", "findings": []}, before=before)
    assert broken(c) == ["writes_only_under_mutants_and_mutineer", "no_mutants_left"]
    (writes,) = [v for v in check(c) if v.oracle == "writes_only_under_mutants_and_mutineer"]
    assert writes.detail.endswith("[' M app.py', '?? notes.txt']")


def test_files_already_there_before_the_call_are_not_its_writes(repo: Any) -> None:
    repo.write("scratch.py", "y = 1\n")
    repo.write("app.py", "x = 2\n")
    before = git_status(repo.path)
    repo.write(".mutineer/last-run.json", "{}")
    assert check(call(repo.path, "run", output="text", before=before)) == []


def test_mutants_left_after_a_failed_recheck_breaks_its_oracle(repo: Any) -> None:
    before = git_status(repo.path)
    repo.write("mutants/x.py", "")
    c = call(repo.path, "recheck", code=4, error="mutineer: boom", before=before)
    assert broken(c) == ["no_mutants_left"]


@pytest.mark.parametrize(
    ("argv", "status", "code"),
    [
        (("run", "--format", "json"), "pass", 0),
        (("run", "--format", "json"), "warn", 0),
        (("run", "--strict", "--format", "json"), "warn", 1),
        (("run", "--strict", "--format", "json"), "pass", 0),
        (("run", "--format", "agent"), "block", 2),
        (("recheck", "--format", "json"), "warn", 0),
    ],
)
def test_an_exit_code_that_matches_the_report_holds(
    repo: Any, argv: tuple[str, ...], status: str, code: int
) -> None:
    before = git_status(repo.path)
    c = call(repo.path, *argv, code=code, report={"status": status, "findings": []}, before=before)
    assert check(c) == []


@pytest.mark.parametrize(
    ("argv", "status", "code"),
    [
        (("run", "--format", "json"), "warn", 1),
        (("run", "--format", "json"), "block", 0),
        (("run", "--strict", "--format", "json"), "warn", 0),
        (("run", "--format", "json"), "pass", 4),
    ],
)
def test_an_exit_code_that_disagrees_with_the_report_breaks_its_oracle(
    repo: Any, argv: tuple[str, ...], status: str, code: int
) -> None:
    before = git_status(repo.path)
    c = call(repo.path, *argv, code=code, report={"status": status, "findings": []}, before=before)
    assert broken(c) == ["exit_code_matches_report"]


@pytest.mark.parametrize(
    ("command", "code", "ok"),
    [
        ("recheck", 3, True),
        ("recheck", 4, True),
        ("run", 4, True),
        ("run", 3, False),
        ("run", 0, False),
        ("recheck", 2, False),
    ],
)
def test_without_a_report_only_could_not_run_or_the_round_cap_holds(
    repo: Any, command: str, code: int, ok: bool
) -> None:
    before = git_status(repo.path)
    c = call(repo.path, command, "--format", "json", code=code, error="x", before=before)
    assert broken(c) == ([] if ok else ["exit_code_matches_report"])


def test_a_text_report_with_exit_1_needs_strict(repo: Any) -> None:
    before = git_status(repo.path)
    plain = call(repo.path, "run", code=1, output="report", before=before)
    strict = call(repo.path, "run", "--strict", code=1, output="report", before=before)
    assert (broken(plain), broken(strict)) == (["exit_code_matches_report"], [])


def test_commands_are_read_from_prose_with_placeholders_filled() -> None:
    text = (
        "Only if no caller can observe the change, run mutineer dispute <this finding's id> "
        '"<why>"; "the seam doesn\'t reach this code" is valid. A human runs mutineer rules '
        "accept SHIP-004 or mutineer rules reject SHIP-004. If no, run mutineer rules dismiss "
        'shop.pricing.x --reason "<why>" so this isn\'t asked again. Run `mutineer recheck '
        "--format agent`. Remove it from .mutineer/disputes.toml, then run Mutineer again."
    )
    assert commands_in(text) == [
        "mutineer dispute PLACEHOLDER WHY",
        "mutineer rules accept SHIP-004",
        "mutineer rules reject SHIP-004",
        "mutineer rules dismiss shop.pricing.x --reason WHY",
        "mutineer recheck --format agent",
    ]


@pytest.mark.parametrize(
    "next_action",
    [
        "Run mutineer rules dismiss shop.x --why nothing.",
        "Run mutineer rules forget SHIP-003.",
        "Run mutineer dispute.",
    ],
)
def test_a_command_the_cli_refuses_breaks_the_commands_oracle(repo: Any, next_action: str) -> None:
    before = git_status(repo.path)
    report = {"status": "warn", "findings": [finding("survivor_rule", next_action=next_action)]}
    c = call(repo.path, "run", "--format", "json", report=report, before=before)
    assert broken(c) == ["report_commands_parse"]


def test_a_bad_next_command_breaks_the_commands_oracle(repo: Any) -> None:
    before = git_status(repo.path)
    report = {"status": "warn", "next_command": "mutineer recheck --strict", "findings": []}
    c = call(repo.path, "run", "--format", "agent", report=report, before=before)
    assert broken(c) == ["report_commands_parse"]


def test_baseline_failed_with_plain_pytest_passing_breaks_its_oracle(git_repo: Any) -> None:
    # plain pytest runs mutmut's selection, so the failing test outside it doesn't count
    git_repo.write("tests/ok/test_ok.py", "def test_ok():\n    pass\n")
    git_repo.write("tests/other/test_bad.py", "def test_bad():\n    1 / 0\n")
    git_repo.write(
        "pyproject.toml", '[tool.mutmut]\npytest_add_cli_args_test_selection = ["tests/ok"]\n'
    )
    before = git_status(git_repo.path)
    failed = finding("baseline_failed", evidence={"output": "test_ok failed"})
    report = {"status": "block", "findings": [failed]}
    c = call(git_repo.path, "recheck", "--format", "json", code=2, report=report, before=before)
    assert broken(c) == ["baseline_failed_fails_plain_pytest"]


def test_baseline_failed_with_plain_pytest_failing_holds(git_repo: Any) -> None:
    git_repo.write("tests/test_bad.py", "def test_bad():\n    1 / 0\n")
    before = git_status(git_repo.path)
    failed = finding("baseline_failed", evidence={"output": "test_bad failed"})
    report = {"status": "block", "findings": [failed]}
    c = call(git_repo.path, "run", "--format", "json", code=2, report=report, before=before)
    assert check(c) == []


def test_baseline_failed_from_test_pollution_expects_plain_pytest_to_pass(green: Any) -> None:
    before = git_status(green.path)
    failed = finding("baseline_failed", evidence={"output": f"...\n{POLLUTION_OUTPUT}\n"})
    report = {"status": "block", "findings": [failed]}
    c = call(green.path, "run", "--format", "json", code=2, report=report, before=before)
    assert check(c) == []


def test_baseline_failed_from_changing_test_ids_expects_plain_pytest_to_pass(green: Any) -> None:
    before = git_status(green.path)
    failed = finding("baseline_failed", evidence={"output": f"...\n{STALE_IDS_OUTPUT}\n"})
    report = {"status": "block", "findings": [failed]}
    c = call(green.path, "run", "--format", "json", code=2, report=report, before=before)
    assert check(c) == []


def corpus_broken(c: Call) -> list[str]:
    return [v.oracle for v in check(c, CORPUS_ORACLES)]


@pytest.fixture
def doubler(git_repo: Any) -> Any:
    git_repo.write("pyproject.toml", '[tool.pytest.ini_options]\npythonpath = ["."]\n')
    git_repo.write("app.py", "def double(x):\n    return x * 2\n")
    git_repo.write(
        "tests/test_app.py",
        "from app import double\n\n\ndef test_double():\n    assert double(2) == 4\n",
    )
    git_repo.commit()
    return git_repo


def survivor(original: str, mutated: str) -> dict[str, Any]:
    return finding(
        "survivor_rule",
        location={"file": "app.py", "line": 2},
        evidence={
            "line": 2,
            "original": original,
            "mutated": mutated,
            "rule_tests": ["tests/test_app.py::test_double"],
        },
    )


def test_a_call_without_a_verdict_breaks_the_verdict_oracle(doubler: Any) -> None:
    no_verdict = call(doubler.path, "run", "--format", "json", code=4, error="mutineer: boom")
    report = {"status": "warn", "findings": []}
    verdict = call(doubler.path, "run", "--format", "json", code=0, report=report)
    assert (corpus_broken(no_verdict), corpus_broken(verdict)) == (["gets_a_verdict"], [])


def test_plain_pytest_failing_after_a_call_breaks_its_oracle(doubler: Any) -> None:
    doubler.write("tests/test_bad.py", "def test_bad():\n    1 / 0\n")
    c = call(doubler.path, "run", "--format", "json", code=0, report={"status": "pass"})
    assert corpus_broken(c) == ["plain_pytest_passes"]


def test_a_reported_survivor_its_tests_kill_breaks_its_oracle(doubler: Any) -> None:
    before = (doubler.path / "app.py").read_text()
    report = {"status": "warn", "findings": [survivor("return x * 2", "return x * 3")]}
    c = call(doubler.path, "run", "--format", "json", code=0, report=report)
    (violation,) = check(c, CORPUS_ORACLES)
    assert violation.oracle == "survivor_survives_in_source"
    assert "'return x * 2' -> 'return x * 3' at app.py:2" in violation.detail
    assert (doubler.path / "app.py").read_text() == before


def test_a_reported_survivor_its_tests_miss_holds(doubler: Any) -> None:
    before = (doubler.path / "app.py").read_text()
    # double(2) is 4 either way
    report = {"status": "warn", "findings": [survivor("return x * 2", "return x + 2")]}
    c = call(doubler.path, "run", "--format", "json", code=0, report=report)
    assert check(c, CORPUS_ORACLES) == []
    assert (doubler.path / "app.py").read_text() == before


@pytest.fixture
def clock_doubler(git_repo: Any) -> Any:
    git_repo.write("pyproject.toml", '[tool.pytest.ini_options]\npythonpath = ["."]\n')
    git_repo.write("app.py", "def double(x):\n    return x * 2\n")
    git_repo.write(
        "tests/test_app.py",
        "import time\n\nimport pytest\nfrom app import double\n\n\n"
        '@pytest.mark.parametrize("t", [time.time_ns()])\n'
        "def test_double(t):\n    assert double(2) == 4\n\n\n"
        "def test_other():\n    pass\n",
    )
    git_repo.commit()
    return git_repo


def clock_survivor(original: str, mutated: str) -> dict[str, Any]:
    """A survivor whose rule test has the id a collection in another process gave it."""
    found = survivor(original, mutated)
    found["evidence"]["rule_tests"] = [
        "tests/test_app.py::test_double[1]",
        "tests/test_app.py::test_other",
    ]
    return found


def test_a_survivor_whose_test_id_changed_is_rerun_by_its_function(clock_doubler: Any) -> None:
    """test_double's id is the clock at import, so no new process finds the listed one."""
    report = {"status": "warn", "findings": [clock_survivor("return x * 2", "return x + 2")]}
    c = call(clock_doubler.path, "run", "--format", "json", code=0, report=report)
    assert check(c, CORPUS_ORACLES) == []


def test_a_survivor_whose_test_id_changed_and_kills_it_breaks_its_oracle(
    clock_doubler: Any,
) -> None:
    report = {"status": "warn", "findings": [clock_survivor("return x * 2", "return x * 3")]}
    c = call(clock_doubler.path, "run", "--format", "json", code=0, report=report)
    (violation,) = check(c, CORPUS_ORACLES)
    assert violation.oracle == "survivor_survives_in_source"
    assert "pytest exit 1" in violation.detail


def test_assert_holds_names_each_broken_oracle(repo: Any) -> None:
    before = git_status(repo.path)
    repo.write("mutants/x.py", "")
    c = call(repo.path, "run", "--format", "json", code=1, report={"status": "pass"}, before=before)
    with pytest.raises(AssertionError) as raised:
        assert_holds(c)
    message = str(raised.value)
    assert "oracle no_mutants_left broken" in message
    assert "oracle exit_code_matches_report broken" in message
    assert "`mutineer run --format json`" in message
