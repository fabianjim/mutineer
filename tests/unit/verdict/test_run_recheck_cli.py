"""``mutineer run`` and ``recheck`` through ``cli.main``, with a stand-in engine

The engine is replaced so these tests cover the command flow (state, round cap, base
checks, output) without running mutmut. The e2e tests run the real engine.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

import mutineer.cli.recheck as recheck_cmd
import mutineer.cli.run as run_cmd
from mutineer import state
from mutineer.cli import main
from mutineer.errors import EngineError
from mutineer.models import (
    Diff,
    EngineRun,
    FunctionRef,
    LeftOutTest,
    MutantResult,
    MutantStatus,
    RuleMap,
    UnmeasuredLocation,
)

FN = "pkg.mod.x_double"
RULE_TEST = "tests/test_mod.py::test_double"

PYPROJECT = """\
[project]
name = "pkg"
version = "0"

[tool.mutmut]
source_paths = ["src/pkg"]
pytest_add_cli_args_test_selection = ["tests"]

[tool.pytest.ini_options]
pythonpath = ["src"]
"""
RULES = """\
version = 1

[[rule]]
id = "DBL-001"
statement = "double doubles"
seam = "pkg.mod.double"
"""
TEST = """\
import pytest
from pkg.mod import double


@pytest.mark.rule("DBL-001")
def test_double():
    assert double(2) == 4
