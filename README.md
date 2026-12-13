# prmap

An interactive map of a pull request, drawn at the level of methods.

Every method the PR adds, changes or removes is a box. Boxes sit inside their
component (folder), and lines show who calls whom. Methods outside the PR that
call into the changed code appear as dashed boxes, so you can see who is
affected. Select a box to see its callers, what it calls, and the diff of
that one method.

The side panel starts with a short list of things worth checking:

- a removed method that something still calls
- a changed signature whose callers were not touched by the PR
- changed methods with many callers outside the PR
- new methods nothing calls yet

Reads Python, JavaScript, TypeScript (including TSX/JSX), Go, Java, Rust and C#.
Each has been run on real pull requests and its call links checked by hand
(see "How accurate the lines are").

## The quickest way to try it

```bash
git clone https://github.com/Rubix982/prmap.git
cd prmap
./start.sh
```

`start.sh` checks for git, Python 3.10 or newer and the [GitHub CLI](https://cli.github.com) (logged in
with `gh auth login`), installs prmap into `.venv` the first time (about a minute), and opens a
page in your browser. Paste a pull request link anywhere on it, or pick one of the PRs waiting for your
review, and the map appears on the page. It is the same map `prmap <link>` writes as a file (described
under "On the page" below), so what you see is what you send: **Save** downloads it as one HTML file.
Selecting a method sends dots along its lines, the way each call goes.

The first map of a repository takes longest, while prmap copies its history (a minute and a half for a
mid-sized Rust project); after that a map takes seconds.

The page runs prmap with your own GitHub login, so only your computer can open it: the server listens on
127.0.0.1 and lets in only the browser that opened the link it printed. Maps are saved in
`~/.cache/prmap/_maps`, which `prmap --clear-cache` deletes along with the copies of repositories.
`start.sh` runs on macOS and Linux; on Windows, use WSL.

## Setup (once)

