"""TypeScript, Rust and C#: the same as test_value_references.py, for functions passed, stored or read as a
property, and for the names around them (scopes, renamed imports, macros, patterns) that decide what is meant.
Each case is one function in one small repo, so a missing or false link names the pattern that broke."""

import pytest
from conftest import make_repo, run


def _links(tmp_path, files: dict, changed: dict, user: str) -> dict:
    """caller in `user` -> the changed methods it is linked to, with "?" on those that are only likely."""
    m = run(make_repo(tmp_path / "r", files, dict(files, **changed)))
    out: dict = {}
    for b in m["boxes"]:
        for c in b["callers"]:
            if c["path"] == user and not c["via"]:
                out.setdefault(c["name"].split(".")[-1], set()).add(b["qual"] + ("" if c["confidence"] == "sure" else "?"))
    return out


def _check(links: dict, name: str, want: str | None):
    assert links.get(name, set()) == ({want} if want else set())


# ---------------------------------------------------------------- TypeScript

TS_LIB = """export function target(x: number) { return x }
export class Repo {
  #n = 0
  constructor(n: number) { this.#n = n }
  save(x: number) { return x }
  get size() { return this.#n }
  set size(n: number) { this.#n = n }
}
export class Plain { save(x: number) { return x } }
export const make = (): { repo: Repo } => ({ repo: new Repo(1) })
export const shared = new Repo(2)
export class Ctx extends Repo {
  inner = new Repo(1)
  get status(): (code: number) => void { return () => { return x } }
  run: (x: number) => number = (x) => { return x }
}
type Handler0<E> = (c: Ctx, next: Next) => E
type Middle<E = any> = (
  c: Ctx,
  next: Next
) => Promise<E | void>
export type Handler<E = any> = Handler0<E> | Middle<E>
interface Get<E> {
  <P extends string = '/'>(handler: Handler<E>): AppBase<E>
  <P extends string = '/'>(...handlers: [Handler<E> & P, Handler<E>]): AppBase<E>
  <P>(path: P, handler: Handler<E>): AppBase<E>
  <P>(path: P, ...handlers: [Handler<E> & P, Handler<E>]): AppBase<E>
}
class AppBase<E = any> {
  get!: Get<E>
  failed = (handler: (err: Error, c: Ctx) => void) => this
  other(handler: (c: Plain) => void) { return this }
}
export class App<E = any> extends AppBase<E> {}
export interface Options {
  port?: number
  fetch: Handler
}
export function serve(options: Options) { return options }
export const fresh = () => { const r = new Repo(1); return r }
export const later = async () => new Repo(1)
"""
TS_CASES = {  # a function body -> what it reaches
    "passed": ("reg(target)", "target"),
    "passed_beside_others": ("reg(1, target, 'x')", "target"),
    "in_an_object": ("return { run: target }", "target"),
    "in_an_object_by_its_name": ("return { target }", "target"),
    "in_a_list": ("return [target]", "target"),
    "assigned": ("let f; f = target; return f", "target"),
    "returned": ("return target", "target"),
    "default_or": ("return opts.f ?? target", "target"),
    "cast": ("reg(target as any)", "target"),
    "spread_result": ("reg(...[target])", "target"),
    "method_of_typed_local": ("const r: Repo = get(); reg(r.save)", "Repo.save"),
    "method_bound": ("const r: Repo = get(); reg(r.save.bind(r))", "Repo.save"),
    "getter": ("const r: Repo = get(); return r.size", "Repo.size"),
    "setter": ("const r: Repo = get(); r.size = 3", "Repo.size #2"),
    "namespace": ("reg(lib.target)", "target"),
    "renamed_import": ("reg(aimed)", "target"),
    "renamed_class": ("const s: Store = get(); s.save(1)", "Repo.save"),
    "imported_variable": ("shared.save(1)", "Repo.save"),
    "outer_block": ("const r: Repo = get(); if (r) { r.save(1) }", "Repo.save"),
    "two_blocks": ("{ const r: Plain = get(); use(r) } { const r: Repo = get(); r.save(1) }", "Repo.save"),
    "through_a_barrel": ("reg(viaIndex)", "target"),
    "workspace_package": ("reg(fromPackage)", "target"),
    "path_alias": ("reg(fromAlias)", "target"),
    # callbacks whose parameters are typed by what they are handed to
    "handler": ("app.get('/', (c) => c.save(1))", "Repo.save"),
    "handler_alone": ("app.get((c) => c.save(1))", "Repo.save"),
    "handler_after_others": ("app.get('/', mw, (c, next) => c.save(1))", "Repo.save"),
    "handler_in_a_chain": ("app.get('/', mw).get('/a', mw).get('/b', (c) => { c.save(1) })", "Repo.save"),
    "handler_property": ("app.get('/', (c) => reg(c.size))", "Repo.size"),
    "handler_taken_apart": ("app.get('/', ({ inner }) => inner.save(1))", "Repo.save"),
    "handler_of_an_error": ("app.failed((err, c) => c.save(1))", "Repo.save"),
    "handler_returned": ("return ((): Handler => async (c, next) => { c.save(1) })()", "Repo.save"),
    "handler_declared": ("const h: Handler = (c) => c.save(1); return h", "Repo.save"),
    "handler_in_options": ("serve({ port: 1, fetch: (c) => c.save(1) })", "Repo.save"),
    "handler_satisfies": ("return { fetch: (c) => c.save(1) } satisfies Options", "Repo.save"),
    "helper_without_a_type": ("const r = fresh(); r.save(1)", "Repo.save"),
    "async_helper": ("const go = async () => { const r = await later(); r.save(1) }; return go", "Repo.save"),
    "getter_of_a_function": ("const c: Ctx = get(); c.status(204)", "Ctx.status"),
    "field_holding_a_function": ("const c: Ctx = get(); c.run(1)", "Ctx.run"),
    "handler_of_another_type": ("app.other((c) => c.save(1))", "Plain.save"),
    # not the repo's function
    "parameter_of_that_name": ("return [1].map((target) => target)", None),
    "local_of_that_name": ("const target = 1; reg(target)", None),
    "destructured_local": ("const { target } = opts; reg(target)", None),
    "key_of_that_name": ("return { target: 1 }", None),
    "library_name": ("reg(external)", None),
    "only_a_type": ("let f: typeof target; return f", None),
}


