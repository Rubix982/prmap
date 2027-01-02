# Can the code a change added be taken out again without a test noticing?

Written on 2 January 2027, before the first removal was run. Results are added below the line at the end.

## The question

Slop is code that can go without losing anything. That can be tried directly: take out one piece of what a change added, run the tests, and see whether anything fails. Is what survives worth telling the author about?

This is mutation testing by deletion, aimed at the lines of one change. It needs no language model. It does run the code, so it can never be part of the GitHub Action.

## What is tried

The code that #12, #15 and #16 added to `prmap/` (with the version change in #18, everything between `e6cef85` and `v0.3.0`). It was written by an AI agent the same day.

`trial.py` takes out, one at a time and the largest first:

- a statement, block, function or import;
- a condition, by making it always true or always false;
- a `try`, keeping its body;
- one part of an `and` or `or`, one side of `a if b else c`, the filter of a comprehension, one named argument of a call.

When a piece can go, the pieces inside it are not tried. When it cannot, they are. Only pieces whose lines were all added by the change are tried.

- **Caught**: a test fails, or the tests take far longer than usual.
- **Flagged**: tests ran every statement in the piece, and all tests pass without it.
- **Unknown**: some statement in the piece is never run by a test. It is listed apart and never called removable.

Each flagged piece is run again with the whole suite.

## How a flagged piece is judged

- **A, can go**: the code is better or the same without it, in every case it could meet.
- **B, missing test**: it matters in a case that can be named, and no test has that case.
- **C, neither**: it only changes speed or wording, or it is so small that nobody would act on it.

Every B must name the input that goes wrong without the piece. Without one it is not a B.

## What counts as working

- **Worth building** if at least half of the flagged pieces are A or B, and there are at least 10 flagged.
- **A finder of slop**, and not only of missing tests, if at least a third are A.
- If fewer than half are A or B, the idea is dropped.

## What I expect

30 to 50 flagged. About a fifth A, half B, the rest C: useful, but a finder of missing tests more than of slop.

## Limits known in advance

- The judge is the same AI agent that wrote the code, which makes it likely to defend it. The author of the repository should check the A, B and C labels.
- One repository, one day of work, and a test suite that is stronger than most.
- Python only. Parts of a regular expression or a string are not tried.

---

## Results

Run on 2 January 2027: 370 added lines, 409 pieces tried in 47 minutes on six workers. `results.jsonl` has every piece, `labels.txt` every label with what its input printed.

| | Pieces |
|---|---|
| Caught | 310 |
| Flagged | 83 |
| Unknown (never run by a test) | 16 |

Removals about the same thing, such as two halves of one condition, were then counted as one spot. That was decided before the results were read. The 83 pieces are 69 spots:

| | Spots | Share |
|---|---|---|
| A, can go | 18 | 26% |
| B, missing test | 40 | 58% |
| C, neither | 11 | 16% |

- **Worth building: passed.** 58 of 69 spots (84%) are A or B, where half was asked. Without grouping it is 69 of 83.
- **A finder of slop: failed.** 26% are A, where a third was asked (25% without grouping).

Every B has an input whose output changes without the piece (`labels.py` runs them all). With the A removals made together the whole suite passes; three of them could not be added to the others, because they are parts of a condition already changed.

### What it found

- **A:** mostly checks that another check already makes. Nearly all are parts of a condition; only about 8 of the 370 lines would go altogether. One makes prmap better when removed: `unused.py:86` skips files with odd names, so a method used only in such a file is wrongly called unused. The option `tests=False` of `unused.mentioned` is used by nothing in prmap, only by `experiments/removable/checks.py`, which now needs v0.3.0.
- **B:** 21 of the 40 are in `lines.py`, which puts comments on lines. Two removed lines in a row, a method that is not in the first file of the PR, and a diff that shows no line of the method had no test. Neither had the rule that `--post` alone leaves no line comments.
- **A test that passed for the wrong reason:** the test for a Rust trait's method uses the name `fmt`, which is also in `std::fmt`, so it passes without the rule it is there for.

### Against what was expected

More was flagged than the 30 to 50 expected. The shares were close: a fifth A and half B were expected.

### After fixing what it found

The A pieces were removed and a test was written for each B. `trial.py --again results.jsonl` then tried the pieces that had been flagged or unknown once more: 14 are still flagged, which are the 14 pieces of the 11 C spots, and 3 are unknown, all about code that cannot be read.

### Limits seen afterwards

- The first labels had mistakes. Of 40 first called B, five had an input that proved nothing and one seemed to differ only because of a commit number; all six held with a better input. One more turned out to be an A: its input showed that the code is better without it. The A and C labels rest on reading the code and on the tests. Two more A labels fell when they had to become edits: one piece matters when GitHub's list of files is cut short (now B), the other saves a call to git (now C). The author of the repository was shown six of the 18 A labels, picked by the agent as the ones most worth doubting, and agreed with them. No person has checked the others.
- Some inputs call one function directly with made-up data. They show that the piece matters there, not how often a real PR meets the case.
- 47 minutes for 370 lines is too long to wait for before every PR.

## Running it

Needs coverage and prmap's test requirements in the Python that runs it. It runs the repository's code, on copies.

```bash
python trial.py ../.. e6cef85 v0.3.0 results.jsonl --paths prmap
python labels.py ../.. v0.3.0 results.jsonl > labels.txt
python trial.py ../.. e6cef85 HEAD again.jsonl --paths prmap --again results.jsonl
```
