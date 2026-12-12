"""Name resolution between look-alike definitions, large PRs, and the command itself."""

import pytest
from conftest import box, git, make_repo, run

from prmap import analyze, cli, gitio

PARSER = "class Parser:\n    def reset(self):\n        return {}\n"
PARSER2 = "class Parser:\n    def reset(self):\n        return {'fresh': True}\n"


def test_nearest_definition_wins_between_parallel_packages(tmp_path):
    # httpx: src/httpx and src/ahttpx hold classes with the same names; a call in one
    # package was linked to both.
    base = {
        "src/sync/parser.py": PARSER,
        "src/aio/parser.py": PARSER,
        "src/sync/server.py": "def handle(p):\n    p.reset()\n",
        "src/aio/server.py": "async def handle(p):\n    await p.reset()\n",
    }
    head = dict(base, **{"src/sync/parser.py": PARSER2, "src/aio/parser.py": PARSER2})
    m = run(make_repo(tmp_path / "r", base, head))
    by_path = {b["path"]: b for b in m["boxes"] if b["qual"] == "Parser.reset"}
    assert [c["path"] for c in by_path["src/sync/parser.py"]["callers"]] == ["src/sync/server.py"]
    assert [c["path"] for c in by_path["src/aio/parser.py"]["callers"]] == ["src/aio/server.py"]


