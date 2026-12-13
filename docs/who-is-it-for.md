# Who prmap is for, and where they meet it

Decided 2026-12-10. The options considered the day before are at the end.

## The decision

For the next two weeks (to 2026-12-24) prmap stays a free tool that runs where the code already is: the
reviewer's machine, later the customer's own CI. No hosting and no self-hosted product until reviewers
are seen using it. The repo stays private, and a public post waits until step 2 below has cleared its bar.

On 2026-12-13 the repo was made public, before steps 1 and 2 had started.

**First users, in order:** me (I review PRs every day); maintainers of busy open-source repos who review PRs
from people they don't know; my team or lab.

**In two sentences:** For maintainers who review PRs from strangers in large, multi-language repos, prmap
shows every changed method with who calls it, and which untouched callers a signature change breaks. Unlike
reading the diff or asking an AI reviewer, it runs where the code is, sends nothing anywhere, and says what
it is sure of.

What people use today instead: reading the diff file by file, with the editor's "find references" or a
text search for a name.

## Trust, data and deployment

The question "why would a company share its code with my tool" belongs to a hosted product, and to AI
features that send code to a model. prmap is neither, and the plan keeps it that way as long as possible:

- The analysis runs where the code already is: a laptop, or the customer's own CI.
- If AI features come later, they are optional and use the customer's own model account.
- `docs/what-prmap-reads-sends-stores.md` says exactly what it touches, in one page.
- The first team that tries it in CI gets asked what their security review requires of such a tool; the
  answers go in that page.
- A hosted, multi-region service starts only when someone asks to pay for one.

## The two-week test, with stop numbers set in advance

1. **Me, on every PR I review (about 20).** One line per PR in `docs/review-log.md`
   (`python scripts/review_log.py`): did the map show me something the diff didn't, and did it get
   anything wrong? **Stop or rethink if it helps on fewer than 4 of 20.**
2. **5–10 maintainers I know, each sent a map of their own open PR** (`docs/demand-test.md`). **Go if at
   least 3 say it showed them something, or 2 ask for it on another PR. Stop if one or fewer engage.**
3. **Five people from my team or lab,** each given a real review with the map while someone else asks the
   questions (`docs/reviewer-session.md`). **A signal is 2 or 3 of 5 reacting the same strong way.**

**If 1 and 2 clear their bars:** build a GitHub Action that runs prmap on each PR and posts a short "what
this breaks" comment with the map attached, and offer it first to the maintainers who asked for more. On
public repos that comment is seen by every contributor, so the output is also how new people find it.
**If they don't:** prmap stays a personal tool or a quiet open-source project, and the company question
closes having cost two weeks.

## Risks, in order, with what would show each one coming

1. **Nobody changes how they review.** Shown by the test above.
2. **A wrong solid line in front of a stranger.** Costs more trust than any missing feature. Shown by any
   "this is wrong" in the log or a reply. Kept down by the regression sets and by dashed lines when unsure.
3. **GitHub or an AI reviewer adds "callers of changed functions".** Shown by their changelogs. Answered by
   keeping the build cost low until demand shows; what they are least likely to copy is the local run, the
   break check and six languages in one picture.
4. **The trust burden of a hosted service.** Avoided by not hosting until someone pays.

## Options considered on 2026-12-09

1. A command a reviewer runs (today's form). Chosen for now.
2. A link on every PR, from CI (a GitHub Action, artifact stays as private as the repo). Next, if the test
   clears its bars.
3. A check the author runs before asking for review. Same command; not tested separately.
4. A hosted service or GitHub App. Only after paying demand.
