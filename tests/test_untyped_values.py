"""Values whose type is not written where they are used: static properties, fields set from parameters,
loop variables, module variables, delegate results and generic T. Each test has two classes with a
method of the same name, so a link found by name alone would be a guess; the type picks one for sure."""

from conftest import make_repo, run


def _callers(m, qual):
    b = next(b for b in m["boxes"] if b["qual"] == qual)
    return sorted((c["name"], c["confidence"]) for c in b["callers"])


def _bump(text: str, old: str, new: str) -> str:
    assert old in text
    return text.replace(old, new)


def test_csharp_static_property_and_library_singleton(tmp_path):
    lib = ("class Pipe {\n    public static Pipe Empty { get; } = new();\n"
           "    public void Run(int x) { }\n"
           "    public void Exec(Func<CancellationToken, ValueTask> cb, CancellationToken t) { }\n"
           "    public void Exec(Func<Context, ValueTask> cb, Context c) { }\n}\n"
           "class Cache {\n    public void Run(int x) { }\n}\n")
    base = {"src/Pipe.cs": lib,
            "src/Use.cs": "class Use {\n    void A() { var p = Pipe.Empty; p.Run(1); }\n"
                          "    void B() { Pipe.Empty.Run(2); }\n"
                          "    void C() { Pipe.Empty.Exec(async t => { }, CancellationToken.None); }\n}\n"}
    head = dict(base, **{"src/Pipe.cs": lib.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Run") == [("Use.A", "sure"), ("Use.B", "sure")]
    assert _callers(m, "Cache.Run") == []
    # CancellationToken.None is a CancellationToken: the token overload, for sure.
    assert _callers(m, "Pipe.Exec") == [("Use.C", "sure")]
    assert _callers(m, "Pipe.Exec #2") == []


def test_python_field_set_from_a_typed_parameter(tmp_path):
    # flask: AppContext.__init__(self, app: Flask) does self.app = app; pop() calls self.app.teardown().
    lib = ("class App:\n    def teardown(self, exc):\n        return exc\n\n\n"
           "class Blueprint:\n    def teardown(self, exc):\n        return exc\n")
    base = {"lib.py": lib,
            "ctx.py": "from lib import App\n\n\nclass Ctx:\n    def __init__(self, app: App):\n        self.app = app\n\n"
                      "    def pop(self, exc):\n        self.app.teardown(exc)\n"}
    head = dict(base, **{"lib.py": lib.replace("return exc", "return None")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "App.teardown") == [("Ctx.pop", "sure")]
    assert _callers(m, "Blueprint.teardown") == []


def test_loop_variables_take_the_collection_item_type(tmp_path):
    py = ("class Conn:\n    def send(self, r):\n        return r\n\n\nclass Pool:\n    def send(self, r):\n        return r\n")
    ts = "export class Link { send(r: number) { return r } }\nexport class Hub { send(r: number) { return r } }\n"
    go = ("package net\ntype Conn struct{}\ntype Pool struct{}\n"
          "func (c *Conn) Send(r int) {}\nfunc (p *Pool) Send(r int) {}\n")
    base = {"go.mod": "module ex.com/m\n",
            "py/net.py": py,
            "py/use.py": "from net import Conn\n\n\nclass Many:\n    def __init__(self):\n        self.conns: list[Conn] = []\n\n"
                         "    def flush(self):\n        for c in self.conns:\n            c.send(1)\n\n"
                         "    def first(self):\n        return [c.send(2) for c in self.conns]\n",
            "web/net.ts": ts,
            "web/use.ts": "import { Link } from './net'\nexport function flush(links: Link[]) {\n  for (const c of links) { c.send(1) }\n}\n",
            "net/net.go": go,
            "app/app.go": "package app\nimport \"ex.com/m/net\"\nfunc Flush(conns []*net.Conn) {\n\tfor _, c := range conns {\n\t\tc.Send(1)\n\t}\n}\n"}
    head = dict(base, **{"py/net.py": py.replace("return r", "return None"),
                         "web/net.ts": ts.replace("return r", "return r + 1"),
                         "net/net.go": go.replace("{}\n", "{ _ = r }\n").replace("struct{ _ = r }", "struct{}")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Conn.send") == [("Many.first", "sure"), ("Many.flush", "sure")]
    assert _callers(m, "Pool.send") == []
    assert _callers(m, "Link.send") == [("flush", "sure")]
    assert _callers(m, "Hub.send") == []
    assert _callers(m, "Conn.Send") == [("Flush", "sure")]
    assert _callers(m, "Pool.Send") == []


def test_module_level_variables_are_typed_where_they_are_used(tmp_path):
    lib = ("class RateLimiter:\n    def allow(self, key):\n        return True\n\n\n"
           "class Bucket:\n    def allow(self, key):\n        return True\n")
    base = {"shop/limits.py": lib,
            "shop/config.py": "from shop.limits import RateLimiter\n\nLIMITER = RateLimiter()\n",
            "shop/api.py": "from shop.config import LIMITER\n\n\ndef checkout(key):\n    return LIMITER.allow(key)\n",
            "shop/admin.py": "from shop import config\n\n\ndef refund(key):\n    return config.LIMITER.allow(key)\n"}
    head = dict(base, **{"shop/limits.py": lib.replace("return True", "return key is not None")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "RateLimiter.allow") == [("checkout", "sure"), ("refund", "sure")]
    assert _callers(m, "Bucket.allow") == []


def test_go_package_variable_in_another_file(tmp_path):
    src = ("package srv\ntype Client struct{}\ntype Other struct{}\n"
           "func (c *Client) Do(x int) {}\nfunc (o *Other) Do(x int) {}\n")
    base = {"go.mod": "module ex.com/m\n", "srv/types.go": src,
            "srv/default.go": "package srv\nvar Default = &Client{}\n",
            "srv/use.go": "package srv\nfunc Run() {\n\tDefault.Do(1)\n}\n"}
    head = dict(base, **{"srv/types.go": src.replace("x int) {}", "x int) { _ = x }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Client.Do") == [("Run", "sure")]
    assert _callers(m, "Other.Do") == []


def test_calling_a_delegate_gives_its_return_type(tmp_path):
    py_lib = ("class Repo:\n    def save(self, x):\n        return x\n\n\nclass Cache:\n    def save(self, x):\n        return x\n\n\n"
              "def callback(x):\n    return x\n")
    cs_lib = ("class Repo {\n    public void Save(int x) { }\n}\nclass Cache {\n    public void Save(int x) { }\n}\n"
              "public delegate Repo RepoFactory();\n")
    base = {"lib.py": py_lib,
            "use.py": "from typing import Callable\nfrom lib import Repo\n\n\n"
                      "def run(factory: Callable[[], Repo], callback):\n    factory().save(1)\n    callback(2)\n",
            "src/Lib.cs": cs_lib,
            "src/Use.cs": "class Use {\n    void A(Func<Repo> make) { make().Save(1); }\n"
                          "    void B(RepoFactory make) { make().Save(2); }\n}\n"}
    head = dict(base, **{"lib.py": py_lib.replace("return x", "return None"),
                         "src/Lib.cs": cs_lib.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("run", "sure")]
    assert _callers(m, "Cache.save") == []
    # `callback` is run's own parameter: calling it does not call lib.callback.
    assert _callers(m, "callback") == []
    assert _callers(m, "Repo.Save") == [("Use.A", "sure"), ("Use.B", "sure")]
    assert _callers(m, "Cache.Save") == []


def test_generic_return_filled_in_from_the_call(tmp_path):
    py_lib = ("from typing import TypeVar\n\nT = TypeVar('T')\n\n\nclass Repo:\n    def save(self, x):\n        return x\n\n\n"
              "class Cache:\n    def save(self, x):\n        return x\n\n\n"
              "class Container:\n    def get(self, cls: type[T]) -> T:\n        return cls()\n")
    java = ("class Store { void save(int x) { } }\nclass Memo { void save(int x) { } }\n"
            "class Box<T> { T value; T get() { return value; } }\n"
            "class Di { <T> T make(Class<T> c) { return null; } }\n")
    cs = ("class Repo {\n    public void Save(int x) { }\n}\nclass Cache {\n    public void Save(int x) { }\n}\n"
          "class Sp {\n    public T Resolve<T>() { return default; }\n}\n")
    base = {"lib.py": py_lib,
            "use.py": "from lib import Container, Repo\n\n\ndef run(c: Container):\n    c.get(Repo).save(1)\n",
            "src/Lib.java": java,
            "src/Use.java": "class Use {\n    void a(Box<Store> b) { b.get().save(1); }\n"
                            "    void b(Di di) { di.make(Store.class).save(2); }\n}\n",
            "cs/Lib.cs": cs,
            "cs/Use.cs": "class UseCs {\n    void A(Sp sp) { sp.Resolve<Repo>().Save(1); }\n}\n"}
    head = dict(base, **{"lib.py": py_lib.replace("return x", "return None"),
                         "src/Lib.java": java.replace("{ }", "{ log(); }"),
                         "cs/Lib.cs": cs.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("run", "sure")]
    assert _callers(m, "Cache.save") == []
    assert _callers(m, "Store.save") == [("Use.a", "sure"), ("Use.b", "sure")]
    assert _callers(m, "Memo.save") == []
    assert _callers(m, "Repo.Save") == [("UseCs.A", "sure")]
    assert _callers(m, "Cache.Save") == []


def test_rust_generic_struct_field_and_method(tmp_path):
    src = ("pub struct Repo;\npub struct Cache;\n"
           "impl Repo {\n    pub fn save(&self, x: u8) {}\n}\nimpl Cache {\n    pub fn save(&self, x: u8) {}\n}\n"
           "pub struct Holder<T> {\n    pub inner: T,\n}\n"
           "impl<T> Holder<T> {\n    pub fn get(&self) -> &T { &self.inner }\n}\n")
    base = {"Cargo.toml": "[package]\nname='x'\n", "src/lib.rs": src,
            "src/app.rs": "use crate::{Holder, Repo};\npub fn a(h: Holder<Repo>) { h.get().save(1); }\n"
                          "pub fn b(h: &Holder<Repo>) { h.inner.save(2); }\n"}
    head = dict(base, **{"src/lib.rs": src.replace("x: u8) {}", "x: u8) { let _ = x; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("a", "sure"), ("b", "sure")]
    assert _callers(m, "Cache.save") == []


def test_csharp_extension_methods_and_builder_chains(tmp_path):
    # Polly: new ResiliencePipelineBuilder().AddTimeout(...).Build() where AddTimeout is
    # `static TBuilder AddTimeout<TBuilder>(this TBuilder b, ...) where TBuilder : BuilderBase`.
    lib = ("class BuilderBase { }\nclass Builder : BuilderBase {\n    public Pipe Build() { return new Pipe(); }\n}\n"
           "class Pipe {\n    public void Run(int x) { }\n}\nclass Other {\n    public void Run(int x) { }\n}\n"
           "static class Ext {\n    public static TB AddTimeout<TB>(this TB b, int ms) where TB : BuilderBase { return b; }\n"
           "    public static void Check(this IServiceProvider sp) { }\n}\n")
    base = {"src/Lib.cs": lib,
            "src/Use.cs": "class Use {\n    IServiceProvider _sp;\n"
                          "    void A() { var pipe = new Builder().AddTimeout(5).Build(); pipe.Run(1); }\n"
                          "    void B() { _sp.Check(); }\n}\n"}
    head = dict(base, **{"src/Lib.cs": lib.replace("int x) { }", "int x) { Log(); }")
                         .replace("IServiceProvider sp) { }", "IServiceProvider sp) { Log(); }")
                         .replace("{ return b; }", "{ Log(); return b; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Run") == [("Use.A", "sure")]
    assert _callers(m, "Other.Run") == []
    assert _callers(m, "Ext.AddTimeout") == [("Use.A", "sure")]
    assert _callers(m, "Ext.Check") == [("Use.B", "sure")]


def test_inherited_methods_and_same_named_classes(tmp_path):
    lib = ("class Base:\n    def save(self, x):\n        return x\n\n\nclass Child(Base):\n    def other(self):\n        self.save(1)\n\n\n"
           "class Cache:\n    def save(self, x):\n        return x\n")
    base = {"lib.py": lib,
            "use.py": "from lib import Child\n\n\ndef run(c: Child):\n    c.save(2)\n"}
    head = dict(base, **{"lib.py": lib.replace("return x", "return None")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Base.save") == [("Child.other", "sure"), ("run", "sure")]
    assert _callers(m, "Cache.save") == []


def test_twin_classes_in_two_packages_stay_a_guess(tmp_path):
    # httpx keeps sync and async copies of each class; a test importing neither cannot be pinned.
    cls = "class Parser:\n    def reset(self):\n        return 1\n"
    base = {"src/a/parsers.py": cls, "src/b/parsers.py": cls,
            "tests/test_p.py": "def test_reset(p: Parser):\n    p.reset()\n"}
    head = dict(base, **{"src/a/parsers.py": cls.replace("1", "2"), "src/b/parsers.py": cls.replace("1", "2")})
    m = run(make_repo(tmp_path / "r", base, head))
    for b in m["boxes"]:
        if b["qual"] == "Parser.reset":
            assert [(c["name"], c["confidence"]) for c in b["callers"]] == [("test_reset", "likely")]


def test_a_variable_bound_to_its_own_method_does_not_loop(tmp_path):
    # `x = x.lower()`: the call's receiver is the call itself. Typing it must not recurse forever.
    lib = "class Repo:\n    def archive(self):\n        return 1\n"
    base = {"lib.py": lib, "use.py": "def run(x):\n    x = x.lower()\n    return x.archive()\n"}
    head = dict(base, **{"lib.py": lib.replace("return 1", "return 2")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.archive") == [("run", "likely")]


def test_a_half_filled_generic_still_names_its_class(tmp_path):
    # hono: basePath<SubPath>(path): Hono<E, S, MergePath<BasePath, SubPath>> is still a Hono.
    lib = ("export class App<E> {\n  base<P extends string>(p: P): App<P> { return new App() }\n"
           "  route(x: number) { return x }\n}\nexport class Other {\n  route(x: number) { return x }\n}\n")
    base = {"src/app.ts": lib,
            "src/use.ts": "import { App } from './app'\nexport function go() { return new App().base('/v1').route(1) }\n"}
    head = dict(base, **{"src/app.ts": lib.replace("return x }", "return x + 1 }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "App.route") == [("go", "sure")]
    assert _callers(m, "Other.route") == []


def test_a_module_qualified_constructor_picks_its_twin(tmp_path):
    # httpx: src/httpx and src/ahttpx both define HTTPParser; `p = httpx.HTTPParser(); p.reset()` is httpx's.
    cls = "class Parser:\n    def __init__(self):\n        self.n = 0\n\n    def reset(self):\n        return 1\n"
    base = {"src/a/__init__.py": "from .parsers import *\n", "src/a/parsers.py": cls,
            "src/b/__init__.py": "from .parsers import *\n", "src/b/parsers.py": cls,
            "tests/test_p.py": "import a\n\n\ndef test_reset():\n    p = a.Parser()\n    p.reset()\n"}
    head = dict(base, **{"src/a/parsers.py": cls.replace("return 1", "return 2"), "src/b/parsers.py": cls.replace("return 1", "return 2")})
    m = run(make_repo(tmp_path / "r", base, head))
    got = {b["path"]: [(c["name"], c["confidence"]) for c in b["callers"]] for b in m["boxes"] if b["qual"] == "Parser.reset"}
    assert got == {"src/a/parsers.py": [("test_reset", "sure")], "src/b/parsers.py": []}
