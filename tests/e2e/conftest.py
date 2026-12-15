"""Fixtures for the end-to-end tests.

- ``mutineer``: runs the CLI in-process in a repo and returns the exit code and the
  parsed report. ``fmt="json"`` (default) or ``"agent"`` parse JSON; other formats return
  the text. The report goes to a file outside the repo unless ``to_stdout`` is set.
  Every call is checked against the oracles in ``tests/oracles.py``, and against
  ``also`` (for instance ``CORPUS_ORACLES``) when given; a broken oracle fails the test,
  naming it. ``skip`` names oracles a test's repo breaks by design; each must exist.
- ``shop_copy``: a private copy of the fixture repo in ``tmp_path``, on ``main``, for tests
  that change files, configs or ``mutants/``. It has the same helpers as ``shop_repo``.
- ``engine``: a ``MutmutEngine``.
- ``ship_rule_map``: the rule map ``collect_rule_map`` returns on the fixture, built by
  hand so these tests don't depend on ``collect_rule_map``.
- ``diff_of``: ``load_diff`` for a repo, against ``main`` by default.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mutineer.cli import main
from mutineer.engine.mutmut_engine import MutmutEngine
from mutineer.gitdiff import load_diff
from mutineer.models import Diff, RuleMap
from oracles import ORACLES, Call, Oracle, assert_holds, git_status

Mutineer = Callable[..., tuple[int, Any]]

SHIP_RULE_MAP: RuleMap = {
    "tests/rules/test_shipping_rules.py::test_well_over_threshold_ships_free": ["SHIP-003"],
    "tests/rules/test_shipping_rules.py::test_small_order_pays": ["SHIP-003"],
}


@pytest.fixture
def mutineer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Mutineer:
    calls = 0

    def call(
        root: Path,
        *args: str,
        fmt: str = "json",
        to_stdout: bool = False,
        also: tuple[Oracle, ...] = (),
        skip: tuple[str, ...] = (),
    ) -> tuple[int, Any]:
        nonlocal calls
        calls += 1
        monkeypatch.chdir(root)
        argv = [*args, "--format", fmt]
        target = tmp_path / f"report-{calls}.out"
        if not to_stdout:
            argv += ["--output", str(target)]
        capsys.readouterr()
        before = git_status(root)
        code = main(argv)
        captured = capsys.readouterr()
        text = captured.out if to_stdout else (target.read_text() if target.exists() else "")
        done = Call(root, tuple(argv), code, text, captured.err, before)
        oracles = (*ORACLES, *also)
        unknown = set(skip) - {o.name for o in oracles}
        assert not unknown, f"no oracle to skip named {sorted(unknown)}"
        assert_holds(done, tuple(o for o in oracles if o.name not in skip))
        if not text:
            return code, captured.err
        return code, json.loads(text) if fmt in ("json", "agent") else text

    return call


@pytest.fixture
def shop_copy(shop_repo: Any, tmp_path: Path) -> Any:
    shop_repo.checkout("main")
    dst = tmp_path / "shop"
    shutil.copytree(shop_repo.path, dst, symlinks=True)
    return type(shop_repo)(dst)


@pytest.fixture
def engine() -> MutmutEngine:
    return MutmutEngine()


@pytest.fixture
def ship_rule_map() -> RuleMap:
    return dict(SHIP_RULE_MAP)


@pytest.fixture
def diff_of() -> Callable[..., Diff]:
    def load(root: Path, base: str = "main") -> Diff:
        return load_diff(root, base, ".mutineer/rules.toml")

    return load
