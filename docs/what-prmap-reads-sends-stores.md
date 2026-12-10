# What prmap reads, sends and stores

For anyone deciding whether prmap may run on their code. Written 2026-12-10 for version 0.1.0; checked
against the code in `prmap/gitio.py`, `prmap/cli.py` and `prmap/template.html`.

## Reads

- **The repository, through git.** Files at the PR's base and head commits, read by blob id with
  `git cat-file`. Nothing is checked out, so no file of the PR is written to disk and no checkout filter
  (git-lfs) runs.
- **The pull request's details, through the GitHub CLI** (`gh pr view`): number, title, URL, author,
  base and head branch names, base commit and merge commit. Only in PR mode; `--base/--head` mode uses
  git alone.

## Sends

- **To GitHub:** the questions above, and `git fetch` of the PR's refs and missing file contents, over
  your own `gh` and git credentials.
- **Nothing else.** No telemetry, no analytics, no AI model, no prmap server. There is no network call
  in the analysis itself.
- **When the page is opened**, the browser fetches two typefaces from Google Fonts. That request carries
  no code, but it does tell Google the page was opened, from which address. Offline, the page falls back
  to system fonts.

## Stores

- **One HTML file** (`prmap-….html`, or the `-o` path), containing the code of every changed method and
  of the lines that call them. Share it only with people who may see the repository.
- **With `--json`,** the same analysis as a JSON file next to it.
- **For a PR from a repo you have not cloned:** a blobless clone in `~/.cache/prmap/<owner>/<repo>`, kept
  so the next run is quick. `prmap --clear-cache` deletes it.
- **In a repo you have cloned:** the PR's refs under `refs/prmap/…` for the duration of the run, removed
  afterwards. Branches and the working tree are not touched.

## Treats as hostile

A PR's content is written by its author, so file names, sizes and code are handled as untrusted: files are
read by blob id, odd file names and files over 400 KB are listed as not read, parses and the whole run have
time limits, and the page shows everything as text under a policy that only lets its own script run. An
independent review of these paths, and the tests that came from it, are described in the README.

## Questions a security review has asked

_None yet. Add each one here, with the answer, as the first teams ask them._
