"""Rust calls that a batch of merged PRs showed prmap to miss: through a conversion's bound, a derive, a match, a
type's other name, a macro's own code. One test per case, named after where it was first seen."""
import tempfile
from pathlib import Path

import pytest
from conftest import make_repo, run


def who_calls(files: dict, name: str) -> dict:
    """In a repo where every method is new: the type (or None) of each `name` -> its callers and how sure each is."""
    with tempfile.TemporaryDirectory() as at:
        m = run(make_repo(Path(at) / "r", {"README.md": "x"}, {"README.md": "x", **files}))
    out: dict = {}
    for b in m["boxes"]:
        if b["name"] == name and b["callers"]:
            kind = b["qual"].rsplit(".", 1)[0] if "." in b["qual"] else None
            out.setdefault(kind, {}).update({c["name"]: c["confidence"] for c in b["callers"]})
    return out

FLAGS = """
pub trait Flag { fn update(&self, v: i32) -> i32; }
struct Gen; impl Flag for Gen { fn update(&self, v: i32) -> i32 { v } }
struct Gen2; impl Flag for Gen2 { fn update(&self, v: i32) -> i32 { v } }
struct Gen3; impl Flag for Gen3 { fn update(&self, v: i32) -> i32 { v } }
struct Other; impl Other { fn update(&self) {} }
"""
THREE = """
pub struct Nested<S> { s: S }
impl<S> Nested<S> { fn into_inner(self) -> i32 { 1 } }
pub struct Two; impl Two { fn into_inner(self) -> i32 { 2 } }
pub struct Three; impl Three { fn into_inner(self) -> i32 { 3 } }
"""


@pytest.mark.parametrize("fn", [
    "fn go(r: impl Into<Nested<i32>>) -> i32 { r.into().into_inner() }",
    "fn go<T>(r: T) -> i32 where T: Into<Nested<i32>> { r.into().into_inner() }",
    "fn go<T: Clone + Into<Nested<i32>> + 'static>(r: T) -> i32 { let n = r.into(); n.into_inner() }",
    "fn go<T: TryInto<Nested<i32>>>(r: T) -> i32 { r.try_into().unwrap().into_inner() }",
])
def test_into_gives_what_the_bound_says(fn):  # axum #3981
    assert who_calls({"a.rs": THREE + fn}, "into_inner") == {"Nested": {"go": "sure"}}


def test_a_derived_parse_gives_the_type_itself():  # fd #2221
    code = """
#[derive(Parser)]
pub struct Opts { a: i32 }
impl Opts { fn paths(&self) -> i32 { 1 } }
pub struct Two; impl Two { fn paths(&self) -> i32 { 1 } }
pub struct Three; impl Three { fn paths(&self) -> i32 { 1 } }
fn run() { let mut opts = Opts::parse(); opts.paths(); }
"""
    assert who_calls({"a.rs": code}, "paths") == {"Opts": {"run": "sure"}}


def test_a_type_alias_of_a_boxed_trait():  # fd #2191
    code = FLAGS + """
pub type Flags = Box<dyn Flag + Send + Sync>;
fn build() -> Result<Flags> { Ok(Box::new(Gen)) }
fn go() { let f = build().unwrap(); f.update(1); }
"""
    got = who_calls({"a.rs": code}, "update")
    assert got == {k: {"go": "likely"} for k in ("Gen", "Gen2", "Gen3")}


def test_what_a_match_gives():  # ripgrep #3622
    code = FLAGS + """
struct Info { flag: &'static dyn Flag }
enum Lookup<'a> { Match(&'a Info), Bad(String) }
struct P { infos: Vec<Info> }
impl P {
    fn find(&self) -> Lookup<'_> { Lookup::Match(&self.infos[0]) }
    fn parse(&self, n: i32) -> i32 {
        let lookup = match n { 1 => self.find(), 2 => { return 1; } _ => self.find() };
        let mat = match lookup { Lookup::Match(mat) => mat, Lookup::Bad(n) => { anyhow::bail!("no {n}") } };
        mat.flag.update(1)
    }
}
"""
    got = who_calls({"a.rs": code}, "update")
    assert got == {k: {"P.parse": "likely"} for k in ("Gen", "Gen2", "Gen3")}


def test_a_match_whose_arms_differ_gives_nothing():
    code = THREE + """
fn go(n: i32, a: Two, b: Three) -> i32 { let x = match n { 1 => a, _ => b }; x.into_inner() }
"""
    assert who_calls({"a.rs": code}, "into_inner") == {}


