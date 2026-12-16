"""The rules file (``.mutineer/rules.toml``) and the runtime rule map.

- ``load_rules``: parse and validate a rules file.
- ``compare``: rules-file changes from base to head; deleting an id is an error.
- ``collect_rule_map``: which tests carry which rule ids, as pytest (and so mutmut)
  sees them, with the case map that lets every later session find those ids; ``collect``
  also returns every collected node id.
- ``rule_findings``: markers that don't match the rules file, and unguarded rules.
"""

from __future__ import annotations

import configparser
import json
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from mutineer import pytest_sessions
from mutineer.errors import CollectionError, ConfigError, RulesError
from mutineer.models import Audience, Finding, Location, Rule, RuleMap, RulesFile, Severity


def load_rules(text: str) -> RulesFile:
    """Parse and validate the text of a rules file. Raises ``RulesError``."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise RulesError(f"rules file is not valid TOML ({exc}); fix the syntax") from exc
    if "rules" in data:
        raise RulesError("rules file: unknown key 'rules'; write each rule as a [[rule]] table")
    try:
        rules_file = RulesFile.model_validate(data)
    except ValidationError as exc:
        raise RulesError(f"rules file: {_describe(exc, data)}") from exc
    dupes = sorted(i for i, n in Counter(r.id for r in rules_file.rules).items() if n > 1)
    if dupes:
        raise RulesError(f"rules file: duplicate rule id {', '.join(dupes)}; ids must be unique")
    return rules_file


def _describe(exc: ValidationError, data: object, table: str = "rule") -> str:
    """One line naming the first problem and how to fix it.

    ``table`` is the name of the array of tables (``rule`` in rules.toml).
    """
    err = exc.errors()[0]
    loc = list(err["loc"])
    where = "top level"
    if len(loc) >= 2 and loc[0] == table and isinstance(loc[1], int):
        where = f"[[{table}]] #{loc[1] + 1}{_rule_label(data, loc[1], table)}"
        loc = loc[2:]
    field = ".".join(str(p) for p in loc)
    kind = err["type"]
    if kind == "missing":
        return f"{where}: missing required key '{field}'"
    if kind == "extra_forbidden":
        return f"{where}: unknown key '{field}'"
    if field == "id" and kind == "string_pattern_mismatch":
        return (
            f"{where}: id {err['input']!r} must look like SHIP-003 "
            "(uppercase prefix, dash, 3+ digits)"
        )
    if field == "version":
        return f"{where}: version must be 1, got {err['input']!r}"
    return f"{where}: '{field}': {err['msg']}"


def _rule_label(data: object, index: int, table: str = "rule") -> str:
    try:
        rule_id = data[table][index]["id"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        return ""
    return f" ({rule_id})" if isinstance(rule_id, str) else ""


def compare(
    base: RulesFile | None, head: RulesFile, *, rules_file: str | None = None
) -> list[Finding]:
    """Changes to the rules file from ``base`` to ``head``.

    Raises ``RulesError`` when an id present at base is missing at head: rules are
    retired, never deleted (RULES-001). Returns one ``rules_file_changed`` (INFO) per
    added or changed entry, sorted by id. ``base`` is None when the file is new.
    ``rules_file`` (relative path) is used as the findings' location.
    """
    before = {r.id: r for r in (base.rules if base else [])}
    after = {r.id: r for r in head.rules}
    deleted = sorted(before.keys() - after.keys())
    if deleted:
        ids = ", ".join(deleted)
        raise RulesError(
            f"rule {ids} was deleted from the rules file; retire {ids} instead of deleting it "
            '(keep the [[rule]] entry and set status = "retired")'
        )
    findings = []
    for rule_id in sorted(after):
        old, new = before.get(rule_id), after[rule_id]
        if old == new:
            continue
        change = _change_kind(old, new)
        evidence: dict[str, Any] = {"change": change, "after": new.model_dump()}
        if old is not None:
            evidence["before"] = old.model_dump()
        findings.append(
            Finding(
                check="rules",
                kind="rules_file_changed",
                severity=Severity.INFO,
                audience=Audience.HUMAN,
                rules=[rule_id],
                location=Location(file=rules_file) if rules_file else None,
                message=f"Rule {rule_id} was {change} in the rules file.",
                evidence=evidence,
                next_action=f"Check that the change to {rule_id} was meant to be made.",
            )
        )
    return findings


def _change_kind(old: Rule | None, new: Rule) -> str:
    if old is None:
        return "added"
    if old.status != new.status:
        return "retired" if new.status == "retired" else "reactivated"
    return "modified"


def rule_findings(rules: RulesFile, rule_map: RuleMap) -> list[Finding]:
    """Mismatches between test markers and the rules file.

    - ``unknown_rule_id`` (WARN): a marker id that isn't in the rules file;
    - ``retired_rule_marked`` (WARN): a marker id of a retired rule;
    - ``rule_unguarded`` (INFO): an active rule that no test is marked with.

    One finding per rule id, in that order, each sorted by id. The marked tests are in
    ``evidence["tests"]``, and the first one's file is the location.
    """
    tests_by_rule: dict[str, list[str]] = {}
    for node_id, ids in rule_map.items():
        for rule_id in ids:
            tests_by_rule.setdefault(rule_id, []).append(node_id)
    known = {r.id: r for r in rules.rules}
    unknown, retired = [], []
    for rule_id in sorted(tests_by_rule):
        tests = sorted(tests_by_rule[rule_id])
        rule = known.get(rule_id)
        if rule is None:
            unknown.append(
                _marker_finding(
                    "unknown_rule_id",
                    rule_id,
                    tests,
                    f"Tests are marked with rule {rule_id}, which is not in the rules file.",
                    f"Add {rule_id} to the rules file, or fix the marker.",
                )
            )
        elif rule.status == "retired":
            retired.append(
                _marker_finding(
                    "retired_rule_marked",
                    rule_id,
                    tests,
                    f"Tests are marked with rule {rule_id}, which is retired.",
                    f"Remove the {rule_id} marker, or make the rule active again.",
                )
            )
    unguarded = [
        Finding(
            check="rules",
            kind="rule_unguarded",
            severity=Severity.INFO,
            audience=Audience.HUMAN,
            rules=[rule.id],
            message=f"No test is marked with rule {rule.id}.",
            evidence={"tests": []},
            next_action=f'Mark a test that proves {rule.id} with @pytest.mark.rule("{rule.id}").',
        )
        for rule in sorted(rules.rules, key=lambda r: r.id)
        if rule.status == "active" and rule.id not in tests_by_rule
    ]
    return unknown + retired + unguarded


def _marker_finding(
    kind: str, rule_id: str, tests: list[str], message: str, next_action: str
) -> Finding:
    return Finding(
        check="rules",
        kind=kind,
        severity=Severity.WARN,
        audience=Audience.HUMAN,
        rules=[rule_id],
        location=Location(file=tests[0].split("::", 1)[0]),
        message=message,
        evidence={"tests": tests},
        next_action=next_action,
    )


_OUTPUT_TAIL = 60


CaseMap = dict[str, dict[str, Any]]
"""Parametrized test (node id without its parametrize id) -> ``{"items": n, "cases": {node
id: {argname: index}}}``, as the pytest plugin's ``--mutineer-cases`` writes it."""


