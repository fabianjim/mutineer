# Mutineer: instructions for coding agents

Mutineer checks whether agent-written work is really done before it merges. It runs
mutation testing (via mutmut 3.8) scoped to a diff, separates promised behaviour (rules)
from implementation detail, and catches tests that were weakened to get green.

## How to work here

- The code and the tests are the reference for how things behave; this file holds the
  invariants they must keep.
- Stay inside the scope you were given. If you need to change something outside it, stop
  and say so instead of working around it.
- When a choice belongs to the human (a contract, a dependency, a rule), investigate, bring
  the options with evidence and a recommendation, and wait for an answer.

## How Mutineer works

`mutineer run` takes the diff from `git merge-base <base> HEAD` to the files on disk
(uncommitted and untracked files count), runs tamper detection on the changed tests,
collects the rule map with pytest, runs mutmut on the changed functions (once), triages the
mutants, and renders one verdict. When nothing the verdict depends on changed since the last
`run`, `run` shows the stored verdict without running pytest or mutmut (`--no-reuse` always
runs); `fresh` says whether it would, without running anything. `recheck` reruns the
agent's undisputed survivors; `dispute` (agent) and `resolve` (human) manage `.mutineer/disputes.toml`; `rules check`
validates the rules file; `rules propose`/`reject` (agent) manage
`.mutineer/proposals.toml`; `rules accept`/`dismiss` (human) turn proposals into rules and
record answers; `init` writes a template and never overwrites, and with `--agent` installs
the skill and merges the Stop hook into `.claude/`, `.agents/skills/` or `.codex/`;
`hook stop` is that hook. `init` and `rules accept` are the only commands that write
outside `mutants/` and `.mutineer/`; `fresh` writes nothing. Invariants and the reasons
for them:

- **Promises over details.** Only behaviour named in `.mutineer/rules.toml` is protected.
  A survivor in code no rule covers is a question for a human, never work for the agent,
  because agents told to kill such mutants write tests that pin implementation.
- **Rule ids are never deleted**, only retired (`status = "retired"`); a deleted id is exit 4.
- **A rule test** carries `@pytest.mark.rule("ID")` on the function, its class or the module
  `pytestmark`. Rule-test identity has two sources: static (`testscan.py`, libcst), for
  tamper detection, because it must read the base version without running it; and runtime
  (the pytest plugin's rule map), for triage, because it sees node ids as mutmut does.
- **Tamper tier comes from the base markers.** A changed rule test is BLOCK, or WARN when
  every rule it guards changed in the rules file in the same diff; an implementation test
  is INFO. One finding per test.
- **Coverage is per function, ownership per seam:** mutmut maps tests to functions; in
  mutmut's stats run Mutineer also records which rules own each changed function per
  test. A rule owns a function in one of its tests when, as the function is entered, a
  frame of the rule's seam is on the call stack, the function's own frame included: a
  function or method seam's code, or, for a class seam, a method (inherited included)
  running on an instance or subclass of it. Constructors (`__init__`, `__new__`,
  `__post_init__`) pass ownership to nothing they call; one defined in the seam class
  owns its own lines. A rule with no seam, or a seam that doesn't resolve to a function,
  method, property or class at runtime, owns every function its tests cover. A
  rule-covered function is a changed function some rule owns.
- **One mutation pass:** all mutants of changed functions against all tests, owning rule
  tests first in every pytest session but the stats run. mutmut stops a mutant's session at
  the first failure, so a session whose first failing test owns the mutant's function exits
  40, and each rule-covered mutant's `"rule"` result is derived from that: 40 killed, 1
  (another test failed, every owning test passed) survived, anything else the same as its
  `"all"` result. `recheck`'s rule pass orders and counts the same way; it runs rule tests
  only and selects them with
  `-p mutineer --mutineer-rule-only`, never with `-m`: pytest keeps only the last `-m`, so
  adding one would drop the project's own.
- **Triage:** survived in both results → `survivor_rule` for the agent (WARN); caught only by
  an implementation test → `guarded_by_impl_only` for a human; not owned by any rule →
  `survivor_unowned` for a human; timeouts and other unclear results count in no score.
  A finding's rules are the owning rules; a mutant's `"rule"` result is killed only when a
  test that owns its function fails first (exit 40).
  A disputed `survivor_rule` is `mutant_disputed` for a human (WARN while open, INFO and in
  no score once confirmed; rejected, it is a `survivor_rule` again). A dispute is keyed by
  the mutmut function name plus the original and mutated text, never the mutant number.
  A test left out of every session (`unrunnable_tests = "skip"`) is `test_not_run` for a
  human (WARN for a rule test, else INFO), and a survivor it may cover names it, so the
  agent writes a test that runs instead of changing that one.
- **The Stop hook** (`hook stop`) blocks only when the agent report has a `next_command`;
  never on `stop_hook_active`, a human-only finding or its own error, so it can't trap the
  agent. It always exits 0 with one JSON object on stdout. The skill `init --agent`
  installs ships in `src/mutineer/skill/`; a test checks every command in its SKILL.md.
- **`--format agent`** follows `models.AgentReport`, checked in as
  `docs/schema/agent.schema.json` (`scripts/export_schema.py`).
- **Growing the ledger.** Agents propose (`rules propose`) and never mark a test with an
  id that isn't accepted: triage takes rule ids from ownership (intersected with the rule
  map), and
  `--mutineer-rule-only` keeps any marked test, so it would send `survivor_rule` work and
  raise `unknown_rule_id`. Proposals are keyed by rule id, answers (`rules dismiss`) by
  mutmut function name. Answered findings stay in the report, under "Already answered".
  `accept` and `dismiss` refuse without a TTY unless `--yes` is passed; that is a
  convention, and the guard is visibility: `rules_file_changed` and `answer_added`.
