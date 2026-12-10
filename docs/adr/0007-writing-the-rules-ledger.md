# 0007. How the rules ledger is written

Status: accepted, 2026-12-10

## Context

`rules propose` writes `.mutineer/proposals.toml`; `rules accept` writes the rules file and
rule markers in tests, one of the two commands allowed to write outside `mutants/` and
`.mutineer/` (AGENTS.md).

## Decision

- `rules accept` writes the rules file before the markers. An interrupted accept leaves at
  worst an unguarded rule, never a marker with an unknown id.
- Test files are rewritten as bytes, so their line endings survive.
- `rules propose` works without a rules file, so proposals can bootstrap a project that
  has none yet.

## Consequences

- An interrupted accept is fixed by running it again; it never leaves the suite with a
  marker the rule map rejects.
