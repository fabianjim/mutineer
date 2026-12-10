"""Run mutmut with an in-memory config override. The only module that touches mutmut internals.

Usage (always with the project root as the working directory)::

    python -m mutineer.engine._launch '<json overrides>' run [--mutineer-rule-first
        [--mutineer-owners '{"seams": {"RULE-ID": "dotted.path", ...}}']] GLOB ...
    python -m mutineer.engine._launch '<json overrides>' show NAME [NAME ...]
    python -m mutineer.engine._launch '<json overrides>' mutineer-config
    python -m mutineer.engine._launch '<json overrides>' mutineer-functions FILE [FILE ...]

``run`` and ``show`` are mutmut's own commands. The overrides replace fields of mutmut's
config dataclass with ``dataclasses.replace`` before ``mutmut.__main__`` is imported, so the
user's ``pyproject.toml`` is never edited. ``show`` accepts
several names and prints a ``RECORD_SEP`` + name line before each mutant's output.

``run`` scopes mutmut's forced-fail run to the tests that cover the requested functions
(mutmut's own lookup never matches the per-function globs, so it runs the whole selection),
and skips it when there are none: no mutant would run. It starts with the fastest covering
test; if the covering tests don't fail, it falls back to mutmut's unscoped run. Under
``fork`` it runs in a forked child, as under ``forkserver``. mutmut's clean-test run is
always skipped: it only checks an exit code, and it always passes when stats did, because
no test ever runs in the process the mutants start from.

``run`` also splits mutmut's full stats run: the selected tests are listed in a child,
sorted and dealt round-robin into ``min(max_children, STATS_CHILDREN, tests)`` chunks, each a
stats run in its own concurrent child, merged as mutmut merges its single child's result. A
collection error in the listing makes the stats run fail, as one in the stats run itself
does. Under ``forkserver``, one chunk or fewer, or an incremental stats run, is mutmut's own
run. Under ``fork`` the listing and the stats run always run in forked children, even as
one chunk, so the launcher, which every mutant forks from, never runs a pytest session: a
test that passes only once per process then passes in each mutant, as under
``forkserver``, and every session is the first in its process. That matters because pytest
stores the ids it makes for ``parametrize(..., ids=...)`` on the mark, already escaped, and
escapes them again in each later session in the same process (``\\u03bc`` becomes
``\\\\u03bc``): a listing in the launcher (mutmut's own ``fork`` path) gives ids no forked
session finds. Under ``fork`` the listing child's and the stats children's pytest output is
printed when one fails, with a line naming the exit code of a child that sent no result.
When a split stats run fails because a child reported failing tests, the launcher adds that
a test may depend on another having run first in the same process (test pollution), which
Mutineer doesn't support. Two such tests dealt into the same child pass; the check below
catches that.

``run --mutineer-rule-first`` (the launcher strips the flag before mutmut reads
``sys.argv``; a launcher argument, not an environment variable, which would leak into the
processes the project's tests start) runs rule tests first in every pytest session but the
stats run: each session's items are stably partitioned, rule tests (at least one id in any
``rule`` mark on the function, class or module) first, after the project's own reordering.
mutmut runs a mutant's tests with ``-x``, so the first failing test says which tests kill
it: a session whose first failed report is a rule test's exits ``EXIT_RULE_KILLED`` (40)
instead of 1, so one pass tells "killed by a rule test" (40) from "killed only by
another test" (1). The stats run, and so the test map, is untouched.

``run --mutineer-owners '<json>'`` (needs ``--mutineer-rule-first``; stripped the same way)
records seam ownership in the stats run. A rule test owns changed function F for rule R
when R's seam frame is on the call stack as F's trampoline is entered, F's own frame
included. The launcher replaces mutmut's ``record_trampoline_hit``: after mutmut's own
recording it walks the stack from the trampoline frame up to the first ``_pytest`` or
``pluggy`` frame, only when the current test (from a ``pytest_runtest_protocol``
hookwrapper added to stats sessions) has a seamed rule, and not once (F, test) is owned by
all of them. A function or method seam (resolved with ``inspect.getattr_static``, never
importing) is its code, the codes on its ``__wrapped__`` chain but mutmut's trampoline
wrapper, and its ``__mutmut_orig`` copy in a mutated file. A class seam's frames are the
methods defined in its body (static and class methods too), and the methods whose first
argument's MRO holds both the seam and the method's class (inherited methods count,
inherited static methods don't). Constructors (``__init__``, ``__new__``,
``__post_init__``) are never seam frames, and an ``__init__`` or ``__post_init__`` running
on an object cancels the seam frames beneath it on that same object; one defined in the
seam's body owns its own lines (F's ``self`` is the trampoline's ``args[0]``). A seam whose
module isn't imported yet owns nothing for that hit and is tried again; one that resolves
to anything else is unresolved and falls back to today's ownership (every function its
tests cover), as rules without a seam do; hits outside a test own nothing. Classification
is cached per code object, and summaries per frame (holding the frame, never a generator's
or coroutine's, cleared after each test, bounded). Each stats child sends its ownership
under a key of its payload, popped before ``StatsResult.from_dict``; under ``forkserver``
the stats run is then always split, even as one chunk. The launcher merges it, adds the
seamless and unresolved rules from the merged test map, writes
``mutants/mutineer-owners.json`` (``{"owners": {function: {test: [rule ids]}},
"unresolved": {rule: reason}}``) and keeps it in a global that every mutant process
inherits. The rule-first plugin then moves the tests owning the mutant's function
(``MUTANT_UNDER_TEST``) first, and exits 40 only when an owning test fails first.

``run`` checks, after a normal end of mutmut's mutant loop, the functions none of whose
mutants survived: their covering tests run unmutated, in the order their mutants got them
(rule tests first with ``--mutineer-rule-first``, the owning tests with
``--mutineer-owners``; 40 is a failure),
each distinct list in its own forked child (at most ``max_workers`` at a time). Test
pollution hidden in one stats child kills every mutant of a function falsely, because each
mutant runs only its function's tests in a fresh process; a function with a survivor
can't be affected. A failing check prints its pytest output and a ``POLLUTED_KILLS`` line
naming the function and its tests, and the launcher exits 1: a failing baseline. A check
that crashed prints its output and a line naming its exit code, and the launcher exits 1
without ``POLLUTED_KILLS``: an error.

``run`` names a test whose parametrize ids change between collections (built at import
from the time, randomness or a counter). The tests are listed once, and every later session
(stats children, forced fail, mutants, unmutated checks) imports the test module again and
selects them by the listed id, so pytest finds none and ends with its usage error (4),
which mutmut raises as ``BadTestExecutionCommandsException``. The ``execute_pytest``
wrapper keeps every node each session collected (``_collected_plugin``); when a session
ends that way and a requested parametrized id is missing while its test was collected
under other ids, it appends the test to a file under its temp dir instead of raising, so a
mutant isn't killed falsely or left to time out. A session without a mutant returns
``EXIT_STALE_IDS`` (41, unused by mutmut and pytest). A mutant's session can't tell ids
that change on every import from ids its mutant changed (a parametrize value computed by
the mutated code), so it returns a kill: ``EXIT_RULE_KILLED`` when the rule-first plugin
would run such a test first (``_owns_stale``), else 1. The unmutated check reruns those ids
without a mutant to tell the two apart. Once mutmut is done, whatever else failed, the
launcher prints a ``STALE_IDS`` line per test whose ids changed in a session without a
mutant, skips or ends the unmutated check, and exits 1: a failing baseline.

``run`` gives every pytest session mutmut starts its own basetemp. Sessions run
concurrently (mutants, split stats children, and the forced-fail, listing and warm-up runs
beside them, then the unmutated checks), and on pytest's shared default root two that
finish together
can crash in its cleanup (``FileNotFoundError`` unlinking a dead ``pytest-current``); the
crash becomes a false kill under ``fork`` or a false timeout under ``forkserver``. The
launcher makes one ``mutineer-pytest-*`` dir in the system temp dir (never under
``mutants/``, which pytest collects from) and wraps ``PytestRunner.execute_pytest`` to add a
plugin whose ``tryfirst`` ``pytest_configure`` sets an unset ``--basetemp`` to a new dir
under it, in the process that calls ``pytest.main``. A ``--basetemp`` the project sets (in
``pytest_add_cli_args``, ``addopts`` or ``PYTEST_ADDOPTS``) is kept, shared or not. The
same wrapper gives each session a new, empty pytest cache dir under it
(``pytest_sessions.cache_args``, which says why), so mutmut's sessions keep the cache plugin
without one session's cache changing what a later one runs. The launcher removes its dir
when ``run`` ends, also on failure, only in its own process.

The two ``mutineer-*`` commands print one ``MARKER`` line holding JSON:

- ``mutineer-config``: the resolved config fields the engine needs, and mutmut's version;
- ``mutineer-functions``: for each file, the mangled function names mutmut generates at
  least one mutant for.

Private mutmut names used: ``mutmut.configuration._load_config``, ``._config``,
``mutmut.mutation.file_mutation.mutate_file_contents``, ``run_clean_tests`` on
``mutmut.workers.isolation.ForkServerRunner`` and ``.ForkRunner`` (replaced),
``ForkRunner.run_forced_fail`` (replaced), its ``.test_runner``, and
``mutmut.workers.isolation.run_in_fork``; ``mutmut.__main__.tests_for_mutant_names``
(replaced), ``mutmut.runners.harness.PytestRunner.run_forced_fail`` (replaced) and
``.run_tests``, and ``mutmut.state.state()`` with its ``tests_by_mangled_function_name`` and
``duration_by_test`` (read); ``collect_stats`` on ``ForkServerRunner`` and ``ForkRunner``
(replaced), their ``.list_all_tests`` and ``.max_workers``, ``ForkServerRunner``'s
``.test_runner_class`` and ``.test_runner_args``,
``mutmut.runners.harness.CollectTestsFailedException`` and
``.BadTestExecutionCommandsException``, ``PytestRunner.run_stats``,
``mutmut.models.results.StatsResult``, and ``state()``'s ``function_dependencies`` and
``stats_time`` (merged);
``mutmut.runners.harness.PytestRunner.execute_pytest`` (replaced);
``mutmut.__main__._register_mutant_result`` and ``startup`` and ``stop_all_workers`` on
``ForkServerRunner`` and ``ForkRunner`` (wrapped), ``MutantResult``'s ``mutant_name`` and
``exit_code``, ``mutmut.utils.format_utils.mangled_name_from_mutant_name``,
``mutmut.mutation.trampoline.set_mutant_under_test``, and ``ForkRunner.test_runner``,
``ForkServerRunner.test_runner_class`` and ``.test_runner_args``, and ``.max_workers`` on
both, for the unmutated check. Rule-first relies on: the ``MUTANT_UNDER_TEST``
environment variable and its ``"stats"`` value in the stats run (mutmut's
``set_mutant_under_test`` mirrors its name into the environment); raw pytest exit codes
passing unchanged through ``ForkRunner.submit`` (``os._exit(result)``),
``ForkServerRunner._forkserver_main`` (``os._exit(exit_code)``) and
``_register_mutant_result`` into ``.meta``'s ``exit_code_by_key``;
``mutmut.stats.status_by_exit_code`` tolerating an unknown code (a ``defaultdict``); and 40
and 41 being unused by mutmut (33-37, 24, -24, 152, 255, -9, -11) and pytest (0-5). Checked on
mutmut 3.8.1 and main @ 2c034f2. Ownership relies on, checked on mutmut 3.8.1, 3.10.0 and
main @ 7b16732: (1) ``mutmut.mutation.trampoline.record_trampoline_hit(name, caller=None)``,
a module global the trampoline looks up on each call, replaced; (2) the trampoline frame
being ``sys._getframe(1)`` of it, with a local ``args`` holding the positional arguments,
``self``/``cls`` included; (3) the ``__mutmut_orig`` copies,
``mutmut.mutation.trampoline_templates.mangle_function_name`` and ``CLASS_NAME_SEPARATOR =
"ǁ"``; (4) ``functools.wraps`` on the trampoline wrapper (``__wrapped__``); (5)
``runner.startup()`` running after the stats run in ``mutmut.__main__._run``; (6)
``item.nodeid`` with the ``mutants/`` prefix stripped being mutmut's test id. Exit codes
``EXIT_VERSION`` and ``EXIT_CONFIG`` mean mutmut is out of range or has no usable
``source_paths``; the reason is on stderr.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

# bound here: _forget_mutineer drops mutineer's modules before mutmut is imported
from mutineer.pytest_sessions import cache_args

SUPPORTED = ((3, 8), (3, 9))
"""mutmut versions this launcher knows: ``>=3.8,<3.9``."""
MARKER = "@@mutineer "
RECORD_SEP = "\x1e"
EXIT_VERSION = 90
EXIT_CONFIG = 91
EXIT_USAGE = 92
STATS_CHILDREN = 4
"""Most concurrent children for mutmut's stats run; more bought nothing."""
RULE_FIRST = "--mutineer-rule-first"
"""The launcher argument of ``run`` that turns rule-first on; mutmut never sees it."""
OWNERS = "--mutineer-owners"
"""The launcher argument of ``run`` (with a JSON value) that turns ownership on."""
OWNERS_FILE = "mutineer-owners.json"
"""Under ``mutants/``: which tests own which function, for which rules."""
_OWNERS_KEY = "mutineer_owners"
"""The key a stats child's payload carries its ownership under."""
MUTMUT_STATS = "stats"
"""mutmut's ``MUTANT_UNDER_TEST`` value for its stats run (``set_mutant_under_test``)."""
EXIT_RULE_KILLED = 40
"""A rule-first session whose first failed report is a rule test's; unused by mutmut and pytest."""
TEST_POLLUTION = (
    "mutineer: the stats run was split over processes; a test may depend on another test "
    "having run first in the same process (test pollution), which Mutineer doesn't support"
)
POLLUTED_KILLS = (
    "mutineer: every mutant was killed, but the covering tests also fail without a mutant"
)
"""The fixed start of the line naming a function whose unmutated check failed."""
EXIT_STALE_IDS = 41
"""A session that found no test by a listed id whose parametrize ids changed since; unused
by mutmut and pytest."""
STALE_IDS = "mutineer: a test's parametrize ids change between collections"
"""The fixed start of the line naming a test whose parametrize ids changed since the listing."""
_STALE_IDS_FILE = "stale-ids"
"""Under the launcher's temp dir: a ``kind<TAB>test<TAB>missing id`` line per missing id."""
_MUTANT = "mutant"
"""The kind of a line from a mutant's session: its mutant may have changed the ids."""
_UNMUTATED = "unmutated"
"""The kind of a line from a session without a mutant: the ids change on their own."""
_GLOB_SUFFIX = "__mutmut_*"

