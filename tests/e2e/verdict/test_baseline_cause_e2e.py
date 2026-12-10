"""What the agent report says when the suite fails under Mutineer (slow: runs mutmut)

A suite that fails is work for the agent: make it pass if plain pytest fails too, then run
again, or stop and report it if plain pytest passes. A suite
that the launcher already shows fails only because of how Mutineer runs it (parametrize ids
that change between imports, test pollution caught by the unmutated check) is not: the agent
is told to stop and report it. Mutineer runs nothing extra to find out; it passes on the
launcher's own ``mutineer: ...`` lines.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

STALE_IDS_TESTS = """\
import time

import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [1], ids=[str(time.time_ns())])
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


def pkg_repo(git_repo: Any, tests: str) -> Path:
    """A repo whose uncommitted diff changes ``f`` and ``g``, tested by ``tests``."""
    git_repo.write(
        "pyproject.toml",
        '[project]\nname = "pkg"\nversion = "0"\n'
        '[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "fork"\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write(".gitignore", "mutants/\n.mutineer/\n")
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("src/pkg/m.py", "def f(x):\n    return x\n\ndef g(x):\n    return x\n")
    git_repo.write("tests/test_m.py", tests)
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", "def f(x):\n    return x + 1\n\ndef g(x):\n    return x * 2\n")
    return Path(git_repo.path)


def assert_told_to_stop(report: dict[str, Any], says: str) -> None:
    assert report["status"] == "block"
    assert report["next_command"] is None
    instruction = report["instruction"]
    assert instruction.startswith("Stop")
    assert "make them pass" not in instruction
    assert says in instruction


def assert_told_to_make_them_pass(report: dict[str, Any]) -> None:
    assert report["status"] == "block"
    assert report["next_command"] == "mutineer run --format agent"
    instruction = report["instruction"]
    assert "Run the tests with plain pytest. If they fail, make them pass" in instruction
    assert "If they pass, the failure comes only from how Mutineer runs them" in instruction


def test_ids_that_change_between_imports_stop_the_agent(git_repo: Any, mutineer: Any) -> None:
    root = pkg_repo(git_repo, STALE_IDS_TESTS)
    code, report = mutineer(root, "run", fmt="agent")
    assert code == 2
    # the launcher's own line names the cause and the test
    assert_told_to_stop(
        report, "parametrize ids change between collections: tests/test_m.py::test_f"
    )


# a split stats run can't tell pollution from a real failure without running pytest again,
# so the agent runs plain pytest to tell them apart, with the launcher's hint passed on
@pytest.mark.skipif((os.cpu_count() or 1) < 2, reason="the stats run splits only with 2+ cpus")
@pytest.mark.parametrize("tests", [POLLUTED_TESTS, FAILING_TESTS])
def test_a_failing_split_stats_run_is_work_with_the_pollution_hint(
    git_repo: Any, mutineer: Any, tests: str
) -> None:
    root = pkg_repo(git_repo, tests)
    code, report = mutineer(root, "run", fmt="agent")
    assert code == 2
    assert_told_to_make_them_pass(report)
    assert "(test pollution), which Mutineer doesn't support" in report["instruction"]
