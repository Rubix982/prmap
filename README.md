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

## Setup (once)

```bash
cd ~/code/code-ref
python3 -m venv .venv                 # already done
source .venv/bin/activate
pip install -r requirements.txt       # the exact versions prmap was tested with
pip install -e . --no-deps
```

To use it from any folder without activating, add this to `~/.zshrc`:

```bash
alias prmap=~/code/code-ref/.venv/bin/prmap
```

## What it reads and talks to

prmap runs on your machine. It asks GitHub about the pull request, reads the
code from git without checking anything out, and writes one HTML file. The
page it writes fetches nothing except its fonts.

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
  fonts["<b>Google Fonts</b><br/>[External system]<br/>Serves the page's two typefaces"]:::external
  dev -->|"runs it with a PR link, a PR number or two branches"| prmap
  prmap -->|"asks for the PR's title and branches, and fetches its commits"| gh
  prmap -->|"reads files at the two commits, without a checkout"| git
  prmap -->|"writes the map, with the diff of each changed method"| page
  reviewer -->|"opens it in a browser"| page
  page -->|"loads fonts, and nothing else"| fonts
  subgraph key[Key]
    k1(["Person"]):::person
    k2["prmap and what it makes"]:::system
    k3["System outside prmap's control"]:::external
  end
  fonts ~~~ key
  style key fill:#ffffff,stroke:#aaaaaa,stroke-dasharray:4 3
  classDef person fill:#08427b,color:#fff,stroke:#052e56
  classDef system fill:#1168bd,color:#fff,stroke:#0b4884
  classDef external fill:#8a8a8a,color:#fff,stroke:#5c5c5c
```
*Figure 1. Only prmap talks to GitHub; the page it writes holds the PR's code and loads nothing but fonts.*

Because the page contains the code of every changed method, share it only
with people who may see the repository.

## Use

```bash
prmap https://github.com/owner/repo/pull/123   # any GitHub PR
prmap 123                                      # PR #123 of the repo you're in
prmap                                          # your current branch vs the default branch
prmap --base main --head my-branch             # any two refs in a local repo
```

It writes `prmap-….html` in the current folder and opens it in your browser.
The page is one self-contained file, so you can send it to someone.

Options: `-o FILE` to choose the output, `--no-open`, `--depth N` to choose how
many folder levels make a component (default picks one automatically),
`--max-callers N` for how many outside callers to draw per method (default 12;
the rest are listed in the side panel), `--json` to also save the analysis.

**PR mode needs the GitHub CLI** (`gh`, logged in). For a PR from a repo you
haven't cloned, prmap makes a blobless clone in `~/.cache/prmap/`, which it
keeps so the next run is quick; `prmap --clear-cache` deletes it. In a repo you
have cloned, it fetches the PR into `refs/prmap/…` for the run, removes those
refs afterwards, and never touches your branches or working tree. A GitHub
question that gets no answer in a minute, or a clone or fetch that takes more
than 15 minutes, stops with a message instead of hanging.

## On the page

- **Select a box** to see who calls it, with the calling line itself
  (`order = service.create_order(cart, None)`), what it calls, and its diff,
  coloured by the same parser prmap uses to read the code.
- **What breaks**: a removed method lists every line that still calls it,
  right above its removed code. A changed signature checks each caller
  against the new parameters: "fits the new signature", or why not
  ("doesn't fit: leaves out price").
- **List view** (`L`, or Map / List in the bar): every method in a table you
  can sort by kind, name, component, size of change, callers, or callers
  outside the PR. Filters and search apply to it too.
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
- **Keys:** `/` find, `F` neighbours, `L` map or list, `−` `+` `0` zoom, `Esc` back.

What the boxes and lines mean:

- `+` new, `~` changed, `−` removed, dashed box: unchanged code outside the PR
  that calls something the PR changed.
- Columns run from callers (left) to what they call (right).
- Solid line: a call prmap is sure about. Dashed: matched by name only
  (for example `x.save()` where the type of `x` is unknown).
- Hover or select a box: blue lines are its callers (faint blue, their callers),
  dark lines are what it calls.
- The chips at the top filter by kind. Tests are hidden at first when there are
  more than 12 of them.
- `Esc` goes back to the overview. A selected box's link (`…html#b12`) reopens it.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

They cover what prmap reports for the demo PR, one test for each bug found on
real PRs, each language's extractor, a check of the per-method diff on many
generated inputs, and the page in headless Chromium: it draws, responds to
clicks, and shows hostile PR text without running it. The browser tests skip
if no Chromium is found; point `PRMAP_CHROME` at one to run them.

## Try it on the demo

```bash
python examples/make_demo.py /tmp/demo-shop
cd /tmp/demo-shop && prmap --base main --head rate-limit-checkout
```

Or open `examples/demo.html` directly.

## How accurate the lines are

prmap matches a call to a definition using, in order: the caller's imports,
the type written down for the receiver (`IRepo repo`, `other: Self`,
`s *Server`, `const app = new Hono()`, `self.repo = Repo()`), the type the
previous call in a chain returns (`get_repo().save()`, `Router::new().nest()`,
`repo = get_repo(); repo.save()`), and finally the name. Among overloads it
picks by the number of arguments, then by their types: literals, typed
variables, `new X()`, and a lambda's parameter count and whether it returns a
value, compared with `Func<…>`, `Action<…>`, `Callable[…]`, `Fn(…)`,
`(a) => b` and `func(…)` parameters. It rules out what the caller cannot reach
(`private` members of other classes, Rust items without `pub` in another
crate).

I checked the lines by drawing random caller links, at most two per method,
from nine real PRs (hono #5693, cobra #2356, flask #5928, httpx #3673,
gson #3185, commons-lang #1927, axum #3981, Polly #3313, MediatR #1192) and
reading each call site.

- **Solid lines**: 30 of 30 correct in the latest sample, after 45 of 45 and
  30 of 30 in earlier rounds.
- **Dashed lines**: of 20 sampled, 10 were right, 1 was wrong, and 9 were
  overloads the call could not tell apart (one of the linked overloads is
  the real one), mostly Polly calls whose arguments have no written type
  (`var token = CancellationToken.None`).
- **Over the last rounds**, on the same nine PRs, solid lines went from 224 to
  398 and dashed lines from 173 to 113 as these rules were added.
- **Signature checks**: on those nine merged PRs, which compile, every one of
  108 caller checks said "fits", so the check raised no false alarms there.
- **Missed callers**: for four methods, prmap found every call site that a
  text search for `name(` finds. A text search cannot see functions passed
  as values, so this is not a full count of what it misses.

These are small samples from nine repositories. Treat a dashed line as a lead
to check, not a fact.

## Known rough edges

- There is no full type inference. A value whose type is not written
  anywhere prmap reads (`var x = Pipe.Empty`, a delegate's result, a generic
  `T`) is matched by name, and common names on such values (`get`, `save`,
  `Dispose`, …) are skipped instead of guessed.
- The signature check counts arguments and compares the types it can see
  (literals, declared types, class bases, lambda shape). It does not follow
  generics, conversions or union types, so it says nothing rather than guess
  there. Plain JavaScript is not checked at all.
- No links between languages (a TS frontend calling a Python API).
- Changes outside any method (imports, constants, config) aren't boxes; those
  files are listed under "Changed files not on the map".
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- Fonts load from Google Fonts. Offline, it falls back to system fonts.
- The page shows other people's code. Everything is inserted as text, and the
  page's security policy only lets its own script run, so a hostile PR cannot
  run code in your browser through it.