class CollectedRuleMap(dict[str, list[str]]):
    """A rule map with the case map of the collection that found it.

    A test whose parametrize ids change between imports (the time, randomness, a counter)
    has these ids only in this collection. The engine hands ``cases`` to the launcher, which
    finds such a test by its parametrize indices in every session mutmut starts, so mutmut,
    ownership and triage all name it as this rule map does. Equal to the plain rule map.
    """

    def __init__(self, rule_map: RuleMap, cases: CaseMap) -> None:
        super().__init__(rule_map)
        self.cases = cases


@dataclass(frozen=True)
class Collected:
    """What one ``pytest --collect-only`` run in the project finds."""

    rule_map: RuleMap
    node_ids: list[str]
    """Every collected node id, sorted, taken before any deselection."""
    cases: CaseMap = field(default_factory=dict)
    """The parametrized tests' cases, taken before any deselection."""


def collect_rule_map(root: Path) -> RuleMap:
    """The rule map, as ``collect`` finds it: a ``CollectedRuleMap``, with its case map."""
    collected = collect(root)
    return CollectedRuleMap(collected.rule_map, collected.cases)


def collect(root: Path) -> Collected:
    """Collect the rule map and every node id by running ``pytest --collect-only`` in ``root``.

    Uses the same pytest arguments as mutmut's own collection (``--rootdir=.``, the
    project's ``[tool.mutmut]`` ``pytest_add_cli_args_test_selection`` and
    ``pytest_add_cli_args``), so node ids match mutmut's ``tests_by_mangled_function_name``.
    Starts pytest as every session is started (``pytest_sessions``); ``--collect-only``,
    ``-p mutineer`` and its output files are what only collection adds. The case map comes
    from the same session as the rule map, so the ids it names are the rule map's.
    Raises ``CollectionError`` (a ``RulesError``) when the project's tests can't be
    collected, and ``RulesError`` for other failures. Test selection comes from mutmut's
    settings, not Mutineer's ``test_paths``.
    """
    selection, extra = _mutmut_pytest_args(root)
    with tempfile.TemporaryDirectory(prefix="mutineer-rulemap-") as tmp:
        out_path = Path(tmp) / "rulemap.json"
        ids_path = Path(tmp) / "collected.json"
        cases_path = Path(tmp) / "cases.json"
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            *pytest_sessions.ROOT_ARGS,
            *pytest_sessions.cache_args(Path(tmp) / "cache"),
            "-p",
            "mutineer",
            f"--mutineer-rulemap={out_path}",
            f"--mutineer-collected={ids_path}",
            f"--mutineer-cases={cases_path}",
            *selection,
            *extra,
        ]
        proc = pytest_sessions.run(cmd, root)
        if proc.returncode not in (0, 5):
            if _suite_is_broken(proc):
                raise CollectionError(_collection_failure(proc), output=_output_tail(proc))
            raise RulesError(_collection_failure(proc))
        if not (out_path.is_file() and ids_path.is_file() and cases_path.is_file()):
            raise RulesError(
                "pytest ran but Mutineer's pytest plugin did not write the rule map; "
                "install mutineer in the project's environment and don't block "
                "the plugin with -p no:mutineer"
            )
        return Collected(
            rule_map=_parse_rule_map(out_path.read_bytes()),
            node_ids=_parse_node_ids(ids_path.read_bytes()),
            cases=_parse_cases(cases_path.read_bytes()),
        )


