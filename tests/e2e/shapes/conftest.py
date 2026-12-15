"""Shapes: tiny generated repos, each reproducing one repo feature that once broke Mutineer

A shape builds its repo, runs the real ``mutineer run`` on it through the ``mutineer``
fixture (so every oracle in ``tests/oracles.py`` checks the call) and pins the outcome:
the status, the kinds of every finding, and the agent report's ``next_command``.

- ``shape``: runs ``mutineer run --format json`` with the given arguments in a repo,
  asserts the pinned outcome (``status``, ``kinds``: every finding's kind, sorted, and
  ``next_command``) and returns a ``Ran``: the exit code, the JSON report and the agent
  report. The agent report is what ``--format agent`` prints for the same verdict,
  rendered from it rather than by a second run. ``corpus=True`` (default) applies the
  corpus-only oracles (``CORPUS_ORACLES``) too: a shape repo is configured to run, so it
  gets a verdict and plain pytest passes after the call. A shape whose suite fails under
  plain pytest, or whose plain pytest the test's environment breaks, passes
  ``corpus=False``. ``skip`` names oracles the shape's repo breaks by design, as for the
  ``mutineer`` fixture.
  ``children`` caps the processes mutmut starts (its ``--max-children``), and so how the
  stats run is split, for a shape that needs its tests dealt into a given number of
  processes; by default mutmut uses one per CPU, as for a user. The cap holds for the
  rest of the test, so a ``recheck`` after it runs with it too.
- ``pkg_repo``: builds the ``pkg`` repo most shapes use: ``src/pkg`` with tests under
  ``tests/`` (a file name -> text dict, or one text for ``tests/test_m.py``), an empty
  ``tests/conftest.py`` unless one is given, ``tests/helper.py`` holding ``STATE = {}`` for
  tests that share state, and a rules file naming ``rules`` (ids, no seams) when given, all
  committed on ``main``. ``src/pkg/m.py`` (``module``: ``f`` adds 1, ``g`` doubles) is then
  written uncommitted, so the diff adds both functions.

Run every shape with ``uv run pytest -n auto tests/e2e/shapes``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from mutineer.cli import recheck as recheck_cmd
from mutineer.cli import run as run_cmd
from mutineer.engine.mutmut_engine import MutmutEngine
from mutineer.models import Verdict
from mutineer.reporters import agent
from oracles import CORPUS_ORACLES


@dataclass(frozen=True)
class Outcome:
    """What a shape pins: the status, the sorted finding kinds and ``next_command``."""

    status: str
    kinds: tuple[str, ...] = ()
    next_command: str | None = None


@dataclass(frozen=True)
class Ran:
    code: int
    report: dict[str, Any]
    agent: dict[str, Any]


Shape = Callable[..., Ran]

MODULE = """\
def f(x):
    return x + 1


def g(x):
    return x * 2
"""


@pytest.fixture
def pkg_repo(git_repo: Any) -> Callable[..., Path]:
    def build(
        tests: str | dict[str, str],
        *,
        isolation: str = "fork",
        conftest: str = "",
        rules: tuple[str, ...] = (),
        module: str = MODULE,
    ) -> Path:
        git_repo.write(
            "pyproject.toml",
            '[project]\nname = "pkg"\nversion = "0"\n'
            f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n'
            '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
        )
        git_repo.write(".gitignore", "mutants/\n.mutineer/*\n!.mutineer/rules.toml\n")
        git_repo.write("src/pkg/__init__.py", "")
        git_repo.write("tests/conftest.py", conftest)
        git_repo.write("tests/helper.py", "STATE = {}\n")
        files = {"tests/test_m.py": tests} if isinstance(tests, str) else tests
        for rel, text in files.items():
            git_repo.write(rel, text)
        if rules:
            git_repo.write(
                ".mutineer/rules.toml",
                "version = 1\n"
                + "".join(f'\n[[rule]]\nid = "{r}"\nstatement = "{r} holds"\n' for r in rules),
            )
        git_repo.commit("base")
        git_repo.write("src/pkg/m.py", module)
        return Path(git_repo.path)

    return build


@pytest.fixture
def shape(mutineer: Any, monkeypatch: pytest.MonkeyPatch) -> Shape:
    def run(
        root: Path,
        *args: str,
        status: str,
        kinds: tuple[str, ...] = (),
        next_command: str | None = None,
        corpus: bool = True,
        children: int | None = None,
        skip: tuple[str, ...] = (),
    ) -> Ran:
        if children is not None:
            for module in (run_cmd, recheck_cmd):
                monkeypatch.setattr(
                    module, "make_engine", lambda: MutmutEngine(max_children=children)
                )
        code, report = mutineer(
            root, "run", *args, also=CORPUS_ORACLES if corpus else (), skip=skip
        )
        assert isinstance(report, dict), report
        agent_report = agent.dump(agent.report(Verdict.model_validate(report)))
        got = Outcome(
            report["status"],
            tuple(sorted(f["kind"] for f in report["findings"])),
            agent_report["next_command"],
        )
        assert got == Outcome(status, kinds, next_command), report["findings"]
        return Ran(code, report, agent_report)

    return run
