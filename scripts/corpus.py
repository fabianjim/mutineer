"""Run Mutineer on pinned real repos and check every run with the oracles in tests/oracles.py.

uv run python scripts/corpus.py                      # every repo and change
uv run python scripts/corpus.py humanize spans/small # some repos, or one change
uv run python scripts/corpus.py --rebuild            # rebuild the repos and venvs first
uv run python scripts/corpus.py --dir DIR            # build in DIR

Each repo is rebuilt outside this checkout (default ``$XDG_CACHE_HOME/mutineer-corpus``,
else ``~/.cache/mutineer-corpus``) from ``tests/corpus/<repo>/``: ``base.diff`` is applied
to a shallow clone of the pinned upstream tag, or to an empty repo, and
committed as ``main``; each ``<change>.diff`` is the agent's change on top. Each repo gets a
venv (outside the repo, so Mutineer's diff doesn't see it) with the project, its test
dependencies and this checkout's Mutineer installed editable, so Mutineer's code is always
the checkout's. A build is reused while its inputs (the diffs, the repo's entry in
``REPOS``, Python and Mutineer's dependencies) are unchanged. Only a build uses the network
(the clone, once per repo, and the installs, unless uv's cache has every package); warm,
nothing does.

For each change, the repo is reset to ``main``, the change applied (committed on a branch,
or left uncommitted, as in the field trial it comes from), and
``mutineer run --no-reuse --format json`` run with the venv's own ``mutineer``. The call is
checked with ``ORACLES`` and ``CORPUS_ORACLES``, which hold on any repo, and its outcome
with the one pinned for the change. One line is printed per repo and change, then for each
failure the oracle (or ``expected outcome``), the command and the evidence.

The outcome pinned for each change is in ``tests/corpus/<repo>/expected.toml``, one table
per change: ``status`` (``pass``, ``warn`` or ``block``) and ``kinds``, the finding kinds
the report has, each once, in any order. Survivor counts and scores are not pinned: a
mutant that times out on a loaded machine counts in no score. A pinned value records
today's behaviour, not the correct one. When a change to Mutineer alters an outcome on
purpose, run that case and copy its ``got`` values into ``expected.toml`` in the same
change; when it alters one by accident, the run has caught a regression.

Exit 0 when every change keeps every oracle and its pinned outcome, 1 when one doesn't, 2
when a repo can't be built, a pinned outcome is missing or malformed, or the arguments are
wrong.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CHECKOUT = Path(__file__).resolve().parent.parent
DATA = CHECKOUT / "tests" / "corpus"
sys.path.insert(0, str(CHECKOUT / "tests"))

from oracles import CORPUS_ORACLES, ORACLES, Call, check, git_status  # noqa: E402

PYTHON = "3.14"
RUN_TIMEOUT_S = 900
EXPECTED = "expected.toml"
STATUSES = ("pass", "warn", "block")
ERROR_LINE = re.compile(r"^.*(?:ERROR|Error|crashed|not found).*$", re.MULTILINE)
GIT_ENV = dict(
    os.environ,
    GIT_CONFIG_GLOBAL=os.devnull,
    GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="corpus",
    GIT_AUTHOR_EMAIL="corpus@example.invalid",
    GIT_COMMITTER_NAME="corpus",
    GIT_COMMITTER_EMAIL="corpus@example.invalid",
)


@dataclass(frozen=True)
class Repo:
    name: str
    changes: tuple[str, ...]
    install: tuple[str, ...]
    """``uv pip install`` arguments, run in the repo."""
    commit_changes: bool
    """Commit each change on a branch named after it, or leave it uncommitted on ``main``."""
    url: str | None = None
    """The upstream repo; None builds ``main`` from ``base.diff`` alone."""
    tag: str | None = None
    commit: str | None = None
    """What ``tag`` must point to."""
    setup: tuple[tuple[str, ...], ...] = ()
    """Commands run in the repo after the install."""


REPOS: tuple[Repo, ...] = (
    Repo(
        name="humanize",
        url="https://github.com/python-humanize/humanize.git",
        tag="4.16.0",
        commit="3c577d7650508d52aa2982e930b0e744c343082f",
        install=("-e", ".[tests]"),
        setup=(("bash", "scripts/generate-translation-binaries.sh"),),
        changes=("small", "medium"),
        commit_changes=False,
    ),
    Repo(
        name="marshmallow",
        url="https://github.com/marshmallow-code/marshmallow.git",
        tag="4.2.0",
        commit="44be02f5d519cbbc177604758c0c3fca6206007f",
        install=("-e", ".[tests]"),
        changes=("small", "medium", "large"),
        commit_changes=True,
    ),
    Repo(
        name="spans",
        install=("-e", ".", "pytest"),
        changes=("small", "medium"),
        commit_changes=True,
    ),
)


class BuildError(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    """What a corpus change is pinned to: the verdict and the finding kinds, each once."""

    status: str | None
    kinds: tuple[str, ...]

    def __str__(self) -> str:
        return f"status {self.status or 'no verdict'}, kinds [{', '.join(self.kinds)}]"


def outcome_of(report: dict[str, Any] | None) -> Outcome:
    """The outcome of a ``--format json`` report; ``None`` is a call with no verdict."""
    if report is None:
        return Outcome(None, ())
    kinds = {str(f.get("kind")) for f in report.get("findings", [])}
    return Outcome(report.get("status"), tuple(sorted(kinds)))


def mismatch(expected: Outcome, got: Outcome) -> str | None:
    """The evidence for a failure when ``got`` isn't ``expected``; None when it is."""
    if got == expected:
        return None
    return f"expected: {expected}\n  got:      {got}"