@pytest.fixture(scope="module")
def ts_links(tmp_path_factory):
    head = """import { target, Repo, Plain, shared, App, Ctx, serve, fresh, later } from './lib'
import type { Handler, Options } from './lib'
import * as lib from './lib'
import { target as aimed, Repo as Store } from './lib'
import { viaIndex } from './barrel'
import { target as fromPackage } from '@acme/lib'
import { target as fromAlias } from '@/lib'
import { external } from 'elsewhere'
declare const opts: any, get: any, reg: any, use: any, mw: any
const app = new App()
"""
    files = {
        "package.json": '{"name": "@acme/app"}',
        "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./app/*"],  // ours\n }}}',
        "app/lib.ts": TS_LIB,
        "app/barrel.ts": "export {\n  /** the one from {@link lib}, renamed */\n  target as viaIndex,\n} from './lib'\n",
        "packages/lib/package.json": '{"name": "@acme/lib", "main": "./dist/index.js"}',
        "packages/lib/src/index.ts": "export * from '../../../app/lib'\n",
        "app/use.ts": head + "".join(f"export function {k}() {{ {body} }}\n" for k, (body, _) in TS_CASES.items()),
    }
    changed = {"app/lib.ts": TS_LIB.replace("return x", "return x + 1").replace("return this.#n", "return this.#n + 1")
               .replace("this.#n = n }\n}", "this.#n = n + 1 }\n}")}
    return _links(tmp_path_factory.mktemp("ts"), files, changed, "app/use.ts")


@pytest.mark.parametrize("case", TS_CASES)
def test_typescript(ts_links, case):
    _check(ts_links, case, TS_CASES[case][1])