_OWNERSHIP: _Ownership | None = None
"""With ``--mutineer-owners``: what each stats child records (each has its own copy)."""
_OWNERS: dict[str, dict[str, list[str]]] | None = None
"""With ``--mutineer-owners``: the merged ownership, set before mutmut starts its mutant runner,
so every mutant process inherits it."""
_CHECK_FUNCTION: str | None = None
"""The function an unmutated check runs for, set in its forked child."""


def version_ok(version: str) -> bool:
    try:
        major, minor = (int(p) for p in version.split(".")[:2])
    except ValueError:
        return False
    return SUPPORTED[0] <= (major, minor) < SUPPORTED[1]


def _fail(code: int, message: str) -> None:
    print(f"mutineer: {message}", file=sys.stderr)
    raise SystemExit(code)


def _check_version() -> str:
    try:
        version = metadata.version("mutmut")
    except metadata.PackageNotFoundError:
        _fail(EXIT_VERSION, "mutmut is not installed; install mutmut>=3.8,<3.9 in this environment")
        raise  # unreachable
    if not version_ok(version):
        _fail(EXIT_VERSION, f"mutmut {version} is not supported; install mutmut>=3.8,<3.9")
    return version


def _apply_overrides(overrides: dict[str, Any]) -> Any:
    import mutmut.configuration as mc

    try:
        cfg = mc._load_config()
    except FileNotFoundError as exc:
        _fail(EXIT_CONFIG, f"{exc} (set source_paths in [tool.mutmut])")
    except ValueError as exc:
        _fail(EXIT_CONFIG, f"invalid [tool.mutmut] config: {exc}")
    for path in cfg.source_paths:
        if not Path(path).exists():
            _fail(EXIT_CONFIG, f"mutmut source path '{path}' does not exist; fix [tool.mutmut]")
    fields = {f.name for f in dataclasses.fields(cfg)}
    unknown = sorted(set(overrides) - fields)
    if unknown:
        _fail(EXIT_USAGE, f"unknown mutmut config override(s): {unknown}")
    cfg = dataclasses.replace(cfg, **overrides)
    mc._config = cfg
    return cfg


def _print_config(cfg: Any, version: str) -> None:
    out = {
        "version": version,
        "source_paths": [Path(p).as_posix() for p in cfg.source_paths],
        "do_not_mutate": list(cfg.do_not_mutate),
        "also_copy": [Path(p).as_posix() for p in cfg.also_copy],
        "pytest_add_cli_args": list(cfg.pytest_add_cli_args),
        "pytest_add_cli_args_test_selection": list(cfg.pytest_add_cli_args_test_selection),
    }
    print(MARKER + json.dumps(out))


