# 0011. Test suite and repository tooling

Status: accepted, 2026-12-10

## Context

Mutineer mutation-tests itself, runs its own e2e tests against fixture repos and a corpus
of real repositories, and is checked in CI on runners with no git configuration.

## Decision

**Git in tests and the corpus.** Test repos and `scripts/corpus.py` commit with a fixed
identity and no user or system git config (signing, hooks), because CI runners have none
and a developer's config must not change the result.

**Corpus.** humanize's changes are upstream commits cherry-picked with `-n`: `small` is
e46732e (`metric()`), `medium` is ffdf407 (`lists.py`). humanize reads its version from
git through hatch-vcs, which a shallow clone may not give, so the build sets
`SETUPTOOLS_SCM_PRETEND_VERSION`. The corpus environment is keyed on Mutineer's
`pyproject.toml` too, because a new runtime dependency needs a new install.

**Oracles.** `writes_only_under_mutants_and_mutineer` runs first, so nothing another
oracle runs (plain pytest) counts as the command's writes. `survivor_survives_in_source`
runs last, because it edits a source file and then restores it.

**The basetemp race.** `tests/e2e/test_basetemp_e2e.py` repeats its run 6 times. The race
is random: before the fix about 1 run in 7 had a wrong status (7 of 80 runs over both
isolations), after it none did in 40. A few rounds make a regression likely to show without
slowing the suite much.

**Self-mutation.** When Mutineer mutation-tests itself, the ownership recorder's own code
is trampolined: recording a hit makes another hit, which must get mutmut's recording only,
never Mutineer's. The recorder's tests count only hits outside `mutineer.*` for the same
reason.

**pyproject.toml.**

- The sdist is an allowlist, so nothing local or untracked ends up in it.
- mutmut runs unit tests only: the e2e tests build fixture repos and run mutmut themselves.
- mutmut copies `.mutineer` and `docs/schema` into `mutants/`, because unit tests read
  them from the project root and mutmut runs them from `mutants/`.
- ruff skips `docs` and `.agents`: they are read-only reference material, and ruff also
  formats Python blocks inside Markdown.
- ruff allows the confusable `ǁ`: it is mutmut's method separator (U+01C1), which looks
  like a pipe on purpose.
- bugbear treats `typer.Option` and `typer.Argument` as immutable calls, because typer
  declares options as call defaults.

## Consequences

- A change to any of these is a change to how much the suite can be trusted, not a
  refactor.
