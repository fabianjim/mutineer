"""How the launcher leaves out a test no session finds by its id or its parametrize index.

The ``execute_pytest`` wrapper (``_own_temp_dirs``) runs in-process here, with pytester
standing in for mutmut's ``PytestRunner.execute_pytest``: it runs the session and raises
mutmut's ``BadTestExecutionCommandsException`` on pytest's usage error, as mutmut does.
``test_p`` has three cases, while the case map lists two, so pytest finds no item by a
listed id and no session can find it by its index either.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mutmut.runners.harness import BadTestExecutionCommandsException, PytestRunner

from mutineer.engine import _launch

pytest_plugins = ["pytester"]

TESTS = """\
import pytest


@pytest.mark.parametrize("x", [1, 2, 3], ids=["now-1", "now-2", "now-3"])
def test_p(x):
    pass


def test_plain():
    pass


def test_failing():
    assert False
"""

TEST_P = "test_t.py::test_p"
LISTED = [f"{TEST_P}[then-1]", f"{TEST_P}[then-2]"]
PLAIN = "test_t.py::test_plain"
FAILING = "test_t.py::test_failing"
MUTANT = "pkg.m.x_f__mutmut_1"


class Sessions:
    """Each session the wrapper starts: the ids it was given and the tests that ran."""

    def __init__(self, pytester: pytest.Pytester) -> None:
        self.pytester = pytester
        self.given: list[list[str]] = []
        self.ran: list[list[str]] = []

    def execute_pytest(self, runner: Any, params: list[str], **kwargs: Any) -> int:
        self.given.append([p for p in params if "::" in p])
        result = self.pytester.inline_run("-p", "no:cacheprovider", *params, **kwargs)
        reports = result.getreports("pytest_runtest_logreport")
        self.ran.append([r.nodeid for r in reports if r.when == "call"])
        if result.ret == pytest.ExitCode.USAGE_ERROR:
            raise BadTestExecutionCommandsException(params)
        return int(result.ret)


@pytest.fixture
def root(tmp_path: Path) -> str:
    path = tmp_path / "launcher"
    path.mkdir()
    return str(path)


@pytest.fixture
def sessions(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Sessions:
    pytester.makepyfile(test_t=TESTS)
    cases = {TEST_P: {"items": 2, "cases": {nodeid: {"x": i} for i, nodeid in enumerate(LISTED)}}}
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    _, loaded = _launch._cases_argument([_launch.CASES, str(path)])
    monkeypatch.setattr(_launch, "_CASES", loaded)
    recorded = Sessions(pytester)
    monkeypatch.setattr(PytestRunner, "execute_pytest", recorded.execute_pytest)
    monkeypatch.setenv("MUTANT_UNDER_TEST", "")
    return recorded


def run(root: str, params: list[str], *, skip: bool) -> int:
    _launch._own_temp_dirs(root, skip=skip)
    return int(PytestRunner.execute_pytest(None, ["-q", *params]))  # type: ignore[arg-type]


def test_stop_ends_the_session_without_running_a_test(sessions: Sessions, root: str) -> None:
    assert run(root, [*LISTED, PLAIN], skip=False) == _launch.EXIT_STALE_IDS
    assert sessions.ran == [[]]
    assert set(_launch._stale_ids(root, _launch._UNMUTATED)) == {TEST_P}


def test_skip_runs_every_other_test_without_the_unrunnable_one(
    sessions: Sessions, root: str
) -> None:
    assert run(root, [*LISTED, PLAIN], skip=True) == 0
    assert sessions.given == [[*LISTED, PLAIN], [PLAIN]]
    assert sessions.ran == [[], [PLAIN]]
    assert _launch._stale_ids(root, _launch._UNMUTATED) == {TEST_P: LISTED}


def test_skip_returns_the_result_of_the_tests_left(sessions: Sessions, root: str) -> None:
    assert run(root, [*LISTED, FAILING], skip=True) == pytest.ExitCode.TESTS_FAILED
    assert sessions.ran[-1] == [FAILING]


def test_a_session_given_only_unrunnable_tests_runs_nothing_else(
    sessions: Sessions, root: str
) -> None:
    """Without a test id pytest would run the whole test selection."""
    assert run(root, LISTED, skip=True) == 0
    assert sessions.given == [LISTED]


def test_a_test_found_unrunnable_is_left_out_before_later_sessions_start(
    sessions: Sessions, root: str
) -> None:
    run(root, [*LISTED, PLAIN], skip=True)
    sessions.given.clear()
    assert run(root, [LISTED[0], PLAIN], skip=True) == 0
    assert sessions.given == [[PLAIN]]
    assert run(root, LISTED, skip=True) == 0
    assert sessions.given == [[PLAIN]]


@pytest.mark.parametrize("skip", [False, True], ids=["stop", "skip"])
def test_a_mutants_session_still_counts_as_a_kill(
    sessions: Sessions, root: str, monkeypatch: pytest.MonkeyPatch, skip: bool
) -> None:
    """The mutant may have changed the number of cases; the unmutated check tells. With
    skip, the session also runs again without the test, for when it can't tell."""
    monkeypatch.setenv("MUTANT_UNDER_TEST", MUTANT)
    assert run(root, [*LISTED, PLAIN], skip=skip) == 1
    assert _launch._stale_ids(root, _launch._MUTANT) == {TEST_P: LISTED}
    assert sessions.ran[-1] == ([PLAIN] if skip else [])


