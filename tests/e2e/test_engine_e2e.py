"""MutmutEngine end to end on the fixture repo. Slow: runs mutmut.

Mutants are identified by their mutated source text, never by mutmut's numbering.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mutineer.engine.mutmut_engine import MutmutEngine
from mutineer.errors import EngineError
from mutineer.models import Diff, EngineRun, MutantResult, MutantStatus, RuleMap
from mutineer.rules import collect_rule_map

pytestmark = pytest.mark.slow

DiffOf = Callable[..., Diff]
K, S, N = MutantStatus.KILLED, MutantStatus.SURVIVED, MutantStatus.NO_TESTS

FAILING_TEST = "def test_broken():\n    assert 1 == 2\n"


def by_run(run: EngineRun, kind: str) -> list[MutantResult]:
    return [r for r in run.results if r.run == kind]


def survivors(run: EngineRun, kind: str) -> set[tuple[int | None, str | None]]:
    return {(r.line, r.mutated) for r in by_run(run, kind) if r.status == S}


def statuses_by_text(run: EngineRun) -> dict[str, dict[str, MutantStatus]]:
    """mutated text -> {run: status}, for mutants whose text is known in some pass."""
    text = {r.name: r.mutated for r in run.results if r.mutated is not None}
    out: dict[str, dict[str, MutantStatus]] = {}
    for r in run.results:
        if r.name in text:
            out.setdefault(text[r.name] or "", {})[r.run] = r.status
    return out


def summary(run: EngineRun) -> list[tuple[str, str, str, int | None, str | None, str | None]]:
    return sorted(
        (r.run, r.function, r.status.value, r.line, r.original, r.mutated) for r in run.results
    )


# ---- fixture branches ----


def test_agent_branch(
    shop_repo: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_repo.checkout("agent")
    run = engine.run(diff_of(shop_repo.path), ship_rule_map, shop_repo.path)

    assert not run.baseline_failed
    assert [f.mutmut_name for f in run.functions] == [
        "shop.pricing.x_discount",
        "shop.pricing.x_loyalty_points",
    ]
    assert {r.function for r in run.results} == {
        "shop.pricing.x_discount",
        "shop.pricing.x_loyalty_points",
    }
    assert by_run(run, "rule") == []  # no rule test covers pricing
    assert run.unmeasured == []  # added lines 9-10 are blank
    assert run.unreached == []
    assert run.tests_by_function == {
        "shop.pricing.x_discount": ["tests/test_pricing.py::test_member_discount"],
        "shop.pricing.x_loyalty_points": ["tests/test_pricing.py::test_points"],
    }
    assert (14, "return int(total // 11)") in survivors(run, "all")
    for r in run.results:
        if r.status != K:
            assert r.line is not None and r.original and r.mutated is not None


def test_agent_gap_all_and_rule_results(
    shop_repo: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_repo.checkout("agent-gap")
    run = engine.run(diff_of(shop_repo.path), ship_rule_map, shop_repo.path)

    assert not run.baseline_failed
    assert [f.mutmut_name for f in run.functions] == ["shop.shipping.x_quote"]
    assert [(u.file, u.line, u.end_line, u.reason) for u in run.unmeasured] == [
        ("src/shop/shipping.py", 3, 3, "module_level")
    ]
    assert run.tests_by_function["shop.shipping.x_quote"] == [
        "tests/rules/test_shipping_rules.py::test_small_order_pays",
        "tests/rules/test_shipping_rules.py::test_well_over_threshold_ships_free",
        "tests/test_express.py::test_express_adds_fee",
    ]
    all_pass, rule_pass = by_run(run, "all"), by_run(run, "rule")
    assert len(all_pass) == len(rule_pass) == 7  # x_quote is rule-covered
    assert {r.name for r in all_pass} == {r.name for r in rule_pass}

    assert survivors(run, "all") == {
        (8, "if total > FREE_SHIPPING_MIN:"),
        (10, "rate = _rate(None)"),
    }
    assert survivors(run, "rule") == {
        (8, "if total > FREE_SHIPPING_MIN:"),
        (10, "rate = _rate(None)"),
        (12, "rate = EXPRESS_FEE"),
        (12, "rate -= EXPRESS_FEE"),
    }
    # rule tests run first: the express mutants are killed only by test_express_adds_fee
    assert statuses_by_text(run) == {
        "if total > FREE_SHIPPING_MIN:": {"all": S, "rule": S},
        "rate = _rate(None)": {"all": S, "rule": S},
        "rate = EXPRESS_FEE": {"all": K, "rule": S},
        "rate -= EXPRESS_FEE": {"all": K, "rule": S},
    }
    assert sum(r.status == K for r in all_pass) == 5
    assert sum(r.status == K for r in rule_pass) == 3
    express = {r.original for r in rule_pass if r.line == 12}
    assert express == {"rate += EXPRESS_FEE"}


def test_details_for_rule_covered_and_other_files(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    # pricing.py has no rule-covered function, shipping.py has one
    shop_copy.checkout("agent")
    root = shop_copy.path
    shipping = root / "src/shop/shipping.py"
    text = shipping.read_text(encoding="utf-8")
    old = "    if total >= FREE_SHIPPING_MIN:"
    assert old in text
    shipping.write_text(
        text.replace(old, "    if total >= FREE_SHIPPING_MIN and total > 0:"), encoding="utf-8"
    )

    run = engine.run(diff_of(root), ship_rule_map, root)

    assert not run.baseline_failed
    assert by_run(run, "rule")
    assert {r.function for r in by_run(run, "rule")} == {"shop.shipping.x_quote"}
    pricing = [r for r in by_run(run, "all") if r.function.startswith("shop.pricing.")]
    assert any(r.status != K for r in pricing)
    assert (14, "return int(total // 11)") in survivors(run, "all")
    for r in run.results:
        if r.status != K:
            assert r.line is not None and r.original and r.mutated is not None, r


# ---- baseline ----


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_failing_test_with_fresh_and_warm_mutants(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf, isolation: str
) -> None:
    shop_copy.checkout("agent")
    root = shop_copy.path
    set_isolation(root, isolation)
    assert not (root / "mutants").exists()
    shop_copy.write("tests/test_broken.py", FAILING_TEST)
    fresh = engine.run(diff_of(root), ship_rule_map, root)
    assert fresh.baseline_failed
    assert fresh.baseline_output
    if isolation == "fork":  # under forkserver, pytest's output stays in the stats child
        assert "test_broken" in fresh.baseline_output
    assert fresh.results == []

    (root / "tests/test_broken.py").unlink()
    green = engine.run(diff_of(root), ship_rule_map, root)
    assert not green.baseline_failed and green.results
    assert (root / "mutants").is_dir()

    shop_copy.write("tests/test_broken.py", FAILING_TEST)
    warm = engine.run(diff_of(root), ship_rule_map, root)
    assert warm.baseline_failed
    assert warm.results == []


def test_failing_test_without_changed_functions(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    root = shop_copy.path
    green = engine.run(diff_of(root), ship_rule_map, root)
    assert green.functions == [] and not green.baseline_failed

    shop_copy.write("tests/test_broken.py", FAILING_TEST)
    run = engine.run(diff_of(root), ship_rule_map, root)
    assert run.functions == [] and run.results == []
    assert run.baseline_failed
    assert run.baseline_output and "test_broken" in run.baseline_output
    assert not (root / "mutants").exists()  # mutmut was never called


# ---- mutmut's clean test run ----

SESSION_LOGGER = """