You need Python 3.10 or newer and git. For PR links and PR numbers you also
need the [GitHub CLI](https://cli.github.com) (`gh`), logged in with `gh auth login`.

```bash
git clone https://github.com/Rubix982/prmap.git
cd prmap
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt       # the exact versions prmap was tested with
pip install -e . --no-deps
```

**Private and company repositories.** prmap signs in to GitHub as your `gh`
login, for `gh` and for its own `git` commands (without changing your git
settings), so it can map any PR that login can open on github.com. If your
organisation uses single sign-on, GitHub may ask you to authorise `gh` for it.
If it limits which apps may read its repositories, an admin approves the
GitHub CLI once. A GitHub on its own domain (GitHub Enterprise Server) is not
supported yet. The code stays on your machine: see
[what prmap reads, sends and stores](docs/what-prmap-reads-sends-stores.md).

To use it from any folder without activating the environment, put
`.venv/bin/prmap` on your `PATH`, or add an alias to your shell's startup file:

```bash
alias prmap=/path/to/prmap/.venv/bin/prmap
```

## What it reads and talks to

prmap runs on your machine. It asks GitHub about the pull request, reads the
code from git without checking anything out, and writes one HTML file. The
page it writes fetches nothing.

```mermaid
---
title: System context diagram for prmap
config:
  flowchart:
    wrappingWidth: 260
---
flowchart TB
  dev(["<b>Developer</b><br/>[Person]<br/>Runs prmap on a pull request"]):::person
  prmap["<b>prmap</b><br/>[Software system]<br/>Maps the methods a PR touches and who calls them"]:::system
  gh["<b>GitHub</b><br/>[External system]<br/>Holds the pull request and its commits"]:::external
  git["<b>Git repository</b><br/>[External system]<br/>Your clone, or prmap's cached clone"]:::external
  page["<b>Map page</b><br/>[File: one HTML page]<br/>The map, with the code of every changed method"]:::system
  reviewer(["<b>Reviewer</b><br/>[Person]<br/>Reads the map in a browser"]):::person
  dev -->|"runs it with a PR link, a PR number or two branches"| prmap
  prmap -->|"asks for the PR's title and branches, and fetches its commits"| gh
  prmap -->|"reads files at the two commits, without a checkout"| git
  prmap -->|"writes the map, with the diff of each changed method"| page
  reviewer -->|"opens it in a browser"| page
  subgraph key[Key]
    k1(["Person"]):::person
    k2["prmap and what it makes"]:::system
    k3["System outside prmap's control"]:::external
  end
  page ~~~ key
  style key fill:#ffffff,stroke:#aaaaaa,stroke-dasharray:4 3
  classDef person fill:#08427b,color:#fff,stroke:#052e56
  classDef system fill:#1168bd,color:#fff,stroke:#0b4884
  classDef external fill:#8a8a8a,color:#fff,stroke:#5c5c5c
```
*Figure 1. Only prmap talks to GitHub; the page it writes holds the PR's code and loads nothing.*

Because the page contains every changed file whole (up to about 1.5 MB of
code), share it only with people who may see the repository.

The review commands add three things, each only when you run it: `prmap
referee` reads a PR's review comments through `gh`, `prmap coverage` reads a
session log on this computer, and `prmap checks --ask` sends each question,
with the code in it, to the model command you give it. `prmap mcp` answers the
agent that starts it. The details are in
[docs/what-prmap-reads-sends-stores.md](docs/what-prmap-reads-sends-stores.md).

## Use

```bash
prmap https://github.com/owner/repo/pull/123   # any GitHub PR
prmap 123                                      # PR #123 of the repo you're in
prmap                                          # your current branch vs the default branch
prmap --base main --head my-branch             # any two refs in a local repo
prmap redraw prmap-*.html                      # give map files written earlier the current look
prmap 123 --text                               # the map as plain text, for a terminal or an AI agent
prmap text prmap-*.html                        # maps written earlier, as plain text
prmap mcp                                      # answer an agent's questions over MCP (see "In a review with Claude or Codex")
prmap checks 123                               # one question per caller of a method whose behaviour changed
prmap referee 123                              # check what AI review comments claim against the call graph
prmap coverage claude 123                      # what a Claude Code (or Codex) session looked at
prmap findings 123 --from claude               # each reviewer's comments on the map, and where reviewers differ
prmap description 123                          # what the PR's description names, against what the change does
prmap self-check                               # before opening a PR: what your change breaks outside itself
prmap split 123                                # a stack of smaller PRs for a large change, cut along the call graph
```

It writes `prmap-….html` in the current folder and opens it in your browser.
The page is one self-contained file, so you can send it to someone.

Options: `-o FILE` to choose the output, `--no-open`, `--depth N` to choose how
many folder levels make a component (default picks one automatically),
`--max-callers N` for how many outside callers to draw per method (default 12;
the rest are listed in the side panel), `--json` to also save the analysis,
`--time-limit SECONDS` to stop reading and linking after that long and draw what
is done (default 600; the page says when it stopped early).

**PR mode needs the GitHub CLI** (`gh`, logged in). For a PR from a repo you
haven't cloned, prmap makes a blobless clone in `~/.cache/prmap/`, which it
keeps so the next run is quick; `prmap --clear-cache` deletes it. In a repo you
have cloned, it fetches the PR into `refs/prmap/…` for the run, removes those
refs afterwards, and never touches your branches or working tree. A GitHub
question that gets no answer in a minute, or a clone or fetch that takes more
than 15 minutes, stops with a message instead of hanging.

**A PR's content is its author's**, so prmap treats it as hostile. It reads files
by blob id, so no file name can make it show one file's code under another's
name; it never checks out the PR, so no file of it is written to disk (the cache
clone fetches the blobs it needs by id); file names with newlines or bytes that
are not UTF-8, and files over 400 KB, are listed as not read; each file's parse,
and the whole run, have a time limit. The page builds everything as text under a
security policy that lets only its own script run, links to GitHub encode each
path segment, and "Copy review notes" escapes Markdown and @mentions. An
independent review of these paths found nine problems, all fixed and each with
a test (`tests/test_hostile_input.py`).

## On the page

- **What each method takes and returns** is on its box: `(cart, coupon, idempotency_key=None) → Order`.
  A changed signature shows its new parameters in green, dropped ones struck through, and a
  changed return type in amber. "Returns" is only there when the code declares it.
- **The code around a change**: bars above and below a method's code show
  ten more lines of its file, or all of it to the top or the end. Changed files
  are carried whole, smallest first, up to about 1.5 MB of code; past that a
  method keeps 30 lines on each side.
- **Hover a box or a line** for a short note: a method's parameters, return type, old signature and
  callers; a line's caller, callee, the calling line itself and whether it still fits.
- **Reached from**: for each changed method, the routes, scheduled jobs and
  other entry points whose calls lead to it, each with the methods on the way:
  `POST /checkout` › `checkout` › `OrderService.create_order`. Routes are read
  from Spring, JAX-RS, ASP.NET, Flask and FastAPI annotations, joined to the
  class's path. Code a framework runs around requests is an entry point too:
  Spring interceptors, servlet filters, aspects and controller-wide exception
  handlers, ASP.NET middleware and action filters, Flask's before- and
  after-request hooks. Where none is found, the chain starts at the method at
  its top, labelled by what it is: "Public API" for a public method nothing in
  the repo calls (in a library, what its users call), or "Not called in this
  repository". Starts that share the rest of their path share a row
  ("AsyncClient.get, .post, .put › AsyncClient.request › …"); each route keeps
  its own. It walks up to eight steps back, counts tests without following them,
  and prefers a chain of proven links to a shorter one with an inferred step.
- **Select a box** to see who calls it, with the calling line itself
  (`order = service.create_order(cart, None)`), what it calls, and its diff,
  coloured by the same parser prmap uses to read the code.
- **Behaviour**: for a changed method, what it now does differently, read from
  its old and new code: what it can return and what it raises or throws, each
  with the condition it sits under, and the fields it writes, before in red and
  now in green (`+ raise DecodingError("Decompressed content exceeds maximum
  allowed size.") when len(drained) + len(tail) > MAX_DECOMPRESSED_SIZE`). Nothing
  runs, so it is what the code says it can do, not values seen at run time, and
  a return that only renames a variable counts as a change. A changed method
  that now raises is also listed under "Worth a look", with how many callers
  outside the PR may meet it. Python, Java, C#, JavaScript/TypeScript, Go and
  Rust.
- **What breaks**: a removed method lists every line that still calls it,
  right above its removed code, and if a framework called it, the route or job
  that goes away with it ("Was an entry point, gone with it: GET /cluster/query-by-code"). A changed signature checks each caller
  against the new parameters: "fits the new signature", or why not
  ("doesn't fit: leaves out price").
- **Components view** (`C`, or Components in the bar): one card per component,
  with what changed in it and how many calls go between components. A PR with
  more than 40 changed methods or 8 components opens on it; select a card to
  see that component on the map.
- **List view** (`L`, or Map / List in the bar): every method in a table you
  can sort by kind, name, component, size of change, callers, or callers
  outside the PR. Filters and search apply to it too.
- **Components are folders, and Java's are packages**: the folder depth is
  worked out from the changed code (not its tests), deep enough for Java's
  `src/main/java/org/…` paths, and a card under a JVM source root is named by
  its package (`tools.jackson.databind.deser`, or `dolphinscheduler-api ·
  org.apache.dolphinscheduler.api`). An outside caller in Java drops the class
  name its file already gives (`readTree` under `DeserializationContext.java`).
- **Crowded folders split into files**: a busy component splits into its
  subfolders. A flat folder that still holds more than 25
  changed methods across 4 or more files splits into a card per file, so the
  map can lay those files out by who calls whom; files that only call into the
  change stay together under the folder's name.
- **Long cards fold**: a component with more than 15 boxes starts as an index
  of its files, each folded to one line with what it holds ("_decoders.py ·
  33 changed"); click a file's row (the box beside its name shows ▸ folded,
  ▾ open) to open it, and its callers outside the PR fold
  into one more row. Every line is still drawn, from the folded row. Search
  marks a folded file that holds a match, and choosing a method opens its file.
- **Mini-map**: when the map is bigger than the window, a small overview
  above the zoom controls; click or drag it to move around.
- **Show only its neighbours** (`F`): the map shrinks to the selected method,
  its callers (three levels up) and what it calls. Selecting another box in
  this view moves the view to that box, so you can walk up the call chain.
- **Zoom** with `−` `+` and Fit (`0`), or Ctrl/⌘ + scroll, or a pinch.
- **Copy review notes** puts the summary, the warnings and the changed
  methods on your clipboard as Markdown, ready to paste into the PR.
- **Theme** follows your system, or pick light or dark. The side panel can be
  dragged wider, and long diff lines can wrap.
- **Keys:** `/` find, `F` neighbours, `L` map or list, `C` components, `−` `+` `0` zoom, `Esc` back.

What the boxes and lines mean:

- `+` new, `~` changed, `−` removed, dashed box: unchanged code outside the PR
  that calls something the PR changed.
- Columns run from callers (left) to what they call (right).
- Solid line: a call the types prove. Dashed: an inferred call, and the side
  panel and hover note say why: "matched by name only (x.save)" when the
  receiver's type is not known, "1 of 2 overloads; the arguments fit more than
  one", or "1 of 3 implementations of IRepo.Save" for a call through an
  interface or base class. A call through an interface or abstract method with
  only one implementation outside the tests is solid: it can only land there. A
  library's users may add implementations the repo doesn't have, so in a library
  this can be wrong.
- Hover or select a box: blue lines are its callers (faint blue, their callers),
  orange lines are what it calls. A key on the map says so while a method is in
  focus, and the side panel's "Called by" and "Calls" carry the same colours.
- On a busy map (more than 30 lines on screen) the lines rest as one per pair
  of cards, as thick as the calls it carries, with the count at its end, and
  calls within a card are not drawn. Point at a method, or select it, and its
  own lines appear, those inside its card included. Point at a card-to-card
  line to see which calls it carries.
- The chips at the top filter by kind. Tests are hidden at first when there are
  more than 12 of them.
- `Esc` goes back to the overview. A selected box's link (`…html#b12`) reopens it.

## For an AI agent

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
[experiments/agent-tokens](experiments/agent-tokens/README.md).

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

In the token test above, on five PRs that played no part in shaping the map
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
[experiments/agent-tokens](experiments/agent-tokens/README.md).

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

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

They cover what prmap reports for the demo PR, one test for each bug found on
real PRs, each language's extractor, hostile input (file names, sizes, crafted
files that used to stall it), properties of the type helpers and fuzzing of every
grammar on garbled files, a check of the per-method diff on many generated
inputs, and the page in headless Chromium: it draws, responds to clicks, and
shows hostile PR text without running it.