def load_expected(repo: Repo, data: Path = DATA) -> dict[str, Outcome]:
    """The outcome pinned for each of ``repo``'s changes, from its ``expected.toml``.

    Raises ``ValueError`` when the file is missing or unreadable, a change has no outcome,
    the file names a change ``repo`` doesn't have, or a value has the wrong shape.
    """
    path = data / repo.name / EXPECTED
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from exc
    unknown = sorted(set(table) - set(repo.changes))
    if unknown:
        raise ValueError(f"{path}: no such change: {', '.join(unknown)}")
    pinned: dict[str, Outcome] = {}
    for change in repo.changes:
        entry = table.get(change)
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: no outcome pinned for {change!r}")
        status, kinds = entry.get("status"), entry.get("kinds")
        if set(entry) != {"status", "kinds"}:
            raise ValueError(f"{path}: [{change}] needs exactly the keys status and kinds")
        if status not in STATUSES:
            raise ValueError(f"{path}: [{change}] status must be one of {', '.join(STATUSES)}")
        if not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds):
            raise ValueError(f"{path}: [{change}] kinds must be a list of strings")
        if len(set(kinds)) != len(kinds):
            raise ValueError(f"{path}: [{change}] kinds lists a kind twice")
        pinned[change] = Outcome(status, tuple(sorted(kinds)))
    return pinned


@dataclass(frozen=True)
class Result:
    case: str
    seconds: float
    summary: str
    failures: list[str]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0] if __doc__ else None,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n", 1)[1] if __doc__ else None,
    )
    parser.add_argument(
        "cases", nargs="*", metavar="REPO[/CHANGE]", help="what to run (default: everything)"
    )
    parser.add_argument("--dir", type=Path, default=_default_dir(), help="where to build")
    parser.add_argument("--rebuild", action="store_true", help="rebuild repos and venvs")
    args = parser.parse_args(argv)

    workdir: Path = args.dir.expanduser().resolve()
    if workdir.is_relative_to(CHECKOUT):
        parser.error(f"--dir must be outside this checkout ({CHECKOUT})")
    try:
        selected = _select(args.cases)
        expected = {repo.name: load_expected(repo) for repo, _ in selected}
    except ValueError as exc:
        parser.error(str(exc))

    started = time.monotonic()
    results: list[Result] = []
    build_failed = False
    for repo, changes in selected:
        try:
            root, python = _build(repo, workdir, rebuild=args.rebuild)
        except BuildError as exc:
            build_failed = True
            print(f"{repo.name:<22} BUILD FAILED\n{_indent(str(exc))}", flush=True)
            continue
        for change in changes:
            result = _run_case(repo, change, root, python, workdir, expected[repo.name][change])
            results.append(result)
            mark = "ok  " if not result.failures else "FAIL"
            print(f"{result.case:<22} {mark} {result.summary}, {result.seconds:.1f} s", flush=True)
            for failure in result.failures:
                print(_indent(failure), flush=True)

    failed = sum(1 for r in results if r.failures)
    total = time.monotonic() - started
    print(f"\n{len(results) - failed} ok, {failed} failed, in {total:.0f} s ({workdir})")
    if build_failed:
        return 2
    return 1 if failed else 0


