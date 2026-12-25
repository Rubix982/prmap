"""Go and Python: functions reached without a plain call (passed, stored, returned, applied as a decorator, read
as a property), and names that look like a function of the repo but are not. Each case is one function in one
small repo, so a missing or false link names the pattern that broke."""

import re

import pytest
from conftest import make_repo, run


def _links(tmp_path, files: dict, changed: dict, user: str) -> dict:
    """caller in `user` -> the changed methods it is linked to, with "?" on those that are only likely."""
    m = run(make_repo(tmp_path / "r", files, dict(files, **changed)))
    out: dict = {}
    for b in m["boxes"]:
        for c in b["callers"]:
            if c["path"] == user:
                out.setdefault(c["name"].split(".")[-1], set()).add(b["qual"] + ("" if c["confidence"] == "sure" else "?"))
    return out


GO_LIB = """package app

func target(x int) int { return x }

type Srv struct{ next func(int) int }

func (s *Srv) Handle(x int) int { return x }

type nodes []*Srv

func (n nodes) Find(x int) int { return x }

func pick[T any](x int) int { return x }

type Level int

const High Level = 1

func (l Level) Name(x int) int { return x }
"""
GO_CASES = {  # a function body (or a whole declaration, with its name as NAME) -> what it reaches
    "passed": ("reg(target)", "target"),
    "in_parentheses": ("reg((target))", "target"),
    "method_of_local": ("s := &Srv{}; reg(s.Handle)", "Srv.Handle"),
    "method_of_package_var": ("reg(def.Handle)", "Srv.Handle"),
    "method_expression": ("f := (*Srv).Handle; _ = f", "Srv.Handle"),
    "method_of_embedded": ("var w Wrap; reg(w.Handle)", "Srv.Handle"),
    "struct_field": ("_ = Opts{Fn: target}", "target"),
    "struct_field_method": ("var s *Srv; _ = Opts{Fn: s.Handle}", "Srv.Handle"),
    "map_value": ('_ = map[string]func(int) int{"a": target}', "target"),
    "slice_element": ("_ = []func(int) int{target}", "target"),
    "assigned": ("f := target; f(1)", "target"),
    "assigned_to_field": ("s := &Srv{}; s.next = target", "target"),
    "declared": ("var f func(int) int = target; f(1)", "target"),
    "converted": ("_ = HF(target)", "target"),
    "sent": ("c := make(chan func(int) int); c <- target", "target"),
    "generic_call": ("pick[string](1)", "pick"),
    "generic_call_two_arguments": ("pick2[string](1, 2)", "pick2"),
    "passed_to_generic": ("gen[string](target)", "target"),
    "through_embedded_field": ("var w Wrap; w.Srv.Handle(1)", "Srv.Handle"),
    "array_of_named_slice": ("var t tree; ns := t.kids[0]; ns.Find(1)", "nodes.Find"),
    "typed_constant": ("High.Name(1)", "Level.Name"),
    "outer_name_kept_in_closure": ("s := &Srv{}; each(func(s *Other) { _ = s }); s.Handle(1)", "Srv.Handle"),
    "made_with_new": ("s := new(Srv); s.Handle(1)", "Srv.Handle"),
    "received": ("c := make(chan *Srv); s := <-c; s.Handle(1)", "Srv.Handle"),
    "ranged_channel": ("c := make(chan *Srv); for s := range c { s.Handle(1) }", "Srv.Handle"),
    "type_switch": ("var a any; switch s := a.(type) { case *Srv: s.Handle(1); case *Other: _ = s }", "Srv.Handle"),
    # not the repo's function
    "closure_parameter_shadows": ("s := &Srv{}; _ = s; each(func(s *Other) { s.Handle(1) })", None),
    "field_with_the_same_name": ("_ = Opts2{target: 1}", None),
    "local_with_the_same_name": ("target := 1; use(target)", None),
    "library_type": ("var s lib.Srv; s.Handle(1)", None),
    "variable_named_like_a_type": ("srv := lib.New(); srv.Run(1)", None),
}
GO_REST = """package app

import "other.org/lib"

type Opts struct{ Fn func(int) int }
type Opts2 struct{ target int }
type HF func(int) int
type Wrap struct{ *Srv }
type Other struct{}
type tree struct{ kids [High + 1]nodes }
type srv struct{}

func (s *srv) Run(x int) int { return x }

var def = &Srv{}

func reg(f func(int) int)              {}
func use(x int)                        {}
func each(f func(*Other))              {}
func gen[T any](f func(int) int)       {}
func pick2[T any](x, y int) int { return x }

var PackageTable = map[string]func(int) int{"a": target}

func Returned() func(int) int { return target }

func (s *Srv) OwnMethod() func(int) int { return s.Handle }
"""


def _go_name(k):
    return "".join(p.capitalize() for p in k.split("_"))


