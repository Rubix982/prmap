"""The behaviour difference of a changed method: what it can return and raise, and the fields it writes, read
from its old and new code."""

import pytest

from conftest import box, make_repo, run
from prmap.behaviour import diff, exception_name
from prmap.highlight import highlight
from prmap.langs import extract
from prmap.text import as_text

SAME_CHANGE = {
    "python": ("a.py", "class S:\n    def put(self, x):\n        return x\n",
               "class S:\n    def put(self, x):\n        if x < 0:\n            raise ValueError('neg')\n"
               "        self.count = x\n        return x * 2\n", "raise ValueError('neg')", "self.count"),
    "java": ("S.java", "class S { int put(int x) { return x; } }",
             "class S { int put(int x) { if (x < 0) throw new IllegalArgumentException(\"neg\"); this.count = x; return x * 2; } }",
             'throw new IllegalArgumentException("neg")', "this.count"),
    "csharp": ("S.cs", "class S { int Put(int x) { return x; } }",
               "class S { int Put(int x) { if (x < 0) { throw new ArgumentException(\"neg\"); } this.count = x; return x * 2; } }",
               'throw new ArgumentException("neg")', "this.count"),
    "typescript": ("s.ts", "class S { put(x: number) { return x } }",
                   "class S { put(x: number) { if (x < 0) { throw new Error('neg') } this.count = x; return x * 2 } }",
                   "throw new Error('neg')", "this.count"),
    "go": ("s.go", "package s\nfunc (s *S) Put(x int) int {\n return x\n}\n",
           "package s\nfunc (s *S) Put(x int) int {\n if x < 0 { panic(\"neg\") }\n s.count = x\n return x * 2\n}\n",
           'panic("neg")', "s.count"),
    "rust": ("s.rs", "impl S {\n fn put(&mut self, x: i32) -> i32 {\n  x\n }\n}\n",
             "impl S {\n fn put(&mut self, x: i32) -> i32 {\n  if x < 0 { panic!(\"neg\"); }\n  self.count = x;\n  x * 2\n }\n}\n",
             'panic!("neg")', "self.count"),
}


def put(path, src):
    return next(d for d in extract(path, src.encode()) if d.name.lower() == "put")


@pytest.mark.parametrize("lang", sorted(SAME_CHANGE))
def test_the_same_change_reads_the_same_in_every_language(lang):
    path, old, new, raised, field = SAME_CHANGE[lang]
    assert diff(put(path, old), put(path, new)) == {
        "raises": {"before": [], "now": [f"{raised} when x < 0"]},
        "returns": {"before": ["x"], "now": ["x * 2"]},
        "writes": {"before": [], "now": [field]},
    }


def test_nothing_differs_and_names_of_what_is_raised():
    same = put("a.py", "def put(x):\n    return x\n")
    assert diff(same, same) is None
    assert exception_name('raise ProtocolError("bad", request=r) when "=" not in s') == "ProtocolError"
    assert exception_name('throw new IllegalStateException("x")') == "IllegalStateException"
    assert exception_name('panic!("neg")') == "panic!"


def test_a_call_over_several_lines_reads_as_one():
    old = put("a.py", "def put(x):\n    return x\n")
    new = put("a.py", "def put(x):\n    if not x:\n        raise ValueError(\n            'empty',\n        )\n    return x\n")
    assert diff(old, new)["raises"]["now"] == ["raise ValueError('empty') when not x"]


def test_the_demo_says_what_its_changed_methods_now_do(demo_model):
    assert box(demo_model, "checkout")["behaviour"] == {"returns": {"before": [], "now": [
        '{"error": "too many checkouts, try again in a minute"}, 429 when not LIMITER.allow(_client_key(request))']}}
    assert box(demo_model, "OrderService.create_order")["behaviour"]["returns"]["now"] == ["existing when existing"]
    text = as_text(demo_model)
    assert "  now returns: existing when existing" in text
    assert "  returned before: amount when coupon is None" in text


def test_csharp_else_branches_are_read():
    old = "class S {\n int Put(int x) {\n#if NET8\n  return x;\n#else\n  return 1;\n#endif\n }\n}\n"
    new = old.replace("return 1;", 'throw new ArgumentException("neg");')
    a, b = (next(d for d in extract("S.cs", t.encode()) if d.name == "Put") for t in (old, new))
    assert diff(a, b)["raises"]["now"] == ['throw new ArgumentException("neg")']
    line = highlight("S.cs", new.encode())[6]
    assert any(cls == "st" for _, _, cls in line)


