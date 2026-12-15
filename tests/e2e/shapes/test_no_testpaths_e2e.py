"""The user's plain ``pytest`` still works after a run in a project without ``testpaths``
(slow: runs mutmut)

mutmut copies ``tests/`` into ``mutants/tests/``. A ``pytest`` with no paths, in a project
that sets no ``testpaths``, would collect both copies and fail on the duplicate module
names, so a run must leave no ``mutants/`` behind.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.slow

FG_TESTS = """\
from pkg.m import f, g


def test_f():
    assert f(1) == 2


def test_g():
    assert g(2) == 4
"""


def test_plain_pytest_without_testpaths_passes_after_a_run(
    pkg_repo: Callable[..., Path], shape: Any
) -> None:
    root = pkg_repo(FG_TESTS)
    assert "testpaths" not in (root / "pyproject.toml").read_text()
    ran = shape(root, status="pass")
    assert ran.code == 0
    assert ran.report["diff_score"] == {"killed": 4, "total": 4}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"],
        cwd=root,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