@pytest.fixture(scope="module")
def go_links(tmp_path_factory):
    src = GO_REST + "".join(f"\nfunc {_go_name(k)}() {{ {body} }}\n" for k, (body, _) in GO_CASES.items())
    files = {"go.mod": "module ex.com/m\n", "app/lib.go": GO_LIB, "app/user.go": src}
    changed = {"app/lib.go": GO_LIB.replace("return x", "_ = 1; return x"),
               "app/user.go": src.replace("func pick2[T any](x, y int) int { return x }", "func pick2[T any](x, y int) int { return y }")
                                 .replace("Run(x int) int { return x }", "Run(x int) int { return 0 }")}
    return _links(tmp_path_factory.mktemp("go"), files, changed, "app/user.go")


@pytest.mark.parametrize("case", GO_CASES)
def test_go(go_links, case):
    want = GO_CASES[case][1]
    assert go_links.get(_go_name(case), set()) == ({want} if want else set())


def test_go_outside_function_bodies(go_links):
    assert go_links["Returned"] == {"target"} and go_links["OwnMethod"] == {"Srv.Handle"}
    assert go_links["(top level)"] == {"target"}


PY_LIB = """
class Srv:
    def __init__(self):
        pass

    def handle(self, x=1):
        return x

    @property
    def size(self):
        return 1

    @size.setter
    def size(self, v):
        print(v)

    @property
    def peer(self) -> "Srv":
        return self

    @staticmethod
    def stat(x=1):
        return x

    def __enter__(self):
        return self

    def copy(self) -> "Srv":
        return self


class Other:
    def handle(self, x=1):
        return 0

    @property
    def size(self):
        return 2


def target(x=1):
    return x


def deco(fn):
    return fn


def open(path):
    return path
"""
PY_CASES = {
    "passed": ("reg(target)", "target"),
    "passed_by_keyword": ("reg(key=target)", "target"),
    "module_attribute": ("reg(lib.target)", "target"),
    "dotted_module": ("pkg.sub.deep(1)", "deep"),
    "dotted_module_value": ("reg(pkg.sub.deep)", "deep"),
    "method_of_local": ("s = Srv()\n    reg(s.handle)", "Srv.handle"),
    "static_method": ("reg(Srv.stat)", "Srv.stat"),
    "dict_value": ("return {'a': target}", "target"),
    "list_element": ("return [target]", "target"),
    "tuple_element": ("return target, 1", "target"),
    "assigned": ("f = target\n    f()", "target"),
    "returned": ("return target", "target"),
    "conditional": ("f = target if flag else None\n    f()", "target"),
    "or_default": ("f = flag or target\n    f()", "target"),
    "attribute_of_function": ("target.delay(1)", "target"),
    "property_read": ("s = Srv()\n    return s.size", "Srv.size"),
    "property_written": ("s = Srv()\n    s.size = 3", "Srv.size #2"),
    "through_a_property": ("s = Srv()\n    s.peer.handle()", "Srv.handle"),
    "with_block": ("with Srv() as s:\n        s.handle()", "Srv.handle"),
    "walrus": ("if (s := Srv()):\n        s.handle()", "Srv.handle"),
    "set_again_to_the_same_type": ("s = make()\n    s = s.copy()\n    s.handle()", "Srv.handle"),
    "one_side_none": ("s = make() if flag else None\n    s.handle()", "Srv.handle"),
    "isinstance_check": ("if isinstance(flag, Srv) and flag:\n        flag.handle()", "Srv.handle"),
    "import_after_a_comment": ("commented()", "commented"),
    "class_inside_a_function": ("class Mine(Srv):\n        pass\n    Mine().handle()", "Srv.handle"),
    "class_inside_a_function_overrides": ("class Own(Srv):\n        def handle(self):\n            pass\n    Own().handle()", None),
    # not the repo's function
    "builtin_with_the_same_name": ("open('x')", None),
    "library_type": ("s = requests.Srv()\n    s.handle()", None),
    "standard_library_module": ("json.dumps(1)", None),
    "inner_parameter_shadows": ("s = Srv()\n    def inner(s: list):\n        s.handle()", None),
    "parameter_named_like_a_module": ("helper.go()", "go?"),  # a guess by name, not certain
}
PY_HEAD = """import json
import lib
import pkg.sub
import requests
from lib import Srv, deco, target
from pkg.sub import (  # noqa
    commented,  # the first name after a comment
    shown,
)

TABLE = {'a': target}
alias = target


def make() -> Srv:
    return Srv()


@deco
def decorated():
    pass


@lib.deco
def decorated_by_attribute():
    pass


def default_value(cb=target):
    pass


class Child(Srv):
    def own_method(self):
        reg(self.handle)

    def own_property(self):
        return self.size


class Late:
    def connect(self):
        self.srv = Srv()

    def field_set_outside_init(self):
        self.srv.handle()
"""
PY_FIXED = {"decorated": "deco", "decorated_by_attribute": "deco", "default_value": "target", "alias": "target",
            "own_method": "Srv.handle", "own_property": "Srv.size", "field_set_outside_init": "Srv.handle",
            "(top level)": "target"}
