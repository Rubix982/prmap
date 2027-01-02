# prmap

A diff shows what a pull request changed. It doesn't show what else calls that code. prmap draws both on one page:
every method the PR adds, changes or removes, the code that calls it, and the calls that no longer fit.

[![A short video: a reviewer reads a 13-file pull request and approves it, and the cart breaks because one call to a changed method was just above where the diff starts; the same review with prmap shows that call](docs/images/prmap.webp)](https://rubix982.github.io/prmap/demo.html)

**[Try this map in your browser](https://rubix982.github.io/prmap/)**, on prmap's home page.

prmap reads Python, JavaScript, TypeScript, Go, Java, Rust and C#. It runs on your pull requests as
a GitHub Action, or on your computer, and writes one HTML file that loads nothing from the network.

**No language model is involved in making the map.** prmap works out the calls from the code itself, so the same
commits give the same map every time, and each finding points to the line it comes from. Your code reaches a model only
if you run `prmap checks --ask` or [give the map to an AI agent](docs/what-prmap-reads-sends-stores.md#sends).

## On every pull request

prmap can comment on each pull request by itself: what it breaks outside itself, what is worth a look, and a link to
the map. The findings most worth checking also go on the changed lines. Save this as `.github/workflows/prmap.yml` in your repository:

```yaml
name: prmap

on:
  pull_request:
    types: [opened, reopened, synchronize, ready_for_review]

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: prmap-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  review:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: Rubix982/prmap@v0.3.0
```

It needs no secret or account, and it never approves or blocks a PR.
[Options, pull requests from forks, and what it can see](docs/github-action.md).

## On your computer

You need git and the [GitHub CLI](https://cli.github.com), logged in with `gh auth login`. With
[uv](https://docs.astral.sh/uv/), there is nothing to install:

```bash
uvx --from git+https://github.com/Rubix982/prmap prmap https://github.com/owner/repo/pull/123
```

With pip, on Python 3.10 or newer:

```bash
pip install "git+https://github.com/Rubix982/prmap"
prmap https://github.com/owner/repo/pull/123
```

The map opens in your browser. The first map of a large repository can take a minute or two, while prmap copies its
history; after that it takes seconds. To paste links into a page instead of a terminal, run `prmap serve`.

To update, add `--refresh` after `uvx`, or `--force-reinstall` after `pip install`.
[Installing from a clone, and private repositories](docs/commands.md).

## Reading the map

![The demo map with Cart.add_line selected: its one caller is drawn in blue, and the side panel shows the old and new signature, the calling line, "doesn't fit: leaves out price", and the route that reaches it](docs/images/map-breaks.png)

- `+` is new, `~` changed and `−` removed. A dashed box is code outside the PR that calls into it.
- **Select a method**: its callers turn blue and what it calls turns orange. The side panel shows each calling line,
  whether it still fits, the routes that reach the method, and its diff.
- A solid line is a call the types prove. **A dashed line is a guess**, and the side panel says what it rests on.
- **Worth a look**, in the side panel, lists what to check first: removed methods still called, and callers that no
  longer fit.

Everything on the page, and the keys: [docs/the-map.md](docs/the-map.md).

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
| `prmap comment MAP.html [--post PR_LINK]` | a map as a short comment for its PR; `--post` leaves it there, or updates the last one; `--lines` also comments on the changed lines |
| `prmap split [123] [--size N]` | propose a stack of smaller PRs for a large change |
| `prmap --clear-cache` | delete the clones and maps prmap keeps in `~/.cache/prmap` |

Every option: [docs/commands.md](docs/commands.md#options).

## With an AI agent

`prmap 123 --text` prints the map as plain text for an agent to read. `prmap mcp` lets an agent ask about any method
in the repository. For Claude Code:

```bash
claude mcp add prmap -- uvx --from git+https://github.com/Rubix982/prmap prmap mcp
```

On five pull requests from Apache DolphinScheduler, Claude Code used 59% fewer tokens with the text and 74% fewer with
the MCP tools, and found about as many of the affected endpoints. Most of that saving came from one large PR, and
agents also repeated the map's mistakes. [The test, with every answer](experiments/agent-tokens/README.md).

The MCP tools, Codex, checking an AI review, and hooks for authors:
[docs/agents-and-reviews.md](docs/agents-and-reviews.md).

## How accurate it is

prmap was compared with each language's own type checker on 13 whole repositories picked after its rules were written:

- it found 94.8% to 99.9% of the calls the checker found;
- 97.9% to 99.99% of its solid lines were calls the checker has too.

It has also been run on 491 merged pull requests, at least 61 in each language. The tables, the method and what it got
wrong: [docs/accuracy.md](docs/accuracy.md).

**It can miss callers.** It has no full type inference, reads no SQL, templates or configuration, follows no calls from
one language to another, and names no routes for Express, gin or axum. [Every known limit](docs/known-limits.md).

## Your code

prmap reads the repository with git, without checking anything out, and asks GitHub about the PR through `gh`. The map
holds the full source of the changed files, so share it only with people who may see the repository. Commands that send
code to a model do so only when you run them.
[What it reads, sends and stores](docs/what-prmap-reads-sends-stores.md).

## Working on prmap

[docs/development.md](docs/development.md) covers the tests, the accuracy scripts, and making the demo and the video.
Found a missing or wrong caller? [Open an issue](https://github.com/Rubix982/prmap/issues) with the PR's link.

## Licence

MIT; see [LICENSE](LICENSE). prmap's runtime dependencies (tree-sitter and its seven grammars) are MIT as well.
Neither the map file nor the page `prmap serve` shows loads anything from the network; both use your system's
fonts.
