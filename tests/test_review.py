"""Review workflows on top of the map: the call graph asked about any method (graph.py), prmap as an MCP server
(mcp.py), one question per caller (checks.py), review comments' claims checked against the graph (referee.py),
and what a review session looked at (coverage.py)."""

import contextlib
import io
import json
import subprocess
import sys

import pytest
from conftest import make_repo, run

from prmap import checks, coverage, mcp, referee, review
from prmap.graph import Graph, callers_text, callees_text, norm, reach_text
from prmap.render import render
from prmap.text import as_text

BASE = {
    "app/users.py": """
        class UserMissing(Exception):
            pass


        def load_user(db, uid):
            row = db.get(uid)
            return row


        def touch(db, uid):
            db.touch(uid)
    """,
    "app/views.py": """
        from flask import Flask
        from app.users import load_user, UserMissing

        app = Flask(__name__)
        DB = {}


        @app.get("/users/<uid>")
        def show(uid):
            user = load_user(DB, uid)
            return str(user)


        def safe_show(uid):
            try:
                return load_user(DB, uid)
            except UserMissing:
                return None
    """,
    "app/jobs.py": """
        from app.users import load_user, touch

        DB = {}


        def nightly(ids):
            for i in ids:
                u = load_user(DB, i)
                touch(DB, i)
                print(u)


        def unused_helper():
            return 1
    """,
}
HEAD = {**BASE, "app/users.py": """
    class UserMissing(Exception):
        pass


    def load_user(db, uid):
        row = db.get(uid)
        if row is None:
            raise UserMissing(uid)
        return row


    def touch(db, uid):
        db.touch(uid)
"""}


@pytest.fixture(scope="module")
def users(tmp_path_factory):
    root = make_repo(tmp_path_factory.mktemp("users") / "repo", BASE, HEAD)
    raw = {}
    with contextlib.redirect_stderr(io.StringIO()):
        model = run(root, graph=raw)
    return root, model, Graph(model, raw)


@pytest.fixture
def reviews(tmp_path, monkeypatch):
    monkeypatch.setenv("PRMAP_REVIEWS", str(tmp_path / "reviews"))
    return tmp_path / "reviews"


# ---- the graph, asked about any method

def test_names_are_read_the_way_people_write_them():
    assert norm("self.repo.save(x, y)") == "repo.save"
    assert norm("`Foo::bar`") == "Foo.bar"
    assert norm("Foo#bar") == "Foo.bar"
    assert norm("List<String>.get()") == "List.get"


def test_any_method_can_be_asked_about_not_only_the_changed_ones(users):
    _, model, g = users
    [h] = g.find("nightly")
    assert h.status == "context" and h.path == "app/jobs.py"  # on the map as an outside caller, not changed
    assert "-> load_user app/users.py:5, called on line 8  [changed]" in callees_text(g, h)
    [lu] = g.find("load_user")
    text = callers_text(g, lu)
    assert "<- nightly app/jobs.py:8" in text and "<- safe_show app/views.py:16" in text
    assert "GET /users/<uid>: show app/views.py:8" in reach_text(g, lu)
    # A file and line names the method there; a variable before the name is not a class.
    assert [x.qual for x in g.find("app/jobs.py:10")] == ["nightly"]
    assert [x.qual for x in g.find("jobs.py:10")] == ["nightly"]
    assert [x.qual for x in g.find("self.users.load_user(db, 1)")] == ["load_user"]
    assert g.find("self.repo.load_user", strict=True) == []  # repo is a variable here
    assert [x.qual for x in g.find("users.load_user", strict=True)] == ["load_user"]  # users is its module
    assert g.find("no_such_method") == []


def test_a_map_read_from_a_file_says_what_it_cannot_answer(users):
    _, model, _ = users
    g = Graph(model)  # no repo-wide graph: only the changed methods and their callers
    assert g.find("nightly") and g.find("nightly")[0].status == "context"
    assert "only for the methods the PR changed" in callers_text(g, g.find("nightly")[0])
    assert "3 callers" in callers_text(g, g.find("load_user")[0])


# ---- MCP

def call(server, name, **args):
    reply = mcp.handle(server, {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                "params": {"name": name, "arguments": args}})
    res = reply["result"]
    return res["content"][0]["text"], res["isError"]