def test_a_variable_named_after_its_class_picks_that_class(tmp_path):
    # hono: factory.defineMiddleware() was linked to the top-level defineMiddleware, not Factory's.
    base = {
        "src/factory.py": "class Factory:\n    def make(self):\n        return 1\n",
        "src/make.py": "def make():\n    return 2\n",
        "src/use.py": "def go(factory):\n    return factory.make()\n",
    }
    head = dict(base, **{"src/factory.py": "class Factory:\n    def make(self):\n        return 3\n",
                         "src/make.py": "def make():\n    return 4\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert [c["name"] for c in box(m, "Factory.make")["callers"]] == ["go"]
    assert box(m, "make")["callers"] == []


def test_a_crowded_component_splits_into_its_folders(tmp_path):
    # hono v5: 855 boxes landed in one `src` component.
    head = {f"src/m{i}/mod.py": "".join(f"def f{i}_{j}():\n    return {j}\n\n\n" for j in range(5))
            for i in range(12)}
    head["lib/x.py"] = "def x():\n    return 0\n"
    m = run(make_repo(tmp_path / "r", {"README.md": "x\n"}, head))
    sizes = {c["name"]: sum(len(f["boxes"]) for f in c["files"]) for c in m["components"]}
    assert max(sizes.values()) <= analyze.MAX_COMPONENT_BOXES
    assert "src/m0" in sizes and "lib" in sizes


def test_outside_callers_are_capped_in_total_but_all_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(analyze, "MAX_CONTEXT_BOXES", 2)
    callers = "".join(f"def c{i}():\n    return target()\n\n\n" for i in range(5))
    base = {"a.py": "def target():\n    return 1\n", "b.py": "from a import target\n\n\n" + callers}
    head = dict(base, **{"a.py": "def target():\n    return 2\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert sum(b["status"] == "context" for b in m["boxes"]) == 2
    assert len(box(m, "target")["callers"]) == 5


def test_the_command_writes_a_page(tmp_path):
    repo = make_repo(tmp_path / "r", {"a.py": "def f():\n    return 1\n"}, {"a.py": "def f():\n    return 2\n"})
    out = tmp_path / "map.html"
    assert cli.main(["--repo", str(repo), "--base", "main", "--head", "feature", "--no-open", "-o", str(out)]) == 0
    page = out.read_text()
    assert '"qual":"f"' in page and "Content-Security-Policy" in page


def test_redraw_gives_an_old_map_file_the_current_look(tmp_path, demo_model):
    from prmap.render import model_of, render
    old = tmp_path / "old.html"
    current = render(demo_model)
    # An older file: different markup around the same data block.
    data = current[current.index('<script id="prmap-data"'):]
    data = data[:data.index("</script>") + len("</script>")]
    old.write_text(f"<!DOCTYPE html><html><body><p>an older look</p>{data}</body></html>", encoding="utf-8")
    assert model_of(old.read_text()) == demo_model
    assert cli.main(["redraw", str(old)]) == 0
    assert old.read_text() == current
    stray = tmp_path / "notes.html"
    stray.write_text("<p>not a map</p>")
    assert cli.main(["redraw", str(stray)]) == 1
    assert stray.read_text() == "<p>not a map</p>"


def test_the_command_reports_a_bad_ref_instead_of_crashing(tmp_path, capsys):
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    assert cli.main(["--repo", str(repo), "--base", "nope", "--no-open"]) == 1
    assert "nope" in capsys.readouterr().err


def test_clear_cache_deletes_only_the_cache(tmp_path, monkeypatch):
    cache = tmp_path / "cache" / "prmap"
    (cache / "o" / "r").mkdir(parents=True)
    (cache / "o" / "r" / "f").write_text("x" * 1000)
    keep = tmp_path / "cache" / "other"
    keep.mkdir()
    monkeypatch.setattr(cli, "CACHE", cache)
    assert cli.main(["--clear-cache"]) == 0
    assert not cache.exists() and keep.exists()


def test_pr_refs_are_removed_from_a_users_repo(tmp_path):
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    git(repo, "update-ref", "refs/prmap/pr-7/head", "feature")
    git(repo, "update-ref", "refs/prmap/pr-7/base", "main")
    gitio.drop_pr_refs(repo, gitio.PullRequest(7, "t", "u", "a", "main", "feature", "o/r"))
    assert git(repo, "for-each-ref", "refs/prmap/").strip() == ""


def test_a_silent_command_times_out_with_a_plain_message():
    with pytest.raises(gitio.GitError, match="no answer"):
        gitio.run(["sleep", "5"], timeout=0.3)


def test_git_signs_in_to_github_as_gh_does(tmp_path, monkeypatch):
    # `gh repo clone` lends git gh's login for the clone only; every later fetch of a private repo needs it too.
    fake_gh = tmp_path / "bin" / "gh"
    fake_gh.parent.mkdir()
    fake_gh.write_text("#!/bin/sh\n[ \"$1 $2 $3\" = 'auth git-credential get' ] && printf 'username=x-access-token\\npassword=gho_fake\\n'\n")
    fake_gh.chmod(0o755)
    real_which = gitio.shutil.which
    monkeypatch.setattr(gitio.shutil, "which", lambda name: str(fake_gh) if name == "gh" else real_which(name))
    repo = make_repo(tmp_path / "r", {"a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    out = gitio.git(repo, "credential", "fill", stdin=b"protocol=https\nhost=github.com\npath=acme/private.git\n\n")
    assert "password=gho_fake" in out
    assert gitio.git_env()["GIT_TERMINAL_PROMPT"] == "0"  # no login: fail at once, never wait on a prompt


def test_a_refused_fetch_says_how_to_check_the_login():
    err = gitio._failed("git fetch origin", "remote: Repository not found.\nfatal: repository not found")
    assert "gh auth status" in str(err) and "single sign-on" in str(err)
    sso = gitio._failed("gh pr view 7", "GraphQL: Resource protected by organization SAML enforcement.")
    assert "single sign-on" in str(sso)
    assert "gh auth status" not in str(gitio._failed("git cat-file", "fatal: bad object 4031aa"))


def test_a_crowded_flat_folder_splits_into_a_card_per_file():
    # httpx#3927: one flat package, 67 changed methods in 10 files, was one card. Past 25 changed methods
    # in at least 4 files, each file with changes becomes its own component; files that only call into the
    # change stay together under the folder's name. Small changes keep one card per folder.
    touched = {f"httpx/_m{i}.py": 7 for i in range(5)}
    comps = analyze.assign_components(touched, ["httpx/_content.py", "httpx/_m0.py"], None)
    assert {comps[p] for p in touched} == set(touched)
    assert comps["httpx/_content.py"] == "httpx"
    small = analyze.assign_components({f"httpx/_m{i}.py": 2 for i in range(5)}, [], None)
    assert set(small.values()) == {"httpx"}
