"""How the engine follows ``unrunnable_tests`` and reads the tests the launcher left out

mutmut never runs here: the launcher is replaced by a fake that answers as it would.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mutineer.engine import _launch
from mutineer.engine.mutmut_engine import MutmutConfig, MutmutEngine
from mutineer.models import ChangedFile, Diff, Hunk, LeftOutTest

MODULE = "def f(x):\n    return x + 1\n\n\ndef g(x):\n    return x * 2\n"
LEFT_OUT = "tests/test_m.py::test_f"
CASE = f"{LEFT_OUT}[1-1797366798]"
F, G = "pkg.m.x_f", "pkg.m.x_g"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "src/pkg").mkdir(parents=True)
    (tmp_path / "src/pkg/__init__.py").write_text("")
    (tmp_path / "src/pkg/m.py").write_text(MODULE)
    return tmp_path


def engine_with(monkeypatch: pytest.MonkeyPatch, launch: Any) -> MutmutEngine:
    engine = MutmutEngine()
    monkeypatch.setattr(
        engine, "preflight", lambda root: MutmutConfig("3.8.1", ["src/pkg"], [], [], [])
    )
    monkeypatch.setattr(engine, "_mutated_functions", lambda root, files: {F, G})
    monkeypatch.setattr(engine, "_launch", launch)
    return engine


DIFF = Diff(
    base="b",
    head="WORKTREE",
    files=[ChangedFile(path="src/pkg/m.py", status="added", hunks=[Hunk(start=1, length=6)])],
)


@pytest.mark.parametrize(
    ("table", "skip"),
    [("", True), ('[tool.mutineer]\nunrunnable_tests = "stop"\n', False)],
    ids=["default", "stop"],
)
@pytest.mark.parametrize("command", ["run", "rerun"])
def test_the_launcher_leaves_unrunnable_tests_out_as_the_config_says(
    project: Path, monkeypatch: pytest.MonkeyPatch, table: str, skip: bool, command: str
) -> None:
    (project / "pyproject.toml").write_text(table)
    calls: list[list[str]] = []

    def launch(root: Path, overrides: object, args: list[str]) -> Any:
        calls.append(args)
        return subprocess.CompletedProcess(args, 1, "failed to collect stats", "")

    engine = engine_with(monkeypatch, launch)
    if command == "run":
        result = engine.run(DIFF, {}, project)
    else:
        result = engine.rerun([f"{F}__mutmut_1"], {}, project)
    assert result.baseline_failed
    (args,) = calls
    assert (_launch.SKIP_UNRUNNABLE in args) is skip


def finished_pass(project: Path, *, stats_tests: list[str], left_out: bool = True) -> Any:
    """A launcher that ends as one that left ``LEFT_OUT`` out: ``f``'s first mutant was
    counted a kill (exit 1) and survived without the test (0)."""

    def launch(root: Path, overrides: object, args: list[str]) -> Any:
        mutants = project / "mutants"
        (mutants / "src/pkg").mkdir(parents=True, exist_ok=True)
        codes = {f"{F}__mutmut_1": 1, f"{F}__mutmut_2": 1, f"{G}__mutmut_1": 1}
        (mutants / "src/pkg/m.py.meta").write_text(json.dumps({"exit_code_by_key": codes}))
        by_function = {F: [t for t in stats_tests if t.startswith(LEFT_OUT)], G: ["t.py::test_g"]}
        (mutants / "mutmut-stats.json").write_text(
            json.dumps(
                {
                    "tests_by_mangled_function_name": by_function,
                    "duration_by_test": dict.fromkeys(stats_tests, 0.1),
                }
            )
        )
        (mutants / _launch.OWNERS_FILE).write_text(json.dumps({"owners": {}}))
        if left_out:
            (mutants / _launch.UNRUNNABLE_FILE).write_text(
                json.dumps(
                    {
                        "tests": {LEFT_OUT: [CASE]},
                        "exit_codes": {f"{F}__mutmut_1": 0, "x.y__mutmut_9": 0},
                    }
                )
            )
        return subprocess.CompletedProcess(args, 0, "", "")

    return launch


def test_a_left_out_test_and_the_exit_codes_without_it(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = engine_with(monkeypatch, finished_pass(project, stats_tests=[CASE, "t.py::test_g"]))
    monkeypatch.setattr(engine, "_with_details", lambda root, results, functions: results)
    result = engine.run(DIFF, {}, project)
    assert result.tests_not_run == [LeftOutTest(test=LEFT_OUT, missing=CASE, covers=[F])]
    statuses = {r.name: r.status.value for r in result.results if r.run == "all"}
    assert statuses == {
        f"{F}__mutmut_1": "survived",
        f"{F}__mutmut_2": "killed",
        f"{G}__mutmut_1": "killed",
    }


def test_a_left_out_test_that_never_ran_covers_what_is_unknown(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = engine_with(monkeypatch, finished_pass(project, stats_tests=["t.py::test_g"]))
    monkeypatch.setattr(engine, "_with_details", lambda root, results, functions: results)
    result = engine.run(DIFF, {}, project)
    assert result.tests_not_run == [LeftOutTest(test=LEFT_OUT, missing=CASE, covers=None)]


def test_nothing_left_out_without_the_launchers_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = finished_pass(project, stats_tests=[CASE, "t.py::test_g"], left_out=False)
    engine = engine_with(monkeypatch, launch)
    monkeypatch.setattr(engine, "_with_details", lambda root, results, functions: results)
    result = engine.run(DIFF, {}, project)
    assert result.tests_not_run == []
    assert {r.status.value for r in result.results if r.run == "all"} == {"killed"}
