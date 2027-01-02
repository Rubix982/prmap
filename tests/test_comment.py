"""The comment prmap leaves on a PR (comment.py) and the action that runs it (action.yml)."""

import json
import os
import re
import subprocess
import sys

import pytest
from conftest import ROOT, make_repo, run

from prmap import comment, gitio
from prmap.render import render

PR = "https://github.com/o/r/pull/7"

BASE = {
    "app/users.py": """
        def load_user(db, uid):
            return db.get(uid)
    """,
    "app/views.py": """
        from app.users import load_user


        def show(uid):
            return str(load_user({}, uid))
    """,
}
HEAD = {**BASE, "app/users.py": """
        def load_user(db, uid, strict):
            return db.get(uid)
"""}


def _model(tmp_path, head=HEAD):
    model = run(make_repo(tmp_path / "repo", BASE, head))
    model["meta"].update(slug="o/r", pr=7)
    return model


@pytest.fixture
def github(monkeypatch):
    """GitHub, as far as the comment needs it: the PR's comments, and what was written."""
    class Hub:
        comments: list = []
        wrote: list = []
        refuse = ""

        def __call__(self, args, data=None):
            if args[0] == "pr":
                return json.dumps({"comments": self.comments})
            if self.refuse:
                raise gitio.GitError(self.refuse)
            self.wrote.append((args[2], args[3], data["body"]))
            return json.dumps({"html_url": "https://github.com/o/r/pull/7#issuecomment-1"})
    hub = Hub()
    hub.comments, hub.wrote = [], []
    monkeypatch.setattr(comment, "gh", hub)
    return hub


def _left(n, body, mine):
    return {"url": f"https://github.com/o/r/pull/7#issuecomment-{n}", "body": body, "viewerDidAuthor": mine}


def test_a_broken_caller_leads_and_links_to_its_line(tmp_path):
    model = _model(tmp_path)
    text = comment.body(model, "https://example.com/map")
    assert text.startswith(comment.MARKER)
    assert "### prmap: 1 change in this PR breaks code outside it" in text
    assert f"https://github.com/o/r/blob/{model['meta']['head_sha']}/app/views.py#L5" in text
    assert "`return str(load_user({}, uid))`" in text and "**`load_user`** changed its signature" in text
    assert "[Open the map](https://example.com/map)" in text


def test_nothing_found_is_not_called_safe(tmp_path):
    model = _model(tmp_path, {**BASE, "app/users.py": "def load_user(db, uid):\n    return db[uid]\n"})
    assert "no broken caller found outside this PR\n" in comment.body(model)
    model["stopped_early"] = 600
    assert "but the map is incomplete" in comment.body(model) and "ran out of time" in comment.body(model)
    model["stopped_early"], model["partly_read"] = 0, {"changed": [], "total": 2}
    assert "incomplete" not in comment.body(model) and "could not read 2 files fully, so" in comment.body(model)


@pytest.mark.parametrize("bad", ["`` ` ``", "</details><h1>x", "a`b @someone", "x\n\n# title", "`", "\udcff"])
def test_code_cannot_escape_its_span(bad):
    out = comment.code(bad)
    fence = re.match(r"`+", out).group()
    assert out.endswith(fence) and "\n" not in out
    assert all(len(r) != len(fence) for r in re.findall(r"`+", out[len(fence):-len(fence)]))
    out.encode("utf-8")


def test_plain_text_makes_no_link_mention_or_markup():
    out = comment.plain("@someone <img src=x> [a](b) https://evil.example #12 www.evil.example *b*\n# h")
    for live in ("@s", " <img", " [a]", "://", "#12", "www.", " *b", "\n"):
        assert live not in out
    for kept in ("someone", "img src=x", "evil.example", "12", "b", "h"):
        assert kept in out
    assert comment.plain("now raises KeyError(uid) when uid is None") == "now raises KeyError(uid) when uid is None"


