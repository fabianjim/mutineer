"""Every pytest session Mutineer starts is started the same way (slow: runs mutmut)

Mutineer starts pytest three ways: the rule-map collection and the no-mutant baseline as
``python -m pytest`` subprocesses in the project root, and mutmut's sessions in-process in
the launcher, from ``mutants/``. A project whose suite runs under plain pytest must run
under all three, and all three must see the same environment.

The repo is flat (the package next to ``tests/``, no ``pythonpath`` setting), so its tests
import the package only because the directory pytest runs in is on ``sys.path``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

PROBE = """
import json
import os
import sys


def pytest_configure(config):
    cache_dir = None
    if config.pluginmanager.has_plugin("cacheprovider"):
        cache_dir = str(config.rootpath / config.getini("cache_dir"))
    record = {{
        "in_mutants": os.path.basename(os.getcwd()) == "mutants",
        "PYTHONSAFEPATH": os.environ.get("PYTHONSAFEPATH"),
        "NO_COLOR": os.environ.get("NO_COLOR"),
        "dont_write_bytecode": sys.dont_write_bytecode,
        "stdin_is_devnull": os.path.samestat(os.fstat(0), os.stat(os.devnull)),
        "cache_dir": cache_dir,
        "ignores_mutants": "mutants" in (config.getoption("ignore") or []),
        "collect_only": config.getoption("collectonly"),
    }}
    with open({log!r}, "a") as f:
        f.write(json.dumps(record) + "\\n")
"""


def flat_repo(
    git_repo: Any,
    *,
    addopts: str = "",
    change: str = "function",
    conftest: str = "",
    files: dict[str, str] | None = None,
) -> Path:
    """The flat ``calc`` repo on branch ``agent``, one commit ahead of ``main``.

    ``change="function"`` adds a function and its test, so mutmut runs; ``"constant"``
    adds only module-level code, so the baseline runs instead. ``files`` go in the base
    commit too.
    """
    pyproject = (
        '[project]\nname = "calc"\nversion = "0"\n'
        '[tool.mutmut]\nsource_paths = ["calc"]\npytest_add_cli_args_test_selection = ["tests/"]\n'
    )
    if addopts:
        pyproject += f"[tool.pytest.ini_options]\naddopts = {json.dumps(addopts)}\n"
    git_repo.write("pyproject.toml", pyproject)
    git_repo.write("calc/__init__.py", "def add(a, b):\n    return a + b\n")
    git_repo.write(
        "tests/test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"
    )
    if conftest:
        git_repo.write("tests/conftest.py", conftest)
    for path, text in (files or {}).items():
        git_repo.write(path, text)
    git_repo.write(".gitignore", "mutants/\n.mutineer/*\n!.mutineer/rules.toml\n")
    git_repo.commit("base")
    git_repo.git("checkout", "-q", "-b", "agent")
    if change == "function":
        git_repo.write(
            "calc/__init__.py",
            "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n",
        )
        tests = git_repo.path / "tests/test_calc.py"
        test_sub = "\nfrom calc import sub\n\ndef test_sub():\n    assert sub(5, 3) == 2\n"
        tests.write_text(tests.read_text() + test_sub)
    else:
        git_repo.write("calc/__init__.py", "LIMIT = 10\n\ndef add(a, b):\n    return a + b\n")
    git_repo.commit("change")
    return Path(git_repo.path)


@contextmanager
def stdin_from_a_pipe() -> Iterator[None]:
    """fd 0 is a pipe nobody writes to, as a terminal nobody types in: a session that
    inherits it is told apart from one given /dev/null (pytest's own capture already put
    /dev/null on fd 0 of this test)."""
    read, write = os.pipe()
    saved = os.dup(0)
    os.dup2(read, 0)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read, write):
            os.close(fd)


UNMEASURED = {"function": (), "constant": ("unmeasured_change",)}
"""The kinds each ``change`` gives: module-level code is reported, never measured."""


def run(shape: Any, root: Path, change: str = "function", *, corpus: bool = True) -> Any:
    """``corpus=False`` when the test sets ``PYTHONSAFEPATH``: plain pytest in that
    environment can't import the flat package, which is why Mutineer drops it."""
    return shape(
        root,
        "--no-reuse",
        "--base",
        "main",
        status="pass",
        kinds=UNMEASURED[change],
        corpus=corpus,
    )


