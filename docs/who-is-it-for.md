# Who prmap is for, and where they meet it

Options to choose from, drafted 2026-12-09 for the company-side session. Nothing here is decided.

## What is established

prmap reads a pull request and draws its changed methods with who calls them, in Python,
TypeScript/JavaScript, Go, Java, Rust and C#. In the latest checks, on nine PRs it was built on and nine it
never saw, every solid line that was read was correct, and each language's own "find references" found
few callers it missed (see "How accurate the lines are" in the README). It runs locally and writes one
HTML file. Nobody outside this project has used it yet, so whether anyone wants
it is the open question; everything below is a way to find out.

## The problem, stated before a solution

A draft to correct, in the five parts a problem statement needs:

- **Whose problem:** a reviewer opening a PR that touches code they did not write.
- **What would count as success:** they find what the change can break (a removed method still called, a
  signature its untouched callers no longer fit) sooner than by reading the diff file by file.
- **Constraints:** the page holds the repo's code, so it can only go where that code may go; it must run
  without sending code to a service.
- **Who else is involved:** the PR's author, who could run it before asking for review; the team lead who
  would install anything shared.
- **What is not known:** whether reviewers look at callers at all today, and whether a picture is faster
  for them than the diff.

## Where people could meet it

1. **A command a reviewer runs (today's form).** `prmap <PR link>` opens the page. Costs nothing more to
   try. It proves demand if reviewers run it again on their next PR without being asked.
2. **A link on every PR, from CI.** A GitHub Action runs prmap and attaches the page to the PR (as a build
   artifact, so it stays as private as the repo). A few days to build. It proves demand if reviewers click
   the link on PRs where nobody pointed them to it.
3. **A check the author runs before asking for review.** Same command, aimed at "what did I break". It
   proves demand if authors fix a flagged break before review.
4. **A hosted service or GitHub App.** Weeks of work, and it means holding other people's code: accounts,
   storage, security review. Only worth starting after 1 or 2 shows repeat use.

The cheapest way to learn is 1, by hand, before building 2: see `docs/demand-test.md`.

## Why it would exist next to GitHub

GitHub already offers "find references" for some languages, and AI review tools comment on PRs. Either
could add "who calls the changed methods" as a feature. If that is the whole of prmap, it is a feature
they can ship in a quarter. What they are less likely to do, as candidates to test rather than claims:

- check every untouched caller against the new signature, and say which ones break and why;
- cover six languages in one picture, with calls through interfaces and overrides;
- run offline, on the reviewer's machine, with no code leaving it.

Which of these reviewers care about is exactly what the demand test should show.

## To decide in the session

- Who is the first user: reviewers, authors, or a team lead choosing tools for a team.
- Which form to test first, and the number, written down in advance, that would mean stop.
- Whether to keep the repo private while testing (yes for now), and what would make it public.
