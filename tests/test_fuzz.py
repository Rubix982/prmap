"""Properties of the type-text helpers, and fuzzing of the extractors and import parsing on garbled files.
Seeded, so a failure reproduces; the inputs are generated, so they reach cases nobody thought to write."""

import random
import zlib

import pytest

from prmap.imports import RepoLayout, parse_imports
from prmap.langs import extract_full
from prmap.typetext import (Ctx, args_of, clean, compat_lambda, compat_lit, compat_type, delegate_arity,
                            delegate_params, delegate_return, element, mentions, split, substitute, top_args,
                            type_name, union, unify)

TOKENS = ["Repo", "T", "TResult", "int", "string", "str", "List", "Func", "Action", "Task", "ValueTask", "Option",
          "Optional", "Box", "Vec", "dict", "Callable", "None", "null", "<", ">", "[", "]", "(", ")", ",", " ", "|",
          "?", "*", "&", "mut", "=>", "->", "fn", "func", "`1", ".", "::", "'", '"', "...", "[]", "out ", "in "]
LANGS = ["python", "typescript", "go", "java", "rust", "csharp", None]


def junk(rnd: random.Random) -> str:
    return "".join(rnd.choice(TOKENS) for _ in range(rnd.randint(0, 14)))


def well_formed(rnd: random.Random, depth: int = 0) -> str:
    """A type text that is well formed: Name, Name<A, B>, A | B, A[] ..."""
    name = rnd.choice(["Repo", "T", "int", "string", "List", "Task", "Box", "Option", "Vec", "Map"])
    roll = rnd.random()
    if depth < 3 and roll < 0.35:
        n = rnd.randint(1, 3)
        return f"{name}<{', '.join(well_formed(rnd, depth + 1) for _ in range(n))}>"
    if depth < 3 and roll < 0.45:
        return f"{well_formed(rnd, depth + 1)} | {well_formed(rnd, depth + 1)}"
    if depth < 3 and roll < 0.55:
        return f"{well_formed(rnd, depth + 1)}[]"
    return name


def test_type_helpers_never_throw_on_any_text():
    rnd = random.Random(1)
    ctx = Ctx("csharp", {"Repo", "Base"}, lambda t: {"Base"} if t == "Repo" else set(), {"T": None, "TResult": "Base"})
    for _ in range(3000):
        t, u, lang = junk(rnd), junk(rnd), rnd.choice(LANGS)
        clean(t), split(t), union(t), args_of(t, lang), element(t, rnd.choice(["iter", "index"]), lang)
        delegate_return(t), delegate_params(t), delegate_arity(t), mentions(t, {"T"})
        assert type_name(t, "Repo", lang) is None or isinstance(type_name(t, "Repo", lang), str)
        out: dict = {}
        unify(t, u, {"T", "TResult"}, out)
        assert compat_type(t, u, ctx) in (True, False, None)
        assert compat_lit(rnd.choice(["text", "number", "bool", "null"]), t, ctx, rnd.choice([None, "float"])) in (True, False, None)
        assert compat_lambda(rnd.randint(0, 3), rnd.choice([True, False, "void", "default", None]), t, ctx,
                             rnd.choice([None, u]), rnd.random() < 0.5, {"TResult"}) in (True, False, None)


def test_type_argument_lists_round_trip():
    rnd = random.Random(2)
    for _ in range(500):
        parts = [well_formed(rnd) for _ in range(rnd.randint(1, 4))]
        assert top_args(", ".join(parts)) == parts
        outer = rnd.choice(["Box", "List", "Map", "Pair"])
        assert split(f"{outer}<{', '.join(parts)}>") == (outer, parts)


def test_substitution_properties():
    rnd = random.Random(3)
    for _ in range(500):
        t = well_formed(rnd)
        assert substitute(t, {}) == t
        assert substitute(t, {"T": "T"}) == t
        replaced = substitute(t, {"T": "Repo"})
        assert not mentions(replaced, {"T"})
        assert replaced.count("Repo") == t.count("Repo") + len([1 for x in __import__("re").finditer(r"(?<![\w`])T(?![\w`])", t)])


