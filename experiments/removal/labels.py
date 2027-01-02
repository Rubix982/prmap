"""What each flagged piece of the trial is, and the input that shows it.

    python labels.py REPO HEAD OUT.jsonl

Each spot below groups the removals that are about the same thing, so that two halves of one condition count once.
For a B, `input` is run with and without the piece, and the label holds only if what it prints changes. The A removals
are made all together and the whole suite must still pass."""
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

HELP = '''
import sys, tempfile, contextlib, io, time
from pathlib import Path
sys.path[:0] = ["tests"]
from conftest import make_repo, run
from prmap import unused, lines, selfcheck, comment, gitio, behaviour
N = iter(range(99))
def model(head, base=None, **kw):
    base = base or {"README.md": "x\\n"}
    return run(make_repo(Path(tempfile.mkdtemp(dir=".")) / f"r{next(N)}", base, {**base, **head}), **kw)
def claimed(head, base=None):
    return sorted(b["qual"] for b in model(head, base)["boxes"] if b.get("unused"))
def now(path, old, new):
    return [b["can_now"] for b in model({path: new}, {path: old})["boxes"] if b["status"] == "modified"]
def at(patch, kind="signature", line=1, end=9, files=None, path="a.py", status="modified", now=None):
    return lines.anchor({"status": status, "path": path, "line": line, "end": end, "can_now": now}, kind,
                        files or [{"filename": "a.py", "patch": patch}])
def finding(news, callers=1, url=None):
    b = {"id": "b", "kind": "function", "path": "a.py", "qual": "f", "can_now": news}
    c = [{"path": "c.py", "line": i, "call_line": i, "name": f"c{i}", "touched": False, "test": False, "code": "f()", "confidence": "sure"} for i in range(callers)]
    return lines.text_of({"meta": {"slug": "o/r", "pr": 7, "head_sha": "a" * 40}, "boxes": [b]},
                         {"kind": "behaviour", "method": "f", "box": "b", "callers": c, "text": "f differs"}, url)
'''

