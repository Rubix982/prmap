"""One line per PR I review with prmap: did the map help, and did it get anything wrong?

    python scripts/review_log.py add <PR> [--helped] [--wrong] [--note TEXT]
    python scripts/review_log.py                  # the count so far, against the stop number

<PR> is the PR's link or any short name for it. --helped: the map showed me something the diff
didn't. --wrong: it got something wrong (a solid line to the wrong method, a break it missed).

Step 1 of the two-week test in docs/who-is-it-for.md. The log is the Markdown table at the end of
docs/review-log.md; correct a line by editing the file.
"""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

LOG = Path(__file__).resolve().parents[1] / "docs" / "review-log.md"
TARGET = 20  # PRs to log
BAR = 4  # helped on fewer than this many of the first TARGET: stop or rethink
HEADER = "| Date | PR | Helped | Wrong | Note |\n|---|---|---|---|---|\n"
GITHUB_PR = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")


def cell(text: str) -> str:
    """Text for one table cell: on one line, with its pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def pr_cell(pr: str) -> str:
    m = GITHUB_PR.match(pr.strip())
    if m:
        owner, repo, number = m.groups()
        return f"[{owner}/{repo}#{number}](https://github.com/{owner}/{repo}/pull/{number})"
    return cell(pr)


def rows(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or line.startswith(("|---", "| Date ")):
            continue
        out.append([part.strip() for part in re.split(r"(?<!\\)\|", line.strip())[1:-1]])
    return out


def add(log: Path, pr: str, helped: bool, wrong: bool, note: str) -> None:
    name = pr_cell(pr)
    if any(row[1] == name for row in rows(log)):
        sys.exit(f"{name} is already in {log}; edit the file to change its line.")
    text = log.read_text(encoding="utf-8") if log.exists() else HEADER
    if not text.endswith("\n"):
        text += "\n"
    yes = {True: "yes", False: "no"}
    line = f"| {datetime.date.today().isoformat()} | {name} | {yes[helped]} | {yes[wrong]} | {cell(note)} |\n"
    log.write_text(text + line, encoding="utf-8")


def tally(log: Path) -> str:
    logged = rows(log)
    counted = logged[:TARGET]
    helped = sum(row[2] == "yes" for row in counted)
    wrong = [row for row in logged if row[3] == "yes"]
    left = TARGET - len(counted)
    if logged:
        lines = [f"{len(logged)} PRs logged. The map helped on {helped} of the first {len(counted)}, "
                 f"and got something wrong on {len(wrong)} of all {len(logged)}."]
    else:
        lines = ["No PRs logged yet."]
    if helped >= BAR:
        lines.append(f"Past the bar: it helped on at least {BAR} of {TARGET}.")
    elif helped + left < BAR:
        lines.append(f"Below the bar: it can no longer help on {BAR} of {TARGET}. Stop or rethink.")
    else:
        lines.append(f"Needs {BAR - helped} more helped in the next {left} to reach the bar of {BAR} of {TARGET}.")
    lines += [f"  wrong on {row[1]}: {row[4]}" for row in wrong]
    return "\n".join(lines)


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
        add(args.log, args.pr, args.helped, args.wrong, args.note)
    print(tally(args.log))


if __name__ == "__main__":
    main()
