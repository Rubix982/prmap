"""Does prmap's text save an agent tokens? The same review question to a headless Claude Code session, without
(arm A) and with (arm B) the map's text in the prompt.

Fixed before any run (2026-12-10): the five PRs in make_maps.py; Sonnet 5.5; Claude Code in bare mode (no
CLAUDE.md, memory, plugins or MCP servers); read-only tools; the same prompt in both arms, arm B adding the
text after it; three runs per PR and arm. Measured from Claude Code's own JSON result: tokens, cost, turns
and time. Graded afterwards, by reading the code: the endpoints each answer names.

    python experiments/agent-tokens/run.py CHECKOUTS_DIR 18797:A:2 18797:B:2 ...
    PRMAP_RUN=2 python experiments/agent-tokens/run.py ...   # second run: text from maps-2, answers to results-2
    PRMAP_RUN=3 python experiments/agent-tokens/run.py ...   # third run: fresh PRs, every tool call logged
    PRMAP_RUN=5 python experiments/agent-tokens/run.py ... 18566:C:1   # fifth run: arm C, prmap as MCP tools
    PRMAP_RUN=6 ... 18566:B:1 18566:C:1   # sixth: the fifth run's PRs with the shortened map (B and C only)
    PRMAP_RUN=7 ... 18368:A:1 ...         # seventh: five fresh PRs, all three arms
    PRMAP_RUN=8 ... 18284:B:1 18284:C:1 ...  # eighth: two PRs again, after the branch check (B and C only)

Arm C (added 2026-12-13): the question with prmap's MCP server available (`prmap mcp`) instead of its text, and
an introduction like arm B's that names the tools and the target to load. Its read-only tools are allowed; the
server builds the map when the agent asks for it, which costs time but no tokens.

CHECKOUTS_DIR holds ds-<pr>, a checkout of each PR's head (refs/prmap/pr-<pr>/head) sharing the objects of
prmap's cached clone, so the PR's base commit is there too.
"""
import json, os, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUFFIX = "" if os.environ.get("PRMAP_RUN", "1") == "1" else "-" + os.environ["PRMAP_RUN"]
MAPS, RESULTS = HERE / f"maps{SUFFIX}", HERE / f"results{SUFFIX}"

QUESTION = """You are reviewing pull request apache/dolphinscheduler#{n}: "{title}".
The repository is checked out at the PR's head in the current directory. The PR's changes are `git diff {base} HEAD`.

Answer two questions for the reviewer:
1. Which HTTP endpoints (METHOD /path, as the Spring controllers define them) reach code that this PR changes, directly or through other methods?
2. Which calls outside the PR's changed code might break or behave differently because of this change? Give file:line for each.

Be complete and precise: a wrong item costs as much as a missing one. End your answer with two lists under the headings ENDPOINTS and AT RISK, one item per line."""

WITH_MAP = """

prmap, a static analysis tool, produced this map of the PR: the callers of each changed method and the chains of calls back to entry points such as routes. Links marked (probably) are guesses. Use it as a starting point and check what you need to.

<prmap>
{text}</prmap>"""

WITH_TOOLS = """

prmap, a static analysis tool, is available as tools: pr_map loads the PR (use target "{base}..HEAD") and returns its
map; callers, callees, reach, behaviour and entry_points answer about any method. The map gives the callers of each
changed method and the chains of calls back to entry points such as routes. Links marked inferred are guesses. Use
it as a starting point and check what you need to."""
MCP_TOOLS = [f"mcp__prmap__{t}" for t in ("pr_map", "callers", "callees", "reach", "behaviour", "entry_points")]
PRMAP_BIN = HERE.parents[1] / ".venv" / "bin" / "prmap"

TOOLS = ["Read", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(git grep:*)", "Bash(git ls-files:*)",
         "Bash(grep:*)", "Bash(rg:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)",
         "Bash(sed -n:*)", "Bash(sort:*)", "Bash(uniq:*)", "Bash(cut:*)"]


