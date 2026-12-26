# prmap with AI agents and in reviews

How an agent such as Claude Code or Codex uses prmap, and the commands that check a review: questions per caller,
a referee for review comments, what a review looked at, reviewers' comments on the map, the description against
the change, a self-check before opening a PR, and a plan for splitting a large one.

## The map as text

`prmap 123 --text` prints the map as plain text instead of a page: each changed
method with its signature (and the old one), every caller as `path:line`
(marked "inferred" with the reason where the link is not proven, BREAKS where
a call no longer fits),
and, once per route or job, the calls from it down to every changed method it
reaches, with the annotation each route was read from, and what each changed
method now returns, raises and writes differently. It also carries the change
itself: each method's changed lines, and every other changed line
outside the tests (imports, fields, and files prmap does not parse, such as
SQL in XML or YAML settings), so an agent need not run `git diff`. A line says
which files prmap read to find callers. For a removal it says whether any file
at the head still mentions each removed method, constant, class or route path,
and when a class's fields change it lists the routes that return that class,
because those are what agents went searching for with the map in hand. An agent such as Claude Code can run
it itself, or you can paste it into a prompt.

In tests on Spring PRs from Apache DolphinScheduler, Claude Code (Sonnet 5.5)
answered "which endpoints reach this change, and what might break?" three
times with and three times without the text. The text got there in steps, each
measured on PRs that played no part in shaping it: a first version saved 12% of
the tokens; writing each entry point once took it to 33%; adding the diff,
interceptors, route annotations and a line on what prmap read, which the
agents' logs showed they were still looking up, took it to 54%. In the latest
round, on five more fresh PRs, the text saved 59% of the tokens and 43% of the
money, and prmap as MCP tools (below) 74% and 60%. The rounds since the fourth
also found the cost of leaning on the map: where it is wrong or incomplete,
agents given it follow it more often than agents without it check. The setup,
every answer and what the tests do not show are in
[experiments/agent-tokens](../experiments/agent-tokens/README.md).

## In a review with Claude or Codex

Claude and Codex review pull requests from the diff and whatever files they
choose to open. prmap gives them, and you, the call graph of the whole
repository: who calls what, where outside code comes in, and what each changed
method now does differently, each answer with a file and line.

### As an MCP server

`prmap mcp` lets an agent ask the graph directly instead of searching files.
For Claude Code, in the repo you review:

```bash
claude mcp add prmap -- /path/to/prmap/.venv/bin/prmap mcp
```

For Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.prmap]
command = "/path/to/prmap/.venv/bin/prmap"
args = ["mcp"]
```

The agent then has these tools. It loads a PR once with `pr_map` (a number, a
URL, `base..head`, or nothing for the current branch); the rest answer about
that change, for any method in the repository, not only the changed ones.

| Tool | Answers |
|---|---|
| `pr_map` | the whole map as text, as `prmap --text` prints it |
| `callers`, `callees` | who calls a method and what it calls, each call with its line of code, sure or inferred and why; for a changed signature, whether each call still fits |
| `reach` | the chains from routes, jobs, mains or public methods down to a method |
| `behaviour` | what a changed method now raises, returns or writes differently, and its changed lines |
| `entry_points` | each entry point that reaches the change, with the changed methods it reaches |
| `caller_checks`, `record_check` | one question per caller (below), and a place to record each answer |
| `check_claim` | the graph's verdict on one claim a review comment makes (below) |
| `self_check` | before opening a PR: the branch being worked on, uncommitted files included, and what it breaks (below) |
| `split_plan` | a stack of smaller PRs for the loaded change (below) |
| `write_map` | the map page, with the answers and verdicts drawn in |

In the token test described under "The map as text", on five PRs that played no part in shaping the map
(the seventh round, three runs each), Claude Code with these tools used 74%
fewer tokens and 60% less money than without prmap, and found 58 of the 60
endpoints, against 57 without. With the text in the prompt instead, it used
59% fewer tokens and found 59. Most of the saving is the one large PR: on the
other four, the tools saved 42% of the tokens and the text 31%. Every run with
the tools loaded the map with `pr_map` and used no other prmap tool; on a
large map Claude Code keeps the result in a file and the agent reads part of
it, which the text in a prompt cannot do.

With the map, agents kept close to its list. prmap listed one route that a
request never actually takes to the change (a call in the other branch of an
`if (isCopy)`), and the agents given the map named it five times in six runs,
while the plain agent left it out every time. prmap now marks that step
"likely not taken" and says why. In a rerun, none of the six answers on that
PR named the route, and on the one other PR the mark changes, where it rules
out one branch of each of two routes that still reach the change through the
other, all six kept both. In the round before, the
map's two gaps (a route that calls another route's handler, responses that
change through `@JsonIgnore`) cost the prmap arms endpoints the plain agent
found; both are now covered, and in a rerun on those PRs every run found the
first kind and three of six listed the second. The details, and why the money saved
there is not comparable, are in
[experiments/agent-tokens](../experiments/agent-tokens/README.md).

### One question per caller

When a changed method now raises something new, can return something new, or
stops setting a field, each caller outside the PR may or may not cope.
`prmap checks 123` writes one small question per such caller: the change, the
caller's code with the call marked, and how to judge it. An agent can answer
them through MCP, handing each to a subagent, or prmap can put each to a model:

```bash
prmap checks 123            # print the questions
prmap checks 123 --ask      # ask each with `claude -p --model haiku`, after asking you first
prmap checks 123 --ask "my-model-command"   # any command that reads the question and prints VERDICT: and REASON:
```

`--ask` costs money and sends each question (the changed lines and the
caller's code) to the model behind the command, so prmap asks before it runs
unless you pass `--yes`. Each answer is ok, problem or unclear, with a reason
naming a line. prmap does not judge them; it records them and draws them on
the map, on the caller's row and its line. Signature changes are not asked
about: prmap checks those itself.

On httpx #3927, which hardens header, URL and decompression handling, it asks
21 questions; Claude Haiku answered all of them for under a cent ($0.009) in
36 seconds. The first version of the questions drew one false alarm and six
"unclear"s. The false alarm was a new `ValueError` that rejects header
injection, which is meant to fail the request. Each question now also carries
the PR's title and the code of any method the change newly calls. With those,
the same 21 drew 18 "copes" and 3 "unclear", and checked against the code the
"copes" answers cite the right lines. That PR has no caller that really
mishandles its change, so it shows false alarms, not misses. On the small repo
in the tests, where two of three callers let a new exception escape, Haiku
named both and cleared the third.

### A referee for review comments

`prmap referee 123` reads the comments AI reviewers left on a PR (Claude,
Codex, CodeRabbit, Copilot, Gemini and others; `--everyone` for people too),
picks out claims a call graph can check ("`X` calls `Y`", "`Z` is never
called", "`X` can throw `E`") and gives the graph's verdict on each:
supported, contradicted (the graph has evidence against it, such as a route
said to be unused), no such link found (weaker: prmap may have missed it), or
not checkable. The verdict comes from the graph, never from the reviewer or a
model.

"Nothing calls X" is also not checkable while some call to a method of that name
could not be told apart; the evidence lists those calls.

It was tried on 20 merged PRs reviewed by AI, four each for Codex, Claude,
CodeRabbit, Copilot and Gemini, picked by a rule fixed before any comment was
read: the most discussed merged PRs since September 2026 in public repos with
at least 100 stars, written in the six languages. Of a random 50 of their
inline comments, read by hand, 17 claim something about what calls what, and
12 name both ends in the repository, so a call graph could check them.
prmap's own reading of the comments finds far fewer: on the ten PRs small
enough to analyse here, 25 claims in 1,950 comments. The graph backed 16. None
of the other 9 turned out to be the reviewer's mistake. Six were about
exceptions thrown by library code, which the graph cannot see. Two described
code that changed after the comment: at the commit Claude reviewed,
`renderRefreshGroupVersion` did call `preAggregationQueryForSqlEvaluation`.
One read an error code as an exception's name. All three kinds are now
reported as not checkable or read correctly. Once, the graph was the one that
was wrong: Codex (twice) and CodeRabbit wrote that `catalog()` calls `close()`,
and it does (`await this.close()`), but a top-level function named `close`
had hidden the method from the lookup. That is fixed.

So on this sample the referee confirmed reviewers' claims with a file and
line, but caught no AI reviewer saying something false about calls. It reads
only claims written with code names in backticks or as calls, so an agent
reading the comments and passing each claim to `check_claim` will find more
than `prmap referee` does. A call made through a value (a callback,
`Reflect.apply`) is beyond it.

### What a review looked at

`prmap coverage claude 123` reads the newest Claude Code session in this repo
(or `codex`, or a log file) and works out which lines it read: the Read tool,
`cat`, `sed -n`, `head`, `tail`, diffs, and the lines search results showed.
It then lists the changed methods, the calls into them from outside the PR and
the entry points that reach them, each as opened, seen in the diff, seen only
in a search result, or never seen. On the map, the chip "Never looked at" (or
the R key) dims what the session looked at, so what it never saw stands out.
With no session read, the page does the same for you: it remembers, in your
browser, which methods you opened on that commit's map, and R picks out the
rest.

On the logs of the token test above (60 Claude Code runs on ten
DolphinScheduler PRs), the runs without prmap's text opened 36 of the 66
calls from outside the PR into the changed methods. On 3 of the 7 PRs that had
such calls, none of the three runs opened any of them. On #18602 the one
outside call to the changed `ScriptSender.executeShellScript` is
`sendScriptAlert`, in the same file but outside every hunk of the diff, and
no run opened it. The runs given the text opened 9 of
the 66, because the text had already shown each call's line. Those logs keep
each command but not its output, so a call seen only in a search result is not
counted, and a logged `git diff` is counted as the hunks git shows for it.

### Findings on the map

`prmap findings 123` places each comment AI reviewers left on the PR (Claude,
Codex, CodeRabbit, Copilot, Gemini and others) on the method it is about, by
its file and line: on a changed method, on a caller drawn on the map, or, for
a line elsewhere, on the method that holds it. A local review counts too:
`--from claude` or `--from codex` reads the newest session's final answer in
this repo, and `--from NAME=FILE` reads any log or text file, taking each
`file:line` it names. With more than one reviewer, each box says "both
commented" or "only Codex", and the side panel lists the methods only one
reviewer commented on, and the changed methods with something at stake
(callers that break, behaviour that changes for callers outside the PR) that no
reviewer commented on. "Both commented" means both looked there; their points
may differ.

On Adyen/agent-marketplace #1103, a 529-method Go PR reviewed by CodeRabbit
(62 comments) and Gemini (7), it placed 28 comments on methods of the map.
No method drew comments from both: CodeRabbit's were on 23 methods, and all
five of Gemini's said a file lacked an import. Neither commented on
`CanonicalRoot`, whose behaviour changed and which 31 callers outside the PR
use, the first of 55 such methods on the list. Tried on the token test's answers as two
reviewers of DolphinScheduler #18560 (a plain agent and one given prmap), it
placed 7 of their 25 `file:line` mentions on methods of the map and 18 on
methods elsewhere; again no method was named by both.

### What the description says

`prmap description 123` sets the PR's description (from GitHub, `--file` for a
draft, or the commit messages on a branch) against the change. It lists the
changed methods and files the description names, what the change does that it
never names (widest-reaching first: a removed route, a method that now raises
or returns something else to callers outside the PR, a new signature, changed
SQL), and code it names that the change does not touch or that the repository
does not have. A sentence saying behaviour stays the same ("no functional
change", "read APIs keep their existing behavior") is checked against what
prmap reads; one about reads is checked against the routes GET requests reach.

On #18561, an AI-assisted PR that moves workflow mutations to a project write
permission, the description says "Read APIs keep their existing behavior".
prmap finds two GET routes that reach changed code:
`GET .../task-definition/{code}/versions/{version}` and its workflow
counterpart call `switchVersion`, whose permission check the PR changed. They
switch versions, so the author likely counts them as mutations, but the
sentence as written does not hold for them. A description in plain words names
little in code, which is not a fault in itself: names count only when written
as code (backticks, `foo()`, CamelCase, snake_case, a file name).

### Before opening a PR

`prmap self-check` maps the branch you are on against its base, uncommitted
and new files included, and lists what the change breaks outside itself
(calls that no longer fit a changed signature, calls to a removed method,
under BREAKS) and what to look at (callers it did not touch of a method that
now raises or returns something else, new methods nothing calls, removed names
still mentioned). It exits 1 when something breaks. Uncommitted files are read
from a commit object made for the occasion with a temporary index; no branch,
index or file of yours changes, and a result is reused while the files and the
base stay the same.

An agent can run it through MCP (`self_check`) before it opens a PR, or a hook
can run it every time Claude Code finishes. With `--hook` it prints nothing
when nothing breaks; when something does, it prints the report to standard
error and exits 2, which in a Stop hook keeps Claude working with the report
in front of it:

```json
{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/path/to/prmap/.venv/bin/prmap self-check --hook"}]}]}}
```

The same command in `.git/hooks/pre-push` stops a push that breaks a caller,
for a person or any agent. prmap does not install either hook.

### Splitting a large change

`prmap split 123` (or on a branch) proposes a stack of smaller PRs. Each part
is whole files, with the tests that call them, and needs only the parts before
it: a file goes after the files whose new methods or new signatures it calls,
and a removed method goes after the code that stops calling it. Files that
need each other stay together. With as few parts as `--size` (changed lines
of code per part, default 400) allows, the cuts go where the fewest calls
between changed methods cross. It prints the plan and the git commands that
would build it, and runs none of them. On #18561 at `--size 60`, it splits 13
files into four parts, each service with its own tests, none needing another,
so they could be opened side by side.

### Where it is kept

Answers, verdicts, coverage, findings and the description check are kept per repository and head commit in
`~/.cache/prmap/reviews/`, and the next map of that commit shows them in a
"From reviews" section, on the rows they concern, and in `--text`. Nothing is
sent anywhere, apart from the questions `--ask` sends to the model you chose.