def _default_dir() -> Path:
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache) / "mutineer-corpus"


def _select(cases: list[str]) -> list[tuple[Repo, tuple[str, ...]]]:
    if not cases:
        return [(r, r.changes) for r in REPOS]
    by_name = {r.name: r for r in REPOS}
    wanted: dict[str, list[str]] = {}
    for case in cases:
        name, _, change = case.partition("/")
        repo = by_name.get(name)
        if repo is None:
            raise ValueError(f"unknown repo {name!r}; known: {', '.join(by_name)}")
        if change and change not in repo.changes:
            raise ValueError(f"unknown change {case!r}; known: {', '.join(repo.changes)}")
        picked = wanted.setdefault(name, [])
        picked += [c for c in ([change] if change else repo.changes) if c not in picked]
    return [
        (by_name[n], tuple(c for c in by_name[n].changes if c in cs)) for n, cs in wanted.items()
    ]


def _build(repo: Repo, workdir: Path, *, rebuild: bool) -> tuple[Path, str]:
    """The repo's root and its venv's python, built unless a build with the same inputs exists."""
    root = workdir / "repos" / repo.name
    venv = workdir / "venvs" / repo.name
    python = str(venv / "bin" / "python")
    stamp = workdir / "stamps" / repo.name
    key = _build_key(repo)
    if not rebuild and stamp.is_file() and stamp.read_text() == key and root.is_dir():
        return root, python

    print(f"{repo.name:<22} building in {root}", flush=True)
    stamp.unlink(missing_ok=True)
    for path in (root, venv):
        shutil.rmtree(path, ignore_errors=True)
    root.parent.mkdir(parents=True, exist_ok=True)
    if repo.url is not None:
        shutil.copytree(_upstream(repo, workdir), root, symlinks=True)
        _git(root, "checkout", "-q", "-B", "main")
        _git(root, "remote", "remove", "origin")
    else:
        root.mkdir()
        _git(root, "init", "-q", "-b", "main")
    _git(root, "apply", "--index", "--whitespace=nowarn", str(DATA / repo.name / "base.diff"))
    _git(root, "commit", "-q", "--no-verify", "-m", "adopt mutineer")

    env = dict(os.environ, SETUPTOOLS_SCM_PRETEND_VERSION=repo.tag or "0.0.0")
    env.pop("VIRTUAL_ENV", None)
    _cmd(["uv", "venv", "-q", "--python", PYTHON, str(venv)], root, env)
    _cmd(["uv", "pip", "install", "-q", "--python", python, *repo.install], root, env)
    _cmd(["uv", "pip", "install", "-q", "--python", python, "-e", str(CHECKOUT)], root, env)
    for command in repo.setup:
        _cmd(list(command), root, env)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(key)
    return root, python


def _build_key(repo: Repo) -> str:
    h = hashlib.sha256(repr((repo, PYTHON)).encode())
    for path in sorted((DATA / repo.name).glob("*.diff")):
        h.update(path.name.encode() + path.read_bytes())
    h.update((CHECKOUT / "pyproject.toml").read_bytes())
    return h.hexdigest()