def pytest_sessionstart(session):
    import os

    with open({log!r}, "a") as f:
        f.write(repr(os.environ.get("MUTANT_UNDER_TEST")) + "\\n")
"""


def set_isolation(root: Path, isolation: str) -> None:
    path = root / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    text = text.replace("[tool.mutmut]\n", f'[tool.mutmut]\nprocess_isolation = "{isolation}"\n')
    path.write_text(text, encoding="utf-8")


def sessions(log: Path) -> list[str]:
    """``MUTANT_UNDER_TEST`` per pytest session since the last call, then clear the log."""
    out = [eval(line) for line in log.read_text().splitlines()] if log.exists() else []
    log.unlink(missing_ok=True)
    return out


def stats_runs(seen: list[str]) -> int:
    """Stats runs: each is one or more ``"stats"`` sessions in a row (under ``forkserver``
    a listing session and one per chunk)."""
    return sum(v == "stats" and (i == 0 or seen[i - 1] != "stats") for i, v in enumerate(seen))


def clean_runs(seen: list[str]) -> int:
    """Clean-test sessions: ``""`` between the stats and the forced-fail session.

    The forkserver's warm-up session also has ``""``, but comes after the forced fail.
    """
    count, after_stats = 0, False
    for value in seen:
        if value == "stats":
            after_stats = True
        elif value == "fail":
            after_stats = False
        elif value == "" and after_stats:
            count += 1
    return count


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_no_clean_test_run(
    shop_copy: Any,
    engine: MutmutEngine,
    ship_rule_map: RuleMap,
    diff_of: DiffOf,
    tmp_path: Path,
    isolation: str,
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    set_isolation(root, isolation)
    log = tmp_path / "sessions.log"
    conftest = root / "tests/conftest.py"
    conftest.write_text(conftest.read_text() + SESSION_LOGGER.format(log=str(log)))

    run = engine.run(diff_of(root), ship_rule_map, root)
    assert not run.baseline_failed
    assert len(survivors(run, "rule")) == 4  # rule results unchanged
    seen = sessions(log)
    assert stats_runs(seen) == 1  # one mutmut run
    # no test runs where the mutants start from, so a clean run checks nothing
    assert clean_runs(seen) == 0

    names = [r.name for r in by_run(run, "rule") if r.status == S]
    again = engine.rerun(names, ship_rule_map, root)
    assert not again.baseline_failed
    assert {r.status for r in again.results} == {S}
    seen = sessions(log)
    assert stats_runs(seen) == 1
    assert clean_runs(seen) == 0


TEST_LOGGER = """

def pytest_runtest_logstart(nodeid, location):
    import os

    with open({log!r}, "a") as f:
        f.write(repr((os.environ.get("MUTANT_UNDER_TEST"), nodeid)) + "\\n")
"""


def add_test_logger(root: Path, log: Path) -> None:
    conftest = root / "tests/conftest.py"
    conftest.write_text(conftest.read_text() + TEST_LOGGER.format(log=str(log)))


def logged_runs(log: Path) -> list[list[tuple[str | None, str]]]:
    """``(MUTANT_UNDER_TEST, nodeid)`` per started test since the last call, one list per
    ``mutmut run`` (each starts with its stats run), then clear the log."""
    lines = log.read_text().splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    out: list[list[tuple[str | None, str]]] = []
    previous = None
    for line in lines:
        value, nodeid = ast.literal_eval(line)
        if value == "stats" and previous != "stats":
            out.append([])
        out[-1].append((value, nodeid))
        previous = value
    return out


def started(run_starts: list[tuple[str | None, str]], value: str) -> list[str]:
    return [nodeid for v, nodeid in run_starts if v == value]


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_clean_and_forced_fail_runs_use_only_covering_tests(
    shop_copy: Any,
    engine: MutmutEngine,
    ship_rule_map: RuleMap,
    diff_of: DiffOf,
    tmp_path: Path,
    isolation: str,
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    set_isolation(root, isolation)
    log = tmp_path / "tests.log"
    add_test_logger(root, log)
    # collected first and covers nothing, so an unscoped forced fail starts it too
    shop_copy.write("tests/rules/test_a_first.py", "def test_first():\n    pass\n")

    run = engine.run(diff_of(root), ship_rule_map, root)
    assert not run.baseline_failed
    assert len(survivors(run, "rule")) == 4  # rule results unchanged
    (run_starts,) = logged_runs(log)
    covering = {t for ts in run.tests_by_function.values() for t in ts}
    rule_covering = {t for t in covering if ship_rule_map.get(t)}
    assert rule_covering

    assert len(covering) < len(set(started(run_starts, "stats")))
    assert started(run_starts, "") == []
    forced = started(run_starts, "fail")
    # with ownership on, only a mutant's owning tests move first; the forced fail has no
    # mutant, so it starts with any covering test
    assert len(forced) == 1 and forced[0] in covering

    names = [r.name for r in by_run(run, "rule") if r.status == S]
    again = engine.rerun(names, ship_rule_map, root)
    assert not again.baseline_failed
    assert {r.status for r in again.results} == {S}
    (rerun_starts,) = logged_runs(log)
    assert started(rerun_starts, "") == []
    forced = started(rerun_starts, "fail")
    assert len(forced) == 1 and forced[0] in rule_covering  # the rule pass runs rule tests only


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_no_covering_tests_skips_clean_and_forced_fail_runs(
    shop_copy: Any,
    engine: MutmutEngine,
    ship_rule_map: RuleMap,
    diff_of: DiffOf,
    tmp_path: Path,
    isolation: str,
) -> None:
    root = shop_copy.path
    set_isolation(root, isolation)
    log = tmp_path / "tests.log"
    add_test_logger(root, log)
    pricing = root / "src/shop/pricing.py"
    # discount next to it is tested, so mutmut does not stop early
    pricing.write_text(pricing.read_text() + "\n\ndef surcharge(total):\n    return total + 3\n")

    run = engine.run(diff_of(root), ship_rule_map, root)
    assert not run.baseline_failed
    assert run.unreached == ["shop.pricing.x_surcharge"]
    assert run.results and all(r.status == N for r in run.results)
    (run_starts,) = logged_runs(log)
    assert started(run_starts, "stats")
    assert started(run_starts, "") == started(run_starts, "fail") == []


SWALLOW_TESTS = """\
from pkg.m import f, g


