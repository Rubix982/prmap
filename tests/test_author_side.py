"""Before review: the author checks their own change (selfcheck.py) and a large change is cut into a stack of
smaller ones along the call graph (split.py)."""

import contextlib
import io
import json
import subprocess
import sys
import textwrap

import pytest
from conftest import git, make_repo, run

from prmap import gitio, selfcheck, split

BASE = {
    "app/users.py": """
        def load_user(db, uid):
            return db.get(uid)


        def touch(db, uid):
            db.touch(uid)
    """,
    "app/views.py": """
        from app.users import load_user


        def show(uid):
            return str(load_user({}, uid))
    """,
    "app/jobs.py": """
        from app.users import load_user, touch


        def nightly(ids):
            for i in ids:
                load_user({}, i)
                touch({}, i)
    """,
}


def _write(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text).lstrip("\n"))


def _state(root):
    """Everything about a repo a check must leave alone: branches, index, working tree."""
    return (git(root, "for-each-ref"), git(root, "diff", "--cached"), git(root, "status", "--porcelain"),
            git(root, "rev-parse", "HEAD"))


@pytest.fixture
def branch(tmp_path, monkeypatch):
    """A repo on its feature branch (one small committed change) with uncommitted edits on top: load_user
    gains a required argument that views.py and jobs.py do not pass, and a new untracked file adds a function
    nothing calls."""
    monkeypatch.setattr(selfcheck, "CACHE", tmp_path / "cache")
    root = make_repo(tmp_path / "repo", BASE, {**BASE, "NOTES.md": "notes\n"})
    git(root, "checkout", "-q", "feature")
    _write(root, "app/users.py", """
        def load_user(db, uid, strict):
            if strict and uid not in db:
                raise KeyError(uid)
            return db.get(uid)


        def touch(db, uid):
            db.touch(uid)
    """)
    _write(root, "app/extra.py", """
        def helper_nobody_calls(x):
            return x * 2
    """)
    return root


def test_self_check_reads_uncommitted_and_new_files_and_finds_the_broken_calls(branch):
    before = _state(branch)
    with contextlib.redirect_stderr(io.StringIO()):
        model, found, what = selfcheck.check(branch, "main")
    assert _state(branch) == before, "the check changed the repository"
    assert what == "feature against main, uncommitted changes included"
    sig = [f for f in found["breaks"] if f["kind"] == "signature"]
    assert len(sig) == 1 and sig[0]["method"] == "load_user"
    assert sorted((c["path"], c["line"]) for c in sig[0]["callers"]) == [("app/jobs.py", 6), ("app/views.py", 5)]
    assert all("strict" in c["fit_reason"] for c in sig[0]["callers"])
    assert any(f["kind"] == "unused" and f["method"] == "helper_nobody_calls" for f in found["look"])
    text = selfcheck.report_text(model, found, what)
    assert "BREAKS (1)" in text and "app/views.py:5 in show: return str(load_user({}, uid))  (leaves out strict)" in text


def test_committed_only_leaves_the_edits_out(branch):
    with contextlib.redirect_stderr(io.StringIO()):
        _, found, what = selfcheck.check(branch, "main", committed=True)
    assert what == "feature against main" and found["breaks"] == []


