# Installing and commands

## Install from a clone

This uses the exact versions prmap is tested with.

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

## Private and company repositories

prmap signs in to GitHub as your `gh` login, for `gh` and for its own `git` commands (without changing your
git settings), so it can map any PR that login can open on github.com. If your organisation uses single
sign-on, GitHub may ask you to authorise `gh` for it. If it limits which apps may read its repositories, an
admin approves the GitHub CLI once. A GitHub on its own domain (GitHub Enterprise Server) is not supported
yet. The code stays on your machine; see [what it reads, sends and stores](what-prmap-reads-sends-stores.md).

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

A map is written as `prmap-….html` in the current folder and opened in your browser.

## Options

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
