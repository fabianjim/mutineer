"""The user's own plain ``pytest`` still works after ``mutineer run`` (slow: runs mutmut)

mutmut copies ``tests/`` into ``mutants/tests/``. A ``pytest`` with no paths, in a project
without ``testpaths``, would collect both copies and fail on the duplicate module names,
so ``run`` must leave no ``mutants/`` behind. The shop fixture sets no ``testpaths``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import Any

import pytest

pytestmark = pytest.mark.slow


def test_plain_pytest_passes_after_a_run(shop_copy: Any, mutineer: Any) -> None:
    root = shop_copy.path
    shop_copy.git("checkout", "-q", "agent-gap")
    code, report = mutineer(root, "run")
    assert (report["status"], code) == ("warn", 0)
    assert report["rule_score"] is not None  # mutmut ran
    # no mutants/ is left: the fixture's no_mutants_left oracle checks that
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"],
        cwd=root,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