def test_the_mcp_server_speaks_the_protocol(users, reviews):
    root, model, g = users
    s = mcp.Server(cwd=root, builder=lambda target=None, repo=None: (model, {"defs": g.defs, "deleted": g.deleted,
                                                                              "up": g.up, "paths": g.paths}))
    init = mcp.handle(s, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert mcp.handle(s, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    later = mcp.handle(s, {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert later["result"]["protocolVersion"] == mcp.PROTOCOLS[0]
    tools = mcp.handle(s, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == ["pr_map", "callers", "callees", "reach", "behaviour", "entry_points", "caller_checks",
                     "record_check", "check_claim", "self_check", "split_plan", "write_map"]
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools)
    assert {t["name"] for t in tools if t["annotations"]["readOnlyHint"]} == set(names) - {"record_check", "check_claim",
                                                                                         "write_map"}
    assert mcp.handle(s, {"jsonrpc": "2.0", "id": 4, "method": "nope"})["error"]["code"] == -32601

    text, err = call(s, "callers", method="load_user")
    assert not err and text.startswith("(No PR was loaded") and "<- show app/views.py:10" in text
    text, err = call(s, "pr_map")
    assert not err and "CHANGED load_user" in text
    text, err = call(s, "callers", method="missing_one")
    assert err and "No method called 'missing_one'" in text
    text, err = call(s, "behaviour", method="load_user")
    assert "now raises or throws" not in text and "now raises: raise UserMissing(uid) when row is None" in text
    text, err = call(s, "entry_points")
    assert "GET /users/<uid>: show app/views.py:8" in text


def test_caller_checks_go_out_as_packets_and_come_back_as_answers_on_the_map(users, reviews, tmp_path):
    root, model, g = users
    s = mcp.Server(cwd=root, builder=lambda target=None, repo=None: (model, {"defs": g.defs, "deleted": g.deleted,
                                                                              "up": g.up, "paths": g.paths}))
    call(s, "pr_map")
    text, _ = call(s, "caller_checks")
    assert text.startswith("3 caller checks.")
    assert "=== C1: nightly (app/jobs.py:8) calling load_user" in text
    assert "=== C2: show (app/views.py:10) calling load_user" in text
    assert "show is itself an entry point: GET /users/<uid>." in text
    assert ">>    10      user = load_user(DB, uid)" in text
    assert "Does show cope when load_user raises UserMissing?" in text
    assert 'The pull request is titled "t".\nIt changed load_user (app/users.py:5).' in text
    text, err = call(s, "record_check", id="C3", verdict="ok", reason="line 17 catches UserMissing")
    assert not err and text == "Recorded C3: ok. 2 questions left unanswered."
    text, err = call(s, "record_check", id="C1", verdict="maybe", reason="x")
    assert err and "verdict must be one of" in text
    call(s, "record_check", id="c2", verdict="problem", reason="line 10 lets UserMissing reach the route")
    # Kept for the commit: a fresh server, or the CLI, sees them; the asked ones are left out of a new list.
    s2 = mcp.Server(cwd=root, builder=s.builder)
    call(s2, "pr_map")
    text, _ = call(s2, "caller_checks")
    assert text.startswith("(2 of 3 were answered earlier") and "nightly" in text and "safe_show" not in text
    out = tmp_path / "map.html"
    text, _ = call(s2, "write_map", path=str(out))
    assert text == f"Wrote {out}"
    page = out.read_text()
    assert '"verdict":"problem"' in page and '"reason":"line 10 lets UserMissing reach the route"' in page
    t = as_text(review.attach(model))
    assert "CALLER CHECKS" in t and "  problem: show app/views.py:10 -> load_user: line 10 lets UserMissing" in t


def test_answers_are_read_from_any_command_that_replies_with_a_verdict(users, tmp_path):
    _, _, g = users
    packs = checks.packets(g)
    assert [p["caller"] for p in packs] == ["nightly", "show", "safe_show"]
    fake = tmp_path / "fake.py"
    fake.write_text("import sys\nq = sys.stdin.read()\n"
                    "print('VERDICT: ok\\nREASON: it catches it' if 'except UserMissing' in q else "
                    "'VERDICT: **problem**\\nREASON: nothing catches it' if 'nightly' in q else 'no idea')\n")
    got = {p["caller"]: (v, r) for p, v, r in checks.ask_all(packs, f"{sys.executable} {fake}", jobs=2)}
    assert got["safe_show"] == ("ok", "it catches it")
    assert got["nightly"] == ("problem", "nothing catches it")
    assert got["show"][0] == "unclear" and got["show"][1].startswith("no readable answer (no idea")
    assert checks.parse_answer("VERDICT: Unclear\nREASON: x") == ("unclear", "x")
    assert checks.parse_answer("I think it is fine") is None


def test_the_checks_command_asks_before_it_spends_anything(users, reviews, monkeypatch, capsys, tmp_path):
    root, model, g = users
    from prmap import cli, reviewcli
    monkeypatch.setattr(cli, "build", lambda *a, **k: (model, {"defs": g.defs, "deleted": g.deleted, "up": g.up,
                                                                "paths": g.paths}))
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert reviewcli.main("checks", ["--ask", "echo"]) == 2
    assert "costs money. Pass --yes" in capsys.readouterr().err
    assert reviewcli.main("checks", []) == 0
    assert "or run prmap checks --ask to put each to a model" in capsys.readouterr().out
    fake = tmp_path / "fake.py"
    fake.write_text("print('VERDICT: unclear\\nREASON: cannot tell')\n")
    assert reviewcli.main("checks", ["--ask", f"{sys.executable} {fake}", "--yes", "-o", str(tmp_path / "m.html")]) == 0
    out = capsys.readouterr().out
    assert out.count("unclear  ") == 3
    assert (tmp_path / "m.html").exists()


# ---- the referee

def test_claims_are_checked_against_the_graph(users):
    _, _, g = users
    v = lambda *a: referee.check(g, *a)["verdict"]
    assert v("calls", "nightly", "load_user") == "supported"
    assert v("calls", "safe_show", "touch") == "not_found"
    assert v("called", "load_user") == "supported"
    assert v("never_called", "unused_helper") == "supported"
    assert v("never_called", "nightly") == "supported"  # public, so outside code may call it: the evidence says so
    assert "may call it" in referee.check(g, "never_called", "nightly")["evidence"]
    assert v("never_called", "load_user") == "contradicted"
    assert v("never_called", "show") == "contradicted"  # nothing calls it, but it is a route
    assert v("raises", "load_user", "UserMissing") == "supported"
    assert v("raises", "nightly", "UserMissing") == "not_checkable"  # it may come from what nightly calls
    assert v("calls", "nightly", "print") == "not_checkable"  # Python's own print, not the repo's
    assert v("raises", "load_user", "uid") == "supported"  # a word in the raise: raise UserMissing(uid)
    assert v("reaches", "show", "load_user") == "supported"
    assert v("exists", "made_up_method") == "not_found"
    assert v("breaks", "show", "load_user") == "contradicted"  # its signature did not change
    assert v("calls", "nightly") == "not_checkable"
    got = referee.check(g, "calls", "nightly", "load_user")
    assert got["evidence"] == "nightly calls load_user at app/jobs.py:8" and got["at"] == {"path": "app/users.py",
                                                                                            "line": 5}


def test_a_claimed_call_is_looked_for_among_what_the_method_calls(tmp_path):
    # agent-teams-ai #1110: two Codex comments and one CodeRabbit comment said catalog() calls close(), and it does
    # (`await this.close()`); a top-level function named close elsewhere had hidden the method from the lookup.
    files = {"util.py": "def close():\n    pass\n",
             "host.py": "class Host:\n    def catalog(self):\n        self.close()\n\n    def close(self):\n        return 1\n"}
    root = make_repo(tmp_path / "r", files, {**files, "host.py": files["host.py"].replace("return 1", "return 2")})
    raw = {}
    with contextlib.redirect_stderr(io.StringIO()):
        model = run(root, graph=raw)
    g = Graph(model, raw)
    assert referee.check(g, "calls", "Host.catalog", "close")["verdict"] == "supported"
    assert sorted(h.qual for h in g.find("close")) == ["Host.close", "close"]  # a bare name means either


def test_claims_are_read_out_of_comments_only_where_they_name_code(users):
    _, _, g = users
    say = lambda body, anchor=None: [c[:3] for c in referee.claims_in(g, body, anchor)]
    assert say("`nightly` calls `load_user` for every id, so one missing user stops the job.") == [
        ("calls", "nightly", "load_user")]
    assert say("`load_user` is called from `safe_show`.") == [("calls", "safe_show", "load_user")]
    assert say("`unused_helper` is never called anywhere.") == [("never_called", "unused_helper", None)]
    assert say("`load_user()` can raise `UserMissing` now.") == [("raises", "load_user", "UserMissing")]
    assert say("It then calls `load_user` again.") == []  # "then" is a word, not a method
    assert say("`touch` has no callers left.") == [("never_called", "touch", None)]
    assert say("Nothing else calls `unused_helper`.") == [("never_called", "unused_helper", None)]
    assert say("The only caller of `load_user` is `nightly`.") == [("calls", "nightly", "load_user")]
    nightly = g.find("nightly")[0]
    assert say("This method calls `touch` for every id.", nightly) == [("calls", "app/jobs.py:6", "touch")]
    assert referee.check(g, "calls", "app/jobs.py:6", "touch")["verdict"] == "supported"
    assert say("calling part.get('type') will raise an AttributeError") == []  # a dict's get, not the repo's
    judged = referee.referee(g, [{"author": "claude[bot]", "path": "app/jobs.py", "line": 9, "outdated": False,
                                  "url": "u", "body": "`nightly` calls `load_user`; `Graph.made_up()` would help"}])
    assert judged[0]["anchor"] == "nightly" and judged[0]["claims"][0]["verdict"] == "supported"
    old = referee.referee(g, [{"author": "codex", "path": "app/jobs.py", "line": 30, "outdated": True, "url": "u",
                               "body": "`safe_show` calls `touch` first."}])
    assert old[0]["claims"][0]["verdict"] == "not_checkable"  # about an earlier commit, not the head
    assert old[0]["claims"][0]["evidence"].endswith("(at the head commit; the comment is on an earlier one)")
    assert referee.unknown_methods(g, "try `UserMissing.retry()` or `dict.get()`") == []  # no such class in the repo
    assert referee._pages('[{"a":1}]\n[{"a":2}]') == [{"a": 1}, {"a": 2}]


# ---- coverage

def test_session_logs_of_each_kind_are_read(tmp_path):
    claude = tmp_path / "claude.jsonl"
    claude.write_text("\n".join(json.dumps(r) for r in [
        {"type": "user", "message": {"role": "user", "content": "review this"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Read",
                                                       "input": {"file_path": "/w/repo/app/views.py", "limit": 12}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "..."}]}},
    ]))
    calls, kind = coverage.tool_calls(claude)
    assert kind == "a Claude Code session" and calls == [("Read", {"file_path": "/w/repo/app/views.py", "limit": 12}, "...")]
    codex = tmp_path / "codex.jsonl"
    codex.write_text("\n".join(json.dumps(r) for r in [
        {"type": "session_meta", "payload": {"cwd": "/w/repo"}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "a", "name": "shell",
                                              "arguments": json.dumps({"command": ["bash", "-lc", "cat app/jobs.py"]})}},
        {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "b", "name": "exec",
                                              "input": 'const r = await tools.exec_command({cmd:"sed -n \'1,5p\' app/users.py"});'}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "a", "output": "x"}},
    ]))
    calls, kind = coverage.tool_calls(codex)
    assert kind == "a Codex session"
    assert calls == [("Bash", {"command": "cat app/jobs.py"}, "x"), ("Bash", {"command": "sed -n '1,5p' app/users.py"}, None)]
    exp = tmp_path / "run.json"
    exp.write_text(json.dumps({"tools": [{"name": "Bash", "input": {"command": "git diff a HEAD"}}]}))
    assert coverage.tool_calls(exp) == ([("Bash", {"command": "git diff a HEAD"}, None)], "an agent-tokens run")


