// Prints every use of a function or method declared in this repository, as the Go type checker resolves it.
// One JSON object per line: where the use is, where the function is declared, and whether it is called there
// or used as a value (passed, stored, returned). Used by scripts/measure_refs.py.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/types"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/tools/go/packages"
)

type use struct {
	File   string `json:"file"`
	Line   int    `json:"line"`
	Target string `json:"target"`
	TLine  int    `json:"tline"`
	Name   string `json:"name"`
	Kind   string `json:"kind"`
}

func main() {
	root, _ := filepath.EvalSymlinks(os.Args[1])
	cfg := &packages.Config{Dir: root, Tests: true, Mode: packages.NeedName | packages.NeedFiles |
		packages.NeedCompiledGoFiles | packages.NeedImports | packages.NeedDeps | packages.NeedTypes |
		packages.NeedSyntax | packages.NeedTypesInfo}
	pkgs, err := packages.Load(cfg, "./...")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	rel := func(f string) (string, bool) {
		r, err := filepath.Rel(root, f)
		return filepath.ToSlash(r), err == nil && !strings.HasPrefix(r, "..")
	}
	enc, seen, bad := json.NewEncoder(os.Stdout), map[string]bool{}, 0
	for _, p := range pkgs {
		bad += len(p.Errors)
		for _, f := range p.Syntax {
			file, ok := rel(p.Fset.Position(f.Pos()).Filename)
			if !ok {
				continue
			}
			_ = enc.Encode(use{File: file, Kind: "file"}) // a file the checker read: others are not compared
			called := map[*ast.Ident]bool{}
			ast.Inspect(f, func(n ast.Node) bool {
				c, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				fn := ast.Unparen(c.Fun)
				if x, ok := fn.(*ast.IndexExpr); ok {
					fn = x.X
				} else if x, ok := fn.(*ast.IndexListExpr); ok {
					fn = x.X
				}
				if id, ok := fn.(*ast.Ident); ok {
					called[id] = true
				} else if s, ok := fn.(*ast.SelectorExpr); ok {
					called[s.Sel] = true
				}
				return true
			})
			ast.Inspect(f, func(n ast.Node) bool {
				id, ok := n.(*ast.Ident)
				if !ok {
					return true
				}
				fn, ok := p.TypesInfo.Uses[id].(*types.Func)
				if !ok {
					return true
				}
				at, to := p.Fset.Position(id.Pos()), p.Fset.Position(fn.Origin().Pos())
				target, ok := rel(to.Filename)
				if !ok || to.Line == 0 {
					return true
				}
				u := use{file, at.Line, target, to.Line, fn.Name(), "value"}
				if called[id] {
					u.Kind = "call"
				}
				key := fmt.Sprint(u, at.Column)
				if !seen[key] {
					seen[key] = true
					_ = enc.Encode(u)
				}
				return true
			})
		}
	}
	fmt.Fprintf(os.Stderr, "%d packages, %d type errors\n", len(pkgs), bad)
}
