# 0008. What the static test scan judges

Status: accepted, 2026-12-10

## Context

`testscan.py` reads test files with libcst, without running them, so tamper detection
(`checks/tamper.py`) can read the base version of a test (AGENTS.md).

## Decision

- Tamper detections are tried in a fixed precedence order; each test gets one finding,
  for the first detection that applies.
- When a test's parametrize was rewritten, its cases are not compared one by one.
- `test_config_changed` watches `[tool.pytest]`, `[tool.mutineer]` (which tests are
  scanned) and `[tool.mutmut]` (which tests run).
- Nothing defined inside a function is a test, because pytest never collects it; the
  scanner and the marker writer don't descend into functions.
- A relative import in a test is a test helper, not source.

## Consequences

- A test hidden inside a function escapes tamper detection, as it escapes pytest.
