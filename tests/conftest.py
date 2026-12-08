import importlib.util
import subprocess
import textwrap
from pathlib import Path

import pytest

from prmap.analyze import analyze

ROOT = Path(__file__).resolve().parents[1]


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def write_tree(root: Path, files: dict[str, str]) -> None:
    for p in root.rglob("*"):
        if p.is_file() and ".git" not in p.parts:
            p.unlink()
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip("\n"))


def make_repo(root: Path, base: dict[str, str], head: dict[str, str]) -> Path:
    """A repo with `main` (base files) and `feature` (head files), one commit each."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    write_tree(root, base)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "checkout", "-q", "-b", "feature")
    write_tree(root, head)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "head")
    git(root, "checkout", "-q", "main")
    return root


def run(repo: Path, base="main", head="feature", **kw) -> dict:
    meta = {"title": "t", "pr": None, "url": None, "author": None, "slug": None,
            "base_label": base, "head_label": head, "repo_name": repo.name}
    return analyze(repo, base, head, meta, **kw)


def box(model: dict, qual: str, status: str | None = None) -> dict:
    hits = [b for b in model["boxes"] if b["qual"] == qual and (status is None or b["status"] == status)]
    assert len(hits) == 1, f"expected one box {qual!r} ({status}), found {[(b['qual'], b['status']) for b in hits]}"
    return hits[0]


@pytest.fixture(scope="session")
def demo_model(tmp_path_factory) -> dict:
    spec = importlib.util.spec_from_file_location("make_demo", ROOT / "examples" / "make_demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    root = tmp_path_factory.mktemp("demo") / "shop"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    demo.write(root, demo.BASE)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "checkout", "-q", "-b", "rate-limit-checkout")
    demo.write(root, demo.HEAD)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "head")
    return run(root, "main", "rate-limit-checkout")