def test_what_was_read_is_worked_out_from_the_commands(users):
    _, _, g = users
    s = coverage.seen_in(g, [
        ("Read", {"file_path": "/abs/repo/app/views.py", "offset": 8, "limit": 4}, None),
        ("Bash", {"command": "cd app && sed -n '1,3p' jobs.py | head -2; nl -ba users.py | sed -n '5,9p'"}, None),
        ("Bash", {"command": "tail -n 2 app/jobs.py"}, None),
        ("Bash", {"command": "grep -rn load_user app"}, "app/jobs.py:8:        u = load_user(DB, i)\n"),
        ("Bash", {"command": "git diff main HEAD -- . ':!*/tests/*'"}, None),
        ("Bash", {"command": "cat <<'EOF' > notes.md\nload_user\nEOF\npython3 -c 'print(1)'"}, None),
    ], "a test")
    assert s.read == {"app/views.py": [(8, 11)], "app/jobs.py": [(1, 2), (13, 14)], "app/users.py": [(5, 9)]}
    assert s.glimpsed == {"app/jobs.py": {8}} and s.searches == ["load_user"]
    assert s.in_diff("app/users.py") and not s.in_diff("app/tests/test_x.py")
    cov = coverage.against(g, s)
    assert cov["boxes"]["app/users.py:5"] == "opened"
    by_caller = {c["caller"]: c["seen"] for c in cov["callers"]}
    assert by_caller == {"show": "opened", "safe_show": None, "nightly": "search"}
    text = coverage.report_text(g, cov)
    assert "calls from outside the PR to them: 1 of 3 opened, 1 more seen in search results, 1 never seen" in text
    assert "    safe_show app/views.py:16" in text


