"""Fetch each labelled PR as it was when opened, as a small repository with two commits: its base and its opening version.

    python fetch.py COMMITS.json OUT_DIR     (COMMITS.json: PR url -> `gh pr view --json commits,createdAt,...`)
Only the Python and configuration files of the two versions are fetched, and nothing is run or checked out."""
import concurrent.futures as cf
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

READ = (".py", ".pyi", ".toml", ".cfg", ".ini")
prs, out = json.load(open(sys.argv[1])), Path(sys.argv[2]).resolve()


def sh(*a, cwd=None, timeout=1500, stdin=None, env=None, tries=1):
    for left in range(tries - 1, -1, -1):
        r = subprocess.run(a, cwd=cwd, capture_output=True, text=True, timeout=timeout, input=stdin,
                           env={**os.environ, **(env or {})})
        if r.returncode == 0:
            return r.stdout.strip()
        if not left:
            raise RuntimeError(f"{' '.join(a[:4])}: {r.stderr.strip()[-200:]}")
        time.sleep(3)


def tree(repo, commit):
    """The tree of a commit with only the files the checks read."""
    rows = [e for e in sh("git", "ls-tree", "-r", "-z", commit, cwd=repo).split("\0")
            if e.endswith(READ) and e.split()[1] == "blob" and not e.startswith("120000")]
    return rows


def one(url, d):
    slug, n = re.search(r"github\.com/([^/]+/[^/]+)/pull/(\d+)", url).groups()
    repo = out / f"{slug.replace('/', '__')}-{n}"
    if (repo / "ready.json").exists():
        return url, "already there"
    before = [c["oid"] for c in d["commits"] if c["committedDate"] <= d["createdAt"]]
    opened = before[-1] if before else d["commits"][0]["oid"]
    base = sh("gh", "api", f"repos/{slug}/compare/{d['baseRefOid']}...{opened}", "--jq", ".merge_base_commit.sha")
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / "HEAD").exists():
        sh("git", "init", "-q", "--bare", str(repo))
        sh("git", "remote", "add", "origin", f"https://github.com/{slug}.git", cwd=repo)
    if not (repo / "trees").exists():
        sh("git", "fetch", "-q", "--depth", "1", "--no-tags", "--filter=blob:none", "origin", base, opened, cwd=repo, tries=4)
        (repo / "trees").touch()
    trees = [tree(repo, c) for c in (base, opened)]
    blobs = sorted({e.split()[2] for t in trees for e in t})
    for i in range(0, len(blobs), 400):  # in pieces, so a dropped connection costs one piece
        if not (repo / f"piece-{i}").exists():
            sh("git", "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "--no-tags", "--no-write-fetch-head",
               "--filter=blob:none", "--stdin", "origin", cwd=repo, stdin="\n".join(blobs[i:i + 400]), tries=4)
            (repo / f"piece-{i}").touch()
    who, ids = ["-c", "user.name=x", "-c", "user.email=x@localhost"], []
    for i, t in enumerate(trees):
        env = {"GIT_INDEX_FILE": str(repo / f"index-{i}")}
        sh("git", "update-index", "-z", "--add", "--index-info", cwd=repo, stdin="\0".join(t) + "\0", env=env)
        ids.append(sh("git", "write-tree", cwd=repo, env=env))
    b = sh("git", *who, "commit-tree", ids[0], "-m", "base", cwd=repo)
    h = sh("git", *who, "commit-tree", ids[1], "-p", b, "-m", "opened", cwd=repo)
    sh("git", "update-ref", "refs/heads/base", b, cwd=repo)
    sh("git", "update-ref", "refs/heads/opened", h, cwd=repo)
    (repo / "ready.part").write_text(json.dumps({"url": url, "slug": slug, "pr": int(n), "opened": opened, "base": base,
                                                 "dated": bool(before)}))
    (repo / "ready.part").rename(repo / "ready.json")
    return url, "ok"


failed = 0
with cf.ThreadPoolExecutor(6) as ex:
    jobs = {ex.submit(one, u, d): u for u, d in prs.items()}
    for j in cf.as_completed(jobs):
        try:
            print(*j.result(), flush=True)
        except Exception as e:
            failed += 1
            print(jobs[j], "FAILED", " ".join(str(e).split())[:160], flush=True)
if failed:
    sys.exit(f"{failed} not fetched: run it again")
