# Later

Parked on 2026-12-09, after the fifth round. Nothing here is started. The first two items
matter most: whether the accuracy numbers hold on PRs prmap was never tuned on, and whether
anyone wants the map.

## Is it as accurate as the README says?

1. **Measure on fresh PRs.** Every rule so far was found and fixed on the same nine PRs, so
   "497 solid lines, none wrong" is a score on the training set. Take about six merged PRs it
   has never seen, two per language where links were thin (Go: cobra had 1 link; Java;
   Rust), read a random sample of solid and dashed lines, and report those numbers apart
   from the nine.
2. **Count missed callers against a real tool.** Recall has only been checked for four methods,
   against a text search. For a few methods per language, compare prmap's callers with
   "find references" from the language's own server (gopls, rust-analyzer, pyright, Roslyn,
   jdtls) and report what prmap misses.
3. **Keep the nine-PR link lists as a regression check.** The diff that caught every change
   this round lives in a scratch folder. Move it into the repo as a script that reruns the nine
   PRs and diffs against saved lists. It stays out of the default test run because it needs the clones.

## Is the code safe to run on other people's PRs?

4. **Have the untrusted-input paths reviewed by something other than the session that wrote
   them.** The same agent wrote the code and its tests, so the tests are not independent
   assurance. Look in particular at:
   - HTML escaping and the page's security policy (render.py, template.html);
   - the git and gh calls that take refs, paths and repo names from a PR (gitio.py, cli.py):
     argument injection such as a ref named `--upload-pack=…`, and paths escaping the cache folder.
5. **Property tests and fuzzing.** For the type texts (typetext.py): `split`, `union`,
   `substitute` and `top_args` on generated input, and "a compatibility check never throws on any
   string". For the extractors: feed each grammar garbled and truncated files.
6. **Limits for hostile repos.** Files over 400 KB are already skipped. Still missing: a time
   budget for the whole analysis, a cap on files parsed, and a guard against very deep call
   chains (the recursion limit is raised to 8000 to type long chains).

## Code health

7. **Split the two big files by job.** langs.py (about 2,000 lines) holds per-language syntax,
   type collection, parameters and the fit check, and colouring. analyze.py (about 1,500) holds
   the index, resolution, the typer, the pipeline and serialisation. Move the typer and the index
   into modules of their own before the next large rule.
8. **Decide where the library tables stop.** LIBRARY, LIBRARY_CALLS, FACTORY, GIVES_TYPE_ARG,
   COLLECTIONS and VARIANCE are hand-written and will keep growing. Either stop at the few
   entries that settle overloads, or read real stubs (typeshed, .NET reference docs,
   TypeScript's lib.d.ts). Stopping is likely better: new tables are easy to write and hard to review.

## Rough edges, only when a real PR needs them

9. Go interfaces: compute method sets, so a call through an interface reaches the structs that satisfy it.
10. Lambda typing outside C# (TypeScript overloads, Java functional interfaces).
11. httpx's twin packages: `httpx.HTTPParser(...)` names its package, so use that to pick the twin.

## The map

12. **Large PRs.** The page is one long map. Open on an overview of components, with call counts
    on the arrows, and let the reader zoom into one component. Try it on the largest PR so far
    (hono, the big one).
13. **Watch one reviewer use it.** Someone who reviews PRs and did not build prmap, one real PR,
    15 minutes: where they look first, what they misread, and what they look for and can't find.

## The company side (a session with the company brain)

14. **Who it is for, and where they meet it.** Options: a reviewer opening a link from the PR (a
    GitHub Action that posts the page), the author before asking for review, or a local CLI.
    Choose before building any of them.
15. **Test demand by hand first.** Run prmap yourself on 5–10 open PRs in projects you know,
    send the map to the author or a reviewer, and note whether they use it and what they ask.
    This also covers item 1 on PRs it was not tuned on.
16. **Write down why it would exist next to GitHub.** GitHub, GitLab or an AI review tool could
    add a "who calls the changed methods" view. Name what they are unlikely to do (the break check
    on untouched callers, offline use, five languages in one map) before spending anything on
    hosting, accounts or a server. Build none of those yet.
17. **Before the repo goes public.** Choose a licence, check the dependency licences (the
    tree-sitter grammars are MIT), write the README for strangers, and decide about the author
    email in the commit history.
