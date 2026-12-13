"""One line per PR I review with prmap: did the map help, and did it get anything wrong?

    python scripts/review_log.py add <PR> [--helped] [--wrong] [--note TEXT]
    python scripts/review_log.py                  # the count so far, against the stop number

<PR> is the PR's link or any short name for it. --helped: the map showed me something the diff
didn't. --wrong: it got something wrong (a solid line to the wrong method, a break it missed).
`prmap serve --log notes/review-log.md` adds the same lines from buttons above each map.

Step 1 of the two-week test in notes/who-is-it-for.md. The log is the Markdown table at the end of
notes/review-log.md; correct a line by editing the file.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prmap import reviewlog  # noqa: E402

LOG = ROOT / "notes" / "review-log.md"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", type=Path, default=LOG, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command")
    a = sub.add_parser("add", help="log one PR")
    a.add_argument("pr", help="the PR's link, or a short name for it")
    a.add_argument("--helped", action="store_true", help="the map showed something the diff didn't")
    a.add_argument("--wrong", action="store_true", help="the map got something wrong")
    a.add_argument("--note", default="", help="what it showed, or what it got wrong")
    args = parser.parse_args(argv)
    if args.command == "add":
        try:
            reviewlog.add(args.log, args.pr, args.helped, args.wrong, args.note)
        except reviewlog.AlreadyLogged as e:
            sys.exit(str(e))
    print(reviewlog.tally(args.log))


if __name__ == "__main__":
    main()