- **Changed code mutmut can't mutate is reported, never hidden** (`unmeasured_change`:
  decorated functions, module-level code, files outside `source_paths`, excluded files,
  functions with no mutants), and is left out of every score.
- **mutmut, as verified for 3.8.1** (details in `docs/mutmut.md`):
  - never call it with an empty `only_mutate`: that means "mutate everything"; with no
    mutable changed function, run the baseline with pytest instead, so a broken suite
    still blocks;
  - delete `mutants/` before every mutmut run: its cache gives wrong answers across
    branches and passes. Deleted or renamed tests keep running from `mutants/tests/`,
    a test whose body changed keeps its old test map, and a file copied unmutated earlier
    fails a later run with `nothing matches`. Mutants requested by name always rerun.
    `run` and `recheck` (and so `hook stop`) also remove it when they finish, in a
    `finally` that never raises, because the user's plain `pytest` collects mutmut's copy
    of `tests/` there; the engine itself leaves it for its callers;
  - read `.meta` exit codes, `mutmut-stats.json` and `mutmut show` right after each pass
    of `run` and `recheck` (the next one overwrites them), only for the names requested;
    never use `mutmut results`;
  - run mutmut's forced-fail run on the requested functions' covering tests only, and skip
    it when there are none; always skip the clean run: it passes whenever stats did,
    because no test runs in the process the mutants start from;
  - split the stats run round-robin over `min(max_children, 4, tests)` children; under
    `fork` run the listing, even one chunk, and the forced fail in a forked child, because
    every mutant forks from the launcher: a test run there would run a second time in each
    mutant.
    A split can fail a suite with test pollution, which Mutineer doesn't support. After the
    mutants, rerun unmutated the covering tests of each function with no survivor, as its
    mutants ran them, because pollution inside one stats child kills every mutant of such
    a function falsely; a failure is a failing baseline;
  - every session mutmut starts imports the tests again and is given them by id, so a
    test whose parametrize ids change between imports (time, randomness, a counter, a value
    the mutated code computes, or `ids=` ids pytest escapes again in a second session in
    one process: `\u03bc` becomes `\\u03bc`) is found by its parametrize index: the
    rule-map collection's case map goes to the launcher, and each session gives a test's
    items whose ids aren't listed the listed id with the same indices, when the test has as
    many items and no item has that id. The exact id comes first, because a set's or a
    glob's order changes between processes and its ids don't. So mutmut, ownership and
    triage all name tests by the rule map's ids, and a mutant's session runs the test with
    the value the mutant computes. A test whose number of cases changes too can't be
    found, and `[tool.mutineer] unrunnable_tests` decides. `"skip"` (the default): a
    session that doesn't find it runs again at once without it, every later session
    leaves it out, and it is a `test_not_run`; `recheck` reports the tests either pass
    left out. `"stop"`: a session without a mutant exits 41 instead of mutmut's error, and
    the run is a failing baseline naming the test. Either way a mutant's session that
    doesn't find it counts as a kill, because the mutant may have changed the number of
    cases, and those ids are rerun without a mutant to tell the two apart; under `"skip"`,
    when the test went unfound without a mutant too, the session's result without it
    counts instead.
    With a `STALE_IDS` or `POLLUTED_KILLS` line in the output the agent report says stop,
    with no `next_command`; Mutineer runs nothing extra to find a cause;
  - give every pytest session mutmut starts its own basetemp, unless the project sets one:
    sessions sharing pytest's default temp root crash in its cleanup when they finish
    together, and the crash becomes a false kill or timeout;
  - map exit codes to statuses yourself; use per-function globs, because an exact name
    raises `KeyError` when its function has no stats entry;
  - `engine/_launch.py` is the only module touching mutmut internals; it overrides mutmut's
    config in memory (the user's config is never edited) and drops `mutineer*` from
    `sys.modules` so Mutineer can mutation-test itself.
- **Reuse:** `run` reuses the last verdict only when its fingerprint (`fingerprint.py`)
  matches the stored one. The inputs and why each is there are in that module's
  docstring; a missed input gives a wrong verdict, which is worse than a slow run. A
  fingerprint is stored only when it didn't change during the run, and `recheck` clears
  it, because its merged verdict can differ from a fresh run's.
- **Round cap:** `rounds` in `last-run.json` counts the rounds spent on the same
  survivors, and `recheck` (exit 3) and `hook stop` (its "a human should review" message)
  stop at `max_rounds`, so no mix of `run`, `recheck` and `hook stop` resets it. A
  `recheck` that reruns survivors adds a round. A full `run` keeps the count when one of
  its survivors (or open disputes) is a stored one, keyed like disputes with each line
  compared by its syntax tree, so formatting and comments don't make it new; it adds a
  round only when the stored pass was a `run` too, because `hook stop` runs `run` after
  every `recheck`. Only new survivors start a new count. A `run` that measures no
  survivors (`--no-mutation`, a failing baseline) carries the count and keys over.
- **Verdict:** `block` if any finding is BLOCK, else `warn` if any is WARN, else `pass`;
  INFO never changes it. A failing baseline, including a suite pytest can't collect, is
  BLOCK. Exit codes: 0 pass or warn, 1 warn with `--strict`, 2 block, 3 `recheck` round
  cap, 4 Mutineer could not run (config, unknown base, deleted rule, usage error).
- **The fixture** (`tests/fixtures/make_fixture.sh DIR`) builds the toy `shop` repo with
  branches `main`, `agent`, `agent-gap`, `agent-tamper` and `agent-tamper-approved`. Their
  expected verdicts are asserted in `tests/e2e/verdict/test_verdict_e2e.py`.

## Rules

- Python 3.11 is the minimum; nothing newer than 3.11 in `src/`. Develop on 3.14
  (`.python-version`; `uv` installs it).
- Runtime dependencies are fixed: mutmut `>=3.8,<3.9`, pytest, libcst, pydantic, typer,
  rich. No new ones without asking. No LLM calls.
- Data contracts in `src/mutineer/models.py` and `errors.py` change only additively (new
  optional fields, new enum members, new models). Say so in your result.
- If you change one of the invariants under "How Mutineer works", update it here in the same
  change. Don't add other docs; they go stale. The exception is an ADR in `docs/adr/` for a
  decision the code can't show.
- Test promised behaviour through public entry points. Don't assert on private names or
  mock call arguments unless the test is about that internal detail.
- Fix bugs test-first: a test that reproduces the bug and fails before your change.
- Tests that prove a rule in `.mutineer/rules.toml` carry `@pytest.mark.rule("<ID>")`. Never
  weaken, skip or delete one without the human changing that rule. Mutineer blocks it.
  Never edit `.mutineer/rules.toml` yourself; propose rules with `mutineer rules propose`,
  and never run `rules accept`, `rules dismiss` or `resolve`. Mark a new test that proves
  an accepted rule with that rule.
- Never assert on mutmut mutant numbers (`__mutmut_3`); assert on the mutated source text.
- Unit tests go in `tests/unit/`; end-to-end tests in `tests/e2e/`, marked
  `@pytest.mark.slow` and built on `tests/fixtures/make_fixture.sh`. An e2e test that
  repeats a run to catch a race is also marked `@pytest.mark.stress`: the stress tier, kept
  out of the slow tier because it is long and only catches a regression some of the time.
- The suite runs in parallel with pytest-xdist (`-n auto`) on the command line only, never
  in `addopts`: Mutineer and mutmut run pytest with the project's `addopts`, and `-n` there
  makes `uv run mutineer run` on this repo a failing baseline.
- Mutineer must never write outside `mutants/` and `.mutineer/` in a user's project,
  except in the explicit human commands `init` (`.gitignore`; with `--agent`, `.claude/`,
  `.agents/skills/`, `.codex/`) and `rules accept` (the rules file, rule markers in tests).
- Every pytest session Mutineer starts (rule-map collection, the baseline and mutmut's
  sessions in the launcher) gets what `pytest_sessions.py` sets, which says why:
  `PYTHONDONTWRITEBYTECODE=1`, `NO_COLOR=1`, no `PYTHONSAFEPATH`, stdin `/dev/null`,
  output decoded with `errors="replace"`, and pytest's cache in a new empty dir outside
  the project for each session (never `-p no:cacheprovider`: a project's `--lf`, `--ff`,
  `--nf` or `--sw` needs the plugin; sessions that run rule tests first turn `--nf` off,
  because on an empty cache it would reorder every test). Sessions in the project root
  also pass `--rootdir=. --ignore=mutants`. `tests/e2e/shapes/test_pytest_sessions_e2e.py`
  checks every session. Subprocesses use `sys.executable`.
- Experiments go in a temporary directory or a fixture copy, never in this repo's tracked
  files.
- No `#` comments in Python (`docs/adr/0001-no-code-comments.md`); tool directives
  (`# type: ignore[...]`, `# noqa`, `# pragma: ...`) are the exception. A decision the code
  can't show goes in an ADR; a hack is fixed or raised as an issue, never excused in a
  comment. `scripts/check_comments.py` ratchets the comments left in
  `scripts/comment_baseline.json`: never raise a count, and after deleting comments run it
  with `--update`. Docstrings can be normal sentences.
- Don't commit, branch or open PRs; the human does that.
- Commit messages and PR titles follow Conventional Commits: `type(scope): subject`, with
  type `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `style`, `build`, `ci` or `chore`,
  and an optional scope naming the area (`engine`, `cli`, `tamper`, …).

## Before you say you're done

```console
uv run ruff check
uv run ruff format --check
uv run mypy src
uv run python scripts/export_schema.py --check
uv run python scripts/check_comments.py --check
uv run pytest -n auto -m "not slow"
uv run pytest -n auto -m "slow and not stress"   # if you touched the engine, the CLI or e2e tests
uv run pytest -n auto -m stress                  # if you touched how mutmut's pytest sessions start
uv run mutineer run --no-mutation
```

Run each one, and the full `uv run mutineer run`, through `uv run python scripts/checks.py
<command>`: it saves the result under a key from the tree's content and the merge-base, and
on the same files prints a saved pass instead of rerunning (`--list` shows them).

Report any failure with its output. CI runs the fast tier on every push and pull request,
and the slow and stress tiers on `main`. The full `uv run mutineer run` mutation-tests your
diff and takes several minutes on a large one; run it when you change behaviour.
