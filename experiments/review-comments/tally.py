"""Which kinds are common, and could a rule find them?   python tally.py labels.jsonl [--list]"""
import json
import sys
from collections import Counter, defaultdict

KINDS = ("house-rule docs-mismatch weak-test missed-place race unhandled-failure resource exposure old-data api-misuse "
         "slow unused wrong-case wording-style").split()
comments = {c["id"]: c for c in map(json.loads, open(sys.argv[1]))}
a, b = ({i: c[k] for i, c in comments.items()} for k in "ab")
for name, x in (("A", a), ("B", b)):
    assert all(v["kind"] in KINDS and v["needs"] in ("file", "repo", "intent") for v in x.values()), name
n = len(comments)


def kappa(f):
    same = sum(f(a[i]) == f(b[i]) for i in comments) / n
    ca, cb = Counter(map(f, a.values())), Counter(map(f, b.values()))
    chance = sum(ca[k] * cb[k] for k in ca) / n ** 2
    return f"agree on {same:.0%}, kappa {(same - chance) / (1 - chance):.2f}"


def rule(x):
    return x["needs"] != "intent"


print(f"{n} comments from {len({c['url'].split('/pull/')[0] for c in comments.values()})} repositories")
print("kind:", kappa(lambda x: x["kind"]), "| a rule could find it:", kappa(rule))
both = [i for i in comments if rule(a[i]) and rule(b[i])]
either = [i for i in comments if rule(a[i]) or rule(b[i])]
new = [i for i in both if not a[i]["existing"] and not b[i]["existing"]]
print(f"a rule could find: A {sum(map(rule, a.values()))}, B {sum(map(rule, b.values()))}, both {len(both)} ({len(both) / n:.0%}), "
      f"either {len(either)} ({len(either) / n:.0%}); both, and neither names an existing tool {len(new)} ({len(new) / n:.0%})\n")
print(f"{'kind':18} {'A':>4} {'B':>4} {'both':>5} {'rule, both':>11} {'not in a tool':>14}  reviewers")
passed = []
for k in sorted(KINDS, key=lambda k: -sum(a[i]["kind"] == k for i in comments)):
    same = [i for i in comments if a[i]["kind"] == b[i]["kind"] == k]
    r = [i for i in same if i in both]
    f = [i for i in r if i in new]
    who = {comments[i]["reviewer"] for i in f}
    print(f"{k:18} {sum(x['kind'] == k for x in a.values()):4} {sum(x['kind'] == k for x in b.values()):4} {len(same):5} "
          f"{len(r):11} {len(f):14}  {len(who)}")
    if len(f) >= 0.05 * n and len(who) >= 3:
        passed.append(k)
print("\nworth building:", ", ".join(passed) or "none")
by = defaultdict(list)
for i in both:
    by[comments[i]["reviewer"]].append(i)
print("found by a rule, by reviewer:", ", ".join(f"{w} {len(by[w])}/{t}" for w, t in Counter(c["reviewer"] for c in comments.values()).items()))
if "--list" in sys.argv:
    for i in either:
        print(f"\n{i} {comments[i]['url']}\n  A {a[i]['kind']}/{a[i]['needs']} [{a[i]['existing']}] {a[i]['rule']}"
              f"\n  B {b[i]['kind']}/{b[i]['needs']} [{b[i]['existing']}] {b[i]['rule']}")
