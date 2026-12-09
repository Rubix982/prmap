# Later

Parked on 2026-12-09 and worked through the same evening. Thirteen of the seventeen items are done; the
four left need a person (13, 15) or a decision only you can make (14, 16), and everything they need is
prepared in `docs/`.

## Done

1. **Measured on fresh PRs.** Nine merged PRs, picked by a fixed rule before looking at any result (the
   "fresh" set in `scripts/check_links.py`): 29 sampled solid lines, all correct; 25 links added by later
   fixes, all read, all correct.
2. **Counted missed callers against each language's own find-references** (`scripts/find_references.py`):
   Go 6 of 6, Rust 13 of 13, C# 57 of 57, Python 13 of 14, TypeScript 129 of 130, Java 93 of 173, where
   almost all of Java's gap is jdtls counting calls through `Object` and `java.io.Reader` (see the README).
   The comparison found seven real gaps, all fixed.
3. **Regression check over real PRs:** `scripts/check_links.py check --set tuned|fresh` diffs every caller
   link against `tests/links/`.
4. **Independent review of the untrusted-input paths:** an agent that had not seen the code being written
   found nine problems (the worst: a newline in a file name showed one file's code under another's name;
   a 6 KB file stalled the import parser). All fixed, each with a test in `tests/test_hostile_input.py`.
5. **Property tests and fuzzing** (`tests/test_fuzz.py`): found one crash (C# `class P<>`), fixed.
6. **Limits for hostile repos:** a 5 s parse budget per file, `--time-limit` for the whole run, a guard on
   call chains, and unread files reported as such.
7. **Split the big files:** `resolve.py`, `typer.py`, `model.py`, `syntax.py`, `highlight.py`.
8. **Library tables:** decided to stop at the few entries that settle overloads; written in the README.
9. **Go interfaces:** structs implement an interface by their method set.
10. **Lambda typing outside C#:** Java's functional interfaces and void/value lambdas; lambda parameters are
    typed from the parameter they go into in every language. TypeScript overloads needed nothing: prmap
    sees one implementation.
11. **httpx's twins:** `httpx.HTTPParser(...)` follows the package's re-exports to the right class.
12. **Large PRs:** the Components view, which a big PR opens on.
17. **Before going public:** MIT licence, dependency licences checked (all MIT), the README rewritten for
    someone cloning it, new commits as your GitHub noreply address (older ones keep the gmail address, as
    you chose). The repo stays private until you decide otherwise.

## Needs you

13. **Watch one reviewer use it.** Script and note sheet: `docs/reviewer-session.md`.
14. **Who it is for, and where they meet it.** Options with the cheapest test of each: `docs/who-is-it-for.md`.
15. **Test demand by hand.** Plan, a message to adapt, and maps of five open PRs (in `demand/`, not in git):
    `docs/demand-test.md`. Nothing has been sent.
16. **Why it would exist next to GitHub.** Candidates to test: `docs/who-is-it-for.md`.

## Found along the way, not started

- Run the tests on every push (a GitHub Action); today they run only here.
- Python values from `with … as x` and tuple unpacking are untyped.
- Calls through a popular repo interface link to at most eight implementations; a very common one would show
  "and more" only in the side panel's counts.
