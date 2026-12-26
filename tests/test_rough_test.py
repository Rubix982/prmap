"""The many-PR check must see a call when there is one: its first version never matched `name(x)` on a Mac, and
so found almost nothing wrong."""

import sys
from pathlib import Path

import pytest

from conftest import git, make_repo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from rough_test import defined_once, looks_called  # noqa: E402

CASES = {
    "python": ("a.py", "def save_it(x):\n    return x\n\ndef other():\n    return save_it(1)\n"),
    "go": ("a.go", "package a\nfunc (r *R) save_it(x int) int {\n\treturn x\n}\nfunc other(r *R) int { return r.save_it(1) }\n"),
    "rust": ("a.rs", "pub fn save_it(x: i32) -> i32 {\n    x\n}\nfn other() -> i32 { save_it(1) }\n"),
    "java": ("A.java", "class A { int save_it(int x) {\n return x;\n }\n int other() { return save_it(1); }\n}\n"),
    "csharp": ("A.cs", "class A { int save_it(int x) {\n return x;\n }\n int other() { return this.save_it(1); }\n}\n"),
    "typescript": ("a.ts", "class A {\n save_it(x: number) {\n  return x\n }\n other() { return this.save_it(1) }\n}\n"),
}


@pytest.mark.parametrize("lang", CASES)
def test_it_sees_the_call_and_the_one_definition(tmp_path, lang):
    path, src = CASES[lang]
    repo = make_repo(tmp_path / "r", {"README.md": "x"}, {path: src})
    line = next(i for i, x in enumerate(src.split("\n"), 1) if "save_it" in x)
    box = {"qual": "A.save_it", "lang": lang, "kind": "method", "container": "A", "path": path, "line": line, "end": line + 1}
    seen = looks_called(repo, git(repo, "rev-parse", "feature").strip(), box)
    assert len(seen) == 1 and "save_it(1)" in seen[0]
    assert defined_once(repo, "feature", box)
