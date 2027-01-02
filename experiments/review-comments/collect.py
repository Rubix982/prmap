"""Review comments by AI reviewers that were acted on, drawn at random.   python collect.py OUT.json      (README.md has the rules)

Reads random hours of 1 to 20 December 2026 through GitHub's search until each reviewer has enough. Needs `gh`, logged in.
The comments belong to their authors: OUT.json is for reading, not for publishing."""
import concurrent.futures as cf
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter

REVIEWERS = {"coderabbitai": "CodeRabbit", "sourcery-ai": "Sourcery", "copilot-pull-request-reviewer": "Copilot",
             "chatgpt-codex-connector": "Codex", "greptile-apps": "Greptile", "cursor": "Cursor", "claude": "Claude",
             "gemini-code-assist": "Gemini"}
STARS, EACH, PER_REPO, POOL, MAX_PAGES = 50, 30, 2, 60, 60
MARKED = re.compile(r"(?:✅|☑️)\s*(?:Addressed|Fixed|Resolved)\b", re.I)
QUERY = """query($q:String!,$after:String){ search(query:$q,type:ISSUE,first:20,after:$after){ pageInfo{hasNextPage endCursor}
 nodes{ ... on PullRequest{ url title repository{nameWithOwner stargazerCount isFork primaryLanguage{name}}
 reviewThreads(first:60){ nodes{ isResolved isOutdated path originalLine
 comments(first:6){nodes{url author{login} body diffHunk}}}}}}}}"""


def ask(q, after):
    for wait in (2, 8, 30, 60):
        args = ["gh", "api", "graphql", "-f", f"query={QUERY}", "-f", f"q={q}"] + (["-f", f"after={after}"] if after else [])
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=120)
            d = json.loads(r.stdout)["data"]["search"]
            if d:
                return d
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            pass
        time.sleep(wait)
    raise RuntimeError(f"GitHub gave no answer to: {q}")  # an empty page would pass for an hour without PRs


def one(app):
    rnd = random.Random(f"2027-01-02 {app}")
    hours = [(d, h) for d in range(1, 21) for h in range(24)]
    rnd.shuffle(hours)
    pool, seen, n = [], set(), Counter()
    for d, h in hours:
        after = None
        for _ in range(3):  # at most three pages of an hour, so that no hour fills the sample
            at = f"2026-12-{d:02}T{h:02}"
            page = ask(f"is:pr is:merged is:public reviewed-by:app/{app} merged:{at}:00:00Z..{at}:59:59Z", after)
            n["pages"] += 1
            for p in page["nodes"]:
                if not p or p["url"] in seen:
                    continue
                seen.add(p["url"])
                r = p["repository"]
                if r["isFork"] or r["stargazerCount"] < STARS:
                    continue
                n["prs"] += 1
                for t in p["reviewThreads"]["nodes"]:
                    cs = t["comments"]["nodes"]
                    if not cs or not cs[0]["author"] or cs[0]["author"]["login"].removesuffix("[bot]") != app:
                        continue
                    n["comments"] += 1
                    marked = any(MARKED.search(c["body"]) for c in cs if c["author"] and c["author"]["login"].removesuffix("[bot]") == app)
                    if not (marked or t["isResolved"] and t["isOutdated"]):
                        continue
                    n["acted on"] += 1
                    pool.append({"reviewer": REVIEWERS[app], "repo": r["nameWithOwner"], "language": (r["primaryLanguage"] or {}).get("name"),
                                 "pr": p["url"], "title": p["title"], "url": cs[0]["url"], "path": t["path"], "line": t["originalLine"],
                                 "marked": marked, "body": cs[0]["body"], "hunk": cs[0]["diffHunk"],
                                 "replies": [c["body"][:600] for c in cs[1:]]})
            after = page["pageInfo"].get("endCursor")
            if not page["pageInfo"]["hasNextPage"]:
                break
        if sum(min(k, PER_REPO) for k in Counter(c["repo"] for c in pool).values()) >= POOL or n["pages"] >= MAX_PAGES:
            break
    rnd.shuffle(pool)
    took, used = [], Counter()
    for c in pool:
        if used[c["repo"]] < PER_REPO and len(took) < EACH:
            used[c["repo"]] += 1
            took.append(c)
    print(f"{REVIEWERS[app]:11} {dict(n)}; drawn {len(took)} from {len(used)} repositories", flush=True)
    return took


with cf.ThreadPoolExecutor(4) as ex:
    out = [c for cs in ex.map(one, REVIEWERS) for c in cs]
random.Random(0).shuffle(out)
for i, c in enumerate(out):
    c["id"] = i + 1
with open(sys.argv[1] + ".part", "w") as f:
    json.dump(out, f, indent=1)
os.replace(sys.argv[1] + ".part", sys.argv[1])
print(len(out), "comments")