# (pieces as path:line:what-starts-with), label, what it is, input
SPOTS = [
    # ---- analyze.py
    (["analyze.py:918:drop b.status", "analyze.py:918:drop b.old"], "A", "two checks that say the same: a modified method always has an old one", None),
    (["analyze.py:919:"], "A", "leaves tests out, which the one reader of can_now does already", None),
    (["analyze.py:987:"], "A", "asks only for new methods, which candidate() checks first", None),
    (["analyze.py:988:always unused", "analyze.py:990:"], "A", "two guards for running out of time, which mentioned() handles itself", None),
    (["analyze.py:988:drop argument until", "unused.py:59:"], "B", "the time limit reaches the search for names",
     "seen = []\nreal = gitio.git\ndef git(repo, *a, **k):\n    if a[0] == 'grep' and '-w' in a: seen.append(k.get('timeout') is not None)\n    return real(repo, *a, **k)\n"
     "gitio.git = git\nmodel({'a.py': 'def lonely():\\n    return 1\\n'})\nprint(seen)"),
    # ---- behaviour.py
    (["behaviour.py:150:"], "A", "nothing to say about the same text; for another language its one reader stops earlier", None),
    (["behaviour.py:163:"], "B", "a bare `raise` in an except block passes an error on and is no new one",
     "print(now('a.py', 'def f(x):\\n    return x\\n', 'def f(x):\\n    try:\\n        return g(x)\\n    except OSError:\\n        raise\\n'))"),
    (["behaviour.py:164:"], "B", "the same exception raised in two places",
     "print(now('a.py', 'def f(x):\\n    return x\\n', 'def f(x):\\n    if x == 1:\\n        raise ValueError(x)\\n    if x == 2:\\n        raise ValueError(x)\\n    return x\\n'))"),
    (["behaviour.py:169:drop new.family"], "B", "a capital letter means a React component only in JavaScript",
     "print(now('a.go', 'package a\\n\\nfunc Find(x int) *int { return &x }\\n', 'package a\\n\\nfunc Find(x int) *int {\\n\\tif x == 0 {\\n\\t\\treturn nil\\n\\t}\\n\\treturn &x\\n}\\n'))"),
    (["behaviour.py:169:drop new.name"], "B", "an ordinary JavaScript function that now returns null",
     "print(now('a.js', 'function find(x) { return x.y }\\n', 'function find(x) { if (!x) return null; return x.y }\\n'))"),
    (["behaviour.py:173:"], "B", "None returned in two places",
     "print(now('a.py', 'def f(x):\\n    return x\\n', 'def f(x):\\n    if x == 1:\\n        return None\\n    if x == 2:\\n        return None\\n    return x\\n'))"),
    # ---- comment.py
    (["comment.py:285:"], "C", "help text", None),
    (["comment.py:304:"], "B", "--post without --lines must leave no line comments",
     "import os\nfrom prmap.render import render\nm = model({'a.py': 'x = 1\\n'}); p = Path(tempfile.mkdtemp(dir='.')) / 'm.html'; p.write_text(render(m))\n"
     "comment.post = lambda *a: 'posted'\nlines.post = lambda *a: print('LINES') or ''\n"
     "out = io.StringIO()\nwith contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()): comment.main([str(p), '--post', 'https://github.com/o/r/pull/7'])\nprint('line comments asked for:', 'LINES' in out.getvalue())"),
    (["comment.py:307:"], "C", "which stream a status line goes to", None),
    (["comment.py:309:"], "C", "wording of a warning outside GitHub", None),
    # ---- langs.py, model.py, selfcheck.py, syntax.py
    (["langs.py:806:"], "A", "only JavaScript has `object` nodes, and a function always has a parent", None),
    (["model.py:70:"], "C", "declares a field that is always set; removing it only hides it", None),
    (["selfcheck.py:133:"], "C", 'wording: "." for the top folder', None),
    (["syntax.py:1872:"], "A", "lists the languages; the loop finds nothing in the others", None),
    (["syntax.py:1875:"], "B", "a decorator on the method before this one",
     "print(claimed({'a.ts': \"import { Get } from 'x'\\nexport class C {\\n  @Get()\\n  first() { return 1 }\\n  lonely() { return 1 }\\n}\\n\"}))"),
    (["syntax.py:1876:"], "B", "an ordinary comment above a function",
     "print(claimed({'a.js': 'const a = 1\\n// Says one.\\nfunction lonely() { return a }\\n'}))"),
    # ---- lines.py
    (["lines.py:37:"], "B", "new code nothing calls gets a comment on its line",
     "print([f['kind'] for f in lines.worth_a_line(model({'a.py': 'def lonely():\\n    return 1\\n'}))])"),
    (["lines.py:39:drop filter", "lines.py:39:drop f.get"], "B", "four unused methods in one folder are one finding with no line of its own",
     "m = model({'a.py': ''.join(f'def f{i}():\\n    return {i}\\n\\n\\n' for i in range(4))})\nprint([lines.key_of(m, f) for f in lines.worth_a_line(m)])"),
    (["lines.py:39:drop f[\"kind\"]"], "A", "the kinds were chosen two lines above", None),
    (["lines.py:40:drop f not"], "A", "breaks come first anyway: their kinds are first in KINDS", None),
    (["lines.py:40:drop 1"], "B", "a changed behaviour goes before unused code when only five fit",
     "lines.findings = lambda m: {'breaks': [], 'look': [{'kind': 'unused', 'box': 'b'}, {'kind': 'behaviour', 'box': 'b'}]}\n"
     "print([f['kind'] for f in lines.worth_a_line({'boxes': [{'id': 'b', 'can_now': [1]}]})])"),
    (["lines.py:56:"], "A", "a patch always starts with the line that sets both", None),
    (["lines.py:62:"], "B", "two removed lines in a row", "print(lines.shown('@@ -5,2 +5,0 @@\\n-a\\n-b')['LEFT'])"),
    (["lines.py:66:"], "B", 'a file that had no newline at its end: GitHub writes "\\\\ No newline" between the lines',
     "print(lines.shown('@@ -1 +1 @@\\n-a\\n\\\\ No newline at end of file\\n+b')['RIGHT'])"),
    (["lines.py:67:", "lines.py:90:"], "B", "none of the method's shown lines changed", "print(at('@@ -1,2 +1,2 @@\\n def f():\\n     return 1'))"),
    (["lines.py:75:"], "B", "the method is not in the first file of the PR",
     "print(at('', files=[{'filename': 'z.py', 'patch': '@@ -1 +1 @@\\n-a\\n+b'}, {'filename': 'a.py', 'patch': '@@ -1 +1 @@\\n-a\\n+b'}]))"),
    (["lines.py:76:drop next", "lines.py:76:always None", "lines.py:76:drop filter"], "B", "a method removed from a file the PR also renamed",
     "print(at('', status='deleted', files=[{'filename': 'z.py', 'patch': '@@ -1 +1 @@\\n-a\\n+b'}, {'filename': 'b.py', 'previous_filename': 'a.py', 'patch': '@@ -1 +1 @@\\n-a\\n+b'}]))"),
    (["lines.py:76:always next"], "B", "a new file with the name another one had, when GitHub's list of files is cut short",
     "print(at('', files=[{'filename': 'b.py', 'previous_filename': 'a.py', 'patch': '@@ -1 +1 @@\\n-a\\n+b'}]))"),
    (["lines.py:77:"], "B", "a file GitHub left out of its list", "print(at('', files=[{'filename': 'z.py', 'patch': ''}]))"),
    (["lines.py:79:drop filter"], "B", "the change starts above the method", "print(at('@@ -1,0 +1,4 @@\\n+a\\n+b\\n+def f():\\n+    return 1', line=3, end=4, kind='signature'), at('@@ -1,0 +1,4 @@\\n+a\\n+b\\n c\\n+d', line=3, end=4))"),
    (["lines.py:79:drop b"], "A", "every method has an end", None),
    (["lines.py:80:"], "B", "the first changed line in the method is a comment", "print(at('@@ -1,1 +1,3 @@\\n def f():\\n+    # Why.\\n+    return 1'))"),
    (["lines.py:84:drop re"], "B", "a long call in `raise` that goes on over the next lines",
     "print(at('@@ -1,1 +1,5 @@\\n def f():\\n+    x = 1\\n+    raise ValueError(\\n+        \"no user\")\\n+    y', kind='behaviour', now=[['raise', 'ValueError(\"no user\")', '']]))"),
    (["lines.py:84:drop what"], "B", "two panics with a text, of which the second is new",
     "print(at('@@ -1,3 +1,3 @@\\n func f() {\\n+    panic(old)\\n+    panic(\"no user\")', kind='behaviour', now=[['panic with', '\"no user\"', '']]))"),
    (["lines.py:85:"], "B", "the value is named on an earlier changed line than the one that returns or raises it",
     "p = '@@ -1,1 +1,4 @@\\n def f():\\n+    x = None\\n+    return None\\n+    except KeyError:\\n+    raise KeyError(x)'\n"
     "print(at(p, kind='behaviour', now=[['return', 'None', '']]), at(p, kind='behaviour', now=[['raise', 'KeyError(x)', '']]))"),
    (["lines.py:86:"], "B", "a return over several lines, found by its first word, unless that is too short to mean anything",
     "print(at('@@ -1,1 +1,4 @@\\n def f():\\n+    y = 1\\n+    return (\\n+        Nothing, 2)', kind='behaviour', now=[['return', 'Nothing, 2', '']]),\n"
     "      at('@@ -1,1 +1,4 @@\\n func f() {\\n+    y = 1\\n+    z(nil)\\n+    return x,', kind='behaviour', now=[['return', 'nil, err', '']]))"),
    (["lines.py:87:"], "B", "Go's `return nil,` with the error on the next line",
     "print(at('@@ -1,1 +1,3 @@\\n func f() {\\n+    return nil,\\n+        err', kind='behaviour', now=[['return', 'nil, err', '']]))"),
    (["lines.py:88:"], "A", "its first line, when changed, is the first changed line anyway", None),
    (["lines.py:91:"], "B", "GitHub shows no line of the method", "print(at('@@ -50 +50 @@\\n-a\\n+b'))"),
    (["lines.py:100:"], "B", "it raises without a condition", "print(finding([['raise', 'KeyError(x)', '']]))"),
    (["lines.py:101:"], "B", "it can fail in two new ways", "print(finding([['raise', 'KeyError(x)', ''], ['return', 'None', '']]))"),
    (["lines.py:103:"], "C", 'wording: "on the map" when there is no link to one', None),
    (["lines.py:105:"], "C", "an empty line in the text", None),
    (["lines.py:127:"], "B", "more than five findings: the most certain ones must be the five",
     "import json\nm = {'meta': {'slug': 'o/r', 'pr': 7, 'head_sha': 's'}, 'boxes': []}\n"
     "def gh(a, d=None):\n    if d: print([c['body'] for c in d['comments']])\n"
     "    return json.dumps([{'data': {'repository': {'pullRequest': {'headRefOid': 's', 'reviewThreads': {'nodes': []}}}}}] if 'graphql' in a else [[]])\n"
     "comment.gh = gh\nlines._box = lambda m, f: {}\nlines.anchor = lambda *a: {'path': 'a', 'line': 1, 'side': 'RIGHT'}\n"
     "lines.worth_a_line = lambda m: [{'kind': 'x', 'n': str(i)} for i in range(7)]\nlines.key_of = lambda m, f: f['n']\nlines.text_of = lambda m, f, u: f['n']\nlines.post(m)"),
    (["lines.py:148:"], "C", "saves one question to GitHub", None),
    # ---- unused.py
    (["unused.py:17:"], "C", "an import that only the type hints use", None),
    (["unused.py:18:"], "A", "used only by the option `tests=False`, which nothing in prmap asks for", None),
    (["unused.py:38:drop b[\"test\"]"], "B", "a helper in a test file that nothing calls yet", "print(claimed({'tests/test_a.py': 'def helper():\\n    return 1\\n'}))"),
    (["unused.py:38:drop b.get"], "A", "an unclear call names the method, so the search for names finds it", None),
    (["unused.py:40:"], "B", "a Go package's init, which Go calls", "print(claimed({'a.go': 'package a\\n\\nfunc init() {}\\n'}))"),
    (["unused.py:42:drop (b", "unused.py:42:drop b.get"], "B", "ASP.NET middleware, which the framework finds by its shape alone",
     "print(claimed({'A.cs': 'public class Log {\\n  public Task Invoke(HttpContext c) { return null; }\\n}\\n'}))"),
    (["unused.py:42:drop d.accessor"], "B", "a property nothing reads yet", "print(claimed({'a.js': 'class A { get size() { return 1 } }\\nnew A()\\n'}), claimed({'A.cs': 'class A {\\n  public int Size { get { return 1; } }\\n}\\n'}))"),
    (["unused.py:42:drop not"], "B", "a method an interface asks for", "print(claimed({'A.java': 'interface A {\\n    int size();\\n}\\n'}))"),
    (["unused.py:42:drop {}"], "A", "a method that gets this far always has a reach", None),
    (["unused.py:42:drop d.family"], "B", "a JavaScript method whose body the parser names otherwise", "print(claimed({'a.js': 'const lonely = () => 1\\n'}), claimed({'a.ts': 'declare function lonely(): void\\n'}))"),
    (["unused.py:44:drop d.modifiers"], "B", "a C# method that overrides one", "print(claimed({'A.cs': 'class A {\\n  public override void Draw() { }\\n}\\n'}))"),
    (["unused.py:44:drop any"], "A", "@Override is not on the quiet list, so the last line says no already", None),
    (["unused.py:46:"], "B", "a Rust trait's method whose name is nowhere else", "print(claimed({'src/lib.rs': 'struct A;\\nimpl Draw for A {\\n    fn paint(&self) {}\\n}\\n'}))"),
    (["unused.py:48:drop d.container"], "B", "an exported Go function that nothing calls", "print(claimed({'a.go': 'package a\\n\\nfunc Lonely() {}\\n'}))"),
    (["unused.py:48:drop d.name"], "B", "a Go method with a small letter", "print(claimed({'a.go': 'package a\\n\\ntype H struct{}\\n\\nfunc (h H) lonely() {}\\n'}))"),
    (["unused.py:58:"], "A", "git given no time left stops at once by itself", None),
    (["unused.py:74:"], "C", "saves asking git for nothing, which it refuses", None),
    (["unused.py:86:"], "A", "skips files with odd names, so a method used only in one is wrongly called unused; better without", None),
    (["unused.py:101:"], "C", "saves looking again for a name already found", None),
]