def test_a_type_always_fits_itself_where_the_check_says_anything():
    rnd = random.Random(4)
    for lang in ("csharp", "java", "python", "typescript"):
        ctx = Ctx(lang, {"Repo", "Base"}, lambda t: set(), {})
        for _ in range(300):
            t = well_formed(rnd)
            assert compat_type(t, t, ctx) is not False, (lang, t)


SAMPLES = {
    "a.py": "import os\nfrom x import (a, b)\n\nclass A(B):\n    def f(self, x: int = 1) -> 'A':\n        return self.g(x)\n\n"
            "    @staticmethod\n    def g(*a, **k):\n        return [y for y in a if y]\n\ndef top():\n    A().f(2)\n",
    "a.ts": "import { a, type B } from './b'\nexport class C<T> extends D implements E {\n  constructor(private x: T) { super() }\n"
            "  m(a: number, ...r: string[]): T { return this.x }\n}\nexport const f = async (x?: C<number>) => x?.m(1)\n"
            "describe('s', () => { it('t', () => { f() }) })\n",
    "a.go": "package a\nimport (\n\t\"fmt\"\n\tb \"x/y\"\n)\ntype S struct{ r *R; T }\n"
            "func (s *S) M(a, b int) (int, error) { return s.r.N(a), nil }\nfunc F[T any](x T) T { fmt.Println(x); return x }\n",
    "A.java": "import java.util.*;\nclass A<T extends B> extends C implements D {\n  static final A X = new A();\n"
              "  <R> R get(Class<R> c, String... s) { for (var x : xs) { x.f(); } return null; }\n  enum E { ONE { void m() {} } }\n}\n",
    "a.rs": "use crate::{a::B, c as d};\npub struct S<T> { inner: T }\nimpl<T: Clone> S<T> {\n"
            "    pub fn get(&self) -> &T { &self.inner }\n    fn f<R>(x: impl Fn(u8) -> R) -> Option<R> { Some(x(1)) }\n}\n",
    "A.cs": "using System;\nnamespace N {\npublic static class E {\n  public static TB Add<TB>(this TB b, int t) where TB : Base { return b; }\n}\n"
            "class P<T> : Base, IFoo {\n  public static P<T> Empty { get; } = new();\n  public override void Run(Func<int, Task> f) { base.Run(f); }\n"
            "  public static implicit operator Func<int, T>(P<T> p) => null;\n}\n}\n",
}


def garble(rnd: random.Random, text: str) -> str:
    roll = rnd.random()
    if roll < 0.25:
        return text[:rnd.randint(0, len(text))]  # truncated
    chars = list(text)
    for _ in range(rnd.randint(1, 12)):
        op = rnd.random()
        i = rnd.randint(0, max(0, len(chars) - 1))
        if op < 0.4 and chars:
            del chars[i]
        elif op < 0.8:
            chars.insert(i, rnd.choice("{}()[]<>;:,.=\"'\n\t #/\\@`"))
        else:
            chars[i:i] = list(rnd.choice(["\x00", "\udcff".encode("utf-8", "surrogatepass").decode("latin-1"), "é", "\r"]))
    lines = "".join(chars).split("\n")
    if rnd.random() < 0.3:
        rnd.shuffle(lines)
    return "\n".join(lines)


@pytest.mark.parametrize("path", sorted(SAMPLES))
def test_extractors_survive_garbled_files(path):
    rnd = random.Random(zlib.crc32(path.encode()))  # not hash(): that changes from run to run
    for _ in range(150):
        text = garble(rnd, SAMPLES[path])
        defs, health, types = extract_full(path, text.encode("utf-8", "replace"))
        n = text.count("\n") + 1
        assert health in ("ok", "recovered", "partial")
        for d in defs:
            assert 1 <= d.start <= d.end <= n + 1, (path, d.qual, d.start, d.end, n)


@pytest.mark.parametrize("path, fam", [("a.py", "python"), ("a.ts", "js"), ("a.go", "go"), ("a.rs", "rust")])
def test_import_parsing_survives_garbled_files(path, fam):
    rnd = random.Random(7)
    layout = RepoLayout({"b.ts", "x/y/z.go", "src/a/b.rs", "x.py"}, go_module="x", crate_roots=[""])
    for _ in range(300):
        assert isinstance(parse_imports(path, garble(rnd, SAMPLES[path]), fam, layout), dict)