def test_exit_codes_for_a_person_and_for_hooks(branch, monkeypatch, capsys):
    monkeypatch.chdir(branch)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert selfcheck.main(["--base", "main"]) == 1
    assert "BREAKS (1)" in capsys.readouterr().out
    # As a Claude Code Stop hook: quiet on standard output, the report on standard error, exit 2.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"hook_event_name": "Stop", "stop_hook_active": False})))
    assert selfcheck.main(["--base", "main", "--hook"]) == 2
    got = capsys.readouterr()
    assert got.out == "" and "BREAKS (1)" in got.err and "before finishing" in got.err
    # Claude is already going on because of the hook: let it stop.
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"stop_hook_active": True})))
    assert selfcheck.main(["--base", "main", "--hook"]) == 0
    # Once the callers pass the new argument, nothing breaks and the hook says nothing.
    for path in ("app/views.py", "app/jobs.py"):
        p = branch / path
        p.write_text(p.read_text().replace("load_user({}, uid)", "load_user({}, uid, False)")
                     .replace("load_user({}, i)", "load_user({}, i, False)"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert selfcheck.main(["--base", "main", "--hook"]) == 0
    assert capsys.readouterr() == ("", "")


def test_a_hook_outside_a_repository_does_not_stop_the_work(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert selfcheck.main(["--hook"]) == 0
    assert selfcheck.main([]) == 1


def test_the_working_tree_commit_is_none_when_nothing_is_uncommitted(tmp_path):
    root = make_repo(tmp_path / "r", BASE, {**BASE, "NOTES.md": "notes\n"})
    assert selfcheck.worktree_commit(root) is None
    (root / "notes.txt").write_text("x")
    sha = selfcheck.worktree_commit(root)
    assert sha and "notes.txt" in git(root, "show", "--name-only", "--format=", sha)
    assert git(root, "status", "--porcelain").strip() == "?? notes.txt"


# ---- splitting a change

LAYERS = {
    "core/store.py": "def get(k):\n    return k\n",
    "core/fmt.py": "def show(x):\n    return str(x)\n",
    "api/routes.py": "from core.store import get\n\n\ndef read(k):\n    return get(k)\n",
    "api/admin.py": "from core.fmt import show\n\n\ndef page(x):\n    return show(x)\n",
    "web/ui.py": "def draw():\n    return 1\n",
}


def _layered(tmp_path):
    """A change in three layers: core adds two helpers, api starts calling them, web changes on its own;
    a test calls the api; a config file sits beside the api."""
    head = {
        **LAYERS,
        "core/store.py": LAYERS["core/store.py"] + "\n\ndef get_many(ks):\n" + "".join(
            f"    k{i} = {i}\n" for i in range(30)) + "    return [get(k) for k in ks]\n",
        "core/fmt.py": LAYERS["core/fmt.py"] + "\n\ndef show_all(xs):\n" + "".join(
            f"    v{i} = {i}\n" for i in range(30)) + "    return [show(x) for x in xs]\n",
        "api/routes.py": "from core.store import get, get_many\n\n\ndef read(k):\n    return get(k)\n\n\n"
                         "def read_many(ks):\n" + "".join(f"    n{i} = {i}\n" for i in range(30))
                         + "    return get_many(ks)\n",
        "api/admin.py": "from core.fmt import show, show_all\n\n\ndef page(x):\n    return show(x)\n\n\n"
                        "def pages(xs):\n" + "".join(f"    m{i} = {i}\n" for i in range(30)) + "    return show_all(xs)\n",
        "web/ui.py": "def draw():\n" + "".join(f"    w{i} = {i}\n" for i in range(30)) + "    return 2\n",
        "tests/test_routes.py": "from api.routes import read_many\n\n\ndef test_read_many():\n"
                                "    assert read_many([1]) == [1]\n",
        "api/settings.yaml": "limit: 10\n",
    }
    root = make_repo(tmp_path / "r", LAYERS, head)
    with contextlib.redirect_stderr(io.StringIO()):
        model = run(root)
    changes = gitio.changed_files(root, "main", "feature")
    return root, model, changes


def test_a_change_is_cut_so_each_part_needs_only_the_parts_before_it(tmp_path):
    root, model, changes = _layered(tmp_path)
    p = split.plan(model, changes, size=70)
    files = [[f["path"] for f in part["files"]] for part in p["parts"]]
    where = {f: i for i, fs in enumerate(files) for f in fs}
    assert len(files) >= 2
    assert where["core/store.py"] < where["api/routes.py"] and where["core/fmt.py"] < where["api/admin.py"]
    assert where["tests/test_routes.py"] == where["api/routes.py"], "a test goes with the code it tests"
    assert where["api/settings.yaml"] == min(where["api/routes.py"], where["api/admin.py"])
    for i, part in enumerate(p["parts"]):
        assert all(c["part"] - 1 < i for c in part["needs"]), "a part needs only earlier parts"
    needs = [c for part in p["parts"] for c in part["needs"]]
    assert {(c["caller"], c["method"], c["why"]) for c in needs} >= {("read_many", "get_many", "new")} or \
        where["core/store.py"] == where["api/routes.py"]
    text = split.plan_text(model, p, "abc123", "def4567890ab")
    assert "To build the parts (prmap runs none of this):" in text
    assert "git switch -c split-1 abc123" in text


def test_a_small_change_is_not_split(tmp_path):
    root, model, changes = _layered(tmp_path)
    p = split.plan(model, changes, size=10_000)
    assert len(p["parts"]) == 1
    assert "fit in one part" in split.plan_text(model, p, "a", "b" * 12)


def test_files_that_need_each_other_stay_together(tmp_path):
    base = {"a.py": "def fa():\n    return 1\n", "b.py": "def fb():\n    return 1\n"}
    head = {"a.py": "from b import new_b\n\n\ndef fa():\n    return 1\n\n\ndef new_a():\n" + "".join(
                f"    x{i} = {i}\n" for i in range(20)) + "    return new_b()\n",
            "b.py": "from a import new_a\n\n\ndef fb():\n    return 1\n\n\ndef new_b():\n" + "".join(
                f"    y{i} = {i}\n" for i in range(20)) + "    return 1\n\n\ndef again():\n    return new_a()\n"}
    root = make_repo(tmp_path / "r", base, head)
    with contextlib.redirect_stderr(io.StringIO()):
        model = run(root)
    p = split.plan(model, gitio.changed_files(root, "main", "feature"), size=10)
    assert p["kept_together"] == [["a.py", "b.py"]]
    assert len(p["parts"]) == 1


def test_the_cli_commands_are_listed(capsys):
    out = subprocess.run([sys.executable, "-m", "prmap", "--help"], capture_output=True, text=True).stdout
    assert "prmap self-check" in out and "prmap split" in out


def test_an_agent_runs_both_over_mcp(branch, tmp_path):
    from prmap import mcp
    s = mcp.Server(cwd=branch)
    names = {t["name"] for t in mcp.handle(s, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert {"self_check", "split_plan"} <= names
    with contextlib.redirect_stderr(io.StringIO()):
        reply = mcp.handle(s, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                               "params": {"name": "self_check", "arguments": {"base": "main"}}})["result"]
        assert not reply["isError"], reply
        assert "BREAKS (1)" in reply["content"][0]["text"]
        # The check loaded the change: the other tools now answer about it.
        callers = s.call("callers", {"method": "load_user"})
        assert "app/views.py:5" in callers
        plan = s.call("split_plan", {"size": 10})
    assert plan.startswith("prmap split:")
