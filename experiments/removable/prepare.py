"""The commits of every PR in which at least one labelled method was deleted.   python prepare.py PRE_FEATURES.csv COMMITS.json

PRE_FEATURES.csv is pre_features.csv from https://github.com/kan0803/predict-deletion-method. Needs `gh`, logged in."""
import concurrent.futures as cf
import csv
import json
import subprocess
import sys
import time

urls = sorted({r["pr_url"] for r in csv.DictReader(open(sys.argv[1])) if r["status"] == "deleted"})


def one(url):
    for _ in range(4):
        r = subprocess.run(["gh", "pr", "view", url, "--json", "createdAt,baseRefOid,commits"], capture_output=True, text=True)
        if r.returncode == 0:
            d = json.loads(r.stdout)
            d["commits"] = [{k: c[k] for k in ("oid", "committedDate")} for c in d["commits"]]  # no names or addresses
            return url, d
        time.sleep(3)
    raise RuntimeError(f"{url}: {r.stderr.strip()[:200]}")


with cf.ThreadPoolExecutor(6) as ex:
    out = dict(ex.map(one, urls))
json.dump(out, open(sys.argv[2], "w"), indent=1)
print(len(out), "PRs")