"""


class FakeEngine:
    """Survivors on the first run; ``rerun`` reports the names as ``killed_on_rerun``."""

    def __init__(self, killed_on_rerun: set[str] | None = None) -> None:
        self.killed_on_rerun = killed_on_rerun or set()
        self.reruns: list[list[str]] = []
        self.runs = 0

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        self.runs += 1
        results = []
        for n, (a, r) in enumerate(
            [("survived", "survived"), ("survived", "survived"), ("killed", "killed")], 1
        ):
            for kind, status in (("all", a), ("rule", r)):
                results.append(_result(n, kind, status))
        return EngineRun(
            baseline_failed=False,
            functions=[
                {
                    "mutmut_name": FN,
                    "file": "src/pkg/mod.py",
                    "qualname": "double",
                    "start_line": 1,
                    "end_line": 2,
                }  # type: ignore[list-item]
            ],
            unmeasured=[],
            results=results,
            tests_by_function={FN: [RULE_TEST]},
            duration_s=0.5,
        )

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        self.reruns.append(list(names))
        results = [
            _result(
                int(n.rsplit("_", 1)[1]),
                "rule",
                "killed" if n in self.killed_on_rerun else "survived",
            )
            for n in names
        ]
        return EngineRun(
            baseline_failed=False,
            functions=[],
            unmeasured=[],
            results=results,
            tests_by_function={},
            duration_s=0.1,
        )


def _result(n: int, run: str, status: str) -> MutantResult:
    shown = status != "killed"
    return MutantResult(
        name=f"{FN}__mutmut_{n}",
        function=FN,
        run=run,  # type: ignore[arg-type]
        status=MutantStatus(status),
        line=2 if shown else None,
        original="return x * 2" if shown else None,
        mutated=f"return x * {n + 2}" if shown else None,
    )


@pytest.fixture
def project(git_repo: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    git_repo.write("pyproject.toml", PYPROJECT)
    git_repo.write(".mutineer/rules.toml", RULES)
    git_repo.write(".gitignore", "mutants/\n.mutineer/last-run.json\n__pycache__/\n")
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("src/pkg/mod.py", "def double(x):\n    return x + x\n")
    git_repo.write("tests/test_mod.py", TEST)
    git_repo.commit("base")
    git_repo.git("checkout", "-q", "-b", "work")
    git_repo.write("src/pkg/mod.py", "def double(x):\n    return x * 2\n")
    monkeypatch.chdir(git_repo.path)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    return git_repo


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> FakeEngine:
    fake = FakeEngine(killed_on_rerun={f"{FN}__mutmut_1"})
    monkeypatch.setattr(run_cmd, "make_engine", lambda: fake)
    monkeypatch.setattr(recheck_cmd, "make_engine", lambda: fake)
    return fake


def agent_json(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)  # type: ignore[no-any-return]


def test_run_saves_state_for_recheck(project: Any, engine: FakeEngine, capsys: Any) -> None:
    assert main(["run", "--format", "agent"]) == 0
    out = agent_json(capsys)
    assert out["status"] == "warn"
    assert out["rule_score"] == {"killed": 1, "total": 3}
    saved = state.load(project.path)
    assert saved is not None
    assert saved.rounds == 0
    assert saved.base_ref == "main"
    assert saved.survivor_names == [f"{FN}__mutmut_1", f"{FN}__mutmut_2"]
    assert saved.engine_run is not None and saved.verdict.status == "warn"


def test_no_mutation_never_calls_the_engine(project: Any, engine: FakeEngine, capsys: Any) -> None:
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["rule_score"], out["diff_score"]) == ("pass", None, None)
    assert engine.runs == 0
    saved = state.load(project.path)
    assert saved is not None and saved.engine_run is None and saved.survivor_names == []


def test_output_file_leaves_stdout_empty(
    project: Any, engine: FakeEngine, capsys: Any, tmp_path: Path
) -> None:
    target = tmp_path / "report.md"
    assert main(["run", "--format", "markdown", "--output", str(target)]) == 0
    assert capsys.readouterr().out == ""
    assert target.read_text().startswith("## Mutineer: WARN")


@pytest.mark.rule("EXIT-001")
def test_strict_turns_warn_into_exit_1(project: Any, engine: FakeEngine) -> None:
    assert main(["run", "--strict", "--format", "json"]) == 1


@pytest.mark.rule("EXIT-001")
@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("status", ["pass", "warn", "block"])
def test_the_exit_code_follows_the_verdict(
    project: Any, engine: FakeEngine, capsys: Any, status: str, strict: bool
) -> None:
    if status == "block":
        project.write("tests/test_broken.py", BROKEN_TEST)
    args = ["--no-mutation"] if status == "pass" else []
    args += ["--strict"] if strict else []
    capsys.readouterr()
    code = main(["run", *args, "--format", "json"])
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert code == {"pass": 0, "warn": 1 if strict else 0, "block": 2}[status]
    code = main(["recheck", "--format", "json"])
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert code == {"pass": 0, "warn": 0, "block": 2}[status]


def test_deleting_a_rule_stops_the_run(project: Any, engine: FakeEngine, capsys: Any) -> None:
    project.write(".mutineer/rules.toml", "version = 1\n")
    assert main(["run"]) == 4
    assert "retire DBL-001 instead of deleting it" in capsys.readouterr().err
    assert engine.runs == 0


def test_recheck_without_a_run(project: Any, engine: FakeEngine, capsys: Any) -> None:
    assert main(["recheck"]) == 4
    assert "run `mutineer run` first" in capsys.readouterr().err


@pytest.mark.rule("ROUNDS-001")
def test_recheck_reruns_survivors_and_keeps_the_denominator(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    main(["run", "--format", "agent"])
    capsys.readouterr()
    assert main(["recheck", "--format", "agent"]) == 0
    out = agent_json(capsys)
    assert engine.reruns == [[f"{FN}__mutmut_1", f"{FN}__mutmut_2"]]
    assert out["rule_score"] == {"killed": 2, "total": 3}
    assert out["diff_score"] == {"killed": 1, "total": 3}
    assert [f["evidence"]["mutant"] for f in out["findings"]] == [f"{FN}__mutmut_2"]
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.rounds, saved.survivor_names) == (1, [f"{FN}__mutmut_2"])


@pytest.mark.rule("ROUNDS-001")
def test_recheck_round_cap_needs_a_human(project: Any, engine: FakeEngine, capsys: Any) -> None:
    main(["run"])
    assert [main(["recheck", "--max-rounds", "2"]) for _ in range(2)] == [0, 0]
    capsys.readouterr()
    assert main(["recheck", "--max-rounds", "2"]) == 3
    assert "a human should review" in capsys.readouterr().err
    assert len(engine.reruns) == 2


@pytest.mark.rule("ROUNDS-001")
def test_recheck_cap_comes_from_config(project: Any, engine: FakeEngine) -> None:
    pyproject = project.path / "pyproject.toml"
    pyproject.write_text(pyproject.read_text() + "\n[tool.mutineer]\nmax_rounds = 1\n")
    main(["run"])
    assert main(["recheck"]) == 0
    assert main(["recheck"]) == 3


def test_recheck_without_survivors_shows_the_stored_verdict(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    main(["run", "--no-mutation", "--format", "json"])
    stored = json.loads(capsys.readouterr().out)
    assert main(["recheck", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == stored
    assert engine.reruns == []


def test_recheck_after_the_base_moved(project: Any, engine: FakeEngine, capsys: Any) -> None:
    project.commit("work")
    main(["run"])
    project.git("checkout", "-q", "main")
    project.write("README", "new\n")
    project.commit("main moves on")
    project.git("checkout", "-q", "work")
    project.git("merge", "-q", "main", "-m", "merge main")
    capsys.readouterr()
    assert main(["recheck"]) == 4
    assert "base moved" in capsys.readouterr().err


def test_merge_replaces_only_the_rerun_rule_results() -> None:
    stored = FakeEngine().run(None, {}, Path())  # type: ignore[arg-type]
    rerun = FakeEngine({f"{FN}__mutmut_1"}).rerun([f"{FN}__mutmut_1"], {}, Path())
    merged = recheck_cmd.merge_rerun(stored, rerun)
    by_key = {(r.name, r.run): r.status for r in merged.results}
    assert by_key[(f"{FN}__mutmut_1", "rule")] == MutantStatus.KILLED
    assert by_key[(f"{FN}__mutmut_1", "all")] == MutantStatus.SURVIVED
    assert by_key[(f"{FN}__mutmut_2", "rule")] == MutantStatus.SURVIVED
    assert len(merged.results) == len(stored.results)
    assert merged.functions == stored.functions
    assert merged.tests_by_function == stored.tests_by_function


def test_merge_keeps_the_stored_rule_owners() -> None:
    owners = {FN: {RULE_TEST: ["SHIP-001"]}}
    stored = FakeEngine().run(None, {}, Path())  # type: ignore[arg-type]
    stored = stored.model_copy(update={"rule_owners": owners})
    rerun = FakeEngine({f"{FN}__mutmut_1"}).rerun([f"{FN}__mutmut_1"], {}, Path())
    assert rerun.rule_owners is None
    assert recheck_cmd.merge_rerun(stored, rerun).rule_owners == owners


def test_merge_reports_the_tests_either_pass_left_out_once() -> None:
    """A test found unrunnable only in the rule pass was left out of the rerun mutants'
    sessions too, so the merged run reports it; one both passes left out is kept once, as
    the full run saw it."""
    both = LeftOutTest(
        test="tests/test_mod.py::test_both", missing="tests/test_mod.py::test_both[a]", covers=[FN]
    )
    only_rerun = LeftOutTest(
        test="tests/test_mod.py::test_new", missing="tests/test_mod.py::test_new[b]", covers=None
    )
    stored = FakeEngine().run(None, {}, Path())  # type: ignore[arg-type]
    stored = stored.model_copy(update={"tests_not_run": [both]})
    rerun = FakeEngine().rerun([f"{FN}__mutmut_1"], {}, Path())
    rerun = rerun.model_copy(
        update={"tests_not_run": [only_rerun, both.model_copy(update={"covers": None})]}
    )
    merged = recheck_cmd.merge_rerun(stored, rerun)
    assert merged.tests_not_run == [both, only_rerun]


BROKEN_TEST = "def test_broken(:\n    pass\n"


@pytest.mark.rule("EXIT-001")
@pytest.mark.rule("VERDICT-002")
@pytest.mark.parametrize("extra", [[], ["--no-mutation"]])
def test_a_suite_that_cannot_be_collected_blocks(
    project: Any, engine: FakeEngine, capsys: Any, extra: list[str]
) -> None:
    project.write("tests/test_broken.py", BROKEN_TEST)
    assert main(["run", *extra, "--format", "json"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "block"
    (failed,) = [f for f in out["findings"] if f["kind"] == "baseline_failed"]
    assert failed["severity"] == "block"
    assert failed["evidence"]["stage"] == "collection"
    assert "test_broken.py" in failed["evidence"]["output"]
    assert (out["rule_score"], out["diff_score"]) == (None, None)
    assert engine.runs == 0
    # the rule map is unknown, so no rule is reported unguarded
    assert [f for f in out["findings"] if f["kind"] == "rule_unguarded"] == []


def test_the_agent_is_told_to_fix_an_uncollectable_suite(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    project.write("tests/test_broken.py", BROKEN_TEST)
    assert main(["run", "--format", "agent"]) == 2
    out = agent_json(capsys)
    assert out["instruction"].startswith("The test suite fails under Mutineer")
    assert out["findings"] == []


def test_recheck_with_an_uncollectable_suite_keeps_the_survivors(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    main(["run"])
    project.write("tests/test_broken.py", BROKEN_TEST)
    capsys.readouterr()
    assert main(["recheck", "--format", "json"]) == 2
    out = json.loads(capsys.readouterr().out)
    assert [f["kind"] for f in out["findings"] if f["severity"] == "block"] == ["baseline_failed"]
    assert engine.reruns == []
    saved = state.load(project.path)
    assert saved is not None
    assert saved.rounds == 1
    assert saved.survivor_names == [f"{FN}__mutmut_1", f"{FN}__mutmut_2"]

    (project.path / "tests/test_broken.py").unlink()
    assert main(["recheck", "--format", "agent"]) == 0
    assert engine.reruns == [[f"{FN}__mutmut_1", f"{FN}__mutmut_2"]]


ANSWER = """\
version = 1