def test_a():
    assert g(2) == 4


def test_b():
    try:
        f(1)
    except Exception:
        pass
"""


def test_forced_fail_falls_back_when_covering_tests_swallow_it(
    git_repo: Any, engine: MutmutEngine, diff_of: DiffOf
) -> None:
    root = git_repo.path
    git_repo.write(
        "pyproject.toml",
        '[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "fork"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("src/pkg/m.py", "def g(x):\n    return x * 2\n")
    git_repo.write("tests/test_m.py", SWALLOW_TESTS)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", "def g(x):\n    return x * 2\n\n\ndef f(x):\n    return x + 1\n")

    # test_b, the only test covering f, swallows the forced failure; test_a still raises it
    run = engine.run(diff_of(root), {}, root)
    assert not run.baseline_failed
    assert run.tests_by_function == {"pkg.m.x_f": ["tests/test_m.py::test_b"]}
    assert run.results and {(r.function, r.status) for r in run.results} == {("pkg.m.x_f", S)}


TWICE_MODULE = """\
def f(x):
    return x + 1


def g(x):
    return x * 2
"""

TWICE_TESTS = """\
import helper
import pytest
from pkg.m import f, g


def test_a():
    assert g(2) == 4


@pytest.mark.rule("R-1")
def test_b():
    helper.STATE["n"] = helper.STATE.get("n", 0) + 1
    assert helper.STATE["n"] == 1
    f(1)  # result unchecked: every f mutant should survive
"""


# under fork one child still runs stats in a child: the process the mutants fork from
# must never run test_b, in stats or in the forced fail
@pytest.mark.parametrize(
    ("isolation", "children"), [("fork", None), ("fork", 1), ("forkserver", None)]
)
def test_suite_that_passes_only_once_per_process(
    git_repo: Any, diff_of: DiffOf, isolation: str, children: int | None
) -> None:
    root = git_repo.path
    git_repo.write(
        "pyproject.toml",
        f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("tests/helper.py", "STATE = {}\n")
    git_repo.write("tests/test_m.py", TWICE_TESTS)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", TWICE_MODULE)
    rule_map: RuleMap = {"tests/test_m.py::test_b": ["R-1"]}
    engine = MutmutEngine(max_children=children)

    # every mutant's tests see a fresh process, where test_b passes
    run = engine.run(diff_of(root), rule_map, root)
    assert not run.baseline_failed
    status = {(r.run, r.function, r.status) for r in run.results}
    assert status == {
        ("all", "pkg.m.x_f", S),
        ("all", "pkg.m.x_g", K),
        ("rule", "pkg.m.x_f", S),
    }

    again = engine.rerun([r.name for r in by_run(run, "rule")], rule_map, root)
    assert not again.baseline_failed
    assert {r.status for r in again.results} == {S}


POLLUTED_TESTS = """\
import helper
from pkg.m import f, g


def test_a():
    helper.STATE["ready"] = True
    assert g(2) == 4


def test_b():
    assert helper.STATE.get("ready")  # passes only after test_a, in the same process
    f(1)
