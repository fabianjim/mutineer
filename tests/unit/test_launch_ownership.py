"""Seam ownership in the launcher, with real frames and real mutmut trampolines, without mutmut.

Each test writes a small package to ``tmp_path``: mutated modules are mutmut's own output
(``mutate_file_contents``), so every changed function runs through mutmut's trampoline and
its ``__mutmut_orig`` copy, as in a stats run. ``MUTANT_UNDER_TEST=stats`` makes the
trampolines call ``record_trampoline_hit``, replaced here by the launcher's hook around a
no-op (mutmut's own recording needs its config).
"""

from __future__ import annotations

import importlib
import itertools
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from mutmut.mutation import trampoline
from mutmut.mutation.file_mutation import mutate_file_contents

from mutineer.engine import _launch

_packages = itertools.count()


class Project:
    def __init__(self, root: Path, package: str) -> None:
        self.root, self.package = root, package
        (root / package).mkdir()
        (root / package / "__init__.py").write_text("")

    def write(self, module: str, source: str, *, mutated: bool = True) -> None:
        source = textwrap.dedent(source)
        if mutated:
            source = mutate_file_contents(f"{module}.py", source).code
        (self.root / self.package / f"{module}.py").write_text(source)

    def load(self, module: str) -> Any:
        return importlib.import_module(f"{self.package}.{module}")

    def name(self, module: str, function: str) -> str:
        """mutmut's mangled name: ``f`` or ``Class.method``."""
        cls, _, func = function.rpartition(".")
        key = f"xǁ{cls}ǁ{func}" if cls else f"x_{func}"
        return f"{self.package}.{module}.{key}"

    def seam(self, path: str) -> str:
        return f"{self.package}.{path}"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Project]:
    package = f"ownership_pkg_{next(_packages)}"
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("MUTANT_UNDER_TEST", _launch.MUTMUT_STATS)
    monkeypatch.setenv("MUTMUT_DEPENDENCY_DEPTH", "-1")
    yield Project(tmp_path, package)
    for name in list(sys.modules):
        if name == package or name.startswith(package + "."):
            del sys.modules[name]


class Recorder:
    def __init__(self, ownership: _launch._Ownership) -> None:
        self.ownership = ownership
        self.hits = 0

    def test(self, rules: list[str], body: Callable[[], Any], *, test: str = "t.py::t") -> None:
        self.ownership.start_test(test, rules)
        try:
            body()
        finally:
            self.ownership.end_test()

    def owned(self, name: str, test: str = "t.py::t") -> list[str]:
        return sorted(self.ownership.owners.get(name, {}).get(test, ()))


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, str]], Recorder]:
    def make(seams: dict[str, str]) -> Recorder:
        recorder = Recorder(_launch._Ownership(seams))

        def original(name: str, caller: str | None = None) -> None:
            # when Mutineer mutation-tests itself, the recorder's own functions hit too
            if not name.startswith("mutineer."):
                recorder.hits += 1

        hook = _launch._ownership_hook(original, recorder.ownership)
        monkeypatch.setattr(trampoline, "record_trampoline_hit", hook)
        return recorder

    return make


# a marshmallow-like shape: a base field, a seam subclass, and a helper
FIELDS = """
class Field:
    def __init__(self, x=1):
        self.x = x + 1
        self.setup()

    def setup(self):
        self.y = self.x + 1

    def deserialize(self, v):
        return self._deserialize(v) + 0

    def _deserialize(self, v):
        return v + 1

    @staticmethod
    def base_static(v):
        return (v, 1 + 1)

    @classmethod
    def base_class(cls, v):
        return v + 1

    def make_other(self):
        return Other(self.x + 1)


class Enum(Field):
    def __init__(self, x=1):
        super().__init__(x + 1)
        self.z = x + 1

    def _deserialize(self, v):
        return v * 2

    @staticmethod
    def own_static(v):
        return v + 1

    @property
    def doubled(self):
        return helper(2)


class Other:
    def __init__(self, x):
        self.x = x - 1


def helper(v):
    return v + 1
"""


# ---- function seams ----

API = """
from . import fields


def load(v):
    return fields.helper(v)
"""