[[answer]]
function = "pkg.mod.x_triple"
question = "survivor_unowned"
reason = "{reason}"
"""


def test_run_reports_an_answer_added_since_the_base(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    kinds = [f["kind"] for f in json.loads(capsys.readouterr().out)["findings"]]
    assert "answer_added" not in kinds

    project.write(".mutineer/answers.toml", ANSWER.format(reason="new"))
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    added = [f for f in out["findings"] if f["kind"] == "answer_added"]
    assert [f["message"] for f in added] == [
        "A human answer was recorded for pkg.mod.x_triple: new"
    ]
    assert out["status"] == "pass"


def test_an_invalid_answers_file_stops_the_run(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    project.write(".mutineer/answers.toml", "version = 2\n")
    assert main(["run"]) == 4
    assert ".mutineer/answers.toml" in capsys.readouterr().err
    assert engine.runs == 0


def _base_here(project: Any) -> str:
    """Commit the worktree and branch ``other`` there, so ``--base other`` diffs from it."""
    sha: str = project.commit("work")
    project.git("branch", "other")
    return sha


def test_run_judges_the_diff_from_the_base_it_is_given(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    sha = _base_here(project)
    assert main(["run", "--base", "other", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["base"] == sha
    assert out["diff_score"] == {"killed": 1, "total": 3}
    assert 0 < out["duration_s"] < 600
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.base_ref, saved.base) == ("other", sha)


def test_an_answer_already_in_the_base_is_not_reported_again(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    project.write(".mutineer/answers.toml", ANSWER.format(reason="old"))
    _base_here(project)
    assert main(["run", "--base", "other", "--no-mutation", "--format", "json"]) == 0
    kinds = [f["kind"] for f in json.loads(capsys.readouterr().out)["findings"]]
    assert "answer_added" not in kinds


class UnownedEngine(FakeEngine):
    """One survivor in ``double``, covered only by a test no rule marks."""

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        self.runs += 1
        result = _result(1, "all", "survived")
        return EngineRun(
            baseline_failed=False,
            functions=[
                FunctionRef(
                    mutmut_name=FN,
                    file="src/pkg/mod.py",
                    qualname="double",
                    start_line=1,
                    end_line=2,
                )
            ],
            unmeasured=[],
            results=[result],
            tests_by_function={FN: ["tests/test_mod.py::test_other"]},
            duration_s=0.5,
        )


def test_run_shows_the_recorded_answer_on_its_question(
    project: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(run_cmd, "make_engine", UnownedEngine)
    project.write(
        ".mutineer/answers.toml",
        ANSWER.replace("pkg.mod.x_triple", FN).format(reason="not a promise"),
    )
    assert main(["run", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    (unowned,) = [f for f in out["findings"] if f["kind"] == "survivor_unowned"]
    assert unowned["evidence"]["answer"] == {
        "reason": "not a promise",
        "question": "survivor_unowned",
    }
    assert out["diff_score"] == {"killed": 0, "total": 1}


def test_a_changed_rule_is_reported_at_the_rules_file(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    project.write(".mutineer/rules.toml", RULES.replace("double doubles", "double returns 2x"))
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    (changed,) = [f for f in out["findings"] if f["kind"] == "rules_file_changed"]
    assert changed["location"]["file"] == ".mutineer/rules.toml"


SPEC_TEST = """\
import pytest
from pkg.mod import double


