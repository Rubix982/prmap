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
    "inside_an_arrow_macro": ("with!(self, mut this => { check!(this.unit.go(1)); });", "Unit.go?"),
    "on_an_arrow_name": ("with!(self, this => this.unit.go(1));", "Unit.go?"),
    "on_what_a_macro_gives": ("wrap!(1).go(1);", "Unit.go?"),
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
    "CallAfterOrNull": ("var u = new Uses(); u?.repo.Save(1);", "Repo.Save"),
    "CallAfterTwoOrNulls": ("var u = new Uses(); u?.repo?.Save(1);", "Repo.Save"),
    "PropertyAfterTwoOrNulls": ("var u = new Uses(); var a = u?.repo?.Size;", "Repo.Size"),
    "CallInAChainAfterOrNull": ("var a = repo?.Save(1).ToString();", "Repo.Save"),
    "VariableFromOrNull": ("var u = new Uses(); var r = u?.repo; r.Save(1);", "Repo.Save"),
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


# ---- C#: which overload a call goes to, and what a value is
CS_OVER = """using System;
namespace App;
public enum Mode { Fast, Slow }
public delegate string Maker();
public class Log {
    public void Say(string m) { int a = 1; }
    public void Say<T>(string m, T v) { int a = 1; }
    public void Say<A, B>(string m, A v, B w) { int a = 1; }
    public void Say(string m, params object[] args) { int a = 1; }
    public void Fail(Exception e, string m) { int a = 1; }
    public void Fail(IFormatProvider p, string m) { int a = 1; }
    public void Fail(Maker m, string x) { int a = 1; }
    public int Count { get { return 1; } }
    public void Mute() { }
}
public class Job {
    public static void Start(Action work) { int a = 1; }
    public static void Start(Func<int> work) { int a = 1; }
    public static void Load(Action<Log> work) { int a = 1; }
    public static void Load(Log log) { int a = 1; }
    public static void Pick(Mode mode) { int a = 1; }
    public static void Pick(Func<Mode, bool> test) { int a = 1; }
    public static void Report(string name, Log log = null, int level = 0) { int a = 1; }
    public static void Report(string name, Log log = null, Job job = null) { int a = 1; }
}
public interface IStore { void Keep(int x); }
public class Store : IStore {
    void IStore.Keep(int x) { int a = 1; }
    public void Keep(int x) { int a = 1; }
}
public static class StoreExt {
    public static void Keep(this Store s, string x) { int a = 1; }
}
"""
CS_OVER_CASES = {
    "OneArgument": ('log.Say("x");', "Log.Say"),
    "GenericBeforeParams": ('log.Say("x", 1);', "Log.Say #2"),
    "GenericWithUnknown": ('log.Say("x", Lib.Get());', "Log.Say #2?"),
    "TwoGenerics": ('log.Say("x", 1, "y");', "Log.Say #3"),
    "ParamsArray": ('object[] xs = null; log.Say("x", xs);', "Log.Say #4"),
    "ParamsPassedOn": ("", "Log.Say #4"),
    "AnException": ('log.Fail(new InvalidOperationException(), "x");', "Log.Fail"),
    "VoidLambda": ("Job.Start(() => log.Mute());", "Job.Start"),
    "BlockLambda": ("Job.Start(() => { log.Mute(); });", "Job.Start"),
    "ValueLambda": ("Job.Start(() => 3);", "Job.Start #2"),
    "LambdaOrClass": ("Job.Load(l => l.Mute());", "Job.Load"),
    "EnumMember": ("Job.Pick(Mode.Fast);", "Job.Pick"),
    "NamedArguments": ('Job.Report("x", job: new Job());', "Job.Report #2"),
    "NotTheInterfaceOnlyMethod": ("store.Keep(1);", "Store.Keep #2"),
    "ExtensionWhenNoneFits": ('store.Keep("x");', "StoreExt.Keep"),
    "ThisAsArgument": ('log.Say("x", this);', "Log.Say #2"),
    "ComparedIsABool": ('log.Say("x", 1 == 2);', "Log.Say #2"),
    # not the repo's method
    "KeywordType": ('var b = string.Say("x");', None),
    "LibraryClass": ('Console.Say("x");', None),
    "PropertyCalled": ("var n = logs.Count(x => x != null);", None),
    "Dynamic": ('dynamic d = null; d.Say("x");', None),
}


