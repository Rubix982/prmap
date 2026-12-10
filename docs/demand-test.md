# Testing demand by hand

Run prmap yourself on open PRs, send the page to the person who will review or wrote the PR, and count
what they do with it. Nothing has been sent yet; whom to send to, and whether to, is your call.

## Decide before sending

- **Who:** 5 to 10 people, each the author or a reviewer of one open PR in a project you know.
- **The numbers, set on 2026-12-10 before any message** (step 2 in `docs/who-is-it-for.md`): go if at
  least 3 say it showed them something, or 2 ask for it on another PR. Stop if one or fewer reply or use it.
- **What counts as use:** they open it, comment on something it showed, or ask for it on another PR.

## Maps made on 2026-12-09

Open PRs in the projects prmap was tested on, one per language where one was suitable, made with the
current version. They are in `demand/` (ignored by git, because they hold other projects' code).

| PR | What the map shows |
|---|---|
| [pallets/flask#5918](https://github.com/pallets/flask/pull/5918) "automatic options as separate route" | 2 new and 4 changed methods, 109 outside callers, 6 components |
| [spf13/cobra#2597](https://github.com/spf13/cobra/pull/2597) "stop command traversal at `--`" | 1 changed method, 7 outside callers |
| [tokio-rs/axum#4025](https://github.com/tokio-rs/axum/pull/4025) "route the Sec-WebSocket-Accept hash through OpenSSL" | 2 new and 1 changed method |
| [honojs/hono#5709](https://github.com/honojs/hono/pull/5709) "take only a function returned by a ref callback" | 1 changed method, 2 outside callers |
| [google/gson#3139](https://github.com/google/gson/pull/3139) "Locale.US for java.sql.Date and Time" | test changes only: not worth sending |

Maps of PRs in your own team's repos will say more than these: the reviewer knows the code and can tell
whether the page is right.

## A message to send (edit freely)

> I've been building a small tool that maps a PR's changed methods and who calls them, and checks whether
> untouched callers still fit a changed signature. Here's the map for your PR #N (one HTML file, opens in
> a browser, nothing uploaded). Would you look at it while reviewing, and tell me in one line whether it
> showed you anything the diff didn't? Ignoring it is a fine answer too.

## Results

| Who | PR | Opened? | Used it for something? | Asked again? | Their words |
|---|---|---|---|---|---|
| | | | | | |
