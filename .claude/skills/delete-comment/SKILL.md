---
name: delete-comment
description: Triage the `#` comments left in Mutineer's Python and delete them, moving decisions into ADRs and turning excuses into issue drafts.
disable-model-invocation: true
---

# Delete comments

Mutineer's code carries no comments (`docs/adr/0001-no-code-comments.md`). The ones still
there are listed per file in `scripts/comment_baseline.json`. This skill works that list
down. Scope is the paths given as arguments, else every file in the baseline.

## Steps

1. **List.** Run `uv run python scripts/check_comments.py --list` and keep the lines in
   scope. Done when you hold every comment in scope with its `file:line`.
2. **Classify.** Read each comment with the code around it, treating consecutive comment
   lines as one block. Give every block exactly one category from the table below. Done
   when no block in scope is unclassified.
3. **Act.** Do the category's action for every block. Delete trailing comments by
   stripping the comment from its line, and own-line blocks by removing their lines.
   Done when every classified block is gone from the code, except the ones you left.
4. **Lock in.** Run `uv run ruff format`, then
   `uv run python scripts/check_comments.py --update`, then every check in AGENTS.md's
   "Before you say you're done". Done when all of them pass.
5. **Report.** Give the human: a count per category, the ADRs added or extended, each
   issue draft in full, and every comment left with the reason it was left.

## Categories

| Category | It is | Action |
| --- | --- | --- |
| Tautology | Repeats what the code, a name or a test already says. Section headers (`# ---- x ----`) are tautologies. | Delete. |
| Stale | Describes code, behaviour or history that is no longer true ("as before", a renamed function, a removed mode). Check against the code before calling it stale. | Delete. |
| Excuse | Makes a hack look deliberate: a broad `except` with a reason, a magic number explained instead of named, dead code "never used", a workaround for a limitation that could be removed. | Delete, and draft an issue. |
| Decision record | A non-obvious choice the code can't show, whose loss would let someone break it: an ordering that matters, a tool's undocumented behaviour, a tradeoff. | Move into an ADR, then delete. |

A comment that is a decision record already stated in AGENTS.md is deleted with no new
ADR. A test comment that explains why a fixture yields the asserted result is a decision
record only when it states a fact about pytest, mutmut or git; otherwise, when the test's
name and setup can't carry it yet, leave it and say so in the report.

## ADRs

Add the decision to the ADR in `docs/adr/` whose topic it belongs to, as a short
statement of the choice and its reason; the index in `docs/adr/README.md` lists the
topics. When none fits, write a new `NNNN-short-title.md` with Status, Context, Decision
and Consequences, and add it to the index.

## Issue drafts

One draft per hack, several comments of one kind in one draft. Each has a title naming
the fix, the `file:line` of every place, the deleted comment quoted, what the hack is and
the fix proposed. Post a draft with `gh issue create` only when the human says to.
