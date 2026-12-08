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

Reads Python, JavaScript, TypeScript (including TSX/JSX), Go, Java and Rust.

## Setup (once)

```bash
cd ~/code/code-ref
python3 -m venv .venv            # already done
source .venv/bin/activate
pip install -e .
```

To use it from any folder without activating, add this to `~/.zshrc`:

```bash
alias prmap=~/code/code-ref/.venv/bin/prmap
```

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
haven't cloned, prmap makes a blobless clone in `~/.cache/prmap/`. In a repo you
have cloned, it fetches the PR into `refs/prmap/…` and never touches your
branches or working tree. Delete `~/.cache/prmap` any time.

## On the page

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

## Known rough edges

- Calls are matched by name, not by types or imports. It works well inside a
  class and a file, and for unique names. Common names called on an unknown
  object (`get`, `save`, `run`, …) are skipped instead of guessed. A
  "probably" line can be wrong.
- No links between languages (a TS frontend calling a Python API).
- Changes outside any method (imports, constants, config) aren't boxes; those
  files are listed under "Changed files not on the map".
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- Fonts load from Google Fonts. Offline, it falls back to system fonts.
- The page shows other people's code. Everything is inserted as text, and the
  page's security policy only lets its own script run, so a hostile PR cannot
  run code in your browser through it.
