"""One test per bug found by hand on real PRs, so each is only ever found once."""

import subprocess

from conftest import box, git, make_repo, run

from prmap import gitio


def test_removed_function_with_a_live_namesake_is_not_still_called(tmp_path):
    # hono #5693: a removed `compose` was flagged as still called, but the calls were to
    # another `compose` that the PR did not touch.
    base = {
        "pkg/old.py": "def compose(x):\n    return x\n\n\ndef keep():\n    return 1\n",
        "pkg/live.py": "def compose(x):\n    return [x]\n",
        "pkg/use.py": "from pkg.live import compose\n\n\ndef run():\n    return compose(1)\n",
    }
    head = dict(base, **{"pkg/old.py": "def keep():\n    return 1\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    gone = box(m, "compose", "deleted")
    assert gone["path"] == "pkg/old.py"
    assert gone["callers"] == []
    assert not m["hints"]


def test_removed_function_with_a_unique_name_is_still_called(tmp_path):
    # The positive control for the test above.
    base = {
        "pkg/old.py": "def legacy(x):\n    return x\n\n\ndef keep():\n    return 1\n",
        "pkg/use.py": "from pkg.old import legacy\n\n\ndef run():\n    return legacy(1)\n",
    }
    head = dict(base, **{"pkg/old.py": "def keep():\n    return 1\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert [c["name"] for c in box(m, "legacy", "deleted")["callers"]] == ["run"]
    assert m["hints"][0]["level"] == "danger"


JS_BASE = {
    "src/sum.ts": "export function sum(a: number, b: number) {\n  return a + b;\n}\n",
    "src/other.test.ts": 'test("passes c along", () => {\n  run(c);\n});\n',
}
JS_HEAD = {
    "src/sum.ts": "export function sum(a: number, b: number) {\n  return a + b + 0;\n}\n",
    "src/sum.test.ts": '''
        describe("sum", () => {
          const c = () => 1;
          const api = { handler() { return 1; } };
          it("adds two numbers", () => {
            expect(sum(1, 2)).toBe(3);
          });
        });
    ''',
    "src/other.test.ts": JS_BASE["src/other.test.ts"],
}


def test_js_test_blocks_are_named_callers(tmp_path):
    m = run(make_repo(tmp_path / "r", JS_BASE, JS_HEAD))
    case = box(m, "sum › adds two numbers")
    assert case["kind"] == "test" and case["test"]
    assert "sum › adds two numbers" in {c["name"] for c in box(m, "sum", "modified")["callers"]}


def test_object_methods_inside_test_callbacks_are_not_boxes(tmp_path):
    # hono: `{ handler() {...} }` objects inside test callbacks showed up as "handler", "handler #2".
    m = run(make_repo(tmp_path / "r", JS_BASE, JS_HEAD))
    assert not [b for b in m["boxes"] if b["name"] == "handler"]


def test_a_value_passed_in_another_test_file_does_not_link(tmp_path):
    # hono: `c` passed as an argument linked to a helper `c` defined in a different test file.
    m = run(make_repo(tmp_path / "r", JS_BASE, JS_HEAD))
    helper = box(m, "sum.c", "added")
    assert all(c["path"] != "src/other.test.ts" for c in helper["callers"])


def test_many_tests_are_counted_apart_from_methods(tmp_path):
    m = run(make_repo(tmp_path / "r", JS_BASE, JS_HEAD))
    assert m["summary"]["added"] == 0
    assert m["summary"]["tests"]["added"] == 2  # the test case and the helper in the test file


# ---------------------------------------------------------------- PR base selection


def _remote_with_pr(tmp_path, merged: bool):
    """A local 'origin' holding main, a PR head at refs/pull/7/head, and (optionally) the merge."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = make_repo(tmp_path / "work",
                     {"a.py": "def f():\n    return 1\n"},
                     {"a.py": "def f():\n    return 2\n"})
    base_oid = git(work, "rev-parse", "main").strip()
    git(work, "remote", "add", "origin", str(origin))
    git(work, "push", "-q", "origin", "main", "feature:refs/pull/7/head")
    merge_oid = ""
    if merged:
        git(work, "merge", "-q", "--no-ff", "-m", "Merge #7", "feature")
        merge_oid = git(work, "rev-parse", "main").strip()
        git(work, "push", "-q", "origin", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    return clone, base_oid, merge_oid


def _pr(base_ref, base_oid, merge_oid):
    return gitio.PullRequest(7, "t", "u", "a", base_ref, "feature", "o/r", base_oid, merge_oid)


def test_merged_pr_uses_the_base_from_before_the_merge(tmp_path):
    # click #3911: after a merge commit, today's main already contains the PR, so the diff was empty.
    clone, base_oid, merge_oid = _remote_with_pr(tmp_path, merged=True)
    base, head = gitio.fetch_pr_refs(clone, _pr("main", base_oid, merge_oid))
    assert gitio.rev_parse(clone, base) == base_oid
    assert box(run(clone, base, head), "f")["status"] == "modified"


def test_deleted_base_branch_falls_back_to_the_recorded_base(tmp_path):
    # hono #5693: the base branch `v5` was deleted after the PR merged.
    clone, base_oid, _ = _remote_with_pr(tmp_path, merged=False)
    base, _ = gitio.fetch_pr_refs(clone, _pr("v5", base_oid, ""))
    assert gitio.rev_parse(clone, base) == base_oid


def test_open_pr_uses_the_live_base(tmp_path):
    clone, base_oid, _ = _remote_with_pr(tmp_path, merged=False)
    base, _ = gitio.fetch_pr_refs(clone, _pr("main", "0" * 40, ""))
    assert gitio.rev_parse(clone, base) == base_oid


def test_a_function_turned_into_an_alias_is_not_removed(tmp_path):
    # hono v5: `export const createMiddleware = defineMiddleware` replaced a function, and the
    # 58 calls to it were reported as calls to a removed function.
    base = {"src/mw.ts": "export const createMiddleware = (m: M) => m\n",
            "src/app.ts": "import { createMiddleware } from './mw'\nexport function setup() {\n  return createMiddleware(log)\n}\n"}
    head = dict(base, **{"src/mw.ts": "export const defineMiddleware = (m: M) => m\nexport const createMiddleware = defineMiddleware\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert not [h for h in m["hints"] if "removed" in h["text"]]
    alias = box(m, "createMiddleware")
    assert alias["status"] == "modified" and alias["kind"] == "alias"
    assert [c["name"] for c in alias["callers"]] == ["setup"]


def test_python_aliases_resolve_too(tmp_path):
    base = {"a.py": "def compute_tax(x):\n    return x\n", "b.py": "from a import compute_tax\n\n\ndef run():\n    return compute_tax(1)\n"}
    head = dict(base, **{"a.py": "def tax_for(x):\n    return x * 2\n\n\ncompute_tax = tax_for\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert not [h for h in m["hints"] if "removed" in h["text"]]


def test_a_local_with_the_name_of_a_removed_function_is_not_a_caller(tmp_path):
    # hono v5 removed a private `log` from the logger; tests have their own `const log = vi.fn()`.
    base = {"src/logger.ts": "function log(s: string) {\n  return s\n}\nexport const logger = () => log('x')\n",
            "src/ssg.test.ts": "it('logs', () => {\n  const log = vi.fn()\n  log(1)\n})\n"}
    head = dict(base, **{"src/logger.ts": "export const logger = () => console.info('x')\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert box(m, "log", "deleted")["callers"] == []
    assert not [h for h in m["hints"] if "removed" in h["text"]]


def test_an_import_of_a_removed_function_is_still_a_caller(tmp_path):
    # hono v5 removed getQueryStrings, and benchmarks/query-param still imports it.
    base = {"src/url.ts": "export const getQueryStrings = (u: string) => u\nexport const keep = 1\n",
            "bench/bench.ts": "import { getQueryStrings } from '../src/url'\nexport function run(u: string) {\n  return getQueryStrings(u)\n}\n"}
    head = dict(base, **{"src/url.ts": "export const keep = 1\n"})
    m = run(make_repo(tmp_path / "r", base, head))
    assert [c["name"] for c in box(m, "getQueryStrings", "deleted")["callers"]] == ["run"]
    assert m["hints"][0]["level"] == "danger"
