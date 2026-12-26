"""Types the code writes down, used to pick the right definition and to check signatures."""

from conftest import make_repo, run

TWO_SAVES = "class Repo:\n    def save(self, x):\n        return x\n\n\nclass Cache:\n    def save(self, x):\n        return x\n"


def _callers(m, qual):
    b = next(b for b in m["boxes"] if b["qual"] == qual)
    return sorted((c["name"], c["confidence"]) for c in b["callers"])


def _changed(base: dict, edit) -> dict:
    return {k: edit(v) if k in edit.__dict__.get("files", base) else v for k, v in base.items()}


def test_a_chain_is_typed_by_what_the_first_call_returns(tmp_path):
    base = {"store.py": TWO_SAVES,
            "app.py": "from store import Repo\n\n\ndef get_repo() -> Repo:\n    return Repo()\n\n\n"
                      "def make_repo():\n    return Repo()\n\n\n"
                      "def a():\n    get_repo().save(1)\n\n\ndef b():\n    make_repo().save(2)\n\n\n"
                      "def c():\n    repo = get_repo()\n    repo.save(3)\n"}
    head = dict(base, **{"store.py": TWO_SAVES.replace("return x\n", "return x, 1\n")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("a", "sure"), ("b", "sure"), ("c", "sure")]
    assert _callers(m, "Cache.save") == []


def test_typescript_return_types_type_the_chain(tmp_path):
    cls = "export class Repo { save(x: number) { return x } }\nexport class Cache { save(x: number) { return x } }\n"
    base = {"src/store.ts": cls,
            "src/app.ts": "import { Repo } from './store'\nfunction getRepo(): Repo { return new Repo() }\n"
                          "export function go() { getRepo().save(1) }\n"}
    head = dict(base, **{"src/store.ts": cls.replace("return x", "return x + 1")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.save") == [("go", "sure")]
    assert _callers(m, "Cache.save") == []


def test_rust_new_returns_self_so_router_and_path_router_part(tmp_path):
    # axum: Router::new().nest_service(...) went to both Router and PathRouter.
    src = ("pub struct Router;\npub struct PathRouter;\n"
           "impl Router {\n    pub fn new() -> Self { Router }\n    pub fn nest_one(self, p: &str) -> Self { self }\n}\n"
           "impl PathRouter {\n    pub fn new() -> Self { PathRouter }\n    pub fn nest_one(&mut self, p: &str) {}\n}\n")
    base = {"Cargo.toml": "[package]\nname='x'\n", "src/lib.rs": src,
            "src/app.rs": "use crate::Router;\npub fn build() { Router::new().nest_one(\"/x\"); }\n"}
    head = dict(base, **{"src/lib.rs": src.replace("{ self }", "{ let _ = p; self }").replace("p: &str) {}", "p: &str) { let _ = p; }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Router.nest_one") == [("build", "sure")]
    assert _callers(m, "PathRouter.nest_one") == []


def test_go_variable_from_a_constructor_function(tmp_path):
    src = ("package store\ntype Repo struct{}\ntype Cache struct{}\n"
           "func NewRepo() (*Repo, error) { return &Repo{}, nil }\n"
           "func (r *Repo) Save(x int) {}\nfunc (c *Cache) Save(x int) {}\n")
    base = {"go.mod": "module ex.com/m\n", "store/store.go": src,
            "app/app.go": "package app\nimport \"ex.com/m/store\"\nfunc Run() {\n\trepo, _ := store.NewRepo()\n\trepo.Save(1)\n}\n"}
    head = dict(base, **{"store/store.go": src.replace("Save(x int) {}", "Save(x int) { _ = x }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.Save") == [("Run", "sure")]
    assert _callers(m, "Cache.Save") == []


CS_OVERLOADS = ("class Pipe {\n"
                "    public void Exec(Func<CancellationToken, ValueTask> cb) { }\n"
                "    public void Exec(Func<Context, State, ValueTask> cb) { }\n"
                "    public void Put(string key) { }\n"
                "    public void Put(int id) { }\n}\n")


def test_csharp_overloads_by_argument_type_and_lambda_parameters(tmp_path):
    base = {"src/Pipe.cs": CS_OVERLOADS,
            "src/Use.cs": "class Use {\n    void A(Pipe p) { p.Exec(static async token => { }); }\n"
                          "    void B(Pipe p) { p.Exec((ctx, st) => default); }\n"
                          "    void C(Pipe p) { p.Put(\"k\"); }\n    void D(Pipe p) { p.Put(7); }\n}\n"}
    head = dict(base, **{"src/Pipe.cs": CS_OVERLOADS.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe.Exec") == [("Use.A", "sure")]
    assert _callers(m, "Pipe.Exec #2") == [("Use.B", "sure")]
    assert _callers(m, "Pipe.Put") == [("Use.C", "sure")]
    assert _callers(m, "Pipe.Put #2") == [("Use.D", "sure")]


def test_csharp_generic_class_is_not_its_non_generic_namesake(tmp_path):
    src = "class Pipe {\n    public void Run() { }\n}\nclass Pipe<T> {\n    public void Run() { }\n}\n"
    base = {"src/Pipe.cs": src, "src/Use.cs": "class Use {\n    void A(Pipe<int> p) { p.Run(); }\n    void B(Pipe q) { q.Run(); }\n}\n"}
    head = dict(base, **{"src/Pipe.cs": src.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Pipe<T>.Run") == [("Use.A", "sure")]
    assert _callers(m, "Pipe.Run") == [("Use.B", "sure")]


def test_signature_check_catches_a_wrong_argument_type(tmp_path):
    base = {"pay.py": "def charge(amount: int) -> int:\n    return amount\n",
            "api.py": "from pay import charge\n\n\ndef good():\n    return charge(10, \"USD\")\n\n\n"
                      "def bad():\n    return charge(10, 20)\n"}
    head = dict(base, **{"pay.py": "def charge(amount: int, currency: str) -> int:\n    return amount\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    b = next(b for b in m["boxes"] if b["qual"] == "charge")
    verdicts = {c["name"]: (c["fit"], c["fit_reason"]) for c in b["callers"]}
    assert verdicts["good"] == ("ok", "")
    assert verdicts["bad"] == ("breaks", "passes a number as currency, which takes str")


def test_a_guessed_receiver_type_never_makes_an_overload_certain(tmp_path):
    # Polly: `var resiliencePipeline = ResiliencePipeline.Empty` has no written type; prmap guessed the
    # class from the name, kept only two of four overloads, and called the survivor certain.
    cls = ("class Pipe {\n    public void Exec(Func<Ctx, State, ValueTask> cb, Ctx c, State s) { }\n"
           "    public void Exec(Func<Ctx, ValueTask> cb, Ctx c) { }\n"
           "    public void Exec(Func<State, Token, ValueTask> cb, State s, Token t) { }\n"
           "    public void Exec(Func<Token, ValueTask> cb, Token t = default) { }\n}\n")
    base = {"src/Pipe.cs": cls,
            "src/Use.cs": "class Use {\n    void A() { var pipe = Pipe.Empty; var token = MakeToken();\n"
                          "        pipe.Exec(t => Get(t), token); }\n"
                          "    void B(Pipe pipe, Token token) { pipe.Exec(async t => { }, token); }\n}\n"}
    head = dict(base, **{"src/Pipe.cs": cls.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    a = {b["qual"]: [(c["name"], c["confidence"]) for c in b["callers"] if c["name"] == "Use.A"] for b in m["boxes"]}
    assert a["Pipe.Exec #2"] == [("Use.A", "likely")] and a["Pipe.Exec #4"] == [("Use.A", "likely")]
    assert [(c["name"], c["confidence"]) for c in next(b for b in m["boxes"] if b["qual"] == "Pipe.Exec #4")["callers"]
            if c["name"] == "Use.B"] == [("Use.B", "sure")]


def _verdicts(m, qual):
    b = next(b for b in m["boxes"] if b["qual"] == qual)
    return {c["name"]: (c["fit"], c["fit_reason"]) for c in b["callers"]}


def test_signature_check_reads_union_types(tmp_path):
    base = {"pay.py": "def charge(amount) -> int:\n    return amount or 0\n",
            "api.py": "from pay import charge\n\n\ndef a():\n    return charge(5)\n\n\ndef b():\n    return charge(None)\n\n\n"
                      "def c():\n    return charge(\"5\")\n"}
    head = dict(base, **{"pay.py": "def charge(amount: int | None, note: str = \"\") -> int:\n    return amount or 0\n"})
    v = _verdicts(run(make_repo(tmp_path / "r", base, head)), "charge")
    assert v["a"] == ("ok", "") and v["b"] == ("ok", "")
    assert v["c"] == ("breaks", "passes a string as amount, which takes int | None")


def test_signature_check_fills_in_generics(tmp_path):
    lib = ("class Store { }\nclass Memo { }\nclass Box<T> {\n    public void Put(T x) { }\n"
           "    public void Keep<R>(R r) where R : Store { }\n}\n")
    base = {"src/Lib.cs": lib,
            "src/Use.cs": "class Use {\n    void A(Box<Store> b) { b.Put(new Store()); }\n"
                          "    void B(Box<Store> b) { b.Put(\"text\"); }\n"
                          "    void C(Box<Store> b) { b.Keep(new Store()); }\n"
                          "    void D(Box<Store> b) { b.Keep(new Memo()); }\n}\n"}
    head = dict(base, **{"src/Lib.cs": lib.replace("(T x)", "(T x, int n = 0)").replace("(R r)", "(R r, int n = 0)")})
    base["src/Lib.cs"] = lib.replace("(T x)", "(object x)").replace("<R>(R r) where R : Store", "(object r)")  # all four fitted
    m = run(make_repo(tmp_path / "r", base, head))
    put, keep = _verdicts(m, "Box<T>.Put"), _verdicts(m, "Box<T>.Keep")
    assert put["Use.A"] == ("ok", "")
    assert put["Use.B"] == ("breaks", "passes a string as x, which takes Store")  # Box<Store>: T is Store
    assert keep["Use.C"] == ("ok", "")
    assert keep["Use.D"] == ("breaks", "passes a Memo as r, which takes R, a kind of Store")


def test_typescript_checks_shapes_so_another_class_is_not_a_break(tmp_path):
    base = {"src/m.ts": "export class Named { name = '' }\nexport class Person { name = '' }\n"
                        "export function greet(n: Named) { return n.name }\n",
            "src/u.ts": "import { greet, Person } from './m'\nexport function hi() { return greet(new Person()) }\n"}
    head = dict(base, **{"src/m.ts": base["src/m.ts"].replace("greet(n: Named)", "greet(n: Named, loud = false)")})
    v = _verdicts(run(make_repo(tmp_path / "r", base, head)), "greet")
    assert v["hi"] == ("ok", "")


def test_csharp_lambdas_async_and_plain(tmp_path):
    # Polly: `ct => { Before(); return Run(ct); }` may return a ValueTask itself, so it does not pick the
    # generic overload; `async ct => { }` returns nothing and `async ct => { return 1; }` returns a value.
    cls = ("class Pipe {\n    public void Exec(Func<CancellationToken, ValueTask> cb, CancellationToken t) { }\n"
           "    public void Exec<TResult>(Func<CancellationToken, ValueTask<TResult>> cb, CancellationToken t) { }\n}\n")
    base = {"src/Pipe.cs": cls,
            "src/Use.cs": "class Use {\n    void A(Pipe p) { p.Exec(async t => { }, CancellationToken.None); }\n"
                          "    void B(Pipe p) { p.Exec(async t => { return 1; }, CancellationToken.None); }\n"
                          "    void C(Pipe p) { p.Exec(t => { Before(); return Run(t); }, CancellationToken.None); }\n"
                          "    void D(Pipe p) { p.Exec(t => { return default; }, CancellationToken.None); }\n}\n"}
    head = dict(base, **{"src/Pipe.cs": cls.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    # `return default` gives C# nothing to infer TResult from, so only the plain overload takes it.
    assert _callers(m, "Pipe.Exec") == [("Use.A", "sure"), ("Use.C", "likely"), ("Use.D", "sure")]
    assert _callers(m, "Pipe.Exec #2") == [("Use.B", "sure"), ("Use.C", "likely")]