def _print_functions(files: list[str]) -> None:
    from mutmut.mutation.file_mutation import mutate_file_contents

    out: dict[str, list[str]] = {}
    for name in files:
        try:
            source = Path(name).read_text(encoding="utf-8")
            mutated = mutate_file_contents(name, source)
        except Exception:  # unparsable: mutmut copies such files unmutated
            out[name] = []
            continue
        out[name] = sorted({m.partition("__mutmut_")[0] for m in mutated.mutant_names})
    print(MARKER + json.dumps(out))


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        _fail(EXIT_USAGE, "usage: _launch '<json overrides>' <mutmut args>")
    try:
        overrides = json.loads(argv[0])
    except json.JSONDecodeError as exc:
        _fail(EXIT_USAGE, f"overrides are not JSON: {exc}")
    if not isinstance(overrides, dict):
        _fail(EXIT_USAGE, "overrides must be a JSON object")
    version = _check_version()
    cfg = _apply_overrides(overrides)
    command, args = argv[1], argv[2:]

    if command == "mutineer-config":
        _print_config(cfg, version)
        return
    if command == "mutineer-functions":
        _print_functions(args)
        return

    _forget_mutineer()
    from mutmut.__main__ import cli  # imported after the override on purpose

    if command == "show":
        for name in args:
            print(RECORD_SEP + name, flush=True)
            try:
                cli.main(["show", name], prog_name="mutmut", standalone_mode=False)
            except Exception as exc:  # unknown name: report it, keep going
                print(f"!error: {type(exc).__name__}: {exc}")
            sys.stdout.flush()
        return

    if command != "run":
        sys.argv = ["mutmut", command, *args]
        cli()
        return
    rule_first = RULE_FIRST in args
    args = [a for a in args if a != RULE_FIRST]
    args, seams = _owners_argument(args)
    if seams is not None:
        if not rule_first:
            _fail(EXIT_USAGE, f"{OWNERS} needs {RULE_FIRST}")
        _record_ownership(seams)
    _scope_baseline_runs()
    _split_stats_run()
    check_full_kills = _watch_full_kills()
    sys.argv = ["mutmut", command, *args]
    temp_root = tempfile.mkdtemp(prefix="mutineer-pytest-")
    owner = os.getpid()
    try:
        _own_temp_dirs(temp_root, rule_first=rule_first)
        failure: SystemExit | None = None
        try:
            cli()
        except SystemExit as exc:
            # click ends a normal run with SystemExit(0); anything else is mutmut failing,
            # or a forked child that escaped
            if os.getpid() != owner:
                raise
            if exc.code not in (0, None):
                failure = exc
        sys.stdout.flush()
        code = 0
        if failure is None and not _stale_ids(temp_root, _UNMUTATED):
            # its sessions need temp_root; it reruns, without a mutant, the ids pytest found
            # no test by under one, so ids that change on their own are reported below
            under_mutant = _stale_ids(temp_root, _MUTANT)
            code = check_full_kills(sorted({i for ids in under_mutant.values() for i in ids}))
        # whatever else failed: a test mutmut couldn't select explains it
        if _report_stale_ids(temp_root):
            code = 1
        elif failure is not None:
            raise failure
    finally:
        # forked children leave through os._exit; one that escaped with an exception must
        # not remove the dir its siblings still use
        if os.getpid() == owner:
            shutil.rmtree(temp_root, ignore_errors=True)
    if code:
        raise SystemExit(code)


def _owners_argument(args: list[str]) -> tuple[list[str], dict[str, str] | None]:
    """Strip ``--mutineer-owners '<json>'`` from ``args``; return the rest and its seams."""
    if OWNERS not in args:
        return args, None
    i = args.index(OWNERS)
    if i + 1 >= len(args):
        _fail(EXIT_USAGE, f"{OWNERS} needs a JSON value")
    try:
        value = json.loads(args[i + 1])
    except json.JSONDecodeError as exc:
        _fail(EXIT_USAGE, f"{OWNERS} is not JSON: {exc}")
    seams = value.get("seams") if isinstance(value, dict) else None
    if not isinstance(seams, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in seams.items()
    ):
        _fail(EXIT_USAGE, f'{OWNERS} must be {{"seams": {{"RULE-ID": "dotted.path", ...}}}}')
    return args[:i] + args[i + 2 :], dict(seams)  # type: ignore[arg-type]


def _record_ownership(seams: dict[str, str]) -> None:
    """Record seam ownership in the stats run: wrap mutmut's ``record_trampoline_hit``.

    The trampoline looks the name up in its module's globals on every call, so replacing
    the global reaches every mutated function. The current test comes from
    ``_ownership_plugin``, which ``_own_temp_dirs`` adds to stats sessions.
    """
    global _OWNERSHIP
    from mutmut.mutation import trampoline

    _OWNERSHIP = _Ownership(seams)
    original = trampoline.record_trampoline_hit  # type: ignore[attr-defined]
    trampoline.record_trampoline_hit = _ownership_hook(original, _OWNERSHIP)  # type: ignore[attr-defined]