@pytest.mark.rule("DBL-001")
def test_spec_double():
    assert double(3) == 6
"""


def test_a_weakened_rule_test_under_a_configured_test_path_blocks(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    pyproject = project.path / "pyproject.toml"
    pyproject.write_text(pyproject.read_text() + '\n[tool.mutineer]\ntest_paths = ["spec"]\n')
    project.write("spec/test_spec.py", SPEC_TEST)
    _base_here(project)
    project.write("spec/test_spec.py", SPEC_TEST.replace("double(3) == 6", "double(3)"))
    assert main(["run", "--base", "other", "--no-mutation", "--format", "json"]) == 2
    out = json.loads(capsys.readouterr().out)
    blocks = [f for f in out["findings"] if f["severity"] == "block"]
    assert [f["location"]["file"] for f in blocks] == ["spec/test_spec.py"]


def _dispute(n: int, status: str = "open") -> str:
    response = '\nresponse = "it matters"' if status == "rejected" else ""
    return (
        f'[[dispute]]\nfunction = "{FN}"\noriginal = "return x * 2"\n'
        f'mutated = "return x * {n + 2}"\nreason = "same result for the inputs"\n'
        f'status = "{status}"{response}\n'
    )


def _write_disputes(project: Any, *disputes: str) -> None:
    project.write(".mutineer/disputes.toml", "version = 1\n\n" + "\n".join(disputes))


def _kinds(out: dict[str, Any]) -> list[str]:
    return [f["kind"] for f in out["findings"]]


def test_recheck_skips_an_open_disputed_mutant(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    main(["run"])
    _write_disputes(project, _dispute(2))
    capsys.readouterr()
    assert main(["recheck", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert engine.reruns == [[f"{FN}__mutmut_1"]]
    # mutmut_1 is now killed by the rule pass only, which is inconclusive
    assert sorted(_kinds(out)) == ["mutant_disputed", "mutant_inconclusive"]
    assert out["status"] == "warn"
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.rounds, saved.survivor_names) == (1, [])


@pytest.mark.rule("ROUNDS-001")
def test_recheck_with_only_disputed_survivors_retriages_for_free(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    main(["run"])
    _write_disputes(project, _dispute(1), _dispute(2))
    capsys.readouterr()
    for _ in range(3):
        assert main(["recheck", "--max-rounds", "1", "--format", "json"]) == 0
    assert engine.reruns == []
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.rounds, saved.survivor_names) == (0, [])
    assert [f.kind for f in saved.verdict.findings] == ["mutant_disputed", "mutant_disputed"]
    assert saved.verdict.status == "warn"


def test_a_dispute_resolved_after_the_run_changes_the_recheck(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    _write_disputes(project, _dispute(1), _dispute(2))
    main(["run", "--format", "json"])
    assert json.loads(capsys.readouterr().out)["status"] == "warn"

    _write_disputes(project, _dispute(1, "confirmed"), _dispute(2, "confirmed"))
    assert main(["recheck", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "pass"
    assert sorted(_kinds(out)) == ["dispute_confirmed"] * 2 + ["mutant_disputed"] * 2
    assert out["rule_score"] == {"killed": 1, "total": 1}
    assert engine.reruns == []

    _write_disputes(project, _dispute(1, "rejected"), _dispute(2, "confirmed"))
    assert main(["recheck", "--format", "agent"]) == 0
    out = agent_json(capsys)
    assert out["status"] == "warn"
    assert [f["evidence"]["mutant"] for f in out["findings"]] == [f"{FN}__mutmut_1"]
    assert engine.reruns == []
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.rounds, saved.survivor_names) == (0, [f"{FN}__mutmut_1"])

    assert main(["recheck", "--format", "agent"]) == 0
    assert engine.reruns == [[f"{FN}__mutmut_1"]]


def test_dispute_confirmed_is_reported_once(project: Any, engine: FakeEngine, capsys: Any) -> None:
    _write_disputes(project, _dispute(1, "confirmed"), _dispute(2))
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    (f,) = [f for f in out["findings"] if f["kind"] == "dispute_confirmed"]
    assert (f["severity"], f["audience"]) == ("info", "human")
    assert f["location"]["file"] == ".mutineer/disputes.toml"
    assert out["status"] == "pass"

    _base_here(project)
    assert main(["run", "--base", "other", "--no-mutation", "--format", "json"]) == 0
    assert "dispute_confirmed" not in _kinds(json.loads(capsys.readouterr().out))


def _plant_mutants(root: Path) -> None:
    """What mutmut leaves: a copy of the project's tests under ``mutants/``."""
    (root / "mutants" / "tests").mkdir(parents=True, exist_ok=True)
    (root / "mutants" / "tests" / "test_x.py").write_text("def test_x():\n    pass\n")