def mutmut_source_paths(root: Path) -> list[str]:
    """``source_paths`` from the project's mutmut config, read as mutmut reads it."""
    table = _pyproject_mutmut(root)
    if table is None:
        table = _setup_cfg_mutmut(root)
    return _str_list(table, "source_paths")


def _mutmut_pytest_args(root: Path) -> tuple[list[str], list[str]]:
    """``[tool.mutmut]`` test-selection and extra pytest args, read as mutmut reads them.

    Like mutmut, a ``[tool.mutmut]`` table in ``pyproject.toml`` wins; without one, the
    ``[mutmut]`` section of ``setup.cfg`` is read.
    """
    table = _pyproject_mutmut(root)
    if table is None:
        table = _setup_cfg_mutmut(root)
    selection = _str_list(table, "pytest_add_cli_args_test_selection") + _str_list(
        table, "tests_dir"
    )
    return selection, _str_list(table, "pytest_add_cli_args")


def _pyproject_mutmut(root: Path) -> dict[str, Any] | None:
    path = root / "pyproject.toml"
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"pyproject.toml is not valid TOML ({exc}); fix the file") from exc
    tool = data.get("tool", {})
    if not isinstance(tool, dict) or "mutmut" not in tool:
        return None
    table = tool["mutmut"]
    if not isinstance(table, dict):
        raise ConfigError("[tool.mutmut] in pyproject.toml must be a table")
    return table


