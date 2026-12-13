"""Summarise the runs: tokens, cost, turns and time per PR and arm, and the endpoints each answer names against
key.json (for each PR, the endpoints that reach changed code, each checked by reading the code).

    python experiments/agent-tokens/grade.py [results-2]
"""
import json, re, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def endpoints(answer: str) -> set[str]:
    """The METHOD /path lines under the answer's ENDPOINTS heading, normalised."""
    m = re.search(r"ENDPOINTS\**:?\s*\n(.*?)(?:\n\s*[#*]*\s*AT RISK|\Z)", answer, re.S)
    out = set()
    for line in (m.group(1) if m else "").splitlines():
        # Every route on the line: one answer (#18316, seventh run) named two removed routes in one sentence.
        for hit in re.finditer(r"\b(GET|POST|PUT|DELETE|PATCH)\s+`?(/?[\w{][^\s`]*)", line):  # some omit the /
            path = hit.group(2).rstrip(").,;:")  # "POST /signOut)." in a sentence
            out.add(f"{hit.group(1)} /{path.strip('/')}".replace("//", "/"))
    return out


def main():
    key = {k: v for k, v in json.loads((HERE / "key.json").read_text()).items() if not k.startswith("_")}
    folder = sys.argv[1] if len(sys.argv) > 1 else "results"
    runs = [json.loads(p.read_text()) for p in sorted((HERE / folder).glob("*.json"))]
    by = {}
    for r in runs:
        by.setdefault((r["pr"], r["arm"]), []).append(r)
    print(f"{'PR':>6} arm runs  tokens (mean, range)        cost    turns  time   endpoints found / wrong")
    totals = {"A": [], "B": [], "C": []}
    for (pr, arm), rs in sorted(by.items()):
        toks = [r["total_tokens"] for r in rs]
        found = wrong = 0
        truth = set(key.get(pr, []))
        for r in rs:
            got = endpoints(r["answer"])
            found += len(got & truth)
            wrong += len(got - truth)
        totals[arm] += toks
        print(f"{pr:>6}  {arm}   {len(rs)}   {statistics.mean(toks):>8,.0f} ({min(toks):,}-{max(toks):,})"
              f"  ${statistics.mean(r['cost'] for r in rs):.3f}  {statistics.mean(r['turns'] for r in rs):>4.1f}"
              f"  {statistics.mean(r['wall_s'] for r in rs):>4.0f}s"
              + (f"   {found}/{len(truth) * len(rs)} found, {wrong} wrong" if truth else ""))
    for arm, toks in totals.items():
        if toks:
            rs = [r for r in runs if r["arm"] == arm]
            print(f"arm {arm}: {len(toks)} runs, {sum(toks):,} tokens in all, median {statistics.median(toks):,.0f},"
                  f" ${sum(r['cost'] for r in rs):.2f}, {sum(r['turns'] for r in rs)} turns, {sum(r['wall_s'] for r in rs)}s")
    print(f"cost of all runs: ${sum(r['cost'] for r in runs):.2f}")


if __name__ == "__main__":
    main()