class TreeEngine(FakeEngine):
    """Writes ``mutants/`` as mutmut does, then returns, or raises ``failure``."""

    def __init__(self, failure: BaseException | None) -> None:
        super().__init__()
        self.failure = failure

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        _plant_mutants(root)
        if self.failure is not None:
            raise self.failure
        return super().run(diff, rule_map, root, seams=seams)

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        _plant_mutants(root)
        if self.failure is not None:
            raise self.failure
        return super().rerun(names, rule_map, root, seams=seams)


ENDINGS = [
    pytest.param(None, 0, "", id="verdict"),
    pytest.param(EngineError("mutmut broke"), 4, "mutineer: mutmut broke", id="engine-error"),
    pytest.param(KeyboardInterrupt(), 130, "", id="ctrl-c"),
]


@pytest.mark.parametrize(("failure", "code", "err"), ENDINGS)
def test_run_removes_mutants_however_the_engine_ends(
    project: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    failure: BaseException | None,
    code: int,
    err: str,
) -> None:
    fake = TreeEngine(failure)
    monkeypatch.setattr(run_cmd, "make_engine", lambda: fake)
    assert main(["run", "--format", "json"]) == code
    assert err in capsys.readouterr().err
    assert fake.runs == (1 if failure is None else 0)
    assert not (project.path / "mutants").exists()


@pytest.mark.parametrize(("failure", "code", "err"), ENDINGS)
def test_recheck_removes_mutants_however_the_engine_ends(
    project: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    failure: BaseException | None,
    code: int,
    err: str,
) -> None:
    monkeypatch.setattr(run_cmd, "make_engine", lambda: FakeEngine())
    assert main(["run", "--format", "json"]) == 0
    fake = TreeEngine(failure)
    monkeypatch.setattr(recheck_cmd, "make_engine", lambda: fake)
    capsys.readouterr()
    assert main(["recheck", "--format", "json"]) == code
    assert err in capsys.readouterr().err
    assert len(fake.reruns) == (1 if failure is None else 0)
    assert not (project.path / "mutants").exists()


