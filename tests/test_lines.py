"""The comments on the changed lines (lines.py), and what a method can now do that it could not (behaviour.can_now)."""

import difflib
import json
import os
import subprocess
import textwrap

import pytest
from conftest import ROOT, make_repo, run
from test_comment import BASE, HEAD, PR

from prmap import comment, gitio, lines
from prmap.render import render

RAISES = {**BASE, "app/users.py": """
    def load_user(db, uid):
        # Nobody asks for a user that is not there.
        if uid not in db:
            raise KeyError(uid)
        return db.get(uid)
"""}


def _model(tmp_path, head, base=BASE, name="repo"):
    model = run(make_repo(tmp_path / name, base, head))
    model["meta"].update(slug="o/r", pr=7)
    return model


def _patch(base, head, path):
    a, b = (textwrap.dedent(x.get(path, "")).lstrip("\n").splitlines() for x in (base, head))
    return "\n".join(list(difflib.unified_diff(a, b, lineterm="", n=3))[2:])


class Hub:
    """GitHub, as far as line comments need it. What is posted is there on the next push."""
    def __init__(self, model, base, head):
        self.sha = model["meta"]["head_sha"]
        self.threads, self.reviews, self.edits = [], [], []
        self.files = [{"filename": p, "patch": _patch(base, head, p)} for p in {**base, **head} if base.get(p) != head.get(p)]

    def __call__(self, args, data=None):
        if args[1] == "graphql":
            nodes = [{"comments": {"nodes": [c]}} for c in self.threads]
            pr = {"headRefOid": self.sha, "reviewThreads": {"pageInfo": {}, "nodes": nodes}}
            return json.dumps([{"data": {"repository": {"pullRequest": pr}}}])
        if args[1] == "--paginate":
            return json.dumps([self.files])
        if args[2] == "PATCH":
            n = int(args[3].rsplit("/", 1)[1])
            self.edits.append(n)
            next(c for c in self.threads if c["databaseId"] == n)["body"] = data["body"]
        else:
            self.reviews.append(data)
            self.threads += [{"databaseId": len(self.threads) + 1 + i, "body": c["body"], "viewerDidAuthor": True}
                             for i, c in enumerate(data["comments"])]
        return "{}"


@pytest.fixture
def hub(monkeypatch):
    def make(model, base, head):
        h = Hub(model, base, head)
        monkeypatch.setattr(comment, "gh", h)
        return h
    return make


def test_a_new_exception_is_said_on_the_line_that_raises_it(tmp_path, hub):
    model = _model(tmp_path, RAISES)
    h = hub(model, BASE, RAISES)
    assert lines.post(model, "https://map") == "line comments: 1 new, 0 updated, 0 no longer found"
    (review,) = h.reviews
    assert review["event"] == "COMMENT" and review["commit_id"] == model["meta"]["head_sha"]
    (c,) = review["comments"]
    assert (c["path"], c["line"], c["side"]) == ("app/users.py", 4, "RIGHT")
    assert "**`load_user`** can now raise `KeyError(uid)` when `uid not in db`. 1 caller outside this PR:" in c["body"]
    assert "app/views.py#L5" in c["body"] and "[Open the map](https://map)" in c["body"]


def test_a_broken_call_is_said_on_the_signature_and_a_removal_on_the_old_line(tmp_path, hub):
    model = _model(tmp_path, HEAD)
    h = hub(model, BASE, HEAD)
    lines.post(model)
    (c,) = h.reviews[0]["comments"]
    assert (c["line"], c["side"]) == (1, "RIGHT") and "no longer fits it" in c["body"] and "Open the map" not in c["body"]
    gone = {**BASE, "app/users.py": "X = 1\n"}
    model = _model(tmp_path, gone, name="two")
    h = hub(model, BASE, gone)
    lines.post(model)
    (c,) = h.reviews[0]["comments"]
    assert (c["line"], c["side"]) == (1, "LEFT") and "is removed" in c["body"]


def test_a_later_push_edits_and_never_repeats(tmp_path, hub):
    model = _model(tmp_path, RAISES)
    h = hub(model, BASE, RAISES)
    lines.post(model, "https://map/1")
    model["meta"]["head_sha"] = h.sha = "b" * 40
    assert lines.post(model, "https://map/2") == "line comments: 0 new, 0 updated, 0 no longer found"
    assert (len(h.reviews), h.edits) == (1, [])  # another link to the map is no news
    fixed = _model(tmp_path, {**BASE, "app/users.py": "def load_user(db, uid):\n    return db.get(uid) or 1\n"}, name="two")
    h.sha = fixed["meta"]["head_sha"]
    assert lines.post(fixed) == "line comments: 0 new, 0 updated, 1 no longer found"
    assert "**No longer found**" in h.threads[0]["body"] and "KeyError" in h.threads[0]["body"]
    assert lines.post(fixed) == "line comments: 0 new, 0 updated, 0 no longer found"
    h.sha = model["meta"]["head_sha"]
    assert lines.post(model) == "line comments: 0 new, 1 updated, 0 no longer found"  # it came back
    assert "No longer found" not in h.threads[0]["body"]


def test_someone_elses_comment_with_the_mark_is_left_alone(tmp_path, hub):
    model = _model(tmp_path, RAISES)
    h = hub(model, BASE, RAISES)
    key = lines.key_of(model, lines.worth_a_line(model)[0])
    h.threads.append({"databaseId": 99, "body": f"<!-- prmap: line {key} --> mine", "viewerDidAuthor": False})
    lines.post(model)
    assert h.edits == [] and len(h.reviews) == 1


