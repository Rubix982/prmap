"""When prmap says nothing calls a new method (unused.py): only when nothing shows another way it is used."""

import pytest
from conftest import make_repo, run

from prmap import unused
from prmap.selfcheck import findings


def _claimed(tmp_path, head, base=None):
    base = base or {"README.md": "x\n"}
    model = run(make_repo(tmp_path / "repo", base, {**base, **head}))
    return {b["qual"] for b in model["boxes"] if b.get("unused")}, model


def test_a_function_nothing_uses_is_claimed(tmp_path):
    got, model = _claimed(tmp_path, {"app.py": """
        def used():
            return 1


        def helper():
            return 2


        print(used())
    """})
    assert got == {"helper"}
    assert [f["text"] for f in findings(model)["look"] if f["kind"] == "unused"] == [
        "helper is new and nothing in this repository calls it yet (app.py:5)"]


@pytest.mark.parametrize("name, head", [
    ("looked up by key", {"a.ts": """
        const SORTS: Record<string, (o: any) => number> = { money: (o) => o.total, year: (o) => o.year }
        export function sort(rows: any[], key: string) { return rows.map((r) => SORTS[key](r)) }
        sort([], "money")
     """}),
    ("handed to what calls it", {"a.ts": """
        declare function byKey(f: (x: any) => string): void
        byKey((x) => x.name)
     """}),
    ("a named function looked up by key", {"a.py": """
        def by_money(x):
            return x


        SORTS = {"money": by_money}
        print(SORTS["money"](1))
     """}),
    ("a named function handed on", {"a.py": """
        from framework import run


        def by_money(x):
            return x


        run(by_money)
     """}),
    ("imported under another name", {"a.py": "def helper():\n    return 1\n",
                                     "b.py": "from a import helper as h\nfrom c import run\nrun(h)\n"}),
    ("exported under another name", {"a.ts": "function helper() { return 1 }\nexport { helper as h }\n",
                                     "b.ts": 'import { h } from "./a"\nimport { run } from "c"\nrun(h)\n'}),
    ("a default export imported under another name", {"a.ts": "export default function helper() { return 1 }\n",
                                     "b.ts": 'import h from "./a"\nimport { run } from "c"\nrun(h)\n'}),
    ("used on the line of an import", {"a.py": "def helper():\n    return 1\n",
                                       "b.py": "from c import run; import a; run(a.helper)\n"}),
    ("a hook pytest finds by its name", {"plugin.py": "def pytest_sessionstart(session):\n    return 1\n"}),
    ("registered by a decorator", {"a.py": """
        from framework import on


        @on("start")
        def begin():
            return 1
     """}),
    ("named in a string", {"a.py": """
        import app


        def run_report():
            return 1


        getattr(app, "run_report")()
     """}),
    ("named in configuration", {"a.py": "def run_report():\n    return 1\n", "setup.cfg": "[jobs]\nnightly = a:run_report\n"}),
    ("run by Rust's test runner", {"src/lib.rs": "#[cfg(test)]\nmod tests {\n    // A case.\n    #[test]\n    fn adds() {}\n}\n"}),
    ("in a Rust trait's impl", {"src/lib.rs": "struct A;\nimpl Draw for A {\n    fn paint(&self) {}\n}\n"}),
    ("a helper in a test file", {"tests/test_a.py": "def helper():\n    return 1\n"}),
    ("run when a Go package loads", {"a.go": "package a\n\nfunc init() {}\n"}),
    ("middleware, found by its shape", {"A.cs": "public class Log {\n  public Task Invoke(HttpContext c) { return null; }\n}\n"}),
    ("a property", {"a.js": "class A { get size() { return 1 } }\nnew A()\n"}),
    ("asked for by an interface", {"A.java": "interface A {\n    int size();\n}\n"}),
    ("an override in C#", {"A.cs": "class A {\n  public override void Draw() { }\n}\n"}),
    ("an override in Java", {"A.java": "class A extends B {\n    @Override\n    void draw() { }\n}\nclass B { }\n"}),
    ("named in a file with a line break in its name", {"a.py": "def helper():\n    return 1\n", "b\nc.cfg": "helper\n"}),
    ("a route in a class", {"a.ts": "import { Get } from 'x'\nexport class C {\n  @Get()\n  listAll() { return 1 }\n}\n"}),
    ("what makes a Go type a handler", {"a.go": "package a\n\ntype H struct{}\n\nfunc (h H) ServeHTTP() {}\n"}),
    ("called by a base class from elsewhere", {"a.py": """
        from http.server import BaseHTTPRequestHandler


        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                return 1


        print(Handler)
     """}),
])
def test_another_way_of_being_used_keeps_it_quiet(tmp_path, name, head):
    assert _claimed(tmp_path, head)[0] == set()