Two scripts check prmap against real PRs (they need network access the first
time, and a few minutes):

- `python scripts/check_links.py check --set tuned` (or `--set fresh`) reruns
  prmap on a fixed set of PRs and diffs every caller link against the saved
  lists in `tests/links/`; `save` writes a new baseline after a reviewed change.
- `python scripts/find_references.py --set tuned --lang go,python` compares
  prmap's callers with each language's own find-references (gopls,
  rust-analyzer, jdtls, csharp-ls, jedi, the TypeScript compiler), which must
  be installed. The browser tests skip
if no Chromium is found; point `PRMAP_CHROME` at one to run them.

## Try it on the demo

```bash
python examples/make_demo.py /tmp/demo-shop
cd /tmp/demo-shop && prmap --base main --head rate-limit-checkout
```

Or open `examples/demo.html` directly.

## How accurate the lines are

prmap matches a call to a definition using, in order: the caller's imports,
the type of the receiver, and finally the name. The receiver's type can come
from:

- a declaration: `IRepo repo`, `other: Self`, `s *Server`, `const app = new Hono()`
- a field: `self.repo = Repo()`, or `self.app = app` where `app: Flask`
- what a call returns: `get_repo().save()`, `Router::new().nest()`,
  `repo = get_repo(); repo.save()`
