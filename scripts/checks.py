"""Run a check once per tree: a later run of the same command on the same files reuses it.

uv run python scripts/checks.py uv run pytest -n auto -m "not slow"   # run it, or reuse
uv run python scripts/checks.py --list                               # this tree's results

The key is the content of the tree plus the merge-base with ``main``. The tree is every
tracked and untracked-not-ignored file, hashed by git: ``git add -A`` into a copy of the
index and ``git write-tree``. The real index is never touched. Ignored and excluded files
(``.git/info/exclude``) are not in it, so editing them never makes a check rerun. The
Python running this script and the environment variables that change how pytest runs are
in the key too.

A result records the command, its exit code, how long it took and the tail of its output,
and is saved under ``<git common dir>/check-results/``, outside the tree. Only a passing
result is reused: a failure always runs again, so a flaky one gets a second chance. A
result is saved only when the tree didn't change while the check ran, because it would
describe neither tree.

``uv run mutineer run`` keeps its own reuse as well. A full run and a ``--no-mutation``
run share one stored verdict, so each overwrites the other; saved here, each is kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BASE = "main"
TAIL_LINES = 40
ENVIRONMENT = (
    "PYTEST_ADDOPTS",
    "PYTEST_PLUGINS",
    "PYTEST_DISABLE_PLUGIN_AUTOLOAD",
    "PYTHONPATH",
    "PYTHONHASHSEED",
)


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


def git_path(cwd: Path, *args: str) -> Path:
    return (cwd / git(cwd, "rev-parse", *args)).resolve()


def tree_sha(root: Path) -> str:
    """One sha for every tracked and untracked-not-ignored file, as it is on disk."""
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        real = git_path(root, "--git-path", "index")
        if real.exists():
            shutil.copyfile(real, index)
        env = dict(os.environ, GIT_INDEX_FILE=str(index))
        git(root, "add", "-A", env=env)
        return git(root, "write-tree", env=env)


def merge_base(root: Path) -> str:
    try:
        return git(root, "merge-base", BASE, "HEAD")
    except subprocess.CalledProcessError:
        return "none"


def tree_key(root: Path) -> str:
    parts = {
        "tree": tree_sha(root),
        "merge-base": merge_base(root),
        "python": sys.version,
        "environment": {name: os.environ.get(name) for name in ENVIRONMENT},
    }
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def results_dir(root: Path, key: str) -> Path:
    return git_path(root, "--git-common-dir") / "check-results" / key


def result_path(root: Path, key: str, command: list[str]) -> Path:
    name = hashlib.sha256(json.dumps(command).encode()).hexdigest()[:16]
    return results_dir(root, key) / f"{name}.json"


def run_command(command: list[str], root: Path) -> tuple[int, float, list[str]]:
    """Run ``command``, echoing its output as it comes, and keep the tail."""
    tail: deque[str] = deque(maxlen=TAIL_LINES)
    start = time.monotonic()
    with subprocess.Popen(
        command,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            tail.append(line.rstrip("\n"))
    return proc.returncode, time.monotonic() - start, list(tail)


def describe(result: dict[str, Any]) -> str:
    command = shlex.join(result["command"])
    return (
        f"exit {result['exit_code']} in {result['duration_s']} s "
        f"at {result['finished_at']}: {command}"
    )


def show_saved(path: Path) -> int | None:
    """Print a saved passing result and return its exit code; None if there is none."""
    if not path.exists():
        return None
    result = json.loads(path.read_text(encoding="utf-8"))
    if result["exit_code"] != 0:
        return None
    print("\n".join(result["output_tail"]))
    print(f"[checks] reused, not rerun: {describe(result)}")
    return 0


def run_and_save(command: list[str], root: Path, key: str) -> int:
    code, duration, tail = run_command(command, root)
    result = {
        "command": command,
        "exit_code": code,
        "duration_s": round(duration, 1),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "output_tail": tail,
    }
    if tree_key(root) == key:
        path = result_path(root, key, command)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"[checks] saved: {describe(result)}")
    else:
        print(f"[checks] not saved, the files changed while it ran: {describe(result)}")
    return code


def list_saved(root: Path, key: str) -> int:
    folder = results_dir(root, key)
    results = [json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("*.json"))]
    if not results:
        print("[checks] no saved results for this tree")
    for result in sorted(results, key=lambda r: str(r["finished_at"])):
        print(describe(result))
    return 0


def main(argv: list[str], root: Path | None = None) -> int:
    root = git_path(root or Path.cwd(), "--show-toplevel")
    key = tree_key(root)
    if argv == ["--list"]:
        return list_saved(root, key)
    command = argv[1:] if argv[:1] == ["--"] else argv
    if not command:
        print(__doc__, file=sys.stderr)
        return 2
    saved = show_saved(result_path(root, key, command))
    if saved is not None:
        return saved
    return run_and_save(command, root, key)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
