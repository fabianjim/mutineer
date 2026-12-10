"""Ban ``#`` comments in Mutineer's Python, with a per-file ratchet (docs/adr/0001).

uv run python scripts/check_comments.py --check   # exit 1 if a file gained a comment (CI)
uv run python scripts/check_comments.py --update  # lower the baseline after deleting some
uv run python scripts/check_comments.py --list    # every comment still in the code

Tool directives (``# type: ignore``, ``# noqa``, ``# pragma: ...``, ``# fmt: ...``, a
shebang or coding line) are not comments here. Docstrings are not comments either.

``scripts/comment_baseline.json`` holds how many comments each file had when the ban
started. A file may only lose comments, and ``--check`` also fails when a file has fewer
than its baseline, so every deletion is locked in with ``--update``. ``--update`` never
raises a count.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "comment_baseline.json"
SCANNED = ("src", "tests", "scripts")
DIRECTIVE = re.compile(
    r"^#!|^#\s*-\*-\s*coding|^#\s*(type:|noqa\b|pragma:|fmt:|mypy:|ruff:)", re.IGNORECASE
)


@dataclass(frozen=True)
class Comment:
    path: str
    line: int
    text: str


def comments_in(source: str, path: str) -> list[Comment]:
    """The comments in ``source`` that are not tool directives."""
    found = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and not DIRECTIVE.search(token.string):
            found.append(Comment(path, token.start[0], token.string))
    return found


def scan(root: Path = ROOT) -> dict[str, list[Comment]]:
    """Every file under ``SCANNED`` that has a comment, by path relative to ``root``."""
    out: dict[str, list[Comment]] = {}
    for top in SCANNED:
        for path in sorted((root / top).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            found = comments_in(path.read_text(encoding="utf-8"), rel)
            if found:
                out[rel] = found
    return out


def load_baseline(path: Path = BASELINE) -> dict[str, int]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): int(v) for k, v in data.items()}


def render(baseline: dict[str, int]) -> str:
    return json.dumps(dict(sorted(baseline.items())), indent=2) + "\n"


def compare(
    found: dict[str, list[Comment]], baseline: dict[str, int]
) -> tuple[list[str], list[str]]:
    """Files over their baseline, and files under it (the baseline is stale)."""
    over = sorted(p for p, cs in found.items() if len(cs) > baseline.get(p, 0))
    under = sorted(p for p, n in baseline.items() if len(found.get(p, [])) < n)
    return over, under


def main(argv: list[str], root: Path = ROOT, baseline_path: Path = BASELINE) -> int:
    found = scan(root)
    baseline = load_baseline(baseline_path)
    over, under = compare(found, baseline)
    if "--list" in argv:
        for comments in found.values():
            for c in comments:
                print(f"{c.path}:{c.line}: {c.text}")
        print(f"{sum(len(cs) for cs in found.values())} comments in {len(found)} files")
        return 0
    if "--update" in argv:
        if over:
            for path in over:
                print(
                    f"{path}: {len(found[path])} comments, baseline {baseline.get(path, 0)}; "
                    "the baseline only goes down",
                    file=sys.stderr,
                )
            return 1
        baseline_path.write_text(render({p: len(cs) for p, cs in found.items()}), "utf-8")
        print(f"wrote {baseline_path.relative_to(root)}")
        return 0
    for path in over:
        print(
            f"{path}: {len(found[path])} comments, baseline {baseline.get(path, 0)}. "
            "Code carries no comments (docs/adr/0001-no-code-comments.md): delete the new "
            "one, move a decision into an ADR, or file an issue for the hack it excuses.",
            file=sys.stderr,
        )
        for c in found[path]:
            print(f"  {c.path}:{c.line}: {c.text}", file=sys.stderr)
    for path in under:
        print(
            f"{path}: fewer comments than its baseline {baseline[path]}; lock that in with "
            "`uv run python scripts/check_comments.py --update`",
            file=sys.stderr,
        )
    return 1 if over or under else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
