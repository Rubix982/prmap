# Review log

Step 1 of the two-week test in `docs/who-is-it-for.md`: one line for each PR I review with a prmap map,
from 2026-12-10 to 2026-12-24.

    python scripts/review_log.py add <PR link> [--helped] [--wrong] [--note "..."]
    python scripts/review_log.py                     # the count so far

Or start the page with `./start.sh --log docs/review-log.md`: each map then has Helped, Wrong and a
note in its bottom corner, and Log adds its line here.

**Helped** means the map showed me something the diff didn't: a caller I would have missed, a break, a
part of the code the change reaches. **Wrong** means it got something wrong: a solid line to the wrong
method, or a break it missed that I found myself. Stop or rethink if it helps on fewer than 4 of 20.

The table stays at the end of the file, because the script adds lines below it.

| Date | PR | Helped | Wrong | Note |
|---|---|---|---|---|
