# Does prmap's text save an AI agent tokens?

Claude Code was given the same review question about a pull request, three times each with and without
prmap's text in the prompt, in four rounds of 30 runs. In the first, the text saved 12% of the tokens and cost
13% more on the largest PR, whose 43 KB text Claude re-read on every turn. After the text was shortened (each
entry point written once), it saved 49% on the same five PRs and 33% on five fresh ones. The third round
logged every tool call: with the text, agents still read the whole diff and searched for interceptors and
route annotations. Once the text carried those too, a fourth round on five more fresh PRs saved 54% of the
tokens, 53% of the money and 54% of the turns, on every PR. In all four rounds Claude found the same
endpoints with and without the text. A fifth round added a third arm with prmap as MCP tools instead of text:
on five fresh PRs it used 74% fewer tokens than the plain agent (the text, 59%), but both prmap arms missed
endpoints prmap's map missed, which the plain agent found (143 of 147 found, against 127 with the text and 134
with the tools). After the map was changed to carry what they missed, a sixth round on the same five PRs and a
seventh on five fresh ones put the tools at 74% fewer tokens and 60% less money than the plain agent, with 58 of
60 endpoints found against its 57, and the text at 59% fewer tokens. On these PRs the saving comes mostly from the
largest; prmap's one wrong endpoint, a link through a branch the request never takes, was repeated by agents
given the map. Once the map marked that step as likely not taken, an eighth round on that PR and the one other PR
the mark changes had no wrong endpoint in 12 runs, against 5 in the 6 before on that PR, and lost none.

## What was run

- **PRs:** five Apache DolphinScheduler pull requests (a Spring Boot app with controllers, service
  interfaces and their implementations), picked on 2026-12-10 by a rule fixed before looking at any map:
  the newest merged PRs that change 2 to 15 files and 40 to 800 lines, including a Java file in the API's
  service layer. They are #18845, #18797, #18824, #18799 and #18734 (`make_maps.py`).
- **The question** (`run.py`): which HTTP endpoints reach code the PR changes, and which calls outside the
  PR might break, ending with an ENDPOINTS list and an AT RISK list.
- **Two arms:** A gets the question only. B gets the question followed by prmap's text for that PR.
  Everything else is the same.
- **The agent:** Claude Code 2.1.341 in bare mode (no CLAUDE.md, memory, plugins or MCP servers), model
  Sonnet 5.5, run headless in a checkout of the PR's head with read-only tools (Read, and git, grep, ls,
  cat, head, tail, sed -n, wc, sort, uniq, cut), each run capped at $3.
- **Runs:** three per PR and arm, 30 in each run.
- **Measured:** tokens, cost, turns and time, as Claude Code reports them in its JSON result.
- **Graded:** the endpoints each answer names, against `key.json`. The key holds every endpoint prmap or any
  answer named, each checked by reading the code at the PR's head; `key.json` says why the three endpoints
  counted wrong are wrong.

## First run: the text as it was (2026-12-10 and 12)

The text the agents got is in `maps/` (2.7 KB to 43 KB), their answers in `results/`. The first pair on
#18797 was a pilot with the same setup; its answers were lost with a wiped scratch folder, so its file keeps
only the measurements and the two final lists.

| PR | Text | Tokens, A → B | Cost, A → B | Turns, A → B | Endpoints found, A / B | Wrong, A / B |
|---|---|---|---|---|---|---|
| #18824 | 2.7 KB | 27,580 → 19,289 (−30%) | $0.036 → $0.023 | 4.3 → 3.7 | 3/3, 3/3 | 0, 0 |
| #18734 | 3.3 KB | 42,096 → 26,759 (−36%) | $0.044 → $0.035 | 5.7 → 5.0 | 3/3, 3/3 | 0, 0 |
| #18797 | 7.0 KB | 29,131 → 29,408 (+1%) | $0.039 → $0.037 | 4.0 → 4.0 | 9/9, 9/9 | 0, 0 |
| #18799 | 8.6 KB | 197,155 → 79,849 (−59%) | $0.128 → $0.070 | 12.0 → 6.0 | 14/15, 15/15 | 0, 0 |
| #18845 | 43 KB | 425,782 → 480,652 (+13%) | $0.241 → $0.207 | 17.3 → 11.3 | 30/30, 30/30 | 0, 1 |
| **All 30 runs** | | **2,165,232 → 1,907,871 (−12%)** | **$1.46 → $1.12** | **130 → 90** | **59/60, 60/60** | **0, 1** |

