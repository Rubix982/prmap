# How much of what AI reviewers find could a fixed rule find?

Written on 2 January 2027, before any comment was collected. Results are added below the line at the end.

## The question

AI reviewers leave comments that maintainers act on. prmap uses no language model. Which of those comments could a fixed rule have made, and which kinds are common enough to be worth a rule?

## The comments

Public pull requests merged from 1 to 20 December 2026 and reviewed by one of eight AI reviewers: CodeRabbit, Sourcery, Copilot, Codex, Greptile, Cursor, Claude, Gemini Code Assist. Only repositories with at least 50 stars that are not forks.

A comment counts as **acted on** when its thread was resolved and the line it points at changed afterwards, or when the reviewer itself marked it as addressed. Up to 30 such comments are drawn at random for each reviewer, with at most 2 from one repository.

## The labels

Each comment is read with the code it points at, and given:

- **kind**: what is wrong, in a few words, from one list shared by all comments;
- **needs**: the least a program must know to make the same comment: `file` (the changed file alone), `repo` (other files of the repository, such as callers, configuration or docs), or `intent` (what the code is meant to do, how an outside system behaves, or what happens at run time in a way no fixed rule states);
- **existing**: whether a common linter or scanner already has the rule.

`file` and `repo` are only given when the rule can be written down in one sentence that names no detail of this one project, and would not fire on most ordinary code.

The labels are made twice, separately, by two readings that do not see each other. Both readers are language models, which is fine for research and would not be for prmap itself. Agreement is reported.

The kinds were fixed after skimming the first lines of all comments and before any label: `codebook.md` has them, with the instructions both readings were given.

The sample came out smaller than planned: 171 comments. Copilot had none that count as acted on (of 20), Codex 5 and Claude 16. This was known before labelling, and the sample was not topped up.

## What counts as worth building

A kind is worth a rule if both readings say a rule could find it, it makes up at least 5% of the comments, it comes from at least 3 reviewers, and no common linter already does it.

- **If some kinds pass**, the commonest is built first and then measured on pull requests not used here.
- **If none passes**, prmap does not try to match AI reviewers and keeps to what the call graph proves.

## What I expect

About a quarter of the comments could be found by a rule, and linters already have half of those. The likeliest to pass are documentation or configuration that no longer matches the code, and workflow files. Most comments about logic will need intent.

## Limits known in advance

- "Acted on" is a guess: a line can change for another reason, and a wrong comment can be resolved after an unrelated edit.
- Repositories that use these reviewers are not all repositories.
- A label says a rule could be written, not that it would be right often enough to show.

## Running it

`python collect.py comments.json` draws the comments and `python reading.py comments.json reading.txt` prints them for a reader. `python tally.py labels.jsonl --list` gives the numbers below and every rule written down. `labels.jsonl` links to each comment and does not repeat its text, which belongs to its author. Comments can be edited or resolved later, so a new draw may differ.

---

## Results, 2 January 2027

**No kind of comment passes, so prmap does not try to match AI reviewers.** Of 171 comments from 122 repositories, both readings say a fixed rule could have made 24 (14%). At least one reading says so for 39 (23%). For 13 (8%) both say so and neither knows a tool that already does it, and no kind has more than 2 of those. The bar was 9 from at least 3 reviewers.

| Kind | Comments, both readings | A rule could find it | And no known tool does |
|---|---|---|---|
| Wrong result for some input or state | 51 | 2 | 2 |
| Breaks the repository's own written rule | 21 | 5 | 0 |
| Documentation or message does not match | 19 | 0 | 0 |
| Failure nothing handles | 14 | 3 | 2 |
| Two things at once, or the wrong order | 14 | 1 | 1 |
| Library or platform used wrongly | 8 | 6 | 2 |
| Unnecessary work | 8 | 1 | 1 |
| All other kinds | 29 | 4 | 3 |

Only comments that both readings gave the same kind are in the table: 164 of the 171, and 22 of the 24.

**What I expected, and what came out.** I expected about a quarter to be within reach of a rule; it is 14%, or 23% counting either reading. I expected linters to have half of those already; they have 11 of 24. I expected documentation mismatches to be the likeliest to pass, and that was wrong: none of the 19 could be found by a rule, because a program would have to know what a sentence means.

**The rules that could be written are all different.** The 13 include JSON inside YAML that no longer parses, a retry loop with no timeout, a workflow using a branch it never checked out, and a comment saying "remove before merge". Each was seen once.

### Limits found while doing it

- The two readings are by the same language model, so their agreement (kappa 0.95 on the kind, 0.71 on whether a rule could find it) says the instructions are clear, not that the labels are right. No person has checked them.
- Both readers doubted that two of the comments (41 and 86) are true at all. "Acted on" does not mean correct.
- The draw is random over hours, not over comments. It reads at most 60 PRs of an hour and stops once a reviewer has enough, so busy hours and large PRs count for less. Only comments that open a thread are read, from the first 60 threads of a PR.
- 46 of the 171 count because the reviewer itself marked them as addressed. For those, nobody checked that the code changed.
- The readers saw the comment, without its folded sections, and up to 16 lines of the diff. They judged what a rule would need without seeing the rest of the file.
- The draw was made before `collect.py` stopped on a failed request. A failure then would have passed for an hour without PRs; it would make the sample smaller, not pick comments by kind.
- Whether a rule would be right often enough was not tested for any of the 24.