PY_SUB = "def deep(x):\n    return x\n\n\ndef commented():\n    return 1\n\n\ndef shown():\n    return 1\n"


@pytest.fixture(scope="module")
def py_links(tmp_path_factory):
    src = PY_HEAD + "".join(f"\n\ndef {k}({'helper' if 'like_a_module' in k else 'flag=0'}):\n    {body}\n"
                            for k, (body, _) in PY_CASES.items())
    own_json = "def dumps(x):\n    return x\n"
    helper = "def go():\n    return 1\n"
    files = {"lib.py": PY_LIB, "pkg/__init__.py": "", "pkg/sub.py": PY_SUB, "pkg/json/__init__.py": own_json,
             "helper.py": helper, "user.py": src}

    def edit(text):
        return re.sub(r"^( +)(return|print|pass)", r"\1assert True\n\1\2", text, flags=re.M)
    changed = {p: edit(files[p]) for p in ("lib.py", "pkg/sub.py", "pkg/json/__init__.py", "helper.py")}
    got = _links(tmp_path_factory.mktemp("py"), files, changed, "user.py")
    # Making a Srv is right too, but not what these cases are about.
    return {k: v - {"Srv.__init__", "Srv.copy", "Srv.peer", "Srv.__enter__"} for k, v in got.items()}


@pytest.mark.parametrize("case", PY_CASES)
def test_python(py_links, case):
    want = PY_CASES[case][1]
    assert py_links.get(case, set()) == ({want} if want else set())


@pytest.mark.parametrize("name", PY_FIXED)
def test_python_outside_function_bodies(py_links, name):
    assert py_links.get(name) == {PY_FIXED[name]}


def test_go_module_path_with_a_version_and_same_named_types_in_two_packages(tmp_path):
    # chi's own tests: r := chi.NewRouter(), module github.com/go-chi/chi/v5. caddy: caddyconfig.Adapter is an
    # interface and caddyfile.Adapter one struct among several that implement it.
    lib = ("package chi\n\ntype Mux struct{}\n\nfunc NewRouter() *Mux { return &Mux{} }\n\n"
           "func (m *Mux) Get(p string) {}\n")
    adapter = "package file\n\ntype Adapter struct{}\n\nfunc (a Adapter) Adapt(x int) {}\n"
    files = {"go.mod": "module github.com/go-chi/chi/v5\n", "mux.go": lib, "file/a.go": adapter,
             "json/a.go": adapter.replace("package file", "package json").replace("Adapter", "JSON"),
             "conf/conf.go": "package conf\n\ntype Adapter interface{ Adapt(x int) }\n\n"
                             "func Pick() Adapter { return nil }\n",
             "use/use.go": 'package use\n\nimport (\n\t"github.com/go-chi/chi/v5"\n\t"github.com/go-chi/chi/v5/conf"\n)\n\n'
                           'func Routes() { r := chi.NewRouter(); r.Get("/") }\n\n'
                           "func Load() { a := conf.Pick(); a.Adapt(1) }\n"}
    changed = {"mux.go": lib.replace("(p string) {}", "(p string) { _ = p }"),
               "file/a.go": adapter.replace("(x int) {}", "(x int) { _ = x }")}
    got = _links(tmp_path, files, changed, "use/use.go")
    assert got["Routes"] == {"Mux.Get"}
    assert got["Load"] == {"Adapter.Adapt?"}  # may land there, not certain to


def test_python_overload_stubs_give_way_to_the_function(tmp_path):
    lib = ("from typing import overload\n\n\n@overload\ndef f(x: int) -> int: ...\n@overload\ndef f(x: str) -> str: ...\n"
           "def f(x):\n    return x\n")
    files = {"lib.py": lib, "user.py": "from lib import f\n\n\ndef use():\n    f(1)\n"}
    got = _links(tmp_path, files, {"lib.py": lib.replace("return x", "return x or 0")}, "user.py")
    assert got == {"use": {"f #3"}}


def test_a_value_is_marked_as_passed_and_a_property_as_called(tmp_path):
    lib = "def job():\n    return 1\n\n\nclass A:\n    @property\n    def size(self):\n        return 1\n"
    files = {"lib.py": lib, "user.py": "from lib import A, job\n\n\ndef use(a: A):\n    start(job)\n    return a.size\n"}
    m = run(make_repo(tmp_path / "r", files, dict(files, **{"lib.py": lib.replace("return 1", "return 2")})))
    assert {b["qual"]: b["callers"][0]["ref"] for b in m["boxes"] if b["callers"]} == {"job": True, "A.size": False}
