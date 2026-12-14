"""scripts/checks.py reuses a passing check on the same tree and reruns it otherwise"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = next(
    p / "scripts" / "checks.py"
    for p in Path(__file__).resolve().parents
    if (p / "scripts" / "checks.py").is_file()
)


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("checks", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def repo(git_repo: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git_repo.write("src/app.py", "x = 1\n")
    git_repo.write(".gitignore", "ignored/\n")
    git_repo.commit("base")
    return git_repo


def counting_check(counter: Path, exit_code: int = 0, also: str = "") -> list[str]:
    """A check that appends a line to ``counter`` each time it runs, then runs ``also``."""
    code = (
        "import sys; "
        f"open({str(counter)!r}, 'a').write('ran\\n'); "
        "print('check output'); "
        f"{also or 'pass'}; "
        f"sys.exit({exit_code})"
    )
    return [sys.executable, "-c", code]


def runs(counter: Path) -> int:
    return len(counter.read_text().splitlines()) if counter.exists() else 0


def test_a_passing_check_is_reused_on_the_same_tree(
    repo: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    check = counting_check(counter)
    assert script.main(check, repo.path) == 0
    capsys.readouterr()
    assert script.main(check, repo.path) == 0
    assert runs(counter) == 1
    out = capsys.readouterr().out
    assert "check output" in out
    assert "reused, not rerun: exit 0" in out


def test_the_saved_result_records_command_exit_code_time_and_output(
    repo: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load_script()
    check = counting_check(tmp_path / "counter")
    script.main(check, repo.path)
    saved = list((repo.path / ".git" / "check-results").glob("*/*.json"))
    assert len(saved) == 1
    result = json.loads(saved[0].read_text())
    assert result["command"] == check
    assert result["exit_code"] == 0
    assert result["duration_s"] >= 0
    assert result["output_tail"] == ["check output"]
    capsys.readouterr()
    assert script.main(["--list"], repo.path) == 0
    assert f"exit 0 in {result['duration_s']} s" in capsys.readouterr().out


@pytest.mark.parametrize(
    "change",
    [
        "edit a tracked file",
        "add an untracked file",
        "delete a tracked file",
        "commit nothing new but move the merge-base",
    ],
)
def test_a_change_to_the_tree_or_merge_base_reruns_the_check(
    repo: Any, tmp_path: Path, change: str
) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    check = counting_check(counter)
    script.main(check, repo.path)
    if change == "edit a tracked file":
        repo.write("src/app.py", "x = 2\n")
    elif change == "add an untracked file":
        repo.write("src/new.py", "")
    elif change == "delete a tracked file":
        (repo.path / "src" / "app.py").unlink()
    else:
        repo.git("checkout", "-q", "-b", "work")
        repo.git("checkout", "-q", "main")
        repo.git("commit", "-q", "--allow-empty", "-m", "main moves")
        repo.git("checkout", "-q", "work")
        repo.git("rebase", "-q", "main")
    script.main(check, repo.path)
    assert runs(counter) == 2


def test_ignored_and_excluded_files_do_not_rerun_the_check(repo: Any, tmp_path: Path) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    check = counting_check(counter)
    (repo.path / ".git" / "info").mkdir(exist_ok=True)
    (repo.path / ".git" / "info" / "exclude").write_text("notes/\n")
    script.main(check, repo.path)
    repo.write("notes/task.md", "Status: In Progress\n")
    repo.write("ignored/build.txt", "")
    script.main(check, repo.path)
    assert runs(counter) == 1


def test_the_real_index_is_untouched(repo: Any, tmp_path: Path) -> None:
    script = load_script()
    repo.write("src/new.py", "")
    before = repo.git("status", "--porcelain")
    script.main(counting_check(tmp_path / "counter"), repo.path)
    assert repo.git("status", "--porcelain") == before == "?? src/new.py\n"


def test_a_different_command_is_not_reused(repo: Any, tmp_path: Path) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    script.main(counting_check(counter), repo.path)
    script.main([*counting_check(counter), "extra-arg"], repo.path)
    assert runs(counter) == 2


def test_a_failing_check_returns_its_exit_code_and_always_reruns(
    repo: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    check = counting_check(counter, exit_code=3)
    assert script.main(check, repo.path) == 3
    assert script.main(check, repo.path) == 3
    assert runs(counter) == 2
    assert "saved: exit 3" in capsys.readouterr().out


def test_a_check_that_changes_the_tree_is_not_saved(
    repo: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = load_script()
    counter = tmp_path / "counter"
    app = repo.path / "src" / "app.py"
    check = counting_check(counter, also=f"open({str(app)!r}, 'a').write('y = 1\\n')")
    script.main(check, repo.path)
    assert "not saved" in capsys.readouterr().out
    script.main(check, repo.path)
    assert runs(counter) == 2
