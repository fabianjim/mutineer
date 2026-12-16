"""Oracles: properties every ``mutineer run`` and ``recheck`` must keep, on any repo

Each oracle takes a ``Call`` (what one Mutineer call produced: the repo root, the arguments,
the exit code, the report or the error text, and git status just before the call) and
returns its violations. Nothing here depends on pytest fixtures, so the same oracles can
check Mutineer on a real repo as well as in the e2e tests.

- ``writes_only_under_mutants_and_mutineer``: git status (``--porcelain --ignored
  --untracked-files=all``) changed only under ``mutants/`` and ``.mutineer/`` during the
  call.
- ``no_mutants_left``: ``mutants/`` is gone after ``run`` or ``recheck``, errors included.
- ``exit_code_matches_report``: with a report, pass and warn exit 0, warn with ``--strict``
  1, block 2; without one, 4 (could not run), or 3 for ``recheck``'s round cap.
- ``report_commands_parse``: every ``mutineer ...`` command in a JSON report's
  ``next_command``, ``instruction`` and findings' ``next_action`` parses with the real CLI
  (command names, flag names, arity). Placeholders such as ``<this finding's id>`` and
  quoted values are filled with a dummy word; nothing is run.
- ``baseline_failed_fails_plain_pytest``: a ``baseline_failed`` finding in a ``--format
  json`` report means plain pytest (as mutmut runs it, from the repo root) fails too. Not
  checked when the finding reports test pollution in the split stats run, which Mutineer
  doesn't support, or a test whose parametrize ids change between collections, which plain
  pytest lists and runs in one process; then plain pytest is expected to pass. One-way:
  plain pytest failing while Mutineer passes is not a violation.

Corpus-only oracles (``CORPUS_ORACLES``), for a repo configured to run, as in
``scripts/corpus.py``; some e2e tests on the toy fixture expect a call that can't run:

- ``gets_a_verdict``: the call wrote a report and exited 0, 1 or 2, not 4 (could not run).
- ``plain_pytest_passes``: plain pytest passes after the call.
- ``survivor_survives_in_source``: one reported survivor (a ``survivor_rule``, else a
  survived mutant of a ``survivor_unowned``), written into its source file, still passes
  the tests the finding names (its owning rule tests, or the covering tests); the file is
  restored after. Only single-line mutations with a known line are tried. A test whose
  parametrize ids change between imports is named by the id Mutineer's rule-map collection
  gave it, which plain pytest in a new process may not find: a named id that a collection
  with the mutation in place doesn't list is run by its function node id, every case.

``check`` returns every violation, ``assert_holds`` raises one ``AssertionError`` naming
each broken oracle.
"""

from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import typer
from typer.core import TyperGroup

from mutineer.cli import app
from mutineer.engine._launch import POLLUTED_KILLS, STALE_IDS, TEST_POLLUTION
from mutineer.ledger import strip_params

SHELL_OPERATORS = frozenset({"|", "||", "&", "&&", ";", "<", ">", "<<", ">>", "(", ")"})
JSON_FORMATS = ("json", "agent")
MUTINEER_DIRS = ("mutants", ".mutineer")


@dataclass(frozen=True)
class Call:
    """What one Mutineer call produced."""

    root: Path
    argv: tuple[str, ...]
    """Mutineer's arguments, without the program name: ``("run", "--format", "json")``."""
    exit_code: int
    output: str
    """The report as written (stdout or the ``--output`` file); empty when there is none."""
    error: str
    """What the call wrote to stderr."""
    before: tuple[str, ...]
    """``git_status(root)`` just before the call."""
    python: str = field(default=sys.executable)
    """The interpreter of the project's environment, for plain pytest."""

    @property
    def command(self) -> str:
        return next((a for a in self.argv if not a.startswith("-")), "")

    @property
    def format(self) -> str:
        args = list(self.argv)
        for i, a in enumerate(args):
            if a == "--format" and i + 1 < len(args):
                return args[i + 1]
            if a.startswith("--format="):
                return a.split("=", 1)[1]
        return "terminal"

    @property
    def report(self) -> dict[str, Any] | None:
        """The parsed report for ``--format json`` or ``agent``; None otherwise."""
        if self.format not in JSON_FORMATS or not self.output.strip():
            return None
        report = json.loads(self.output)
        return report if isinstance(report, dict) else None

    @cached_property
    def pytest_after(self) -> subprocess.CompletedProcess[str]:
        """``plain_pytest`` in ``root`` after the call, run once however many oracles ask."""
        return plain_pytest(self.root, self.python)