def test_a_logged_diff_without_its_output_counts_the_lines_git_shows(users):
    root, model, g = users
    s = coverage.seen_in(g, [("Bash", {"command": "git diff main HEAD -- '*.py' ':!app/jobs.py'"}, None)], "t")
    assert s.in_diffs == {}
    coverage.fill_diffs(g, s, root, model["meta"]["base_sha"], model["meta"]["head_sha"])
    assert list(s.in_diffs) == ["app/users.py"]
    [(lo, hi)] = s.in_diffs["app/users.py"]
    assert lo <= 7 <= 8 <= hi  # the two new lines, with their context
    assert coverage.against(g, s)["boxes"]["app/users.py:5"] == "diff"


def test_the_page_shows_what_reviews_recorded(users, reviews, tmp_path):
    from test_page import run_in_browser
    _, model, g = users
    data = review.load(model["meta"])
    packs = {p["caller"]: p for p in checks.packets(g)}
    checks.record(data, packs["show"], "problem", "line 10 lets UserMissing reach the route", by="t")
    checks.record(data, packs["safe_show"], "ok", "line 17 catches it", by="t")
    referee.keep(data, {**referee.check(g, "calls", "safe_show", "touch"), "quote": "`safe_show` calls `touch`",
                        "source": "u", "by": "t", "comment": {"author": "claude[bot]", "path": "app/users.py", "line": 6}})
    s = coverage.seen_in(g, [("Read", {"file_path": "app/users.py"}, None)], "a test session")
    data["coverage"] = coverage.against(g, s)
    page = render(review.attach(model, data))
    out = run_in_browser(page, tmp_path, PAGE)
    assert "error" not in out, out
    assert out["tags"] == {"show": "✗ may not cope", "safe_show": "✓ copes", "load_user": "claim ✗"}
    assert out["chip"][0].startswith("◌Never looked at") and out["chip"][1] == "false"
    assert out["spot"] == ["true", "unlooked", "looked"] and float(out["dim"]) < 0.5
    assert out["overview"][0].startswith("Callers asked whether they cope with a change: 1 may not cope and 1 copes")
    assert any(t.startswith("What a test session looked at: 1 of 1 changed method") for t in out["overview"])
    assert out["detail"] and "may not cope" in out["detail"]