@pytest.mark.parametrize("head", [
    {"a.ts": "function Extra() { return 1 }\nexport {\n  Extra,\n}\n", "b.ts": 'import {\n  Extra,\n} from "./a"\n'},
    {"a.py": "def Extra():\n    return 1\n\n\n__all__ = [\n    'Extra',\n]\n", "b.py": "from a import (\n    Extra,\n)\n"},
    {"a.py": "def Extra():\n    return 1\n", "notes.md": "Extra does one thing.\n"},
])
def test_exports_imports_and_documentation_use_nothing(tmp_path, head):
    assert _claimed(tmp_path, head)[0] == {"Extra"}


@pytest.mark.parametrize("head, name", [
    ({"src/lib.rs": "#[inline]\nfn lonely() {}\n"}, "lonely"), ({"a.go": "package a\n\nfunc lonely() {}\n"}, "lonely"),
    ({"A.java": "class A {\n    private void lonely() { }\n}\n"}, "A.lonely"),
    ({"A.cs": "class A {\n    private void Lonely() { }\n}\n"}, "A.Lonely"),
    ({"a.js": "function lonely() { return 1 }\n"}, "lonely"), ({"a.js": "const lonely = () => 1\n"}, "lonely"),
    ({"a.js": "const a = 1\n// Says one.\nfunction lonely() { return a }\n"}, "lonely"),  # a comment is no decorator
    ({"a.ts": "import { Get } from 'x'\nexport class C {\n  @Get()\n  first() { return 1 }\n  lonely() { return 1 }\n}\n"}, "C.lonely"),
    ({"a.go": "package a\n\nfunc Lonely() {}\n"}, "Lonely"),
    ({"a.go": "package a\n\ntype H struct{}\n\nfunc (h H) lonely() {}\n"}, "H.lonely"),
])
def test_every_language_can_be_claimed(tmp_path, head, name):
    assert _claimed(tmp_path, head)[0] == {name}


def test_many_in_one_folder_are_one_line(tmp_path):
    parts = "".join(f"def part_{c}():\n    return 1\n\n\n" for c in "abcde")
    _, model = _claimed(tmp_path, {"ui/parts.py": parts, "lone.py": "def lone_one():\n    return 1\n"})
    said = [f["text"] for f in findings(model)["look"] if f["kind"] == "unused"]
    assert sorted(said) == ["lone_one is new and nothing in this repository calls it yet (lone.py:1)",
                            "ui has 5 new methods that nothing in this repository calls yet: part_a, part_b, part_c and 2 more"]


def test_nothing_is_claimed_when_the_search_is_cut_short(tmp_path, monkeypatch):
    monkeypatch.setattr(unused, "MAX_NAMES", 0)
    assert _claimed(tmp_path, {"app.py": "def helper():\n    return 2\n"})[0] == set()


def test_nothing_is_claimed_when_a_name_is_in_too_many_files(tmp_path, monkeypatch):
    head = {"app.py": "def helper():\n    return 2\n", "b.py": "from app import helper\n"}
    assert _claimed(tmp_path, head)[0] == {"helper"}
    monkeypatch.setattr(unused, "MAX_FILES", 1)
    assert _claimed(tmp_path / "again", head)[0] == set()


def test_the_time_limit_of_a_run_reaches_the_search(tmp_path, monkeypatch):
    git, given = unused.gitio.git, []
    monkeypatch.setattr(unused.gitio, "git", lambda repo, *a, **kw: ("fine" in kw and given.append(kw["timeout"])) or git(repo, *a, **kw))
    run(make_repo(tmp_path / "repo", {"a.py": "x = 1\n"}, {"a.py": "def helper():\n    return 2\n"}), time_limit=50)
    assert len(given) == 1 and 0 < given[0] < 50


@pytest.mark.parametrize("fails", ["grep", "show"])
def test_nothing_is_claimed_when_git_fails(tmp_path, monkeypatch, fails):
    git = unused.gitio.git

    def broken(repo, *args, **kw):
        if args[0] == fails and "fine" in kw or args[0] == fails == "show" and "timeout" in kw:
            raise unused.gitio.GitError("disk full")
        return git(repo, *args, **kw)
    monkeypatch.setattr(unused.gitio, "git", broken)
    assert _claimed(tmp_path, {"app.py": "def helper():\n    return 2\n"})[0] == set()


def test_the_search_keeps_to_the_time_limit_and_survives_a_huge_name(tmp_path):
    repo = make_repo(tmp_path / "repo", {"a.py": "x = 1\n"}, {"a.py": "x = 1\n\n\ndef helper():\n    return 2\n"})
    graph = {}
    run(repo, graph=graph)
    d = next(d for d in graph["defs"] if d.name == "helper")
    assert unused.mentioned(repo, "HEAD", [d]) == set()
    assert unused.mentioned(repo, "HEAD", [d], until=1.0) == {id(d)}
    with pytest.raises(unused.gitio.GitError, match="no answer in 0s"):
        unused.gitio.git(repo, "grep", "helper", timeout=0)
    d.name = "h" * 3_000_000
    assert unused.mentioned(repo, "HEAD", [d]) == {id(d)}
