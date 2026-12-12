"""What the agent still looked up: every tool call in a run's results (run 3 on), sorted into kinds, with how
much text each kind brought back. For arm B, reads are split by whether prmap's text already names the file.

    python experiments/agent-tokens/tools.py results-3 /path/to/checkouts
"""
import json, re, shlex, subprocess, sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent


def kind(tc: dict) -> str:
    if tc["name"] == "Read":
        return "read a file"
    cmd = (tc["input"] or {}).get("command", "")
    # The first command that does something: skip `cd dir;` and `X=...;` in front of it.
    parts = [x.strip() for x in re.split(r"&&|;|\n", cmd.split("|")[0]) if x.strip()]
    parts = [x for x in parts if not x.startswith("cd ") and not re.match(r"^\w+=\S*$", x)]
    first = parts[0] if parts else cmd.strip()
    for prefix, label in (("git diff", "git diff"), ("git show", "git show"), ("git log", "git log"),
                          ("git grep", "search"), ("grep", "search"), ("rg", "search"),
                          ("sed -n", "read lines"), ("cat", "read a file"), ("head", "read lines"),
                          ("tail", "read lines"), ("ls", "list files"), ("git ls-files", "list files")):
        if first.startswith(prefix):
            return label
    return "other: " + first[:30]


def files_of(tc: dict) -> list[str]:
    """The repo files a read touches."""
    if tc["name"] == "Read":
        return [(tc["input"] or {}).get("file_path", "")]
    cmd = (tc["input"] or {}).get("command", "")
    try:
        words = shlex.split(cmd.split("|")[0])
    except ValueError:
        words = cmd.split()
    return [w for w in words if re.search(r"\.(java|py|ts|go|rs|cs|xml|sql|tsx|js)$", w)]


def main():
    folder, checkouts = HERE / sys.argv[1], Path(sys.argv[2])
    maps = HERE / sys.argv[1].replace("results", "maps")
    runs = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
    named = {}
    for r in runs:
        if r["pr"] not in named:
            text = (maps / f"{r['pr']}.txt").read_text()
            named[r["pr"]] = set(re.findall(r"([\w.-]+\.\w+):\d+", text)) | set(re.findall(r"= (\S+)$", text, re.M))
    changed = {}
    for pr in named:
        co = checkouts / f"ds-{pr}"
        base = subprocess.run(["git", "merge-base", f"refs/prmap/pr-{pr}/base", "HEAD"], cwd=co,
                              capture_output=True, text=True).stdout.strip()
        changed[pr] = set(subprocess.run(["git", "diff", "--name-only", base, "HEAD"], cwd=co,
                                         capture_output=True, text=True).stdout.split())
    for arm in "AB":
        rs = [r for r in runs if r["arm"] == arm]
        calls = [tc for r in rs for tc in r.get("tools", [])]
        print(f"\n=== arm {arm}: {len(rs)} runs, {len(calls)} tool calls, "
              f"{sum(tc.get('result_chars') or 0 for tc in calls):,} characters back")
        by = defaultdict(lambda: [0, 0])
        for tc in calls:
            k = kind(tc)
            by[k][0] += 1
            by[k][1] += tc.get("result_chars") or 0
        for k, (n, chars) in sorted(by.items(), key=lambda kv: -kv[1][1]):
            print(f"  {k:28} {n:>4} calls  {chars:>9,} chars")
        where = Counter()
        for r in rs:
            for tc in r.get("tools", []):
                if kind(tc) not in ("read a file", "read lines"):
                    continue
                for f in files_of(tc):
                    rel = f.split(f"ds-{r['pr']}/")[-1]
                    tag = ("a file the PR changes" if rel in changed[r["pr"]] else
                           "a file the text names" if (rel in named[r["pr"]] or rel.rsplit("/", 1)[-1] in named[r["pr"]])
                           else "a file the text does not name")
                    where[tag] += tc.get("result_chars") or 0
        for tag, chars in where.most_common():
            print(f"  reads of {tag:32} {chars:>9,} chars")
        errors = [tc for tc in calls if tc.get("error")]
        if errors:
            print(f"  {len(errors)} calls failed, e.g. " + "; ".join(
                json.dumps(tc["input"])[:100] for tc in errors[:3]))


if __name__ == "__main__":
    main()