@dataclass(frozen=True)
class Violation:
    oracle: str
    detail: str

    def __str__(self) -> str:
        return f"oracle {self.oracle} broken: {self.detail}"


@dataclass(frozen=True)
class Oracle:
    name: str
    check: Callable[[Call], list[str]]


def git_status(root: Path) -> tuple[str, ...]:
    """``git status --porcelain --ignored --untracked-files=all`` in ``root``, one entry a line."""
    out = subprocess.run(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return tuple(out.splitlines())


def outside_mutineer(status: list[str] | tuple[str, ...]) -> list[str]:
    """The git status lines whose paths are outside ``mutants/`` and ``.mutineer/``."""
    return [line for line in status if not all(map(_under_mutineer, _paths(line)))]


def _paths(line: str) -> list[str]:
    # a rename reads `R  old -> new`; paths with special characters are quoted
    return [p.strip('"') for p in line[3:].split(" -> ")]


def _under_mutineer(path: str) -> bool:
    return any(path == d or path.startswith(f"{d}/") for d in MUTINEER_DIRS)


def parse_command(command: str) -> None:
    """Parse ``command`` with the real CLI down to its leaf command, without running it.

    Raises a ``typer.TyperException`` (click's usage errors) when the CLI would refuse it.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    tokens = list(lexer)
    cut = next((i for i, t in enumerate(tokens) if t in SHELL_OPERATORS), len(tokens))
    args = tokens[1:cut]
    cmd = typer.main.get_command(app)
    ctx = cmd.make_context("mutineer", args)
    while isinstance(cmd, TyperGroup):
        # what the group's invoke hands to the subcommand
        rest = [*ctx._protected_args, *ctx.args]
        if not rest:
            ctx.fail("Missing command.")
        name, sub, rest = cmd.resolve_command(ctx, rest)
        assert sub is not None and name is not None
        cmd = sub
        ctx = cmd.make_context(name, rest, parent=ctx)


_PLACEHOLDER = re.compile(r"<[^<>]*>")
_QUOTED = re.compile(r'"[^"]*"')
# a command in prose ends at a clause: `;`, a sentence end, a backtick or a joining word
_IN_PROSE = re.compile(
    r"(?<![\w./-])mutineer [a-z].*?(?=;|`|\.\s|\.$| (?:or|and|so|if|then) |$)", re.MULTILINE
)


def commands_in(text: str) -> list[str]:
    """The ``mutineer ...`` commands in ``text``, placeholders and quoted values filled."""
    filled = _QUOTED.sub("WHY", _PLACEHOLDER.sub("PLACEHOLDER", text))
    return [m.group(0).strip() for m in _IN_PROSE.finditer(filled)]


def plain_pytest(root: Path, python: str = sys.executable) -> subprocess.CompletedProcess[str]:
    """pytest in ``root`` as mutmut runs it: the project's config plus mutmut's pytest args."""
    selection, extra = _mutmut_pytest_args(root)
    # the cache plugin stays on, for a project's --lf or --ff, with its cache outside the repo
    with tempfile.TemporaryDirectory(prefix="oracle-pytest-cache-") as cache:
        return subprocess.run(
            [
                python,
                "-m",
                "pytest",
                *selection,
                *extra,
                "--ignore=mutants",
                "-o",
                f"cache_dir={cache}",
            ],
            cwd=root,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
        )


def _mutmut_pytest_args(root: Path) -> tuple[list[str], list[str]]:
    """``pytest_add_cli_args_test_selection`` (with ``tests_dir``) and ``pytest_add_cli_args``.

    Read as mutmut 3.8 reads them: ``[tool.mutmut]`` in pyproject.toml when the table
    exists, else ``[mutmut]`` in setup.cfg, one item per line.
    """
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        table = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {}).get("mutmut")
        if isinstance(table, dict):
            return (
                [*table.get("pytest_add_cli_args_test_selection", []), *table.get("tests_dir", [])],
                list(table.get("pytest_add_cli_args", [])),
            )
    parser = configparser.ConfigParser()
    parser.read(root / "setup.cfg", encoding="utf-8")

    def items(key: str) -> list[str]:
        if not parser.has_option("mutmut", key):
            return []
        return [x for x in parser.get("mutmut", key).split("\n") if x]

    return (
        [*items("pytest_add_cli_args_test_selection"), *items("tests_dir")],
        items("pytest_add_cli_args"),
    )


def _writes_only_under_mutants_and_mutineer(call: Call) -> list[str]:
    after = git_status(call.root)
    changed = sorted(set(after) ^ set(call.before))
    outside = outside_mutineer(changed)
    if not outside:
        return []
    return [f"git status changed outside mutants/ and .mutineer/: {outside}"]


def _no_mutants_left(call: Call) -> list[str]:
    if call.command in ("run", "recheck") and (call.root / "mutants").exists():
        return [f"mutants/ is left in {call.root} (exit {call.exit_code})"]
    return []


def _exit_code_matches_report(call: Call) -> list[str]:
    code = call.exit_code
    strict = call.command == "run" and "--strict" in call.argv
    report = call.report
    if report is not None:
        status = report.get("status")
        expected = {"pass": 0, "warn": 1 if strict else 0, "block": 2}.get(str(status))
        if expected is None:
            return [f"the report has an unknown status {status!r}"]
        if code != expected:
            return [f"exit {code} with a {status} report; expected {expected}"]
        return []
    if call.output:
        # a report in a text format, whose status isn't read here
        allowed = {0, 1, 2} if strict else {0, 2}
        what = f"a {call.format} report"
    else:
        allowed = {3, 4} if call.command == "recheck" else {4}
        what = "no report"
    if code not in allowed:
        return [f"exit {code} with {what}; expected one of {sorted(allowed)}: {call.error!r}"]
    return []


def _report_commands_parse(call: Call) -> list[str]:
    report = call.report
    if report is None:
        return []
    texts = [report.get("next_command"), report.get("instruction")]
    texts += [f.get("next_action") for f in report.get("findings", [])]
    problems = []
    for text in texts:
        if not isinstance(text, str):
            continue
        for command in commands_in(text):
            try:
                parse_command(command)
            except typer.TyperException as exc:
                problems.append(f"`{command}` doesn't parse ({exc}), in: {text!r}")
    return problems


def _baseline_failed_fails_plain_pytest(call: Call) -> list[str]:
    report = call.report
    if report is None:
        return []
    failed = [f for f in report.get("findings", []) if f.get("kind") == "baseline_failed"]
    if not failed:
        return []
    outputs = [str(f.get("evidence", {}).get("output", "")) for f in failed]
    if any(TEST_POLLUTION in o or POLLUTED_KILLS in o or STALE_IDS in o for o in outputs):
        return []
    proc = call.pytest_after
    if proc.returncode == 0:
        return [
            "the report has baseline_failed, but plain pytest passes: "
            f"{shlex.join(proc.args)}; baseline output:\n" + "\n".join(outputs)
        ]
    return []


ORACLES: tuple[Oracle, ...] = (
    Oracle("writes_only_under_mutants_and_mutineer", _writes_only_under_mutants_and_mutineer),
    Oracle("no_mutants_left", _no_mutants_left),
    Oracle("exit_code_matches_report", _exit_code_matches_report),
    Oracle("report_commands_parse", _report_commands_parse),
    Oracle("baseline_failed_fails_plain_pytest", _baseline_failed_fails_plain_pytest),
)


def _gets_a_verdict(call: Call) -> list[str]:
    if call.output.strip() and call.exit_code in (0, 1, 2):
        return []
    return [f"exit {call.exit_code} and no verdict: {_tail(call.error)}"]


def _plain_pytest_passes(call: Call) -> list[str]:
    proc = call.pytest_after
    if proc.returncode == 0:
        return []
    return [f"plain pytest fails (exit {proc.returncode}): {proc.args}; {_tail(proc.stdout)}"]


@dataclass(frozen=True)
class _Survivor:
    file: str
    line: int
    original: str
    mutated: str
    tests: tuple[str, ...]


def _survivor_survives_in_source(call: Call) -> list[str]:
    report = call.report
    survivor = _one_survivor(report) if report is not None else None
    if survivor is None:
        return []
    path = call.root / survivor.file
    data = path.read_bytes()
    stat = path.stat()
    lines = data.decode("utf-8").splitlines(keepends=True)
    head = lines[survivor.line - 1] if survivor.line <= len(lines) else ""
    if head.strip() != survivor.original:
        return [f"line {survivor.line} of {survivor.file} isn't {survivor.original!r}: {head!r}"]
    indent = head[: len(head) - len(head.lstrip())]
    ending = head[len(head.rstrip("\r\n")) :]
    lines[survivor.line - 1] = f"{indent}{survivor.mutated}{ending}"
    _, extra = _mutmut_pytest_args(call.root)
    options = [*extra, "--ignore=mutants", "-p", "no:cacheprovider"]
    try:
        path.write_bytes("".join(lines).encode("utf-8"))
        tests = _selectable(call, survivor.tests, options)
        proc = _pytest(call, [*tests, *options])
    finally:
        path.write_bytes(data)
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    if proc.returncode == 0:
        return []
    return [
        f"{survivor.original!r} -> {survivor.mutated!r} at {survivor.file}:{survivor.line} "
        f"was reported as surviving, but its tests fail with it in the source "
        f"(pytest exit {proc.returncode}, {len(survivor.tests)} tests): {_tail(proc.stdout)}"
    ]


def _pytest(call: Call, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [call.python, "-m", "pytest", *args],
        cwd=call.root,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )


def _selectable(call: Call, tests: tuple[str, ...], options: list[str]) -> list[str]:
    """``tests``, each parametrized id that a collection of their files doesn't list
    replaced by its function node id; unchanged when the collection fails."""
    files = list(dict.fromkeys(t.partition("::")[0] for t in tests))
    proc = _pytest(call, ["--collect-only", "--verbosity=-1", *files, *options])
    if proc.returncode != 0:
        return list(tests)
    listed = set(proc.stdout.splitlines())
    chosen = [t if t in listed else strip_params(t) for t in tests]
    return list(dict.fromkeys(chosen))


def _one_survivor(report: dict[str, Any]) -> _Survivor | None:
    """The first survivor that can be written into its source: one line, known place."""
    findings = report.get("findings", [])
    candidates: list[tuple[dict[str, Any], dict[str, Any], list[str]]] = []
    for f in findings:
        ev = f.get("evidence", {})
        if f.get("kind") == "survivor_rule":
            candidates.append((f, ev, ev.get("rule_tests", [])))
    for f in findings:
        ev = f.get("evidence", {})
        if f.get("kind") == "survivor_unowned":
            survived = [m for m in ev.get("mutants", []) if m.get("all") == "survived"]
            candidates += [(f, m, ev.get("tests", [])) for m in survived]
    for f, m, tests in candidates:
        file = (f.get("location") or {}).get("file")
        line, original, mutated = m.get("line"), m.get("original"), m.get("mutated")
        if not (file and isinstance(line, int) and tests):
            continue
        if not (isinstance(original, str) and isinstance(mutated, str)):
            continue
        if "\n" in original or "\n" in mutated:
            continue
        return _Survivor(file, line, original, mutated, tuple(tests))
    return None


def _tail(text: str, lines: int = 15) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


CORPUS_ORACLES: tuple[Oracle, ...] = (
    Oracle("gets_a_verdict", _gets_a_verdict),
    Oracle("plain_pytest_passes", _plain_pytest_passes),
    Oracle("survivor_survives_in_source", _survivor_survives_in_source),
)


def check(call: Call, oracles: tuple[Oracle, ...] = ORACLES) -> list[Violation]:
    """Every violation of each of ``oracles`` (by default ``ORACLES``) by ``call``."""
    return [Violation(o.name, detail) for o in oracles for detail in o.check(call)]


def assert_holds(call: Call, oracles: tuple[Oracle, ...] = ORACLES) -> None:
    """Raise an ``AssertionError`` naming each of ``oracles`` (by default ``ORACLES``) that
    ``call`` breaks."""
    violations = check(call, oracles)
    if violations:
        lines = "\n".join(f"- {v}" for v in violations)
        raise AssertionError(f"`mutineer {' '.join(call.argv)}` in {call.root}:\n{lines}")