"""


def test_test_pollution_split_over_stats_children_blocks_under_fork(
    git_repo: Any, diff_of: DiffOf
) -> None:
    root = git_repo.path
    git_repo.write(
        "pyproject.toml",
        '[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "fork"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("tests/helper.py", "STATE = {}\n")
    git_repo.write("tests/test_m.py", POLLUTED_TESTS)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", TWICE_MODULE)

    # two children: test_a and test_b run in different processes
    run = MutmutEngine(max_children=2).run(diff_of(root), {}, root)
    assert run.baseline_failed
    assert run.results == []
    assert run.baseline_output and "test pollution" in run.baseline_output
    assert "test_b" in run.baseline_output  # the failing child's pytest output


def pkg_repo(git_repo: Any, isolation: str, tests: str) -> Path:
    """A repo whose diff adds ``TWICE_MODULE``'s ``f`` and ``g``, tested by ``tests``."""
    git_repo.write(
        "pyproject.toml",
        f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("tests/conftest.py", "")
    git_repo.write("tests/helper.py", "STATE = {}\n")
    git_repo.write("tests/test_m.py", tests)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", TWICE_MODULE)
    return Path(git_repo.path)


def assert_polluted_kills_block(run: EngineRun) -> None:
    assert run.baseline_failed
    assert run.results == []
    out = run.baseline_output or ""
    assert "test pollution" in out
    assert "pkg.m.x_f" in out  # the function whose mutants were all killed falsely
    assert "test_b" in out


# test_a and test_b in one stats child pass there; every mutant of f then runs test_b alone,
# where it fails whatever the mutant did
@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_test_pollution_inside_one_stats_child_blocks(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = pkg_repo(git_repo, isolation, POLLUTED_TESTS)
    run = MutmutEngine(max_children=1).run(diff_of(root), {}, root)
    assert_polluted_kills_block(run)


POLLUTED_SPLIT_TESTS = (
    POLLUTED_TESTS
    + """

def test_a2():
    assert g(3) == 6
"""
)


def test_test_pollution_dealt_into_one_stats_child_blocks_under_fork(
    git_repo: Any, diff_of: DiffOf
) -> None:
    root = pkg_repo(git_repo, "fork", POLLUTED_SPLIT_TESTS)
    # the sorted ids dealt over two children: [test_a, test_b] and [test_a2]
    run = MutmutEngine(max_children=2).run(diff_of(root), {}, root)
    assert_polluted_kills_block(run)


# pytest stores the escaped ids of ids=str on the mark and escapes them again in every later
# session in the same process: the second one sees test_f[1-\\\\u03bc], not test_f[1-\\u03bc]
ESCAPED_ID_TESTS = """\
import pytest
from pkg.m import f, g


@pytest.mark.rule("R-1")
@pytest.mark.parametrize(("x", "unit"), [(1, "μ")], ids=str)
def test_f(x, unit):
    assert f(x) == 2


def test_g():
    assert g(2) == 4


def test_g_again():
    assert g(3) == 6
"""


def test_escaped_test_ids_get_a_verdict_under_fork(git_repo: Any, diff_of: DiffOf) -> None:
    root = pkg_repo(git_repo, "fork", ESCAPED_ID_TESTS)
    rule_map = collect_rule_map(root)
    (escaped,) = (t for t in rule_map if "test_f[" in t)
    assert "\\u03bc" in escaped  # pytest's own escape, once

    # two children: test_f is in one chunk, so its child is given the listing's id
    run = MutmutEngine(max_children=2).run(diff_of(root), rule_map, root)
    assert not run.baseline_failed, run.baseline_output
    assert run.tests_by_function["pkg.m.x_f"] == [escaped]  # the same id as the rule map's
    f_results = [r for r in run.results if r.function == "pkg.m.x_f"]
    assert f_results
    assert {r.status for r in f_results} <= {K, S}  # real statuses, no timeout
    assert K in {r.status for r in by_run(run, "rule") if r.function == "pkg.m.x_f"}


CRASHING_STATS_TESTS = """\
import os

from pkg.m import f, g


def test_crash(capsys):
    if os.environ.get("MUTANT_UNDER_TEST") == "stats":
        with capsys.disabled():
            print("leaving the stats child early")
        os._exit(3)
    assert f(1) == 2


def test_g():
    assert g(2) == 4
"""


def test_crashed_stats_child_shows_its_own_output_under_fork(
    git_repo: Any, diff_of: DiffOf
) -> None:
    root = pkg_repo(git_repo, "fork", CRASHING_STATS_TESTS)
    run = MutmutEngine(max_children=2).run(diff_of(root), {}, root)
    assert run.baseline_failed
    assert run.results == []
    out = run.baseline_output or ""
    assert "leaving the stats child early" in out  # the crashed child's own output
    assert "(exit 3)" in out
    assert "test pollution" not in out  # no child reported a failing test
    assert "tests/test_m.py::test_g" not in out  # no --collect-only listing


LISTING_COLLECTION_ERROR = """\
from pkg.m import f, g

raise RuntimeError("this module can't be collected")


def test_f():
    assert f(1) == 2
"""


def test_failed_listing_child_shows_its_output_under_fork(git_repo: Any, diff_of: DiffOf) -> None:
    root = pkg_repo(git_repo, "fork", LISTING_COLLECTION_ERROR)
    run = MutmutEngine(max_children=2).run(diff_of(root), {}, root)
    assert run.baseline_failed
    assert run.results == []
    out = run.baseline_output or ""
    assert "this module can't be collected" in out  # the listing child's pytest output
    assert "listing the tests for mutmut's stats run failed" in out


MIXED_TESTS = """\
import time

from pkg.m import f, g


def test_a():
    time.sleep(0.3)  # slower than test_c, so the mutants run test_c first under fork
    assert g(2) == 4


def test_b():
    f(1)  # result unchecked: every f mutant survives


def test_c():
    assert g(0) == 0  # weak: most g mutants pass it and go on to test_a
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_unmutated_check_only_for_functions_without_survivors(
    git_repo: Any, diff_of: DiffOf, tmp_path: Path, isolation: str
) -> None:
    root = pkg_repo(git_repo, isolation, MIXED_TESTS)
    log = tmp_path / "tests.log"
    add_test_logger(root, log)

    run = MutmutEngine().run(diff_of(root), {}, root)
    assert not run.baseline_failed
    assert {(r.function, r.status) for r in run.results} == {("pkg.m.x_f", S), ("pkg.m.x_g", K)}
    (run_starts,) = logged_runs(log)
    g_tests = ["tests/test_m.py::test_c", "tests/test_m.py::test_a"]
    # no clean run, so every unmutated start is the check's, all after the forced fail
    checked = started(run_starts, "")
    first_fail = [v for v, _ in run_starts].index("fail")
    assert all(v != "" for v, _ in run_starts[:first_fail])
    # only g, whose mutants were all killed, each covering test once
    assert sorted(checked) == sorted(g_tests)
    # in the order its mutants ran them: each mutant's starts are a prefix of the check's
    by_mutant: dict[str, list[str]] = {}
    for value, nodeid in run_starts:
        if value and value.startswith("pkg.m.x_g__mutmut_"):
            by_mutant.setdefault(value, []).append(nodeid)
    assert by_mutant
    for starts in by_mutant.values():
        assert checked[: len(starts)] == starts
    if isolation == "fork":
        # fastest first, as ForkRunner ran them: test_c let most mutants through to test_a
        assert checked == g_tests
        assert any(starts == g_tests for starts in by_mutant.values())


# a different id on every import of the module, so in every process that collects it
EVERY_IMPORT_ID_TESTS = """\
import time

import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [1], ids=[str(time.time_ns())])
def test_f(x):
    assert f(x) == 2


def test_g():
    assert g(2) == 4
"""

# the same id in the listing and the stats run, another one in the mutants' sessions
STATS_ONLY_ID_TESTS = """\
import os

import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [1], ids=[f"stats-{os.environ.get('MUTANT_UNDER_TEST') == 'stats'}"])
def test_f(x):
    assert f(x) == 2


def test_g():
    assert g(2) == 4
"""


def assert_changing_ids_block(run: EngineRun) -> None:
    assert run.baseline_failed
    assert run.results == []
    out = run.baseline_output or ""
    assert "tests/test_m.py::test_f " in out  # the test, named without its parametrize id
    assert "parametrize ids change between collections" in out


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
@pytest.mark.parametrize("tests", [EVERY_IMPORT_ID_TESTS, STATS_ONLY_ID_TESTS])
def test_test_ids_that_change_between_collections_block(
    git_repo: Any, diff_of: DiffOf, isolation: str, tests: str
) -> None:
    root = pkg_repo(git_repo, isolation, tests)
    run = MutmutEngine(max_children=2).run(diff_of(root), {}, root)
    assert_changing_ids_block(run)


# the same id in every unmutated import; a mutant of f changes it
MUTANT_CHANGED_ID_TESTS = """\
import pytest
from pkg.m import f, g


