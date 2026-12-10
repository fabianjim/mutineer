# 0001. Code carries no comments

Status: accepted, 2026-12-10

## Context

Most of Mutineer is written by coding agents. Comments in that code were of four kinds:

- tautologies that restate the line below them;
- excuses that make a hack look deliberate, so the next agent copies it;
- stale notes about code that has since changed;
- records of real, non-obvious decisions.

Only the last kind is worth keeping, and next to a line is the wrong place for it: it is
read only by whoever opens that file, and nothing checks it stays true.

## Decision

Python under `src/`, `tests/` and `scripts/` has no `#` comments. Tool directives stay,
because tools read them: `# type: ignore[...]`, `# noqa`, `# pragma: ...`, `# fmt: ...`,
`# mypy: ...`, `# ruff: ...`, a shebang and a coding line. Docstrings stay too: they are
the public contract of a module, class or function, not a remark about a line.

- A tautology or a stale comment is deleted.
- An excuse is deleted, and the hack it excused gets a GitHub issue.
- A decision record is deleted and its content moves into an ADR here.

`scripts/check_comments.py` enforces it. The comments that existed when this was decided
are listed per file in `scripts/comment_baseline.json`; a file may only lose comments. Run
`uv run python scripts/check_comments.py --update` after deleting some, so the baseline
ratchets down. The `/delete-comment` skill (`.claude/skills/delete-comment/`) repeats the
triage on what is left.

## Consequences

- A reader who wants the reason for a line finds it in an ADR, a test or the commit
  history, not next to the line.
- A hack can't hide behind a comment; it is either fixed or tracked in an issue.
- Names, tests and docstrings have to carry what comments used to explain.