def test_the_comment_fits_githubs_limit(tmp_path):
    model = _model(tmp_path)
    b = next(b for b in model["boxes"] if b["qual"] == "load_user")
    call = {**next(c for c in b["callers"]), "code": "x" * 500, "path": "deep/" * 60 + "v.py"}
    b["callers"] = [call] * 50
    model["boxes"] += [b] * 60
    assert len(comment.body(model)) <= comment.MAX_BODY


def test_a_second_push_rewrites_the_same_comment(tmp_path, github):
    model = _model(tmp_path)
    comment.post(model, "first", PR)
    github.comments = [_left(1, comment.MARKER + "\nfirst", True)]
    comment.post(model, "second", PR)
    assert github.wrote == [("POST", "repos/o/r/issues/7/comments", "first"),
                            ("PATCH", "repos/o/r/issues/comments/1", "second")]


def test_someone_elses_comment_is_never_rewritten(tmp_path, github):
    github.comments = [_left(1, comment.MARKER + "\npasted", False), _left(2, f"see {comment.MARKER}", True)]
    comment.post(_model(tmp_path), "text", PR)
    assert [w[0] for w in github.wrote] == ["POST"]


def test_no_method_changed_leaves_no_comment_but_corrects_an_old_one(tmp_path, github):
    model = _model(tmp_path, {**BASE, "NOTES.md": "n\n"})
    comment.post(model, "text", PR)
    assert github.wrote == []
    github.comments = [_left(1, comment.MARKER, True)]
    comment.post(model, "text", PR)
    assert [w[0] for w in github.wrote] == ["PATCH"]


def test_a_forks_read_only_token_does_not_fail_the_run(tmp_path, github, monkeypatch, capsys):
    page, summary = tmp_path / "m.html", tmp_path / "summary.md"
    page.write_text(render(_model(tmp_path)), encoding="utf-8")
    github.refuse = "HTTP 403: Resource not accessible by integration"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert comment.main([str(page), "--post", PR]) == 1
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert comment.main([str(page), "--post", PR]) == 0
    assert "breaks code outside it" in summary.read_text(encoding="utf-8")
    assert "summary page" in capsys.readouterr().err


def test_not_a_map(tmp_path):
    (tmp_path / "x.html").write_text("<p>hi")
    assert comment.main([str(tmp_path / "x.html")]) == 1


def test_the_action_puts_no_expression_inside_a_script():
    """${{ }} inside `run:` pastes text, such as a branch name, into the shell. Values go through env instead."""
    for name in ("action.yml", ".github/workflows/prmap.yml"):
        text = (ROOT / name).read_text()
        for script in re.findall(r"run: \|\n((?:        .*\n|\n)+)", text):
            assert "${{" not in script
        assert all(re.search(r"@[0-9a-f]{40} # v", u) or u.strip().startswith("./")
                   for u in re.findall(r"uses: (.*)", text))


def test_a_new_exception_is_named_once(tmp_path):
    model = _model(tmp_path, {**BASE, "app/users.py": """
        def load_user(db, uid):
            if uid not in db:
                raise KeyError(uid)
            return db.get(uid)
    """})
    text = comment.body(model)
    assert "now raises KeyError(uid)" in text and "raises raise" not in text


def _drawn(model):
    return "\n".join(comment.diagram(model, comment.findings(model)))


def test_a_broken_call_is_drawn_in_red_with_its_reason(tmp_path):
    out = _drawn(_model(tmp_path))
    assert out.startswith("```mermaid\nflowchart LR") and out.endswith("```")
    assert "show<br/>app/views.py:5" in out and "#126;#160;load#95;user" in out
    assert re.search(r'n\d --?\.?->\|"doesn#39;t fit: .*strict.*"\| n\d', out) and "linkStyle 0 stroke:#d1242f" in out


def test_few_calls_and_none_broken_are_not_drawn(tmp_path):
    raising = "def load_user(db, uid):\n    if not uid:\n        raise KeyError(uid)\n    return db.get(uid)\n"
    model = _model(tmp_path, {**BASE, "app/users.py": raising})
    assert comment.findings(model)["look"] and _drawn(model) == ""
    b = next(b for b in model["boxes"] if b["qual"] == "load_user")
    b["callers"] = [{**b["callers"][0], "name": f"show{i}"} for i in range(40)]
    out = _drawn(model)
    assert out.count('["') - 2 == comment.MAX_DRAWN and "and 33 more calls, on the map." in out
    assert "linkStyle" not in out