def prompt_for(n: str, arm: str, checkout: Path) -> str:
    text = (MAPS / f"{n}.txt").read_text()
    title = text.split("\n", 1)[0].split(": ", 1)[1]
    base = subprocess.run(["git", "merge-base", f"refs/prmap/pr-{n}/base", "HEAD"], cwd=checkout,
                          capture_output=True, text=True, check=True).stdout.strip()
    prompt = QUESTION.format(n=n, title=title, base=base)
    if arm == "B":
        return prompt + WITH_MAP.format(text=text)
    return prompt + WITH_TOOLS.format(base=base) if arm == "C" else prompt


def run(checkouts: Path, n: str, arm: str, rep: str) -> dict:
    checkout = checkouts / f"ds-{n}"
    prompt = prompt_for(n, arm, checkout)
    # Runs 1 and 2 kept only Claude Code's final JSON. From run 3 every message is streamed, so each tool call
    # the agent makes is kept, with the size of what it got back: what it still looked up is what the text lacks.
    fmt = ["--output-format", "json"] if SUFFIX in ("", "-2") else ["--output-format", "stream-json", "--verbose"]
    mcp, env = [], None
    if arm == "C":
        cfg = RESULTS / ".mcp" / f"{n}-{rep}.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({"mcpServers": {"prmap": {"type": "stdio", "command": str(PRMAP_BIN), "args": ["mcp"]}}}))
        mcp = ["--mcp-config", str(cfg)]
        env = {**os.environ, "MCP_TOOL_TIMEOUT": "900000", "PRMAP_REVIEWS": str(RESULTS / ".reviews")}
    cmd = ["claude", "-p", "--bare", "--strict-mcp-config", *mcp, "--no-session-persistence", "--model", "sonnet",
           "--max-budget-usd", "3", *fmt, "--disallowedTools", "Edit", "Write", "NotebookEdit",
           "--allowedTools", *TOOLS, *(MCP_TOOLS if arm == "C" else []), "--", prompt]
    t = time.time()
    proc = subprocess.run(cmd, cwd=checkout, capture_output=True, text=True, timeout=1800, env=env)
    tools = []
    if fmt[1] == "json":
        d = json.loads(proc.stdout)
    else:
        d, sizes = {}, {}
        for line in proc.stdout.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            body = msg.get("message")
            content = body.get("content") if isinstance(body, dict) else None  # some messages carry a plain string
            if msg.get("type") == "assistant" and isinstance(content, list):
                tools += [{"id": c.get("id"), "name": c.get("name"), "input": c.get("input")}
                          for c in content if c.get("type") == "tool_use"]
            elif msg.get("type") == "user" and isinstance(content, list):
                for c in content:
                    if c.get("type") == "tool_result":
                        body = c.get("content")
                        text = body if isinstance(body, str) else "".join(
                            x.get("text", "") for x in (body or []) if isinstance(x, dict))
                        sizes[c.get("tool_use_id")] = (len(text), bool(c.get("is_error")))
            elif msg.get("type") == "result":
                d = msg
        for tc in tools:
            tc["result_chars"], tc["error"] = sizes.get(tc.pop("id"), (None, None))
    u = d.get("usage", {})
    row = {"pr": n, "arm": arm, "rep": rep, "turns": d.get("num_turns"), "cost": d.get("total_cost_usd"),
           "wall_s": round(time.time() - t), "input": u.get("input_tokens", 0),
           "cache_write": u.get("cache_creation_input_tokens", 0), "cache_read": u.get("cache_read_input_tokens", 0),
           "output": u.get("output_tokens", 0), "prompt_chars": len(prompt), "is_error": d.get("is_error"),
           "subtype": d.get("subtype"), "model": list((d.get("modelUsage") or {}).keys())}
    row["total_tokens"] = row["input"] + row["cache_write"] + row["cache_read"] + row["output"]
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{n}-{arm}-{rep}.json").write_text(json.dumps({**row, "answer": d.get("result") or "",
                                                               "tools": tools, "stderr": proc.stderr.strip()[:2000]},
                                                              indent=1))
    return row


if __name__ == "__main__":
    checkouts = Path(sys.argv[1])
    for job in sys.argv[2:]:
        n, arm, rep = job.split(":")
        print(json.dumps(run(checkouts, n, arm, rep)), flush=True)
