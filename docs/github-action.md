# prmap on every pull request

The GitHub Action maps each pull request when it is opened and leaves one comment: what the PR breaks outside itself, what is worth a look, and a link to the map. The findings most worth checking also go on the changed lines themselves. A later push updates these comments instead of adding more.

**No language model reads your code, and prmap sends it nowhere outside GitHub.** The findings come from the code itself, so the same commits give the same report every time. Only a PR too large to finish within the time limit can vary, and its comment says that prmap ran out of time.

## Set it up

Add this file to your repository as `.github/workflows/prmap.yml`:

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
      - uses: Rubix982/prmap@v0.2.0
```

It needs no checkout step, secret or account. `@v0.2.0` stays on that release; the [releases page](https://github.com/Rubix982/prmap/releases) lists newer ones.

## What it does

- **Comments on the changed lines**, at most 5 at a time, where the change breaks a caller outside the PR, lets a method fail or come back empty when it could not before, or adds code nothing calls. They arrive as one review. A later push edits them, and says so when what they found is gone. Everything else prmap found is in the one comment under the PR.
- **It comments, and nothing else.** It never approves, requests changes or fails the check because of what it found.
- **A PR that changes no method gets no comment**, for example one that only edits documentation.
- **A small diagram** shows the calls behind what it found, broken ones in red, when something breaks or at least three calls are worth a look. It draws at most 8 boxes; a dashed arrow is a call prmap inferred.
- **Changing the PR's base branch** does not run it again; the next push does, and corrects the comment.
- **Open the map** opens the page in your browser. GitHub asks for a login, and keeps the map for as long as the repository keeps its artifacts (90 days unless changed).
- **The workflow run's page** shows the same report.

## Options

| Under `with:` | What it does |
|---|---|
| `comment: false` | leave no comment; the report and the map stay on the run's page |
| `line-comments: false` | leave no comments on the changed lines, only the one under the PR |
| `pr: 123` | map this PR, for a workflow that a pull request did not start |
| `token: …` | use another token than the workflow's own |

## Pull requests from forks

GitHub gives a fork's workflow a token that can only read, so prmap cannot comment there. The report and the map are on the run's page. Do not switch the workflow to `pull_request_target` to get around this unless you know what that event allows.

## What it can see

The action reads the PR's code with git and never checks it out or runs it. The map holds the full source of the changed files, and anyone who can read the repository can open it.