- a static property or constant: `Pipe.Empty`, declared `static Pipe Empty`.
  A library type's `CancellationToken.None` and `TimeSpan.Zero` count as that type.
- a module-level variable, in the same file, an imported one, or one from the
  same Go package: `LIMITER = RateLimiter()`
- a loop over a typed collection: `for c in self.conns`, `for (const c of conns)`,
  `for _, c := range conns`, `foreach (var c in conns)`
- calling a function-typed value: `factory()` where `factory: Callable[[], Repo]`,
  `Func<Repo>`, or a named delegate type
- a lambda's parameter, from the parameter it is passed to. In Polly's
  `Component.ExecuteCore((context, state) => state(context), context, callback)`,
  `state` is whatever `callback` is. A library collection method's lambda
  (`repos.forEach(r => …)`, `items.Select(x => …)`) gets one item of the collection.
- a few library members and calls that come up all the time:
  `cts.Token`, `Task.Delay(…)`, `client.GetAsync(…)`, static factories like
  `TimeSpan.FromSeconds(1)` and `Duration::from_secs(1)`, and generics that
  hand back their type argument (`sp.GetRequiredService<IRepo>()`)
- a generic return filled in from the call. That covers an explicit type
  argument (`Resolve<Repo>()`), a class argument (`get(Repo)`,
  `make(Repo.class)`), the receiver's type arguments (`Box<Repo>.get()`), and
  C# extension methods (`static TB AddTimeout<TB>(this TB b)`, so
  `new Builder().AddTimeout(5).Build()` stays a builder)