def test_a_reader_can_pick_out_what_they_have_not_opened(users, tmp_path):
    from test_page import run_in_browser
    _, model, _ = users
    out = run_in_browser(render(model), tmp_path, OPENED)
    assert "error" not in out, out
    # Before anything is opened, nothing is marked and R does nothing; after, R dims what was opened.
    assert out["before"] == [0, "false"]
    assert out["line"] == "You have opened 1 of 1 changed method on this map."
    assert out["after"] == [True, True]


OPENED = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    localStorage.clear();
    out.before = [qa(".box.unlooked, .box.looked").length, String(document.getElementById("main").classList.contains("spot-seen"))];
    const byName = (n) => qa(".box").find(b => b.querySelector(".n").textContent === n);
    byName("load_user").click();
    byName("load_user").click();
    out.line = (qa(".rvsum")[0] || {}).textContent;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "r" }));
    out.after = [byName("load_user").classList.contains("looked"), byName("nightly").classList.contains("unlooked")
                 && document.getElementById("main").classList.contains("spot-seen")];
  } catch (e) { out.error = String(e) + " " + e.stack; }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


PAGE = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    const still = document.createElement("style"); still.textContent = "* { transition: none !important; }"; document.head.append(still);
    qa(".fold-row, .frow").forEach(r => r.click && r.click());
    out.tags = {};
    for (const b of qa(".box")) { const t = b.querySelector(".t.flag, .t.okay, .t.unsure"); if (t) out.tags[b.querySelector(".n").textContent] = t.textContent; }
    const chip = document.getElementById("seenchip");
    out.chip = [chip.textContent, chip.getAttribute("aria-pressed")];
    out.overview = qa(".rvsum").map(n => n.textContent);
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "r" }));
    const byName = (n) => qa(".box").find(b => b.querySelector(".n").textContent === n);
    out.spot = [chip.getAttribute("aria-pressed"), byName("nightly").classList.contains("unlooked") ? "unlooked" : "",
                byName("load_user").classList.contains("looked") ? "looked" : ""];
    out.dim = getComputedStyle(byName("load_user")).opacity;
    byName("load_user").click();
    out.detail = qa(".panel .tg").map(n => n.textContent).join(" | ");
  } catch (e) { out.error = String(e) + " " + e.stack; }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""


