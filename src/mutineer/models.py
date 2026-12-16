"""Shared data models: rules, the diff, engine results, findings and the verdict.

``Verdict`` is published as ``docs/schema/verdict.schema.json`` and ``AgentReport`` (the
``--format agent`` payload) as ``docs/schema/agent.schema.json``. Change these models
additively only (a new optional field, enum member or model); never rename, remove or
retype anything.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1"
AGENT_SCHEMA_VERSION = "1"


class _Model(BaseModel):
    """Base for every contract: immutable once built."""

    model_config = ConfigDict(frozen=True)


class Severity(StrEnum):
    BLOCK = "block"
    WARN = "warn"
    INFO = "info"


class Audience(StrEnum):
    AGENT = "agent"
    HUMAN = "human"


class Location(_Model):
    file: str
    """Repo-relative path, forward slashes."""
    line: int | None = None
    """1-based, head version (tamper findings for deleted tests use the base version)."""
    end_line: int | None = None


RULE_ID_PATTERN = r"^[A-Z][A-Z0-9]*-[0-9]{3,}$"


class Rule(_Model, extra="forbid"):
    id: str = Field(pattern=RULE_ID_PATTERN)
    statement: str
    seam: str | None = None
    """Dotted path to the public entry point the rule is tested through."""
    status: Literal["active", "retired"] = "active"


class RulesFile(_Model, extra="forbid", populate_by_name=True):
    version: Literal[1] = 1
    rules: list[Rule] = Field(default_factory=list, alias="rule")
    """TOML ``[[rule]]`` tables."""


RuleMap = dict[str, list[str]]
"""pytest node id -> sorted rule ids."""


class Proposal(_Model, extra="forbid"):
    """A rule, or more tests for a rule, proposed with ``mutineer rules propose``."""

    id: str = Field(pattern=RULE_ID_PATTERN)
    statement: str | None = None
    """None: the proposal adds tests to the existing rule ``id``."""
    seam: str | None = None
    tests: list[str] = []
    """pytest node ids, as collected (a parametrize-free form matches every case)."""


class ProposalsFile(_Model, extra="forbid", populate_by_name=True):
    version: Literal[1] = 1
    proposals: list[Proposal] = Field(default_factory=list, alias="proposal")
    """TOML ``[[proposal]]`` tables."""


class Answer(_Model, extra="forbid"):
    """A human's "no" to a triage question, kept in ``.mutineer/answers.toml``.

    Keyed by ``function``, the mutmut name, because finding ids are renumbered on every
    run, lines move and qualnames aren't unique; the mutmut name is unique and stays the
    same while the function keeps its module and name.
    """

    function: str
    """mutmut name, such as ``shop.pricing.x_loyalty_points``."""
    question: Literal["survivor_unowned", "guarded_by_impl_only"]
    rules: list[str] = []
    """``guarded_by_impl_only``: the rule ids it asked about, sorted."""
    reason: str
    file: str | None = None
    """For readers only; not used to match."""
    qualname: str | None = None
    """For readers only; not used to match."""


class AnswersFile(_Model, extra="forbid", populate_by_name=True):
    version: Literal[1] = 1
    answers: list[Answer] = Field(default_factory=list, alias="answer")
    """TOML ``[[answer]]`` tables."""


class Dispute(_Model, extra="forbid"):
    """An agent's claim that a surviving mutant can't change visible behaviour.

    Kept in ``.mutineer/disputes.toml``. Keyed by (function, original, mutated): the mutmut
    name is unique and stable while the function keeps its module and name, and the two
    texts identify the mutation without mutmut's numbering, which changes when the function
    is edited. When the line changes, the key stops matching and the mutant is triaged as
    usual again.
    """

    function: str
    """mutmut name."""
    original: str
    """The mutated line's original text, as in ``MutantResult``."""
    mutated: str
    rules: list[str] = []
    """The finding's rule ids, sorted. For readers only."""
    reason: str
    """The agent's, one line."""
    status: Literal["open", "confirmed", "rejected"] = "open"
    response: str | None = None
    """The human's reason; required for ``rejected``."""
    file: str | None = None
    """For readers only."""
    line: int | None = None
    """For readers only."""

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.function, self.original, self.mutated)


class DisputesFile(_Model, extra="forbid", populate_by_name=True):
    version: Literal[1] = 1
    disputes: list[Dispute] = Field(default_factory=list, alias="dispute")
    """TOML ``[[dispute]]`` tables."""


class Hunk(_Model):
    start: int
    """Head-side first line, 1-based (from ``git diff -U0``).

    For a pure deletion (``length == 0``) this is the line after the deletion point
    (git's new_start + 1).
    """
    length: int
    """Head-side line count. 0 means a pure deletion."""


class ChangedFile(_Model):
    path: str
    """Head path."""
    old_path: str | None = None
    """Base path, for renames."""
    status: Literal["added", "modified", "deleted", "renamed"]
    hunks: list[Hunk]


class Diff(_Model):
    base: str
    """Merge-base sha."""
    head: str
    """Always ``"WORKTREE"`` in v0.1."""
    files: list[ChangedFile]
    rules_file_changed_ids: list[str] = []
    """Ids whose ``[[rule]]`` entry differs between base and head."""