def test_flat_repo(git_repo: Any, shape: Any) -> None:
    assert run(shape, flat_repo(git_repo)).code == 0


@pytest.mark.parametrize("option", ["--ff", "--lf", "--nf", "--sw"])
def test_addopts_that_need_the_cache_plugin(git_repo: Any, shape: Any, option: str) -> None:
    ran = run(shape, flat_repo(git_repo, addopts=option))
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 1, "total": 1}


def test_new_first_with_an_older_rule_test(git_repo: Any, shape: Any) -> None:
    """A rule test and a newer impl test both catch sub's mutant; ``--nf`` on an empty
    cache would run the newer file first, so the rule pass would see the impl test fail
    first."""
    rules = (
        'version = 1\n\n[[rule]]\nid = "CALC-001"\nstatement = "sub subtracts"\nseam = "calc.sub"\n'
    )
    conftest = (
        "def pytest_configure(config):\n"
        '    config.addinivalue_line("markers", "rule(*ids): rule ids")\n'
    )
    rule_test = (
        "import pytest\nfrom calc import sub\n\n\n"
        '@pytest.mark.rule("CALC-001")\ndef test_sub_rule():\n    assert sub(5, 3) == 2\n'
    )
    root = flat_repo(
        git_repo,
        addopts="--nf",
        conftest=conftest,
        files={".mutineer/rules.toml": rules, "tests/test_rule.py": rule_test},
    )
    os.utime(root / "tests/test_rule.py", (1_000_000, 1_000_000))
    ran = run(shape, root)
    assert ran.code == 0
    assert ran.report["rule_score"] == {"killed": 1, "total": 1}


@pytest.mark.parametrize("change", ["function", "constant"])
def test_non_utf8_output_under_dash_s(git_repo: Any, shape: Any, change: str) -> None:
    root = flat_repo(git_repo, addopts="-s", change=change)
    (root / "tests/test_bad.py").write_text('import os\n\nos.write(1, b"bad \\xff byte\\n")\n')
    assert run(shape, root, change).code == 0


def test_pythonsafepath_set(git_repo: Any, shape: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    root = flat_repo(git_repo)
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    ran = run(shape, root, corpus=False)
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 1, "total": 1}


@pytest.mark.parametrize("change", ["function", "constant"])
def test_every_session_sees_the_same_environment(
    git_repo: Any,
    shape: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: str,
) -> None:
    """``-s`` lets the session's own stdin reach the tests; without it pytest points fd 0
    at /dev/null itself. mutmut's sessions run inside ``mutants/``, which holds no
    ``mutants/`` to ignore."""
    log = tmp_path / "sessions.jsonl"
    root = flat_repo(git_repo, addopts="-s", change=change, conftest=PROBE.format(log=str(log)))
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    monkeypatch.setenv("FORCE_COLOR", "1")

    with stdin_from_a_pipe():
        ran = run(shape, root, change, corpus=False)
    assert ran.code == 0

    records = [json.loads(line) for line in log.read_text().splitlines()]
    collection = [r for r in records if r["collect_only"] and not r["in_mutants"]]
    others = [r for r in records if r not in collection]
    assert len(collection) == 1
    if change == "function":
        assert others and all(r["in_mutants"] for r in others)
    else:
        assert [r["in_mutants"] for r in others] == [False]
    for r in records:
        assert r["PYTHONSAFEPATH"] is None
        assert r["NO_COLOR"] == "1"
        assert r["dont_write_bytecode"] is True
        assert r["stdin_is_devnull"] is True
        assert r["ignores_mutants"] or r["in_mutants"]
        assert r["cache_dir"] is not None
        assert not Path(r["cache_dir"]).is_relative_to(root)
    caches = [r["cache_dir"] for r in records]
    assert len(set(caches)) == len(caches)


def test_shop_without_pythondontwritebytecode(
    shop_copy: Any, shape: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run leaves no ``.pytest_cache`` or ``__pycache__`` in the project."""
    root = shop_copy.path
    shop_copy.git("checkout", "-q", "agent")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    ran = shape(root, "--no-reuse", status="pass", kinds=("survivor_unowned", "survivor_unowned"))
    assert ran.code == 0
    left = [
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.name in (".pytest_cache", "__pycache__")
        and p.relative_to(root).parts[0] not in ("mutants", ".mutineer", ".git")
    ]
    assert left == []
