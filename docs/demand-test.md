# Testing demand by hand

Run prmap yourself on open PRs, put the page where they can open it, reply on the PR with the link, and
count what they do with it. Nothing has been sent yet; whom to send to, and whether to, is your call.

## Decide before sending

- **Who:** 5 to 10 people, each the author or a reviewer of one open PR in a project you know.
- **The numbers, set on 2026-12-10 before any message** (step 2 in `docs/who-is-it-for.md`): go if at
  least 3 say it showed them something, or 2 ask for it on another PR. Stop if one or fewer reply or use it.
- **What counts as use:** they open it, comment on something it showed, or ask for it on another PR.

## Shortlist made on 2026-12-12

How these were found: open PRs in the 18 projects prmap's accuracy was checked on, plus DolphinScheduler; kept
if not a draft, updated in the last month, not yet approved, and changing source files (213 PRs). The four
largest per project were mapped (62 maps), and each was scored on what it shows beyond the diff: callers
outside the PR, changed signatures with outside callers, breaks, routes reached, chain depth. One map per
project was kept from the top, skipping PRs that touch only tests or CI. In these eight maps all 1,101 caller
lines name the method they call (a name check, not a full review), and each number in the drafts below was
checked against its map. Each page loads nothing from the network.

Maps 1–5 are public at https://rubix982.github.io/prmap-maps/ (repo `Rubix982/prmap-maps`, published
2026-12-12 with your go-ahead; commits use your GitHub no-reply address). Maps 6–8 are not published.

| # | PR | Who to write to | What the map shows that the diff doesn't |
|---|---|---|---|
| 1 | [encode/httpx#3927](https://github.com/encode/httpx/pull/3927) "Harden decompression bounds…" (from a fork, opened 12-11, no review yet) | the author `mauroasilva`, and whoever picks up the review | 68 methods touched; `decode` changed signature on all seven content decoders; `Response.read`/`aread` are called from 9 places outside the PR |
| 2 | [FasterXML/jackson-databind#6075](https://github.com/FasterXML/jackson-databind/pull/6075) "Support single-Map `@JsonAnySetter` methods" (fork) | reviewers `cowtowncoder`, `JooHyukKim` | `BeanDeserializer.deserialize`, changed here, is called from 64 places in 39 files outside the PR |
| 3 | [tokio-rs/axum#4016](https://github.com/tokio-rs/axum/pull/4016) "invoke nested router fallback on missing root/slash path" (fork) | reviewer `mladedav` | `Router.nest`, changed here, is called from 35 places in 7 files; `PathRouter.nest` changed its signature |
| 4 | [apache/dolphinscheduler#18793](https://github.com/apache/dolphinscheduler/pull/18793) "Preserve workflow and task ownership in lineage migration" (fork) | reviewers `ruanwenjun`, `SbloodyS`, `caishunfeng` | `TaskDefinitionLogDaoImpl.queryTaskDefineLogList`, changed here, is reached from 31 entry points (12 listed with the calls down to it, 19 more counted), such as `DELETE /projects/{projectCode}/workflow-definition/{code}` |
| 5 | [google/gson#3206](https://github.com/google/gson/pull/3206) "Avoid creating the discarded reflective adapter…" (fork) | reviewer `Marcono1234` | `Gson.getAdapter`, changed here, is called from 21 places in 13 files outside the PR |
| 6 | [clap-rs/clap#6597](https://github.com/clap-rs/clap/pull/6597) "Append inherited global arguments after deferred children" (fork, no review yet) | the author `clubby789` | `Command._build_self` is called from 13 places in 4 files outside the PR |
| 7 | [apache/dolphinscheduler#18736](https://github.com/apache/dolphinscheduler/pull/18736) "Release completed executors without waiting…" (fork) | reviewers `SbloodyS`, `ruanwenjun` | two reporters' constructors and `onWorkflowInstanceHostChanged` changed signature; the lifecycle reporter is called from 7 places |
| 8 | [trpc/trpc#8242](https://github.com/trpc/trpc/pull/8242) "check transformers in `createTRPCClient`" | (skip) | the maintainer's own PR, and an AI review bot already comments on it |

Start with 1–5. Keep 6–7 in reserve. Before linking a map, open it and make it again if the PR has moved on:
the map is of the commit it was made from. All five were remade on 2026-12-13 with the current prmap, from the same commits
as before; only #18793's count moved (30 entry points to 31).

## Comments to post (edit freely; post as yourself, once, no follow-up if ignored)

Each is a reply on the PR, so it reaches the author and reviewers where they already are.

**1. httpx#3927**
> Hi @mauroasilva, I'm building a small tool that maps a PR's changed methods and what calls them, and ran it
> on this one since it touches 68 methods: https://rubix982.github.io/prmap-maps/httpx-3927.html. Among other things it shows that `decode` changed signature on
> all seven content decoders, and that `Response.read`/`aread` are called from 9 places outside this PR. It's one
> static page that loads nothing from the network. If it showed you or a reviewer anything the diff didn't, a
> one-line reply would help me a lot. The tool is open source if you'd like to run it on another PR: https://github.com/Rubix982/prmap. Ignoring this is completely fine.

**2. jackson-databind#6075**
> Hi @cowtowncoder @JooHyukKim, I'm building a small tool that maps a PR's changed methods and what calls
> them: https://rubix982.github.io/prmap-maps/jackson-databind-6075.html. For this PR it shows that `BeanDeserializer.deserialize`, changed here, is called from 64 places in
> 39 files outside the PR. It's one static page that loads nothing from the network. If it showed you anything
> the diff didn't, a one-line reply would help me a lot. The tool is open source if you'd like to run it on another PR: https://github.com/Rubix982/prmap. Ignoring this is completely fine.

**3. axum#4016**
> Hi @mladedav, I'm building a small tool that maps a PR's changed methods and what calls them: https://rubix982.github.io/prmap-maps/axum-4016.html. For this
> PR it shows that `Router.nest`, changed here, is called from 35 places in 7 files, and that `PathRouter.nest`
> changed its signature. It's one static page that loads nothing from the network. If it showed you anything
> the diff didn't, a one-line reply would help me a lot. The tool is open source if you'd like to run it on another PR: https://github.com/Rubix982/prmap. Ignoring this is completely fine.

**4. dolphinscheduler#18793**
> Hi @ruanwenjun @SbloodyS, I'm building a small tool that maps a PR's changed methods, what calls them, and
> which API routes they reach: https://rubix982.github.io/prmap-maps/dolphinscheduler-18793.html. For this PR it traces `TaskDefinitionLogDaoImpl.queryTaskDefineLogList`,
> changed here, back to 31 entry points, such as `DELETE /projects/{projectCode}/workflow-definition/{code}`,
> with the calls down to it. It's one static page
> that loads nothing from the network. If it showed you anything the diff didn't, a one-line reply would help
> me a lot. The tool is open source if you'd like to run it on another PR: https://github.com/Rubix982/prmap. Ignoring this is completely fine.

**5. gson#3206**
> Hi @Marcono1234, I'm building a small tool that maps a PR's changed methods and what calls them: https://rubix982.github.io/prmap-maps/gson-3206.html. For
> this PR it shows that `Gson.getAdapter`, changed here, is called from 21 places in 13 files outside the PR.
> It's one static page that loads nothing from the network. If it showed you anything the diff didn't, a
> one-line reply would help me a lot. The tool is open source if you'd like to run it on another PR: https://github.com/Rubix982/prmap. Ignoring this is completely fine.

## Results

| Who | PR | Opened? | Used it for something? | Asked again? | Their words |
|---|---|---|---|---|---|
| | | | | | |
