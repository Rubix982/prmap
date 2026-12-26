"""What a batch of merged Python pull requests showed: a union of types, a command's rewritten signature, a method the
standard library has too, and calls that could not be told apart being passed over in silence."""
import pytest
from conftest import make_repo, run

from prmap.text import as_text

THREE = """
class H1:
    def retire(self, within): pass
class H2:
    def retire(self, within): pass
class H3:
    def retire(self, within): pass
class Sender:
    def retire(self, within): pass
"""


def _map(tmp_path, base: dict, head: dict) -> dict:
    return run(make_repo(tmp_path / "r", base, head))


def _callers(m: dict) -> dict:
    return {b["qual"]: {c["name"]: c["confidence"] for c in b["callers"]} for b in m["boxes"] if b["callers"]}


@pytest.mark.parametrize("alias", ["Protocols: TypeAlias = (\n    H1 | H2 | H3\n)", "Protocols = Union[H1, H2, H3]", None])
def test_a_union_may_be_any_of_its_types(tmp_path, alias):  # uvicorn #3283
    t = "Protocols" if alias else "H1 | H2 | H3"
    code = THREE + (alias or "") + f"""
class State:
    def __init__(self):
        self.connections: set[{t}] = set()
class Server:
    def __init__(self):
        self.state = State()
    def stop(self):
        for c in list(self.state.connections):
            c.retire(within=1)
"""
    got = _callers(_map(tmp_path, {"r.md": "x"}, {"r.md": "x", "a.py": code}))
    assert {k: v for k, v in got.items() if k.endswith(".retire")} == {f"H{i}.retire": {"Server.stop": "likely"} for i in (1, 2, 3)}


def test_a_command_is_not_called_as_it_is_written(tmp_path):  # uvicorn #3283
    old = "import click\n@click.command()\n@click.option('--host')\ndef main(host): pass\nif __name__ == '__main__':\n    main()\n"
    m = _map(tmp_path, {"a.py": old}, {"a.py": old.replace("main(host)", "main(host, port)")})
    (b,) = [b for b in m["boxes"] if b["qual"] == "main"]
    assert b["callers"] and b["callers"][0]["fit"] is None


@pytest.mark.parametrize("name", ["Wrapper", "TextWrapper"])  # click's own has the library's name
def test_a_removed_method_its_outside_base_may_have(tmp_path, name):  # click #3902
    old = """import textwrap
class Wrapper(textwrap.TextWrapper):
    def _handle(self, x): return x
    def go(self): return self._handle(1)
class Alone:
    def _run(self, x): return x
    def go(self): return self._run(1)
"""
    old = old.replace("class Wrapper", f"class {name}")
    new = old.replace("    def _handle(self, x): return x\n", "").replace("    def _run(self, x): return x\n", "")
    m = _map(tmp_path, {"a.py": old}, {"a.py": new})
    got = _callers(m)
    assert got[f"{name}._handle"] == {f"{name}.go": "likely"} and got["Alone._run"] == {"Alone.go": "sure"}
    assert "TextWrapper" in next(b for b in m["boxes"] if b["qual"] == f"{name}._handle")["callers"][0]["why"]


def test_calls_that_cannot_be_told_apart_are_said(tmp_path):
    code = THREE + "def stop(c):\n    c.retire(1)\ndef other(c):\n    c.retire()\n"
    m = _map(tmp_path, {"r.md": "x"}, {"r.md": "x", "a.py": code})
    (b,) = [b for b in m["boxes"] if b["qual"] == "H1.retire"]
    assert b["unclear"] == {"count": 1, "at": [{"path": "a.py", "line": 10}]}  # not the one that does not fit
    assert "no callers found, but 1 call to a method of this name could not be told apart: a.py:10" in as_text(m)


def test_a_module_or_known_type_is_not_unclear(tmp_path):
    code = "import os\nclass A:\n    def environ(self): pass\ndef go():\n    os.environ()\n    x = []\n    x.environ()\n"
    m = _map(tmp_path, {"r.md": "x"}, {"r.md": "x", "a.py": code})
    assert next(b for b in m["boxes"] if b["qual"] == "A.environ")["unclear"] is None
