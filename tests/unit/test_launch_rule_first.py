"""The launcher's rule-first pytest plugin, run in-process with pytester, without mutmut.

mutmut runs every mutant's tests with ``-x``, so these sessions do too.
"""

from __future__ import annotations

import os

import pytest

from mutineer.engine import _launch

pytest_plugins = ["pytester"]

TESTS = """\
import pytest


def test_impl_a():
    pass


@pytest.mark.rule("R-1")
def test_rule_fn():
    pass


@pytest.mark.parametrize("n", [1])  # a mark with args, but no rule mark
def test_impl_b(n):
    pass


@pytest.mark.rule()
def test_empty_mark():
    pass


@pytest.mark.rule("R-2")
class TestRuleClass:
    def test_in_class(self):
        pass
"""

MODULE_MARKED = """\
import pytest

pytestmark = pytest.mark.rule("R-3")


def test_module_marked():
    pass
"""


def _run(pytester: pytest.Pytester, *args: str) -> pytest.HookRecorder:
    return pytester.inline_run(
        "-x", "-p", "no:cacheprovider", *args, plugins=[_launch._rule_first_plugin()]
    )


def _started(rec: pytest.HookRecorder) -> list[str]:
    reports = rec.getreports("pytest_runtest_logreport")
    return [r.nodeid.split("::", 1)[1] for r in reports if r.when == "setup"]


def test_rule_tests_run_first_in_their_own_order(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_a=TESTS, test_b=MODULE_MARKED)
    rec = _run(pytester)
    assert rec.ret == 0
    assert _started(rec) == [
        "test_rule_fn",
        "TestRuleClass::test_in_class",
        "test_module_marked",
        "test_impl_a",
        "test_impl_b[1]",
        "test_empty_mark",  # an empty rule mark carries no id
    ]


def test_the_projects_own_reordering_comes_first(pytester: pytest.Pytester) -> None:
    pytester.makeconftest("def pytest_collection_modifyitems(items):\n    items.reverse()\n")
    pytester.makepyfile(test_a=TESTS, test_b=MODULE_MARKED)
    rec = _run(pytester)
    assert _started(rec) == [
        "test_module_marked",
        "TestRuleClass::test_in_class",
        "test_rule_fn",
        "test_empty_mark",
        "test_impl_b[1]",
        "test_impl_a",
    ]


