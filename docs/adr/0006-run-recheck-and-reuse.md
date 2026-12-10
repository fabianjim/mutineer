# 0006. State across run, recheck and reuse

Status: accepted, 2026-12-10

## Context

`run` stores its result in `.mutineer/last-run.json`; `recheck` reruns from it and `run`
reuses it when the fingerprint matches (AGENTS.md, "Reuse").

## Decision

- `run` stores the base ref it was given, because `recheck` reads it.
- `run` stores no fingerprint when the inputs changed during the run: an edited file may
  not match the result.
- `recheck` doesn't rerun a mutant that an open or confirmed dispute matches: it waits for
  a human.
- Only a rerun costs a round. Re-triaging the stored run with the current ledger is free.
- `recheck` clears the fingerprint: its merged verdict can differ from a fresh run's, so
  the next `run` is always real.
- When the suite fails during `recheck`, the last good results stay, so the next recheck
  retries the same mutants once the suite passes again.
- `rules check` skips the comparison with the base when the default base (`main`, else
  `master`) doesn't resolve; a base named with `--base` or `[tool.mutineer] base` that
  doesn't resolve is an error.
- The fingerprint reads what mutmut copies besides any configured `also_copy` (`tests/`,
  `test/`, `setup.cfg`, `pyproject.toml` and lock files). It skips mutmut's `.meta` files,
  which mutmut rewrites in its copy of the sources after every mutant.
- Fingerprint values go into the hash in a fixed order and without key names: they only
  feed the hash.

## Consequences

- Adding a fingerprint input changes every stored fingerprint, so the next run is real.
