"""scripts/corpus.py fails a change whose outcome differs from the one pinned for it"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = next(
    p / "scripts" / "corpus.py"
    for p in Path(__file__).resolve().parents
    if (p / "scripts" / "corpus.py").is_file()
)


@pytest.fixture(scope="module")
def corpus() -> ModuleType:
    spec = importlib.util.spec_from_file_location("corpus", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["corpus"] = module
    spec.loader.exec_module(module)
    return module


def report(status: str, *kinds: str) -> dict[str, Any]:
    return {"status": status, "findings": [{"kind": k} for k in kinds]}


def test_every_corpus_change_has_a_well_formed_pinned_outcome(corpus: ModuleType) -> None:
    for repo in corpus.REPOS:
        assert set(corpus.load_expected(repo)) == set(repo.changes)


def test_a_report_matching_its_pin_is_no_failure(corpus: ModuleType) -> None:
    pinned = corpus.Outcome("warn", ("survivor_rule", "unmeasured_change"))
    got = corpus.outcome_of(report("warn", "unmeasured_change", "survivor_rule", "survivor_rule"))
    assert corpus.mismatch(pinned, got) is None


def test_a_warn_turned_block_is_caught_and_named(corpus: ModuleType) -> None:
    pinned = corpus.Outcome("warn", ("survivor_rule",))
    got = corpus.outcome_of(report("block", "baseline_failed"))
    evidence = corpus.mismatch(pinned, got)
    assert evidence is not None
    assert "expected: status warn, kinds [survivor_rule]" in evidence
    assert "got:      status block, kinds [baseline_failed]" in evidence


def test_a_lost_or_new_finding_kind_is_caught(corpus: ModuleType) -> None:
    pinned = corpus.Outcome("pass", ("unmeasured_change",))
    assert corpus.mismatch(pinned, corpus.outcome_of(report("pass"))) is not None
    got = corpus.outcome_of(report("pass", "unmeasured_change", "survivor_unowned"))
    assert corpus.mismatch(pinned, got) is not None


def test_a_call_with_no_verdict_is_caught(corpus: ModuleType) -> None:
    evidence = corpus.mismatch(corpus.Outcome("pass", ()), corpus.outcome_of(None))
    assert evidence is not None and "got:      status no verdict" in evidence


def write_repo(corpus: ModuleType, tmp_path: Path, text: str) -> Any:
    repo = corpus.Repo(name="demo", changes=("small", "large"), install=(), commit_changes=True)
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / corpus.EXPECTED).write_text(text)
    return repo


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[small]\nstatus = "pass"\nkinds = []\n', "no outcome pinned for 'large'"),
        (
            '[small]\nstatus = "pass"\nkinds = []\n[large]\nstatus = "pass"\nkinds = []\n'
            '[huge]\nstatus = "pass"\nkinds = []\n',
            "no such change: huge",
        ),
        ('[small]\nstatus = "ok"\nkinds = []\n[large]\nstatus = "pass"\nkinds = []\n', "status"),
        ('[small]\nstatus = "pass"\nkinds = "x"\n[large]\nstatus = "pass"\nkinds = []\n', "kinds"),
        ('[small]\nstatus = "pass"\n[large]\nstatus = "pass"\nkinds = []\n', "keys"),
        ("[small\n", "demo"),
    ],
)
def test_a_missing_or_malformed_pin_is_refused(
    corpus: ModuleType, tmp_path: Path, text: str, message: str
) -> None:
    repo = write_repo(corpus, tmp_path, text)
    with pytest.raises(ValueError, match=message):
        corpus.load_expected(repo, tmp_path)


def test_a_repo_without_a_pin_file_is_refused(corpus: ModuleType, tmp_path: Path) -> None:
    repo = corpus.Repo(name="demo", changes=("small",), install=(), commit_changes=True)
    with pytest.raises(ValueError, match=r"expected\.toml"):
        corpus.load_expected(repo, tmp_path)


def test_the_cli_refuses_a_bad_pin_before_building(
    corpus: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = write_repo(corpus, tmp_path, '[small]\nstatus = "pass"\nkinds = []\n')
    load = corpus.load_expected
    monkeypatch.setattr(corpus, "REPOS", (repo,))
    monkeypatch.setattr(corpus, "load_expected", lambda r: load(r, tmp_path))
    work = tmp_path / "work"
    with pytest.raises(SystemExit) as exc:
        corpus.main(["--dir", str(work)])
    assert exc.value.code == 2
    assert not work.exists()
