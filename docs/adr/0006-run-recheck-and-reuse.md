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
- A round is a pass that measures the same survivors again: a `recheck` that reruns
  survivors, or a full `run` right after another `run`. A `run` after a `recheck` costs
  none, because `hook stop` runs `run` after every `recheck` and would count that round
  twice. Re-triaging the stored run with the current ledger, a reused verdict, and a `run`
  that measures no survivors (`--no-mutation`, a failing baseline) are free.
- A full `run` keeps the round count while one of its survivors (or open disputes) is a
  stored one, so running again can't reset the cap. Survivors are keyed like disputes
  (mutmut function name, original and mutated line), with each line compared by its
  syntax tree, so formatting and comments don't make a survivor new. Only new survivors
  start a new count. The keys are stored as raw text and normalised when compared, so
  the normalisation can change without invalidating stored files. A function hash was
  rejected: one dead line in a surviving function would reset the count.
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
- Renaming a function, or splitting or joining a survivor's line, makes its survivors look
  new and starts a new count. Identical line text whose meaning changed elsewhere counts as
  the same survivor.