class MutantStatus(StrEnum):
    KILLED = "killed"
    SURVIVED = "survived"
    NO_TESTS = "no_tests"
    TIMEOUT = "timeout"
    SUSPICIOUS = "suspicious"
    SKIPPED = "skipped"
    TYPE_CHECK = "caught_by_type_check"
    NOT_CHECKED = "not_checked"
    SEGFAULT = "segfault"
    INTERRUPTED = "interrupted"


class FunctionRef(_Model):
    mutmut_name: str
    """``"shop.cart.xǁCartǁadd"`` (U+01C1) or ``"shop.pricing.x_discount"``."""
    file: str
    qualname: str
    """``"Cart.add"``."""
    start_line: int
    """The ``def`` line (decorators excluded)."""
    end_line: int


class MutantResult(_Model):
    name: str
    """Full mutmut mutant name."""
    function: str
    """``FunctionRef.mutmut_name``."""
    run: Literal["all", "rule"]
    status: MutantStatus
    line: int | None = None
    """Head file line of the mutated source line."""
    original: str | None = None
    """That line, stripped."""
    mutated: str | None = None


class UnmeasuredLocation(Location):
    reason: Literal[
        "decorated", "module_level", "outside_source_paths", "excluded_by_config", "no_mutants"
    ]
    """``no_mutants``: a changed function mutmut generates no mutants for,
    such as one with nothing mutable in it, ``__new__``/``__setattr__``/``__getattribute__``,
    an enum's ``__init__``/``_generate_next_value_``, or a ``# pragma: no mutate``."""


class LeftOutTest(_Model):
    """A test left out of every pytest session (``unrunnable_tests = "skip"``): no session
    found it by its id or its parametrize index, because its number of cases changes
    between imports."""

    test: str
    """The test's node id without its parametrize id."""
    missing: str
    """One of its ids, as the rule-map collection named it, that a session didn't find."""
    covers: list[str] | None = None
    """The changed functions (mutmut names) its cases covered in the stats run; None when
    none of its cases ran there, so what it covers is unknown."""


class EngineRun(_Model):
    baseline_failed: bool
    baseline_output: str | None = None
    """Last 60 lines of test output."""
    functions: list[FunctionRef]
    """Changed, mutable functions."""
    unmeasured: list[UnmeasuredLocation]
    """Changed lines mutmut cannot mutate, with the reason. Left out of every score."""
    unreached: list[str] = []
    """Function names with no covering tests."""
    results: list[MutantResult]
    tests_by_function: dict[str, list[str]]
    """From the all pass."""
    rule_owners: dict[str, dict[str, list[str]]] | None = None
    """Mangled function -> rule test node id -> the rule ids that test owns it for (runs it
    beneath the rule's seam; a rule with no seam owns every function its tests cover). The
    functions with an entry are the rule-covered ones. ``None`` in runs stored before it
    existed, meaning "fall back to the rule map"."""
    tests_not_run: list[LeftOutTest] = []
    """Tests left out of every session, sorted by test; always empty with
    ``unrunnable_tests = "stop"``, where such a test fails the baseline."""
    duration_s: float


class Finding(_Model):
    id: str = ""
    """Assigned by ``verdict.decide``: ``"<check>-<nnnn>"``. Producers leave it empty."""
    check: Literal["tamper", "rules", "mutation"]
    kind: str
    """Stable kind string, such as ``survivor_rule`` or ``rule_test_weakened``."""
    severity: Severity
    audience: Audience
    rules: list[str] = []
    location: Location | None = None
    message: str
    """One sentence, plain English."""
    evidence: dict[str, Any] = {}
    next_action: str | None = None


class Score(_Model):
    killed: int
    total: int
    """Killed, survived and no-tests mutants. Inconclusive ones (timeout, suspicious,
    skipped, ...) and survivors whose dispute a human confirmed count in neither ``killed``
    nor ``total``."""


class Verdict(_Model):
    schema_version: str = SCHEMA_VERSION
    status: Literal["pass", "warn", "block"]
    base: str
    head: str
    rule_score: Score | None
    """None when no function is rule-covered."""
    diff_score: Score | None
    """None when mutation didn't run."""
    findings: list[Finding]
    duration_s: float


def verdict_json_schema() -> dict[str, Any]:
    """The JSON schema checked in as ``docs/schema/verdict.schema.json``."""
    schema = Verdict.model_json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return schema


class AgentFinding(_Model):
    """One agent-audience finding as ``--format agent`` prints it.

    ``location`` and ``next_action`` are left out of the JSON when None, and ``location``
    drops its None fields.
    """

    id: str
    kind: str
    rules: list[str]
    location: Location | None = None
    message: str
    evidence: dict[str, Any]
    next_action: str | None = None


class AgentReport(_Model, json_schema_serialization_defaults_required=True):
    """The ``--format agent`` payload: what the implementing agent does next."""

    schema_version: str = AGENT_SCHEMA_VERSION
    status: Literal["pass", "warn", "block"]
    rule_score: Score | None
    diff_score: Score | None
    instruction: str
    next_command: str | None
    """The command to run after acting on ``instruction``; None when a human must act or
    nothing is left to do."""
    findings: list[AgentFinding]


def agent_json_schema() -> dict[str, Any]:
    """The JSON schema checked in as ``docs/schema/agent.schema.json``."""
    schema = AgentReport.model_json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return schema