@pytest.mark.parametrize("x", [f(1)])
def test_f(x):
    assert x == 2


def test_g():
    assert g(2) == 4
"""


@pytest.mark.parametrize("rule", [False, True])
def test_test_ids_a_mutant_changes_kill_it(git_repo: Any, diff_of: DiffOf, rule: bool) -> None:
    # under forkserver the test module is imported before a mutant is set, so f's mutants
    # survive there: not this behaviour
    tests = MUTANT_CHANGED_ID_TESTS
    if rule:
        tests = tests.replace("def test_f", '@pytest.mark.rule("R-1")\ndef test_f')
    root = pkg_repo(git_repo, "fork", tests)
    rule_map = collect_rule_map(root)
    run = MutmutEngine(max_children=2).run(diff_of(root), rule_map, root)
    assert not run.baseline_failed, run.baseline_output
    expected = [(K, K if rule else None)] * len(pairs(run, "pkg.m.x_f"))
    assert expected
    assert pairs(run, "pkg.m.x_f") == expected


CRASHING_CHECK_TESTS = """\
import os

from pkg.m import f, g


def test_f():
    f(1)  # result unchecked: every f mutant survives


def test_g(capsys):
    if os.environ.get("MUTANT_UNDER_TEST") == "":  # the unmutated check only
        with capsys.disabled():
            print("leaving the unmutated check early")
        os._exit(3)
    assert g(2) == 4
    assert g(3) == 6
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_crashed_unmutated_check_shows_its_output(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = pkg_repo(git_repo, isolation, CRASHING_CHECK_TESTS)
    with pytest.raises(EngineError) as caught:
        MutmutEngine().run(diff_of(root), {}, root)
    message = str(caught.value)
    assert "leaving the unmutated check early" in message
    assert "the unmutated check of pkg.m.x_g crashed (exit 3)" in message


# ---- rule tests first ----

PLUS_MODULE = """\
def f(x):
    return x + 1


def g(x):
    return x * 2
"""

# the rule test is slow, so under fork mutmut's duration sort runs the implementation test
# first; the rule test kills "x - 1" but lets "x + 2" through
SLOW_RULE_FAST_IMPL_TESTS = """\
import time

import pytest
from pkg.m import f


@pytest.mark.rule("R-1")
def test_rule():
    time.sleep(0.3)
    assert f(1) > 0


def test_impl():
    assert f(1) == 2
"""

REVERSING_CONFTEST = """\
def pytest_collection_modifyitems(items):
    items.reverse()
"""


def rule_first_repo(
    git_repo: Any, isolation: str, tests: dict[str, str], *, conftest: str = ""
) -> Path:
    """A repo whose diff adds ``PLUS_MODULE``'s ``f`` and ``g``, tested by ``tests``."""
    git_repo.write(
        "pyproject.toml",
        f'[tool.mutmut]\nsource_paths = ["src/pkg"]\nprocess_isolation = "{isolation}"\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write("tests/conftest.py", conftest)
    git_repo.write("tests/helper.py", "STATE = {}\n")
    for rel, text in tests.items():
        git_repo.write(rel, text)
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/m.py", PLUS_MODULE)
    return Path(git_repo.path)


def pairs(run: EngineRun, function: str) -> list[tuple[MutantStatus, MutantStatus | None]]:
    """(all, rule) status per mutant of ``function``, sorted; rule is None without one."""
    rule = {r.name: r.status for r in by_run(run, "rule")}
    out = [(r.status, rule.get(r.name)) for r in by_run(run, "all") if r.function == function]
    return sorted(out, key=lambda p: (p[0].value, p[1].value if p[1] else ""))


def assert_slow_rule_fast_impl(run: EngineRun) -> None:
    assert not run.baseline_failed
    # the rule test kills "x - 1" too, so it is no guarded_by_impl_only
    assert pairs(run, "pkg.m.x_f") == [(K, K), (K, S)]
    of_f = [r for r in run.results if r.function == "pkg.m.x_f"]
    assert {(r.run, r.mutated) for r in of_f if r.status == S} == {("rule", "return x + 2")}


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_rule_test_kill_counts_although_a_faster_impl_test_kills_too(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = rule_first_repo(git_repo, isolation, {"tests/test_m.py": SLOW_RULE_FAST_IMPL_TESTS})
    rule_map: RuleMap = {"tests/test_m.py::test_rule": ["R-1"]}
    run = MutmutEngine().run(diff_of(root), rule_map, root)
    assert_slow_rule_fast_impl(run)


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_rule_test_kill_counts_when_the_project_reorders_tests(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = rule_first_repo(
        git_repo,
        isolation,
        {"tests/test_m.py": SLOW_RULE_FAST_IMPL_TESTS},
        conftest=REVERSING_CONFTEST,
    )
    rule_map: RuleMap = {"tests/test_m.py::test_rule": ["R-1"]}
    run = MutmutEngine().run(diff_of(root), rule_map, root)
    assert_slow_rule_fast_impl(run)


CLASS_RULE_TESTS = """\
import time

import pytest
from pkg.m import f


@pytest.mark.rule("R-1")
class TestF:
    def test_f(self):
        time.sleep(0.3)
        assert f(1) == 2
"""

MODULE_RULE_TESTS = """\
import time

import pytest
from pkg.m import g

pytestmark = pytest.mark.rule("R-2")


def test_g():
    time.sleep(0.3)
    assert g(2) == 4
"""

IMPL_TESTS = """\
from pkg.m import f, g


def test_impl():
    assert f(1) == 2
    assert g(2) == 4
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_class_and_module_rule_marks_count_as_rule_kills(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = rule_first_repo(
        git_repo,
        isolation,
        {
            "tests/test_class_rule.py": CLASS_RULE_TESTS,
            "tests/test_module_rule.py": MODULE_RULE_TESTS,
            "tests/test_impl.py": IMPL_TESTS,
        },
    )
    rule_map: RuleMap = {
        "tests/test_class_rule.py::TestF::test_f": ["R-1"],
        "tests/test_module_rule.py::test_g": ["R-2"],
    }
    run = MutmutEngine().run(diff_of(root), rule_map, root)
    assert not run.baseline_failed
    for function in ("pkg.m.x_f", "pkg.m.x_g"):
        got = pairs(run, function)
        assert got and set(got) == {(K, K)}, (function, got)


# test_a (implementation) sorts before test_b (rule): in one stats child they run in id
# order and pass, but every mutant runs test_b first, alone, where it fails
RULE_FIRST_POLLUTED_TESTS = """\
import helper
import pytest
from pkg.m import f


def test_a():
    helper.STATE["ready"] = True
    f(1)


@pytest.mark.rule("R-1")
def test_b():
    assert helper.STATE.get("ready")  # passes only after test_a, in the same process
    f(1)
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_test_pollution_that_shows_only_rule_first_blocks(
    git_repo: Any, diff_of: DiffOf, isolation: str
) -> None:
    root = rule_first_repo(git_repo, isolation, {"tests/test_m.py": RULE_FIRST_POLLUTED_TESTS})
    rule_map: RuleMap = {"tests/test_m.py::test_b": ["R-1"]}
    run = MutmutEngine(max_children=1).run(diff_of(root), rule_map, root)
    assert run.baseline_failed
    assert run.results == []


# ---- mutmut's stats run ----

PID_LOGGER = """

def pytest_runtest_logstart(nodeid, location):
    import os

    with open({log!r}, "a") as f:
        f.write(repr((os.environ.get("MUTANT_UNDER_TEST"), os.getpid(), nodeid)) + "\\n")
"""


def add_pid_logger(root: Path, log: Path) -> None:
    conftest = root / "tests/conftest.py"
    conftest.write_text(conftest.read_text() + PID_LOGGER.format(log=str(log)))


def stats_by_pid(log: Path) -> list[dict[int, list[str]]]:
    """Per ``mutmut run`` since the last call, the tests its stats run started, by process,
    then clear the log. Concurrent stats children interleave, but all of them finish before
    the run starts anything else."""
    lines = log.read_text().splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    out: list[dict[int, list[str]]] = []
    previous = None
    for line in lines:
        value, pid, nodeid = ast.literal_eval(line)
        if value == "stats":
            if previous != "stats":
                out.append({})
            out[-1].setdefault(pid, []).append(nodeid)
        previous = value
    return out


def collected_suite(root: Path) -> list[str]:
    args = ["--collect-only", "-q", "--ignore=mutants", "-p", "no:cacheprovider"]
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        cwd=root,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    return sorted(line for line in proc.stdout.splitlines() if "::" in line)


def statuses(run: EngineRun) -> dict[tuple[str, str], MutantStatus]:
    return {(r.run, r.name): r.status for r in run.results}


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_stats_run_split_over_children(
    shop_copy: Any, ship_rule_map: RuleMap, diff_of: DiffOf, tmp_path: Path, isolation: str
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    set_isolation(root, isolation)
    log = tmp_path / "pids.log"
    add_pid_logger(root, log)
    suite = collected_suite(root)
    one, two = MutmutEngine(max_children=1), MutmutEngine(max_children=2)

    single = one.run(diff_of(root), ship_rule_map, root)
    assert not single.baseline_failed
    (single_stats,) = stats_by_pid(log)
    assert len(single_stats) == 1  # max_children 1: one stats process
    assert sorted(*single_stats.values()) == suite

    split = two.run(diff_of(root), ship_rule_map, root)
    assert not split.baseline_failed
    (split_stats,) = stats_by_pid(log)
    assert len(split_stats) == 2
    assert sorted(t for tests in split_stats.values() for t in tests) == suite  # each test once
    assert split.tests_by_function == single.tests_by_function
    assert statuses(split) == statuses(single)
    assert len(survivors(split, "rule")) == 4

    names = [r.name for r in by_run(split, "rule") if r.status == S]
    single_again = one.rerun(names, ship_rule_map, root)
    (single_rerun,) = stats_by_pid(log)
    split_again = two.rerun(names, ship_rule_map, root)
    (split_rerun,) = stats_by_pid(log)
    assert len(single_rerun) == 1 and len(split_rerun) == 2
    rule_tests = {t for tests in split_rerun.values() for t in tests}
    assert rule_tests and rule_tests <= set(ship_rule_map)  # the listing kept the rule filter
    assert not split_again.baseline_failed
    assert statuses(split_again) == statuses(single_again)
    assert {r.status for r in split_again.results} == {S}


STATS_ONLY_COLLECTION_ERROR = """\
import os

if os.environ.get("MUTANT_UNDER_TEST") == "stats":
    raise RuntimeError("only mutmut's stats run sees this")


def test_fine():
    pass
"""


@pytest.mark.parametrize("isolation", ["fork", "forkserver"])
def test_collection_error_in_stats_run_blocks(
    shop_copy: Any, ship_rule_map: RuleMap, diff_of: DiffOf, isolation: str
) -> None:
    shop_copy.checkout("agent")
    root = shop_copy.path
    set_isolation(root, isolation)
    shop_copy.write("tests/test_stats_only.py", STATS_ONLY_COLLECTION_ERROR)
    assert "tests/test_stats_only.py::test_fine" in collected_suite(root)

    run = MutmutEngine(max_children=2).run(diff_of(root), ship_rule_map, root)
    assert run.baseline_failed
    assert run.results == []


# ---- reach and measurability ----


EXTRA = """\
def bonus(total):
    if total > 1000:
        return 50
    return 0


class Coupon:
    def apply(self, total):
        return total - 5
"""


def test_untested_new_module_is_unreached(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    root = shop_copy.path
    shop_copy.write("src/shop/extra.py", EXTRA)
    run = engine.run(diff_of(root), ship_rule_map, root)
    assert not run.baseline_failed
    assert run.unreached == ["shop.extra.x_bonus", "shop.extra.xǁCouponǁapply"]
    # mutmut stops early (no changed function has a test), but the mutants still count
    # as no_tests, so untested code lowers diff_score
    assert run.results
    assert all(r.run == "all" and r.status == N for r in run.results)
    assert {r.function for r in run.results} == set(run.unreached)
    assert all(r.line is not None and r.mutated is not None for r in run.results)
    assert (2, "if total > 1001:") in {(r.line, r.mutated) for r in run.results}


def test_untested_module_next_to_tested_change(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent")
    root = shop_copy.path
    shop_copy.write("src/shop/extra.py", EXTRA)
    run = engine.run(diff_of(root), ship_rule_map, root)
    assert run.unreached == ["shop.extra.x_bonus", "shop.extra.xǁCouponǁapply"]
    extra = [r for r in run.results if r.function.startswith("shop.extra.")]
    assert extra and all(r.status == N for r in extra)
    assert all(r.line is not None for r in extra)


def test_changed_property_is_unmeasured(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    root = shop_copy.path
    cart = root / "src/shop/cart.py"
    text = cart.read_text()
    assert "        return sum(self.items)\n" in text
    cart.write_text(text.replace("return sum(self.items)", "return sum(self.items) + 0"))
    run = engine.run(diff_of(root), ship_rule_map, root)
    assert run.functions == []
    assert [(u.file, u.line, u.reason) for u in run.unmeasured] == [
        ("src/shop/cart.py", 12, "decorated")
    ]
    assert not run.baseline_failed


def test_function_without_mutants_is_unmeasured(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    root = shop_copy.path
    shipping = root / "src/shop/shipping.py"
    text = shipping.read_text()
    assert "def _rate(total):\n" in text
    shipping.write_text(text.replace("def _rate(total):\n", "def _rate(amount):\n"))
    run = engine.run(diff_of(root), ship_rule_map, root)
    # _rate has nothing mutmut can mutate, so mutmut is never called
    assert run.functions == []
    assert [(u.line, u.end_line, u.reason) for u in run.unmeasured] == [(12, 12, "no_mutants")]
    assert not (root / "mutants").exists()


# ---- rule pass test selection ----

SLOW_RULE_TEST = """\
import pytest
from shop.shipping import quote


@pytest.mark.slow
@pytest.mark.rule("SHIP-003")
def test_exactly_fifty_ships_free():
    assert quote(50) == 0
"""


def test_rule_pass_keeps_the_projects_marker_filter(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    shop_copy.write("tests/rules/test_slow_rule.py", SLOW_RULE_TEST)
    rule_map = {
        **ship_rule_map,
        "tests/rules/test_slow_rule.py::test_exactly_fifty_ships_free": ["SHIP-003"],
    }
    threshold = (8, "if total > FREE_SHIPPING_MIN:")

    # control: without a filter, the slow rule test runs and kills the threshold mutant
    run = engine.run(diff_of(root), rule_map, root)
    assert threshold not in survivors(run, "all")
    assert threshold not in survivors(run, "rule")

    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace(
            "[tool.mutmut]\n", '[tool.mutmut]\npytest_add_cli_args = ["-m", "not slow"]\n'
        )
    )
    run = engine.run(diff_of(root), rule_map, root)
    # the project's -m keeps the slow rule test out; the rule pass keeps the express test out
    assert threshold in survivors(run, "all")
    assert threshold in survivors(run, "rule")
    assert (12, "rate = EXPRESS_FEE") in survivors(run, "rule")
    assert (12, "rate = EXPRESS_FEE") not in survivors(run, "all")


def test_rule_pass_keeps_a_marker_filter_from_pytest_addopts(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    shop_copy.write("tests/rules/test_slow_rule.py", SLOW_RULE_TEST)
    rule_map = {
        **ship_rule_map,
        "tests/rules/test_slow_rule.py::test_exactly_fifty_ships_free": ["SHIP-003"],
    }
    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace(
            "[tool.pytest.ini_options]\n",
            "[tool.pytest.ini_options]\naddopts = \"-m 'not slow'\"\n",
        )
    )
    assert "addopts" in pyproject.read_text()

    run = engine.run(diff_of(root), rule_map, root)
    threshold = (8, "if total > FREE_SHIPPING_MIN:")
    # the slow rule test runs in neither pass, so the passes agree on the threshold mutant
    assert threshold in survivors(run, "all")
    assert threshold in survivors(run, "rule")
    assert (12, "rate = EXPRESS_FEE") in survivors(run, "rule")
    assert (12, "rate = EXPRESS_FEE") not in survivors(run, "all")


# ---- rules about the engine itself ----


def _status_outside_mutineer(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "status", "--porcelain", "--ignored", "--untracked-files=all"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    keep = []
    for line in out.splitlines():
        path = line[3:]
        if path.startswith(("mutants/", ".mutineer/")) or path in ("mutants", ".mutineer"):
            continue
        keep.append(line)
    return keep


@pytest.mark.rule("ENGINE-001")
def test_run_writes_only_under_mutants(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    (root / ".gitignore").write_text(".venv/\n")  # no __pycache__/, no mutants/
    shop_copy.commit("gitignore without __pycache__")
    before = _status_outside_mutineer(root)
    assert before == []

    run = engine.run(diff_of(root), ship_rule_map, root)  # both passes and mutmut show
    assert by_run(run, "rule")
    names = [r.name for r in by_run(run, "rule") if r.status == S]
    engine.rerun(names, ship_rule_map, root)
    no_change = engine.run(diff_of(root, "agent-gap"), ship_rule_map, root)  # pytest baseline
    assert no_change.functions == [] and not no_change.baseline_failed

    assert _status_outside_mutineer(root) == before
    assert not list(root.rglob("__pycache__")) or all(
        "mutants" in p.relative_to(root).parts for p in root.rglob("__pycache__")
    )


STALE_TEST = """\
from shop.pricing import discount, loyalty_points


def test_stale_pins_everything():
    assert discount(101, True) == 90.9
    assert discount(100, True) == 100
    assert discount(150, False) == 150
    assert loyalty_points(0) == 0
    assert loyalty_points(1) == 0
    assert loyalty_points(25) == 2
"""


@pytest.mark.rule("ENGINE-002")
def test_stale_mutants_dir_from_another_branch(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    root = shop_copy.path
    shop_copy.checkout("agent")
    reference = engine.run(diff_of(root), ship_rule_map, root)
    shutil.rmtree(root / "mutants")

    # leave mutmut's cache from agent-gap, plus a stale test copy that would kill every
    # pricing mutant if it were run
    shop_copy.checkout("agent-gap")
    engine.run(diff_of(root), ship_rule_map, root)
    (root / "mutants/tests/test_zzz_stale.py").write_text(STALE_TEST)
    shop_copy.git("checkout", "-q", "-f", "agent")  # keeps the ignored mutants/
    assert (root / "mutants/src/shop/shipping.py.meta").is_file()

    run = engine.run(diff_of(root), ship_rule_map, root)
    assert summary(run) == summary(reference)
    assert not any(r.function == "shop.shipping.x_quote" for r in run.results)
    assert (2, "if member or total > 100:") in survivors(run, "all")
    assert all("stale" not in t for ts in run.tests_by_function.values() for t in ts)


# ---- rerun ----

THRESHOLD_TEST = """\
import pytest
from shop.shipping import quote


@pytest.mark.rule("SHIP-003")
def test_exactly_fifty_ships_free():
    assert quote(50) == 0
"""


def test_rerun_reports_only_requested_names(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    first = engine.run(diff_of(root), ship_rule_map, root)
    rule_survivors = {r.name: r.mutated for r in by_run(first, "rule") if r.status == S}
    assert len(rule_survivors) == 4

    shop_copy.write("tests/rules/test_threshold.py", THRESHOLD_TEST)
    unknown = "shop.shipping.x_nope__mutmut_1"
    again = engine.rerun([*rule_survivors, unknown], ship_rule_map, root)

    assert again.functions == [] and again.unmeasured == []
    assert not again.baseline_failed
    assert {r.name for r in again.results} == {*rule_survivors, unknown}
    assert all(r.run == "rule" for r in again.results)
    status = {rule_survivors.get(r.name, "unknown"): r.status for r in again.results}
    assert status == {
        "if total > FREE_SHIPPING_MIN:": K,
        "rate = _rate(None)": S,
        "rate = EXPRESS_FEE": S,
        "rate -= EXPRESS_FEE": S,
        "unknown": MutantStatus.NOT_CHECKED,
    }
    lines = {r.mutated: r.line for r in again.results if r.status == S}
    assert lines == {"rate = _rate(None)": 10, "rate = EXPRESS_FEE": 12, "rate -= EXPRESS_FEE": 12}


def test_rerun_with_failing_test(
    shop_copy: Any, engine: MutmutEngine, ship_rule_map: RuleMap, diff_of: DiffOf
) -> None:
    shop_copy.checkout("agent-gap")
    root = shop_copy.path
    first = engine.run(diff_of(root), ship_rule_map, root)
    names = [r.name for r in by_run(first, "rule") if r.status == S]
    shop_copy.write(
        "tests/rules/test_broken_rule.py",
        'import pytest\n\n\n@pytest.mark.rule("SHIP-003")\ndef test_broken():\n    assert 1 == 2\n',
    )
    again = engine.rerun(names, ship_rule_map, root)
    assert again.baseline_failed
    assert again.baseline_output and "test_broken" in again.baseline_output


# ---- ground truth: predicted functions == what mutmut generates ----

CORPUS = '''\
"""Module docstring."""
import enum
from functools import lru_cache

CONST = 1 + 1


def plain(x):
    return x + 1


# comment above
def commented(x):
    # inner comment
    return x - 1


async def coro(x):
    return x * 2


def gen(x):
    yield x + 1


def outer(x):
    def inner(y):
        return y * 2

    return inner(x) + 1


@lru_cache
def cached(x):
    return x + 3


def noop():
    pass


def returns_name(x):
    return x


class Box:
    size = 3 + 4

    def __init__(self, v):
        self.v = v + 1

    def method(self, x):
        return self.v + x

    @property
    def prop(self):
        return self.v * 2

    @staticmethod
    def stat(x):
        return x - 2

    @classmethod
    def clsm(cls, x):
        return cls(x + 5)

    def __setattr__(self, k, v):
        object.__setattr__(self, k, v + 0 if isinstance(v, int) else v)

    class Inner:
        def m(self):
            return 1 + 1


class Color(enum.Enum):
    RED = 1

    def _generate_next_value_(name, start, count, last):
        return count + 1

    def label(self):
        return self.name + "!"


if CONST > 1:

    def conditional(x):
        return x + 9
'''


def test_predicted_functions_match_what_mutmut_generates(
    git_repo: Any, engine: MutmutEngine, diff_of: DiffOf
) -> None:
    root = git_repo.path
    git_repo.write(
        "pyproject.toml",
        '[tool.mutmut]\nsource_paths = ["src/pkg"]\n\n'
        '[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    )
    git_repo.write("src/pkg/__init__.py", "")
    git_repo.write(
        "tests/test_plain.py",
        "from pkg.tricky import plain\n\n\ndef test_plain():\n    assert plain(1) == 2\n",
    )
    git_repo.write(".gitignore", "mutants/\n")
    git_repo.commit("base")
    git_repo.write("src/pkg/tricky.py", CORPUS)  # untracked: every line is added

    run = engine.run(diff_of(root), {}, root)
    predicted = {f.mutmut_name for f in run.functions}

    # independently: a plain full mutmut run, then the functions in its results file
    shutil.rmtree(root / "mutants")
    subprocess.run(
        [sys.executable, "-m", "mutineer.engine._launch", "{}", "run"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    meta = json.loads((root / "mutants/src/pkg/tricky.py.meta").read_text())
    actual = {k.partition("__mutmut_")[0] for k in meta["exit_code_by_key"]}

    assert predicted == actual
    assert predicted == {
        f"pkg.tricky.{n}"
        for n in (
            "x_plain",
            "x_commented",
            "x_coro",
            "x_gen",
            "x_outer",
            "xǁBoxǁ__init__",
            "xǁBoxǁmethod",
            "xǁBoxǁstat",
            "xǁBoxǁclsm",
            "xǁColorǁlabel",
        )
    }
    lines = CORPUS.splitlines()

    def reason_of(text: str) -> str:
        line = lines.index(text) + 1
        hits = [
            u.reason
            for u in run.unmeasured
            if u.line is not None and u.line <= line <= (u.end_line or u.line)
        ]
        assert len(hits) == 1, (text, hits)
        return hits[0]

    assert reason_of("CONST = 1 + 1") == "module_level"
    assert reason_of("    return x + 3") == "decorated"
    assert reason_of("        return self.v * 2") == "decorated"
    assert reason_of("            return 1 + 1") == "module_level"
    assert reason_of("        return x + 9") == "module_level"
    assert reason_of("    pass") == "no_mutants"
    assert reason_of("    return x") == "no_mutants"
    assert reason_of("        object.__setattr__(self, k, v + 0 if isinstance(v, int) else v)") == (
        "no_mutants"
    )
    assert reason_of("        return count + 1") == "no_mutants"
    assert all(u.line != 1 for u in run.unmeasured)  # the module docstring is ignored
    assert textwrap.dedent(CORPUS) == CORPUS
