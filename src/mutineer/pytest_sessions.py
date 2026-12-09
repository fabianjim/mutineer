"""What every pytest session Mutineer starts has in common.

Mutineer starts pytest three ways: the rule-map collection (``rules.collect``) and the
baseline with no mutable function (``MutmutEngine._pytest_baseline``) run
``python -m pytest`` in the project root, and mutmut's sessions run in-process in the
launcher (``engine._launch``), from ``mutants/``, with mutmut's own arguments. They can't
share a command line, so they share this module, and each session differs from the others
only where its own docstring says why.

- ``run`` starts every such subprocess (pytest itself, or the launcher):

  - ``PYTHONDONTWRITEBYTECODE=1``: no ``__pycache__/`` in the project.
  - ``NO_COLOR=1``: the output becomes report evidence, so no colour codes (pytest and
    mutmut's spinners honour it; an explicit ``PY_COLORS=1`` still wins in pytest).
  - ``PYTHONSAFEPATH`` removed. mutmut's sessions import the project from ``mutants/``,
    which mutmut puts on ``sys.path`` itself whatever ``PYTHONSAFEPATH`` says;
    ``python -m pytest`` puts the root there only without it. Removed, collection and the
    baseline import the project as mutmut's sessions do, and the project's tests (and the
    processes they start) see the same environment in all three.
  - stdin is ``/dev/null``: under ``-s`` a test that reads stdin would otherwise wait on
    the terminal ``mutineer`` was started from.
  - output is decoded with ``errors="replace"``: under ``-s`` a test can write any bytes,
    and a byte that isn't UTF-8 must not crash Mutineer.

- ``cache_args`` keeps pytest's cache plugin on but points it at a new, empty dir outside
  the project, one per session. On, because a project's ``addopts`` may use an option it
  defines (``--lf``, ``--ff``, ``--nf``, ``--sw``) and pytest refuses the option without
  it; outside the project, because Mutineer never writes there; new per session, because
  a cache left by one session (``--lf``'s failures, ``--sw``'s position) would change which
  tests a later one runs, so one mutant's result could change another's. With an empty
  cache ``--lf``, ``--ff`` and ``--sw`` change nothing; ``--nf`` still counts every test
  as new and sorts them all by file mtime, so the launcher's rule-first plugin turns it
  off in the mutmut sessions that run rule tests first (``_launch._rule_first_plugin``
  says why). A ``cache_dir`` the project passes in mutmut's ``pytest_add_cli_args`` comes
  later on the command line and wins, as a ``--basetemp`` there does.

- ``ROOT_ARGS``: the subprocess sessions run in the project root, so they also pass
  ``--rootdir=.``, as mutmut does in its sessions, and ``--ignore=mutants``, mutmut's copy
  of the tests. mutmut's sessions run inside ``mutants/``, which holds no ``mutants/``.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

ROOT_ARGS = ("--rootdir=.", "--ignore=mutants")
"""Arguments of every pytest subprocess Mutineer starts in the project root."""


def environment() -> dict[str, str]:
    """The environment of every process Mutineer starts pytest in."""
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    env.pop("PYTHONSAFEPATH", None)
    return env


def cache_args(cache_dir: str | Path) -> list[str]:
    """Point pytest's cache at ``cache_dir``: a new, empty dir outside the project."""
    return ["-o", f"cache_dir={cache_dir}"]


def run(cmd: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` in ``cwd`` as every pytest session is run; raises ``OSError`` like
    ``subprocess.run``."""
    return subprocess.run(
        list(cmd),
        cwd=cwd,
        env=environment(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        # errors= alone makes the output text
        errors="replace",
    )