def test_typescript_class_that_extends_a_class_of_the_same_name(tmp_path):
    """hono: `export class Hono extends HonoBase`, where HonoBase is another file's class Hono."""
    base = "class App { route(x: number) { return x } }\nexport { App as AppBase }\n"
    files = {"base.ts": base, "app.ts": "import { AppBase } from './base'\nexport class App extends AppBase { constructor() { super() } }\n",
             "other.ts": "export class App { route(x: number) { return x } }\n",
             "use.ts": "import { App } from './app'\nexport function go() { const a = new App(); a.route(1) }\n",
             "far.ts": "import { App } from './other'\nexport function go() { const a = new App(); a.route(1) }\n"}
    changed = {"base.ts": base.replace("return x", "return x + 1")}
    assert _links(tmp_path / "a", files, changed, "use.ts") == {"go": {"App.route"}}
    assert _links(tmp_path / "b", files, changed, "far.ts") == {}


# ---------------------------------------------------------------- Rust

RUST_LIB = """pub mod other;
pub fn target(x: i32) -> i32 { x }
pub struct Repo { pub n: i32 }
impl Repo {
    pub fn open(n: i32) -> Repo { Repo { n } }
    pub fn save(&self, x: i32) -> i32 { x }
    pub fn pair() -> (Repo, i32) { (Repo { n: 1 }, 2) }
    pub fn find(x: i32) -> Option<Repo> { Some(Repo { n: x }) }
}
pub struct Unit;
impl Unit { pub fn go(&self, x: i32) -> i32 { x } }
pub trait Loads { fn load(x: i32) -> i32 { x } fn again(&self, x: i32) -> i32 { x } }
"""
RUST_CASES = {
    "passed": ("reg(target)", "target"),
    "mapped": ("let _ = Some(1).map(target);", "target"),
    "method_path": ("let _ = Some(1).map(Repo::open);", "Repo.open"),
    "module_path": ("let _ = Some(1).map(crate::target);", "target"),
    "in_a_struct": ("let _ = Opts { f: target };", "target"),
    "in_an_array": ("let _ = [target];", "target"),
    "renamed_import": ("reg(aimed)", "target"),
    "inside_assert": ("let r = Repo::open(1); assert_eq!(r.save(1), 1);", ("Repo.open", "Repo.save")),
    "inside_format": ('let _ = format!("{}", target(1));', "target"),
    "inside_vec": ("let _ = vec![target(1), 2];", "target"),
    "shadowed": ("let r = Some(Repo { n: 1 }); let r = r.unwrap(); r.save(1);", "Repo.save"),
    "shadowed_by_another": ("let r = other::Repo { n: 1 }; use_it(&r); let r = Repo { n: 1 }; r.save(1);", "Repo.save"),
    "if_let": ("if let Some(r) = lookup() { r.save(1); }", "Repo.save"),
    "let_else": ("let Some(r) = lookup() else { return; }; r.save(1);", "Repo.save"),
    "match_arm": ("match lookup() { Some(r) => { r.save(1); } None => {} }", "Repo.save"),
    "tuple": ("let (r, _n) = both(); r.save(1);", "Repo.save"),
    "unit_struct": ("Unit.go(1);", "Unit.go"),
    "type_parameter": None,
    "derived_trait": ("#[derive(Loads)] struct Mine; Mine::load(1);", "Loads.load"),
    # not the repo's function
    "local_of_that_name": ("let target = 1; reg(target)", None),
    "closure_parameter": ("let _ = Some(1).map(|target| target);", None),
    "library_type": ("let r: elsewhere::Repo = get(); r.save(1);", None),
    "quoted_code": ("let _ = quote!(target(1));", None),
}


@pytest.fixture(scope="module")
def rust_links(tmp_path_factory):
    head = """use crate::{target, target as aimed, other, Loads, Repo, Unit};
fn lookup() -> Option<Repo> { None }
fn both() -> (Repo, i32) { todo!() }
pub fn type_parameter<T: Loads>(t: T) { T::load(1); t.again(2); }
"""
    files = {"Cargo.toml": '[package]\nname = "acme"\n', "src/lib.rs": RUST_LIB,
             "src/other.rs": "pub struct Repo { pub n: i32 }\nimpl Repo { pub fn save(&self, x: i32) -> i32 { x } }\n",
             "src/uses.rs": head + "".join(f"pub fn {k}() {{ {v[0]} }}\n" for k, v in RUST_CASES.items() if v)}
    changed = {"src/lib.rs": RUST_LIB.replace("{ x }", "{ x + 1 }").replace("Repo { n }", "Repo { n: n + 1 }")}
    return _links(tmp_path_factory.mktemp("rs"), files, changed, "src/uses.rs")


