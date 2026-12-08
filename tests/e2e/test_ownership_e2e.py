"""The launcher records seam ownership in the stats run and writes the owners file (slow).

A rule test owns a changed function for a seamed rule only when the rule's seam frame is on
the stack as the function is entered; a rule without a seam owns every function its tests
cover. The file must not depend on the isolation mode or on how the stats run is split.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mutineer.engine import _launch

pytestmark = pytest.mark.slow

FIELDS = """\
class Field:
    def __init__(self, x=1):
        self.x = x + 1

    def deserialize(self, v):
        return v + 1


class Enum(Field):
    def __init__(self, x=1):
        super().__init__(x + 1)

    def deserialize(self, v):
        return v * 2


def helper(v):
    return v + 1
"""

TESTS = """\
import pytest

from pkg import fields


@pytest.mark.rule("ENUM-001")
def test_enum():
    assert fields.Enum().deserialize(2) == 4


@pytest.mark.rule("ENUM-001")
def test_enum_then_helper():
    fields.Enum()
    assert fields.helper(1) == 2  # not beneath the seam


@pytest.mark.rule("PLAIN-1")
def test_plain():
    assert fields.Field().x == 2
    assert fields.helper(1) == 2


def test_impl():
    assert fields.Field().deserialize(1) == 2
"""

FUNCTIONS = ["x_helper", "xǁFieldǁ__init__", "xǁFieldǁdeserialize"]
FUNCTIONS += ["xǁEnumǁ__init__", "xǁEnumǁdeserialize"]

EXPECTED = {
    "owners": {
        "pkg.fields.x_helper": {"tests/test_fields.py::test_plain": ["PLAIN-1"]},
        # reached by the ENUM-001 tests only through Enum's constructor: no seamed owner
        "pkg.fields.xǁFieldǁ__init__": {"tests/test_fields.py::test_plain": ["PLAIN-1"]},
        "pkg.fields.xǁEnumǁ__init__": {
            "tests/test_fields.py::test_enum": ["ENUM-001"],
            "tests/test_fields.py::test_enum_then_helper": ["ENUM-001"],
        },
        "pkg.fields.xǁEnumǁdeserialize": {"tests/test_fields.py::test_enum": ["ENUM-001"]},
    },
    "unresolved": {},
}


def make_project(root: Path, isolation: str) -> None:
    root.mkdir()
    (root / "pyproject.toml").write_text(
        f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\nmarkers = ["rule: a rule test"]\n'
    )
    (root / "src/pkg").mkdir(parents=True)
    (root / "src/pkg/__init__.py").write_text("")
    (root / "src/pkg/fields.py").write_text(FIELDS)
    (root / "tests").mkdir()
    (root / "tests/test_fields.py").write_text(TESTS)


def run_launcher(
    root: Path, children: int, pytest_args: list[str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    seams = {"seams": {"ENUM-001": "pkg.fields.Enum"}}
    overrides = {"only_mutate": ["src/pkg/fields.py"], "pytest_add_cli_args": pytest_args or []}
    cmd = [
        sys.executable,
        "-m",
        "mutineer.engine._launch",
        json.dumps(overrides),
        "run",
        _launch.RULE_FIRST,
        _launch.OWNERS,
        json.dumps(seams),
        "--max-children",
        str(children),
        *[f"pkg.fields.{f}__mutmut_*" for f in FUNCTIONS],
    ]
    return subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)


def exit_codes(root: Path, function: str) -> set[Any]:
    meta = json.loads((root / "mutants/src/pkg/fields.py.meta").read_text())
    prefix = f"pkg.fields.{function}__mutmut_"
    return {code for name, code in meta["exit_code_by_key"].items() if name.startswith(prefix)}


def test_the_owners_file_is_the_same_in_every_isolation_mode(tmp_path: Path) -> None:
    files = {}
    # one chunk and several, under each isolation
    for isolation, children in [("fork", 1), ("fork", 4), ("forkserver", 1), ("forkserver", 4)]:
        root = tmp_path / f"{isolation}-{children}"
        make_project(root, isolation)
        proc = run_launcher(root, children)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        owners = json.loads((root / "mutants" / _launch.OWNERS_FILE).read_text())
        assert owners == EXPECTED, (isolation, children)
        files[(isolation, children)] = (root / "mutants" / _launch.OWNERS_FILE).read_bytes()

        # Enum.deserialize's mutants are killed by its owning test first: 40
        assert exit_codes(root, "xǁEnumǁdeserialize") == {_launch.EXIT_RULE_KILLED}
        # Field.deserialize has no owning test: test_impl kills it, exit 1, not 40
        assert exit_codes(root, "xǁFieldǁdeserialize") <= {0, 1}
    assert len(set(files.values())) == 1


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_rechecks_rule_pass_records_the_same_ownership(tmp_path: Path, isolation: str) -> None:
    root = tmp_path / "recheck"
    make_project(root, isolation)
    proc = run_launcher(root, 2, ["-p", "mutineer", "--mutineer-rule-only"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    owners = json.loads((root / "mutants" / _launch.OWNERS_FILE).read_text())
    assert owners == EXPECTED  # test_impl isn't collected, and owned nothing anyway
    assert exit_codes(root, "xǁEnumǁdeserialize") == {_launch.EXIT_RULE_KILLED}


def test_without_owners_no_file_is_written(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    make_project(root, "fork")
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [
        sys.executable,
        "-m",
        "mutineer.engine._launch",
        json.dumps({"only_mutate": ["src/pkg/fields.py"]}),
        "run",
        _launch.RULE_FIRST,
        *[f"pkg.fields.{f}__mutmut_*" for f in FUNCTIONS],
    ]
    proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (root / "mutants" / _launch.OWNERS_FILE).exists()


def test_owners_needs_rule_first(tmp_path: Path) -> None:
    root = tmp_path / "usage"
    make_project(root, "fork")
    cmd = [
        sys.executable,
        "-m",
        "mutineer.engine._launch",
        "{}",
        "run",
        _launch.OWNERS,
        '{"seams": {}}',
    ]
    proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    assert proc.returncode == _launch.EXIT_USAGE
    assert _launch.RULE_FIRST in proc.stderr
