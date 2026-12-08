"""The mutation engine interface. Everything mutmut-specific lives in this package."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from mutineer.models import Diff, EngineRun, RuleMap


class Engine(Protocol):
    def run(
        self, diff: Diff, rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        """One pass over the changed functions, owning rule tests first; "rule" results from it.

        ``seams`` maps rule id to seam. A rule owns a changed function when one of its tests
        runs it beneath the seam (a rule with no seam owns every function its tests cover);
        the rule-covered functions are the owned ones (``EngineRun.rule_owners``).
        """
        ...

    def rerun(
        self, names: list[str], rule_map: RuleMap, root: Path, *, seams: Mapping[str, str] = {}
    ) -> EngineRun:
        """Rule pass only, for these exact mutant names, killed only by an owning test first;
        ``functions``/``unmeasured`` empty."""
        ...