def _publish_owners(payloads: list[dict[str, Any]]) -> None:
    """Merge the stats children's ownership, keep it for the mutants and write the owners file."""
    global _OWNERS
    from mutmut.state import state

    assert _OWNERSHIP is not None
    content = _merge_owners(
        _OWNERSHIP.seams, payloads, dict(state().tests_by_mangled_function_name)
    )
    _OWNERS = content["owners"]
    path = Path("mutants") / OWNERS_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(content, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _scope_baseline_runs() -> None:
    """Decide what mutmut's clean-test and forced-fail runs do.

    The clean run is always skipped. The forced fail uses only the covering tests of the
    requested functions, fastest first, and is skipped when there are none (every requested
    mutant is then ``no_tests`` and none runs); one that the covering tests don't fail falls
    back to mutmut's own unscoped one. Under ``fork`` it runs in a forked child, so none of
    its tests runs in the process the mutants fork from.
    """
    import fnmatch

    import mutmut.__main__ as mutmut_main
    from mutmut.runners.harness import PytestRunner
    from mutmut.state import state
    from mutmut.workers import isolation

    original_tests_for = mutmut_main.tests_for_mutant_names
    original_forced_fail = PytestRunner.run_forced_fail
    # the covering tests, known once mutmut asks for the clean run's tests; None: not scoped
    covering: list[str] | None = None

    def tests_for_mutant_names(mutant_names: Any) -> list[str]:
        nonlocal covering
        if not mutant_names:  # no names means every mutant, so every test
            covering = None
            return sorted(original_tests_for(mutant_names))
        test_map = state().tests_by_mangled_function_name
        tests: set[str] = set()
        for name in mutant_names:
            if not name.endswith(_GLOB_SUFFIX):
                tests |= set(original_tests_for([name]))
                continue
            # the keys never contain the suffix, so mutmut's own match finds nothing
            pattern = name[: -len(_GLOB_SUFFIX)]
            for key, of_key in test_map.items():
                if fnmatch.fnmatchcase(key, pattern):
                    tests |= set(of_key)
        durations = state().duration_by_test
        covering = sorted(tests, key=lambda t: (durations.get(t, 0.0), t))
        return covering

    def skipped(self: Any, tests: Any) -> int:
        return 0

    def forced_fail(self: Any) -> int:
        if covering is None:
            return int(original_forced_fail(self))
        if not covering:
            return 1  # no requested mutant has a test, so none will run
        code = int(self.run_tests(mutant_name=None, tests=covering))
        if code == 0:  # the covering tests swallowed the failure: try them all, as mutmut does
            return int(original_forced_fail(self))
        return code

    def fork_forced_fail(self: Any) -> int:
        return int(isolation.run_in_fork(self.test_runner.run_forced_fail))

    # a list, not a set: pytest runs the tests in this order
    mutmut_main.tests_for_mutant_names = tests_for_mutant_names  # type: ignore[assignment]
    PytestRunner.run_forced_fail = forced_fail  # type: ignore[method-assign]
    isolation.ForkServerRunner.run_clean_tests = skipped  # type: ignore[method-assign]
    isolation.ForkRunner.run_clean_tests = skipped  # type: ignore[method-assign]
    isolation.ForkRunner.run_forced_fail = fork_forced_fail  # type: ignore[method-assign]


def _own_temp_dirs(root: str, *, rule_first: bool = False) -> None:
    """Give every pytest session mutmut starts its own basetemp and cache dir, made under ``root``.

    mutmut starts every session through ``PytestRunner.execute_pytest``; the replacement
    adds a plugin to ``pytest.main``'s ``plugins`` (keeping the caller's) whose
    ``pytest_configure``, marked ``tryfirst`` so it runs before pytest's ``tmpdir`` plugin
    reads the option, fills an unset ``--basetemp`` with a new dir. It runs in the process
    that calls ``pytest.main``, so each forked child gets its own dir. A ``--basetemp`` the
    project sets is left alone. The cache dir is ``pytest_sessions.cache_args``, put before
    mutmut's params, so a ``cache_dir`` in the project's ``pytest_add_cli_args`` still wins.

    With ``rule_first``, every session but the stats run (``MUTANT_UNDER_TEST`` is
    ``"stats"`` there, also while its tests are listed) also gets ``_rule_first_plugin``,
    with the ownership once it is known. With ownership on, every stats session gets
    ``_ownership_plugin``.
    """
    from mutmut.runners.harness import BadTestExecutionCommandsException, PytestRunner

    original = PytestRunner.execute_pytest

    def execute_pytest(self: Any, params: list[str], **kwargs: Any) -> int:
        import pytest  # here, not above: under forkserver the launcher never imports pytest

        class OwnBasetemp:
            @pytest.hookimpl(tryfirst=True)
            def pytest_configure(self, config: Any) -> None:
                if config.option.basetemp is None:
                    config.option.basetemp = tempfile.mkdtemp(dir=root)

        collected = _collected_plugin()
        plugins = [*(kwargs.get("plugins") or []), OwnBasetemp(), collected]
        stats = os.environ.get("MUTANT_UNDER_TEST") == MUTMUT_STATS
        if rule_first and not stats:
            plugins.append(_rule_first_plugin(owners=_OWNERS, function=_CHECK_FUNCTION))
        if stats and _OWNERSHIP is not None:
            plugins.append(_ownership_plugin(_OWNERSHIP))
        kwargs["plugins"] = plugins
        cache = cache_args(tempfile.mkdtemp(dir=root))
        try:
            return int(original(self, [*cache, *params], **kwargs))
        except BadTestExecutionCommandsException:  # pytest's usage error, exit 4
            stale = _changed_ids(params, collected.nodeids)
            if not stale:
                raise
            mutant = os.environ.get("MUTANT_UNDER_TEST", "")
            under_mutant = "__mutmut_" in mutant
            kind = _MUTANT if under_mutant else _UNMUTATED
            # every process can append here; the launcher reads it once mutmut is done
            with open(os.path.join(root, _STALE_IDS_FILE), "a", encoding="utf-8") as file:
                file.writelines(f"{kind}\t{test}\t{missing}\n" for test, missing in stale)
            if not under_mutant:
                return EXIT_STALE_IDS
            # the mutant changed the ids, unless they change on every import, which the
            # launcher's rerun without a mutant tells apart; a kill either way
            if rule_first and _owns_stale(mutant, stale, collected.rule_tests):
                return EXIT_RULE_KILLED
            return 1

    PytestRunner.execute_pytest = execute_pytest  # type: ignore[method-assign]


def _collected_plugin() -> Any:
    """A pytest plugin whose ``nodeids`` holds every node its session collected.

    It wraps ``pytest_make_collect_report``, which runs for every collector pytest collects,
    also while it looks a requested id up (``pytest_collectreport`` doesn't, there), so a
    parametrized test's items are kept even when no requested id matched them. Call it only
    where pytest may be imported.
    """
    import pytest

    class Collected:
        def __init__(self) -> None:
            self.nodeids: set[str] = set()
            # the parametrized tests, without their ids, whose items carry a rule id
            self.rule_tests: set[str] = set()

        @pytest.hookimpl(hookwrapper=True)
        def pytest_make_collect_report(self, collector: Any) -> Any:
            outcome = yield
            report = outcome.get_result()
            for node in report.result or ():
                nodeid = str(node.nodeid)
                self.nodeids.add(nodeid)
                test = _parametrized_test(nodeid)
                if test is not None and isinstance(node, pytest.Item) and _is_rule_test(node):
                    self.rule_tests.add(test)

    return Collected()


def _parametrized_test(nodeid: str) -> str | None:
    """The test of a parametrized node id, without its parametrize id; ``None`` if it has none.

    The parametrize id starts at the first ``[`` after the file's ``::``: a file path never
    holds ``::`` and a class or function name never holds ``[``, but the id itself can hold
    both.
    """
    path, sep, rest = nodeid.partition("::")
    name, bracket, _ = rest.partition("[")
    return f"{path}{sep}{name}" if sep and bracket else None


def _changed_ids(params: Sequence[str], collected: set[str]) -> list[tuple[str, str]]:
    """The requested parametrized test ids whose test was collected under other ids only.

    Returns ``(test, missing id)`` pairs, the test named without its parametrize id: pytest
    found no item by the id, but found that test's items with other ids, so its ids changed
    since the collection that listed them.
    """
    out = []
    for param in params:
        test = _parametrized_test(param)
        if test is None or param in collected:
            continue
        if any(n.startswith(test + "[") for n in collected):
            out.append((test, param))
    return out


def _owns_stale(mutant: str, stale: list[tuple[str, str]], rule_tests: set[str]) -> bool:
    """Whether a test whose ids ``mutant`` changed is one the rule-first plugin counts first.

    With ownership, a test owning the mutant's function; without, a rule test. Such a test
    can't run under the mutant, as if it failed first: ``EXIT_RULE_KILLED``.
    """
    if _OWNERS is None:
        return any(test in rule_tests for test, _ in stale)
    from mutmut.utils.format_utils import mangled_name_from_mutant_name

    owning = _OWNERS.get(mangled_name_from_mutant_name(mutant), {})
    return any(_test_id(missing) in owning for _, missing in stale)


def _stale_ids(root: str, kind: str) -> dict[str, list[str]]:
    """The tests sessions of ``kind`` under ``root`` found under other ids only.

    Maps each test to the ids pytest found no item by, sorted. ``kind`` is ``_UNMUTATED``
    (stats children, the forced fail, unmutated checks) or ``_MUTANT``.
    """
    try:
        text = Path(root, _STALE_IDS_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    out: dict[str, set[str]] = {}
    for line in text.splitlines():
        of_kind, _, rest = line.partition("\t")
        test, _, missing = rest.partition("\t")
        if of_kind == kind:
            out.setdefault(test, set()).add(missing)
    return {test: sorted(ids) for test, ids in out.items()}


def _report_stale_ids(root: str) -> bool:
    """Print a ``STALE_IDS`` line per test whose ids changed without a mutant; whether any did."""
    stale = _stale_ids(root, _UNMUTATED)
    for test, ids in sorted(stale.items()):
        missing = ids[0]
        print(
            f"{STALE_IDS}: {test} (pytest found no {missing}). Mutineer lists the tests "
            "once and runs them by id in later processes, so give this test ids that are "
            "the same on every import, not built from the time, randomness or a counter"
        )
    return bool(stale)


def _is_rule_test(item: Any) -> bool:
    """What ``--mutineer-rule-only`` keeps: at least one id in any ``rule`` mark.

    Defined here, not taken from ``mutineer.pytest_plugin``: when Mutineer tests itself that
    module would be imported from ``mutants/src``, a mutant under test.
    """
    return any(mark.args for mark in item.iter_markers("rule"))


def _rule_first_plugin(
    *, owners: dict[str, dict[str, list[str]]] | None = None, function: str | None = None
) -> Any:
    """A pytest plugin that runs rule tests first and exits ``EXIT_RULE_KILLED`` for a rule kill.

    Its ``trylast`` ``pytest_collection_modifyitems`` moves the rule tests (``_is_rule_test``)
    before the others, keeping the order inside each group; ``trylast``, so a project's own
    reordering and ``-m``/``-k`` deselection come first. When the session ends with exit
    status 1 and the first failed report (setup, call or teardown: the reports that end a
    ``-x`` session; an xfail is reported as skipped) belongs to a rule test, it sets the
    status to ``EXIT_RULE_KILLED``. Call it only where pytest may be imported.

    It also turns off the project's ``--nf``: pytest applies it in a hook wrapper, after every
    plain reordering hook, and with the new, empty cache every session gets
    (``pytest_sessions.cache_args``) every test is new, so it would sort all tests by file
    mtime and undo the rule-first order. ``pytest_cmdline_main`` runs before the cache
    plugin's ``pytest_configure`` reads the option. The other cache options do nothing on an
    empty cache.

    With ``owners`` (the merged ownership), the tests moved first, and the only ones whose
    first failure exits ``EXIT_RULE_KILLED``, are those that own the function under test:
    the mutant's, from ``MUTANT_UNDER_TEST``, else ``function`` (the unmutated check's). A
    non-owning rule test failing first leaves exit 1.
    """
    import pytest

    def owning_tests() -> Any:
        assert owners is not None
        name = function
        mutant = os.environ.get("MUTANT_UNDER_TEST", "")
        if "__mutmut_" in mutant:
            from mutmut.utils.format_utils import mangled_name_from_mutant_name

            name = mangled_name_from_mutant_name(mutant)
        return owners.get(name, {}) if name else {}

    class RuleFirst:
        def __init__(self) -> None:
            self.rule_ids: set[str] = set()
            self.first_failed: str | None = None

        @pytest.hookimpl(tryfirst=True)
        def pytest_cmdline_main(self, config: Any) -> None:
            config.option.newfirst = False

        @pytest.hookimpl(trylast=True)
        def pytest_collection_modifyitems(self, items: list[Any]) -> None:
            if owners is None:
                flags = [_is_rule_test(item) for item in items]
            else:
                owning = owning_tests()
                flags = [_test_id(item.nodeid) in owning for item in items]
            rule = [item for item, flag in zip(items, flags, strict=True) if flag]
            other = [item for item, flag in zip(items, flags, strict=True) if not flag]
            self.rule_ids = {item.nodeid for item in rule}
            items[:] = rule + other

        def pytest_runtest_logreport(self, report: Any) -> None:
            # the reports that end a -x session; an xfail is reported as skipped
            if self.first_failed is None and report.failed:
                self.first_failed = report.nodeid

        def pytest_sessionfinish(self, session: Any) -> None:
            if session.exitstatus == pytest.ExitCode.TESTS_FAILED and (
                self.first_failed in self.rule_ids
            ):
                session.exitstatus = EXIT_RULE_KILLED

    return RuleFirst()


def _split_stats_run() -> None:
    """Split mutmut's full stats run over concurrent children.

    The selected tests are listed, sorted and dealt round-robin into ``min(max_children,
    STATS_CHILDREN, tests)`` chunks, each run in its own child; the results are merged as
    mutmut merges its single child's. A listing that fails (a collection error) returns a
    non-zero code, so mutmut reports a failed stats run.

    Under ``forkserver`` the listing runs in mutmut's child, and with one chunk or fewer, or
    for an incremental stats run, mutmut's own method runs unchanged; with ownership on, even
    one chunk runs split, because ownership comes back only in a child's payload. Under ``fork`` the
    listing and every stats run, even one chunk, run in forked children: the launcher is the
    process every mutant forks from, so no pytest session may run there (a test would run
    again in each mutant, and parametrize ids would be escaped twice in every later
    session). A failing child's pytest output is printed, and a split run in which a child
    reported failing tests adds a line naming test pollution, the likely cause when the
    suite passes in one process.
    """
    from mutmut.runners.harness import CollectTestsFailedException
    from mutmut.workers import isolation

    original = isolation.ForkServerRunner.collect_stats

    def collect_stats(self: Any, tests: Any) -> int:
        tests = list(tests) if tests is not None else None
        if tests:  # incremental: never for Mutineer
            return int(original(self, tests))
        # ownership comes back only through a split child's payload
        split = _OWNERSHIP is not None
        if not split and min(self.max_workers, STATS_CHILDREN) <= 1:
            return int(original(self, tests))
        try:
            ids = sorted(self.list_all_tests().ids)
        except ChildProcessError as exc:  # how the listing child reports a collection error
            print(f"mutineer: listing the tests for mutmut's stats run failed: {exc}")
            return 1
        k = min(self.max_workers, STATS_CHILDREN, len(ids))
        if k < 1 or (k == 1 and not split):  # no ids fails in mutmut's own run as it always did
            return int(original(self, tests))
        code, _ = _stats_in_children(
            lambda: self.test_runner_class(**self.test_runner_args),
            [ids[i::k] for i in range(k)],
        )
        return code

    def fork_collect_stats(self: Any, tests: Any) -> int:
        chunks = [list(tests)] if tests else None  # incremental: never for Mutineer
        if chunks is None:
            # in a child: a pytest session in the launcher would make every later one in
            # its forks re-escape ids pytest stored on a parametrize mark
            def list_tests() -> list[str] | None:
                try:
                    return sorted(self.list_all_tests().ids)
                except CollectTestsFailedException:  # pytest's output above says why
                    return None

            ((_, ids, output),) = _in_children([list_tests], limit=1, capture=True)
            if ids is None:
                print(output, end="")
                print("mutineer: listing the tests for mutmut's stats run failed")
                return 1
            # no ids: one empty chunk, mutmut's own "every test", which fails as it always did
            k = max(1, min(self.max_workers, STATS_CHILDREN, len(ids)))
            chunks = [ids[i::k] for i in range(k)]
        code, tests_failed = _stats_in_children(lambda: self.test_runner, chunks, show_output=True)
        if tests_failed and len(chunks) > 1:
            print(TEST_POLLUTION)
        return code

    isolation.ForkServerRunner.collect_stats = collect_stats  # type: ignore[method-assign]
    isolation.ForkRunner.collect_stats = fork_collect_stats  # type: ignore[method-assign]


def _stats_in_children(
    make_runner: Callable[[], Any], chunks: list[list[str]], *, show_output: bool = False
) -> tuple[int, bool]:
    """Run mutmut's stats collection on each chunk in its own child, merge into ``state()``.

    ``make_runner`` gives the test runner, called in the child. With ``show_output``, each
    child's output is kept and printed, in chunk order, for the children that failed. A child
    that sent no result (it raised, crashed or was cut off) also gets a line naming its exit
    code. With ownership on, each child's payload also carries its ownership, which is merged
    and published (``_publish_owners``) once every child succeeded.
    Returns 0 only when every child sent a result and every result's exit code is 0,
    and whether any child sent a result with a non-zero exit code: tests failed, rather than
    a child crashing.
    """
    import functools

    from mutmut.models.results import StatsResult
    from mutmut.state import state

    def run_chunk(chunk: list[str]) -> dict[str, Any]:
        exit_code = make_runner().run_stats(tests=chunk)
        sent: dict[str, Any] = StatsResult(
            exit_code=exit_code,
            tests_by_mangled_function_name=dict(state().tests_by_mangled_function_name),
            duration_by_test=dict(state().duration_by_test),
            stats_time=state().stats_time or 0.0,
            function_dependencies=dict(state().function_dependencies),
        ).to_dict()
        if _OWNERSHIP is not None:
            sent[_OWNERS_KEY] = _OWNERSHIP.payload()
        return sent

    jobs = [functools.partial(run_chunk, chunk) for chunk in chunks]
    failed = 0
    tests_failed = False
    payloads: list[dict[str, Any]] = []
    for code, sent, output in _in_children(jobs, limit=len(jobs), capture=show_output):
        try:
            if isinstance(sent, dict) and _OWNERS_KEY in sent:
                sent = dict(sent)
                payloads.append(sent.pop(_OWNERS_KEY))
            result = StatsResult.from_dict(sent) if sent is not None else None
        except Exception:  # a cut-off result
            result = None
        if result is None:
            print(output, end="")
            print(f"mutineer: a stats child ended without a result (exit {code})")
            failed = failed or code or 1
            continue
        if show_output and result.exit_code and output:
            print(output, end="")
        for key, of_key in result.tests_by_mangled_function_name.items():
            state().tests_by_mangled_function_name[key] |= of_key
        state().duration_by_test.update(result.duration_by_test)
        state().stats_time = result.stats_time  # as mutmut does; it overwrites it anyway
        for key, callers in result.function_dependencies.items():
            # several children can report the same function: keep every edge
            state().function_dependencies[key] |= callers
        failed = failed or result.exit_code
        tests_failed = tests_failed or result.exit_code not in (0, EXIT_STALE_IDS)
    if _OWNERSHIP is not None and not failed:
        _publish_owners(payloads)
    return int(failed), tests_failed


def _in_children(
    jobs: Sequence[Callable[[], Any]], *, limit: int, capture: bool = False
) -> list[tuple[int, Any, str]]:
    """Run each job in its own forked child, at most ``limit`` at a time.

    Returns, per job and in job order, the child's exit code, the job's return value
    (``None`` when the child sent none: it raised, crashed or was cut off) and, with
    ``capture``, what the child printed to ``sys.stdout`` and ``sys.stderr``, also when the
    job raised (with the traceback) or the child ended early. Captured output goes unbuffered
    to an unnamed temp file, so an ``os._exit`` loses none of it. Each pipe is read to the
    end before its child is reaped, and every child is reaped on every path.
    """
    import contextlib
    import io
    import pickle
    import signal
    import traceback

    results: list[tuple[int, Any, str]] = [(1, None, "")] * len(jobs)
    # pid -> job index, its pipe's read end and its output file
    readers: dict[int, tuple[int, int, Any]] = {}
    running: set[int] = set()  # pids not reaped yet

    def collect(pid: int) -> None:
        index, read_fd, out = readers.pop(pid)
        # read the pipe to the end before waiting: a child blocks on a full pipe
        with os.fdopen(read_fd, "rb") as pipe:
            payload = pipe.read()
        _, status = os.waitpid(pid, 0)
        running.discard(pid)
        code = os.waitstatus_to_exitcode(status)
        value, output = None, ""
        if code == 0:
            with contextlib.suppress(Exception):  # an empty or cut-off payload
                value = pickle.loads(payload)
        if out is not None:
            out.seek(0)
            output = out.read().decode("utf-8", errors="replace")
        results[index] = (code, value, output)

    with contextlib.ExitStack() as files:
        try:
            for index, job in enumerate(jobs):
                if len(running) >= limit:
                    collect(next(iter(readers)))  # the oldest
                out = files.enter_context(tempfile.TemporaryFile()) if capture else None
                read_fd, write_fd = os.pipe()
                pid = os.fork()
                if pid == 0:
                    try:
                        os.close(read_fd)
                        if out is not None:  # for good: the child ends here
                            raw = io.FileIO(out.fileno(), "w", closefd=False)
                            sys.stdout = sys.stderr = io.TextIOWrapper(
                                raw, encoding="utf-8", errors="replace", write_through=True
                            )
                        payload = pickle.dumps(job())
                        with os.fdopen(write_fd, "wb") as pipe:
                            pipe.write(payload)
                    except BaseException:
                        traceback.print_exc()
                        os._exit(1)
                    os._exit(0)
                os.close(write_fd)
                readers[pid] = (index, read_fd, out)
                running.add(pid)
            while readers:
                collect(next(iter(readers)))
        finally:
            # only left over when this process failed half-way: leave no orphan behind
            for _, read_fd, _ in readers.values():
                os.close(read_fd)
            for pid in running:  # not reaped yet, so the pid is still this child's
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
    return results


def _watch_full_kills() -> Callable[[Sequence[str]], int]:
    """Prepare the unmutated check of the functions none of whose mutants survived.

    A test that passes only after another one ran in the same process (test pollution) can
    hide in one stats child, where the two run together. Each mutant runs only its
    function's covering tests in a fresh process, where such a test fails whatever the
    mutant did, so every mutant of the function is killed falsely. A function with a
    survivor can't be affected: its covering tests all passed in exactly that setup.

    This wraps mutmut to record each finished mutant's exit code (``_register_mutant_result``),
    the mutant runner (``startup``) and an interrupted mutant loop (``stop_all_workers``:
    mutmut catches the interrupt and then ends normally). It returns the check, to call only
    after ``run`` ended normally. For each function with covering tests and no mutant that
    exited 0, the check runs those tests unmutated, in the order its mutants got them, each
    distinct list once, in its own forked child of the launcher, at most ``max_workers`` at
    a time. Its sessions go through ``execute_pytest`` with ``MUTANT_UNDER_TEST=""``, so
    with rule-first on they run rule tests first, as the mutants did, and a rule test's
    failure exits ``EXIT_RULE_KILLED``: a failure like any other here, and a kill (not 0) in
    the recorded codes. With ownership on, the function's owning tests come first instead,
    as for its mutants; the plugin can't read the function from ``MUTANT_UNDER_TEST``, so
    the child sets ``_CHECK_FUNCTION`` before its session. The check is given the ids pytest
    found no test by in a mutant's session, and runs them unmutated in one more child, whose
    result it ignores: if pytest finds none there either, ``execute_pytest`` records the test
    as one whose ids change on their own. It returns 0 when all pass;
    otherwise it prints each failing check's pytest output and a ``POLLUTED_KILLS`` line per
    function, and returns 1. A check that crashed prints its own line instead, without
    ``POLLUTED_KILLS``, so the run fails as an error.
    """
    import functools

    import mutmut.__main__ as mutmut_main
    from mutmut.mutation.trampoline import set_mutant_under_test
    from mutmut.state import state
    from mutmut.utils.format_utils import mangled_name_from_mutant_name
    from mutmut.workers import isolation

    codes_by_function: dict[str, list[int]] = {}
    runners: list[Any] = []
    interrupted = False
    original_register = mutmut_main._register_mutant_result

    def register_mutant_result(result: Any, *args: Any, **kwargs: Any) -> None:
        original_register(result, *args, **kwargs)
        function = mangled_name_from_mutant_name(result.mutant_name)
        codes_by_function.setdefault(function, []).append(result.exit_code)

    def recording_startup(original: Any) -> Any:
        def startup(self: Any) -> None:
            runners.append(self)
            original(self)

        return startup

    def recording_stop(original: Any) -> Any:
        def stop_all_workers(self: Any) -> None:
            nonlocal interrupted
            interrupted = True
            original(self)

        return stop_all_workers

    def run_unmutated(
        make_runner: Callable[[], Any], tests: list[str], function: str | None
    ) -> int:
        global _CHECK_FUNCTION
        set_mutant_under_test("")  # mutmut's value for the clean run
        _CHECK_FUNCTION = function  # in this forked child only: the rule-first plugin reads it
        return int(make_runner().run_tests(mutant_name=None, tests=tests))

    def check(stale: Sequence[str] = ()) -> int:
        if interrupted or not runners:
            return 0
        runner = runners[-1]
        under_fork = isinstance(runner, isolation.ForkRunner)
        test_map = state().tests_by_mangled_function_name
        durations = state().duration_by_test
        functions_by_tests: dict[tuple[str, ...], list[str]] = {}
        for function, codes in sorted(codes_by_function.items()):
            covering = test_map.get(function)
            if not covering or 0 in codes:
                continue
            # the list its mutants got: ForkServerRunner sends list(tests) of this very set;
            # ForkRunner.submit sorts that list by duration (a stable sort)
            tests = list(covering)
            if under_fork:
                tests.sort(key=lambda t: durations[t])
            if _OWNERS is not None:  # the plugin then moves this function's owning tests first
                tests = _owning_first(tests, _OWNERS.get(function, {}))
            functions_by_tests.setdefault(tuple(tests), []).append(function)
        if not functions_by_tests and not stale:
            return 0

        def make_runner() -> Any:
            if under_fork:
                return runner.test_runner
            # under forkserver the launcher never imports pytest: build the runner in the child
            return runner.test_runner_class(**runner.test_runner_args)

        lists = list(functions_by_tests)
        # every function of a list gets that same order from the plugin: give it the first
        jobs = [
            functools.partial(run_unmutated, make_runner, list(tests), functions_by_tests[tests][0])
            for tests in lists
        ]
        if stale:  # its result is only whether pytest finds them: execute_pytest records that
            jobs.append(functools.partial(run_unmutated, make_runner, list(stale), None))
        results = _in_children(jobs, limit=runner.max_workers, capture=True)
        failed = 0
        for key, (code, sent, output) in zip(lists, results[: len(lists)], strict=True):
            # 5: pytest collected none of them, as for the mutants, whose status says so
            # EXIT_STALE_IDS: the launcher reports the test once mutmut is done
            if sent in (0, 5, EXIT_STALE_IDS):
                continue
            functions = ", ".join(functions_by_tests[key])
            if sent is None:
                print(output, end="")
                print(f"mutineer: the unmutated check of {functions} crashed (exit {code})")
                failed = 1
                continue
            print(output, end="")
            for function in functions_by_tests[key]:
                print(
                    f"{POLLUTED_KILLS}: {function} ({', '.join(key)}); a test likely "
                    "depends on another test having run first in the same process "
                    "(test pollution), which Mutineer doesn't support"
                )
            failed = 1
        return failed

    mutmut_main._register_mutant_result = register_mutant_result
    for cls in (isolation.ForkServerRunner, isolation.ForkRunner):
        cls.startup = recording_startup(cls.startup)  # type: ignore[method-assign]
        cls.stop_all_workers = recording_stop(cls.stop_all_workers)  # type: ignore[method-assign]
    return check


# ---- seam ownership ----

_CONSTRUCTORS = frozenset({"__init__", "__new__", "__post_init__"})
_CANCELLING = frozenset({"__init__", "__post_init__"})
"""Constructors that run on an object; ``__new__`` gets the class."""
_GENERATOR_FLAGS = 0x20 | 0x80 | 0x100 | 0x200
"""``CO_GENERATOR``, ``CO_COROUTINE``, ``CO_ITERABLE_COROUTINE``, ``CO_ASYNC_GENERATOR``."""
_STOP_MODULES = frozenset({"_pytest", "pluggy"})
FRAME_CACHE_LIMIT = 4096
"""Most frames remembered per test; past it the cache starts again."""
_ORIG_SUFFIX = "__mutmut_orig"
_MISSING: Any = object()


@dataclasses.dataclass(frozen=True, slots=True)
class _Seam:
    """What a seam's dotted path resolved to.

    ``kind`` is ``"codes"`` (a function, method or property: a frame running one of
    ``codes`` is a seam frame), ``"class"`` (``cls``), ``"pending"`` (not found yet: its
    module may not be imported yet) or ``"unresolved"`` (something else; ``reason`` says
    what).
    """

    kind: str
    codes: tuple[Any, ...] = ()
    cls: Any = None
    reason: str = ""


@dataclasses.dataclass(frozen=True, slots=True)
class _CodeInfo:
    """What one code object is, given the resolved seams; cached per code object.

    ``seam_rules``: rules whose function seam runs this code. ``body_rules``: class seams
    whose own body defines this method. ``mro_rules``: class seams this (non-static) method
    is a seam frame of when its first argument's MRO holds both the seam and ``method_of``.
    ``ctor_rules``: for a constructor, the class seams whose body defines it (it owns only
    its own lines). Constructors have none of the other three.
    """

    code: Any  # kept, so its id isn't reused while it is cached
    stop: bool = False
    generator: bool = False
    method_of: Any = None
    static: bool = False
    arg: str | None = None
    ctor: bool = False
    cancels: bool = False
    seam_rules: frozenset[str] = frozenset()
    body_rules: frozenset[str] = frozenset()
    mro_rules: tuple[tuple[str, Any], ...] = ()
    ctor_rules: tuple[tuple[str, Any], ...] = ()

    @property
    def neutral(self) -> bool:
        return not (self.seam_rules or self.body_rules or self.mro_rules or self.cancels)


_NEUTRAL_SUMMARY: tuple[frozenset[str], tuple[Any, ...]] = (frozenset(), ())


def _unwrap_descriptor(obj: Any) -> Any:
    if isinstance(obj, (staticmethod, classmethod)):
        return obj.__func__
    return obj


def _real_name(name: str) -> str:
    """A function's own name, also for mutmut's ``x_f__mutmut_orig`` and ``xǁCǁm__mutmut_orig``."""
    if name.endswith(_ORIG_SUFFIX):
        mangled = name[: -len(_ORIG_SUFFIX)]
        if mangled.startswith("x_"):
            return mangled[2:]
        if mangled.startswith("xǁ"):
            return mangled.rpartition("ǁ")[2]
    return name


def _mro_of(obj: Any) -> tuple[Any, ...]:
    """The MRO an instance (its type's) or a class (its own) looks methods up in.

    ``type(obj)``, never ``isinstance``: a mock with a ``spec`` claims to be an instance of
    the spec, but none of its methods comes from it.
    """
    kind = type(obj)
    if issubclass(kind, type):
        return tuple(type.__dict__["__mro__"].__get__(obj))
    return kind.__mro__


class _Ownership:
    """Which rule tests own which changed functions, recorded during the stats run.

    A rule test owns function F for rule R when R's seam frame is on the call stack as F's
    trampoline is entered, F's own frame included. ``seams`` maps each seamed rule to its
    dotted path; the rest of the rules aren't this object's business (they own every
    function their tests cover). ``hit`` is called for each trampoline hit with the
    trampoline's frame; ``start_test`` and ``end_test`` bracket each test.
    """

    def __init__(self, seams: dict[str, str]) -> None:
        self.seams = dict(seams)
        self.state: dict[str, _Seam] = {rule: _Seam("pending") for rule in seams}
        self.pending = set(seams)
        self.owners: dict[str, dict[str, set[str]]] = {}
        self.rules_by_test: dict[str, list[str]] = {}
        self.test: str | None = None
        self.wanted: frozenset[str] = frozenset()  # the current test's live seamed rules
        self.frames_walked = 0
        self._codes: dict[int, _CodeInfo] = {}
        self._functions: dict[str, _CodeInfo | None] = {}
        self._frames: dict[int, tuple[Any, tuple[frozenset[str], tuple[Any, ...]]]] = {}

    # ---- tests ----

    def start_test(self, test: str, rules: Sequence[str]) -> None:
        self.test = test
        self.rules_by_test[test] = sorted(set(rules))
        self.wanted = frozenset(r for r in rules if r in self.seams)
        self._frames.clear()

    def end_test(self) -> None:
        self.test = None
        self.wanted = frozenset()
        self._frames.clear()  # drops the frames, and what they hold

    # ---- seams ----

    def _resolve_pending(self) -> None:
        changed = False
        for rule in list(self.pending):
            seam = _resolve_seam(self.seams[rule])
            if seam.kind == "pending":
                continue
            self.state[rule] = seam
            self.pending.discard(rule)
            changed = True
        if changed:  # every classification depends on the seams
            self._codes.clear()
            self._functions.clear()
            self._frames.clear()

    def finish(self) -> None:
        """Turn seams still pending at the end into unresolved ones, with their reason."""
        for rule in list(self.pending):
            seam = _resolve_seam(self.seams[rule])
            self.state[rule] = seam
            self.pending.discard(rule)

    # ---- hits ----

    def hit(self, name: str, frame: Any) -> None:
        """Record F (``name``, mutmut's mangled name) under the current test, if it owns it."""
        test = self.test
        if test is None or not self.wanted:
            return
        if self.pending:
            self._resolve_pending()
        live = frozenset(r for r in self.wanted if self.state[r].kind in ("codes", "class"))
        if not live:
            return
        of_function = self.owners.setdefault(name, {})
        have = of_function.get(test)
        if have is not None and live <= have:
            return
        try:
            owned = self._owned(name, frame) & live
        except Exception:  # an object that breaks the walk: own as without a seam
            owned = live
        if owned:
            of_function.setdefault(test, set()).update(owned)

    def _owned(self, name: str, trampoline: Any) -> frozenset[str]:
        chain: list[tuple[Any, _CodeInfo]] = []
        summary = _NEUTRAL_SUMMARY
        frame = trampoline
        while frame is not None:
            self.frames_walked += 1
            cached = self._frames.get(id(frame))
            if cached is not None and cached[0] is frame:
                summary = cached[1]
                break
            info = self._info(frame.f_code, frame.f_globals)
            if info.stop:
                break
            chain.append((frame, info))
            frame = frame.f_back
        for frame, info in reversed(chain):
            if not info.neutral:
                summary = self._step(info, _FrameArg(frame, info.arg), summary)
            if not info.generator:  # a generator resumes under other callers
                self._remember(frame, summary)
        function = self._function_info(name)
        if function is None:
            return summary[0]
        args = trampoline.f_locals.get("args", ())
        first = args[0] if args else _MISSING
        owned = self._step(function, _Value(first), summary)[0]
        if function.ctor_rules and first is not _MISSING:
            mro = _mro_of(first)
            owned |= {rule for rule, seam in function.ctor_rules if seam in mro}
        return owned

    def _remember(self, frame: Any, summary: tuple[frozenset[str], tuple[Any, ...]]) -> None:
        if len(self._frames) >= FRAME_CACHE_LIMIT:
            self._frames.clear()
        self._frames[id(frame)] = (frame, summary)

    @staticmethod
    def _step(
        info: _CodeInfo, first: Any, summary: tuple[frozenset[str], tuple[Any, ...]]
    ) -> tuple[frozenset[str], tuple[Any, ...]]:
        """The summary beneath a frame running ``info``, from the summary above it.

        A summary is the rules owned through a seam frame so far, and the objects a
        constructor is running on (which cancel any seam frame beneath whose ``self`` they
        are).
        """
        owned, building = summary
        if info.ctor:
            if info.cancels:
                value = first.get()
                if value is not _MISSING:
                    building = (*building, value)
            return owned, building
        new = (info.seam_rules | info.body_rules) - owned
        mro_rules = [(rule, seam) for rule, seam in info.mro_rules if rule not in owned]
        if not new and not mro_rules:
            return summary
        value = _MISSING
        if info.method_of is not None and not info.static:
            value = first.get()
            if building and any(value is obj for obj in building):
                return summary  # a constructor on this very object is still running
        if mro_rules and value is not _MISSING:
            mro = _mro_of(value)
            if info.method_of in mro:
                new |= {rule for rule, seam in mro_rules if seam in mro}
        if not new:
            return summary
        return owned | new, building

    # ---- classification ----

    def _info(self, code: Any, f_globals: dict[str, Any]) -> _CodeInfo:
        cached = self._codes.get(id(code))
        if cached is not None and cached.code is code:
            return cached
        info = self._classify(code, f_globals)
        self._codes[id(code)] = info
        return info

    def _classify(self, code: Any, f_globals: dict[str, Any]) -> _CodeInfo:
        module = f_globals.get("__name__")
        if isinstance(module, str) and module.partition(".")[0] in _STOP_MODULES:
            return _CodeInfo(code, stop=True)
        generator = bool(code.co_flags & _GENERATOR_FLAGS)
        name = _real_name(code.co_name)
        arg = code.co_varnames[0] if code.co_argcount else None
        method_of, static = _defining_class(code, f_globals)
        ctor = name in _CONSTRUCTORS and arg is not None
        if ctor:
            ctor_rules: tuple[tuple[str, Any], ...] = ()
            if method_of is not None:
                ctor_rules = tuple(
                    (rule, seam.cls)
                    for rule, seam in self.state.items()
                    if seam.kind == "class" and seam.cls is method_of
                )
            return _CodeInfo(
                code,
                generator=generator,
                method_of=method_of,
                arg=arg,
                ctor=True,
                cancels=name in _CANCELLING,
                ctor_rules=ctor_rules,
            )
        seam_rules = frozenset(
            rule
            for rule, seam in self.state.items()
            if seam.kind == "codes" and any(code is c for c in seam.codes)
        )
        body: set[str] = set()
        mro: list[tuple[str, Any]] = []
        if method_of is not None:
            for rule, seam in self.state.items():
                if seam.kind != "class":
                    continue
                if seam.cls is method_of:
                    body.add(rule)
                elif not static:
                    mro.append((rule, seam.cls))
        return _CodeInfo(
            code,
            generator=generator,
            method_of=method_of,
            static=static,
            arg=arg if method_of is not None and not static else None,
            seam_rules=seam_rules,
            body_rules=frozenset(body),
            mro_rules=tuple(mro),
        )

    def _function_info(self, name: str) -> _CodeInfo | None:
        """F's own frame, from its mangled name: the ``__mutmut_orig`` copy's code."""
        if name in self._functions:
            return self._functions[name]
        info = None
        module_name, _, key = name.rpartition(".")
        module = sys.modules.get(module_name)
        if module is not None:
            namespace: Any = vars(module)
            if "ǁ" in key:
                cls = namespace.get(key[key.index("ǁ") + 1 : key.rindex("ǁ")])
                namespace = vars(cls) if isinstance(cls, type) else {}
            orig = _unwrap_descriptor(namespace.get(key + _ORIG_SUFFIX))
            code = getattr(orig, "__code__", None)
            if code is not None:
                info = self._info(code, vars(module))
        self._functions[name] = info
        return info

    # ---- result ----

    def payload(self) -> dict[str, Any]:
        """What a stats child sends back: ownership, each test's rule ids, each seam's state."""
        self.finish()
        return {
            "owners": {
                function: {test: sorted(rules) for test, rules in tests.items() if rules}
                for function, tests in self.owners.items()
            },
            "rules": self.rules_by_test,
            "seams": {
                rule: {"resolved": True}
                if seam.kind in ("codes", "class")
                else {"reason": seam.reason, "final": seam.kind == "unresolved"}
                for rule, seam in self.state.items()
            },
        }


class _FrameArg:
    """A frame's first argument, read only when needed (``f_locals`` costs)."""

    __slots__ = ("frame", "name")

    def __init__(self, frame: Any, name: str | None) -> None:
        self.frame, self.name = frame, name

    def get(self) -> Any:
        if self.name is None:
            return _MISSING
        return self.frame.f_locals.get(self.name, _MISSING)


class _Value:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def get(self) -> Any:
        return self.value


def _defining_class(code: Any, f_globals: dict[str, Any]) -> tuple[Any, bool]:
    """The class whose body defines ``code``, and whether it is a static method there.

    From ``co_qualname``: a class part, none of it under ``<locals>``, found from the
    module's globals. ``(None, False)`` for anything else.
    """
    parts = code.co_qualname.split(".")
    if len(parts) < 2 or "<locals>" in parts:
        return None, False
    obj = f_globals.get(parts[0])
    for part in parts[1:-1]:
        obj = vars(obj).get(part) if isinstance(obj, type) else None
    if not isinstance(obj, type):
        return None, False
    return obj, isinstance(vars(obj).get(parts[-1]), staticmethod)


def _resolve_seam(path: str) -> _Seam:
    """Resolve a seam's dotted path with ``inspect.getattr_static``, never importing anything.

    ``pending`` while no module on the path is in ``sys.modules``, or while a name is missing
    from a module (it may be a submodule not imported yet).
    """
    import inspect
    import types

    parts = path.split(".")
    for i in range(len(parts), 0, -1):
        module = sys.modules.get(".".join(parts[:i]))
        if module is not None:
            break
    else:
        return _Seam("pending", reason=f"no module of {path} was imported during the stats run")
    obj: Any = module
    for j, part in enumerate(parts[i:], start=i):
        try:
            obj = inspect.getattr_static(obj, part)
        except AttributeError:
            where = ".".join(parts[: j + 1])
            if isinstance(obj, types.ModuleType):
                return _Seam("pending", reason=f"{where} was not found")
            return _Seam("unresolved", reason=f"{where} was not found")
    if isinstance(obj, type):
        return _Seam("class", cls=obj)
    if isinstance(obj, property):
        codes = [c for f in (obj.fget, obj.fset, obj.fdel) if f is not None for c in _codes_of(f)]
        return _Seam("codes", codes=tuple(codes))
    func = _unwrap_descriptor(obj)
    if isinstance(func, types.FunctionType):
        return _Seam("codes", codes=tuple(_codes_of(func)))
    return _Seam(
        "unresolved",
        reason=f"{path} is a {type(obj).__name__}, not a function, method, property or class",
    )


def _codes_of(func: Any) -> list[Any]:
    """A function seam's codes: its own, its ``__wrapped__`` chain's, and its mutmut original.

    mutmut's trampoline wrapper (``functools.wraps`` of the original) is left out: every
    mutated function shares its code. In a mutated file the original never runs; its
    ``__mutmut_orig`` copy does.
    """
    from mutmut.mutation import trampoline
    from mutmut.mutation.trampoline_templates import mangle_function_name

    wrapper_file = trampoline.__file__
    codes: list[Any] = []
    seen: set[int] = set()
    current = func
    mutated = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        code = getattr(current, "__code__", None)
        if code is not None:
            if code.co_filename == wrapper_file:
                mutated = True
            else:
                codes.append(code)
        current = getattr(current, "__wrapped__", None)
    if mutated:
        module = sys.modules.get(getattr(func, "__module__", None) or "")
        parts = getattr(func, "__qualname__", "").split(".")
        orig: Any = None
        if module is not None and len(parts) == 1:
            key = mangle_function_name(name=parts[0], class_name=None)
            orig = vars(module).get(key + _ORIG_SUFFIX)
        elif module is not None and len(parts) == 2:
            cls = vars(module).get(parts[0])
            if isinstance(cls, type):
                key = mangle_function_name(name=parts[1], class_name=parts[0])
                orig = vars(cls).get(key + _ORIG_SUFFIX)
        code = getattr(_unwrap_descriptor(orig), "__code__", None)
        if code is not None:
            codes.append(code)
    return codes


def _ownership_hook(original: Callable[..., Any], ownership: _Ownership) -> Callable[..., Any]:
    """A ``record_trampoline_hit`` that runs mutmut's own, then records ownership.

    A hit while ``ownership.hit`` runs is the recorder's own doing, never the test's: it
    gets mutmut's recording only. Without that, a recorder whose own code is mutated (when
    Mutineer mutation-tests a change to this module) calls itself until ``RecursionError``.
    """
    busy = False

    def record_trampoline_hit(name: str, caller: str | None = None) -> None:
        nonlocal busy
        original(name, caller=caller)
        if busy or ownership.test is None or not ownership.wanted:
            return
        busy = True
        try:
            ownership.hit(name, sys._getframe(1))  # mutmut's trampoline
        finally:
            busy = False

    return record_trampoline_hit


def _ownership_plugin(ownership: _Ownership) -> Any:
    """A stats-session pytest plugin that tells ``ownership`` which test is running."""
    import pytest

    class Ownership:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_protocol(self, item: Any, nextitem: Any) -> Any:
            rules = [str(a) for mark in item.iter_markers("rule") for a in mark.args]
            ownership.start_test(_test_id(item.nodeid), rules)
            try:
                yield
            finally:
                ownership.end_test()

    return Ownership()


def _test_id(nodeid: str) -> str:
    """mutmut's test id: the node id without a ``mutants/`` prefix."""
    return nodeid.removeprefix("mutants/")


def _merge_owners(
    seams: dict[str, str],
    payloads: list[dict[str, Any]],
    tests_by_function: dict[str, set[str]],
) -> dict[str, Any]:
    """The owners file's content from each stats child's payload and mutmut's merged test map.

    Seamed ownership comes from the payloads. A rule without a seam, or whose seam resolved
    in no child, owns every function its tests cover, as without ownership.
    """
    owners: dict[str, dict[str, set[str]]] = {}
    rules_by_test: dict[str, list[str]] = {}
    resolved: set[str] = set()
    reasons: dict[str, tuple[bool, str]] = {}
    for payload in payloads:
        for function, tests in payload["owners"].items():
            for test, rules in tests.items():
                owners.setdefault(function, {}).setdefault(test, set()).update(rules)
        rules_by_test.update(payload["rules"])
        for rule, seam in payload["seams"].items():
            if seam.get("resolved"):
                resolved.add(rule)
            else:
                # a final reason beats "not imported here"; then the smallest, so every
                # isolation mode writes the same file
                candidate = (not seam["final"], seam["reason"])
                if rule not in reasons or candidate < reasons[rule]:
                    reasons[rule] = candidate
    unresolved = {
        rule: reason for rule, (_, reason) in sorted(reasons.items()) if rule not in resolved
    }
    for rule in seams:
        if rule not in resolved and rule not in unresolved:
            unresolved[rule] = "it was not looked up during the stats run"
    for function, tests in tests_by_function.items():
        for test in tests:
            plain = [r for r in rules_by_test.get(test, ()) if r not in seams or r in unresolved]
            if plain:
                owners.setdefault(function, {}).setdefault(test, set()).update(plain)
    return {
        "owners": {
            function: {test: sorted(rules) for test, rules in sorted(tests.items()) if rules}
            for function, tests in sorted(owners.items())
            if any(tests.values())
        },
        "unresolved": dict(sorted(unresolved.items())),
    }


def _owning_first(tests: Sequence[str], owning: Any) -> list[str]:
    """``tests`` with those in ``owning`` first, keeping the order inside each group."""
    return [t for t in tests if t in owning] + [t for t in tests if t not in owning]


def _forget_mutineer() -> None:
    """Drop Mutineer's own modules before mutmut runs any test.

    ``python -m mutineer.engine._launch`` imports the ``mutineer`` package from where it is
    installed. mutmut puts ``mutants/src`` first on ``sys.path`` for the tests, but a module
    already in ``sys.modules`` is never imported again, so when the project under test is
    Mutineer itself its tests would run the original code and never reach a mutant. For any
    other project this changes nothing: the launcher uses no Mutineer module after this.
    """
    for name in list(sys.modules):
        if name == "mutineer" or name.startswith("mutineer."):
            del sys.modules[name]


if __name__ == "__main__":
    main(sys.argv[1:])
