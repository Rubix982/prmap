"""One page for review: each reviewer's findings on the method they are about, with where reviewers differ
(findings.py), and the PR's description set against what the change does (description.py)."""

import contextlib
import io

from test_review import reviews, users  # noqa: F401  (fixtures)

from prmap import description, findings, review, reviewcli
from prmap.render import render

DESC = ("Refactor `load_user`; no behaviour change. Read APIs keep their existing behavior. "
        "See also `touch` and app/views.py.")
CLAUDE = "- app/users.py:7 now raises UserMissing\n- app/views.py:10: show lets UserMissing reach the route\n"
CODEX = "1. `app/users.py:6` and 8: a missing row raises\n2. app/jobs.py:14 unused_helper is dead code\n"


def test_the_description_is_set_against_the_change(users):  # noqa: F811
    _, model, g = users
    r = description.compare(model, g, DESC)
    assert [(m["method"], m["how"]) for m in r["mentioned"]] == [("load_user", "by name")]
    same, reads = r["same_claims"]
    assert "no behaviour change" in same["quote"] and not same["about_reads"]
    assert [a["method"] for a in same["against"]] == ["load_user"]
    assert same["against"][0]["what"][0].startswith("now raises raise UserMissing(uid)")
    # A claim about reads counts only what GET requests reach: the route show() serves does reach load_user.
    assert reads["about_reads"] and reads["against"][0]["routes"] == ["GET /users/<uid>"]
    assert [e["name"] for e in r["elsewhere"]] == ["touch"]
    text = description.compare_text(r, "the test")
    assert "It names 1 of the 1 changed methods outside tests:\n  load_user (by name)" in text
    assert "1 entry point reaches the change (1 of them GET route)" in text


def test_names_count_only_when_written_as_code():
    names, files, routes = description.named(
        "Update the user service. `fetch_rows` and UserService.save() change; see users.py and GET /users/{id}/roles.")
    assert {"fetch_rows", "UserService.save"} <= names and "user" not in names and "service" not in names
    assert files == {"users.py"} and routes == {"/users/{id}/roles"}


def _placed(model, g):
    items = findings.from_text(CLAUDE, "Claude", "t") + findings.from_text(CODEX, "Codex", "t")
    return findings.place(model, g, items)


def test_findings_land_on_the_method_they_are_about(users):  # noqa: F811
    _, model, g = users
    placed = _placed(model, g)
    assert [(f["reviewer"], f["line"], f["where"], f["method"]) for f in placed] == [
        ("Claude", 7, "change", "load_user"), ("Claude", 10, "caller", "show"),
        ("Codex", 6, "change", "load_user"), ("Codex", 8, "change", "load_user"),
        ("Codex", 14, "elsewhere", "unused_helper")]
    s = findings.summarize(model, placed)
    ids = {b["qual"]: b["id"] for b in model["boxes"]}
    assert s["reviewers"] == ["Claude", "Codex"]
    assert s["both"] == [ids["load_user"]] and s["only"] == {"Claude": [ids["show"]]}
    assert s["unflagged"] == []
    # With only Codex read, load_user is still covered, and nothing at stake goes without a comment.
    alone = [f for f in placed if f["reviewer"] == "Codex"]
    assert findings.summarize(model, alone)["unflagged"] == []
    nobody = findings.summarize(model, [f for f in placed if f["where"] == "elsewhere"])
    assert [u["method"] for u in nobody["unflagged"]] == ["load_user"]


def test_the_commands_record_both_for_the_map(users, reviews, tmp_path, capsys):  # noqa: F811
    root, model, _ = users
    (tmp_path / "claude.txt").write_text(CLAUDE)
    (tmp_path / "codex.json").write_text('{"answer": ' + __import__("json").dumps(CODEX) + "}")
    (tmp_path / "desc.md").write_text(DESC)
    common = ["--repo", str(root), "--base", "main", "--head", "feature"]
    with contextlib.redirect_stderr(io.StringIO()):
        assert reviewcli.main("findings", [*common, "--from", f"Claude={tmp_path / 'claude.txt'}",
                                           "--from", str(tmp_path / "codex.json")]) == 0
        assert reviewcli.main("description", [*common, "--file", str(tmp_path / "desc.md")]) == 0
    out = capsys.readouterr().out
    assert "5 findings from Claude, codex" in out and "Only Claude commented on (1):" in out
    assert "It names 1 of the 1 changed methods outside tests:" in out
    data = review.load(model["meta"])
    assert {f["reviewer"] for f in data["findings"]["items"]} == {"Claude", "codex"}
    assert data["description"]["source"].endswith("desc.md")
    # Reading Claude again replaces Claude's findings and keeps codex's.
    (tmp_path / "claude.txt").write_text("- app/views.py:10 still unhandled\n")
    with contextlib.redirect_stderr(io.StringIO()):
        reviewcli.main("findings", [*common, "--from", f"Claude={tmp_path / 'claude.txt'}"])
    items = review.load(model["meta"])["findings"]["items"]
    assert sorted((f["reviewer"], f["line"]) for f in items) == [("Claude", 10), ("codex", 6), ("codex", 8), ("codex", 14)]


def test_the_page_shows_findings_and_the_description(users, tmp_path):  # noqa: F811
    from test_page import run_in_browser
    _, model, g = users
    placed = _placed(model, g)
    data = review.empty(model["meta"])
    data["findings"] = {"items": placed, "summary": findings.summarize(model, placed)}
    data["description"] = {**description.compare(model, g, DESC), "source": "the test"}
    out = run_in_browser(render(review.attach(model, data)), tmp_path, PAGE)
    assert "error" not in out, out
    assert out["tags"] == {"load_user": "both commented", "show": "only Claude"}
    assert out["overview"][0] == "5 review comments from Claude and Codex, 4 on methods of this map; 1 method more than one commented on."
    assert out["overview"][1] == "The description (the test) names 1 of the 1 changed method outside tests."
    assert any(t.startswith("It says") for t in out["overview"])
    assert out["folds"] == ["Only one reviewer commented1"]
    assert out["detail"][:2] == ["Review findings", "Codex did not comment here."]


PAGE = """
setTimeout(() => {
  const qa = s => [...document.querySelectorAll(s)], out = {};
  try {
    qa(".fold-row, .frow").forEach(r => r.click && r.click());
    out.tags = {};
    for (const b of qa(".box")) { const t = b.querySelector(".t.warn, .t.unsure"); if (t) out.tags[b.querySelector(".n").textContent] = t.textContent; }
    out.overview = qa(".rvsum").map(n => n.textContent);
    out.folds = qa(".fold-sec summary h2").map(n => n.textContent);
    const byName = (n) => qa(".box").find(b => b.querySelector(".n").textContent === n);
    byName("show").click();
    const panel = document.querySelector(".panel");
    const h = qa(".panel h2").find(n => n.textContent.startsWith("Review findings"));
    out.detail = [h ? "Review findings" : "", (h && h.nextElementSibling) ? h.nextElementSibling.textContent : ""];
  } catch (e) { out.error = String(e) + " " + e.stack; }
  const pre = document.createElement("pre"); pre.id = "smoke"; pre.textContent = JSON.stringify(out); document.body.append(pre);
}, 1200);
"""