@pytest.mark.parametrize(
    ("tests", "unrunnable", "replaced"),
    [
        ([PLAIN], True, {MUTANT: 0}),
        ([FAILING], True, {MUTANT: 1}),
        ([PLAIN], False, {}),
    ],
    ids=["survives-without-it", "killed-by-the-rest", "the-mutant-changed-the-cases"],
)
def test_a_mutants_result_without_the_test_replaces_the_kill_when_the_cases_change_alone(
    sessions: Sessions,
    root: str,
    monkeypatch: pytest.MonkeyPatch,
    tests: list[str],
    unrunnable: bool,
    replaced: dict[str, int],
) -> None:
    monkeypatch.setenv("MUTANT_UNDER_TEST", MUTANT)
    run(root, [*LISTED, *tests], skip=True)
    if unrunnable:
        monkeypatch.setenv("MUTANT_UNDER_TEST", "")
        run(root, LISTED, skip=True)
    monkeypatch.chdir(root)
    _launch._publish_unrunnable(root)
    published = Path(root, "mutants", _launch.UNRUNNABLE_FILE)
    if not unrunnable:
        assert not published.exists()
        return
    assert json.loads(published.read_text(encoding="utf-8")) == {
        "tests": {TEST_P: LISTED},
        "exit_codes": replaced,
    }


def test_the_left_out_line_is_not_one_that_makes_the_agent_stop(
    sessions: Sessions, root: str, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from mutineer.reporters.agent import UNSUPPORTED

    run(root, [*LISTED, PLAIN], skip=True)
    capsys.readouterr()
    monkeypatch.chdir(root)
    _launch._publish_unrunnable(root)
    (line,) = capsys.readouterr().out.splitlines()
    assert line.startswith(f"{_launch.LEFT_OUT}: {TEST_P} (pytest found no {LISTED[0]})")
    assert not line.startswith(UNSUPPORTED)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        (["-x", f"{TEST_P}[1]", PLAIN], (["-x", PLAIN], False)),
        (["-x", f"{TEST_P}[1]", f"{TEST_P}[2]"], (["-x"], True)),
        (["-x", PLAIN], (["-x", PLAIN], False)),
        (["-x", "tests"], (["-x", "tests"], False)),
    ],
    ids=["some-left", "none-left", "none-to-leave-out", "no-ids-given"],
)
def test_leave_out(params: list[str], expected: tuple[list[str], bool]) -> None:
    assert _launch._leave_out(params, {TEST_P}) == expected