@pytest.fixture(scope="module")
def cs_over(tmp_path_factory):
    uses = """using System;
namespace App;
public class Uses {
    readonly Log log;
    readonly Store store;
    readonly System.Collections.Generic.List<Log> logs;
    void ParamsPassedOn(string m, params object[] rest) { log.Say(m, rest); }
""" + "".join(f"    void {k}() {{ {body} }}\n" for k, (body, _) in CS_OVER_CASES.items() if body) + "}\n"
    files = {"src/Log.cs": CS_OVER, "src/Uses.cs": uses}
    changed = {"src/Log.cs": CS_OVER.replace("int a = 1;", "int a = 2;").replace("return 1;", "return 2;")}
    return _links(tmp_path_factory.mktemp("csover"), files, changed, "src/Uses.cs")


@pytest.mark.parametrize("case", CS_OVER_CASES)
def test_csharp_overloads(cs_over, case):
    _check(cs_over, case, CS_OVER_CASES[case][1])


CS_TYPES = """using System;
using System.Collections.Generic;
namespace App.Common {
    public class Item {
        public int Size { get { return 1; } }
        public string Name { get { return ""; } set { int a = 1; } }
        public void Save() { int a = 1; }
        public static void Tidy() { int a = 1; }
    }
    public class Shape { public Level Level { get { return null; } } }
    public class Level { public static readonly Level Low = null; public int N() { return 1; } }
#if NET9_0
    public class Twice : Item {
#else
    public class Twice {
#endif
        public void Both() { int a = 1; }
#if NET9_0
        public void OnlyNew() { int a = 1; }
#endif
    }
    public class One { public class Handler { public Handler(int x) { int a = 1; } } }
    public class Two { public class Handler { public Handler(int x) { int a = 1; } } }
}
"""
CS_TYPES_CASES = {
    "OfADictionary": ("foreach (var kv in map) { kv.Value.Save(); }", "Item.Save"),
    "OfASortedList": ("foreach (var i in items.Where(x => x != null).OrderBy(x => x)) { i.Save(); }", "Item.Save"),
    "NullableValue": ("Item? n = null; n.Value.Save();", "Item.Save"),
    "AfterItsNamespace": ("App.Common.Item.Tidy();", "Item.Tidy"),
    "InitializerSets": ('var i = new Item { Name = "x" };', "Item.Name"),
    "PatternReads": ("object o = null; if (o is Item { Size: 1 }) { }", "Item.Size"),
    "SplitClass": ("new Twice().Both();", "Twice.Both"),
    "OtherBranch": ("new Twice().OnlyNew();", "Twice.OnlyNew"),
    "NestedByItsOuter": ("var h = new Two.Handler(1);", "Two.Handler.Handler"),
    # not the repo's method
    "TypeNotProperty": ("var l = Level.Low;", None),
    "OwnNestedClass": ("var h = new Handler();", None),
}


@pytest.fixture(scope="module")
def cs_types(tmp_path_factory):
    uses = """using System.Collections.Generic;
using App.Common;
namespace App;
public class Uses : Shape {
    readonly Dictionary<string, Item> map;
    readonly List<Item> items;
    class Handler { }
""" + "".join(f"    void {k}() {{ {body} }}\n" for k, (body, _) in CS_TYPES_CASES.items()) + "}\n"
    files = {"src/Item.cs": CS_TYPES, "src/Uses.cs": uses}
    changed = {"src/Item.cs": CS_TYPES.replace("int a = 1;", "int a = 2;").replace("return 1;", "return 2;")
               .replace("return null;", "return Level.Low;")}
    return _links(tmp_path_factory.mktemp("cstypes"), files, changed, "src/Uses.cs")


@pytest.mark.parametrize("case", CS_TYPES_CASES)
def test_csharp_types(cs_types, case):
    _check(cs_types, case, CS_TYPES_CASES[case][1])


