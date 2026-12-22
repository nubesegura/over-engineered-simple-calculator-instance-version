"""Builds docs/architecture-scenarios.html from data.js and engine.html.

Usage (from anywhere):
    python scripts/diagrams/scenarios/build.py          write docs/architecture-scenarios.html
    python scripts/diagrams/scenarios/build.py --check  exit 1 when the committed page differs

data.js is the DATA block of the page (nodes, edges, states, scenes and the stacks table) and is
the only file to edit when the design changes; engine.html is the page with a placeholder for it.
Check the page afterwards with the html_check.js tool of the diagram standards.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[2] / "docs" / "architecture-scenarios.html"
PLACEHOLDER = "/*__DATA__*/"


def render() -> str:
    """The page: engine.html with the placeholder replaced by data.js."""
    engine = (HERE / "engine.html").read_text(encoding="utf-8")
    if engine.count(PLACEHOLDER) != 1:
        sys.exit(f"FAIL engine.html must hold {PLACEHOLDER} exactly once")
    return engine.replace(PLACEHOLDER, (HERE / "data.js").read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="compare with the committed file, write nothing"
    )
    args = parser.parse_args()
    page = render().encode("utf-8")
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != page:
            print(
                "FAIL docs/architecture-scenarios.html is stale: "
                "run python scripts/diagrams/scenarios/build.py"
            )
            return 1
        print("OK docs/architecture-scenarios.html is up to date")
        return 0
    OUT.write_bytes(page)
    print("written", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