Tokens, cost and turns are means over the three runs; endpoints are summed over them. Time went from 575 s
to 409 s in all.

The saving was largest where the plain agent had the most searching to do (#18799: 12 turns down to 6). On
#18845 the text was about 11,000 tokens, re-read on every turn: B took six fewer turns but used 13% more
tokens in all. In that text every changed method carried its own chains back to the routes, so a route that
reached ten changed methods was written ten times.

## Second run: the shorter text (2026-12-12)

Before this run, prmap's text was changed to write each entry point once, with the calls from it down to
every changed method it reaches, to name files by their last part, and to group tests by file. A call
through an interface or abstract method with exactly one implementation outside the tests became a sure
link. On these five PRs the text became 35% shorter in all, and the links marked "probably" fell from 38
callers and 100 chain steps to 2 callers and none. Everything else was as in the first run, both arms
included. The text is in `maps-2/`, the answers in `results-2/`.

| PR | Text | Tokens, A → B | Cost, A → B | Turns, A → B | Endpoints found, A / B | Wrong, A / B |
|---|---|---|---|---|---|---|
| #18824 | 2.3 KB | 33,854 → 19,431 (−43%) | $0.038 → $0.027 | 5.0 → 3.7 | 3/3, 3/3 | 0, 0 |
| #18734 | 2.4 KB | 54,066 → 41,184 (−24%) | $0.052 → $0.039 | 6.0 → 6.0 | 3/3, 3/3 | 0, 0 |
| #18797 | 5.3 KB | 31,721 → 29,822 (−6%) | $0.037 → $0.034 | 4.7 → 3.7 | 9/9, 9/9 | 0, 0 |
| #18799 | 7.3 KB | 149,537 → 52,454 (−65%) | $0.119 → $0.057 | 9.7 → 5.0 | 14/15, 14/15 | 0, 0 |
| #18845 | 25 KB | 469,844 → 231,601 (−51%) | $0.246 → $0.153 | 18.3 → 7.3 | 30/30, 30/30 | 0, 2 |
| **All 30 runs** | | **2,217,067 → 1,123,474 (−49%)** | **$1.48 → $0.93** | **131 → 77** | **59/60, 59/60** | **0, 2** |

Time went from 553 s to 361 s in all.

Arm A did not change between the runs: 2,165,232 tokens and 130 turns in the first, 2,217,067 and 131 in
the second. So the larger saving comes from the new text, not from the agent behaving differently that day.

On #18845, where the old text cost tokens, the new one saved half of them, and the agent needed 7 turns
instead of 18. Every PR saved tokens this time, from 6% on #18797 to 65% on #18799.

The endpoints were found as before. The one route missed on #18799, once in each arm (and once without the
text in the first run), is `PUT /workflow-definition/{code}`, which prmap's text lists. The agents left it
out because, by their reading, it passes a value that never reaches the changed lines. The question asked
which endpoints reach changed code, so it counts as missed. Both wrong endpoints came from one with-text run
on #18845. That run argued that a database column's meaning had changed, so two lineage reads behave
differently, but neither reaches code the PR changes.

## Third run: five fresh PRs, every tool call logged (2026-12-12)

The five PRs that shaped the shorter text could flatter it, so this run used the next five PRs the same rule
picks: #18729, #18676, #18658, #18664 and #18653. The text was the second run's (plus one header line saying
where the full file paths are). Every message was streamed, so each tool call the agent made is kept in
`results-3/`, with the size of what came back. Text in `maps-3/`. A parsing bug in the runner lost the
records of two runs, which were billed and run again; the 30 kept runs are complete.