def test_new_first_does_not_undo_the_rule_first_order(
    pytester: pytest.Pytester, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # --nf sorts new test files newest first after every plain reordering hook, and with
    # an empty cache, as each of mutmut's sessions has, every file is new
    pytester.makepyfile(test_rules=MODULE_MARKED, test_impl="def test_impl():\n    pass\n")
    os.utime(pytester.path / "test_rules.py", (1_000_000, 1_000_000))
    cache = tmp_path_factory.mktemp("cache")
    rec = pytester.inline_run(
        "-x", "--nf", "-o", f"cache_dir={cache}", plugins=[_launch._rule_first_plugin()]
    )
    assert rec.ret == 0
    assert _started(rec) == ["test_module_marked", "test_impl"]


FAILING = """\
import pytest


@pytest.fixture
def broken():
    raise RuntimeError("setup")


def test_impl():
    assert {impl}


@pytest.mark.rule("R-1")
def test_rule():
    assert {rule}


@pytest.mark.rule("R-1")
@pytest.mark.xfail(strict=False)
def test_rule_xfail():
    assert {xfail}


@pytest.mark.rule("R-1")
def test_rule_setup({fixture}):
    pass
"""


@pytest.mark.parametrize(
    ("impl", "rule", "xfail", "fixture", "code"),
    [
        (True, True, True, "tmp_path", 0),
        (False, False, True, "tmp_path", _launch.EXIT_RULE_KILLED),  # a rule test first
        (False, True, True, "tmp_path", 1),  # every rule test passed
        (True, False, True, "tmp_path", _launch.EXIT_RULE_KILLED),
        (False, True, True, "broken", _launch.EXIT_RULE_KILLED),  # a rule test's setup
        (False, True, False, "tmp_path", 1),  # an xfail isn't a failure
    ],
)
def test_exit_40_only_when_the_first_failure_is_a_rule_tests(
    pytester: pytest.Pytester, impl: bool, rule: bool, xfail: bool, fixture: str, code: int
) -> None:
    pytester.makepyfile(FAILING.format(impl=impl, rule=rule, xfail=xfail, fixture=fixture))
    rec = _run(pytester)
    assert rec.ret == code


def test_the_first_failure_decides_when_later_tests_fail_too(pytester: pytest.Pytester) -> None:
    # mutmut always passes -x; without it a later failure must not overwrite the first
    pytester.makepyfile(FAILING.format(impl=False, rule=False, xfail=True, fixture="tmp_path"))
    rec = pytester.inline_run("-p", "no:cacheprovider", plugins=[_launch._rule_first_plugin()])
    assert rec.ret == _launch.EXIT_RULE_KILLED


def test_other_exit_codes_pass_unchanged(pytester: pytest.Pytester) -> None:
    pytester.makepyfile('import pytest\n\n\n@pytest.mark.rule("R-1")\ndef test_x():\n    pass\n')
    assert _run(pytester, "-k", "nothing_matches").ret == pytest.ExitCode.NO_TESTS_COLLECTED


# ---- with ownership ----

OWNED = """\
import pytest


def test_impl():
    assert {impl}


@pytest.mark.rule("R-1")
def test_rule_other():
    assert {other}


@pytest.mark.rule("R-2")
def test_owner_b():
    assert {owner_b}


@pytest.mark.rule("R-2")
def test_owner_a():
    assert {owner_a}
"""

FUNCTION = "pkg.mod.x_f"


OWNERS = {
    FUNCTION: {"test_owned.py::test_owner_b": ["R-2"], "test_owned.py::test_owner_a": ["R-2"]}
}


def _run_owned(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, *, via: str, **asserts: bool
) -> pytest.HookRecorder:
    values = {"impl": True, "other": True, "owner_a": True, "owner_b": True, **asserts}
    pytester.makepyfile(test_owned=OWNED.format(**values))
    if via == "mutant":
        monkeypatch.setenv("MUTANT_UNDER_TEST", FUNCTION + "__mutmut_3")
        plugin = _launch._rule_first_plugin(owners=OWNERS)
    else:  # the unmutated check: no mutant, the function given
        monkeypatch.setenv("MUTANT_UNDER_TEST", "")
        plugin = _launch._rule_first_plugin(owners=OWNERS, function=FUNCTION)
    return pytester.inline_run("-x", "-p", "no:cacheprovider", plugins=[plugin])


@pytest.mark.parametrize("via", ["mutant", "check"])
def test_owning_tests_run_first_in_their_own_order(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    rec = _run_owned(pytester, monkeypatch, via=via)
    assert rec.ret == 0
    assert _started(rec) == ["test_owner_b", "test_owner_a", "test_impl", "test_rule_other"]


@pytest.mark.parametrize("via", ["mutant", "check"])
@pytest.mark.parametrize(
    ("asserts", "code"),
    [
        ({"owner_a": False}, _launch.EXIT_RULE_KILLED),  # an owning test failed first
        ({"other": False}, 1),  # a rule test that doesn't own the function
        ({"impl": False}, 1),
        ({"impl": False, "owner_b": False}, _launch.EXIT_RULE_KILLED),
    ],
)
def test_exit_40_only_when_an_owning_test_fails_first(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    via: str,
    asserts: dict[str, bool],
    code: int,
) -> None:
    rec = _run_owned(pytester, monkeypatch, via=via, **asserts)
    assert rec.ret == code


def test_a_function_without_owners_moves_nothing(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytester.makepyfile(test_owned=OWNED.format(impl=True, other=False, owner_a=True, owner_b=True))
    monkeypatch.setenv("MUTANT_UNDER_TEST", "pkg.mod.x_g__mutmut_1")
    plugin = _launch._rule_first_plugin(owners=OWNERS)
    rec = pytester.inline_run("-p", "no:cacheprovider", plugins=[plugin])
    assert rec.ret == 1  # a rule test failed first, but it owns nothing
    assert _started(rec) == ["test_impl", "test_rule_other", "test_owner_b", "test_owner_a"]
