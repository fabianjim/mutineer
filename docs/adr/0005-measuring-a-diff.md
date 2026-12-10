# 0005. How a diff is measured

Status: accepted, 2026-12-10

## Context

`gitdiff.py` turns `git diff` into hunks; `engine/functions.py` maps them to the functions
mutmut can mutate, and reports the rest as `unmeasured_change` (AGENTS.md).

## Decision

- For a pure deletion git reports `+N,0`, the line before the deletion point. Mutineer
  stores `N + 1`, the line after, so the hunk lands in the code that is left.
- A pure deletion inside a function changes that function. Deleted module-level code
  leaves nothing to measure, so it is not reported.
- mutmut copies files libcst can't parse unmutated, so a change in one is reported with
  the reason `no_mutants`.

## Consequences

- Deleting lines from a function puts that function's mutants in scope, even though no
  line in it was added.