| PR | Text | Tokens, A → B | Cost, A → B | Turns, A → B | Endpoints found, A / B | Wrong, A / B |
|---|---|---|---|---|---|---|
| #18664 | 4.2 KB | 30,240 → 11,069 (−63%) | $0.040 → $0.020 | 4.0 → 2.0 | 6/6, 6/6 | 0, 0 |
| #18676 | 6.7 KB | 121,840 → 64,030 (−47%) | $0.095 → $0.065 | 8.0 → 6.0 | 15/15, 15/15 | 0, 0 |
| #18653 | 4.7 KB | 107,992 → 74,801 (−31%) | $0.083 → $0.060 | 8.7 → 7.0 | 12/12, 12/12 | 0, 0 |
| #18729 | 7.9 KB | 88,706 → 68,107 (−23%) | $0.065 → $0.058 | 7.7 → 5.7 | 6/6, 6/6 | 0, 0 |
| #18658 | 9.0 KB | 31,532 → 37,998 (+21%) | $0.031 → $0.047 | 4.0 → 4.0 | 3/3, 3/3 | 0, 0 |
| **All 30 runs** | | **1,140,931 → 768,015 (−33%)** | **$0.94 → $0.75** | **97 → 74** | **42/42, 42/42** | **0, 0** |

On PRs that did not shape it, the text saved a third of the tokens rather than half. Every endpoint was found
in every run, in both arms. #18658 is a small PR the plain agent answered in four turns; the text added
9 KB without saving a turn, as the smallest PRs did in the first run.

`python tools.py results-3 CHECKOUTS_DIR` sorts the logged calls. With the text, the agents made 59 calls
and got 289,217 characters back; without it, 82 calls and 507,698 characters. What the agents with the text
still looked up:

- **The diff.** `git diff` brought back 192,165 of the 289,217 characters, two thirds. The text has no changed
  lines, so every agent read the diff itself.
- **Where an interceptor applies.** All three runs on #18653 searched for how `LoginHandlerInterceptor` is
  registered and which paths it leaves out. The text showed the interceptor reaching the change, as an entry
  point nothing in the repo calls, but not that Spring runs it before nearly every request.
- **The route annotations.** Runs on #18676 and #18658 grepped controllers for `@…Mapping` to confirm routes
  the text had already given.
- **Callers again.** Runs on #18676 searched the repo for calls to the changed methods that the text had
  listed. The text does not say which files prmap read, so an agent cannot tell whether its list is complete.

## Fourth run: the text with what agents still looked up (2026-12-12)

The third run's logs showed what the agents with the text still fetched, and the text was changed to carry it
(commit 1ccb215): each changed method's changed lines; every other changed line outside the tests (imports,
fields, SQL in XML, YAML settings); interceptors, filters and aspects as entry points, with where an
interceptor is registered; the annotations each route was read from; and a line saying which files prmap
read. The PRs are the next five the rule picks, none used before: #18602, #18597, #18584, #18590 and #18569.
Two of them only remove code. Text in `maps-4/` (6 to 23 KB, larger than before because it now holds the
diff), answers and tool calls in `results-4/`.

| PR | Text | Tokens, A → B | Cost, A → B | Turns, A → B | Endpoints found, A / B | Wrong, A / B |
|---|---|---|---|---|---|---|
| #18569 | 22.9 KB | 66,115 → 25,370 (−62%) | $0.064 → $0.024 | 7.0 → 2.0 | 3/3, 3/3 | 0, 0 |
| #18597 | 23.3 KB | 200,309 → 83,456 (−58%) | $0.145 → $0.064 | 14.0 → 5.0 | 27/27, 27/27 | 0, 0 |
| #18602 | 10.4 KB | 61,590 → 31,842 (−48%) | $0.067 → $0.035 | 5.3 → 3.7 | 3/3, 3/3 | 0, 0 |
| #18584 | 6.1 KB | 21,551 → 12,663 (−41%) | $0.024 → $0.015 | 3.0 → 2.3 | 3/3, 3/3 | 0, 0 |
| #18590 | 12.5 KB | 40,709 → 27,163 (−33%) | $0.040 → $0.024 | 5.7 → 3.0 | 12/12, 12/12 | 0, 0 |
| **All 30 runs** | | **1,170,821 → 541,482 (−54%)** | **$1.02 → $0.48** | **105 → 48** | **48/48, 48/48** | **0, 0** |

Time went from 435 s to 249 s in all.

The agents with the text stopped reading the diff: `git diff` was called once in their 15 runs and brought
back 1,659 characters, against 19 calls and 192,165 characters in the third run. In all, they made 33 tool
calls and got 71,269 characters back; without the text, 90 calls and 457,812 characters. Every PR saved
tokens, including the two that only remove code, though prmap's text named neither of their removed routes.
The agents read those from the diff in the text. The text now names them (commit cb6acb0).

