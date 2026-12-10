"""The last run, kept in ``.mutineer/last-run.json`` for ``recheck`` and for reuse by ``run``."""

from __future__ import annotations

import ast
import io
import os
import tempfile
import tokenize
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from mutineer.errors import MutineerError
from mutineer.fingerprint import Fingerprint
from mutineer.models import EngineRun, Finding, Verdict

STATE_FILE = ".mutineer/last-run.json"
STATE_VERSION = 1

SurvivorKey = tuple[str, str | None, str | None]
"""(mutmut function name, original line, mutated line) of a survivor, as disputes key it.
A text is None when mutmut's diff didn't show it."""
Pass = Literal["run", "recheck"]


class State(BaseModel):
    """What ``run`` leaves for ``recheck``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = STATE_VERSION
    base_ref: str
    """The base ref the diff was taken against (``--base``, config, or main/master)."""
    base: str
    """The merge-base sha at the time of the run."""
    rounds: int = 0
    """Rounds spent on the same survivors, which ``recheck`` caps: each ``recheck`` that
    reruns survivors, and each ``run`` that follows another ``run`` and faces the same
    survivors (``count_run``)."""
    survivor_names: list[str] = []
    """Mutant names of the ``survivor_rule`` findings: what ``recheck`` reruns."""
    engine_run: EngineRun | None = None
    """None when mutation didn't run (``--no-mutation``)."""
    verdict: Verdict
    fingerprint: Fingerprint | None = None
    """What the verdict depends on (``fingerprint.py``); ``run`` reuses the verdict while
    it matches. None after ``recheck``, or when files changed during the run."""
    survivor_keys: list[SurvivorKey] | None = None
    """The keys of the survivors the agent was last given (``survivor_keys``). Kept by a
    ``run`` that measured none (``--no-mutation``, a broken suite). None in files written
    before it existed; ``stored_keys`` then derives it from the stored verdict."""
    last_pass: Pass = "recheck"
    """``"run"`` when a full ``run`` measured the stored survivors, which makes the next
    ``run`` that faces them add a round. ``"recheck"`` after a ``recheck``, before any pass
    measured survivors, and in files written before it existed."""


def save(root: Path, state: State) -> Path:
    """Write ``state`` atomically to ``root/.mutineer/last-run.json``."""
    path = root / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".last-run-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(state.model_dump_json(indent=2) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def load(root: Path) -> State | None:
    """The saved state, or None if there is none. Raises if it can't be read."""
    path = root / STATE_FILE
    if not path.is_file():
        return None
    try:
        state = State.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        raise MutineerError(
            f"{STATE_FILE} can't be read ({type(exc).__name__}); run `mutineer run` again"
        ) from exc
    if state.version != STATE_VERSION:
        raise MutineerError(
            f"{STATE_FILE} is from another Mutineer version; run `mutineer run` again"
        )
    return state


def survivor_keys(findings: Iterable[Finding]) -> list[SurvivorKey]:
    """The keys of the ``survivor_rule`` findings and of the open ``mutant_disputed`` ones.

    Open disputes count, so disputing a survivor and withdrawing the dispute can't make
    the survivors look new.
    """
    keys = [
        (f.evidence["function"], f.evidence["original"], f.evidence["mutated"])
        for f in findings
        if f.kind == "survivor_rule"
        or (f.kind == "mutant_disputed" and f.evidence["dispute"]["status"] == "open")
    ]
    return list(dict.fromkeys(keys))


def stored_keys(last: State) -> list[SurvivorKey]:
    """``last.survivor_keys``, or for a file written before it, derived as a run does."""
    if last.survivor_keys is None:
        return survivor_keys(last.verdict.findings)
    return last.survivor_keys


def count_run(
    last: State | None, keys: list[SurvivorKey] | None
) -> tuple[int, list[SurvivorKey], Pass]:
    """``rounds``, ``survivor_keys`` and ``last_pass`` for a ``run`` after ``last``.

    ``keys`` are the run's survivors, or None when it measured none: then the stored
    count, keys and pass carry over unchanged. A run that faces at least one stored
    survivor (``same_survivors``) keeps the count, and adds a round when the stored pass
    was a ``run`` too: ``hook stop`` runs ``run`` after every ``recheck``, which would
    count that round twice, while a ``run`` after a ``run`` is the agent trying again.
    Facing only new survivors starts a new count.
    """
    if keys is None:
        if last is None:
            return 0, [], "recheck"
        return last.rounds, stored_keys(last), last.last_pass
    if last is None or not same_survivors(stored_keys(last), keys):
        return 0, keys, "run"
    return last.rounds + (last.last_pass == "run"), keys, "run"


def same_survivors(stored: Iterable[SurvivorKey], new: Iterable[SurvivorKey]) -> bool:
    """Whether a survivor in ``new`` is one in ``stored``, ignoring formatting.

    Lines are compared by their syntax tree, so whitespace, parentheses, quotes and
    comments don't make a survivor new; a changed line, or a renamed function, does.
    """
    seen = {_normal_key(k) for k in stored}
    return any(_normal_key(k) in seen for k in new)


def _normal_key(key: SurvivorKey) -> SurvivorKey:
    function, original, mutated = key
    return function, _normal_line(original), _normal_line(mutated)


def _normal_line(line: str | None) -> str | None:
    """``line`` as a syntax tree, a compound header given a body; else its tokens.

    A line that doesn't parse (``else:``, a fragment of a split statement) is compared by
    its tokens without the comment.
    """
    if line is None:
        return None
    for candidate in (line, f"{line}\n pass"):
        try:
            return ast.dump(ast.parse(candidate))
        except (SyntaxError, ValueError):
            continue
    words: list[str] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(line).readline):
            if token.type != tokenize.COMMENT:
                words.append(token.string)
    except (tokenize.TokenError, SyntaxError):
        pass
    return " ".join(words)


__all__ = [
    "STATE_FILE",
    "Pass",
    "State",
    "SurvivorKey",
    "count_run",
    "load",
    "same_survivors",
    "save",
    "stored_keys",
    "survivor_keys",
]
