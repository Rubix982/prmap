"""Map the experiment's five PRs with this checkout of prmap: the text each agent in arm B was given goes to
maps/<pr>.txt; the full analysis goes to the scratch folder given (it carries whole files, so it stays out of git).

    python experiments/agent-tokens/make_maps.py SCRATCH_DIR [MAPS_DIR [PR ...]]   # MAPS_DIR: maps, maps-2, ... maps-8
"""
import contextlib, io, json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
from check_links import refs  # noqa: E402
from prmap.analyze import analyze  # noqa: E402
from prmap.text import as_text  # noqa: E402

SLUG = "apache/dolphinscheduler"
# Picked on 2026-12-10 by a rule fixed before looking at any map: the newest merged PRs changing 2-15 files and
# 40-800 lines, with at least one changed Java file under dolphinscheduler-api/src/main/java/**/service/.
PRS = [18845, 18797, 18824, 18799, 18734]
# The third run's fresh PRs, picked on 2026-12-12 by the same rule with the five above left out.
FRESH = [18729, 18676, 18658, 18664, 18653]
# The fourth run's: the next five by the same rule, all ten above left out (2026-12-12).
FRESH_4 = [18602, 18597, 18584, 18590, 18569]
# The fifth run's, for the arm that gets prmap as MCP tools instead of text: the next five by the rule (2026-12-13).
FRESH_5 = [18566, 18564, 18561, 18560, 18557]
# The seventh run's, after the text was shortened again (commit d879412): the next five by the rule (2026-12-13).
# The sixth run maps FRESH_5 again with that text.
# The eighth maps 18284 and 18566 again after the branch check (commit fffbce7): of the fifth and seventh runs'
# PRs, the only two where it marks a step.
FRESH_7 = [18368, 18316, 18300, 18284, 18279]

if __name__ == "__main__":
    scratch = Path(sys.argv[1])
    scratch.mkdir(parents=True, exist_ok=True)
    maps = HERE / (sys.argv[2] if len(sys.argv) > 2 else "maps")
    maps.mkdir(exist_ok=True)
    for n in [int(x) for x in sys.argv[3:]] or PRS:
        repo, base, head = refs(SLUG, n)
        title = json.loads(subprocess.run(["gh", "pr", "view", str(n), "-R", SLUG, "--json", "title"],
                                          capture_output=True, text=True, check=True).stdout)["title"]
        t = time.time()
        with contextlib.redirect_stderr(io.StringIO()):
            m = analyze(repo, base, head, {"title": title, "pr": n, "slug": SLUG, "repo_name": SLUG})
        (scratch / f"{n}.json").write_text(json.dumps(m))
        text = as_text(m)
        (maps / f"{n}.txt").write_text(text)
        print(f"#{n}: {time.time() - t:.0f}s, text {len(text):,} B", file=sys.stderr)