def test_at_most_five_and_only_on_lines_github_shows(tmp_path, hub):
    base = {"a.py": "".join(f"def f{i}():\n    return 1\n\n\n" for i in range(8)),
            "b.py": "from a import *\nimport a\n\n\ndef go():\n" + "".join(f"    a.f{i}()\n" for i in range(8))}
    head = {**base, "a.py": base["a.py"].replace("return 1", "raise ValueError('no')")}
    model = _model(tmp_path, head, base)
    h = hub(model, base, head)
    assert len(lines.worth_a_line(model)) == 8
    lines.post(model)
    lines.post(model)
    assert [len(r["comments"]) for r in h.reviews] == [5]
    h = hub(model, base, head)
    h.files = [{"filename": "a.py"}]  # too large for GitHub to show
    assert lines.post(model) == "line comments: 0 new, 0 updated, 0 no longer found"


def test_a_signature_over_several_lines_is_commented_where_it_changed(tmp_path, hub):
    base = {**BASE, "app/users.py": "def load_user(\n    db,\n    uid,\n):\n    return db.get(uid)\n"}
    head = {**base, "app/users.py": base["app/users.py"].replace("    uid,\n", "    uid,\n    strict,\n")}
    model = _model(tmp_path, head, base)
    h = hub(model, base, head)
    lines.post(model)
    assert h.reviews[0]["comments"][0]["line"] == 4


def test_comments_kept_after_an_early_stop_count_towards_the_limit(tmp_path, hub):
    model = _model(tmp_path, RAISES)
    h = hub(model, BASE, RAISES)
    h.threads = [{"databaseId": i, "body": f"<!-- prmap: line {i:012x} --> x", "viewerDidAuthor": True} for i in range(5)]
    assert lines.post({**model, "stopped_early": 60}) == "line comments: 0 new, 0 updated, 0 no longer found"
    assert lines.post(model) == "line comments: 1 new, 0 updated, 5 no longer found"


def test_a_map_of_an_older_commit_says_nothing(tmp_path, hub):
    model = _model(tmp_path, RAISES)
    h = hub(model, BASE, RAISES)
    h.sha = "c" * 40
    assert "newer commit" in lines.post(model) and not h.reviews


def test_a_refused_line_comment_does_not_fail_the_run(tmp_path, monkeypatch, capsys):
    page = tmp_path / "map.html"
    page.write_text(render(_model(tmp_path, RAISES)), encoding="utf-8")
    monkeypatch.setattr(comment, "post", lambda *a: "left it")
    monkeypatch.setattr(comment, "gh", lambda *a, **k: (_ for _ in ()).throw(gitio.GitError("HTTP 422")))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert comment.main([str(page), "--post", PR, "--lines"]) == 0
    assert "::warning::prmap: no line comments: HTTP 422" in capsys.readouterr().err


@pytest.mark.parametrize("path, old, new, said", [
    ("a.py", "def f(x):\n    return x\n", "def f(x):\n    if not x:\n        return None\n    return x\n", [["return", "None", "not x"]]),
    ("a.py", "def f(x):\n    if x == 2:\n        return None\n    return x\n",
     "def f(x):\n    if not x:\n        return None\n    return x\n", []),  # its callers know it can
    ("a.py", "def f(x):\n    return x\n", "def f(x):\n    return x + 1\n", []),
    ("a.py", "def f(x):\n    if x:\n        raise E(1)\n", "def f(x):\n    if not x:\n        raise E(1)\n", []),
    ("a.py", "def f(x):\n    if x:\n        raise E('a')\n", "def f(x):\n    if x:\n        raise E('b')\n", []),  # reworded
    ("a.py", "def f(x):\n    if x:\n        raise E('a')\n",
     "def f(x):\n    if x:\n        raise E('a')\n    if x == 0:\n        raise E('b')\n", [["raise", "E('b')", "x == 0"]]),
    ("a.go", "package a\n\nfunc f() (*T, error) {\n\treturn g(), nil\n}\n",
     "package a\n\nfunc f() (*T, error) {\n\tt, err := h()\n\tif err != nil {\n\t\treturn nil, err\n\t}\n\treturn t, nil\n}\n",
     [["return", "nil, err", "err != nil"]]),
    ("a.go", "package a\n\nfunc f(x int) int {\n\treturn x\n}\n",
     "package a\n\nfunc f(x int) int {\n\tif x < 0 {\n\t\tpanic(errLow)\n\t}\n\treturn x\n}\n", [["panic with", "errLow", "x < 0"]]),
    ("a.tsx", "export function Card(p: any) { return <b>{p.x}</b> }\n",
     "export function Card(p: any) { if (!p.x) return null\n return <b>{p.x}</b> }\n", []),  # a component drawing nothing
])
def test_what_a_method_can_now_do(tmp_path, path, old, new, said):
    model = run(make_repo(tmp_path / "repo", {path: old}, {path: new}))
    (b,) = [b for b in model["boxes"] if b["status"] == "modified"]
    assert b["can_now"] == said


def test_the_action_asks_for_them_unless_told_not_to():
    text = (ROOT / "action.yml").read_text(encoding="utf-8")
    script = text[text.index('args=("$MAP"'):text.index("# The report itself")]
    script = textwrap.dedent(" " * 8 + script)
    for both, want in (({"COMMENT": "true", "LINES": "true"}, True), ({"COMMENT": "true", "LINES": "false"}, False),
                       ({"COMMENT": "false", "LINES": "true"}, False)):
        env = {"PATH": os.environ["PATH"], "MAP": "m", "MAP_URL": "u", "GITHUB_SERVER_URL": "s", "GITHUB_REPOSITORY": "o/r", "PR": "7"}
        out = subprocess.run(["bash", "-euc", script + '\nprintf "%s\\n" "${args[@]}"'], env={**env, **both}, capture_output=True, text=True)
        assert ("--lines" in out.stdout.split()) is want, out.stderr
