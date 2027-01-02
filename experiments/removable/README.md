# Can the call graph point at code a pull request did not need?

A test of four checks before any of them is shown to a user. Written on 2 January 2027, before any result was seen; the results are added below the line at the end.

## The question

A pull request written by an agent often carries code that could go without losing anything. prmap knows who calls what, so it can point at some of it without a language model. Do the methods it points at get deleted in review more often than the methods it leaves alone?

## The data

Labels come from "What to Cut?" (arXiv 2602.17091): methods added by agents in pull requests to Python repositories, and whether each was still there when the PR was merged. This test uses the 52 PRs in which at least one method was deleted: 648 methods, 196 deleted. Methods in test code are left out, which leaves 373, of them 127 deleted.

Each PR is read as it was when it was opened: the last commit dated before the PR's creation, or the first commit if all were rewritten later. Only Python and configuration files (`.toml`, `.cfg`, `.ini`) are read, decided before any result because downloading the rest was too slow: a name mentioned only in another kind of file, such as YAML, is not seen. A PR is kept only if at least 80% of its labelled methods are found at that commit.

## The checks

1. **Unused.** Nothing in the repository calls it, by the rule in `prmap/unused.py`.
2. **Only tests.** It has callers, every one of them is in test code, and its name appears nowhere else outside tests (documentation, imports and re-exports do not count, as in check 1).
3. **Passes along.** Its body is one call, given only its own parameters, attributes of `self` or constants, and it has no decorator.
4. **Unused option.** It has a parameter with a default that no caller passes. Only counted when it has a caller outside tests and no caller passes `*args` or `**kwargs`.

## What counts as working

Methods in one PR stand or fall together, and five PRs hold 86 of the 196 deletions. So a check is compared only inside PRs that have both deleted and kept methods, by shuffling the labels within each PR 20,000 times.

A check works if all of these hold:

- deleted methods are flagged more often than the shuffles give, with p < 0.05 after Holm's correction for four checks;
- the flagged methods come from at least 5 PRs;
- it still points the same way without the PR that contributes most.

A check that flags fewer than 10 methods in those PRs cannot be judged here either way, and is reported as such.

- **If a check works**, it goes into prmap's comment.
- **If it does not**, it stays out, however sensible it sounds.

## What I expect

Unused works, weakly: perhaps twice as many deleted methods as kept ones. Passes along shows nothing, because short wrappers are often wanted. Only tests and unused option flag too few to judge.

## Limits known in advance

- A kept method is not proof of needed code: reviewers miss things, which makes every check look worse than it is.
- A deleted method may have been renamed, moved or rewritten, not found unnecessary.
- All the repositories are Python and 52 PRs is few. A check that fails here may have failed for lack of data.
- The study's own labels are used as they are.

## Running it

The study's data is not copied here, because its repository has no licence. Clone it, then from this folder, with prmap installed and `gh` logged in:

```bash
git clone https://github.com/kan0803/predict-deletion-method /tmp/study
# With prmap v0.3.0: later versions of unused.mentioned have no `tests=False`.
python prepare.py /tmp/study/pre_features.csv /tmp/commits.json
python fetch.py /tmp/commits.json /tmp/repos                                # slow; run again to resume
python checks.py /tmp/study/pre_features.csv /tmp/repos /tmp/checked.csv
python compare.py /tmp/checked.csv
```

---

## Results, 2 January 2027

**None of the four checks can be judged, and none shows a sign of working. They stay out of prmap's comment.**

All 52 PRs were read. In 36 of them at least 80% of the labelled methods were found, and 14 of those have both deleted and kept methods outside tests: 253 methods, 62 deleted.

| Check | Flagged in those 14 PRs | Deleted among them | Expected by chance | p |
|---|---|---|---|---|
| Unused | 6 | 1 | 1.5 | 0.90 |
| Only tests | 1 | 0 | 0.3 | 1.00 |
| Passes along | 4 | 0 | 0.4 | 1.00 |
| Unused option | 0 | 0 | 0 | 1.00 |

Each flagged fewer than 10, the number set above for judging a check at all. The p values are before correction.

**Unused rarely fires.** Across all 36 PRs it flags 4 of 85 deleted methods and 5 of 196 kept ones. Three of the four deleted ones come from one PR where every labelled method was deleted. Even if its claims are right, it finds about 5% of what reviewers removed.

**I expected unused to work weakly, and it did not.** The other expectations held: passes along showed nothing, and the last two flagged too few.

### Looked at afterwards, not part of the test

- **No caller found**, the plain signal behind unused, flags 48 methods in 9 PRs. 10 were deleted, against 12.5 expected by chance (p 0.96). This one had enough flagged methods to show a large effect, and there is none.
- **Every PR counted**, whatever share of its methods was found (`--every`): the same picture, with unused at 1 deleted against 1.5 expected.
- **Why 110 methods were not found.** 101 are functions written inside other functions, which prmap reads as part of the outer one. 5 were already in the base branch under the same name, and prmap sees no change to them. 4 are test methods whose class prmap names differently from the study.
