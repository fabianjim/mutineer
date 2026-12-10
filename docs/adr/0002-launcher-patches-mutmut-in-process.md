# 0002. The launcher patches mutmut in process

Status: accepted, 2026-12-10

## Context

`engine/_launch.py` is the only module that touches mutmut internals (AGENTS.md). It
imports mutmut 3.8 in the launcher process and replaces some of its functions before
mutmut's CLI runs. mutmut runs mutants in forked children, under either `fork` or
`forkserver`, and several of its behaviours are only safe in one process or the other.

## Decision

**Imports.** `_forget_mutineer` drops `mutineer*` from `sys.modules` before mutmut is
imported, so Mutineer can mutation-test itself. Anything Mutineer needs after that is
bound before the call. mutmut's CLI is imported only after the config override is applied,
so it reads the overridden config.

**pytest stays out of the launcher.** Under `forkserver` every mutant forks from the
launcher, so the launcher never imports pytest: pytest is imported inside the children,
and test runners are built there. Under `fork` the test listing also runs in a child: a
pytest session in the launcher makes every later session in its forks escape the ids
pytest stored on a parametrize mark again.

**Process exit.** click ends a normal run with `SystemExit(0)`; anything else is mutmut
failing, or a forked child that escaped. Forked children leave through `os._exit`; only the
launcher's own pid removes the temporary directory its children share.

**Test selection.** `tests_for_mutant_names` returns a list, not a set, because pytest
runs the tests in the order given: by duration, then id. No names means every mutant, so
every test. Mutineer asks for per-function globs; mutmut's keys never contain the glob
suffix, so its own match finds nothing and Mutineer matches the keys with `fnmatch`.
`covering` holds the covering tests once mutmut asks for them, and is `None` when the run
isn't scoped.

**Forced fail.** It runs the covering tests only. With no covering test no mutant will
run, so it returns 1. If the covering tests swallow the forced failure (exit 0), it falls
back to mutmut's own forced fail over every test, as mutmut does.

**Stats split.** Ownership comes back only through a split child's payload, so with
ownership on the stats run is always split. With no test ids it is one empty chunk,
mutmut's own "every test", which fails as mutmut always did. Several children can report
the same function: every caller edge is kept. The launcher reads each child's pipe to the
end before waiting on it, because a child blocks on a full pipe. If the launcher fails half
way it closes the pipes left and kills the children it has not reaped, whose pids are
still theirs.

**Unmutated check.** After the mutants, the covering tests of each function with no
survivor rerun without a mutant (`set_mutant_under_test("")`, mutmut's value for its clean
run). `_CHECK_FUNCTION` is set in that forked child only, for the rule-first plugin. The
tests run in the order the function's mutants got: `ForkServerRunner` sends `list(tests)`
of the same set, and `ForkRunner.submit` sorts that list by duration (a stable sort). Every
function sharing one list gets the same order, so the check passes the first of them.

**Stale ids.** Every process can append to the stale-ids file; the launcher reads it once
mutmut is done, then reruns without a mutant the ids pytest found no test by, so ids that
change on every import are reported as such. In a mutant's session a stale id is a kill
either way, because the mutant may have changed the ids. A rerun of stale ids only tells
whether pytest finds them, so exit 0, 5 and `EXIT_STALE_IDS` are all expected there.

**Rule-first plugin.** The first failure is the first failed report of mutmut's `-x`
session; pytest reports an xfail as skipped, so it is not a failure.

## Consequences

- Every patch is tied to mutmut 3.8 (`>=3.8,<3.9`); a new mutmut version means checking
  each of the above against its source (`docs/mutmut.md`).
- Code that runs in the launcher must not import pytest, even indirectly.
