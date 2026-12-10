# 0003. How the seam ownership recorder walks frames

Status: accepted, 2026-12-10

## Context

In mutmut's stats run Mutineer records which rules own each changed function per test
(AGENTS.md, "Coverage is per function, ownership per seam"). It does this on every call of
a mutated function, by walking the call stack from mutmut's trampoline, so the walk is on
the hot path of the whole stats run.

## Decision

- The hook reads `sys._getframe(1)`: mutmut's trampoline frame.
- Walk results are cached per code object, keyed by `id`. The cache entry keeps the code
  object alive, so its id isn't reused for another one while it is cached.
- A generator frame is never cached: a generator resumes under other callers.
- The walk stops at a constructor still running on the very object being called, because
  constructors pass ownership to nothing they call.
- An object that raises while the walk inspects it is owned as if its rule had no seam.
- When processes report different reasons for a seam that didn't resolve, a final reason
  beats "not imported here", then the smallest wins, so every isolation mode writes the
  same file.
- Cost budget: about 4 frames walked per hit (trampoline, wrapper, caller, one cached
  frame); the deep stack is walked again only when the cache starts over.
  `tests/unit/test_launch_ownership.py` asserts fewer than 6.

## Consequences

- A change to how mutmut wraps functions (the trampoline) breaks the frame offset.
- Dropping the cache keeps the result but multiplies the stats run's cost.
