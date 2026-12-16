# 0012. Finding a parametrized test whose id changed

Status: proposed, 2026-12-15

## Context

Every pytest session Mutineer starts runs in a process of its own: the rule-map
collection, mutmut's listing, the stats children, the forced fail, each mutant, the
unmutated checks and `recheck`'s rule pass. Each one imports the test modules again and,
except the collections, is given its tests by node id. A test whose parametrize ids are
built at import (from the clock, randomness, a counter, or a value the mutated code
computes) gets other ids in every session, pytest finds no test by the id it is given,
and it ends the whole session with its usage error (exit 4). Under `forkserver` the same
happens to ids given with `ids=`: the fork server's warm-up collection makes every
mutant's session the second one in its process, and pytest escapes those ids again there
(`μ` becomes `\\u03bc`).

Two things stay the same across imports: the test's function node id (the node id
without its parametrize id) and the case's parametrize index, `item.callspec.indices`.
The index alone isn't enough: for values whose order changes between processes (a set,
since `PYTHONHASHSEED` isn't fixed, or a glob) the index names another value in each
process, while their ids, being stable strings, name the right one.

## Decision

**One source of names: the rule-map collection.** The `--collect-only` session that
collects the rule map also writes, for each parametrized item, its function node id, its
`callspec.indices` and the number of items that function has, all taken before any
deselection. The engine hands this case map to the launcher in a file (a launcher
argument, stripped before mutmut reads `sys.argv`, like the ownership seams). The
launcher loads it into a global before mutmut starts, so every process mutmut forks (the
listing, the stats children, the forced fail, the fork server and its mutants, the
unmutated checks) inherits it without reading anything. `recheck` passes the map of its
own collection.

**Translation at collection, in every session mutmut starts.** The plugin the
`execute_pytest` wrapper already adds to every session wraps
`pytest_make_collect_report`. Before pytest matches the requested ids against a
collector's items, it looks at each function of the case map that the collector made
items for. When that function has as many items as in the map, each item whose own id is
not in the map is renamed to the mapped id with the same indices, unless one of the items
already has that id. Renaming sets the item's `name` and its node id. pytest then finds
the requested id itself: mutmut's arguments, the order of the tests, `-x`, the project's
deselection and every other plugin see an ordinary session.

**The exact id comes first.** An item whose id is in the map keeps it, and an id an item
already has is never given to another one. So a set-parametrized test, whose ids are
stable, runs the case its id names in every session, whatever index that case has there.
When the number of items differs, or no item has the mapped indices, nothing is renamed:
the id stays missing and the session ends as before.

**Names agree because there is only one set of them.** mutmut's listing session renames
too, so the ids it lists, and every id later sessions report, are the rule map's ids:
mutmut's test map and durations (its stats plugin reads `item.nodeid`), the ownership
recorder's current test, the owners the rule-first plugin moves first, the tests of each
unmutated check, the owners file, its intersection with the rule map in the engine, and
triage. Nothing is translated after the run.

**A mutant's session runs the test.** The renamed case runs under the mutant and gives a
real result, also when the mutant computed the parametrize value: the case runs with the
value the mutated code gave. A missing id under a mutant is still counted as a kill only
when the mutant changed the number of cases.

**The escaped-ids handling stays, for its other reason.** Under `fork` the listing still
runs in a forked child, because a test run in the launcher would run again in every
mutant. Ids pytest escapes twice (under `forkserver`, after the warm-up collection) are
now found by their index.

Rejected:

- Rewriting each parametrized id in `execute_pytest`'s arguments to its function node id,
  with a plugin keeping the wanted indices. The launcher can't know which ids are missing
  without collecting, so every id would be rewritten: pytest would run the tests in the
  function's order instead of the order mutmut gives, and items would keep the session's
  own ids, so mutmut's stats plugin, the ownership recorder, the rule-first plugin and the
  unmutated checks would each have to translate them back.
- Running the session again after exit 4, in the same process: the second session reuses
  the imported modules, escapes `ids=` ids again and repeats the project's session hooks.
- Collecting again inside the session when pytest raises its usage error: it needs
  pytest's private session API.
- Fixing the ids where pytest makes them (`pytest_make_parametrize_id`): pytest doesn't
  call it for ids given with `ids=`, and it is told neither the test nor the index.
- mutmut's listing as the source of names: the rule map, collected in its own session,
  would then need translating to mutmut's names after every run, from a second case map.
- The index alone: wrong for sets and globs.

## Consequences

- Renaming writes pytest's private node id (`_nodeid` before pytest 9.2, the `NodeId` in
  `_id` from 9.2). A test must pin renaming on every pytest version Mutineer supports.
- A renamed test is reported under the id it had when the rule map was collected, while
  it ran with the values of its own import.
- The rule-map collection becomes an input of every mutmut run.
- A test whose number of cases changes between imports still can't be found; that needs
  its own decision.
