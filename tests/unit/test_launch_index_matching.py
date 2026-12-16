"""How the launcher finds a test whose parametrize ids changed since the rule-map collection.

The rule-map collection's case map names each parametrized case by its node id and its
parametrize indices. ``_collected_plugin`` runs in-process with pytester, without mutmut,
as in every session mutmut starts: a requested id that is missing is found by its indices.
These tests run on every pytest version Mutineer supports (CI's lowest job), because
renaming writes pytest's private node id.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mutineer.engine import _launch

pytest_plugins = ["pytester"]

TESTS = """\
import pytest


@pytest.mark.parametrize("x", [1, 2], ids=["now-1", "now-2"])
def test_p(x, request):
    assert x == {"test_p[then-1]": 1, "test_p[then-2]": 2}[request.node.name]


class TestC:
    @pytest.mark.parametrize("x", [1, 2], ids=["now-1", "now-2"])
    def test_m(self, x, request):
        assert x == {"test_m[then-1]": 1, "test_m[then-2]": 2}[request.node.name]


def test_plain():
    pass
"""


def _cases(test: str, ids: list[str], argname: str = "x") -> dict[str, Any]:
    """The case map of one test, its cases in index order, as the pytest plugin writes it."""
    return {
        test: {
            "items": len(ids),
            "cases": {f"{test}[{i}]": {argname: n} for n, i in enumerate(ids)},
        }
    }


def _load(tmp_path: Path, cases: dict[str, Any]) -> _launch._Cases:
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases), encoding="utf-8")
    args, loaded = _launch._cases_argument(["-x", _launch.CASES, str(path), "t.py::t"])
    assert args == ["-x", "t.py::t"]
    assert loaded is not None
    return loaded


def _ran(result: Any) -> list[str]:
    return [r.nodeid for r in result.getreports("pytest_runtest_logreport") if r.when == "call"]


@pytest.mark.parametrize(
    "test", ["test_t.py::test_p", "test_t.py::TestC::test_m"], ids=["function", "method"]
)
def test_a_missing_id_finds_the_case_with_its_indices(
    pytester: pytest.Pytester, tmp_path: Path, test: str
) -> None:
    pytester.makepyfile(test_t=TESTS)
    collected = _launch._collected_plugin(_load(tmp_path, _cases(test, ["then-1", "then-2"])))
    result = pytester.inline_run("-p", "no:cacheprovider", f"{test}[then-2]", plugins=[collected])
    assert result.ret == pytest.ExitCode.OK
    assert _ran(result) == [f"{test}[then-2]"]
    assert {f"{test}[then-1]", f"{test}[then-2]"} <= collected.nodeids
    result.assertoutcome(passed=1)


SET_TESTS = """\
import pytest


@pytest.mark.parametrize("name", ["b", "a"])
def test_s(name, request):
    assert request.node.name == f"test_s[{name}]"
"""


def test_an_id_found_as_listed_keeps_its_case_whatever_its_index(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    """A test over a set lists its cases in another order in each process; its ids stay."""
    pytester.makepyfile(test_t=SET_TESTS)
    cases = _load(tmp_path, _cases("test_t.py::test_s", ["a", "b"], argname="name"))
    collected = _launch._collected_plugin(cases)
    result = pytester.inline_run(
        "-p",
        "no:cacheprovider",
        "test_t.py::test_s[a]",
        "test_t.py::test_s[b]",
        plugins=[collected],
    )
    assert result.ret == pytest.ExitCode.OK
    assert _ran(result) == ["test_t.py::test_s[a]", "test_t.py::test_s[b]"]


TAKEN_TESTS = """\
import pytest


@pytest.mark.parametrize("x", [1, 2], ids=["c", "a"])
def test_t(x, request):
    assert (request.node.name, x) in {("test_t[a]", 2), ("test_t[c]", 1)}
"""


def test_an_id_an_item_has_is_never_given_to_another(
    pytester: pytest.Pytester, tmp_path: Path
) -> None:
    pytester.makepyfile(test_t=TAKEN_TESTS)
    collected = _launch._collected_plugin(_load(tmp_path, _cases("test_t.py::test_t", ["a", "b"])))
    result = pytester.inline_run(
        "-p", "no:cacheprovider", "test_t.py::test_t[a]", plugins=[collected]
    )
    assert result.ret == pytest.ExitCode.OK
    assert collected.nodeids >= {"test_t.py::test_t[a]", "test_t.py::test_t[c]"}
    result.assertoutcome(passed=1)


def test_another_number_of_cases_finds_nothing(pytester: pytest.Pytester, tmp_path: Path) -> None:
    pytester.makepyfile(test_t=TESTS)
    cases = _load(tmp_path, _cases("test_t.py::test_p", ["then-1", "then-2", "then-3"]))
    collected = _launch._collected_plugin(cases)
    requested = "test_t.py::test_p[then-2]"
    result = pytester.inline_run("-p", "no:cacheprovider", requested, plugins=[collected])
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert _launch._changed_ids([requested], collected.nodeids) == [
        ("test_t.py::test_p", requested)
    ]


def test_a_full_session_reports_the_listed_ids(pytester: pytest.Pytester, tmp_path: Path) -> None:
    """mutmut's listing and stats run collect without requested ids; they get the listed
    ids too, so its test map names the tests as the rule map does."""
    pytester.makepyfile(test_t=TESTS)
    cases = _load(tmp_path, _cases("test_t.py::test_p", ["then-1", "then-2"]))
    result = pytester.inline_run(
        "-p",
        "no:cacheprovider",
        "-k",
        "not TestC and not test_plain",
        plugins=[_launch._collected_plugin(cases)],
    )
    assert result.ret == pytest.ExitCode.OK
    assert _ran(result) == ["test_t.py::test_p[then-1]", "test_t.py::test_p[then-2]"]


@pytest.mark.parametrize("content", ["not json", '{"t.py::t": {"cases": {}}}', "[]"])
def test_an_unreadable_case_map_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    path = tmp_path / "cases.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        _launch._cases_argument([_launch.CASES, str(path)])
    assert exc.value.code == _launch.EXIT_USAGE
    assert f"{_launch.CASES} could not be read" in capsys.readouterr().err
