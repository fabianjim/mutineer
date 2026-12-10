# 0010. Agent integrations and report formats

Status: accepted, 2026-12-10

## Context

`init --agent` installs Mutineer's Stop hook for Claude Code, the `.agents/` layout and
Codex; `hook stop` and `--format agent` talk to those agents.

## Decision

- For Codex, `init` writes the hook into whichever of `config.toml` and `hooks.json` the
  project already uses: Codex warns when one layer defines hooks in both.
- `hook stop` has one formatting function per agent, so the formats can diverge.
- The agent report keeps the key order of earlier releases, with `findings` last.
- When a block comes only from a failing baseline and the output names no known cause
  Mutineer doesn't support, the agent is told to run again: a suite that fails only under
  Mutineer fails the same way on the next run, and the run reports why.
- CLI help text keeps one line per paragraph, so it wraps to the terminal.

## Consequences

- Agents that parse the report by position keep working across releases.
