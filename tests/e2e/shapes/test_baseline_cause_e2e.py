"""What the agent report says when the suite fails under Mutineer (slow: runs mutmut)

A suite that fails is work for the agent: make it pass if plain pytest fails too, then run
again, or stop and report it if plain pytest passes. A suite that the launcher already
shows fails only because of how Mutineer runs it (parametrize ids and cases that change
between imports, with ``unrunnable_tests = "stop"``, test pollution caught by the unmutated
check) is not: the agent is told to stop and report it. Mutineer runs nothing extra to
find out; it passes on the launcher's own ``mutineer: ...`` lines.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

CHANGING_CASES_TESTS = """\
import os
import time

import pytest
from pkg.m import f, g

CASES = [1] if os.environ.get("MUTANT_UNDER_TEST") == "stats" else [1, 2]


@pytest.mark.parametrize("x", CASES, ids=lambda x: f"{x}-{time.time_ns()}")
def test_f(x):
    assert f(x) == x + 1


def test_g():
    assert g(3) == 6
"""

POLLUTED_TESTS = """\
from pkg.m import f, g

SEEN = []


def test_a():
    SEEN.append(1)
    assert f(1) == 2


def test_b():
    assert SEEN  # passes only after test_a, in the same process
    assert g(3) == 6
"""

FAILING_TESTS = """\
from pkg.m import f, g


def test_a():
    assert f(1) == 2


def test_b():
    assert g(3) == 7
"""


def changed_pkg(git_repo: Any, tests: str, isolation: str = "fork", mutineer: str = "") -> Path:
    """A repo whose uncommitted diff changes ``f`` and ``g``, tested by ``tests``, with
    ``mutineer`` as the body of its ``[tool.mutineer]`` table."""
    git_repo.write(
        "pyproject.toml",
        '[project]\nname = "pkg"\nversion = "0"\n'
        f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n'
        f"[tool.mutineer]\n{mutineer}",
    )
    git_repo.write(".gitignore", "mutants/\n.mutineer/\n")
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("src/pkg/m.py", "def f(x):\n    return x\n\ndef g(x):\n    return x\n")
    git_repo.write("tests/test_m.py", tests)
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", "def f(x):\n    return x + 1\n\ndef g(x):\n    return x * 2\n")
    return Path(git_repo.path)


def assert_told_to_stop(agent_report: dict[str, Any], says: str) -> None:
    instruction = agent_report["instruction"]
    assert instruction.startswith("Stop")
    assert "make them pass" not in instruction
    assert says in instruction


def assert_told_to_make_them_pass(agent_report: dict[str, Any]) -> None:
    instruction = agent_report["instruction"]
    assert "Run the tests with plain pytest. If they fail, make them pass" in instruction
    assert "If they pass, the failure comes only from how Mutineer runs them" in instruction


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_parametrize_ids_and_cases_that_change_between_imports(
    git_repo: Any, shape: Any, isolation: str
) -> None:
    """test_f's ids differ in every process that imports its module, and it has one case in
    the stats run but two in the rule-map collection, so no session can find it by its
    parametrize indices either; ``"stop"`` makes that a failing baseline. Ids that change
    alone are measured, and so is the rest of the suite under ``"skip"``
    (``test_test_ids_e2e.py``)."""
    root = changed_pkg(
        git_repo, CHANGING_CASES_TESTS, isolation, mutineer='unrunnable_tests = "stop"\n'
    )
    ran = shape(root, status="block", kinds=("baseline_failed",), next_command=None, children=2)
    assert ran.code == 2
    assert_told_to_stop(
        ran.agent, "parametrize ids change between collections: tests/test_m.py::test_f"
    )
    out = ran.report["findings"][0]["evidence"]["output"]
    assert "tests/test_m.py::test_f " in out
    assert "parametrize ids change between collections" in out


@pytest.mark.parametrize(
    ("tests", "plain_pytest_passes"),
    [(POLLUTED_TESTS, True), (FAILING_TESTS, False)],
    ids=["polluted", "failing"],
)
def test_a_split_stats_run_that_fails(
    git_repo: Any, shape: Any, tests: str, plain_pytest_passes: bool
) -> None:
    """A split stats run can't tell pollution from a real failure without running pytest
    again, so the agent runs plain pytest to tell them apart, with the launcher's hint
    passed on. Two children run test_a and test_b in different processes."""
    root = changed_pkg(git_repo, tests)
    ran = shape(
        root,
        status="block",
        kinds=("baseline_failed",),
        next_command="mutineer run --format agent",
        corpus=plain_pytest_passes,
        children=2,
    )
    assert ran.code == 2
    assert_told_to_make_them_pass(ran.agent)
    assert "(test pollution), which Mutineer doesn't support" in ran.agent["instruction"]
    assert "test_b" in ran.report["findings"][0]["evidence"]["output"]