What the agents with the text still looked up was mostly outside what prmap reads:

- **References to a route from other code.** On the removal PRs they searched the whole repo, the frontend
  included, for the removed route's path and its error-code constant. prmap does not link the TypeScript UI
  to the Java routes it calls.
- **Calls across services.** On #18602 they followed the alert test from the API to the alert server, an RPC
  call prmap cannot see.
- **Callers again.** On #18590 and #18597 they re-searched callers of changed methods that the text listed,
  as in the third run, although the text now says which files prmap read.

This run's PRs differ from the third run's, so the larger saving (54% against 33%) is not a measurement on
the same PRs. The arm without the text did about as much work in both (1,140,931 and 1,170,821 tokens), and
the drop in what the agents with the text fetched is direct: they stopped running `git diff`.

## Fifth run: prmap as MCP tools instead of text (2026-12-13)

A third arm, C, got the same question with prmap's MCP server (`prmap mcp`) available instead of its text, and
an introduction like arm B's naming the tools and the target to load (`pr_map`, target `{base}..HEAD`). Its
read-only tools were allowed: `pr_map`, `callers`, `callees`, `reach`, `behaviour`, `entry_points`. Everything
else was as in the fourth run, with Claude Code 2.1.346. The PRs are the next five the rule picks, none used
before: #18566, #18564, #18561, #18560 and #18557. Three runs per PR and arm, 45 in all, $3.41. Text in
`maps-5/`, answers and tool calls in `results-5/`.

| PR | Text | Tokens, A / B / C | Cost, A / B / C | Turns, A / B / C | Endpoints found, A / B / C |
|---|---|---|---|---|---|
| #18561 | 55.8 KB | 320,496 / 57,805 / 21,977 | $0.228 / $0.098 / $0.040 | 15.7 / 2.0 / 3.0 | 80, 78, 78 of 81 |
| #18560 | 8.6 KB | 198,081 / 103,434 / 52,132 | $0.132 / $0.091 / $0.049 | 12.0 / 9.7 / 5.7 | 27, 10, 17 of 27 |
| #18566 | 28.3 KB | 125,532 / 39,977 / 42,319 | $0.138 / $0.066 / $0.069 | 8.7 / 2.7 / 3.0 | 29, 30, 30 of 30 |
| #18564 | 14.8 KB | 35,596 / 73,494 / 45,115 | $0.047 / $0.054 / $0.042 | 5.3 / 7.0 / 4.3 | 4, 6, 6 of 6 |
| #18557 | 10.6 KB | 26,647 / 14,183 / 22,090 | $0.040 / $0.023 / $0.022 | 4.0 / 2.0 / 3.0 | 3, 3, 3 of 3 |
| **All 45 runs** | | **2,119,058 / 866,682 / 550,897** | **$1.75 / $0.99 / $0.67** | **137 / 70 / 57** | **143, 127, 134 of 147** |

Against arm A, the text saved 59% of the tokens and the tools 74%; in money, 43% and 62%. Time went from 610 s
(A) to 338 s (B) and 503 s (C): in arm C the server builds the map during the run, about 15 to 20 seconds each.

Every arm C run called `pr_map` first, and none called `callers`, `reach` or the other tools: on this question
the map was enough. So arm C got the same text as arm B, as a tool result rather than in the prompt. Most of the
difference between them is #18561, whose map is 56 KB. Claude Code saved that tool result to a file and passed
the agent a 2.2 KB note saying where it was, and the agent read about 14 KB of it with shell commands. On a large
map the tools let the agent read part of it, which the text in the prompt cannot. That is Claude Code's handling
of large tool results, not something prmap does.

This is the first run where the arms did not find the same endpoints. A wrong endpoint was named twice, both in
one arm A answer on #18564, which gave the two routes without the controller's class path. The misses trace to
prmap:

- **A route that calls another route.** On #18561 `batch-start-workflow-instance` reaches the change through the
  handler of `start-workflow-instance`, which it calls directly. prmap's trace stopped at the first route it met,
  so its map did not list it. Arm A found it in two of three runs; arms B and C in none. The trace now goes on
  past a route to the routes that call it, and the map of #18561 lists it (27 routes instead of 26).
