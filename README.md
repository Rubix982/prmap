# prmap

prmap draws a pull request as a map of methods. Every method the PR adds, changes or removes is a box inside
its folder, the code elsewhere in the repository that calls it is drawn beside it, and each call is a line.
Select a method to see who calls it, what it calls, the routes that reach it and its diff. prmap runs on your
machine and writes one HTML file, which loads nothing from the network.

It reads Python, JavaScript, TypeScript (with TSX and JSX), Go, Java, Rust and C#.

![A map of a small pull request: changed methods in their folders, lines for each call, and a side panel listing a removed method that is still called and a changed signature one caller no longer fits](docs/images/map.png)

**Try a map in your browser:** [six open pull requests](https://rubix982.github.io/prmap/) in httpx,
jackson-databind, axum, DolphinScheduler, gson and clap, or [the demo](https://rubix982.github.io/prmap/demo.html),
the small PR in these screenshots.

- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [Commands](#commands)
- [Reading the map](#reading-the-map)
- [With an AI agent](#with-an-ai-agent)
- [Checking a review](#checking-a-review)
- [For the author of a PR](#for-the-author-of-a-pr)
- [What it reads, sends and stores](#what-it-reads-sends-and-stores)
- [How accurate it is](#how-accurate-it-is)
- [Known limits](#known-limits)
- [Development](#development)

## What it does

| | What you get |
|---|---|
| **Maps a pull request** | Changed methods grouped by component, callers outside the PR as dashed boxes, and a line for every call: solid when the types prove it, dashed with the reason when it is inferred. |
| **Says what breaks** | A removed method that something still calls, and each caller of a changed signature checked against the new parameters ("doesn't fit: leaves out price"). |
| **Shows changed behaviour** | What a changed method now returns, raises or writes differently, each with the condition it sits under, read from the old and new code. |
| **Traces entry points** | The routes, scheduled jobs, interceptors and filters whose calls reach each changed method, with the methods on the way: `POST /checkout` › `checkout` › `OrderService.create_order`. |
| **Gives an AI agent the map** | The same map as plain text, or as an MCP server that Claude Code, Codex and other agents can ask. |
| **Checks a review** | One question per affected caller, a referee for AI review comments, what a review session looked at, reviewers' comments placed on the map, and the PR description set against the change. |
| **Helps the author** | A self-check before opening a PR, which can run as a hook, and a plan for splitting a large PR along the call graph. |

## Quick start

You need git, Python 3.10 or newer and the [GitHub CLI](https://cli.github.com), logged in with `gh auth login`.

```bash
git clone https://github.com/Rubix982/prmap.git
cd prmap
./start.sh
```

`start.sh` installs prmap into `.venv` the first time (about a minute) and opens a page on your computer.
Paste a pull request link, or pick one of the PRs waiting for your review, and its map appears. **Save**
downloads it as one HTML file you can send to someone. The first map of a repository takes longest, while
prmap copies its history (a minute and a half for a mid-sized Rust project); after that a map takes seconds.
The page runs prmap with your GitHub login, so it listens only on
127.0.0.1 and lets in only the browser that opened the link it printed. `start.sh` runs on macOS and Linux; on
Windows, use WSL.

To install only the command:

```bash
pip install "git+https://github.com/Rubix982/prmap"
prmap https://github.com/owner/repo/pull/123
```

<details>
<summary>Install from a clone, with the exact versions prmap is tested with</summary>

```bash
git clone https://github.com/Rubix982/prmap.git
cd prmap
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e . --no-deps
```

To use it from any folder without activating the environment, put `.venv/bin/prmap` on your `PATH`, or add
an alias to your shell's startup file: `alias prmap=/path/to/prmap/.venv/bin/prmap`.

</details>

<details>
<summary>Private and company repositories</summary>

prmap signs in to GitHub as your `gh` login, for `gh` and for its own `git` commands (without changing your
git settings), so it can map any PR that login can open on github.com. If your organisation uses single
sign-on, GitHub may ask you to authorise `gh` for it. If it limits which apps may read its repositories, an
admin approves the GitHub CLI once. A GitHub on its own domain (GitHub Enterprise Server) is not supported
yet. The code stays on your machine; see [what it reads, sends and stores](#what-it-reads-sends-and-stores).

</details>

## Commands

| Command | What it does |
|---|---|
| `prmap <PR link>` | map any GitHub PR from its link (clones into `~/.cache/prmap` the first time) |
| `prmap 123` | map PR #123 of the repository you are in |
| `prmap` | map your current branch against the default branch |
| `prmap --base main --head my-branch` | map any two refs of a local repository |
| `prmap serve` | the page `start.sh` opens: paste a PR link, get its map |
| `prmap 123 --text` | print the map as plain text, for a terminal or an AI agent |
| `prmap text FILE.html` | print a map written earlier as plain text |
| `prmap redraw FILE.html` | give map files written earlier the current look |
| `prmap mcp` | answer an agent's questions about a PR over MCP |
| `prmap checks 123 [--ask]` | one question per caller of a method whose behaviour changed |
| `prmap referee 123` | check what AI review comments claim against the call graph |
| `prmap coverage claude 123` | what a Claude Code or Codex session looked at, against what the change reaches |
| `prmap findings 123 [--from claude]` | place each reviewer's comments on the map, and show where reviewers differ |
| `prmap description 123` | what the PR's description names, against what the change does |
| `prmap self-check [--hook]` | before opening a PR: what your change breaks outside itself |
| `prmap split [123] [--size N]` | propose a stack of smaller PRs for a large change |
| `prmap --clear-cache` | delete the clones and maps prmap keeps in `~/.cache/prmap` |

A map is written as `prmap-….html` in the current folder and opened in your browser.

<details>
<summary>Options</summary>

- `-o FILE` chooses the output file, and `--no-open` leaves the browser closed.
- `--depth N` sets how many folder levels make a component (by default it is worked out from the change).
- `--max-callers N` sets how many outside callers are drawn per method (default 12; the rest are listed in
  the side panel).
- `--json` also writes the analysis as JSON next to the page.
- `--time-limit SECONDS` stops reading and linking after that long and draws what is done (default 600). The
  page says when it stopped early.
- `--repo DIR` reads from a clone other than the current folder.
- `prmap serve` takes `--port`, `--out-dir` (where maps are saved, by default `~/.cache/prmap/_maps`) and
  `--log FILE`, a Markdown table it adds a line to from each map.

In a repository you have cloned, prmap fetches the PR into `refs/prmap/…` for the run, removes those refs
afterwards, and never touches your branches or working tree. For a PR from a repository you have not
cloned, it makes a blobless clone in `~/.cache/prmap/` and keeps it, so the next run is quick. A GitHub
question that gets no answer in a minute, or a clone or fetch that takes more than 15 minutes, stops with a
message instead of hanging.

</details>

## Reading the map

![The demo map with Cart.add_line selected: its one caller is drawn in blue, and the side panel shows the old and new signature, the calling line, "doesn't fit: leaves out price", and the route that reaches it](docs/images/map-breaks.png)

- `+` new, `~` changed, `−` removed. A dashed box is unchanged code outside the PR that calls into the change.
- Columns run from callers on the left to what they call on the right.
- A solid line is a call the types prove. A dashed line is inferred, and the side panel says why: "matched by
  name only", "1 of 2 overloads; the arguments fit more than one", or "1 of 3 implementations of IRepo.Save".
- **Worth a look**, at the top of the side panel, lists removed methods that are still called, callers that
  no longer fit a changed signature, changed methods with many callers outside the PR, methods that now
  raise, and new methods nothing calls yet.
- **Select a method** and its callers turn blue and what it calls orange. The side panel shows each caller
  with its calling line and whether it still fits, the routes and jobs that reach the method, what it now
  does differently, and its diff, with bars to show more of the file.
- **Views:** `C` one card per component, `L` a sortable list of every method, `F` only the selected method's
  neighbours, `B` behaviour changes, `/` search, `Esc` back. A PR with more than 40 changed methods or 8
  components opens on the components view.
- **Copy review notes** puts the summary, the warnings and the changed methods on your clipboard as Markdown.

Everything on the page, with what each part shows and when: [docs/the-map.md](docs/the-map.md).

## With an AI agent

`prmap 123 --text` prints the map as plain text: each changed method with its signature (and the old one),
every caller as `path:line`, marked "inferred" with the reason where the link is not proven and BREAKS where
a call no longer fits, the calls from each route or job down to the changed methods it reaches, and what each
changed method now returns, raises and writes differently. It carries the changed lines too, so an agent need
not run `git diff`. An agent can run it itself, or you can paste it into a prompt.

`prmap mcp` lets an agent ask the call graph directly. For Claude Code, in the repository you review:

```bash
claude mcp add prmap -- /path/to/prmap/.venv/bin/prmap mcp
```

For Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.prmap]
command = "/path/to/prmap/.venv/bin/prmap"
args = ["mcp"]
```

<details>
<summary>The MCP tools</summary>

The agent loads a PR once with `pr_map` (a number, a URL, `base..head`, or nothing for the current branch).
The other tools answer about that change, for any method in the repository, not only the changed ones.

| Tool | Answers |
|---|---|
| `pr_map` | the whole map as text, as `prmap --text` prints it |
| `callers`, `callees` | who calls a method and what it calls, each call with its line of code, sure or inferred and why; for a changed signature, whether each call still fits |
| `reach` | the chains from routes, jobs, mains or public methods down to a method |
| `behaviour` | what a changed method now raises, returns or writes differently, and its changed lines |
| `entry_points` | each entry point that reaches the change, with the changed methods it reaches |
| `caller_checks`, `record_check` | one question per affected caller, and a place to record each answer |
| `check_claim` | the call graph's verdict on one claim a review comment makes |
| `self_check` | the branch being worked on, uncommitted files included, and what it breaks |
| `split_plan` | a stack of smaller PRs for the loaded change |
| `write_map` | the map page, with the answers and verdicts drawn in |

</details>

**Measured with Claude Code.** On five Spring PRs from Apache DolphinScheduler that played no part in shaping
the map, Claude Code (Sonnet 5.5) answered "which endpoints reach this change, and what might break?" three
times each. With the map as text it used 59% fewer tokens than without prmap, and with the MCP tools 74%
fewer, while finding as many endpoints: 59 and 58 of 60, against 57 without. Most of the saving came from one
large PR; on the other four, the text saved 31% and the tools 42%. Agents given the map also followed its
mistakes more often than agents without it checked the code. The setup, every answer and what the test does
not show are in [experiments/agent-tokens](experiments/agent-tokens/README.md).

## Checking a review

Each of these keeps its results per repository and commit, and the next map of that commit draws them in.

- **`prmap checks 123`** writes one small question per caller outside the PR of a method that now raises,
  returns or writes something new: the change, the caller's code with the call marked, and how to judge it.
  An agent can answer them over MCP, or `--ask` puts each to a model command (after asking you, since it
  costs money and sends the code to that model).
- **`prmap referee 123`** reads the comments AI reviewers left (Claude, Codex, CodeRabbit, Copilot, Gemini and
  others), picks out claims a call graph can check, such as "`X` calls `Y`" or "`Z` is never called", and gives
  the graph's verdict on each: supported, contradicted, no such link found, or not checkable.
- **`prmap coverage claude 123`** reads a Claude Code or Codex session log and lists which changed methods,
  outside callers and entry points it opened, saw only in a search result, or never saw. On the map, `R`
  picks out what it never looked at.
- **`prmap findings 123`** places each reviewer's comments on the method its `file:line` points into, marks
  boxes "both commented" or "only Codex", and lists changed methods with something at stake that no reviewer
  commented on.
- **`prmap description 123`** sets the PR's description against the change: what it names, what the change
  does that it never names (widest-reaching first), and sentences such as "no behaviour change" that the code
  contradicts.

Each command, with what it was tried on and what it found: [docs/agents-and-reviews.md](docs/agents-and-reviews.md).

## For the author of a PR

- **`prmap self-check`** maps the branch you are on against its base, uncommitted and new files included,
  and lists what the change breaks outside itself. It exits 1 when something breaks, and changes no branch,
  index or file of yours. With `--hook` it stays silent unless something breaks, so it can run as a Claude
  Code Stop hook or a git pre-push hook:

  ```json
  {
    "hooks": {
      "Stop": [
        {"hooks": [{"type": "command", "command": "/path/to/prmap/.venv/bin/prmap self-check --hook"}]}
      ]
    }
  }
  ```

- **`prmap split 123`** proposes a stack of smaller PRs: whole files with the tests that call them, each part
  needing only the parts before it, cut where the fewest calls cross. It prints the plan and the git commands
  that would build it, and runs none of them.

Details: [docs/agents-and-reviews.md](docs/agents-and-reviews.md#before-opening-a-pr).

## What it reads, sends and stores

prmap asks GitHub about the pull request through `gh`, reads the code from git without checking anything out,
and writes one HTML file. The page fetches nothing.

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
*Only prmap talks to GitHub; the page it writes holds the PR's code and loads nothing.*

- The page contains every changed file whole (up to about 1.5 MB of code), so share it only with people who
  may see the repository.
- The review commands add reads only when you run them: `referee` and `findings` read a PR's comments
  through `gh`, `coverage` reads a session log on this computer, and `checks --ask` sends each question, with
  the code in it, to the model command you give it. `prmap mcp` answers the agent that starts it.
- Maps, cached clones and review results stay in `~/.cache/prmap/`; `prmap --clear-cache` deletes the clones
  and maps.

The full list: [docs/what-prmap-reads-sends-stores.md](docs/what-prmap-reads-sends-stores.md).

<details>
<summary>A pull request's content is treated as hostile</summary>

A PR's content is its author's. prmap reads files by blob id, so no file name can make it show one file's
code under another's name. It never checks out the PR, so no file of it is written to disk (the cache clone
fetches the blobs it needs by id). File names with newlines or bytes that are not UTF-8, and files over
400 KB, are listed as not read; each file's parse, and the whole run, have a time limit. The page builds
everything as text under a security policy that lets only its own script run, links to GitHub encode each
path segment, and "Copy review notes" escapes Markdown and @mentions. An independent review of these paths
found nine problems, all fixed and each with a test (`tests/test_hostile_input.py`).

</details>

## How accurate it is

prmap links a call to a definition by the caller's imports, then the type of the receiver, then the name.
Types come from declarations, fields, what calls return, loops over typed collections, lambda parameters and
generics, among others; calls through an interface or base class link, dashed, to the overrides they may land
in. A function used as a value (a callback, a struct field, a dict entry, a decorator) and a property count too.

**Go and Python, every reference in whole repositories**, against the Go type checker and Pyright. These four
were picked after the rules were written, and measured before and after the December 2026 work on callbacks:

| Repository | Calls found | Used as a value, found | Properties found | Solid links the checker has too |
|---|---|---|---|---|
| task (Go) | 2286 → 2300 of 2318 | 7 → 104 of 104 | | 100% → 99.8% |
| soft-serve (Go) | 2287 → 2300 of 2317 | 11 → 84 of 84 | | 98.5% → 99.7% |
| mitmproxy (Python) | 7381 → 7900 of 8336 | 42 → 355 of 366 | 0 → 1095 of 1310 | 98.1% → 99.2% |
| uvicorn (Python) | 1668 → 1674 of 1735 | 45 → 184 of 205 | 0 → 49 of 49 | 99.1% → 99.8% |

**TypeScript, C# and Rust, the same way**, against the TypeScript compiler, Roslyn and rust-analyzer. These six
were picked after their rules were written:

| Repository | Calls found | Used as a value, found | Properties found | Solid links the checker has too |
|---|---|---|---|---|
| excalidraw (TypeScript) | 21363 → 21541 of 22342 | 139 → 622 of 633 | 0 → 331 of 393 | 96.6% → 99.8% |
| nest (TypeScript) | 24230 → 25676 of 25849 | 185 → 501 of 516 | 10 → 534 of 651 | 97.0% → 99.9% |
| FluentValidation (C#) | 5276 → 5446 of 5633 | 1 → 9 of 12 | 25 → 679 of 706 | 97.3% → 98.3% |
| quartznet (C#) | 58561 → 69829 of 71659 | 306 → 448 of 460 | 277 → 8355 of 8990 | 99.0% → 99.4% |
| bat (Rust) | 794 → 1297 of 1351 | 0 → 10 of 11 | | 99.1% → 97.9% |
| just (Rust) | 11094 → 11392 of 11650 | 0 → 88 of 93 | | 99.2% → 99.9% |

**Java, the same way**, against javac. These three were picked after its rules were written:

| Repository | Calls found | Used as a value, found | Solid links the checker has too | Dashed guesses |
|---|---|---|---|---|
| jsoup | 15925 → 16369 of 16380 | 24 → 42 of 42 | 99.2% → 99.98% | 2064 → 76 |
| mybatis-3 | 13749 → 14191 of 14214 | 49 → 76 of 76 | 99.6% → 99.99% | 2240 → 34 |
| failsafe | 3020 → 3389 of 3410 | 8 → 11 of 11 | 98.8% → 99.9% | 1547 → 65 |

**On merged pull requests**: 491 of them, between 61 and 85 in each language, checked for missed callers, false
"BREAKS" and false "still called" ([how, and what it found](docs/accuracy.md#merged-pull-requests-per-language)).
The last 111, all but one new to it, gave no false "BREAKS" and no crash. Seven of them had callers it missed,
fixed since.

**All six languages**, on PRs from eighteen repositories, checked three ways:

- **On the nine PRs the rules were built on**, every link that turned solid in a round was read by hand, and
  all were correct (70 in the round before last, 40 in the last).
- **On nine PRs picked afterwards** by a fixed rule and never used for tuning, 29 sampled solid lines were all
  correct, and the 25 links later fixes added there were each read, all correct.
- **Against each language's own find-references**, for up to six changed methods per PR:

| | Built-on PRs | Fresh PRs |
|---|---|---|
| Go (gopls) | 1 of 1 | 5 of 5 |
| Rust (rust-analyzer) | 5 of 5 | 8 of 8 |
| C# (csharp-ls) | 46 of 46 | 11 of 11 |
| Python (jedi) | 12 of 13 | 1 of 1 |
| TypeScript (tsc) | 124 of 125 | 5 of 5 |
| Java (jdtls) | 63 of 78 | 30 of 95 |

Most of Java's gap is jdtls counting every call of an overridden library method (`equals`, `Reader.read`) on
any type in the hierarchy, including values that cannot reach the changed one. Treat a dashed line as a lead to
check, not a fact: the checkers confirm about half of them. The rules, the PRs and each gap:
[docs/accuracy.md](docs/accuracy.md).

## Known limits

- There is no full type inference. A value whose type comes from a library call prmap does not know is matched
  by name, and common names on such values (`get`, `save`, `Dispose`, …) are skipped instead of guessed.
- In Rust, calls in the code a macro writes are matched by name only, and other things it generates are not seen. In
  C# and Java neither are generators' files (protobuf); a getter Lombok writes is read as its field.
- Routes are read from annotations, decorators and the classes a handler extends (Spring, JAX-RS, ASP.NET,
  Flask, FastAPI). A handler registered by passing a function to a router call (Express, Hono, gin, axum,
  ASP.NET minimal APIs) is not named; its chains start at the handler.
- Only code in these languages is read. SQL in mapper XML, templates and configuration are not, and there
  are no links between languages (a TypeScript frontend calling a Python API).
- Branches are read only in the plainest case: a call under `if (flag)` from a caller that passes `true` or
  `false` written out is marked "likely not taken". A chain through any other branch can name a route a
  request never takes that way.

<details>
<summary>Every known limit</summary>

- prmap knows a short list of library members and calls, chosen because they settle overloads (`cts.Token`,
  `Task.Delay`, `HttpClient.GetAsync`, `TimeSpan.FromSeconds`), and stops there on purpose: more tables are
  easy to write and hard to review. A value whose type comes from any other library call or
  a Python tuple is matched by name; in Go and Python it is not linked when the value plainly comes from a library.
- Python: a class made inside a function has no box of its own, a field set to different types in different
  methods has no known type, and mocks and `getattr` are not followed. Go: the fields of an unnamed struct (a
  test table) have no known type.
- A call through a library type (`Object`, `java.io.Reader`) is not linked to the repository's overrides of
  that method: any implementation in the world could be behind it. Calls through the repository's own
  interfaces and base classes are.
- Lambdas are typed from the parameter they are passed to in every language, but only C# and Java pick
  overloads by what a lambda returns.
- The signature check counts all numbers as one kind apart from `1.5` for an integer (`int` to `long`
  passes), knows variance only for the common library collections and for C# interfaces that declare
  `out`/`in`, and says nothing about unbounded type parameters. Plain JavaScript is not checked at all.
- A NestJS controller, or a handler registered by passing a function to a router call, is not named as a
  route. For an interceptor, the text quotes where it is registered; it does not work out which routes its
  path patterns cover.
- Changes outside any method (imports, constants, config) are not boxes; those files are listed under
  "Changed files not on the map", and the text carries their changed lines.
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- `prmap mcp` has been used by Claude Code in the token test runs, not yet by Codex. `prmap checks --ask` has
  been run with Claude Haiku on one real PR and the test repository.
- `prmap referee` reads claims only where comments write code names in backticks or as calls, and only a few
  phrasings ("calls", "is called from", "is never called", "has no callers", "throws"). A raise it cannot see
  in a method's own code is "not checkable", not a "no".
- `prmap description` counts a name as named only when it is written as code; it does not read what a
  plain-English description means.
- `prmap findings` places a comment by the file and line it names; a comment about a method that names no
  line is listed but not placed.
- `prmap split` cuts by whole files and sees only calls between methods, so a part can still need a constant,
  a field or configuration from a later one; build and test each part.
- `prmap self-check --hook` has been run by the tests, not yet as a real Claude Code hook. Whether Claude Code
  tells the hook it is already continuing because of it (so the hook can let it stop the second time) was not
  confirmed in its docs; the hook handles that signal if it comes.
- `prmap coverage` counts what the tools it knows show (Read, Grep, cat, sed, nl, head, tail, git diff and
  show, grep and rg with their output). A file an agent read another way, or had in its prompt, does not
  count.

</details>

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests cover what prmap reports for the demo PR, one test for each bug found on real PRs, each language's
extractor, hostile input (file names, sizes, crafted files that used to stall it), properties of the type
helpers and fuzzing of every grammar on garbled files, the per-method diff on many generated inputs, and the
page in headless Chromium: it draws, responds to clicks, and shows hostile PR text without running it. The
browser tests skip if no Chromium is found; point `PRMAP_CHROME` at one to run them.

GitHub runs them all on every pull request, on the oldest Python prmap supports and a current one.

These scripts check prmap against real PRs (they need network access the first time, and a few minutes):

- `python scripts/check_links.py check --set tuned` (or `--set fresh`) reruns prmap on a fixed set of PRs and
  diffs every caller link against the saved lists in `tests/links/`; `save` writes a new baseline after a
  reviewed change.
- `python scripts/measure_refs.py --set last` checks every link in whole Go and Python repositories against the
  Go type checker and Pyright (`--set dev` for the ones the rules were written on; add `--show missed` or
  `--show wrong` to read samples).
- `python scripts/rough_test.py --repos pallets/flask,go-chi/chi --per-repo 4` maps recently merged PRs and lists
  what looks wrong, for you to read (`--skip N` for older ones).
- `python scripts/find_references.py --set tuned --lang go,python` compares prmap's callers with each
  language's own find-references (gopls, rust-analyzer, jdtls, csharp-ls, jedi, the TypeScript compiler),
  which must be installed.

To make the demo PR and map it yourself:

```bash
python examples/make_demo.py /tmp/demo-shop
cd /tmp/demo-shop && prmap --base main --head rate-limit-checkout
```

Or open `examples/demo.html` directly.

The live maps at https://rubix982.github.io/prmap/ are the [`gh-pages`](https://github.com/Rubix982/prmap/tree/gh-pages)
branch: each page is a map file `prmap` wrote, plus an index.

## Licence

MIT; see [LICENSE](LICENSE). prmap's runtime dependencies (tree-sitter and its seven grammars) are MIT as well.
Neither the map file nor the page `prmap serve` shows loads anything from the network; both use your system's
fonts.