# ---------------------------------------------------------------- Rust enums, errors and derived traits

RUST_ENUM_LIB = """pub struct Repo { pub n: i32 }
impl Repo { pub fn save(&self, x: i32) -> i32 { x } }
pub struct Entry;
impl Entry { pub fn path(&self, x: i32) -> i32 { x } }
pub struct Layer;
impl Layer { pub fn build(x: i32) -> i32 { x } }
pub enum Kind { Held(Repo), Named { repo: Repo }, Outside(walkdir::Entry) }
pub enum Error { Io(i32) }
impl Error { pub fn code(&self, x: i32) -> i32 { x } }
pub trait Parser { fn command() -> Repo { let x = 1; todo!() } }
pub fn attempt() -> Result<i32, Repo> { todo!() }
"""
RUST_ENUM_CASES = {
    "tuple_variant": ("match k { Kind::Held(r) => { r.save(1); } _ => {} }", "Repo.save"),
    "ref_in_a_variant": ("match k { Kind::Held(ref r) => { r.save(1); } _ => {} }", "Repo.save"),
    "struct_variant": ("match k { Kind::Named { repo } => { repo.save(1); } _ => {} }", "Repo.save"),
    "error_side": ("match attempt() { Ok(_) => {} Err(e) => { e.save(1); } }", "Repo.save"),
    "made_by_a_variant": ("Error::Io(1).code(1);", "Error.code"),
    "derived_call_gives": ("Opt::command().save(1);", ("Parser.command", "Repo.save")),
    # not the repo's method
    "library_type_in_a_variant": ("match k { Kind::Outside(e) => { e.path(1); } _ => {} }", None),
    "library_type_by_path": ("OtherLayer::build(1);", None),
}


@pytest.fixture(scope="module")
def rust_enums(tmp_path_factory):
    head = "use crate::{attempt, Error, Kind, Parser, Repo};\nuse tower::OtherLayer;\n#[derive(Parser)]\nstruct Opt;\n"
    files = {"Cargo.toml": '[package]\nname = "acme"\n', "src/lib.rs": RUST_ENUM_LIB,
             "src/uses.rs": head + "".join(f"pub fn {k}(k: Kind) {{ {v[0]} }}\n" for k, v in RUST_ENUM_CASES.items())}
    changed = {"src/lib.rs": RUST_ENUM_LIB.replace("{ x }", "{ x + 1 }").replace("let x = 1", "let x = 2")}
    return _links(tmp_path_factory.mktemp("rsenum"), files, changed, "src/uses.rs")


@pytest.mark.parametrize("case", RUST_ENUM_CASES)
def test_rust_enums(rust_enums, case):
    want = RUST_ENUM_CASES[case][1]
    assert rust_enums.get(case, set()) == (set(want) if isinstance(want, tuple) else {want} if want else set())


# ---------------------------------------------------------------- names that only look alike

def test_typescript_member_other_types_declare_is_not_guessed(tmp_path):
    lib = "export class Repo { query(x: number) { return x } }\n"
    files = {"lib.ts": lib, "use.ts": "export function go(a: any) { a.query(1) }\n"}
    changed = {"lib.ts": lib.replace("return x", "return x + 1")}
    assert _links(tmp_path / "a", files, changed, "use.ts") == {"go": {"Repo.query?"}}
    files["db.ts"] = "export interface Db { query(x: string): void }\nexport type Cache = { query(x: string): void }\n"
    assert _links(tmp_path / "b", files, changed, "use.ts") == {}


def test_python_field_that_holds_a_function_is_not_a_method_elsewhere(tmp_path):
    lib = "class Site:\n    def app(self, x):\n        return x\n"
    use = "from typing import Callable\n\nclass Wrap:\n    def __init__(self, app: Callable):\n        self.app = app\n\n    def go(self):\n        self.app(1)\n"
    files = {"lib.py": lib, "use.py": use}
    assert _links(tmp_path, files, {"lib.py": lib.replace("return x", "return x + 1")}, "use.py") == {}