- **Responses that change through serialisation.** #18560 adds `@JsonIgnore` to `User.userPassword`, so eight
  endpoints whose responses carry `User` objects return different JSON. The grading rule, fixed before the
  answers were read, counts them. prmap lists the change under OTHER CHANGES but does not link a field
  annotation to the endpoints that serialise the class. Arm A named all eight in every run; arm B in one run of
  three, arm C in two.

With prmap's map, the agents mostly stopped at its list. Where the list was complete they lost nothing, as in
the first four runs. Where it was not, they missed what it missed more often than the plain agent did.

## Sixth run: the same five PRs, with the map shortened again (2026-12-13)

Between the fifth and sixth runs the map changed (commit 0e52c4f): one line per newly called method instead of one
per interface, implementation and overload; a repeated diff printed once; full paths grouped by folder; whether any
file at the head still mentions each removed name; for a class whose fields changed, the routes whose declared
return type names it; and a line saying what a caller list covers. The trace also goes on past a route to the
routes that call its handler (commit f16f2f2). On the fifth run's PRs the text became 5% smaller in all (118 KB
to 112 KB). This run gave arms B and C the same question on the same five PRs, three runs each; arm A was not run
again, so the fifth run's arm A is the baseline. 30 runs, $1.26. Text in `maps-6/`, answers in `results-6/`.

| PR | Text | Tokens, B / C | Cost, B / C | Turns, B / C | Endpoints found, B / C |
|---|---|---|---|---|---|
| #18561 | 50.5 KB | 100,158 / 36,668 | $0.077 / $0.061 | 3.7 / 3.7 | 81, 81 of 81 |
| #18560 | 9.2 KB | 51,545 / 22,795 | $0.044 / $0.028 | 6.3 / 3.0 | 10, 15 of 27 |
| #18566 | 26.9 KB | 45,376 / 28,529 | $0.051 / $0.050 | 3.3 / 2.3 | 30, 30 of 30 |
| #18564 | 14.2 KB | 63,806 / 40,311 | $0.043 / $0.036 | 6.7 / 4.0 | 6, 6 of 6 |
| #18557 | 11.1 KB | 14,726 / 13,439 | $0.015 / $0.015 | 2.0 / 2.0 | 3, 3 of 3 |
| **All 30 runs** | | **826,831 / 425,228** | **$0.69 / $0.57** | **66 / 45** | **130, 135 of 147** |

Against the fifth run on the same PRs, arm B used 5% fewer tokens (866,682 before) and arm C 23% fewer (550,897
before). Against the fifth run's arm A (2,119,058 tokens, 143 of 147 endpoints), that is 61% and 80% fewer.

The money fell further, from $0.99 to $0.69 for B, but most of that is not the text. With two arms instead of
three, the same PR came round again in under five minutes, so the second and third runs of arm B found the first
run's prompt still in Claude's cache: they wrote 20,525 and 17,045 tokens to it, against 74,135 for the first and
about 77,000 for each run in the fifth round. The first runs alone cost $0.327 here and $0.319 then. Tokens are
counted the same whether they come from the cache or not, so they are the fair comparison across these two runs.

The route that calls another route's handler (#18561's `batch-start-workflow-instance`) was found in every run of
both arms, against none in the fifth run. The serialisation note on #18560 was read: three of the six runs listed
its routes as endpoints, and one of them added `GET /users/list-paging`, which the note says it cannot see because
the route returns an untyped result. The other three runs named only `GET /users/list-all`, as the fifth run's
did.

## Seventh run: five fresh PRs, all three arms (2026-12-13)

The next five PRs the rule picks, none used before: #18368, #18316, #18300, #18284 and #18279 (merged between May
and July 2026; the rule takes them newest first). Everything was as in the fifth run, with the sixth run's map and
Claude Code 2.1.346, three runs per PR and arm, the arms taking turns so that the cache treats them alike. 45
runs, $1.78. Text in `maps-7/`, answers in `results-7/`.

