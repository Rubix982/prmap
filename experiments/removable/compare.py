"""Are deleted methods flagged more often than kept ones in the same PR?   python compare.py CHECKED.csv [--every]

--every also counts PRs with fewer than 80% of their methods found. It is not the test README.md set out."""
import csv
import random
import sys
from collections import defaultdict

CHECKS = ("unused", "only_tests", "passes_along", "unused_option")
rows = [r for r in csv.DictReader(open(sys.argv[1]))]
by = defaultdict(list)
for r in rows:
    by[r["pr"]].append(r)
good = {p for p, rs in by.items() if all(r["stopped"] == "0" for r in rs) and (sum(r["found"] == "1" for r in rs) >= 0.8 * len(rs) or "--every" in sys.argv)}
print(f"PRs {len(by)}, with at least 80% of their methods found {len(good)}; methods found "
      f"{sum(r['found'] == '1' for r in rows)} of {len(rows)}; PRs stopped early {len({r['pr'] for r in rows if r['stopped'] == '1'})}")
use = [r for r in rows if r["pr"] in good and r["found"] == "1" and r["test"] == "0"]
mixed = {p for p in good if len({r["deleted"] for r in use if r["pr"] == p}) == 2}
print(f"outside tests: {len(use)} methods, {sum(r['deleted'] == '1' for r in use)} deleted; "
      f"PRs with both kinds {len(mixed)}, {sum(r['pr'] in mixed for r in use)} methods, "
      f"{sum(r['pr'] in mixed and r['deleted'] == '1' for r in use)} deleted\n")


def test(rs, check, n=20000, seed=0):
    """Flagged and deleted together, what shuffling inside each PR gives on average, and how often it gives as many."""
    groups = defaultdict(list)
    for r in rs:
        if r[check] != "":
            groups[r["pr"]].append((int(r[check]), int(r["deleted"])))
    groups = [g for g in groups.values() if len({d for _, d in g}) == 2]
    hit = sum(f * d for g in groups for f, d in g)
    exp = sum(sum(f for f, _ in g) * sum(d for _, d in g) / len(g) for g in groups)
    live = [g for g in groups if 0 < sum(f for f, _ in g) < len(g)]
    fixed = sum(f * d for g in groups if g not in live for f, d in g)
    rnd, more = random.Random(seed), 0
    for _ in range(n):
        more += fixed + sum(sum(rnd.sample([f for f, _ in g], sum(d for _, d in g))) for g in live) >= hit
    return hit, exp, (more + 1) / (n + 1)


results = []
for c in CHECKS + ("no_caller",):
    rs = [r for r in use if r[c] != ""]
    inm = [r for r in rs if r["pr"] in mixed]
    dele, kept = [r for r in rs if r["deleted"] == "1"], [r for r in rs if r["deleted"] == "0"]
    f = [r for r in inm if r[c] == "1"]
    hit, exp, p = test(inm, c)
    prs = defaultdict(int)
    for r in f:
        prs[r["pr"]] += 1
    top = max(prs, key=prs.get) if prs else None
    h2, e2, _ = test([r for r in inm if r["pr"] != top], c, 200)
    rate = lambda x: f"{sum(r[c] == '1' for r in x)}/{len(x)}"  # noqa: E731
    print(f"{c:14} all PRs: deleted {rate(dele)}, kept {rate(kept)} | both-kind PRs: flagged {len(f)} in {len(prs)} PRs, "
          f"deleted among them {hit}, by chance {exp:.1f}, p {p:.4f} | without the largest: {h2} against {e2:.1f}")
    if c in CHECKS:
        results.append((p, c, len(f), len(prs), h2 > e2, hit > exp))
print()
running = 0.0
for i, (p, c, n, k, same, up) in enumerate(sorted(results)):
    running = max(running, min(1, p * (len(results) - i)))
    verdict = "too few to judge" if n < 10 else "WORKS" if running < 0.05 and k >= 5 and same and up else "does not pass"
    print(f"{c:14} corrected p {running:.4f}: {verdict}")