A method the receiver's class inherits counts as its own, and so do a Go
struct's embedded structs. A call to an interface or base method also links,
dashed and marked "through IRepo.Save", to the overrides it may land in at run
time: in implementing classes, and in subclasses (in C#, only `override`
methods; same-named classes in twin packages only to their own twin). So a
changed implementation shows who reaches it. A call to a parameter or local (`callback()`) is
not a call to some function elsewhere with that name. When two classes of the
same name live in different places (httpx's sync and async twins) and the
type doesn't say which, the line stays dashed.

Among overloads, prmap picks by the number of arguments, then by their types.
For literals, typed values and `new X()` it compares the types, generics
included: `new ValueTask<int>(…)` takes the generic overload. For lambdas it
compares the parameter count, and in C# what the lambda gives back: it types
what the lambda returns (`ct => GetMemberAsync(ct)` gives a `ValueTask<Member>`)
and knows that an async lambda awaiting a bare Task gives nothing. A method
passed by name (`ExecuteAsync(DoSomething)`) counts as its delegate type.
C# cannot infer a type parameter from `null`, `default` or a lambda that only
throws, so an overload whose `TResult` only that argument could fill is ruled
out, as the compiler does. These are checked against `Func<…>`, `Action<…>`,
`Callable[…]`, `Fn(…)`, `(a) => b`, `func(…)` and named delegate types. prmap also rules out what the caller cannot reach:
`private` members of other classes, and Rust items without `pub` in another
crate.

The signature check uses the same comparison. Union types (`int | None`,
`Optional[X]`, `A | B`) fit if any member fits. A class's type parameters are
filled in from the receiver, so `Box<Store>.Put("text")` breaks. A method's
bounded type parameter takes only what its bound takes (`where R : Store`).
Unbounded type parameters say nothing. C# `implicit operator`s count as fitting
(`Charge(10)` where `Money` has `implicit operator Money(decimal)`), and `1.5`
does not fit an `int`. Generic arguments follow each language's variance: a
`List<Derived>` fits an `IEnumerable<Base>` (C#) or a `Sequence[Base]`
(Python) but not a `List<Base>`, and Java's `List<? extends Base>` takes it.
TypeScript and Go compare shapes, not names, so passing a different class is
not called a break there.

Accuracy was checked in three ways. All the PRs below were cloned and run by
`scripts/check_links.py`, and the call sites were read by hand.

**On the nine PRs the rules were built on** (hono #5693, cobra #2356, flask
#5928, httpx #3673, gson #3185, commons-lang #1927, axum #3981, Polly #3313,
MediatR #1192): every link that turned solid in a round was read, and all were
correct. That was 70 in the round before last and 40 in the last; earlier rounds
sampled 28 of 28, 30 of 30, 45 of 45 and 30 of 30. Solid lines went from 224 to
398, 425, 497 and now 537 over the rounds. Of the 24 dashed lines left, 23 are
calls through an interface, base class or enum that may land in that override,
labelled as such; one is a single correct link. The signature check said "fits"
for all 103 callers it checked on these merged PRs, which compile, so it raised
no false alarm there.

**On nine PRs picked afterwards** by a fixed rule and never used for tuning
(gin #4878, chi #1269, jackson-databind #6555, commons-io #952, clap #6569,
ripgrep #3630, starlette #3736, trpc #8274, serilog #2343): 29 sampled solid
lines, all correct. Fixes made since added 25 links there, each read, all
correct (79 links now: 76 solid, 3 dashed through a base class).

**Against each language's own "find references"** (`scripts/find_references.py`,
up to six changed methods per PR, picked at random, tests excluded): how many
of the callers the tool found prmap also found.

| | Built-on PRs | Fresh PRs |
|---|---|---|
| Go (gopls) | 1 of 1 | 5 of 5 |
| Rust (rust-analyzer) | 5 of 5 | 8 of 8 |
| C# (csharp-ls) | 46 of 46 | 11 of 11 |
| Python (jedi) | 12 of 13 | 1 of 1 |
| TypeScript (tsc) | 124 of 125 | 5 of 5 |
| Java (jdtls) | 63 of 78 | 30 of 95 |

The Python and TypeScript gaps are not calls: an attribute named in a tuple, and
a field assigned another field. The Java gaps are mostly not either: for a method
that overrides a library method (`equals`, `hashCode`, `java.io.Reader.read`),
jdtls counts every call of that method on any type in the hierarchy, including
`Object`-typed values and other `Reader` classes that cannot reach the changed
one (65 of the 95 on the fresh PRs), and other enum constants' overrides; one
is a documentation link. prmap also found callers the tools missed: 37 hono
adapter tests that import the package by name (the TypeScript compiler needs
`node_modules` to follow that) and two flask tests jedi could not type. The
comparison found real gaps too, now fixed: test callbacks did not see their
describe block's variables, top-level code was not typed, `super` calls, Java
try-with-resources and enum constants, Polly's local helper functions, and Java
array creation (`new char[1]`).

These are a few hundred links from eighteen repositories. Treat a dashed line as
a lead to check, not a fact.

## Known rough edges

- There is no full type inference. prmap knows a short list of library members
  and calls, chosen because they settle overloads (`cts.Token`, `Task.Delay`,
  `HttpClient.GetAsync`, `TimeSpan.FromSeconds`), and stops there on purpose:
  more tables are easy to write and hard to review. A value whose type comes from
  any other library call, a Python `with … as x` block or a Python tuple is
  matched by name. Common names on such values (`get`, `save`, `Dispose`, …) are
  skipped instead of guessed.
- A call through a library type (`Object`, `java.io.Reader`) is not linked to
  the repo's overrides of that method: any implementation in the world could be
  behind it. Calls through the repo's own interfaces and base classes are.
- Lambdas are typed from the parameter they are passed to in every language, but
  only C# and Java pick overloads by what a lambda returns.
- The signature check counts all numbers as one kind apart from `1.5` for an
  integer (`int` to `long` passes), knows variance only for the common library
  collections and for C# interfaces that declare `out`/`in`, and says nothing
  about unbounded type parameters. Plain JavaScript is not checked at all.
- Routes are recognised only from annotations, decorators and the classes a
  handler extends. A handler registered by passing a function to a router call
  (Express, Hono, gin, axum, ASP.NET minimal APIs) or a NestJS controller is not
  named: its chains start at the handler, as "Public API". For an interceptor
  the text quotes where it is registered; it does not work out which routes its
  path patterns cover.
- Only code in the six languages is read. SQL in MyBatis mapper XML, templates
  and config are not, so a route that reaches a changed query is not traced
  (one such endpoint in the agent test above).
- No links between languages (a TS frontend calling a Python API).
- Changes outside any method (imports, constants, config) aren't boxes; those
  files are listed under "Changed files not on the map".
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- The page shows other people's code. Everything is inserted as text, and the
  page's security policy only lets its own script run, so a hostile PR cannot
  run code in your browser through it.
- The review commands are new. `prmap mcp` has been used by Claude Code in 15
  test runs, not yet by Codex. `prmap checks --ask` has been run with Claude Haiku
  on one real PR and the test repo, so far.
- `prmap referee` reads claims only where comments write code names in
  backticks or as calls, and only a few phrasings ("calls", "is called from",
  "is never called", "has no callers", "throws"). A raise it cannot see in a
  method's own code is "not checkable", not a "no".
- The call graph sees branches only in the plainest case: a method that calls
  the next step only under `if (flag)` or its `else`, called with `true` or
  `false` written out. Such a step is kept and marked "likely not taken", with
  the reason. A branch on anything else (a comparison, an enum, a field) is not
  read, so a chain through it can name a route a request never takes that way.
- `prmap description` counts a name as named only when it is written as code;
  it does not read what a plain-English description means.
- `prmap findings` places a comment by the file and line it names; a comment
  about a method that names no line is listed but not placed.
- `prmap split` cuts by whole files and sees only calls between methods, so a
  part can still need a constant, a field or configuration from a later one;
  build and test each part.
- `prmap self-check --hook` has been run by the tests, not yet as a real
  Claude Code hook. Whether Claude Code tells the hook it is already
  continuing because of it (so the hook can let it stop the second time) was
  not confirmed in its docs; the hook handles that signal if it comes.
- `prmap coverage` counts what the tools it knows show (Read, Grep, cat, sed,
  nl, head, tail, git diff and show, grep and rg with their output). A file an
  agent read another way, or had in its prompt, does not count.

## Licence

MIT; see `LICENSE`. prmap's runtime dependencies (tree-sitter and its seven
grammars) are MIT as well. Neither the map file nor the page `prmap serve`
shows loads anything from the network; both use your system's fonts.