@pytest.mark.parametrize("case", RUST_CASES)
def test_rust(rust_links, case):
    want = RUST_CASES[case][1] if RUST_CASES[case] else ("Loads.load", "Loads.again")
    assert rust_links.get(case, set()) == (set(want) if isinstance(want, tuple) else {want} if want else set())


# ---------------------------------------------------------------- C#

CS_LIB = """namespace App;
public class Repo {
    int n;
    public Repo(int n) { this.n = n; }
    public int Save(int x) { return x; }
    public int Size { get { return n; } }
    public static int Twice(int x) { return x; }
}
public class Box<T> { public static int Make(int x) { return x; } }
public class Box { public static int Make(int x) { return x + 9; } }
public class Options { public Func<Repo, int> Pick { get; set; } public Repo Main { get; set; } }
public static class Ext { public static int Often(this Repo r, int x) { return x; } }
public class Base { public int Run(string s) { return s.Length; } }
"""
CS_CASES = {
    "Passed": ("Reg(Helper);", "Uses.Helper"),
    "PassedStatic": ("Reg(Repo.Twice);", "Repo.Twice"),
    "PassedMethodOfField": ("Reg(repo.Save);", "Repo.Save"),
    "Subscribed": ("Changed += Helper;", "Uses.Helper"),
    "Assigned": ("Func<int, int> f = Helper; f(1);", "Uses.Helper"),
    "Property": ("var a = repo.Size;", "Repo.Size"),
    "PropertyOrNull": ("var a = repo?.Size;", "Repo.Size"),
    "CallOrNull": ("repo?.Save(1);", "Repo.Save"),
    "Extension": ("repo.Often(1);", "Ext.Often"),
    "TargetTypedNew": ("Repo r = new(1);", "Repo.Repo"),
    "NewAsArgument": ("Take(new(1));", "Repo.Repo"),
    "NewInAnInitializer": ("var o = new Options { Main = new(1) };", "Repo.Repo"),
    "LambdaInAnInitializer": ("var o = new Options { Pick = r => r.Save(1) };", "Repo.Save"),
    "PatternVariable": ("object o = null; if (o is Repo r) { r.Save(1); }", "Repo.Save"),
    "OutVariable": ("Find(out Repo r); r.Save(1);", "Repo.Save"),
    "TupleVariable": ("var (r, k) = Both(); r.Save(1);", "Repo.Save"),
    "GenericClass": ("Box<int>.Make(1);", "Box<T>.Make"),
    "InheritedOverload": ('Run("x");', "Base.Run"),
    "MockSetup": ("var m = new Mock<Repo>(); m.Setup(x => x.Save(1));", "Repo.Save"),
    # not the repo's method
    "NameOf": ("var s = nameof(Helper);", None),
    "LocalOfThatName": ("var Helper = 1; Reg(Helper);", None),
    "LibraryType": ("Lib.Thing t = null; var a = t.Size;", None),
}


@pytest.fixture(scope="module")
def cs_links(tmp_path_factory):
    uses = """namespace App;
public class Uses : Base {
    readonly Repo repo;
    event Func<int, int> Changed;
    int Helper(int x) { return x; }
    void Run(int n) { }
    void Take(Repo r) { }
    void Find(out Repo r) { r = null; }
    (Repo, int) Both() { return (null, 1); }
    void Reg(object f) { }
""" + "".join(f"    void {k}() {{ {body} }}\n" for k, (body, _) in CS_CASES.items()) + "}\n"
    files = {"src/Repo.cs": CS_LIB, "src/Uses.cs": uses}
    changed = {"src/Repo.cs": CS_LIB.replace("return x;", "return x + 1;").replace("this.n = n;", "this.n = n + 1;")
               .replace("return n;", "return n + 1;").replace("s.Length", "s.Length + 1").replace("x + 9", "x + 8"),
               "src/Uses.cs": uses.replace("{ return x; }", "{ return x + 1; }")}
    return _links(tmp_path_factory.mktemp("cs"), files, changed, "src/Uses.cs")


@pytest.mark.parametrize("case", CS_CASES)
def test_csharp(cs_links, case):
    _check(cs_links, case, CS_CASES[case][1])
