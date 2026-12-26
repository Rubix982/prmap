"""Go calls a batch of merged pull requests showed prmap to miss."""
from test_rust_calls_through_traits import who_calls


def test_a_named_slice_gives_its_items():  # gin #4852
    code = """package a

type node struct{}

func (n *node) getValue(p string) int { return 1 }

type other struct{}

func (o *other) getValue(p string) int { return 1 }

type third struct{}

func (o *third) getValue(p string) int { return 1 }

type tree struct{ root *node }
type trees []tree
type byName map[string]tree
type Engine struct {
	trees trees
	names byName
}

func (e *Engine) loop() {
	for _, t := range e.trees {
		t.root.getValue("a")
	}
}
func (e *Engine) at()  { t := e.trees; t[0].root.getValue("a") }
func (e *Engine) key() { e.names["x"].root.getValue("a") }
"""
    assert who_calls({"go.mod": "module a\n", "a.go": code}, "getValue") == {
        "node": {"Engine.loop": "sure", "Engine.at": "sure", "Engine.key": "sure"}}


def test_one_function_per_platform():  # agent-marketplace #1191
    files = {"go.mod": "module a\n", "use.go": "package a\n\nfunc Use() { prune(1) }\n",
             "prune_unix.go": "//go:build unix\n\npackage a\n\nfunc prune(n int) {}\n",
             "prune_other.go": "//go:build !unix\n\npackage a\n\nfunc prune(n int) {}\n"}
    from conftest import make_repo, run
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as at:
        m = run(make_repo(Path(at) / "r", {"r.md": "x"}, {"r.md": "x", **files}))
    assert {b["path"]: [c["name"] for c in b["callers"]] for b in m["boxes"] if b["name"] == "prune"} == {
        "prune_unix.go": ["Use"], "prune_other.go": ["Use"]}
