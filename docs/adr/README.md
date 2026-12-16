# Architecture decision records

One file per decision that the code can't show on its own: why it is the way it is, and
what would break if it changed. The code has no comments (ADR 0001), so a reason that used
to sit next to a line lives here.

Write a new record as `NNNN-short-title.md` with the sections Status, Context, Decision and
Consequences. A decision that changes gets a new record that supersedes the old one; edit
an old record only to mark it superseded.

| ADR | Decision |
| --- | --- |
| [0001](0001-no-code-comments.md) | Code carries no comments |
| [0002](0002-launcher-patches-mutmut-in-process.md) | The launcher patches mutmut in process |
| [0003](0003-seam-ownership-recorder.md) | How the seam ownership recorder walks frames |
| [0004](0004-reading-mutmut-results.md) | How mutmut's results are read |
| [0005](0005-measuring-a-diff.md) | How a diff is measured |
| [0006](0006-run-recheck-and-reuse.md) | State across run, recheck and reuse |
| [0007](0007-writing-the-rules-ledger.md) | How the rules ledger is written |
| [0008](0008-static-test-scan.md) | What the static test scan judges |
| [0009](0009-collecting-the-rule-map.md) | How the rule map is collected with pytest |
| [0010](0010-agent-integrations-and-reports.md) | Agent integrations and report formats |
| [0011](0011-test-suite-and-tooling.md) | Test suite and repository tooling |
| [0012](0012-finding-a-test-whose-parametrize-id-changed.md) | Finding a parametrized test whose id changed |