def _upstream(repo: Repo, workdir: Path) -> Path:
    """A shallow clone of the upstream tag, cloned once."""
    assert repo.url is not None and repo.tag is not None
    target = workdir / "upstream" / repo.name
    if not target.is_dir():
        partial = target.with_name(target.name + ".partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.parent.mkdir(parents=True, exist_ok=True)
        _git(workdir, "clone", "-q", "--depth", "1", "--branch", repo.tag, repo.url, str(partial))
        partial.rename(target)
    head = _git(target, "rev-parse", "HEAD").strip()
    if head != repo.commit:
        raise BuildError(f"{repo.url} {repo.tag} is {head}, expected {repo.commit}")
    return target


def _git(cwd: Path, *args: str) -> str:
    return _cmd(["git", *args], cwd, GIT_ENV)


def _cmd(argv: list[str], cwd: Path, env: dict[str, str]) -> str:
    try:
        proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
    except OSError as exc:
        raise BuildError(f"{shlex.join(argv)}: {exc}") from exc
    if proc.returncode != 0:
        raise BuildError(
            f"{shlex.join(argv)} (in {cwd}) exited {proc.returncode}:\n"
            f"{(proc.stdout + proc.stderr).strip()}"
        )
    return proc.stdout


def _run_case(
    repo: Repo, change: str, root: Path, python: str, workdir: Path, expected: Outcome
) -> Result:
    case = f"{repo.name}/{change}"
    try:
        _reset(root)
        if repo.commit_changes:
            _git(root, "checkout", "-q", "-B", change, "main")
        diff = DATA / repo.name / f"{change}.diff"
        _git(root, "apply", "--index", "--whitespace=nowarn", str(diff))
        if repo.commit_changes:
            _git(root, "commit", "-q", "--no-verify", "-m", change)
    except BuildError as exc:
        return Result(case, 0.0, "could not apply the change", [f"setup: {exc}"])

    report = workdir / "reports" / f"{repo.name}-{change}.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.unlink(missing_ok=True)
    argv = ("run", "--no-reuse", "--format", "json", "--output", str(report))
    mutineer = str(Path(python).parent / "mutineer")
    env = dict(os.environ, PATH=f"{Path(python).parent}{os.pathsep}{os.environ['PATH']}")
    for var in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"):
        env.pop(var, None)
    command = f"cd {shlex.quote(str(root))} && {shlex.join([mutineer, *argv])}"

    before = git_status(root)
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [mutineer, *argv],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=RUN_TIMEOUT_S,
        )
        code, error = proc.returncode, proc.stderr
    except subprocess.TimeoutExpired:
        code, error = -1, f"timed out after {RUN_TIMEOUT_S} s"
    seconds = time.monotonic() - started
    output = report.read_text(encoding="utf-8") if report.is_file() else ""
    call = Call(root, argv, code, output, error, before, python=python)

    violations = check(call, ORACLES + CORPUS_ORACLES)
    status = (call.report or {}).get("status") if output.strip() else None
    summary = f"{status or 'no verdict'}, exit {code}"
    failures = [
        f"oracle {v.oracle}\n  command: {command}\n  evidence: {_clip(v.detail)}"
        for v in violations
    ]
    differs = mismatch(expected, outcome_of(call.report))
    if differs is not None:
        failures.append(f"expected outcome ({case})\n  command: {command}\n  {differs}")
    if failures and output:
        failures.append(f"report: {report}")
    return Result(case, seconds, summary, failures)


def _reset(root: Path) -> None:
    """``main`` with no change, no leftover ``mutants/`` and no stored verdict."""
    _git(root, "checkout", "-q", "-f", "main")
    _git(root, "reset", "-q", "--hard", "main")
    _git(root, "clean", "-q", "-ffd")
    shutil.rmtree(root / "mutants", ignore_errors=True)
    (root / ".mutineer" / "last-run.json").unlink(missing_ok=True)


def _clip(text: str, head: int = 600, tail: int = 800) -> str:
    """``text`` indented; when long, its middle is cut but its error lines are kept.

    A baseline's output can run to thousands of lines, most of them test ids.
    """
    if len(text) > head + tail:
        middle = text[head:-tail]
        errors = list(dict.fromkeys(m.group(0)[:300] for m in ERROR_LINE.finditer(middle)))
        kept = "".join(f"\n{e}" for e in errors[:5])
        text = f"{text[:head]}\n[... cut; its error lines:]{kept}\n[...]\n{text[-tail:]}"
    return _indent(text, 4).lstrip()


def _indent(text: str, by: int = 2) -> str:
    return "\n".join(" " * by + line for line in text.splitlines())


if __name__ == "__main__":
    sys.exit(main())
