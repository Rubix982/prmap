# Does prmap's text save an AI agent tokens?

Claude Code was given the same review question about a pull request, three times each with and without
prmap's text in the prompt. With the text, Claude found the same endpoints and spent 12% fewer tokens, 23%
less money and 31% fewer turns over the 30 runs. The saving depended on the PR: 59% fewer tokens on one,
none on another, and 13% more on the largest.

## What was run

- **PRs:** five Apache DolphinScheduler pull requests (a Spring Boot app with controllers, service
  interfaces and their implementations), picked on 2026-12-10 by a rule fixed before looking at any map:
  the newest merged PRs that change 2 to 15 files and 40 to 800 lines, including a Java file in the API's
  service layer. They are #18845, #18797, #18824, #18799 and #18734 (`make_maps.py`).
- **The question** (`run.py`): which HTTP endpoints reach code the PR changes, and which calls outside the
  PR might break, ending with an ENDPOINTS list and an AT RISK list.
- **Two arms:** A gets the question only. B gets the question followed by prmap's text for that PR
  (`maps/<pr>.txt`, 2.6 KB to 43 KB). Everything else is the same.
- **The agent:** Claude Code 2.1.341 in bare mode (no CLAUDE.md, memory, plugins or MCP servers), model
  Sonnet 5.5, run headless in a checkout of the PR's head with read-only tools (Read, and git, grep, ls,
  cat, head, tail, sed -n, wc, sort, uniq, cut), each run capped at $3.
- **Runs:** three per PR and arm, 30 in all. The first pair on #18797 was a pilot with the same setup; its
  answers were lost with a wiped scratch folder, so its file keeps only the measurements and the two final
  lists (`results/18797-*-1.json`).
- **Measured:** tokens, cost, turns and time, as Claude Code reports them in its JSON result.
- **Graded:** the endpoints each answer names, against `key.json`. The key holds every endpoint prmap or any
  answer named, each checked by reading the code at the PR's head.

## Results

`python grade.py` prints this table from `results/`:

| PR | Map text | Tokens, A → B | Cost, A → B | Turns, A → B | Endpoints found, A / B | Wrong, A / B |
|---|---|---|---|---|---|---|
| #18824 | 2.7 KB | 27,580 → 19,289 (−30%) | $0.036 → $0.023 | 4.3 → 3.7 | 3/3, 3/3 | 0, 0 |
| #18734 | 3.3 KB | 42,096 → 26,759 (−36%) | $0.044 → $0.035 | 5.7 → 5.0 | 3/3, 3/3 | 0, 0 |
| #18797 | 7.0 KB | 29,131 → 29,408 (+1%) | $0.039 → $0.037 | 4.0 → 4.0 | 9/9, 9/9 | 0, 0 |
| #18799 | 8.6 KB | 197,155 → 79,849 (−59%) | $0.128 → $0.070 | 12.0 → 6.0 | 14/15, 15/15 | 0, 0 |
| #18845 | 43 KB | 425,782 → 480,652 (+13%) | $0.241 → $0.207 | 17.3 → 11.3 | 30/30, 30/30 | 0, 1 |
| **All 30 runs** | | **2,165,232 → 1,907,871 (−12%)** | **$1.46 → $1.12** | **130 → 90** | **59/60, 60/60** | **0, 1** |

Tokens, cost and turns are means over the three runs; endpoints are summed over them. Time went from 575 s
to 409 s in all.

Both arms answered the endpoint question about equally well. Without the map, Claude missed one endpoint in
one run of #18799. With it, one run of #18845 named an endpoint that reaches none of the changed code.

The token saving was largest where the plain agent had the most searching to do (#18799: 12 turns down to
6). On the smallest PRs the plain agent answered in four turns anyway, so the map had little to save. On
#18845 the map is 43 KB, about 11,000 tokens, and it is re-read on every turn. B took six fewer turns but
used 13% more tokens in all, though 14% less money, because re-reading a cached prompt is cheap.

## What this does not show

- **One question, the one prmap is built for.** Endpoints reached by a change is exactly what the text
  lists. A general review question would likely show a smaller difference.
- **One repo, one language, one model, three runs each.** On #18797 one A run used 28k tokens and one B run
  40k, so a single pair can point either way. The 30 runs give a direction, not a precise size.
- **The key can only be as complete as what was found.** An endpoint that neither prmap nor any of the 30
  answers named would be missing from it.
- **prmap missed one endpoint every answer found.** #18845 changes SQL in a MyBatis mapper file
  (`WorkflowTaskLineageMapper.xml`), and `GET /lineages/list` reaches that query. prmap reads code in its six
  languages, not SQL in XML, so its text did not list it. The B agents found it anyway, from the diff.
- **Most tokens are cache reads**: 85% of A's and 87% of B's. They cost a tenth as much as fresh input, which is why
  cost fell more than tokens did.

## Since this test

prmap's text has changed since these runs (2026-12-12). Each entry point is now written once, with the calls
from it down to every changed method it reaches, instead of a full chain under each method; files are named
by their last part. A call through an interface with one implementation is now a sure link. On these five
PRs the text is 35% shorter in all (#18845: 43,191 to 24,553 characters), and the links marked "probably"
fell from 38 callers and 100 chain steps to 2 callers and none. `maps/` keeps the text the agents were given.
The test has not been run again with the new text, so whether the agent now saves more is not known.

## Running it again

```bash
python experiments/agent-tokens/make_maps.py /some/scratch/dir      # writes maps/<pr>.txt
R=~/.cache/prmap/apache/dolphinscheduler
for n in 18845 18797 18824 18799 18734; do git -C $R worktree add --detach /some/dir/ds-$n refs/prmap/pr-$n/head; done
python experiments/agent-tokens/run.py /some/dir 18799:A:4 18799:B:4  # bills your ANTHROPIC_API_KEY
python experiments/agent-tokens/grade.py
```