def _setup_cfg_mutmut(root: Path) -> dict[str, Any]:
    """``setup.cfg [mutmut]`` as lists: one item per line, as mutmut splits them."""
    parser = configparser.ConfigParser()
    try:
        parser.read(root / "setup.cfg", encoding="utf-8")
    except configparser.Error as exc:
        raise ConfigError(f"setup.cfg is not valid ({exc}); fix the file") from exc
    if not parser.has_section("mutmut"):
        return {}
    return {
        key: [line for line in value.split("\n") if line] for key, value in parser.items("mutmut")
    }


def _str_list(table: dict[str, Any], key: str) -> list[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"[tool.mutmut] {key} in pyproject.toml must be a list of strings")
    return value


def _suite_is_broken(proc: subprocess.CompletedProcess[str]) -> bool:
    """Whether pytest failed because of the project's tests, not Mutineer's setup.

    Exit 1 or 2 is a collection error in a test module (syntax, import, unknown marker
    under ``--strict-markers``). pytest also exits 4 for a ``conftest.py`` that fails to
    import, the same code as a bad option or a missing plugin, so that case is told apart
    by pytest's message. A plugin that can't be imported (``-p``, ``addopts`` or a
    conftest's ``pytest_plugins``) is a setup problem, but pytest before 9.2 exits 1 for
    it, with a traceback instead of an error line, so it too is told apart by its message.
    """
    output = proc.stdout + proc.stderr
    if proc.returncode == 1 and "Error importing plugin" in output:
        return False
    if proc.returncode in (1, 2):
        return True
    return proc.returncode == 4 and "ImportError while loading conftest" in output


def _output_tail(proc: subprocess.CompletedProcess[str]) -> str:
    lines = [ln.rstrip() for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
    return "\n".join(lines[-_OUTPUT_TAIL:])


def _collection_failure(proc: subprocess.CompletedProcess[str]) -> str:
    lines = [ln.strip() for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
    tail = lines[-_OUTPUT_TAIL:]
    errors = [ln for ln in tail if ln.startswith(("ERROR", "E ", "error:"))]
    detail = errors[-1] if errors else (tail[-1] if tail else "no output")
    return (
        f"pytest could not collect the tests (exit {proc.returncode}): {detail}; "
        "fix collection so `pytest --collect-only` passes, then rerun"
    )


def _parse_rule_map(raw: bytes) -> RuleMap:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RulesError(f"the rule map from pytest is not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not all(
        isinstance(ids, list) and all(isinstance(i, str) for i in ids) for ids in data.values()
    ):
        raise RulesError("the rule map from pytest has an unexpected shape")
    return {str(node): sorted(set(ids)) for node, ids in data.items()}


def _parse_node_ids(raw: bytes) -> list[str]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RulesError(f"the collected test list from pytest is not valid JSON ({exc})") from exc
    if not isinstance(data, list) or not all(isinstance(i, str) for i in data):
        raise RulesError("the collected test list from pytest has an unexpected shape")
    return sorted(set(data))


def _parse_cases(raw: bytes) -> CaseMap:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RulesError(f"the case map from pytest is not valid JSON ({exc})") from exc
    if not isinstance(data, dict) or not all(_is_cases(of) for of in data.values()):
        raise RulesError("the case map from pytest has an unexpected shape")
    return data


def _is_cases(of: object) -> bool:
    if not isinstance(of, dict) or not isinstance(of.get("items"), int):
        return False
    cases = of.get("cases")
    return isinstance(cases, dict) and all(
        isinstance(indices, dict)
        and all(isinstance(k, str) and isinstance(v, int) for k, v in indices.items())
        for indices in cases.values()
    )
