"""Calls through interfaces and base classes, lambda parameters typed by the call they go into,
library members, and the signature check's conversions and variance."""

from conftest import make_repo, run


def _callers(m, qual):
    b = next(b for b in m["boxes"] if b["qual"] == qual)
    return sorted((c["name"], c["confidence"], c.get("via")) for c in b["callers"])


def _verdicts(m, qual):
    b = next(b for b in m["boxes"] if b["qual"] == qual)
    return {c["name"]: (c["fit"], c["fit_reason"]) for c in b["callers"]}


# ---------------------------------------------------------------- interfaces and overrides

def test_a_call_through_an_interface_reaches_its_implementations(tmp_path):
    lib = ("interface IRepo {\n    void Save(int x);\n}\n"
           "class SqlRepo : IRepo {\n    public void Save(int x) { }\n}\n"
           "class Base {\n    public void Plain(int x) { }\n    public virtual void Hook(int x) { }\n}\n"
           "class Child : Base {\n    public new void Plain(int x) { }\n    public override void Hook(int x) { }\n}\n")
    base = {"src/Lib.cs": lib,
            "src/Use.cs": "class Use {\n    void A(IRepo r) { r.Save(1); }\n    void B(Base b) { b.Plain(1); b.Hook(2); }\n}\n"}
    head = dict(base, **{"src/Lib.cs": lib.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    # IRepo.Save has no body and one implementation, so the call can only run SqlRepo.Save: sure, labelled.
    assert _callers(m, "SqlRepo.Save") == [("Use.A", "sure", "IRepo.Save")]
    # C#: only virtual methods dispatch. `new void Plain` hides Base.Plain; it is not called through Base.
    assert _callers(m, "Child.Hook") == [("Use.B", "likely", "Base.Hook")]
    assert _callers(m, "Child.Plain") == []
    assert _callers(m, "Base.Plain") == [("Use.B", "sure", None)]


def test_two_implementations_are_a_guess_and_a_test_fake_does_not_count(tmp_path):
    lib = ("public interface Repo { void save(int x); }\n"
           "class SqlRepo implements Repo { public void save(int x) { } }\n"
           "interface Store { void put(int x); }\n"
           "class DiskStore implements Store { public void put(int x) { } }\n"
           "class CloudStore implements Store { public void put(int x) { } }\n")
    base = {"src/main/Lib.java": lib,
            "src/main/Use.java": "class Use {\n    void a(Repo r) { r.save(1); }\n    void b(Store s) { s.put(1); }\n}\n",
            "src/test/FakeRepo.java": "class FakeRepo implements Repo { public void save(int x) { } }\n"}
    head = dict(base, **{"src/main/Lib.java": lib.replace("{ } }", "{ log(); } }")})
    m = run(make_repo(tmp_path / "r", base, head))
    # The fake in the tests never runs in production: SqlRepo is still the only implementation.
    assert _callers(m, "SqlRepo.save") == [("Use.a", "sure", "Repo.save")]
    # Two implementations: either may run.
    assert _callers(m, "DiskStore.put") == [("Use.b", "likely", "Store.put")]
    assert _callers(m, "CloudStore.put") == [("Use.b", "likely", "Store.put")]


def test_overrides_in_java_python_typescript_and_rust(tmp_path):
    java = ("abstract class Shape { abstract double area(); }\n"
            "class Square extends Shape { double area() { return 1; } }\n")
    py = ("class Handler:\n    def handle(self, r):\n        raise NotImplementedError\n\n    def run(self, r):\n"
          "        return self.handle(r)\n\n\nclass Json(Handler):\n    def handle(self, r):\n        return r\n")
    ts = ("export interface Store { save(x: number): void }\n"
          "export class Db implements Store { save(x: number) { return x } }\n"
          "export function keep(s: Store) { s.save(1) }\n")
    rs = ("pub trait Store { fn save(&self, x: u8); }\npub struct Db;\n"
          "impl Store for Db {\n    fn save(&self, x: u8) {}\n}\n"
          "pub fn keep(s: &dyn Store) { s.save(1); }\n")
    base = {"src/Shape.java": java,
            "src/Use.java": "class Use { double total(Shape s) { return s.area(); } }\n",
            "py/h.py": py, "web/s.ts": ts, "Cargo.toml": "[package]\nname='x'\n", "src/lib.rs": rs}
    head = dict(base, **{"src/Shape.java": java.replace("return 1;", "return 2;"),
                         "py/h.py": py.replace("return r\n", "return [r]\n"),
                         "web/s.ts": ts.replace("return x }", "return x + 1 }"),
                         "src/lib.rs": rs.replace("x: u8) {}", "x: u8) { let _ = x; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Square.area") == [("Use.total", "sure", "Shape.area")]  # abstract, one subclass
    assert _callers(m, "Json.handle") == [("Handler.run", "likely", "Handler.handle")]
    db = [b for b in m["boxes"] if b["qual"] == "Db.save"]
    assert sorted((b["lang"], [(c["name"], c["confidence"], c["via"]) for c in b["callers"]]) for b in db) == [
        ("rust", [("keep", "likely", "Store")]), ("typescript", [("keep", "likely", "Store")])]


def test_twin_packages_dispatch_to_their_own_twin(tmp_path):
    # httpx: a sync and an async package, each with Transport and Connection(Transport).
    pool = ("class Transport:\n    def send(self, r):\n        raise NotImplementedError\n\n    def request(self, r):\n"
            "        return self.send(r)\n\n\nclass Connection(Transport):\n    def send(self, r):\n        return r\n")
    base = {"src/a/pool.py": pool, "src/b/pool.py": pool}
    head = {k: v.replace("return r\n", "return [r]\n") for k, v in base.items()}
    m = run(make_repo(tmp_path / "r", base, head))
    for b in m["boxes"]:
        if b["qual"] == "Connection.send":
            assert [(c["name"], c["path"]) for c in b["callers"]] == [("Transport.request", b["path"])]


# ---------------------------------------------------------------- lambda parameters and returns

CORE = ("class Ctx { }\nclass Outcome {\n"
        "    public static void From<T>(ValueTask<T> t, bool b) { }\n"
        "    public static void From(ValueTask t, bool b) { }\n}\n"
        "abstract class PipelineComponent {\n"
        "    public virtual void Core<TState>(Func<Ctx, TState, ValueTask> cb, Ctx c, TState s) { }\n}\n"
        "class Other {\n    public void Core<TState>(Func<Ctx, TState, ValueTask> cb, Ctx c, TState s) { }\n}\n")


def test_a_lambda_parameter_takes_the_type_of_the_argument_that_fills_it(tmp_path):
    # Polly: Component.ExecuteCore((context, state) => FromValueTask(state(context)), context, callback):
    # TState is callback's type, so state(context) gives a ValueTask, and the plain overload is the one.
    # Pipe is a partial class: Component is declared in another file, and used by its bare name.
    use = ("partial class Pipe {\n"
           "    void A(Func<Ctx, ValueTask> callback, Ctx context) {\n"
           "        Component.Core((context, state) => { Outcome.From(state(context), true); return default; }, context, callback);\n    }\n"
           "    void B(Func<Ctx, ValueTask<int>> callback, Ctx context) {\n"
           "        Component.Core((context, state) => { Outcome.From(state.cb(context), true); return default; }, context, (cb: callback, n: 1));\n    }\n}\n")
    base = {"src/Core.cs": CORE, "src/Pipe.cs": use,
            "src/Pipe.Props.cs": "partial class Pipe {\n    internal PipelineComponent Component { get; }\n}\n"}
    head = dict(base, **{"src/Core.cs": CORE.replace("bool b) { }", "bool b) { Log(); }").replace("TState s) { }", "TState s) { Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    # `Component` is the class's own property, declared in the other half of the partial class.
    assert _callers(m, "PipelineComponent.Core") == [("Pipe.A", "sure", None), ("Pipe.B", "sure", None)]
    assert _callers(m, "Other.Core") == []
    assert _callers(m, "Outcome.From #2") == [("Pipe.A", "sure", None)]
    assert _callers(m, "Outcome.From") == [("Pipe.B", "sure", None)]  # a tuple element: (cb: callback, n: 1)


def test_lambdas_in_library_collection_methods_and_callable_parameters(tmp_path):
    ts = ("export class Repo { save(x: number) { return x } }\nexport class Cache { save(x: number) { return x } }\n")
    py = ("from typing import Callable\n\n\nclass Repo:\n    def archive(self):\n        return 1\n\n\n"
          "class Cache:\n    def archive(self):\n        return 1\n\n\n"
          "def each(fn: Callable[[Repo], None]):\n    return fn\n")
    base = {"web/m.ts": ts, "web/u.ts": "import { Repo } from './m'\nexport function all(rs: Repo[]) { rs.forEach(r => r.save(1)) }\n",
            "py/m.py": py, "py/u.py": "from m import each\n\n\ndef go():\n    each(lambda r: r.archive())\n"}
    head = dict(base, **{"web/m.ts": ts.replace("return x }", "return x + 1 }"),
                         "py/m.py": py.replace("return 1", "return 2")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("all", "sure", None)]
    assert _callers(m, "Cache.save") == []
    assert _callers(m, "Repo.archive") == [("go", "sure", None)]
    assert _callers(m, "Cache.archive") == []


def test_method_groups_and_lambdas_returning_calls_pick_the_overload(tmp_path):
    cls = ("class Pipe {\n    public void Exec(Func<CancellationToken, ValueTask> cb, CancellationToken t) { }\n"
           "    public void Exec<TResult>(Func<CancellationToken, ValueTask<TResult>> cb, CancellationToken t) { }\n}\n")
    use = ("class Use {\n    static ValueTask Plain(CancellationToken ct) => default;\n"
           "    static ValueTask<int> Value(CancellationToken ct) => default;\n"
           "    void A(Pipe p, CancellationTokenSource cts) { p.Exec(Plain, cts.Token); }\n"
           "    void B(Pipe p, CancellationTokenSource cts) { p.Exec(ct => Value(ct), cts.Token); }\n"
           "    void C(Pipe p, CancellationTokenSource cts) { p.Exec(ct => { Before(); return Plain(ct); }, cts.Token); }\n"
           "    void D(Pipe p) { static ValueTask Local(CancellationToken ct) => default; p.Exec(Local, CancellationToken.None); }\n}\n")
    base = {"src/Pipe.cs": cls, "src/Use.cs": use}
    head = dict(base, **{"src/Pipe.cs": cls.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Exec") == [("Use.A", "sure", None), ("Use.C", "sure", None), ("Use.D", "sure", None)]
    assert _callers(m, "Pipe.Exec #2") == [("Use.B", "sure", None)]


def test_library_members_and_static_factories(tmp_path):
    cls = ("class Clock {\n    public void Wait(TimeSpan t) { }\n    public void Wait(int ms) { }\n"
           "    public void Stop(CancellationToken t) { }\n    public void Stop(Ctx c) { }\n}\nclass Ctx { }\n"
           "interface IRepo {\n    void Keep(int x);\n}\nclass Memo {\n    public void Keep(int x) { }\n}\n")
    use = ("class Use {\n    void A(Clock c) { c.Wait(TimeSpan.FromSeconds(1)); }\n"
           "    void B(Clock c, CancellationTokenSource cts) { c.Stop(cts.Token); }\n"
           "    void C(IServiceProvider sp) { sp.GetRequiredService<IRepo>().Keep(1); }\n}\n")
    base = {"src/Clock.cs": cls, "src/Use.cs": use}
    head = dict(base, **{"src/Clock.cs": cls.replace("{ }\n    public", "{ Log(); }\n    public")
                         .replace("t) { }\n}", "t) { Log(); }\n}").replace("void Keep(int x);", "void Keep(int x, int y = 0);")
                         .replace("Keep(int x) { }", "Keep(int x) { Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Clock.Wait") == [("Use.A", "sure", None)]
    assert _callers(m, "Clock.Stop") == [("Use.B", "sure", None)]
    assert _callers(m, "IRepo.Keep") == [("Use.C", "sure", None)]  # GetRequiredService<IRepo>() gives an IRepo
    assert _callers(m, "Memo.Keep") == []


# ---------------------------------------------------------------- conversions and variance

def test_signature_check_knows_implicit_conversions_and_decimal_literals(tmp_path):
    lib = ("class Money {\n    public static implicit operator Money(decimal d) => new Money();\n}\n"
           "class Rule {\n    public static implicit operator Money(Rule r) => new Money();\n}\n"
           "class Plan { }\n"
           "class Pay {\n    public void Charge(Money m) { }\n    public void Count(int n) { }\n}\n")
    use = ("class Use {\n    void A(Pay p) { p.Charge(10); }\n    void B(Pay p, Rule r) { p.Charge(r); }\n"
           "    void E(Pay p, Plan x) { p.Charge(x); }\n"
           "    void C(Pay p) { p.Count(1.5); }\n    void D(Pay p) { p.Count(2); }\n}\n")
    base = {"src/Lib.cs": lib, "src/Use.cs": use}
    head = dict(base, **{"src/Lib.cs": lib.replace("(Money m)", "(Money m, int n = 0)").replace("(int n)", "(int n, int k = 0)")})
    base["src/Lib.cs"] = lib.replace("(Money m)", "(object m)").replace("(int n)", "(double n)")  # every call fitted
    m = run(make_repo(tmp_path / "r", base, head))
    charge = _verdicts(m, "Pay.Charge")
    assert charge["Use.A"] == ("ok", "")  # implicit operator Money(decimal d)
    assert charge["Use.B"] == ("ok", "")  # implicit operator Money(Rule r)
    assert charge["Use.E"] == ("breaks", "passes a Plan as m, which takes Money")  # no conversion from Plan
    assert _verdicts(m, "Pay.Count") == {"Use.C": ("breaks", "passes a decimal number as n, which takes int"),
                                         "Use.D": ("ok", "")}


def test_signature_check_knows_variance(tmp_path):
    java = ("class Base { }\nclass Derived extends Base { }\n"
            "class Lib {\n    void all(List<Base> xs) { }\n    void read(List<? extends Base> xs) { }\n}\n")
    jus = ("class Use {\n    void a(Lib l, List<Derived> ds) { l.all(ds); }\n    void b(Lib l, List<Derived> ds) { l.read(ds); }\n}\n")
    cs = ("class CBase { }\nclass CDerived : CBase { }\n"
          "class CLib {\n    public void Each(IEnumerable<CBase> xs) { }\n    public void Fill(List<CBase> xs) { }\n}\n")
    cus = ("class CUse {\n    void A(CLib l, List<CDerived> ds) { l.Each(ds); }\n    void B(CLib l, List<CDerived> ds) { l.Fill(ds); }\n}\n")
    py = ("from typing import Sequence\n\n\nclass PBase:\n    pass\n\n\nclass PDerived(PBase):\n    pass\n\n\n"
          "def read(xs: Sequence[PBase]):\n    return xs\n\n\ndef fill(xs: list[PBase]):\n    return xs\n")
    pus = ("from lib import PDerived, fill, read\n\n\ndef a(ds: list[PDerived]):\n    return read(ds)\n\n\n"
           "def b(ds: list[PDerived]):\n    return fill(ds)\n")
    base = {"src/Lib.java": java, "src/Use.java": jus, "cs/Lib.cs": cs, "cs/Use.cs": cus, "py/lib.py": py, "py/use.py": pus}
    head = dict(base, **{"src/Lib.java": java.replace("xs) { }", "xs) { log(); }"),
                         "cs/Lib.cs": cs.replace("xs) { }", "xs, int n = 0) { }"),
                         "py/lib.py": py.replace("(xs: Sequence[PBase])", "(xs: Sequence[PBase], n: int = 0)")
                         .replace("(xs: list[PBase])", "(xs: list[PBase], n: int = 0)")})
    base["cs/Lib.cs"] = cs.replace("List<CBase> xs", "object xs")  # every call fitted before
    base["py/lib.py"] = py.replace("(xs: list[PBase])", "(xs)")
    m = run(make_repo(tmp_path / "r", base, head))
    assert _verdicts(m, "CLib.Each")["CUse.A"] == ("ok", "")  # IEnumerable<out T>: a List<CDerived> is one
    assert _verdicts(m, "CLib.Fill")["CUse.B"] == ("breaks", "passes a List<CDerived> as xs, which takes List<CBase>")
    assert _verdicts(m, "read")["a"] == ("ok", "")  # Sequence is read-only, so covariant
    assert _verdicts(m, "fill")["b"] == ("breaks", "passes a list[PDerived] as xs, which takes list[PBase]")


def test_untyped_arguments_cannot_fill_a_generic_and_library_tasks_are_known(tmp_path):
    # C# cannot infer TResult from `null!`, `default`, or a lambda that only throws, so only the plain
    # overload applies. Task.Delay gives a bare Task; HttpClient.GetAsync a Task<HttpResponseMessage>.
    cls = ("class Pipe {\n    public void Exec(Func<CancellationToken, ValueTask> cb, CancellationToken t) { }\n"
           "    public void Exec<TResult>(Func<CancellationToken, ValueTask<TResult>> cb, CancellationToken t) { }\n"
           "    public static void From(ValueTask v, bool b) { }\n    public static void From<T>(ValueTask<T> v, bool b) { }\n}\n")
    use = ("class Use {\n    void A(Pipe p) { p.Exec(null!, CancellationToken.None); }\n"
           "    void B(Pipe p) { p.Exec(ct => { throw new InvalidOperationException(); }, CancellationToken.None); }\n"
           "    void C(Pipe p) { p.Exec(async ct => await Task.Delay(1, ct), CancellationToken.None); }\n"
           "    void D(Pipe p, HttpClient client) { p.Exec(async ct => await client.GetAsync(\"u\", ct), CancellationToken.None); }\n"
           "    void E() { Pipe.From(default, true); }\n}\n")
    base = {"src/Pipe.cs": cls, "src/Use.cs": use}
    head = dict(base, **{"src/Pipe.cs": cls.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Exec") == [("Use.A", "sure", None), ("Use.B", "sure", None), ("Use.C", "sure", None)]
    assert _callers(m, "Pipe.Exec #2") == [("Use.D", "sure", None)]
    assert _callers(m, "Pipe.From") == [("Use.E", "sure", None)]
    assert _callers(m, "Pipe.From #2") == []


def test_tests_see_variables_of_their_describe_block_and_top_level_calls_are_typed(tmp_path):
    # hono: `let one: Hono` in a describe block, `one.route(...)` in each `it`; `app.route` at the top level.
    lib = "export class Hono { route(p: string) { return p } }\nexport class Other { route(p: string) { return p } }\n"
    test = ("import { Hono } from './hono'\nconst app = new Hono()\napp.route('/top')\n"
            "describe('grouped', () => {\n  let one: Hono\n  const two = new Hono()\n  two.route('/in-describe')\n"
            "  it('works', () => { one.route('/x') })\n})\n")
    base = {"src/hono.ts": lib, "src/hono.test.ts": test}
    head = dict(base, **{"src/hono.ts": lib.replace("return p }", "return p + '/' }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Hono.route") == [("(top level)", "sure", None), ("grouped › works", "sure", None)]
    assert _callers(m, "Other.route") == []


def test_super_calls_reach_the_parent_and_never_dispatch(tmp_path):
    ts = ("export class Base { route(p: string) { return p } }\n"
          "export class Child extends Base { route(p: string) { super.route(p); return p } }\n"
          "export class Other { route(p: string) { return p } }\n")
    java = ("class Reader2 { int read(int n) { return n; } }\n"
            "class Proxy extends java.io.FilterReader { int read(int n) { return super.read(n); } }\n"
            "class Bounded extends Reader2 { int read(int n) { return super.read(n) + 1; } }\n"
           "class Deeper extends Proxy { int read(int n) { return 9; } }\n")
    py = ("class Base:\n    def save(self, x):\n        return x\n\n\nclass Child(Base):\n    def save(self, x):\n"
          "        return super().save(x)\n\n\nclass Other:\n    def save(self, x):\n        return x\n")
    cs = ("class CBase {\n    public virtual void Run(int x) { }\n}\nclass CChild : CBase {\n"
          "    public override void Run(int x) { base.Run(x); }\n}\nclass COther {\n    public void Run(int x) { }\n}\n")
    base = {"web/a.ts": ts, "src/R.java": java, "py/a.py": py, "cs/A.cs": cs}
    head = {"web/a.ts": ts.replace("{ return p } }\nexport class Child", "{ return p + 1 } }\nexport class Child"),
            "src/R.java": java.replace("return n; }", "return n + 1; }").replace("return 9;", "return 10;"),
            "py/a.py": py.replace("        return x\n\n\nclass Child", "        return [x]\n\n\nclass Child"),
            "cs/A.cs": cs.replace("virtual void Run(int x) { }", "virtual void Run(int x) { Log(); }")}
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Base.route") == [("Child.route", "sure", None)]
    assert _callers(m, "Reader2.read") == [("Bounded.read", "sure", None)]  # Proxy's super is java.io's, not Reader2's
    assert _callers(m, "Deeper.read") == []  # nor a subclass's: super.read() never dispatches
    assert _callers(m, "Base.save") == [("Child.save", "sure", None)]
    assert _callers(m, "CBase.Run") == [("CChild.Run", "sure", None)]


def test_go_structs_implement_interfaces_by_their_methods(tmp_path):
    src = ("package store\nimport \"io\"\n"
           "type Store interface {\n\tSave(x int) error\n\tLoad() string\n\tio.Closer\n}\n"
           "type Db struct{}\ntype Cache struct{}\ntype Half struct{}\n"
           "func (d *Db) Save(x int) error { return nil }\nfunc (d *Db) Load() string { return \"\" }\nfunc (d *Db) Close() error { return nil }\n"
           "func (c *Cache) Save(x int) error { return nil }\nfunc (c *Cache) Load() string { return \"\" }\nfunc (c *Cache) Close() error { return nil }\n"
           "func (h *Half) Save(x int) error { return nil }\n"
           "func Keep(s Store) { s.Save(1) }\n")
    base = {"go.mod": "module ex.com/m\n", "store/store.go": src}
    head = dict(base, **{"store/store.go": src.replace("Save(x int) error { return nil }", "Save(x int) error { _ = x; return nil }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Db.Save") == [("Keep", "likely", "Store")]
    assert _callers(m, "Cache.Save") == [("Keep", "likely", "Store")]
    assert _callers(m, "Half.Save") == []  # no Load or Close: not a Store


def test_a_lambda_passed_to_a_local_function_takes_its_parameter_types(tmp_path):
    # Polly's tests: static async Task Check(Func<ResiliencePipeline, Task, ValueTask> run) { … },
    # then Check(static (s, t) => s.ExecuteAsync(...)).
    lib = ("class Pipe {\n    public ValueTask Exec(int x) { return default; }\n}\n"
           "class Other {\n    public ValueTask Exec(int x) { return default; }\n}\n")
    use = ("class T1 {\n    async Task A() {\n        await Check(static (s, t) => s.Exec(1));\n"
           "        static async Task Check(Func<Pipe, Task, ValueTask> run) { await run(null, null); }\n    }\n}\n")
    base = {"src/Lib.cs": lib, "src/T1.cs": use}
    head = dict(base, **{"src/Lib.cs": lib.replace("{ return default; }", "{ Log(); return default; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Exec") == [("T1.A", "sure", None)]
    assert _callers(m, "Other.Exec") == []


def test_java_functional_interfaces_type_lambdas_and_pick_overloads(tmp_path):
    lib = ("class Repo { void save(int x) { } }\nclass Memo { void save(int x) { } }\n"
           "class Pool {\n    void each(java.util.function.Consumer<Repo> f) { }\n"
           "    void submit(Runnable r) { }\n    <T> void submit(java.util.concurrent.Callable<T> c) { }\n}\n")
    use = ("class Use {\n    void a(Pool p) { p.each(r -> r.save(1)); }\n"
           "    void b(Pool p) { p.submit(() -> { work(); }); }\n"
           "    void c(Pool p) { p.submit(() -> { return 42; }); }\n}\n")
    base = {"src/Lib.java": lib, "src/Use.java": use}
    head = dict(base, **{"src/Lib.java": lib.replace("{ }", "{ log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("Use.a", "sure", None)]  # r is a Repo: Consumer<Repo>
    assert _callers(m, "Memo.save") == []
    assert _callers(m, "Pool.submit") == [("Use.b", "sure", None)]  # no return: a Runnable
    assert _callers(m, "Pool.submit #2") == [("Use.c", "sure", None)]  # returns a value: a Callable


def test_java_try_resources_enum_constants_and_anonymous_classes(tmp_path):
    lib = ("interface Policy { int read(int x); }\n"
           "enum Policies implements Policy {\n  DOUBLE { public int read(int x) { return x * 2; } },\n"
           "  SAME { public int read(int x) { return x; } };\n}\n"
           "class Bounded implements AutoCloseable {\n  int read(char[] b) { return 0; }\n  public void close() { }\n}\n"
           "class Other { int read(char[] b) { return 0; } }\n"
           "class Two {\n  int take(char[] b) { return 0; }\n  int take(java.nio.CharBuffer b) { return 1; }\n}\n"
           "interface Src {\n  int get(char[] b);\n  int get(java.nio.CharBuffer b);\n}\n"
           "class Impl implements Src {\n  public int get(char[] b) { return 0; }\n  public int get(java.nio.CharBuffer b) { return 1; }\n}\n"
           "class Adapters {\n  static final Policy NEG = new Policy() { public int read(int x) { return -x; } };\n}\n")
    use = ("class Use {\n  int a(Policy p) { return p.read(1); }\n"
           "  int b() throws Exception { try (var r = new Bounded()) { return r.read(new char[1]); } }\n"
           "  int c(Two t) { return t.take(new char[1]); }\n  int d() { return Policies.DOUBLE.read(2); }\n"
           "  int e(Src s) { return s.get(new char[1]); }\n}\n")
    base = {"src/Lib.java": lib, "src/Use.java": use}
    head = dict(base, **{"src/Lib.java": lib.replace("return x * 2;", "return x * 3;").replace(
        "int read(char[] b) { return 0; }\n  public", "int read(char[] b) { return 1; }\n  public").replace("return -x;", "return -x - 1;").replace("{ return 0; }\n  int take", "{ return 2; }\n  int take")
        .replace("public int get(char[] b) { return 0; }", "public int get(char[] b) { return 5; }")
        .replace("public int get(java.nio.CharBuffer b) { return 1; }", "public int get(java.nio.CharBuffer b) { return 6; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    # An enum constant's body: reached through the interface, or for sure by naming the constant.
    assert _callers(m, "Policies.DOUBLE.read") == [("Use.a", "likely", "Policy.read"), ("Use.d", "sure", None)]
    assert _callers(m, "Adapters.NEG.read") == [("Use.a", "likely", "Policy.read")]  # an anonymous class
    assert _callers(m, "Bounded.read") == [("Use.b", "sure", None)]  # declared in try (...)
    assert _callers(m, "Two.take") == [("Use.c", "sure", None)]  # new char[1] is a char[], not a CharBuffer
    # get(char[]) through Src reaches Impl's get(char[]), not its get(CharBuffer): an override has the same types.
    assert _callers(m, "Impl.get") == [("Use.e", "sure", "Src.get")]  # Src's only implementation
    assert _callers(m, "Impl.get #2") == []
