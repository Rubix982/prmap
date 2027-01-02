"""trial.py on a project small enough to know every answer.   python -m pytest test_trial.py"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("coverage")  # the trial needs it, and prmap's own tests do not

OLD = "def f(x):\n    return x\n"
NEW = '''import os


def f(x):
    """Doubles."""
    y = 1
    if x < 0:
        return 0
    try:
        z = int(x)
    except ValueError:
        z = 7
    return z * 2 if x or False else 0


def never(y):
    return y


def g(x):
    return sorted(x, reverse=False)
'''
TESTS = "from m import f, g\n\n\ndef test_f():\n    assert f(2) == 4\n    assert f(-1) == 0\n    assert f(3.5) == 6\n\n\ndef test_g():\n    assert g([2, 1]) == [1, 2]\n"


def test_what_can_go_is_flagged_and_nothing_else(tmp_path):
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)

    def git(*a):
        return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@localhost", *a], cwd=repo, check=True, capture_output=True)
    git("init", "-q")
    (repo / "m.py").write_text(OLD)
    (repo / "conftest.py").write_text("")
    (repo / "tests/test_m.py").write_text(TESTS.replace("import f, g", "import f").split("\n\n\ndef test_g")[0].split("\n    assert f(-1)")[0] + "\n")
    git("add", ".")
    git("commit", "-qm", "a")
    (repo / "m.py").write_text(NEW)
    (repo / "tests/test_m.py").write_text(TESTS)
    git("add", ".")
    git("commit", "-qm", "b")
    script = Path(__file__).with_name("trial.py")
    r = subprocess.run([sys.executable, script, repo, "HEAD~1", "HEAD", tmp_path / "out", "--paths", "m.py", "--workers", "2"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = [json.loads(x) for x in open(tmp_path / "out")]
    got = {v: sorted((x["lines"][0], x["what"]) for x in rows if x["verdict"] == v) for v in ("flagged", "unknown")}
    assert got["flagged"] == [(1, "remove"), (6, "remove"), (13, "always z * 2"), (13, "drop False"), (21, "drop argument reverse=False")]
    assert got["unknown"] == [(9, "remove"), (9, "remove the try, keep its body"), (12, "remove"), (16, "remove"), (17, "remove")]
    assert not (repo / "cov.json").exists()
