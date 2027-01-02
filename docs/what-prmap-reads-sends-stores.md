# What prmap reads, sends and stores

For anyone deciding whether prmap may run on their code. Written 2026-12-10 for version 0.1.0 and
updated 2026-12-13 for the review commands; checked against the code in `prmap/gitio.py`, `prmap/cli.py`,
`prmap/serve.py`, `prmap/template.html`, `prmap/static/`, `prmap/mcp.py`, `prmap/checks.py`,
`prmap/referee.py`, `prmap/coverage.py` and `prmap/review.py`; updated again the same day for
`prmap findings`, `prmap description`, `prmap self-check` and `prmap split` (`prmap/findings.py`,
`prmap/description.py`, `prmap/selfcheck.py`, `prmap/split.py`).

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

## Reads

- **The repository, through git.** Files at the PR's base and head commits, read by blob id with
  `git cat-file`. Nothing is checked out, so no file of the PR is written to disk and no checkout filter
  (git-lfs) runs.
- **The pull request's details, through the GitHub CLI** (`gh pr view`): number, title, URL, author,
  base and head branch names, base commit and merge commit. Only in PR mode; `--base/--head` mode uses
  git alone.
- **`prmap referee` and `prmap findings` only:** the PR's review comments and review summaries, through
  `gh api` (read only). By default only those by AI reviewers are kept; `--everyone` keeps people's too.
- **`prmap description` only:** the PR's title and description, through `gh pr view` (read only), or the
  file you name with `--file`, or the commit messages of the branch.
- **`prmap findings --from` only:** the review logs or text files you name, on this computer; given
  `claude` or `codex`, the newest session that ran in this repo, as for `prmap coverage`. Only the final
  answer of a session is read.
- **`prmap self-check` only:** your working tree, uncommitted and untracked files included (not ignored
  ones, and none larger than 2 MB).
- **`prmap coverage` only:** the session log you name, on this computer: a Claude Code transcript, a Codex
  session file, or a log file. Given `claude` or `codex`, it reads the newest one that ran in this repo,
  under `~/.claude/projects/` or `~/.codex/sessions/`.

## Sends

- **To GitHub:** the questions above, and `git fetch` of the PR's refs and missing file contents, signed in
  as your `gh` login. prmap's git commands borrow gh's credentials for https://github.com, as
  `gh auth setup-git` would, but only for those commands: your git settings are not changed, and a missing
  login fails at once instead of prompting.
- **To a model, only when you ask:** `prmap checks --ask` runs the command you give it (by default
  `claude -p --model haiku`) once per question, with the question on its standard input. Each question holds
  a changed method's changed lines and one caller's code (up to about 60 lines), so that code goes to whoever
  runs the model. prmap asks before running it unless you pass `--yes`.
- **To an agent, when one connects:** `prmap mcp` answers the agent that started it (Claude Code, Codex)
  over standard input and output, with the same kind of text `--text` prints. What the agent does with it,
  including sending it to its model, is the agent's business. The server opens no network port.
- **To the pull request, only with `prmap comment --post PR_LINK`** (the [GitHub Action](github-action.md) runs it): one
  comment holding the names of changed methods, and the paths and lines of code that call them. With `--lines`, which
  the action adds unless told not to, also a review with up to 5 comments of the same kind on changed lines. In the action, the
  map file is also kept as an artifact of the workflow run, which anyone who can read the repository can open.
- **Nothing else.** No telemetry, no analytics, no prmap server. There is no network call in the analysis
  itself.
- **When the map file is opened**, nothing. It uses the system's fonts, and its policy lets it load
  nothing from anywhere.
- **The page `prmap serve` (or `start.sh`) opens** talks only to that server on 127.0.0.1: its script and
  styles come from the server, and the map it shows is the map file above. The server listens on 127.0.0.1
  only, answers only requests addressed to that name, lets in only the browser that opened the link it
  printed, and takes changes only as JSON from its own page. It runs prmap as above, and asks the GitHub
  CLI for the open PRs that request your review.

## Stores

- **One HTML file** (`prmap-….html`, or the `-o` path), containing every changed file whole (smallest
  first, up to about 1.5 MB of code; past that, 30 lines around each changed method) and the lines that
  call the changed methods. Share it only with people who may see the repository.
- **With `--json`,** the same analysis as a JSON file next to it.
- **From the page:** each map and its JSON in `~/.cache/prmap/_maps` (or `--out-dir`), with an index of
  their titles. `prmap --clear-cache` deletes them too. With `--log`, one line per PR in the review log
  you named.
- **What reviews found, per commit:** answers to caller checks, the verdicts on review comments' claims
  (with an excerpt of each comment and its link), and what a review session looked at (files and line
  ranges), in `~/.cache/prmap/reviews/<repo>-<commit>.json` (or `$PRMAP_REVIEWS`). The next map of that
  commit shows them. `prmap --clear-cache` deletes them.
- **For a PR from a repo you have not cloned:** a blobless clone in `~/.cache/prmap/<owner>/<repo>`, kept
  so the next run is quick. `prmap --clear-cache` deletes it.
- **In a repo you have cloned:** the PR's refs under `refs/prmap/…` for the duration of the run, removed
  afterwards. Branches and the working tree are not touched.
- **`prmap self-check`, in your repository:** to read uncommitted files, it writes their contents and a
  commit holding them into the repository's object store (with a temporary index, as `git stash create`
  does). No ref points at them, your index and working tree are not touched, and git's own clean-up removes
  them in time. It keeps each result, the map of the change with the code a map file holds (the changed
  files and the calling lines), in `~/.cache/prmap/self-check/`, so an unchanged tree is not read twice.
  `prmap --clear-cache` deletes those.
- **Findings and the description check** are kept with the other review results above: each finding's
  reviewer, file, line, link and up to 300 characters of its text, and the names the description uses.

## Treats as hostile

A PR's content is its author's. prmap reads files by blob id, so no file name can make it show one file's
code under another's name. It never checks out the PR, so no file of it is written to disk (the cache clone
fetches the blobs it needs by id). File names with newlines or bytes that are not UTF-8, and files over
400 KB, are listed as not read; each file's parse, and the whole run, have a time limit. The page builds
everything as text under a security policy that lets only its own script run, links to GitHub encode each
path segment, and "Copy review notes" escapes Markdown and @mentions. An independent review of these paths
found nine problems, all fixed and each with a test (`tests/test_hostile_input.py`).

## Questions a security review has asked

_None yet. Add each one here, with the answer, as the first teams ask them._
