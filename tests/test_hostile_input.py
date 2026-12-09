"""A PR is written by someone else: file names, sizes and code are theirs. These check that hostile input
costs prmap a file or a call, never the wrong code on screen, a hang or a crash."""

import subprocess
import time

import pytest

from conftest import make_repo, run
from prmap import gitio
from prmap.imports import RepoLayout, parse_imports
from prmap.langs import ParseTimeout, parse


def test_a_newline_in_a_file_name_cannot_swap_file_contents(tmp_path):
    # Reads used to be "rev:path\n" requests, so a name holding a newline split into two requests and
    # every later file showed the previous file's code.
    base = {"real.py": "def f():\n    return 1\n", "a\nb.py": "def decoy():\n    return 'decoy'\n"}
    head = {"real.py": "def f():\n    return 2\n", "a\nb.py": "def decoy():\n    return 'still decoy'\n"}
    m = run(make_repo(tmp_path / "r", base, head))
    f = next(b for b in m["boxes"] if b["qual"] == "f")
    assert (f["path"], f["status"]) == ("real.py", "modified")  # not shown under the other file's name
    assert "return 2" in str(f["diff"]) and "decoy" not in str(f["diff"])
    odd = [o for o in m["off_map"] if "\n" in o["path"]]
    assert odd and "control characters" in odd[0]["reason"]


def test_reads_stay_in_step_even_if_a_strange_name_got_through(tmp_path, monkeypatch):
    # The name filter is the first defence; reading by blob id is the second. Switch the first off.
    monkeypatch.setattr(gitio, "unusual", lambda path: False)
    base = {"real.py": "def f():\n    return 1\n", "a\nb.py": "def decoy():\n    return 'decoy'\n"}
    head = {"real.py": "def f():\n    return 2\n", "a\nb.py": "def decoy():\n    return 'still decoy'\n"}
    m = run(make_repo(tmp_path / "r", base, head))
    f = next(b for b in m["boxes"] if b["qual"] == "f")
    assert (f["path"], f["status"]) == ("real.py", "modified")  # not shown under the other file's name
    assert "return 2" in str(f["diff"]) and "decoy" not in str(f["diff"])


def test_an_oversized_file_says_it_was_not_read(tmp_path):
    big = "def backdoor():\n    return 1\n" + "x = 1\n" * 80_000  # over 400 KB
    base = {"evil.py": "def ok():\n    return 0\n"}
    head = {"evil.py": big}
    m = run(make_repo(tmp_path / "r", base, head))
    (entry,) = [o for o in m["off_map"] if o["path"] == "evil.py"]
    assert entry["reason"].startswith("too large to read")
    assert "evil.py" in m["partly_read"]["changed"]


@pytest.mark.parametrize("path, fam, text", [
    ("a.ts", "js", "import" + " " * 4000),
    ("a.ts", "js", "import " * 120_000),
    ("a.go", "go", "import (\n" * 80_000 + ")"),
    ("a.rs", "rust", "use a::b\n" * 50_000 + ";"),
    ("a.py", "python", "from x import (\n" * 50_000),
])
def test_import_parsing_stays_fast_on_crafted_files(path, fam, text):
    start = time.time()
    parse_imports(path, text, fam, RepoLayout(set()))
    assert time.time() - start < 5  # unbounded, the larger of these took 15 s to minutes


def test_a_slow_parse_is_cut_off():
    slow = ("def f():\n    if x:\n        pass\n" + "    # c\n" * 40_000).encode()  # about 24 s unbounded
    start = time.time()
    with pytest.raises(ParseTimeout):
        parse("python", slow, seconds=0.3)
    assert time.time() - start < 10  # unbounded: about 24 s


def test_a_very_long_call_chain_does_not_crash(tmp_path):
    chain = "x" + ".a()" * 3000
    base = {"lib.py": "class A:\n    def a(self):\n        return self\n", "use.py": f"def run(x: A):\n    return {chain}\n"}
    head = dict(base, **{"lib.py": "class A:\n    def a(self):\n        return A()\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert any(b["qual"] == "A.a" for b in m["boxes"])


def test_names_prmap_refuses():
    assert gitio.unusual("a\nb.py") and gitio.unusual("a\rb.py") and gitio.unusual("caf\udce9.py")
    assert not gitio.unusual("src/café.py")
    assert gitio.SLUG.match("honojs/hono") and gitio.SLUG.match("a-b/c.d_e")
    assert not gitio.SLUG.match("../x") and not gitio.SLUG.match("a/..") and not gitio.SLUG.match("a/b/c")


def test_prefetch_downloads_blobs_without_writing_files(tmp_path):
    src = make_repo(tmp_path / "src", {"a.py": "def f():\n    return 1\n"}, {"a.py": "def f():\n    return 2\n"})
    subprocess.run(["git", "-C", str(src), "config", "uploadpack.allowFilter", "true"], check=True)
    dst = tmp_path / "dst"
    subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", "--no-checkout", src.as_uri(), str(dst)], check=True)
    head = gitio.rev_parse(dst, "origin/feature")
    gitio.prefetch(dst, head)
    left = subprocess.run(["git", "-C", str(dst), "rev-list", "--objects", "--missing=print", head],
                          capture_output=True, text=True).stdout
    assert "?" not in left  # every blob is here now
    assert [p.name for p in dst.iterdir()] == [".git"]  # and no file of the PR's was written