def main():
    repo, head, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    rows = [r for r in map(json.loads, out.read_text().splitlines()) if r["verdict"] == "flagged"]
    left = list(rows)
    spots = []
    for keys, label, why, given in SPOTS:
        mine = []
        for k in keys:
            path, line, what = k.split(":", 2)
            hit = [r for r in left if r["path"] == f"prmap/{path}" and r["lines"][0] == int(line) and r["what"].startswith(what)]
            assert hit, f"no flagged piece {k}"
            mine += hit
            left = [r for r in left if r not in hit]
        spots.append((mine, label, why, given))
    assert not left, left
    top = Path(tempfile.mkdtemp(prefix="labels-")).resolve()
    plain = top / "plain"
    plain.mkdir()
    subprocess.run(["tar", "-x", "-C", str(plain)], check=True,
                   input=subprocess.run(["git", "-C", str(repo), "archive", head], check=True, capture_output=True).stdout)

    def remove(tree, r, skip=False):
        p = tree / r["path"]
        pre = "if " if r["what"].startswith("drop filter") else ""  # `w` alone is in many words
        code, new = pre + r["code"], pre + r["new"]
        rowz = p.read_text().split("\n")
        a, b = r["lines"][0] - 1, r["lines"][1]
        # A part of a condition is recorded whole but placed by its own line, which may be a later one.
        for lo, hi in ((a, b), (a - 1, b), (a, b + 1), (a - 1, b + 1)):
            part = "\n".join(rowz[lo:hi])
            if part.count(code) == 1:
                new += "\n" * (code.count("\n") - new.count("\n"))  # the lines below keep their numbers
                p.write_text("\n".join(rowz[:lo] + [part.replace(code, new)] + rowz[hi:]))
                return
        if not skip:
            raise SystemExit(f"cannot place {r['path']}:{r['lines']} {r['what']}")
        print(f"     (not taken out with the rest: {r['path']}:{r['lines'][0]} {r['what']})")

    def without(name, pieces):
        tree = top / name
        shutil.copytree(plain, tree)
        for r in pieces:
            remove(tree, r)
        return tree

    def says(tree, given):
        p = subprocess.run([sys.executable, "-c", HELP + given], cwd=tree, capture_output=True, text=True, timeout=120,
                           env={**os.environ, "PYTHONPATH": str(tree), "PYTHONDONTWRITEBYTECODE": "1"})
        return p.stdout.strip() if p.returncode == 0 else "crash: " + (p.stderr.strip().splitlines() or ["?"])[-1]

    def check(i):
        mine, label, why, given = spots[i]
        if label != "B":
            return None
        return says(plain, given), [says(without(f"{i}-{j}", [r]), given) for j, r in enumerate(mine)]

    with cf.ThreadPoolExecutor(6) as ex:
        seen = list(ex.map(check, range(len(spots))))
    bad = 0
    for (mine, label, why, _), got in zip(spots, seen):
        print(f"{label}  {mine[0]['path'][6:]}:{mine[0]['lines'][0]}  {why}" + (f"  ({len(mine)} pieces)" if len(mine) > 1 else ""))
        if got:
            print(f"     with:    {got[0][:230]!r}")
            for g, r in zip(got[1], mine):
                same = g == got[0]
                bad += same or got[0].startswith("crash")
                print(f"     without: {g[:230]!r}{'   <<< NO DIFFERENCE: ' + r['what'] if same else ''}")
    # Two A's may lean on each other, so they are taken out together, except a side of a condition whose other side went too.
    tree = top / "all-A"
    shutil.copytree(plain, tree)
    for mine, label, *_ in spots:
        for r in mine if label == "A" else []:
            remove(tree, r, skip=True)
    tests = sorted((str(p.relative_to(tree)) for p in tree.glob("tests/test_*.py")), key=lambda p: -(tree / p).stat().st_size)
    jobs = [subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests[i::6]], cwd=tree, text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env={**os.environ, "PYTHONPATH": str(tree), "PYTHONDONTWRITEBYTECODE": "1"}) for i in range(6)]
    print("\nall A removed together, the whole suite: " + " | ".join(j.communicate()[0].strip().splitlines()[-1] for j in jobs))
    n = Counter(s[1] for s in spots)
    print(f"\n{len(rows)} pieces at {len(spots)} spots: " + ", ".join(f"{n[k]} {k}" for k in "ABC") + f"; {bad} inputs prove nothing")
    (top / "spots.json").write_text(json.dumps([[m, l, w] for m, l, w, _ in spots]))
    if not bad:
        shutil.rmtree(top)
    else:
        print("kept", top)


if __name__ == "__main__":
    main()