def test_a_call_in_the_code_a_macro_writes():  # hyper #4272, serde #2979
    code = """
macro_rules! byte ( ($rdr:ident, $cx:expr) => ({ if let Some(b) = $rdr.read_byte($cx) { b } else { 1 } }) );
struct Rd; impl Rd { fn read_byte(&self, c: i32) -> i32 { 1 } }
pub fn missing_field() -> i32 { 1 }
fn missing_name() -> i32 { 1 }
fn expand() -> i32 { quote!( let x = _serde::private::missing_field(#missing_name); #missing_name(1) ) }
"""
    assert who_calls({"a.rs": code}, "read_byte") == {"Rd": {"(top level)": "likely"}}
    assert who_calls({"a.rs": code}, "missing_field") == {None: {"expand": "likely"}}
    assert who_calls({"a.rs": code}, "missing_name") == {}


def test_an_ambiguous_name_in_a_macro_is_left_alone():
    code = THREE + "macro_rules! open ( ($x:expr) => { $x.into_inner() } );"
    assert who_calls({"a.rs": code}, "into_inner") == {}


def test_a_library_trait_named_alone_says_nothing():
    code = """
pub struct Two; impl Default for Two { fn default() -> Self { Two } }
pub struct Three; impl Default for Three { fn default() -> Self { Three } }
fn go() -> i32 { take(Default::default()) }
fn told() { Three::default(); }
"""
    assert who_calls({"a.rs": code}, "default") == {"Three": {"told": "sure"}}


def test_a_downcast_names_its_type():  # cube-js #14497
    code = THREE + """
fn go(n: &dyn Any) { if let Some(w) = n.as_any().downcast_ref::<Two>() { w.into_inner(); } }
"""
    assert who_calls({"a.rs": code}, "into_inner") == {"Two": {"go": "sure"}}


def test_a_trait_from_a_library():  # cube-js #14506
    code = """
use datafusion::Accumulator;
use datafusion::Column;
struct Sum { inner: Box<dyn Accumulator>, col: Column }
impl Accumulator for Sum { fn merge(&self, v: i32) -> i32 { v } }
struct Max; impl Accumulator for Max { fn merge(&self, v: i32) -> i32 { v } }
struct Not; impl Not { fn merge(&self, v: i32) -> i32 { v } }
fn go(s: Sum) { s.inner.merge(1); s.col.merge(1); }
"""
    assert who_calls({"a.rs": code}, "merge") == {"Sum": {"go": "likely"}, "Max": {"go": "likely"}}


def test_self_of_a_blanket_impl():  # serde #2976
    code = """
pub trait Visitor { fn expecting(&self) -> i32; }
pub trait Expected { fn show(&self) -> i32; }
impl<'de, T> Expected for T where T: Visitor { fn show(&self) -> i32 { self.expecting() } }
pub struct A; impl Visitor for A { fn expecting(&self) -> i32 { 1 } }
pub struct B; impl Visitor for B { fn expecting(&self) -> i32 { 1 } }
pub struct C; impl Visitor for C { fn expecting(&self) -> i32 { 1 } }
"""
    assert who_calls({"a.rs": code}, "expecting") == {k: {"T.show": "likely"} for k in "ABC"}


def test_two_structs_of_one_name_behind_one_trait():  # axum #3990: axum::Form and axum_extra::Form
    files = {
        "core/src/lib.rs": "pub trait FromReq<S>: Sized { fn from_req(r: i32, s: &S) -> Self; }\n"
                           "pub struct Request; impl<S> FromReq<S> for Request { fn from_req(r: i32, s: &S) -> Self { Request } }\n"
                           "impl Request { fn extract<E: FromReq<()> + 'static>(self) -> E { E::from_req(1, &()) } }\n",
        "axum/src/lib.rs": "pub struct Form; impl<S> FromReq<S> for Form { fn from_req(r: i32, s: &S) -> Self { Form } }\n",
        "extra/src/lib.rs": "pub struct Form; impl<S> FromReq<S> for Form { fn from_req(r: i32, s: &S) -> Self { Form } }\n",
    }
    got = who_calls(files, "from_req")
    assert got["Form"] == {"Request.extract": "likely"} and got["Request"] == {"Request.extract": "likely"}


def test_a_crate_given_on_under_another_name():  # ripgrep #3621
    files = {
        "grep/Cargo.toml": '[package]\nname = "grep"\n', "grep/src/lib.rs": "pub extern crate grep_printer as printer;\n",
        "printer/Cargo.toml": '[package]\nname = "grep-printer"\n',
        "printer/src/lib.rs": "pub use crate::util::replace;\nmod util;\n", "printer/src/util.rs": "pub fn replace(b: i32) -> i32 { b }\n",
        "core/Cargo.toml": '[package]\nname = "core"\n', "core/src/main.rs": "fn go() { grep::printer::replace(1); }\nfn replace() {}\n",
    }
    assert "go" in who_calls(files, "replace").get(None, {})


def test_a_base_class_calls_what_its_subclasses_write():  # hono #5819
    kids = "".join(f"export class P{i} extends Proc<V> {{ protected headers(e: V): string {{ return '' }} }}\n" for i in range(4))
    code = """interface V { a: string }
export abstract class Proc<E extends V> {
  protected abstract headers(e: E): string
  run(e: E) { return this.headers(e) }
}
""" + kids
    assert who_calls({"a.ts": code}, "headers") == {f"P{i}": {"Proc.run": "likely"} for i in range(4)}