def test_the_server_runs_over_standard_input_and_output(users, reviews):
    root, _, _ = users
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "pr_map", "arguments": {"target": "main..feature"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "callers", "arguments": {"method": "load_user"}}}]
    done = subprocess.run([sys.executable, "-m", "prmap", "mcp"], cwd=root, capture_output=True, text=True, timeout=120,
                          input="\n".join(json.dumps(m) for m in msgs) + "\nnot json\n")
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r.get("id") for r in replies] == [1, 2, 3, None]
    assert "CHANGED load_user" in replies[1]["result"]["content"][0]["text"]
    assert "<- nightly app/jobs.py:8" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["error"]["code"] == -32700
    assert "prmap:" in done.stderr  # progress goes to the log, never to the client


THREE = "".join(f"class H{i}:\n    def retire(self, x): pass\n    def used(self): pass\n" for i in (1, 2, 3, 4))


@pytest.mark.parametrize("changed", [True, False])
def test_a_call_that_cannot_be_placed_leaves_a_claim_open(tmp_path, changed):
    """"Nothing calls H1.retire" is not confirmed while some call to a `retire` could be it, whether or not the PR
    changed the method."""
    code = THREE + "def stop(c):\n    c.retire(1)\ndef idle(c): pass\n"
    before = {"r.md": "x"} if changed else {"r.md": "x", "a.py": code}
    raw = {}
    model = run(make_repo(tmp_path / "r", before, {"r.md": "y", "a.py": code, "b.py": "def new(): pass\n"}), graph=raw)
    g = Graph(model, raw)
    for kind in ("never_called", "called"):
        got = referee.check(g, kind, "H1.retire")
        assert got["verdict"] == "not_checkable" and "a.py:14" in got["evidence"]
    assert referee.check(g, "calls", "stop", "H1.retire")["verdict"] == "not_checkable"
    assert referee.check(g, "calls", "idle", "H1.retire")["verdict"] == "not_found"
    assert referee.check(g, "never_called", "H1.used")["verdict"] == "supported"
    assert "could not tell where 1 call(s)" in callers_text(g, g.find("H1.retire")[0])
    assert callers_text(g, g.find("H1.used")[0]).endswith("No callers in this repository.")
