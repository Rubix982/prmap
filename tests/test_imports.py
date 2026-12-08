"""Calls matched through the caller's imports, per language."""

from conftest import box, make_repo, run


def _callers(m, qual, path=None):
    b = next(b for b in m["boxes"] if b["qual"] == qual and (path is None or b["path"] == path))
    return sorted((c["name"], c["confidence"]) for c in b["callers"])


def test_python_imports_pick_the_right_function_among_namesakes(tmp_path):
    base = {"src/shop/billing.py": "def total(x):\n    return x\n",
            "src/shop/reports.py": "def total(x):\n    return -x\n",
            "src/shop/api.py": "from shop.billing import total\nfrom .reports import total as report_total\n\n\n"
                               "def bill():\n    return total(1)\n\n\ndef report():\n    return report_total(2)\n"}
    head = dict(base, **{"src/shop/billing.py": "def total(x):\n    return x + 1\n",
                         "src/shop/reports.py": "def total(x):\n    return -x - 1\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "total", "src/shop/billing.py") == [("bill", "sure")]
    assert _callers(m, "total", "src/shop/reports.py") == [("report", "sure")]


def test_python_module_alias(tmp_path):
    base = {"pkg/util.py": "def helper():\n    return 1\n",
            "pkg/other.py": "def helper():\n    return 2\n",
            "app.py": "from pkg import util\n\n\ndef go():\n    return util.helper()\n"}
    head = dict(base, **{"pkg/util.py": "def helper():\n    return 3\n", "pkg/other.py": "def helper():\n    return 4\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "helper", "pkg/util.py") == [("go", "sure")]
    assert _callers(m, "helper", "pkg/other.py") == []


def test_a_name_imported_from_outside_the_repo_is_not_linked(tmp_path):
    base = {"src/reset.ts": "export function reset() { return 1 }\n",
            "src/app.ts": "import { reset } from 'some-lib'\nexport function go() { return reset() }\n"}
    head = dict(base, **{"src/reset.ts": "export function reset() { return 2 }\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "reset") == []


def test_js_imports_follow_an_index_reexport(tmp_path):
    base = {"src/lib/format.ts": "export function formatPrice(n: number) { return '$' + n }\n",
            "src/lib/index.ts": "export { formatPrice } from './format'\n",
            "src/other/format.ts": "export function formatPrice(n: number) { return n + ' EUR' }\n",
            "src/app.tsx": "import { formatPrice } from './lib'\nexport function Price() { return formatPrice(1) }\n"}
    head = dict(base, **{"src/lib/format.ts": "export function formatPrice(n: number) { return '$' + n.toFixed(2) }\n",
                         "src/other/format.ts": "export function formatPrice(n: number) { return n.toFixed(2) + ' EUR' }\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "formatPrice", "src/lib/format.ts") == [("Price", "sure")]
    assert _callers(m, "formatPrice", "src/other/format.ts") == []


def test_go_imports_use_the_module_path(tmp_path):
    base = {"go.mod": "module example.com/shop\n\ngo 1.22\n",
            "internal/tax/tax.go": "package tax\nfunc Rate(r string) float64 { return 0.1 }\n",
            "internal/promo/tax.go": "package tax\nfunc Rate(r string) float64 { return 0.2 }\n",
            "cmd/main.go": "package main\nimport (\n\t\"fmt\"\n\t\"example.com/shop/internal/tax\"\n)\n"
                           "func main() { fmt.Println(tax.Rate(\"US\")) }\n"}
    head = dict(base, **{"internal/tax/tax.go": base["internal/tax/tax.go"].replace("0.1", "0.15"),
                         "internal/promo/tax.go": base["internal/promo/tax.go"].replace("0.2", "0.25")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Rate", "internal/tax/tax.go") == [("main", "sure")]
    assert _callers(m, "Rate", "internal/promo/tax.go") == []


def test_rust_use_crate_paths(tmp_path):
    base = {"Cargo.toml": "[package]\nname='x'\n",
            "src/lib.rs": "mod a;\nmod b;\nmod app;\n",
            "src/a.rs": "pub fn build() -> u8 { 1 }\n",
            "src/b.rs": "pub fn build() -> u8 { 2 }\n",
            "src/app.rs": "use crate::a::build;\npub fn run() -> u8 { build() }\n"}
    head = dict(base, **{"src/a.rs": "pub fn build() -> u8 { 3 }\n", "src/b.rs": "pub fn build() -> u8 { 4 }\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "build", "src/a.rs") == [("run", "sure")]
    assert _callers(m, "build", "src/b.rs") == []


def test_a_declared_variable_type_picks_the_class(tmp_path):
    # Two classes with a `save`; the receiver's declared type decides.
    cls = ("class Repo {\n    public void Save(Order o) { }\n}\nclass Cache {\n    public void Save(Order o) { }\n}\n")
    base = {"src/Store.cs": cls,
            "src/Svc.cs": "class Svc {\n    private readonly Repo _repo;\n"
                          "    void A(Cache cache, Order o) { cache.Save(o); }\n"
                          "    void B(Order o) { _repo.Save(o); }\n"
                          "    void C(Order o) { var r = new Repo(); r.Save(o); }\n}\n"}
    head = dict(base, **{"src/Store.cs": cls.replace("{ }", "{ Log(); }")})
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.Save") == [("Svc.B", "sure"), ("Svc.C", "sure")]
    assert _callers(m, "Cache.Save") == [("Svc.A", "sure")]


def test_python_self_fields_and_rust_self_parameters(tmp_path):
    base = {"svc.py": "class Repo:\n    def put(self, x):\n        return x\n\n\nclass Cache:\n    def put(self, x):\n        return x\n\n\n"
                      "class Svc:\n    def __init__(self):\n        self.repo = Repo()\n\n    def go(self):\n        return self.repo.put(1)\n"}
    head = {"svc.py": base["svc.py"].replace("return x\n", "return x + 1\n")}
    m = run(make_repo(tmp_path / "r", base, head))
    assert _callers(m, "Repo.put") == [("Svc.go", "sure")]
    assert _callers(m, "Cache.put") == []