def test_a_trait_named_in_a_macros_code():  # fd #2135
    code = """
pub trait Clean { fn clean(&self) -> i32; }
struct A; impl Clean for A { fn clean(&self) -> i32 { 1 } }
struct B; impl Clean for B { fn clean(&self) -> i32 { 1 } }
struct Not; impl Not { fn clean(&self) -> i32 { 1 } }
macro_rules! say ( ($($x:expr),*) => { show(concat!(1), $($crate::error::Clean::clean($x)),*) } );
"""
    assert who_calls({"a.rs": code}, "clean") == {k: {"(top level)": "likely"} for k in "AB"}


def test_a_field_whose_type_has_a_higher_ranked_bound():  # tracing #3654
    code = """
pub trait Fields<'w> { fn add(&self, v: i32) -> i32; }
struct A; impl<'w> Fields<'w> for A { fn add(&self, v: i32) -> i32 { 1 } }
struct Not; impl Not { fn add(&self, v: i32) -> i32 { 1 } }
struct Layer<N> { fields: N }
impl<N> Layer<N> where N: for<'w> Fields<'w> + 'static { fn go(&self) { self.fields.add(1); } }
"""
    assert who_calls({"a.rs": code}, "add") == {"A": {"Layer.go": "likely"}}


def test_a_module_and_a_macro_of_one_name():  # tracing #3484: use crate::format, then use alloc::{format}
    files = {
        "Cargo.toml": '[package]\nname = "t"\n', "src/lib.rs": "pub mod fmt;\npub mod layer;\n", "src/fmt/mod.rs": "pub mod format;\n",
        "src/fmt/format.rs": "pub struct Writer; impl Writer { pub fn new(a: i32) -> Self { Writer } pub fn plain(self) -> Self { self } }\n"
                             "pub struct Two; impl Two { pub fn plain(self) {} }\npub struct Three; impl Three { pub fn plain(self) {} }\n",
        "src/layer.rs": "use crate::fmt::{format};\nuse alloc::{fmt, format};\nfn go() { format::Writer::new(1).plain(); }\n",
    }
    assert who_calls(files, "plain") == {"Writer": {"go": "sure"}}


def test_an_alias_says_which_type_of_that_name():  # hyper #4247
    files = {
        "Cargo.toml": '[package]\nname = "t"\n', "src/lib.rs": "mod dispatch;\nmod body;\nmod client;\n",
        "src/dispatch.rs": "pub struct Receiver<T> { t: T } impl<T> Receiver<T> { pub fn poll(&self, a: i32) {} }\n",
        "src/body.rs": "pub struct Receiver; impl Receiver { pub fn poll(&self, a: i32) {} }\n",
        "src/client.rs": "use futures::Receiver;\ntype Rx<B> = crate::dispatch::Receiver<B>;\nstruct C<B> { rx: Rx<B>, other: Receiver }\n"
                         "impl<B> C<B> { fn go(&self) { self.rx.poll(1); } fn away(&self) { self.other.poll(1); } }\n",
    }
    m = who_calls(files, "poll")
    assert m == {"Receiver": {"C.go": "sure"}}


MACRO_VARIABLE = """
macro_rules! map_inner {
    ( $self_:ident, $inner:pat_param => $expr:expr) => {{ let $inner = $self_.into_inner(); $expr }};
}
pub struct Paths; impl Paths { fn merge(&mut self, o: i32) -> i32 { o } }
pub struct Tail; impl Tail { fn merge(&mut self, o: i32) -> i32 { o } }
pub struct Router { inner: Inner }
struct Inner { paths: Paths, tail: Tail }
impl Router {
    fn into_inner(self) -> Inner { self.inner }
    fn join(self) -> i32 { map_inner!(self, mut this => { check!(this.paths.merge(1)); 2 }) }
}
"""


def test_a_macros_own_variable_is_not_the_type_the_method_is_on():
    """axum's Router::merge: `this` is the RouterInner that map_inner! takes out, not the Router."""
    assert who_calls({"src/lib.rs": MACRO_VARIABLE}, "merge") == {"Paths": {"Router.join": "likely"}}


def test_the_map_says_that_the_field_is_what_told(tmp_path):
    m = run(make_repo(tmp_path / "r", {"README.md": "x"}, {"README.md": "x", "src/lib.rs": MACRO_VARIABLE}))
    [c] = next(b for b in m["boxes"] if b["qual"] == "Paths.merge")["callers"]
    assert c["why"] == "through paths, a field only one type in this file has"


def test_two_structs_with_that_field_leave_both_as_guesses():
    other = MACRO_VARIABLE + "pub struct Late { paths: Tail }\n"
    assert who_calls({"src/lib.rs": other}, "merge") == {t: {"Router.join": "likely"} for t in ("Paths", "Tail")}