# lang -> a method, and the same one with a function inside that returns a failure, raises, and is handed on
INSIDE = {
    "python": ("def f(self, x):\n    return x\n",
               "def f(self, x):\n    def inner(y):\n        if y:\n            raise KeyError(y)\n        return None\n    on(inner)\n    return x\n"),
    "javascript": ("function f(x) { return x }\n",
                   "function f(x) {\n  on(() => { if (x) throw new Error('no'); return null })\n  on(function () { return false })\n"
                   "  function* g() { return null }\n  return x\n}\n"),
    "typescript": ("const f = (x: number) => { return x }\n",
                   "const f = (x: number) => {\n  const ok = (() => { try { return g(x) } catch { return false } })()\n  return x\n}\n"),
    "go": ("package a\n\nfunc f(x int) {\n\ton(x)\n}\n",
           "package a\n\nfunc f(x int) {\n\ton(x)\n\ton(func() error {\n\t\tif x > 1 {\n\t\t\tpanic(x)\n\t\t}\n\t\treturn err\n\t})\n}\n"),
    "rust": ("fn f(x: i32) -> i32 {\n    return x;\n}\n",
             "fn f(x: i32) -> i32 {\n    fn g() -> R { return Err(1); }\n    on(|y| { if y { panic!(\"no\") } return None; });\n    spawn(async move { return None; });\n    return x;\n}\n"),
    "java": ("class A {\n  int f(int x) { return x; }\n}\n",
             "class A {\n  int f(int x) {\n    on(() -> { if (x > 1) { throw new E(); } return null; });\n"
             "    on(new T() { public Object get() { return null; } });\n    return x;\n  }\n}\n"),
    "csharp": ("class A {\n  int F(int x) { return x; }\n}\n",
               "class A {\n  int F(int x) {\n    On(() => { if (x > 1) { throw new E(); } return null; });\n    bool G() { return false; }\n"
               "    On(delegate { return null; });\n    return x;\n  }\n}\n"),
}
ENDS = {"python": "py", "javascript": "js", "typescript": "ts", "go": "go", "rust": "rs", "java": "java", "csharp": "cs"}


@pytest.mark.parametrize("lang", sorted(INSIDE))
def test_what_a_function_inside_returns_or_raises_is_not_the_methods(tmp_path, lang):
    old, new = INSIDE[lang]
    path = f"a.{ENDS[lang]}"
    model = run(make_repo(tmp_path / "r", {path: old}, {path: new}))
    (b,) = [b for b in model["boxes"] if b["status"] == "modified" and b["name"].lower() == "f"]
    assert b["behaviour"] is None and b["can_now"] == []


def test_a_lambda_in_a_property_is_not_the_property(tmp_path):
    old = "class A {\n  int P { get { return 1; } }\n}\n"
    model = run(make_repo(tmp_path / "r", {"a.cs": old}, {"a.cs": old.replace("{ return 1; }", "{ On(() => { return null; }); return 2; }")}))
    (b,) = [b for b in model["boxes"] if b["status"] == "modified"]
    assert b["behaviour"]["returns"] == {"before": ["1"], "now": ["2"]} and b["can_now"] == []


def test_a_field_written_in_a_function_inside_still_counts(tmp_path):
    old = "class A {\n  f(x) { on(() => { this.n = x }) }\n}\n"
    model = run(make_repo(tmp_path / "r", {"a.js": old}, {"a.js": old.replace("this.n = x", "log(x)")}))
    (b,) = [b for b in model["boxes"] if b["status"] == "modified"]
    assert b["behaviour"]["writes"]["before"] == ["this.n"]


@pytest.mark.parametrize("path, old, new", [
    ("a.py", "class A:\n    @on(lambda: 1)\n    def f(self, x):\n        return x\n", ("return x", "raise KeyError(x)")),
    ("a.ts", "class A {\n  @Field(() => User)\n  f(x: number) { return x }\n}\n", ("return x", "throw new KeyError(x)")),
])
def test_a_lambda_in_a_decorator_is_not_the_method(tmp_path, path, old, new):
    model = run(make_repo(tmp_path / "r", {path: old}, {path: old.replace(*new)}))
    (b,) = [b for b in model["boxes"] if b["status"] == "modified"]
    assert b["behaviour"]["returns"]["before"] == ["x"] and b["can_now"] == [["raise", "KeyError(x)", ""]]