def test_a_reused_verdict_removes_a_leftover_mutants(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    assert main(["run", "--format", "json"]) == 0
    first = json.loads(capsys.readouterr().out)
    _plant_mutants(project.path)
    assert main(["run", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == first["status"]
    assert engine.runs == 1
    assert not (project.path / "mutants").exists()


def test_no_mutation_removes_a_leftover_mutants(project: Any, engine: FakeEngine) -> None:
    _plant_mutants(project.path)
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    assert engine.runs == 0
    assert not (project.path / "mutants").exists()


def test_a_recheck_that_stops_early_removes_a_leftover_mutants(
    project: Any, engine: FakeEngine
) -> None:
    _plant_mutants(project.path)
    assert main(["recheck"]) == 4
    assert not (project.path / "mutants").exists()


@pytest.mark.rule("FRESH-001")
def test_fresh_leaves_mutants_alone(project: Any, engine: FakeEngine) -> None:
    main(["run", "--format", "json"])
    _plant_mutants(project.path)
    main(["fresh"])
    assert (project.path / "mutants" / "tests" / "test_x.py").exists()


def test_a_failed_cleanup_keeps_the_verdict(
    project: Any, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def refuse(root: Path) -> None:
        raise PermissionError("busy")

    monkeypatch.setattr(run_cmd, "wipe_mutants", refuse)
    assert main(["run", "--format", "agent"]) == 0
    assert agent_json(capsys)["status"] == "warn"


def test_run_removes_a_plain_file_named_mutants(project: Any, engine: FakeEngine) -> None:
    (project.path / "mutants").write_text("not a directory\n")
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    assert not (project.path / "mutants").exists()


class RecordingEngine(FakeEngine):
    """Records what ``run`` is given."""

    def __init__(self) -> None:
        super().__init__()
        self.given: list[tuple[Diff, RuleMap, Path]] = []
        self.seams: list[dict[str, str]] = []

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        self.given.append((diff, rule_map, root))
        self.seams.append(dict(seams))
        return super().run(diff, rule_map, root, seams=seams)

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        self.seams.append(dict(seams))
        return super().rerun(names, rule_map, root, seams=seams)


def test_the_engine_gets_the_diff_and_the_rule_map(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = RecordingEngine()
    monkeypatch.setattr(run_cmd, "make_engine", lambda: fake)
    assert main(["run", "--format", "json"]) == 0
    ((diff, rule_map, root),) = fake.given
    assert [f.path for f in diff.files] == ["src/pkg/mod.py"]
    assert rule_map == {RULE_TEST: ["DBL-001"]}
    assert root == project.path


def test_judge_works_on_its_root_from_any_directory(
    project: Any, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    verdict = run_cmd.judge(project.path, None, no_mutation=False, no_reuse=False)
    assert verdict.status == "warn"
    assert engine.runs == 1


class Clock:
    """``time`` for ``cli.run``: ``monotonic`` returns ``ticks`` in turn."""

    def __init__(self, *ticks: float) -> None:
        self.ticks = list(ticks)

    def monotonic(self) -> float:
        return self.ticks.pop(0)


def test_a_reused_verdict_reports_its_own_duration(
    project: Any, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert main(["run", "--format", "json"]) == 0
    first = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(run_cmd, "time", Clock(100.0, 100.12345))
    assert main(["run", "--format", "json"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert engine.runs == 1
    assert second["duration_s"] == 0.123
    assert {**second, "duration_s": None} == {**first, "duration_s": None}


def test_run_and_recheck_give_the_engine_the_seams_of_the_rules(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = RULES + '\n[[rule]]\nid = "DBL-002"\nstatement = "no seam"\n'
    project.write(".mutineer/rules.toml", rules)
    fake = RecordingEngine()
    monkeypatch.setattr(run_cmd, "make_engine", lambda: fake)
    monkeypatch.setattr(recheck_cmd, "make_engine", lambda: fake)
    assert main(["run", "--format", "json"]) == 0
    assert main(["recheck", "--format", "json"]) == 0
    assert fake.seams == [{"DBL-001": "pkg.mod.double"}] * 2


@pytest.mark.rule("FRESH-001")
@pytest.mark.rule("REUSE-001")
def test_a_run_against_another_base_is_reused_against_it(
    project: Any, engine: FakeEngine, capsys: Any
) -> None:
    _base_here(project)
    project.write("src/pkg/mod.py", "def double(x):\n    return 2 * x\n")
    assert main(["run", "--base", "other", "--format", "json"]) == 0
    capsys.readouterr()
    assert main(["fresh", "--base", "other"]) == 0
    assert capsys.readouterr().out == "fresh\n"
    assert main(["run", "--base", "other", "--format", "json"]) == 0
    assert engine.runs == 1


class TextEngine(FakeEngine):
    """``FakeEngine`` whose survivors show ``original`` changed to ``mutated`` + their number.

    ``overrides`` replaces the mutated text of a mutant by number, and ``statuses`` its
    (all pass, rule pass) statuses.
    """

    def __init__(self, original: str = "return x * 2", mutated: str = "return x * {}") -> None:
        super().__init__()
        self.original = original
        self.mutated = mutated
        self.overrides: dict[int, str] = {}
        self.statuses: dict[int, tuple[str, str]] = {}

    def _text(self, run: EngineRun) -> EngineRun:
        return run.model_copy(update={"results": [self._shown(r) for r in run.results]})

    def _shown(self, r: MutantResult) -> MutantResult:
        n = int(r.name.rsplit("_", 1)[1])
        status = MutantStatus(self.statuses[n][r.run == "rule"]) if n in self.statuses else r.status
        if status == MutantStatus.KILLED:
            return r.model_copy(
                update={"status": status, "line": None, "original": None, "mutated": None}
            )
        mutated = self.overrides.get(n, self.mutated.format(n + 2))
        return r.model_copy(
            update={"status": status, "line": 2, "original": self.original, "mutated": mutated}
        )

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        return self._text(super().run(diff, rule_map, root, seams=seams))

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        return self._text(super().rerun(names, rule_map, root, seams=seams))


@pytest.fixture
def text_engine(monkeypatch: pytest.MonkeyPatch) -> TextEngine:
    fake = TextEngine()
    monkeypatch.setattr(run_cmd, "make_engine", lambda: fake)
    monkeypatch.setattr(recheck_cmd, "make_engine", lambda: fake)
    return fake


def _rounds(project: Any) -> int:
    saved = state.load(project.path)
    assert saved is not None
    return saved.rounds


def _two_rechecks(project: Any) -> None:
    assert main(["run", "--format", "json"]) == 0
    assert [main(["recheck", "--format", "json"]) for _ in range(2)] == [0, 0]
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_a_run_facing_the_same_survivors_keeps_the_round_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    assert main(["run", "--no-reuse", "--format", "json"]) == 0
    assert text_engine.runs == 2
    assert _rounds(project) == 2
    assert main(["recheck"]) == 0
    assert main(["recheck"]) == 3


@pytest.mark.rule("ROUNDS-002")
def test_a_second_run_facing_the_same_survivors_counts_a_round(
    project: Any, text_engine: TextEngine
) -> None:
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 0
    project.write("tests/test_extra.py", "def test_extra():\n    pass\n")
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 1
    assert main(["run", "--format", "json"]) == 0
    assert (text_engine.runs, _rounds(project)) == (2, 1)


@pytest.mark.rule("ROUNDS-002")
def test_a_run_where_one_survivor_is_left_keeps_the_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    project.write("tests/test_extra.py", "def test_extra():\n    pass\n")
    text_engine.overrides = {2: "return x * 40"}
    assert main(["run", "--format", "json"]) == 0
    assert text_engine.runs == 2
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_changed_code_with_different_survivors_starts_a_new_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    project.write("src/pkg/mod.py", "def double(x):\n    return x + x\n")
    text_engine.original = "return x + x"
    text_engine.mutated = "return x - x * {}"
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 0


FORMATTING = [
    pytest.param(("return x * 2", "return x * {}"), ("return  x*2", "return  x*{}"), id="spaces"),
    pytest.param(
        ("return x * 2", "return x * {}"), ("return (x * 2)", "return (x * {})"), id="parens"
    ),
    pytest.param(
        ("return x * 2", "return x * {}"),
        ("return x * 2  # twice", "return x * {}  # twice"),
        id="comment",
    ),
    pytest.param(
        ("if x * 2:", "if x * {}:"), ("if (x*2):  # twice", "if (x*{}):  # twice"), id="header"
    ),
    pytest.param(
        ("elif x * 2:", "elif x * {}:"),
        ("elif x*2 :  # twice", "elif x*{} :  # twice"),
        id="tokens",
    ),
]


@pytest.mark.rule("ROUNDS-002")
@pytest.mark.parametrize(("before", "after"), FORMATTING)
def test_a_formatting_change_keeps_the_count(
    project: Any, text_engine: TextEngine, before: tuple[str, str], after: tuple[str, str]
) -> None:
    text_engine.original, text_engine.mutated = before
    _two_rechecks(project)
    project.write("src/pkg/mod.py", "def double(x):\n\n    return x  *  2\n")
    text_engine.original, text_engine.mutated = after
    assert main(["run", "--format", "json"]) == 0
    assert text_engine.runs == 2
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_runs_without_mutation_keep_the_count(project: Any, text_engine: TextEngine) -> None:
    _two_rechecks(project)
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    assert _rounds(project) == 2
    assert main(["run", "--format", "json"]) == 0
    assert (text_engine.runs, _rounds(project)) == (2, 2)


@pytest.mark.rule("ROUNDS-002")
def test_a_broken_suite_keeps_the_count(project: Any, text_engine: TextEngine) -> None:
    _two_rechecks(project)
    project.write("tests/test_broken.py", BROKEN_TEST)
    assert main(["run", "--format", "json"]) == 2
    (project.path / "tests/test_broken.py").unlink()
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_disputing_every_survivor_keeps_the_count(project: Any, text_engine: TextEngine) -> None:
    _two_rechecks(project)
    _write_disputes(project, _dispute(1), _dispute(2))
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 2
    (project.path / ".mutineer/disputes.toml").unlink()
    assert main(["run", "--format", "json"]) == 0
    assert (text_engine.runs, _rounds(project)) == (3, 3)


@pytest.mark.rule("ROUNDS-002")
def test_a_state_file_from_before_the_survivor_keys_keeps_the_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    path = project.path / state.STATE_FILE
    data = json.loads(path.read_text())
    old = {k: v for k, v in data.items() if k not in ("survivor_keys", "last_pass")}
    assert set(data) - set(old) == {"survivor_keys", "last_pass"}
    path.write_text(json.dumps(old))
    assert main(["run", "--no-reuse", "--format", "json"]) == 0
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_a_first_run_without_mutation_spends_no_round(
    project: Any, text_engine: TextEngine
) -> None:
    assert main(["run", "--no-mutation", "--format", "json"]) == 0
    assert _rounds(project) == 0
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 0


@pytest.mark.rule("ROUNDS-002")
def test_renumbered_survivors_with_the_same_text_keep_the_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    project.write("tests/test_extra.py", "def test_extra():\n    pass\n")
    text_engine.overrides = {1: "return x * 4", 2: "return x * 5"}
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 2


@pytest.mark.rule("ROUNDS-002")
def test_survivors_now_caught_only_by_implementation_tests_start_a_new_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    project.write("tests/test_extra.py", "def test_extra():\n    pass\n")
    text_engine.statuses = {1: ("killed", "survived"), 2: ("killed", "survived")}
    text_engine.overrides = {3: "return x * 50"}
    text_engine.statuses[3] = ("survived", "survived")
    assert main(["run", "--format", "json"]) == 0
    saved = state.load(project.path)
    assert saved is not None
    kinds = sorted(f.kind for f in saved.verdict.findings)
    assert kinds == ["guarded_by_impl_only", "survivor_rule"]
    assert saved.rounds == 0


@pytest.mark.rule("ROUNDS-002")
def test_survivors_under_a_confirmed_dispute_start_a_new_count(
    project: Any, text_engine: TextEngine
) -> None:
    _two_rechecks(project)
    _write_disputes(project, _dispute(1, "confirmed"), _dispute(2, "confirmed"))
    text_engine.overrides = {3: "return x * 50"}
    text_engine.statuses = {3: ("survived", "survived")}
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 0


@pytest.mark.rule("ROUNDS-002")
def test_a_survivor_a_recheck_killed_doesnt_keep_the_count(
    project: Any, text_engine: TextEngine
) -> None:
    assert main(["run", "--format", "json"]) == 0
    text_engine.killed_on_rerun = {f"{FN}__mutmut_1"}
    assert main(["recheck", "--format", "json"]) == 0
    assert _rounds(project) == 1
    project.write("tests/test_extra.py", "def test_extra():\n    pass\n")
    text_engine.statuses = {2: ("killed", "killed")}
    assert main(["run", "--format", "json"]) == 0
    assert _rounds(project) == 0


class RerunEngine(FakeEngine):
    """``FakeEngine`` whose first run takes ``took`` seconds and whose rerun takes
    ``rerun_took`` and, with ``failing_output``, finds the suite failing with that output."""

    def __init__(
        self, *, took: float = 0.5, rerun_took: float = 0.1, failing_output: str | None = None
    ) -> None:
        super().__init__()
        self.took, self.rerun_took, self.failing_output = took, rerun_took, failing_output

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        return super().run(diff, rule_map, root).model_copy(update={"duration_s": self.took})

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        rerun = (
            super().rerun(names, rule_map, root).model_copy(update={"duration_s": self.rerun_took})
        )
        if self.failing_output is None:
            return rerun
        return rerun.model_copy(
            update={"baseline_failed": True, "baseline_output": self.failing_output, "results": []}
        )


def use(monkeypatch: pytest.MonkeyPatch, engine: FakeEngine) -> None:
    monkeypatch.setattr(run_cmd, "make_engine", lambda: engine)
    monkeypatch.setattr(recheck_cmd, "make_engine", lambda: engine)


def finding_details(markdown: str) -> dict[str, list[str]]:
    """Each finding kind in a markdown report, with the evidence lines under its finding."""
    details: dict[str, list[str]] = {}
    lines: list[str] = []
    for line in markdown.splitlines():
        if line.startswith("- **"):
            lines = details.setdefault(line.split("`")[1], [])
        elif line.startswith("  - ") and not line.startswith("  - _Next:_"):
            lines.append(line.removeprefix("  - "))
    return details


@pytest.mark.rule("ROUNDS-001")
@pytest.mark.parametrize(("lines", "left_out"), [(21, "1 earlier line"), (23, "3 earlier lines")])
def test_a_suite_that_fails_in_the_rerun_blocks_the_recheck_and_costs_a_round(
    project: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any, lines: int, left_out: str
) -> None:
    output = "\n".join(f"rerun line {i}" for i in range(1, lines + 1))
    engine = RerunEngine(failing_output=output)
    use(monkeypatch, engine)
    main(["run"])
    capsys.readouterr()
    assert main(["recheck", "--format", "markdown"]) == 2
    report = capsys.readouterr().out
    assert report.startswith("## Mutineer: BLOCK")
    shown = [f"`rerun line {i}`" for i in range(lines - 19, lines + 1)]
    assert finding_details(report)["baseline_failed"] == [
        f"… {left_out} left out; --format json has them",
        *shown,
    ]
    assert len(engine.reruns) == 1
    saved = state.load(project.path)
    assert saved is not None
    assert (saved.rounds, saved.survivor_names) == (1, [f"{FN}__mutmut_1", f"{FN}__mutmut_2"])


@pytest.mark.rule("ROUNDS-001")
def test_recheck_stores_its_round_with_the_time_both_passes_took(
    project: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, RerunEngine(took=0.5, rerun_took=0.1234))
    main(["run"])
    assert main(["recheck"]) == 0
    saved = state.load(project.path)
    assert saved is not None and saved.engine_run is not None
    assert (saved.rounds, saved.last_pass) == (1, "recheck")
    assert saved.engine_run.duration_s == 0.623


HALF = "pkg.mod.x_half"
LEFT_OUT = "tests/test_cases.py::test_cases"
IMPL_TEST = """\
from pkg.mod import double


def test_impl():
    assert double(2) == 4
"""
UNKNOWN_RULE_TEST = """\
import pytest


@pytest.mark.rule("NOPE-001")
def test_unknown():
    assert True
"""


class EvidenceEngine(FakeEngine):
    """``FakeEngine`` plus a function no rule test runs, with a survivor a left-out test may
    have caught, and a changed line mutmut can't mutate."""

    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        run = super().run(diff, rule_map, root)
        half = MutantResult(
            name=f"{HALF}__mutmut_1",
            function=HALF,
            run="all",
            status=MutantStatus.SURVIVED,
            line=5,
            original="return x / 2",
            mutated="return x / 3",
        )
        return run.model_copy(
            update={
                "functions": [
                    *run.functions,
                    FunctionRef(
                        mutmut_name=HALF,
                        file="src/pkg/mod.py",
                        qualname="half",
                        start_line=4,
                        end_line=5,
                    ),
                ],
                "results": [*run.results, half],
                "tests_by_function": {
                    **run.tests_by_function,
                    HALF: ["tests/test_impl.py::test_impl"],
                },
                "unmeasured": [
                    UnmeasuredLocation(file="src/pkg/mod.py", line=7, reason="module_level")
                ],
                "tests_not_run": [
                    LeftOutTest(test=LEFT_OUT, missing=f"{LEFT_OUT}[3-1797366798]", covers=[HALF])
                ],
            }
        )


@pytest.mark.rule("ROUNDS-001")
def test_recheck_reruns_the_survivors_and_shows_every_finding_with_its_evidence(
    project: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    engine = EvidenceEngine()
    use(monkeypatch, engine)
    project.write("tests/test_impl.py", IMPL_TEST)
    _base_here(project)
    project.write("tests/test_impl.py", IMPL_TEST.replace("double(2) == 4", "double(2)"))
    project.write("tests/test_unknown.py", UNKNOWN_RULE_TEST)
    project.write(".mutineer/rules.toml", RULES.replace("double doubles", "double returns 2x"))
    main(["run", "--base", "other"])
    capsys.readouterr()
    assert main(["recheck", "--format", "markdown"]) == 0
    details = finding_details(capsys.readouterr().out)
    assert engine.reruns == [[f"{FN}__mutmut_1", f"{FN}__mutmut_2"]]
    assert details["survivor_unowned"] == [
        "line 5: `return x / 2` → `return x / 3` (all pass survived)",
        f"not run: `{LEFT_OUT}`",
    ]
    assert details["test_not_run"] == [f"not found: `{LEFT_OUT}[3-1797366798]`"]
    assert details["unmeasured_change"] == ["line 7: module_level"]
    assert details["impl_test_changed"] == [
        "before: `assert double(2) == 4`",
        "after: `assert double(2)`",
    ]
    assert details["unknown_rule_id"] == ["test: `tests/test_unknown.py::test_unknown`"]
    assert details["rules_file_changed"] == []
    saved = state.load(project.path)
    assert saved is not None and saved.rounds == 1
