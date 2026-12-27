# Working on prmap

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests cover what prmap reports for the demo PR, one test for each bug found on real PRs, each language's
extractor, hostile input (file names, sizes, crafted files that used to stall it), properties of the type
helpers and fuzzing of every grammar on garbled files, the per-method diff on many generated inputs, and the
page in headless Chromium: it draws, responds to clicks, and shows hostile PR text without running it. The
browser tests skip if no Chromium is found; point `PRMAP_CHROME` at one to run them.

GitHub runs them all on every pull request, on the oldest Python prmap supports and a current one.

These scripts check prmap against real PRs (they need network access the first time, and a few minutes):

- `python scripts/check_links.py check --set tuned` (or `--set fresh`) reruns prmap on a fixed set of PRs and
  diffs every caller link against the saved lists in `tests/links/`; `save` writes a new baseline after a
  reviewed change.
- `python scripts/measure_refs.py --set last` checks every link in whole Go and Python repositories against the
  Go type checker and Pyright (`--set dev` for the ones the rules were written on; add `--show missed` or
  `--show wrong` to read samples).
- `python scripts/rough_test.py --repos pallets/flask,go-chi/chi --per-repo 4` maps recently merged PRs and lists
  what looks wrong, for you to read (`--skip N` for older ones).
- `python scripts/find_references.py --set tuned --lang go,python` compares prmap's callers with each
  language's own find-references (gopls, rust-analyzer, jdtls, csharp-ls, jedi, the TypeScript compiler),
  which must be installed.

To make the demo PR and map it yourself:

```bash
python examples/make_demo.py /tmp/demo-shop
cd /tmp/demo-shop && prmap --base main --head rate-limit-checkout
```

Or open `examples/demo.html` directly.

The live maps at https://rubix982.github.io/prmap/ are the [`gh-pages`](https://github.com/Rubix982/prmap/tree/gh-pages)
branch: each page is a map file `prmap` wrote, plus an index.

## The video

The README's video films the demo page itself. [docs/video/index.html](video/index.html) holds the captions, the
pointer and the camera, and [docs/video/make.sh](video/make.sh) films it.