| PR | Text | Tokens, A / B / C | Cost, A / B / C | Turns, A / B / C | Endpoints found, A / B / C | Wrong, A / B / C |
|---|---|---|---|---|---|---|
| #18284 | 38.2 KB | 252,022 / 70,474 / 27,127 | $0.166 / $0.076 / $0.048 | 13.7 / 3.0 / 2.0 | 33, 33, 33 of 33 | 0, 2, 3 |
| #18279 | 12.2 KB | 62,712 / 30,309 / 18,247 | $0.045 / $0.033 / $0.021 | 5.3 / 3.3 / 2.3 | 9, 11, 10 of 12 | 0, 0, 0 |
| #18316 | 12.4 KB | 28,066 / 16,181 / 24,751 | $0.044 / $0.016 / $0.027 | 3.0 / 2.0 / 3.0 | 6, 6, 6 of 6 | 0, 0, 0 |
| #18300 | 7.1 KB | 13,633 / 23,731 / 14,613 | $0.023 / $0.027 / $0.013 | 4.0 / 4.0 / 2.3 | 6, 6, 6 of 6 | 0, 0, 0 |
| #18368 | 7.9 KB | 15,556 / 13,092 / 11,933 | $0.022 / $0.019 / $0.013 | 3.7 / 2.0 / 2.0 | 3, 3, 3 of 3 | 0, 0, 0 |
| **All 45 runs** | | **1,115,966 / 461,362 / 290,013** | **$0.90 / $0.51 / $0.36** | **89 / 43 / 35** | **57, 59, 58 of 60** | **0, 2, 3** |

Against arm A, the text saved 59% of the tokens and 43% of the money, and the tools 74% and 60%: the fifth
run's split again, on PRs that played no part in shaping the map. Time went from 341 s (A) to 209 s (B) and 367 s
(C), where the server builds the map during the run.

Most of the saving is one PR. #18284 took 756,066 of arm A's 1,115,966 tokens; on the other four, the text saved
31% and the tools 42%, and on #18300, a two-file change, the text cost more than it saved, as small PRs did in
the first and third runs.

No answer named an endpoint outside prmap's list. The arms differed in two ways:

- **A changed line with no new meaning.** #18279 rewrote the permission check in `getById` to use a static import.
  The grading rule counts a route whose request runs a changed line, so `GET /alert-plugin-instances/{id}` counts.
  Arm A left it out in all three runs, judging the change cosmetic; arm B in one, arm C in two.
- **A link through a branch the request never takes.** On #18284, prmap's map lists
  `POST .../workflow-definition/batch-copy` through `doBatchOperateWorkflowDefinition`, which calls the changed
  `updateDagDefine`, but only in its move branch; a copy request passes `isCopy=true` and takes the other one. All
  three arm A runs said so and left the route out. Arm B named it in two runs, arm C in all three: these are the
  five wrong endpoints. A static call graph links a method to every call in its body, whichever branch it sits in.

So with the map, the agents again kept close to its list, for better on #18279 and for worse on #18284.

After this run, the trace was changed to check the plainest such branch: a step whose next call sits under
`if (flag)` or its `else`, reached from a call that passes `true` or `false` written out (`prmap/branch.py`). The
step is kept, marked "likely not taken" with the reason, and the chain no longer counts as sure. On the ten PRs of
the sixth and seventh runs this changes two maps: #18284's batch-copy chain, and on #18566 one half of each of
batch-copy's and batch-move's chains, each of which still reaches a changed method through its own branch. The
eighth run measures it.

## Eighth run: the two PRs the branch check changes (2026-12-13)