@pytest.mark.parametrize("bad", ['x"] --> y', "```\n# h", "<img src=x>", "a|b", "#quot;", "%%{init}%%", "]; click n0 x"])
def test_a_name_cannot_end_its_label(bad):
    out = comment.label(bad)
    assert not re.search(r'["`<>|\[\]{}%\n]', out) and re.sub(r"#\d+;", "", out).count("#") == 0


def test_old_and_new_signature_are_on_their_own_lines(tmp_path):
    text = comment.body(_model(tmp_path))
    assert "**`load_user`** changed its signature, and 1 call outside" in text
    assert "  - before: `load_user(db, uid)`\n  - now: `load_user(db, uid, strict)`" in text


def test_a_removed_method_is_reported_once(tmp_path):
    text = comment.body(_model(tmp_path, {**BASE, "app/users.py": "def other():\n    return 1\n"}))
    assert "is removed, but 1 place still calls it" in text and "still mentions it" not in text


def test_a_mention_in_another_file_is_still_reported(tmp_path):
    model = _model(tmp_path, {**BASE, "app/users.py": "def other():\n    return 1\n"})
    model["removed_mentions"]["load_user"]["places"].append({"path": "app/x.py", "line": 3, "code": "load_user"})
    assert "still mentions it" in comment.body(model)


def test_without_a_stored_map_the_report_goes_out_and_does_not_point_to_one(tmp_path):
    action = (ROOT / "action.yml").read_text()
    upload = next(s for s in action.split("    - name: ") if "actions/upload-artifact@" in s)
    assert "continue-on-error: true" in upload
    model = _model(tmp_path)
    b = next(b for b in model["boxes"] if b["qual"] == "load_user")
    b["callers"] = [{**b["callers"][0], "name": f"show{i}"} for i in range(40)]
    assert "  - and 34 more, on the map" in comment.body(model, "https://example.com/map")
    page, text = tmp_path / "m.html", comment.body(model, "")
    page.write_text(render(model), encoding="utf-8")
    assert "  - and 34 more\n" in text and "more calls.\n" in text and "the map" not in text
    assert comment.main([str(page), "--map-url", ""]) == 0


def test_the_same_commits_give_the_same_report(tmp_path):
    """The README promises this. Python orders sets of text differently in each process, so each run is its own."""
    repo = make_repo(tmp_path / "repo", BASE, {**HEAD, "app/more.py": "\n".join(
        f"def f{i}(x):\n    return show(x) + load_user({{}}, x, {i})\n" for i in range(12))})
    script = ("import json, sys; sys.path.insert(0, 'tests'); from pathlib import Path; from conftest import run; "
              "from prmap import comment; m = run(Path(sys.argv[1])); m['meta'].pop('generated'); "
              "print(json.dumps(m)); print(comment.body(m))")
    seen = {subprocess.run([sys.executable, "-c", script, str(repo)], cwd=ROOT, check=True, capture_output=True,
                           text=True, env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout for seed in range(4)}
    assert len(seen) == 1


@pytest.mark.parametrize("pr", ["https://github.com/o/r/pull/8", "https://github.com/o/other/pull/7", "7", ""])
def test_a_map_cannot_choose_where_it_is_posted(tmp_path, github, pr):
    with pytest.raises(gitio.GitError):
        comment.post(_model(tmp_path), "text", pr)
    assert github.wrote == []


def test_the_docs_give_the_workflow_of_this_version():
    """The README repeats the workflow, and both name the release to use: a new version has to change them."""
    from prmap import __version__
    flows = [re.search(r"```yaml\n(.*?)```", (ROOT / p).read_text(), re.S).group(1)
             for p in ("README.md", "docs/github-action.md")]
    assert flows[0] == flows[1] and f"uses: Rubix982/prmap@v{__version__}\n" in flows[0]
