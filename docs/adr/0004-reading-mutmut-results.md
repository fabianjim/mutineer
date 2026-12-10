# 0004. How mutmut's results are read

Status: accepted, 2026-12-10

## Context

`engine/mutmut_engine.py` runs mutmut through the launcher and turns its files and output
into `EngineRun` results. AGENTS.md lists the rules for reading them; these are the ones it
doesn't.

## Decision

- Before each pass Mutineer deletes `mutmut-stats.json`, so mutmut builds a fresh test map
  for that pass's test selection.
- When no changed function has a test, mutmut stops early, but it has already written the
  generated mutants (untested, exit code `None`), so their names are known. Each is
  reported as `no_tests`, as mutmut does when only some functions are untested, so untested
  code always lowers `diff_score`. There are no rule results, because nothing is
  rule-covered.
- A mutant's `mutmut show` diff has one hunk; anything after it is ignored.
- The engine fills a mutant's original and mutated text only for results that weren't
  killed. A mutant killed in the "all" pass has its text on the rule-pass record, so triage
  reads it from whichever record has it.

## Consequences

- A run with no tested function still scores, instead of reporting nothing.
