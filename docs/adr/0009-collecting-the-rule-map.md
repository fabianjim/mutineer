# 0009. How the rule map is collected with pytest

Status: accepted, 2026-12-10

## Context

The rule map (pytest node id to rule ids) comes from a `--collect-only` session with
Mutineer's pytest plugin. It has to list the tests mutmut will run, the way mutmut selects
them.

## Decision

- The plugin is loaded with `-p mutineer`, its entry-point name: that loads it even with
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD`, and is a no-op when it is already autoloaded.
- The plugin records rule tests before deselection, so the map lists every rule test
  whatever a `-m` or `-k` deselects.
- The map is read as bytes: `json` decodes them as UTF-8 itself, whatever the locale.
- The selection mirrors mutmut's: mutmut appends the deprecated `tests_dir` to
  `pytest_add_cli_args_test_selection`, and lists tests as collected minus
  `pytest_deselected`, as `-m` does.
- `--sw` writes pytest's cache even under `--collect-only`; that is one reason every
  session gets a new cache dir (AGENTS.md).

## Consequences

- A mutmut release that changes how it selects tests must change the collection too.
