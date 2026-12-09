"""What every pytest session Mutineer starts has in common (``pytest_sessions``).

The e2e tests in ``tests/e2e/verdict/test_pytest_sessions_e2e.py`` check that every session
gets it; these check what it is.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from mutineer import pytest_sessions

PROBE = """
import json, os, sys
os.write(1, b"bad \\xff byte\\n")
print(json.dumps({
    "PYTHONSAFEPATH": os.environ.get("PYTHONSAFEPATH"),
    "PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE"),
    "NO_COLOR": os.environ.get("NO_COLOR"),
    "stdin_is_devnull": os.path.samestat(os.fstat(0), os.stat(os.devnull)),
    "cwd": os.getcwd(),
}))
"""


def test_run_gives_the_shared_environment_stdin_and_decoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)

    # fd 0 a pipe, as a terminal: pytest's capture already put /dev/null there
    read, write = os.pipe()
    saved = os.dup(0)
    os.dup2(read, 0)
    try:
        proc = pytest_sessions.run([sys.executable, "-c", PROBE], tmp_path)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read, write):
            os.close(fd)

    assert proc.returncode == 0, proc.stderr
    first, last = proc.stdout.splitlines()
    assert first == "bad � byte"  # replaced, not a UnicodeDecodeError
    assert json.loads(last) == {
        "PYTHONSAFEPATH": None,
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_COLOR": "1",
        "stdin_is_devnull": True,
        "cwd": str(tmp_path.resolve()),
    }


def test_cache_args_keep_the_cache_plugin_with_the_cache_outside_the_project(
    tmp_path: Path,
) -> None:
    project, cache = tmp_path / "project", tmp_path / "cache"
    project.mkdir()
    (project / "pytest.ini").write_text("[pytest]\naddopts = --ff\n")
    (project / "test_a.py").write_text("def test_a():\n    pass\n")

    proc = pytest_sessions.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *pytest_sessions.ROOT_ARGS,
            *pytest_sessions.cache_args(cache),
        ],
        project,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (cache / "v").is_dir()
    assert sorted(p.name for p in project.iterdir()) == ["pytest.ini", "test_a.py"]
