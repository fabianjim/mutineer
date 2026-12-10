"""How the launcher tells a test whose parametrize ids changed since the listing.

``_changed_ids`` is pure; ``_collected_plugin`` runs in-process with pytester, without
mutmut.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mutineer.engine import _launch

pytest_plugins = ["pytester"]

COLLECTED = {
    "tests/test_t.py::test_p[now-2]",
    "tests/test_t.py::test_plain",
    "tests/test_t.py::TestC::test_m[a::c]",
}


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        # collected under another id: the test, named without its parametrize id
        (
            ["tests/test_t.py::test_p[now-1]"],
            [("tests/test_t.py::test_p", "tests/test_t.py::test_p[now-1]")],
        ),
        # an id holding "::" and "["
        (
            ["tests/test_t.py::TestC::test_m[a::b[x]]"],
            [("tests/test_t.py::TestC::test_m", "tests/test_t.py::TestC::test_m[a::b[x]]")],
        ),
        # the id was collected
        (["tests/test_t.py::test_p[now-2]"], []),
        # not parametrized
        (["tests/test_t.py::test_gone"], []),
        # parametrized, but the test has no collected item
        (["tests/test_t.py::test_other[1]"], []),
        # a prefix of a collected test's name is another test
        (["tests/test_t.py::test[1]"], []),
        # options and a bare file are not test ids, and don't hide a later one
        (
            ["-x", "--rootdir=.", "tests/test_t.py", "tests/test_t.py::test_p[now-1]"],
            [("tests/test_t.py::test_p", "tests/test_t.py::test_p[now-1]")],
        ),
    ],
)
def test_changed_ids(requested: list[str], expected: list[tuple[str, str]]) -> None:
    assert _launch._changed_ids(requested, COLLECTED) == expected


TESTS = """\
from pathlib import Path

import pytest


@pytest.mark.parametrize("x", [1, 2], ids=["now-1", "now-2"])
def test_p(x):
    pass


def test_plain():
    pass
"""


def test_collected_plugin_keeps_items_when_no_requested_id_matched(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(test_t=TESTS)
    collected = _launch._collected_plugin()
    result = pytester.inline_run(
        "-p", "no:cacheprovider", "test_t.py::test_p[now-3]", plugins=[collected]
    )
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert {"test_t.py::test_p[now-1]", "test_t.py::test_p[now-2]"} <= collected.nodeids
    assert _launch._changed_ids(["test_t.py::test_p[now-3]"], collected.nodeids) == [
        ("test_t.py::test_p", "test_t.py::test_p[now-3]")
    ]


def test_collected_plugin_keeps_every_item_of_a_full_session(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_t=TESTS)
    collected = _launch._collected_plugin()
    result = pytester.inline_run("-p", "no:cacheprovider", plugins=[collected])
    assert result.ret == pytest.ExitCode.OK
    assert {
        "test_t.py::test_p[now-1]",
        "test_t.py::test_p[now-2]",
        "test_t.py::test_plain",
    } <= collected.nodeids


RULE_TESTS = """\
from pathlib import Path

import pytest


@pytest.mark.rule("R-1")
@pytest.mark.parametrize("x", [1], ids=["now-1"])
def test_rule(x):
    pass


@pytest.mark.parametrize("x", [1], ids=["now-1"])
def test_impl(x):
    pass
"""


def test_collected_plugin_keeps_the_parametrized_rule_tests(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_t=RULE_TESTS)
    collected = _launch._collected_plugin()
    pytester.inline_run(
        "-p", "no:cacheprovider", "test_t.py::test_rule[now-2]", plugins=[collected]
    )
    assert collected.rule_tests == {"test_t.py::test_rule"}


def test_stale_ids_keeps_mutant_and_unmutated_sessions_apart(tmp_path: Path) -> None:
    (tmp_path / _launch._STALE_IDS_FILE).write_text(
        "mutant\tt.py::test_a\tt.py::test_a[2]\n"
        "unmutated\tt.py::test_b\tt.py::test_b[9]\n"
        "unmutated\tt.py::test_b\tt.py::test_b[1]\n"
        "mutant\tt.py::test_a\tt.py::test_a[2]\n",
        encoding="utf-8",
    )
    root = str(tmp_path)
    assert _launch._stale_ids(root, _launch._MUTANT) == {"t.py::test_a": ["t.py::test_a[2]"]}
    assert _launch._stale_ids(root, _launch._UNMUTATED) == {
        "t.py::test_b": ["t.py::test_b[1]", "t.py::test_b[9]"]
    }


def test_stale_ids_without_a_file_is_empty(tmp_path: Path) -> None:
    assert _launch._stale_ids(str(tmp_path), _launch._UNMUTATED) == {}