def test_a_function_seam_owns_what_runs_beneath_it(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("api", API, mutated=False)
    fields, api = project.load("fields"), project.load("api")
    rec = record({"R": project.seam("api.load")})

    rec.test(["R"], lambda: api.load(1))
    rec.test(["R"], lambda: fields.helper(1), test="t.py::direct")

    helper = project.name("fields", "helper")
    assert rec.owned(helper) == ["R"]
    assert rec.owned(helper, "t.py::direct") == []


def test_a_re_exported_seam_resolves_to_its_defining_code(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("api", API, mutated=False)
    (project.root / project.package / "__init__.py").write_text("from .api import load\n")
    api = project.load("api")
    rec = record({"R": project.package + ".load"})

    rec.test(["R"], lambda: api.load(1))

    assert rec.owned(project.name("fields", "helper")) == ["R"]


INNER = """
def outer(v):
    return inner(v) + 1


def inner(v):
    return v + 1
"""


def test_a_seam_in_a_mutated_file_owns_itself_and_its_callees(
    project: Project, record: Any
) -> None:
    project.write("inner", INNER)
    mod = project.load("inner")
    rec = record({"R": project.seam("inner.outer")})

    rec.test(["R"], lambda: mod.outer(1))
    rec.test(["R"], lambda: mod.inner(1), test="t.py::direct")

    assert rec.owned(project.name("inner", "outer")) == ["R"]  # F's own frame
    assert rec.owned(project.name("inner", "inner")) == ["R"]  # beneath its __mutmut_orig
    assert rec.owned(project.name("inner", "inner"), "t.py::direct") == []


# ---- class seams ----


def test_a_class_seam_owns_its_methods_and_inherited_ones(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    fields = project.load("fields")
    enum, field = fields.Enum(), fields.Field()
    rec = record({"ENUM": project.seam("fields.Enum")})

    rec.test(["ENUM"], lambda: enum.deserialize(1))
    rec.test(["ENUM"], lambda: field.deserialize(1), test="t.py::field")

    assert rec.owned(project.name("fields", "Field.deserialize")) == ["ENUM"]  # inherited
    assert rec.owned(project.name("fields", "Enum._deserialize")) == ["ENUM"]
    assert rec.owned(project.name("fields", "Field.deserialize"), "t.py::field") == []
    assert rec.owned(project.name("fields", "Field._deserialize"), "t.py::field") == []


def test_a_constructor_on_a_seam_instance_passes_ownership_to_nothing(
    project: Project, record: Any
) -> None:
    project.write("fields", FIELDS)
    fields = project.load("fields")
    rec = record({"ENUM": project.seam("fields.Enum")})

    rec.test(["ENUM"], lambda: fields.Enum())

    assert rec.owned(project.name("fields", "Enum.__init__")) == ["ENUM"]  # its own lines
    assert rec.owned(project.name("fields", "Field.__init__")) == []  # super().__init__
    assert rec.owned(project.name("fields", "Field.setup")) == []  # self.setup() from it


def test_a_seam_method_owns_a_constructor_it_runs_on_another_object(
    project: Project, record: Any
) -> None:
    project.write("fields", FIELDS)
    fields = project.load("fields")
    enum = fields.Enum()
    rec = record({"ENUM": project.seam("fields.Enum")})

    rec.test(["ENUM"], lambda: enum.make_other())

    assert rec.owned(project.name("fields", "Other.__init__")) == ["ENUM"]


DATACLASS = """
import dataclasses


@dataclasses.dataclass
class Point:
    x: int

    def __post_init__(self):
        self.x = self.x + 1
        self.check()

    def check(self):
        return self.x + 1
"""


def test_a_dataclass_post_init_in_the_seam_body_owns_its_own_lines(
    project: Project, record: Any
) -> None:
    project.write("point", DATACLASS)
    point = project.load("point")
    rec = record({"P": project.seam("point.Point")})

    rec.test(["P"], lambda: point.Point(1))

    assert rec.owned(project.name("point", "Point.__post_init__")) == ["P"]
    assert rec.owned(project.name("point", "Point.check")) == []  # self.check() from it


def test_static_class_and_property_methods(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    fields = project.load("fields")
    enum = fields.Enum()
    rec = record({"ENUM": project.seam("fields.Enum")})

    rec.test(["ENUM"], lambda: fields.Enum.own_static(1), test="t.py::own_static")
    rec.test(["ENUM"], lambda: fields.Enum.base_static(enum), test="t.py::base_static")
    rec.test(["ENUM"], lambda: fields.Enum.base_class(1), test="t.py::base_class")
    rec.test(["ENUM"], lambda: enum.doubled, test="t.py::property")

    assert rec.owned(project.name("fields", "Enum.own_static"), "t.py::own_static") == ["ENUM"]
    # an inherited static method is not a seam frame, even with a seam instance as argument
    assert rec.owned(project.name("fields", "Field.base_static"), "t.py::base_static") == []
    assert rec.owned(project.name("fields", "Field.base_class"), "t.py::base_class") == ["ENUM"]
    assert rec.owned(project.name("fields", "helper"), "t.py::property") == ["ENUM"]


PROPS = """
from . import fields


class Box:
    @property
    def value(self):
        return fields.helper(1)

    def other(self):
        return fields.helper(2)
"""


def test_a_property_seam_resolves_to_its_accessors(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("props", PROPS, mutated=False)
    box = project.load("props").Box()
    rec = record({"R": project.seam("props.Box.value")})

    rec.test(["R"], lambda: box.value)
    rec.test(["R"], lambda: box.other(), test="t.py::other")

    assert rec.owned(project.name("fields", "helper")) == ["R"]
    assert rec.owned(project.name("fields", "helper"), "t.py::other") == []


# ---- seams that don't resolve, and hits outside tests ----


def test_an_unresolved_seam_falls_back_and_is_reported(project: Project, record: Any) -> None:
    project.write("fields", FIELDS + "\nLIMIT = 3\n")
    fields = project.load("fields")
    rec = record({"VAR": project.seam("fields.LIMIT"), "GONE": project.seam("fields.Enum.nope")})

    rec.test(["VAR", "GONE", "PLAIN"], lambda: fields.helper(1))

    helper = project.name("fields", "helper")
    assert rec.owned(helper) == []  # nothing is owned through a seam
    payload = rec.ownership.payload()
    assert payload["seams"]["VAR"] == {
        "reason": f"{project.seam('fields.LIMIT')} is a int, not a function, method, "
        "property or class",
        "final": True,
    }
    assert payload["seams"]["GONE"]["final"] is True
    merged = _launch._merge_owners(rec.ownership.seams, [payload], {helper: {"t.py::t"}})
    # unresolved and seamless rules own every function their tests cover, as before
    assert merged["owners"] == {helper: {"t.py::t": ["GONE", "PLAIN", "VAR"]}}
    assert set(merged["unresolved"]) == {"VAR", "GONE"}


def test_a_module_never_imported_owns_nothing_and_is_retried(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("api", API, mutated=False)
    fields = project.load("fields")
    rec = record({"R": project.seam("api.load")})

    rec.test(["R"], lambda: fields.helper(1), test="t.py::before")
    assert rec.ownership.state["R"].kind == "pending"
    api = project.load("api")  # the module is imported only now
    rec.test(["R"], lambda: api.load(1), test="t.py::after")

    helper = project.name("fields", "helper")
    assert rec.owned(helper, "t.py::before") == []
    assert rec.owned(helper, "t.py::after") == ["R"]


def test_a_seam_never_imported_anywhere_falls_back(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    fields = project.load("fields")
    rec = record({"R": project.seam("never.load")})

    rec.test(["R"], lambda: fields.helper(1))

    helper = project.name("fields", "helper")
    payload = rec.ownership.payload()
    assert payload["seams"]["R"]["final"] is False
    merged = _launch._merge_owners(rec.ownership.seams, [payload], {helper: {"t.py::t"}})
    assert merged["owners"] == {helper: {"t.py::t": ["R"]}}
    assert list(merged["unresolved"]) == ["R"]


def test_a_seam_resolved_in_another_child_is_resolved(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("api", API, mutated=False)
    fields = project.load("fields")
    helper = project.name("fields", "helper")
    pending = record({"R": project.seam("api.load")})
    pending.test(["R"], lambda: fields.helper(1), test="t.py::a")
    first = pending.ownership.payload()
    api = project.load("api")
    resolved = record({"R": project.seam("api.load")})
    resolved.test(["R"], lambda: api.load(1), test="t.py::b")
    second = resolved.ownership.payload()

    merged = _launch._merge_owners(
        {"R": project.seam("api.load")}, [first, second], {helper: {"t.py::a", "t.py::b"}}
    )
    assert merged == {"owners": {helper: {"t.py::b": ["R"]}}, "unresolved": {}}


def test_an_import_time_hit_owns_nothing(project: Project, record: Any) -> None:
    project.write("fields", FIELDS)
    project.write("api", API, mutated=False)
    rec = record({"R": project.seam("api.load")})
    project.write("boot", "from . import api\n\nVALUE = api.load(1)\n", mutated=False)

    project.load("boot")  # no current test

    assert rec.hits == 1
    assert rec.ownership.owners == {}


# ---- generators and cost ----

GEN = """
from . import fields


def pump():
    yield
    fields.helper(1)
    yield
    fields.inner_two(1)
    yield


def from_seam(gen):
    next(gen)


def plain(gen):
    next(gen)
"""

TWO = """
def helper(v):
    return v + 1


def inner_two(v):
    return v + 2
"""


def test_a_generator_resumed_under_different_callers(project: Project, record: Any) -> None:
    project.write("fields", TWO)
    project.write("gen", GEN, mutated=False)
    gen_mod = project.load("gen")
    rec = record({"R": project.seam("gen.from_seam")})

    def body() -> None:
        gen = gen_mod.pump()
        next(gen)
        gen_mod.from_seam(gen)  # runs helper beneath the seam
        gen_mod.plain(gen)  # runs inner_two beneath plain: the same generator frame

    rec.test(["R"], body)

    assert rec.owned(project.name("fields", "helper")) == ["R"]
    assert rec.owned(project.name("fields", "inner_two")) == []


RECURSIVE = """
def count(n):
    if n == 0:
        return 0
    return count(n - 1) + 1
"""

DEEP = """
def deep(n, then):
    if n == 0:
        return then()
    return deep(n - 1, then)
"""


def test_a_hot_recursive_function_walks_a_bounded_number_of_frames(
    project: Project, record: Any
) -> None:
    project.write("rec", RECURSIVE)
    project.write("deep", DEEP, mutated=False)
    project.write("fields", FIELDS)
    rec_mod, deep = project.load("rec"), project.load("deep")
    # a seam that is never on the stack: no early exit ever stops the walk
    rec = record({"ENUM": project.seam("fields.Enum")})
    project.load("fields")

    def body() -> None:
        for _ in range(1000):
            rec_mod.count(99)  # 100 hits each

    rec.test(["ENUM"], lambda: deep.deep(200, body))

    assert rec.hits == 100_000
    assert rec.owned(project.name("rec", "count")) == []
    # about 4 per hit (trampoline, wrapper, caller, a cached frame); the deep stack is
    # walked again only when the cache starts over
    assert rec.ownership.frames_walked / rec.hits < 6


def test_owned_hits_exit_early(project: Project, record: Any) -> None:
    project.write("rec", RECURSIVE)
    project.write(
        "caller", "from . import rec\n\n\ndef run():\n    return rec.count(50)\n", mutated=False
    )
    caller = project.load("caller")
    rec = record({"R": project.seam("caller.run")})

    rec.test(["R"], caller.run)

    assert rec.owned(project.name("rec", "count")) == ["R"]
    assert rec.ownership.frames_walked < 20  # only the first of the 51 hits walked


# ---- launcher arguments ----


def test_the_owners_argument_is_stripped() -> None:
    args, seams = _launch._owners_argument(
        ["--max-children", "2", _launch.OWNERS, '{"seams": {"R": "a.b"}}', "x__mutmut_*"]
    )
    assert args == ["--max-children", "2", "x__mutmut_*"]
    assert seams == {"R": "a.b"}
    assert _launch._owners_argument(["x"]) == (["x"], None)


@pytest.mark.parametrize("value", ["not json", '{"seams": ["a"]}', '{"seams": {"R": 1}}'])
def test_a_bad_owners_argument_is_a_usage_error(value: str) -> None:
    with pytest.raises(SystemExit) as exc:
        _launch._owners_argument([_launch.OWNERS, value])
    assert exc.value.code == _launch.EXIT_USAGE


def test_the_recorder_never_records_its_own_hits() -> None:
    # when Mutineer mutation-tests this module, the recorder's own code is trampolined:
    # recording a hit makes another hit, which must get mutmut's recording only
    recorded: list[str] = []
    owned: list[str] = []

    class Recorder:
        test = "t.py::test"
        wanted = True

        def hit(self, name: str, frame: Any) -> None:
            owned.append(name)
            hook("mutineer.engine._launch.x_inner")

    hook = _launch._ownership_hook(
        lambda name, caller=None: recorded.append(name),
        Recorder(),  # type: ignore[arg-type]
    )
    hook("pkg.x_f")
    hook("pkg.x_g")

    assert owned == ["pkg.x_f", "pkg.x_g"]
    assert recorded == [
        "pkg.x_f",
        "mutineer.engine._launch.x_inner",
        "pkg.x_g",
        "mutineer.engine._launch.x_inner",
    ]
