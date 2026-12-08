"""``run`` reuses the last verdict while ``fresh`` says so, on the shop fixture (slow)

``agent-gap`` has rule-covered survivors, so both mutation passes run. A spy on the
engine tells a reused run (no engine call) from a real one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mutineer.cli import main
from mutineer.engine.mutmut_engine import MutmutEngine

pytestmark = pytest.mark.slow


def without_duration(report: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in report.items() if k != "duration_s"}


def count_engine_runs(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The roots ``MutmutEngine.run`` is called with, one per real mutation run."""
    calls: list[Path] = []
    real = MutmutEngine.run

    def spy(self: MutmutEngine, diff: Any, rule_map: Any, root: Path, **kwargs: Any) -> Any:
        calls.append(root)
        return real(self, diff, rule_map, root, **kwargs)

    monkeypatch.setattr(MutmutEngine, "run", spy)
    return calls


def fresh(root: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> tuple[int, str]:
    monkeypatch.chdir(root)
    capsys.readouterr()
    code = main(["fresh"])
    return code, capsys.readouterr().out


def test_run_reuses_the_verdict_until_something_changes(
    shop_copy: Any, mutineer: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    root = shop_copy.path
    runs = count_engine_runs(monkeypatch)
    shop_copy.git("checkout", "-q", "agent-gap")
    assert fresh(root, monkeypatch, capsys)[0] == 1
    code, first = mutineer(root, "run")
    assert (code, first["status"]) == (0, "warn")
    assert first["rule_score"] is not None
    assert len(runs) == 1

    # nothing changed: fresh, and the next run reuses
    assert fresh(root, monkeypatch, capsys) == (0, "fresh\n")
    code, second = mutineer(root, "run")
    assert code == 0
    assert len(runs) == 1
    assert without_duration(second) == without_duration(first)

    # --no-reuse runs for real and gives the same report
    code, third = mutineer(root, "run", "--no-reuse")
    assert code == 0
    assert len(runs) == 2
    assert without_duration(third) == without_duration(first)
    assert fresh(root, monkeypatch, capsys) == (0, "fresh\n")

    # an edited source file: stale, the run is real, then fresh again
    shipping = root / "src/shop/shipping.py"
    shipping.write_text(shipping.read_text() + "\n# reviewed\n")
    code, out = fresh(root, monkeypatch, capsys)
    assert code == 1 and "src/shop/shipping.py" in out
    mutineer(root, "run")
    assert len(runs) == 3
    assert fresh(root, monkeypatch, capsys) == (0, "fresh\n")

    # after a recheck the next run is real
    mutineer(root, "recheck")
    code, out = fresh(root, monkeypatch, capsys)
    assert code == 1 and out.startswith("stale:")
    mutineer(root, "run")
    assert len(runs) == 4
    assert fresh(root, monkeypatch, capsys) == (0, "fresh\n")