#18284 and #18566 mapped again after the branch check (commit 6ee5b13). Each text differs from the one its PR was
last run with (the seventh run's for #18284, the sixth's for #18566) only by the marked lines: one on #18284, two
on #18566. Arms B and C only, three runs each, the PRs and arms taking turns as before: 12 runs, $0.60. Text in
`maps-8/`, answers in `results-8/`.

| PR | Arm | Tokens, before → after | Turns, before → after | Endpoints found, before and after | Wrong, before → after |
|---|---|---|---|---|---|
| #18284 | B, text | 70,474 → 87,975 | 3.0 → 3.7 | 33 of 33 | 2 → 0 |
| #18284 | C, tools | 27,127 → 27,360 | 2.0 → 2.0 | 33 of 33 | 3 → 0 |
| #18566 | B, text | 45,376 → 47,250 | 3.3 → 3.0 | 30 of 30 | 0 → 0 |
| #18566 | C, tools | 28,529 → 35,835 | 2.3 → 3.0 | 30 of 30 | 0 → 0 |

Tokens and turns are means over three runs. The money is left out: with two PRs instead of five, a PR's next run
came within minutes, while its cached prompt was still there, so it is not comparable with the earlier runs.

- **#18284: no answer named batch-copy**, against five of six before, and each of the six said why. The three
  arm B agents each read the code around the two calls in `doBatchOperateWorkflowDefinition` before leaving the
  route out. In the seventh run two of three had read it too, and one of those still named the route, so reading
  the code was not enough on its own; with the mark, all three concluded the same. The three arm C agents took
  the map's word: one `pr_map` call each, two turns, and one wrote that it had not opened the source.
- **Arm B's 25% more tokens on #18284 do not come from checking the mark.** Two of its runs took a fourth turn,
  one to read the batch-delete code and one to repeat a search that had failed. At three runs each, that is
  within how much runs vary.
- **#18566: every answer kept both batch routes.** Here the mark rules out one branch of each chain, and each
  route still reaches a changed method through the other. One arm C answer opened with "Two chains are marked
  'likely not taken' by prmap, so I left their endpoints out", then kept both in its list, so the mark can be
  misread in prose even when the list comes out right.

So the fix corrected the one wrong endpoint the map had on these PRs, without costing a right one. It did not
change how closely the tools arm follows the map: those agents now repeat a correct list instead of a wrong one,
and a branch the check cannot read (a comparison, an enum, a field) would mislead them as before. This is one
route on one PR, through the one kind of branch the check reads.

## What this does not show

- **One question, the one prmap is built for.** Endpoints reached by a change is exactly what the text
  lists. A general review question would likely show a smaller difference.
- **One repo, one language, one model, three runs each.** Single runs vary: in the second run #18734's runs
  with the text ranged from 22,000 to 63,000 tokens. The 30 runs give a direction and a rough size.
- **The key can only be as complete as what was found.** An endpoint that neither prmap nor any of the 120
  answers named would be missing from it. On #18653 nearly every endpoint reaches the change through the
  login interceptor; the key holds the one such endpoint the answers named, POST /signOut.
- **prmap missed one endpoint that every answer found.** #18845 changes SQL in a MyBatis mapper file
  (`WorkflowTaskLineageMapper.xml`), and `GET /lineages/list` reaches that query. prmap reads code in its six
  languages, not SQL in XML, so its text did not list it. The agents found it from the diff.
- **Most tokens are cache reads**: 85% of A's and 80% of B's in the second run. They cost a tenth as much as
  fresh input, so the saving in money is smaller than the saving in tokens.
- **The second run's text was shaped by the first run on the same PRs.** The third run checks it on five PRs
  that played no part, and the saving there (33%) is smaller than on the PRs that shaped it (49%).

## Running it again

```bash
python experiments/agent-tokens/make_maps.py /some/scratch/dir maps-2       # writes maps-2/<pr>.txt
R=~/.cache/prmap/apache/dolphinscheduler
for n in 18845 18797 18824 18799 18734; do git -C $R worktree add --detach /some/dir/ds-$n refs/prmap/pr-$n/head; done
PRMAP_RUN=2 python experiments/agent-tokens/run.py /some/dir 18799:A:4 18799:B:4   # bills your ANTHROPIC_API_KEY
python experiments/agent-tokens/grade.py results-2
# third run: python make_maps.py DIR maps-3 18729 18676 18658 18664 18653, then PRMAP_RUN=3 run.py ..., tools.py
# fourth run: python make_maps.py DIR maps-4 18602 18597 18584 18590 18569, then PRMAP_RUN=4 run.py ..., tools.py
# fifth run: python make_maps.py DIR maps-5 18566 18564 18561 18560 18557, then PRMAP_RUN=5 run.py DIR 18566:C:1 ...
# sixth run: python make_maps.py DIR maps-6 18566 18564 18561 18560 18557, then PRMAP_RUN=6 run.py DIR 18566:B:1 ...
# seventh run: python make_maps.py DIR maps-7 18368 18316 18300 18284 18279, then PRMAP_RUN=7 run.py DIR 18368:A:1 ...
# eighth run: python make_maps.py DIR maps-8 18284 18566, then PRMAP_RUN=8 run.py DIR 18284:B:1 18284:C:1 ...
```
