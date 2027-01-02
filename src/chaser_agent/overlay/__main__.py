"""`python -m chaser_agent.overlay connect`: run by the overlay program, which reads the answer from a pipe.

It prints the private token, so it refuses to run in a terminal, where that could be seen or logged.
"""

from __future__ import annotations

import json
import sys

from chaser_agent.overlay.launcher import connect


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "connect" or set(argv[1:]) - {"--no-start", "--revive"} or sys.stdout.isatty():
        print("This is for the overlay program. Start the overlay with: chaser overlay", file=sys.stderr)
        return 2
    print(json.dumps(connect(may_start=not {"--no-start", "--revive"} & set(argv), may_revive="--revive" in argv)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
