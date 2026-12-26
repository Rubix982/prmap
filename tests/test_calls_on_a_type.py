"""Repo::open(path) and Repo.open(path): only a method that takes self has its first argument taken by it.
fd #2240 had six callers of `TimeFilter::before(s)` marked as leaving out s."""

import pytest

from conftest import make_repo, run

RUST = """pub struct T(i32);
impl T {
    pub fn make(s: &str) -> T { T(1) }
    pub fn act(&self, s: &str) -> i32 { self.0 }
    pub fn eat(mut self, s: &str) -> i32 { self.0 }
}
fn made() { T::make("a"NEW); }
fn made_short() { T::make("a"); }
fn acted(t: T) { T::act(&t, "a"NEW); }
fn acted_short(t: T) { T::act(&t, "a"); }
fn eaten(t: T) { T::eat(t, "a"NEW); }
"""
PYTHON = """class T:
    @staticmethod
    def make(s): return s
    @classmethod
    def build(cls, s): return s
    def act(self, s): return s
def made(): T.make(1NEW)
def made_short(): T.make(1)
def built(): T.build(1NEW)
def built_short(): T.build(1)
def acted(t): T.act(t, 1NEW)
def acted_short(t): T.act(t, 1)
"""


def _fits(tmp_path, path: str, base: str, head: str) -> dict:
    m = run(make_repo(tmp_path / "r", {path: base}, {path: head}))
    return {c["name"]: (c["fit"], c["fit_reason"]) for b in m["boxes"] for c in b["callers"] if b["status"] == "modified"}


@pytest.mark.parametrize("path, src, old, new", [("src/lib.rs", RUST, "s: &str)", "s: &str, n: i32)"), ("a.py", PYTHON, "s)", "s, n)")])
def test_which_callers_no_longer_fit(tmp_path, path, src, old, new):
    fits = _fits(tmp_path, path, src.replace("NEW", ""), src.replace(old, new).replace("NEW", ", 1"))
    assert len(fits) >= 5
    for name, got in fits.items():
        assert got == (("breaks", "leaves out n") if name.endswith("_short") else ("ok", "")), name


def test_rust_versions_for_other_builds_all_get_their_callers(tmp_path):
    src = "#[cfg(not(test))]\nfn now() -> i32 { 1 }\n#[cfg(test)]\nfn now() -> i32 { 2 }\nfn use_it() -> i32 { now() }\n"
    m = run(make_repo(tmp_path / "r", {"src/lib.rs": src}, {"src/lib.rs": src.replace("{ 1 }", "{ 3 }").replace("{ 2 }", "{ 4 }")}))
    assert [[c["name"] for c in b["callers"]] for b in m["boxes"] if b["status"] == "modified"] == [["use_it"], ["use_it"]]
