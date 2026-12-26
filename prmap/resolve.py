"""Which definition a call refers to: the repo-wide index of definitions, classes and their types, and the
rules that choose among definitions of the same name (imports, the receiver's type, overloads, what the
caller can reach, and where an interface call may land)."""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache

from .imports import EXTERNAL, MODULE, Imported, RepoLayout, rust_files
from .java import jdk, jdk_functional, jdk_line, jdk_methods, plain
from .langs import FAMILY, lang_for
from .model import Call, Def, Param
from .syntax import aligned, arg_compat, fit
from .typetext import COLLECTIONS, Ctx, args_of, clean, delegate_params, delegate_return, mentions, split, substitute, type_name, unify


# Method names too common to resolve when the receiver's type is unknown (x.get(), list.append()).
COMMON = set("""
get set put add append push pop remove delete update insert clear copy keys values items
run call apply bind map filter reduce forEach find some every then catch finally resolve reject
open close read write flush send emit on off once start stop init load save next iter len size
log info debug warn warning error fatal print format join split strip trim replace toString
equals hashCode compareTo valueOf parse stringify dump dumps loads json text match test exec
lower upper startswith endswith encode decode sort sorted reverse index count contains has
length slice splice concat include includes indexOf entries assign create build make new
unwrap expect clone into from as_ref to_string iter_mut collect len is_empty Println Printf
Sprintf Errorf Error String Close Write Read Lock Unlock Add Done Wait Get Set
Dispose DisposeAsync ToString Equals GetHashCode GetType Invoke InvokeAsync Contains ContainsKey Remove Clear
TryGetValue Select Where First FirstOrDefault Any All ToList ToArray ToDictionary Append Build Configure
GetService GetRequiredService CreateLogger LogInformation LogWarning LogError LogDebug LogTrace Log WaitAsync
ConfigureAwait Result Map Run RunAsync Start Stop Execute ExecuteAsync SetResult Cancel Register
toString equals hashCode getClass size isEmpty iterator stream forEach getName getValue
into_inner as_str as_bytes as_mut to_owned borrow borrow_mut lock strip_prefix strip_suffix trim_start
is_none is_some is_ok is_err take into_iter source finish
trim_end split_at starts_with ends_with parse unwrap_or unwrap_or_else ok_or map_err and_then poll ready
""".split())


TEST_DIR = re.compile(r"(^|/)(tests?|Tests?|__tests__|specs?|testing|e2e|[^/]+\.(Unit|Integration)?Tests?)(/|$)")


TEST_FILE = re.compile(
    r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go)|[^/]*\.(test|spec)\.[jt]sx?|[^/]*Tests?\.(java|cs)|conftest\.py)$"
)


@lru_cache(maxsize=None)
def is_test_path(path: str) -> bool:
    return bool(TEST_DIR.search(path) or TEST_FILE.search(path))


@dataclass
class Index:
    by_name: dict[tuple[str, str], list[Def]]
    ctors: dict[tuple[str, str], list[Def]]
    classes: set[tuple[str, str]]
    crate_roots: list[str] = field(default_factory=list)  # folders holding a Cargo.toml, deepest first
    imports: dict[str, dict[str, Imported]] = field(default_factory=dict)  # file -> local name -> import
    bases: dict[tuple[str, str], set] = field(default_factory=dict)  # (family, class) -> direct bases
    by_file: dict[tuple[str, str], list[Def]] = field(default_factory=dict)  # (file, name) -> defs
    members: dict[tuple[str, str], dict] = field(default_factory=dict)  # (family, class) -> member -> type text
    changed: set = field(default_factory=set)  # id() of each method the PR adds or changes
    field_exprs: dict = field(default_factory=dict)  # Python: (class, field) -> [(what it is given, the method)]
    class_tparams: dict[tuple[str, str], list] = field(default_factory=dict)  # (family, class) -> [T, ...]
    globals: dict[tuple[str, str], tuple] = field(default_factory=dict)  # (file, name) -> (expression, module def)
    aliases: dict[tuple[str, str], tuple] = field(default_factory=dict)  # (family, name) -> (type params, text)
    interfaces: set = field(default_factory=set)  # (family, name) of interfaces and traits
    variance: dict = field(default_factory=dict)  # (family, class) -> "o", "in", ... per type parameter
    conv_into: dict = field(default_factory=dict)  # (family, class) -> types an implicit operator turns into it
    homes: dict = field(default_factory=dict)  # (family, type name) -> the files that declare it (JavaScript, Rust)
    file_bases: dict = field(default_factory=dict)  # (file, class) -> its direct bases as named there (the same two)
    java_imports: dict = field(default_factory=dict)  # Java file -> what it imports: a.b.Repo, a.b.Repo.open, a.b.*
    lists: dict = field(default_factory=dict)  # Go: a named slice or map -> what it is
    trait_gives: dict = field(default_factory=dict)  # Rust: method name -> trait that declares it -> what it returns
    java_packages: set = field(default_factory=set)  # the packages of the repo's Java files
    records: dict = field(default_factory=dict)  # Java: record -> [(component, its type)]
    base_texts: dict = field(default_factory=dict)  # Java: (family, class) -> its bases as written: Base<Repo>
    quals: dict = field(default_factory=dict)  # file -> the classes written in it: Outer.Inner
    _declared: Counter | None = None
    _outside: set | None = None
    _named: dict | None = None
    _variants: dict | None = None
    traits: dict = field(default_factory=dict)  # Rust trait -> the files that declare one
    mods: dict = field(default_factory=dict)  # Rust file -> the modules written inside it
    shapes: dict = field(default_factory=dict)  # TypeScript: (file, type name) -> (type parameters, text)
    file_members: dict = field(default_factory=dict)  # JavaScript: (file, class) -> member -> type text
    layout: RepoLayout | None = None
    _anc: dict = field(default_factory=dict)
    _names: dict = field(default_factory=dict)
    _kids: dict = field(default_factory=dict)

    def variants(self, key: str) -> set:
        """Rust: what each enum with a variant like this ("Json(0)") says it holds there."""
        if self._variants is None:
            self._variants = {}
            for (fam, cls), m in self.members.items():
                home = self.homes.get((fam, cls), ())
                for k, t in m.items() if fam == "rust" else ():
                    if "(" in k or "." in k:
                        self._variants.setdefault(k, set()).add((t, next(iter(home)) if len(home) == 1 else None))
        return set(self._variants.get(key, ()))

    def declared(self, name: str) -> int:
        """TypeScript: how many types of the repo declare a member of this name."""
        if self._declared is None:
            self._declared = Counter(n for m in self.file_members.values() for n in m)
            for _, text in self.shapes.values():
                self._declared.update(set(re.findall(r"(?:^|[{;,\n])\s*(?:readonly\s+)?(\w+)\??\s*[:(<]", text or "")))
        return self._declared[name]

    def descendants(self, family: str, cls: str) -> set:
        """Classes that extend or implement `cls`, directly or not."""
        if not self._kids:
            for (f, c), bs in self.bases.items():
                for b in bs:
                    self._kids.setdefault((f, b), set()).add(c)
        out, todo = set(), [cls]
        while todo:
            for k in self._kids.get((family, todo.pop()), ()):
                if k not in out:
                    out.add(k)
                    todo.append(k)
        return out

    def ancestors(self, family: str, cls: str) -> set:
        key = (family, cls)
        if key not in self._anc:
            self._anc[key] = set()  # guards cycles
            out: set = set()
            for b in self.bases.get(key, ()):
                out |= {b} | self.ancestors(family, b)
            self._anc[key] = out
        return self._anc[key]

    def java_outside(self, name: str) -> bool:
        """Java: a library's class, which can be nothing the repo declares: imported somewhere from a package the
        repo has no file in. A class written by a generator sits in the repo's own packages."""
        if self._outside is None:
            self._outside = {n.rpartition(".")[2] for ns in self.java_imports.values() for n in ns
                             if n[-1] != "*" and n.rpartition(".")[0] not in self.java_packages}
        return name.endswith("ǂ0") or name in self._outside and ("java", name) not in self.classes and ("java", name) not in self.interfaces

    def java_named(self, name: str) -> list[str]:
        """The repo's classes of that name, as they are told apart (java.py)."""
        if self._named is None:
            self._named = {}
            for f, c in self.classes | self.interfaces if self.java_packages else ():
                if f == "java":
                    self._named.setdefault(plain(c), []).append(c)
        return self._named.get(name, [])

    def java_text(self, name: str) -> tuple[list, list]:
        """(type parameters, bases as written) of a class of the repo or the JDK."""
        if ("java", name) in self.classes or name not in jdk():
            return self.class_tparams.get(("java", name), []), self.base_texts.get(("java", name), [])
        return [p.split(" ")[0] for p in jdk()[name]["tparams"]], jdk()[name]["bases"]

    def lineage(self, family: str, cls: str) -> list[str]:
        """The class, then its bases nearest first (breadth first)."""
        out, todo = [], [cls]
        while todo:
            c = todo.pop(0)
            if c in out:
                continue
            out.append(c)
            todo += sorted(self.bases.get((family, c), ()))
        return out

    def seen_as(self, family: str, text: str, target: str, depth: int = 0) -> str | None:
        """Java: a value of type `text` as its base class `target`: Builder, which extends Base<Repo, Builder>, seen
        as Base is Base<Repo, Builder>."""
        s = split(text)
        if not s or depth > 6:
            return None
        if s[0].split(".")[-1] == target:
            return text
        tps, bases = self.java_text(s[0].split(".")[-1])
        given = dict(zip(tps, s[1])) if len(tps) == len(s[1]) else {}
        for b in bases:
            got = self.seen_as(family, substitute(b, given), target, depth + 1)
            if got:
                return got
        return None

    def class_names(self, family: str) -> set:
        if family not in self._names:
            self._names[family] = {c for f, c in self.classes if f == family}
        return self._names[family]

    def alias_text(self, family: str, text: str | None) -> str | None:
        """A named function type (C# delegate, Go `type F func`, TS `type F = () => R`) as its text."""
        s = split(text)
        if not s:
            return None
        key = f"{s[0]}`{len(s[1])}" if family == "csharp" and s[1] else s[0]
        a = self.aliases.get((family, key)) or self.aliases.get((family, s[0]))
        if not a:
            return None
        tps, body = a
        return substitute(body, dict(zip(tps, s[1]))) if tps and len(tps) == len(s[1]) else body

    def compat(self, d: Def, call: Call | None = None):
        """compat(info, param) for calls to `d`. With the call, its receiver's type arguments fill in the
        class's: Box<Repo>.put(x) checks x against Repo, not T."""
        tparams = dict(d.tparams)
        for p in d.ctparams:
            tparams.setdefault(p, None)
        fam = d.family
        ctx = Ctx(d.lang, self.class_names(fam), lambda t: self.ancestors(fam, t), tparams,
                  lambda t: self.alias_text(fam, t), lambda t: self.variance.get((fam, t)),
                  lambda t: self.conv_into.get((fam, t), set()),
                  {} if call is not None and call.type_args else self.solo_tparams(d))
        mapping: dict[str, str] = {}
        if call is not None and d.ctparams and call.recv_type:
            args = args_of(call.recv_type, d.lang)
            if len(args) == len(d.ctparams):
                mapping = {k: v for k, v in zip(d.ctparams, args) if v not in d.ctparams}

        def check(info, param: Param):
            if mapping and param.type_text:
                param = Param(param.name, param.kind, substitute(param.type_text, mapping))
            return arg_compat(info, param, ctx)

        def shown(param: Param) -> str:
            # What the reader should see the parameter take: Store for Box<Store>'s T, "R, a kind of Store".
            t = substitute(param.type_text, mapping) if mapping and param.type_text else param.type_text
            bound = tparams.get(t or "")
            return f"{t}, a kind of {pretty(type_name(bound, None, d.lang) or bound)}" if bound else (t or "")
        check.shown = shown
        return check

    def solo_tparams(self, d: Def) -> dict:
        """For each parameter, the method's own type parameters that only its argument can fill in: TResult in
        ExecuteAsync<TResult>(Func<CancellationToken, ValueTask<TResult>> callback, CancellationToken token).
        A `null`, a `default` or a lambda that returns only `default` there gives C# nothing to infer it from."""
        own = {t for t in d.tparams if t not in d.ctparams}
        if not own or not d.params:
            return {}
        seen = {p.name: {x for x in own if p.type_text and mentions(p.type_text, {x})} for p in d.params}
        if d.this_type:
            seen["this"] = {x for x in own if mentions(d.this_type, {x})}
        out = {}
        for name, ts in seen.items():
            others = set().union(*(v for k, v in seen.items() if k != name))
            if ts - others:
                out[name] = ts - others
        return out

    def type_home(self, name: str, path: str, depth: int = 6) -> list[str] | None:
        """JavaScript, Rust: the files that declare the type `name` as written in `path`. [] when it comes from
        outside the repo, None when that cannot be told."""
        fam = FAMILY.get(lang_for(path) or "", "")
        homes = self.homes.get((fam, name), ())
        if path in homes:
            return [path]
        imp = self.imports.get(path, {})
        i = imp.get(name)
        if i is not None:
            if i.files is EXTERNAL:
                return []
            for f in (i.files if i.symbol and depth else []):
                if f == path and i.symbol == name:
                    continue
                got = self.type_home(i.symbol, f, depth - 1)
                if got:
                    return got
            return None
        for k, star in imp.items():
            if k.startswith("*") and depth:
                for f in star.files or []:
                    got = self.type_home(name, f, depth - 1) if f != path else None
                    if got:
                        return got
        return [] if fam == "js" and MODULE in imp and depth == 6 else None

    def origin(self, name: str, path: str, depth: int = 6) -> tuple[str, str] | None:
        """JavaScript, Rust: (file, name there) of the type written `name` in `path`: `import { Hono as HonoBase }`
        makes HonoBase the Hono of another file. None when that leads out of the repo or cannot be followed."""
        if path in self.homes.get((FAMILY.get(lang_for(path) or "", ""), name), ()):
            return path, name
        imp = self.imports.get(path, {})
        i = imp.get(name)
        if i is not None:
            nexts = [(f, i.symbol) for f in i.files or [] if i.symbol and (f, i.symbol) != (path, name)]
        else:
            nexts = [(f, name) for k, star in imp.items() if k.startswith("*") for f in star.files or [] if f != path]
        for f, n in nexts if depth else []:
            got = self.origin(n, f, depth - 1)
            if got:
                return got
        return None

    def kin(self, name: str, path: str) -> set[tuple[str, str]]:
        """The class `name` declared in `path` and all it extends, each as (file, name there)."""
        out, todo = set(), [(path, name)]
        while todo:
            at = todo.pop()
            if at in out:
                continue
            out.add(at)
            todo += [o for b in self.file_bases.get(at, ()) for o in [self.origin(b, at[0])] if o]
        return out

    def variables(self, files: list[str], name: str, depth: int = 6) -> list[tuple[str, str]]:
        """Module variables called `name` in these files, following re-exports: keys of `globals`."""
        out = [(f, name) for f in files if (f, name) in self.globals]
        for f in files if not out and depth else []:
            imp = self.imports.get(f, {})
            i = imp.get(name)
            if i is not None:
                if i.files and i.symbol and (i.symbol, i.files) != (name, [f]):
                    out += self.variables(i.files, i.symbol, depth - 1)
                continue
            for k, star in imp.items():
                if k.startswith("*") and star.files and not out:
                    out += self.variables(star.files, name, depth - 1)
        return list(dict.fromkeys(out))

    def lookup(self, files: list[str], symbol: str, depth: int = 6, seen: frozenset = frozenset()) -> list[Def]:
        """Defs named `symbol` in these files, following re-exports (index.ts, __init__.py)."""
        out = [d for f in files for d in self.by_file.get((f, symbol), []) if not d.container
               and d.scope in (None, -1)]
        if out or depth == 0:
            return out
        for f in files:
            if (f, symbol) in seen:
                continue
            seen = seen | {(f, symbol)}
            imp = self.imports.get(f, {})
            i = imp.get(symbol)
            if i is not None and i.files:
                out += self.lookup(i.files, i.symbol or symbol, depth - 1, seen)
            for k, star in imp.items():
                if k.startswith("*") and star.files and not out:
                    out += self.lookup(star.files, symbol, depth - 1, seen)
        return list({id(d): d for d in out}.values())

    def ctor_in(self, files: list[str], cls: str, depth: int = 6) -> list[Def]:
        """Constructors of class `cls` defined in these files, following re-exports (httpx/__init__.py)."""
        fam = FAMILY.get(lang_for(files[0]) or "", "") if files else ""
        out = [d for f in files for d in self.by_file.get((f, cls), []) if d.kind == "constructor"] or \
              [d for d in self.ctors.get((fam, cls), []) if d.path in files]
        if out or depth == 0:
            return out
        for f in files:
            imp = self.imports.get(f, {})
            i = imp.get(cls)
            if i is not None and i.files:
                out += self.ctor_in(i.files, i.symbol or cls, depth - 1)
            for k, star in imp.items():
                if k.startswith("*") and star.files:
                    out += self.ctor_in(star.files, cls, depth - 1)
        return out

    def module_of(self, e: tuple | None, caller: Def) -> list[str]:
        """Python: the files of a module written with dots, from the name the caller imported."""
        parts: list[str] = []
        while e is not None and e[0] == "member":
            parts.insert(0, e[2])
            e = e[1]
        if caller.family != "python" or e is None or e[0] != "name":
            return []
        imp = self.imports.get(caller.path, {})
        whole = imp.get(".".join([e[1], *parts]))
        if whole is not None and whole.symbol is None:
            return whole.files or []
        i = imp.get(e[1])
        files = (i.files or []) if i is not None and i.symbol is None else []
        for p in parts:
            inits = [f for f in files if posixpath.basename(f) == "__init__.py"]
            files = [x for f in inits for x in (posixpath.join(posixpath.dirname(f), p + ".py"),
                                                posixpath.join(posixpath.dirname(f), p, "__init__.py"))
                     if x in self.imports]
        return files

    def trait_only(self, family: str, base: str, ds: list[Def]) -> list[Def]:
        """Rust: of the methods found on a base, those of a trait: a struct Parser gives nothing to what implements
        the trait Parser."""
        at = self.traits.get(base)
        return [d for d in ds if at and d.path in at] if family == "rust" else ds

    def crate_of(self, path: str) -> str:
        return next((r for r in self.crate_roots if r == "" or path.startswith(r + "/")), "")


def build_index(defs: list[Def], removed: list[Def] = (), types: dict | None = None) -> Index:
    """Removed defs are only reachable by a name that nothing live still has. `types` holds what each
    file says about fields, module variables and named function types (langs.FileTypes)."""
    live = {(d.family, d.name) for d in defs if d.kind not in ("module", "test")}
    live_ctor = {(d.family, d.container) for d in defs if d.kind == "constructor"}
    defs = list(defs) + [d for d in removed if (d.family, d.name) not in live
                         and not (d.kind == "constructor" and (d.family, d.container) in live_ctor)]
    by_name: dict[tuple[str, str], list[Def]] = defaultdict(list)
    ctors: dict[tuple[str, str], list[Def]] = defaultdict(list)
    classes: set[tuple[str, str]] = set()
    by_file: dict[tuple[str, str], list[Def]] = defaultdict(list)
    bases: dict[tuple[str, str], set] = {}
    for d in defs:
        if d.container and d.bases:
            bases.setdefault((d.family, d.container), set()).update(d.bases)
    # Python: @overload stubs never run; calls go to the function they describe.
    real = {(d.path, d.container, d.name) for d in defs if d.family == "python" and "overload" not in d.modifiers}
    for d in defs:
        if d.kind in ("module", "test") or ("overload" in d.modifiers and d.family == "python"
                                            and (d.path, d.container, d.name) in real):
            continue
        by_name[(d.family, d.name)].append(d)
        by_file[(d.path, d.name)].append(d)
        if d.container:
            classes.add((d.family, d.container))
        if d.kind == "constructor" and d.container:
            ctors[(d.family, d.container)].append(d)
    idx = Index(by_name, ctors, classes, by_file=dict(by_file), bases=bases)
    go_ifaces: dict[str, tuple] = {}
    for path, ft in (types or {}).items():
        lang = lang_for(path)
        if lang is None:
            continue
        fam = FAMILY[lang]
        for cls, fields in ft.field_exprs.items():
            for k, got in fields.items():
                idx.field_exprs.setdefault((cls, k), []).extend(got)
        for cls, mem in ft.members.items():
            classes.add((fam, cls))  # a class with fields only (a dataclass, a Go struct) is still a class
            if mem:
                idx.members.setdefault((fam, cls), {}).update({k: v for k, v in mem.items()
                                                                if k not in idx.members.get((fam, cls), {})})
        for cls, tps in ft.class_tparams.items():
            idx.class_tparams.setdefault((fam, cls), tps)
        for name, e in ft.globals.items():
            idx.globals[(path, name)] = (e, ft.module)
        for name, a in ft.aliases.items():
            idx.aliases.setdefault((fam, name), a)
        for cls, bs in ft.bases.items():
            bases.setdefault((fam, cls), set()).update(bs)
        if fam in ("js", "rust"):
            for cls, bs in ft.bases.items():
                idx.file_bases[(path, cls)] = bs
            idx.mods[path] = ft.mods
            idx.shapes.update({(path, n): s for n, s in ft.shapes.items()})
            if fam == "js":
                idx.file_members.update({(path, c): m for c, m in ft.members.items() if m})
            for c in ft.interfaces if fam == "rust" else ():
                idx.traits.setdefault(c, set()).add(path)
        idx.quals[path] = ft.quals
        for name, text in ft.lists.items():
            idx.lists.setdefault(name, text)
        for cls, ps in ft.records.items():
            idx.records.setdefault(cls, ps)
        for cls, ts in ft.base_texts.items():
            idx.base_texts.setdefault((fam, cls), ts)
        for (trait, name), ret in ft.trait_gives.items():
            idx.trait_gives.setdefault(name, {})[trait] = ret
        for c in ft.homes:
            idx.homes.setdefault((fam, c), set()).add(path)
        idx.interfaces |= {(fam, c) for c in ft.interfaces}
        for cls, v in ft.variance.items():
            if v:
                idx.variance.setdefault((fam, cls), v)
        if fam == "go":
            for name, spec in ft.iface_methods.items():
                go_ifaces.setdefault(name, spec)
        for src, dst in ft.conversions:
            b = type_name(dst, None, lang)
            if b:
                idx.conv_into.setdefault((fam, b), set()).add(src)
    _go_implements(idx, go_ifaces, defs)
    return idx


# Methods of library interfaces that repo interfaces often embed.
GO_LIBRARY_IFACES = {"Closer": ["Close"], "Reader": ["Read"], "Writer": ["Write"], "Stringer": ["String"],
                     "error": ["Error"], "ReadCloser": ["Read", "Close"], "WriteCloser": ["Write", "Close"],
                     "ReadWriter": ["Read", "Write"], "Handler": ["ServeHTTP"]}


def _go_implements(idx: Index, ifaces: dict, defs: list[Def]):
    """Go has no `implements`: a struct implements an interface when it has all its methods. Record that as a
    base, so a call through the interface can reach the structs that satisfy it. Interfaces with no methods
    (any, interface{}) are left out: everything satisfies them."""
    if not ifaces:
        return

    def methods(name: str, seen: frozenset = frozenset()) -> set | None:
        if name in seen:
            return set()
        if name not in ifaces:
            short = name.split(".")[-1]
            return set(GO_LIBRARY_IFACES.get(short, [])) if short in GO_LIBRARY_IFACES else None
        own, embedded = ifaces[name]
        out = set(own)
        for e in embedded:
            more = methods(e.split(".")[-1] if e.split(".")[-1] in ifaces else e, seen | {name})
            if more:
                out |= more  # an unknown library interface adds nothing we can check
        return out

    have: dict[str, set] = {}
    for d in defs:
        if d.family == "go" and d.container and d.kind == "method":
            have.setdefault(d.container, set()).add(d.name)
    for name in ifaces:
        need = methods(name)
        if not need:
            continue
        for struct, got in have.items():
            if struct != name and need <= got:
                idx.bases.setdefault(("go", struct), set()).add(name)
    idx._anc.clear()


def _stem(path: str) -> str:
    return posixpath.splitext(posixpath.basename(path))[0]


def _nearest(cands: list[Def], caller: Def) -> list[Def]:
    """Of several same-named defs, keep the ones sharing the most leading folders with the caller.
    (httpx keeps a sync and an async package with the same class names side by side.)"""
    if len(cands) < 2:
        return cands
    mine = caller.path.split("/")[:-1]

    def shared(d: Def) -> int:
        theirs = d.path.split("/")[:-1]
        n = 0
        while n < min(len(mine), len(theirs)) and mine[n] == theirs[n]:
            n += 1
        return n

    best = max(shared(d) for d in cands)
    return [d for d in cands if shared(d) == best]


def pretty(name: str) -> str:
    """C#'s Pipe`1 (the generic Pipe<T>) as a reader writes it, and Java's Builderǂ3f9a1c as Builder."""
    name = plain(name)
    def arity(m):
        n = int(m.group(1))
        return "<T>" if n == 1 else "<" + ", ".join(f"T{i + 1}" for i in range(n)) + ">"
    return re.sub(r"`(\d+)", arity, name)


def _overload_key(d: Def) -> tuple:
    # C# partial classes spread one class over several files (Polly's ResiliencePipeline).
    return (d.container, d.name) if d.family == "csharp" else (d.path, d.container, d.name)


def _class_identity(d: Def, idx: Index) -> tuple:
    """Which class a method belongs to: same-named classes in different places are different classes,
    except a C# partial class, Go's methods spread over a package, and Rust's impls within one crate."""
    if d.family == "csharp":
        return (d.qual.split(" #")[0].rpartition(".")[0],)  # Scheduled.Handler and Deleted.Handler are two classes
    if d.family == "go":
        return (posixpath.dirname(d.path), d.container)
    if d.family == "rust":
        return (idx.crate_of(d.path), d.container)
    return (d.path, d.container)


def _drop_receiver(call: Call, d: Def) -> bool:
    # Class.method(obj, x) in Python, Type::method(value, x) in Rust: the receiver is an argument. So it is in C#
    # when an extension method is called as what it is, a static one: Ext.Often(repo, x), Often(repo, x).
    if d.this_type and d.family == "csharp":
        return call.kind == "self" and call.plain or call.hint == d.container and not call.typed_receiver
    if not (call.kind == "other" and call.hint and call.hint == d.container and not call.typed_receiver
            and call.receiver == call.hint):
        return False
    if d.family == "rust":  # Repo::open(path) takes no self, so its first argument is path
        return bool(re.search(r"\(\s*(&\s*('\w+\s+)?)?(mut\s+)?self\b", d.signature))
    return d.family == "python" and not d.modifiers & {"staticmethod", "classmethod"}


STRING_METHODS = set("StartsWith EndsWith Contains Replace Split Trim TrimStart TrimEnd IndexOf LastIndexOf Substring "
                     "ToUpper ToLower Equals Insert Remove PadLeft PadRight CompareTo CopyTo ToCharArray".split())


def _extensions(cands: list[Def], hint: str, fam: str, idx: Index) -> list[tuple[Def, str]]:
    """C# extension methods a value of type `hint` can call: `this IServiceProvider sp`, or
    `this TBuilder b` where TBuilder : ResiliencePipelineBuilderBase."""
    line = {hint} | idx.ancestors(fam, hint)
    out = []
    for d in cands:
        if not d.this_type or hint in ("string", "String") and (d.name in STRING_METHODS or d.name.startswith(("To", "IndexOf"))):  # its own method goes first
            continue
        tn = type_name(d.this_type, None, d.lang)
        if tn in line:
            out.append((d, "sure"))
        elif tn in d.tparams:
            bound = d.tparams[tn]
            if bound is None:
                out.append((d, "likely"))
            elif type_name(bound, None, d.lang) in line:
                out.append((d, "sure"))
    return out


def _real_type(call: Call, caller: Def, idx: Index):
    """JavaScript, Rust: the receiver's type under the name its own file gives it, and for a type parameter
    what it must extend: T::parse() with T: Parser."""
    hint = call.hint
    if caller.family in ("java", "csharp") and hint and call.typed_receiver and (hint in caller.tparams or hint in caller.ctparams):
        bound = type_name(caller.tparams.get(hint), None, caller.lang)  # <T extends Repo> void f(T t) { t.save(); }
        if bound and bound != hint:
            call.hint = bound
        return
    if caller.family not in LEXICAL or not hint:
        return
    if hint in caller.tparams or hint in caller.ctparams:
        bound = getattr(call, "_as", None) or caller.tparams.get(hint)
        name = type_name(bound, None, caller.lang) if bound else None
        if not name or name == hint:
            return
        call.hint = hint = name
        call.typed_receiver = True
        call._path = None
    if not (call.typed_receiver or getattr(call, "_path", None) and len(call._path) == 1):
        return
    if caller.family == "rust" and ("rust", hint) in idx.aliases and call.typed_receiver and \
            not any(d.container == hint for d in idx.by_name.get(("rust", call.name), [])):
        # type Patterns = Box<dyn Matcher + Send>: what the name stands for has the method
        text = idx.aliases[("rust", hint)][1]
        meant = type_name(text, None, "rust")
        if meant and meant != hint:
            call.hint = hint = meant
            m = re.search(rf"\b(crate(?:::\w+)*)::{re.escape(meant)}\b", text or "")
            files = rust_files(m.group(1).split("::"), caller.path, idx.layout) if m and idx.layout is not None else None
            if files:  # type Rx<B> = crate::dispatch::Receiver<B>: that one, whatever else is called Receiver here
                call.hint_path = next((h[0] for f in files for h in [idx.type_home(meant, f)] if h), files[0])
                return
    where = getattr(call, "hint_path", None) or caller.path
    if hint in idx.imports.get(where, {}):
        got = idx.origin(hint, where)
        if got and got[1] != hint:
            call.hint, call.hint_path = got[1], got[0]


def _takes(d: Def, call: Call, idx: Index) -> bool:
    """Can `d` take the arguments of this call, as far as their number and types say?"""
    drop = _drop_receiver(call, d)
    if call.args is not None and fit(d.params, call, drop)[0] is False:
        return False
    compat = idx.compat(d, call)
    return all(compat(i, p) is not False for i, p in aligned(d.params, call, drop, d.family in OVERLOADS))


def _closeness(info, text: str | None, d: Def, compat) -> int | None:
    """C#: how closely a parameter takes an argument: 3 exactly, or a type parameter that becomes it; 2 after a
    conversion; 0 as an object. None when that cannot be told."""
    t = re.sub(r"[?\s]", "", text or "")
    if t in d.tparams and t not in d.ctparams:
        bound = d.tparams[t]  # where T : IRequest: only what is one
        return 3 if not bound or compat(info, Param("", "req", bound)) else None
    if t in ("object", "dynamic"):
        return 0
    if info is None:  # only sure to fit a type parameter exactly, see above
        return None
    own = {p for p in d.tparams if p not in d.ctparams}
    if info[0] == "lambda" and len(info) > 3:
        want, ret, waits = delegate_return(text), info[3].get("ret"), info[3].get("async")
        if want is None or compat(info, Param("", "req", text)) is False:
            return None
        if want == "void":
            return 3 if info[2] == "void" else 1
        if waits:
            want = (args_of(want, "csharp") or ["void"])[0]
            ret = ret or ("void" if info[2] is False else None)
        elif info[2] is False and not ret:
            ret = "Task"
        return _exactly(want, ret, own)
    if info[0] == "type":
        if mentions(text, own) and _exactly(text, info[1], own) == 3:
            return 3
        return 3 if re.sub(r"[?\s]", "", info[1]) == t else 2 if compat(info, Param("", "req", text)) else None
    if info[0] == "lit":
        exact = {"text": "string", "bool": "bool", "number": "double" if info[2:] == ("float",) else "int"}.get(info[1])
        return 3 if exact == t else 2 if compat(info, Param("", "req", text)) else None
    return 2 if compat(info, Param("", "req", text)) else None


def _exactly(want: str, given: str | None, own: set) -> int | None:
    """3 if `want` becomes `given` once its type parameters are filled in from it, else 2: a conversion."""
    if not given:
        return None
    m: dict = {}
    unify(want, given, own, m)
    return 3 if re.sub(r"[?\s]", "", substitute(want, m)) == re.sub(r"[?\s]", "", given) else 2


def _priority(d: Def) -> int:
    m = re.search(r"\[OverloadResolutionPriority\((-?\d+)\)\]", d.text[:1500].split("{")[0])
    return int(m.group(1)) if m else 0


def _best_overload(found: list, call: Call, idx: Index) -> Def | None:
    """C#: the overload that takes every argument at least as closely as each other one, and one more closely; or, if
    all are alike, the one that is not generic, needs no `params` and leaves no default out. None when unclear."""
    rows = []
    for d, _ in found:
        pairs = aligned(d.params, call, _drop_receiver(call, d), True)
        given = len(call.arg_info) - (1 if _drop_receiver(call, d) else 0)
        texts = [p.type_text for _, p in pairs]
        if len(pairs) != given or None in texts:
            return None
        compat = idx.compat(d, call)
        slots = [p for p in d.params or [] if p.kind in ("req", "opt")]
        spread = any(p.kind == "var" for p in d.params or []) and not any(p.kind == "whole" for _, p in pairs)
        own = len([t for t in d.tparams if t not in d.ctparams])
        names = {t for t in d.tparams if t not in d.ctparams}
        texts = [i[1] if i and i[0] == "type" and mentions(t, names) and _exactly(t, i[1], names) == 3 else t
                 for (i, _), t in zip(pairs, texts)]
        texts = [re.sub(r"[?\s]", "", t) for t in texts]
        rows.append((d, texts, [_closeness(i, p.type_text, d, compat) for i, p in pairs],
                     (spread, own > 0, len(slots) - given)))

    def beats(a, b) -> bool:
        more = False
        for ta, tb, x, y in zip(a[1], b[1], a[2], b[2]):
            if ta == tb:
                continue
            if x is None or y is None or x <= y:
                return False  # two conversions, or two function types: C# has finer rules
            more = True
        return more or a[1] == b[1] and a[3] < b[3]
    top = [a for a in rows if all(beats(a, b) for b in rows if b is not a)]
    return top[0][0] if len(top) == 1 else None


def resolve(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """Best guess at which definitions a call refers to, then narrowed when there are several:
    a method of the caller's own type wins, then the ones the arguments fit; overloads that
    still tie are only 'likely'."""
    # f() or g(f) where f is a parameter or a local: that value is called or passed, not a def elsewhere.
    if (call.plain or (call.kind == "ref" and not call.hint and not call.value)) and caller.kind != "module" \
            and call.name in caller.locals and caller.family not in LEXICAL and caller.family != "java":
        return []
    if getattr(call, "_written", None):
        return _written_by_macro(call, caller, idx)
    if getattr(call, "_either", None):
        hits = [next((ds for c in idx.lineage("python", n) for ds in [[d for d in idx.by_name.get(("python", call.name), [])
                                                                      if d.container == c]] if ds), []) for n in call._either]
        call._dispatch = True
        return _few([(d, "likely") for d in dict((id(d), d) for ds in hits for d in ds).values()], idx)
    library = _library_type(call, caller, idx)
    if library and caller.family == "rust" and re.search(r"\b(?:dyn|impl)\s", call.recv_type or ""):
        # Box<dyn Accumulator>, a library's trait: the value may be one of the types here that implement it
        kids = idx.descendants("rust", call.hint)
        call._dispatch = True
        found = [d for d in idx.by_name.get(("rust", call.name), []) if d.container in kids
                 and fit(d.params, call, False)[0] is not False]
        return [(d, "likely") for d in _capped(found, idx)]
    _real_type(call, caller, idx)
    found = _resolve_raw(call, caller, idx) if not library else []
    # Only a known type lets argument checks make a pick certain; a naming habit
    # (`resiliencePipeline` holds a ResiliencePipeline) stays a guess.
    type_known = (call.kind in ("self", "ctor") or call.typed_receiver
                  or bool(call.hint and any(d.container == call.hint for d, _ in found)))
    # Rule out what the caller cannot reach: a private member of another class, a Rust item
    # without `pub` in another crate (axum's examples cannot call PathRouter's methods).
    reach = [x for x in found if not (x[0].private and x[0].container != caller.container and x[0].path != caller.path)
             and not (x[0].crate_only and idx.crate_of(x[0].path) != idx.crate_of(caller.path))]
    if reach or found:
        found = reach
    if caller.family == "rust" and call.name in ("from", "try_from") and call.kind in ("other", "self"):
        found = [(d, "likely") for d, _ in found]  # one `impl From<…>` of those there are, some in std or a macro
    if caller.lang == "csharp" and any("explicit" in d.modifiers for d, _ in found):
        found = [x for x in found if "explicit" not in x[0].modifiers]  # void IStore.Save() is only the interface's
    if call.args and caller.lang == "csharp" and any(d.kind == "property" for d, _ in found):
        # dict.Count(x => …) is not the property Count, unless that holds a function
        found = [x for x in found if x[0].kind != "property" or delegate_params(
            idx.alias_text("csharp", x[0].ret_text or x[0].returns) or x[0].ret_text or x[0].returns) is not None]
    if len(found) < 2:
        return found
    if getattr(call, "_dispatch", False):  # one method of a trait in the types that have it: no overloads to choose from
        fitting = [x for x in found if fit(x[0].params, call, _drop_receiver(call, x[0]))[0] is not False]
        return _few(fitting or found, idx)
    if caller.family == "java" and not call.value:
        if any(c == "sure" for _, c in found) and call.kind in ("other", "self"):
            return _few(found, idx)
        return _java_overload(found, call, caller, idx, type_known)
    if call.kind == "other" and caller.container and call.receiver and "." not in call.receiver:
        same = [x for x in found if x[0].container == caller.container]
        if same and len(same) < len(found):
            found = same
    if caller.lang == "csharp" and call.type_args:  # Timeout<int>(…) is the overload with one type parameter
        same = [x for x in found if len(set(x[0].tparams) - set(x[0].ctparams)) == len(call.type_args)]
        found = same or found
        if len(found) == 1:
            return [(found[0][0], "sure" if type_known else found[0][1])]
    if call.args is not None:
        overloads = len({_overload_key(d) for d, _ in found}) == 1
        fitting = [x for x in found if fit(x[0].params, call, _drop_receiver(call, x[0]))[0] is not False]
        if fitting and len(fitting) < len(found):
            found = fitting
            if overloads and len(found) == 1 and type_known:
                found = [(found[0][0], "sure")]  # the argument count picked the one overload
    if len(found) > 1 and any(a is not None for a in call.arg_info):
        overloads = len({_overload_key(d) for d, _ in found}) == 1
        scored = []
        for d, conf in found:
            compat = idx.compat(d, call)
            verdicts = []
            for i, p in aligned(d.params, call, _drop_receiver(call, d), d.family == "csharp"):
                same = p.kind == "whole" and re.sub(r"[?\s]", "", p.type_text) == re.sub(r"[?\s]", "", i[1])
                verdicts.append(same or compat(i, p))  # Write(message, values) with values an object[]
            if False not in verdicts:
                scored.append((sum(1 for v in verdicts if v), d, conf))
        if scored and caller.lang == "csharp" and overloads:  # [OverloadResolutionPriority(-1)] stands back for the others
            ranks = [_priority(d) for _, d, _ in scored]
            scored = [x for x, r in zip(scored, ranks) if r == max(ranks)]
        if scored:
            best = max(x[0] for x in scored)
            top = [x for x in scored if x[0] == best]
            if len(top) < len(found):
                found = [(d, c) for _, d, c in top]
                if overloads and len(found) == 1 and type_known:
                    found = [(found[0][0], "sure")]  # the argument types picked the one overload
    if len(found) > 1 and caller.lang == "csharp":  # params ReadOnlySpan<object> goes before params object[]
        spans = [x for x in found for p in (x[0].params or [])[-1:] if p.kind == "var" and "Span<" in (p.type_text or "")]
        arrays = [x for x in found for p in (x[0].params or [])[-1:] if p.kind == "var" and "Span<" not in (p.type_text or "")]
        if len(spans) == len(arrays) == 1 and len(found) == 2:
            found = [(spans[0][0], "sure" if type_known else "likely")]
    if len(found) > 1 and caller.lang == "csharp" and call.args is not None and len(call.arg_info) == call.args + len(call.kwargs) \
            and len({_overload_key(d) for d, _ in found}) == 1:
        best = _best_overload(found, call, idx)
        if best is not None:
            # An argument of unknown type may be an `object` itself, which would change the choice.
            return [(best, "sure" if type_known and None not in call.arg_info else "likely")]
    if len(found) > 1 and len({_overload_key(d) for d, _ in found}) == 1:
        found = [(d, "likely") for d, _ in found]  # overloads the arguments cannot tell apart
    elif len(found) > 1 and found[0][0].this_type and call.receiver != found[0][0].container:
        found = [(d, "likely") for d, _ in found]  # C# extension methods of several classes: the same doubt
    return _few(found, idx)


OVERLOADS = ("csharp", "java")  # languages with overloads, whose variable arguments are matched one by one
JAVA_WIDENS = {"byte": 0, "short": 1, "int": 2, "long": 3, "float": 4, "double": 5}
JAVA_BOXES = {"Byte": "byte", "Short": "short", "Integer": "int", "Long": "long", "Float": "float", "Double": "double",
              "Character": "char", "Boolean": "boolean"}


# JDK classes nothing can extend.
JAVA_FINAL = {"String", "Class", "StringBuilder", "StringBuffer", "Optional", "UUID", "URI", "URL", "Locale", "Pattern", "Matcher",
              "Instant", "Duration", "LocalDate", "LocalDateTime", "LocalTime", "ZonedDateTime", "OffsetDateTime", *JAVA_BOXES}


def _java_is(name: str, idx: Index) -> tuple[set, bool | None]:
    """What a Java class is besides itself, and whether that is all: not when it extends something of an unknown
    library (False), or something nobody declares (None), which a generator may write."""
    out, whole = {name, "Object"}, True
    for c in idx.lineage("java", name):
        if ("java", c) in idx.classes or ("java", c) in idx.interfaces:
            out.add(c)
        elif c in jdk():
            out |= set(jdk_line(c))
        else:
            out.add(c)
            whole = False if whole is not None and idx.java_outside(c) else None
    return out, whole


def _java_step(given: str, want: str, idx: Index) -> int | None:
    """Java: 0 if a value of type `given` goes into `want` as it stands, 1 if it must be boxed or unboxed, None if it
    does not go there, 9 if that cannot be told. Both without type arguments."""
    def widens(a: str, b: str) -> bool:
        return a == b or a == "char" and b in ("int", "long", "float", "double") or \
            a in JAVA_WIDENS and b in JAVA_WIDENS and JAVA_WIDENS[a] <= JAVA_WIDENS[b]
    prims = {*JAVA_WIDENS, "char", "boolean"}
    if given in prims and want in prims:
        return 0 if widens(given, want) else None
    if given in prims:
        box = next(b for b, p in JAVA_BOXES.items() if p == given)
        return 1 if _java_step(box, want, idx) == 0 else None
    if want in prims:
        return (1 if widens(JAVA_BOXES[given], want) else None) if given in JAVA_BOXES else None
    if want == "Object" or given == want:
        return 0
    if given.endswith("[]"):
        if not want.endswith("[]"):
            return 0 if want in ("Cloneable", "Serializable") else None
        return None if given[:-2] in prims or want[:-2] in prims else _java_step(given[:-2], want[:-2], idx)
    if want.endswith("[]"):
        return None
    line, whole = _java_is(given, idx)
    if want in line:
        return 0
    if whole or want in JAVA_FINAL:
        return None
    # What a library's class extends is never the repo's.
    return None if whole is False and (("java", want) in idx.classes or ("java", want) in idx.interfaces) else 9


def _erased(text: str | None) -> str:
    """Java: java.util.Map.Entry<K, V>[] as Entry[]."""
    t = (text or "").split("&")[0]
    while "<" in t:
        n = re.sub(r"<[^<>]*>", "", t)
        if n == t:
            break
        t = n
    return re.sub(r"[\w.]+\.(?=[A-Z])", "", clean(t) or "").strip()


def _java_overload(found: list, call: Call, caller: Def, idx: Index, known: bool, strict: bool = False) -> list[tuple[Def, str]]:
    """Which overload javac picks: of those that take the arguments without boxing, else with it, else as variable
    arguments, the one whose parameters all go into every other's. 'likely' for each that is left when unclear."""
    if call.args is None:
        return [(d, "likely") for d, _ in found[:3]]
    rows, doubt = [], None in call.arg_info
    for d, conf in found:
        if fit(d.params, call)[0] is False:
            continue
        compat = idx.compat(d, call)
        own = {n: _erased(b) or "Object" for n, b in d.tparams.items()}
        own.update({n: own.get(n) or "Object" for n in d.ctparams})
        steps, wants, gave, spread = [], [], [], False
        for info, p in aligned(d.params, call, False, True):
            want = _erased(p.type_text)
            want = own[want] if want in own else own[want[:-2]] + "[]" if want[:-2] in own and want.endswith("[]") else want
            wants.append(want)
            spread = spread or p.kind == "var"
            given = info[1] if info and info[0] == "type" else {"text": "String", "bool": "boolean", "number": "int"}.get(
                info[1]) if info and info[0] == "lit" and info[1] != "null" else "Class" if info and info[0] == "classref" else None
            if info and info[0] == "lit" and info[2:] == ("float",):
                given = "double"
            gave.append(_erased(given) if given else None)
            if info is None:
                steps.append(9)
            elif info[0] == "lit" and info[1] == "null":
                steps.append(None if want in JAVA_WIDENS or want in ("char", "boolean") else 0)
            elif given is not None:
                given = _erased(given)
                if given in caller.tparams or given in caller.ctparams:
                    given = _erased(caller.tparams.get(given)) or "Object"
                steps.append(_java_step(given, want, idx))
            else:
                v = compat(info, p)
                basic = want in jdk() and jdk_functional(want) is None or ("java", want) in idx.classes and \
                    ("java", want) not in idx.aliases or want in JAVA_WIDENS or want in ("char", "boolean", "String", "Object") or want.endswith("[]")
                steps.append(None if v is False or basic else 0 if v else 9)
        if None in steps:
            continue
        spread = spread or any(p.kind == "var" for p in d.params or []) and call.args < len(d.params or [])
        rows.append((d, conf, wants, 2 if spread else max([s for s in steps if s != 9], default=0), 9 in steps, steps, gave))
    if not rows:
        return [] if strict else [(d, "likely") for d, _ in found[:3]]

    def beats(a, b) -> bool:
        """`a` surely takes the arguments, and is chosen over `b` whether or not `b` takes them too: what `a` wants is
        the argument's own type or one of the repo's, and `b` could only want a library's, further up."""
        return a[3] <= b[3] and all(
            x == y or x == g or (s == 9 and (("java", x) in idx.classes or ("java", x) in idx.interfaces)) or
            s != 9 and _java_step(x, y, idx) == 0 for x, y, s, g in zip(a[2], b[2], b[5], a[6]))
    if len(rows) > 1:
        top = [a for a in rows if not a[4] and all(beats(a, b) for b in rows if b is not a)]
        if len(top) == 1:
            rows = top
    for i, info in enumerate(call.arg_info) if len(rows) > 1 else ():  # submit(() -> repo.first()): a Callable before a Runnable
        if info and info[0] == "lambda" and len(info) > 3 and info[3].get("ret") not in (None, "void"):
            gives = [r for r in rows if i < len(r[2]) and delegate_return(idx.alias_text("java", aligned(r[0].params, call, False, True)[i][1].type_text)
                                                                          or aligned(r[0].params, call, False, True)[i][1].type_text) not in (None, "void")]
            rows = gives or rows
    open_ = any(r[4] for r in rows)  # an argument whose type is not known
    if not open_:
        rows = [r for r in rows if r[3] == min(x[3] for x in rows)]
    elif any(r[3] < 2 and not r[4] for r in rows):  # one surely takes them as they are: no variable arguments
        rows = [r for r in rows if r[3] < 2]

    def narrower(a, b) -> bool:
        return all(x == y or _java_step(x, y, idx) == 0 for x, y in zip(a[2], b[2]))
    if len(rows) > 1:
        top = [a for a in rows if all(narrower(a, b) and not (narrower(b, a) and a[2] != b[2]) for b in rows if b is not a)]
        if len(top) > 1 and len({(r[0].path, r[0].container) for r in top}) > 1:
            return [(r[0], "likely") for r in top[:3]]
        if len(top) == 1 and not open_:
            rows = top
        elif len(top) == 1 and doubt:
            return [(top[0][0], "likely")] if len(rows) == len(found) else [(r[0], "likely") for r in rows[:3]]
    if len(rows) == 1:
        return [(rows[0][0], "sure" if known else rows[0][1])]
    return [(r[0], "likely") for r in rows[:3]]


SINGLETONS = {"Empty", "None", "Default", "Instance", "Shared", "Zero", "One", "MaxValue", "MinValue", "Infinite",
              "EMPTY", "NONE", "DEFAULT", "INSTANCE", "ZERO", "ONE"}
OBJECT_METHODS = {"Equals", "ReferenceEquals", "GetHashCode", "ToString", "GetType"}
LEXICAL = {"js", "rust"}  # languages where Extractor._binding says which declaration a bare name is


def _by_scope(call: Call, caller: Def, idx: Index, cands: list[Def]) -> list[tuple[Def, str]] | None:
    """JavaScript, Rust: a bare name is what the innermost block around it declares, else an import. None when
    neither says, which leaves only names whose import leads nowhere prmap can see."""
    def latest(hit: list[Def]) -> list[tuple[Def, str]]:
        # Rust has no second declaration of a name, only versions for other builds: #[cfg(unix)], #[cfg(test)].
        return [(d, "sure") for d in (hit[:4] if caller.family == "rust" else hit[-1:])]
    makes = call.kind == "ctor" or call.value in ("arg", "applied")
    bound = getattr(call, "_bound", None)
    here = [d for d in cands if d.path == caller.path]
    if makes and caller.family == "js":
        here += [d for d in idx.ctors.get(("js", call.name), []) if d.path == caller.path]
    if bound is not None:
        sid, inside = bound
        hit = [d for d in here if d.scope == sid or (d.kind == "constructor" and sid == -1)] if not inside else []
        return latest(hit)
    imp = idx.imports.get(caller.path, {})
    hit = [d for d in here if d.scope == -1 and not d.container]
    if hit and call.name not in imp:  # a file read block by block: the scope around it was not seen
        return latest(hit)
    i = imp.get(call.name)
    if i is not None:
        if i.files is EXTERNAL:
            return []
        if i.symbol is None or not i.files:
            return None if not i.files else []
        found = idx.lookup(i.files, i.symbol) or (idx.ctor_in(i.files, i.symbol) if makes else [])
        return [(d, "sure") for d in found[:2]]
    stars = [f for k, i in imp.items() if k.startswith("*") and i.files for f in i.files] if caller.family == "rust" else []
    found = idx.lookup(stars, call.name) if stars else []
    if found:
        return [(d, "sure") for d in found[:2]]
    return [] if MODULE in imp or caller.family == "rust" else None


def _nested(found: list[Def], call: Call, caller: Def) -> list[Def]:
    """C#, Java: of methods on same-named nested classes, those of the one meant: Scheduled.Handler, or the Handler inside
    the class around the caller."""
    if len({d.qual.split(" #")[0] for d in found}) < 2:
        return found
    m = re.search(r"([\w.]+)\.\w+$", re.sub(r"<.*>|\?", "", call.recv_type or ""))
    tail = m.group(1).split(".")[-1] if m else getattr(call, "_outer", None)
    named = [d for d in found if tail and tail in d.qual.split(".")[:-2]]
    around = getattr(call, "_scope", None) or caller.qual.split(".")[:-1]
    for n in range(len(around), 0, -1) if not named else ():
        named = [d for d in found if d.qual.split(".")[:n] == around[:n]]
        if named:
            break
    return named or found


def _at_home(found: list[Def], call: Call, caller: Def, idx: Index) -> list[Def]:
    """JavaScript, Rust: of methods on same-named types, those of the type this file means by that name."""
    if caller.family in ("csharp", "java"):
        return _nested(found, call, caller)
    if caller.family not in LEXICAL or not found or not call.hint:
        return found
    where = getattr(call, "hint_path", None)
    if where is None and call.recv_expr is not None and call.recv_expr[0] != "name":
        # The type came from some other file. That only matters when the repo has several of that name.
        if len(idx.homes.get((caller.family, call.hint), ())) < 2:
            return found
        home = idx.type_home(call.hint, caller.path)
        return [d for d in found if _is_home(d, home, idx)] or found if home else found
    path = getattr(call, "_path", None)
    if path and len(path) > 1 and not call.typed_receiver:
        files = _rust_module_of(path[:-1], caller, idx)
        if files is EXTERNAL:
            return []
        home = next((h for f in files for h in [idx.type_home(call.hint, f)] if h), None)
    else:
        home = idx.type_home(call.hint, where or caller.path)
    if home is None:
        return found
    if caller.family == "js":  # class Hono extends HonoBase, itself another file's Hono
        kin = set().union(*(idx.kin(call.hint, f) for f in home)) if home else set()
        return [d for d in found if d.path in home or (d.path, d.container) in kin]
    return [d for d in found if _is_home(d, home, idx)]


def _is_home(d: Def, home: list[str], idx: Index) -> bool:
    return d.path in home or (d.family == "rust" and any(idx.crate_of(h) == idx.crate_of(d.path) for h in home)
                              and d.path not in idx.homes.get((d.family, d.container), ()))


def _written_by_macro(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """Rust: a call in the code a macro writes. Only its name and path are there to go by, so it is linked where
    they leave one choice, and never as certain."""
    cands = [d for d in idx.by_name.get(("rust", call.name), []) if d.kind in ("function", "method")]
    segs = call._path_written
    if call._written == "method":
        cands = [d for d in cands if d.container] if call.name not in COMMON else []
        base = next((d.container for d in cands if d.container in idx.traits), None) or next(
            (t for d in cands for t in idx.ancestors("rust", d.container) if t in idx.traits
             and all(x.container in idx.descendants("rust", t) for x in cands)), None)
        if base and all(d.container == base or d.container in idx.descendants("rust", base) for d in cands):
            return [(d, "likely") for d in _capped(cands, idx)]  # one trait's method
    elif segs and segs[-1][:1].isupper():
        kids = idx.descendants("rust", segs[-1]) if segs[-1] in idx.traits else set()
        cands = [d for d in cands if d.container == segs[-1] or d.container in kids]
        if kids:  # SanitizeErr::sanitize($arg): any type with that trait
            return [(d, "likely") for d in _capped(cands, idx)]
    else:
        cands = [d for d in cands if not d.container]
        if segs:
            cands = [d for d in cands if segs[-1] in (_stem(d.path), posixpath.basename(posixpath.dirname(d.path)))
                     or segs[-1] in idx.mods.get(d.path, ())] or cands
        else:
            cands = [d for d in cands if d.path == caller.path] or cands
    # Two versions of one function for different builds are one choice.
    return [(d, "likely") for d in cands[:3]] if len({(d.path, d.container) for d in cands}) == 1 else []


def _rust_module_of(segs: list[str], caller: Def, idx: Index) -> list[str] | None:
    """The files of `segs` in crate::flags::parse() or, after `use crate::flags`, flags::parse()."""
    if segs[-1] in idx.mods.get(caller.path, ()) and (len(segs) == 1 or segs[0] == "self"):
        return [caller.path]  # mod convert { fn str() } in this file
    i = idx.imports.get(caller.path, {}).get(segs[0])
    if i is not None:
        if i.files is EXTERNAL:
            return EXTERNAL
        if i.symbol is None and len(segs) == 1:
            return i.files
        return []
    return rust_files(segs, caller.path, idx.layout) if idx.layout is not None else []


def _in_module(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]] | None:
    """Rust: a function named through its module. None when the path names a type, or nothing we can follow."""
    path = getattr(call, "_path", None)
    if not path or path[-1][:1].isupper() or path == ["Self"]:
        return None
    files = _rust_module_of(path, caller, idx)
    if files is EXTERNAL:
        return []
    found = idx.lookup(files, call.name) if files else []
    if not found and files:  # mod inner { fn f() } written inside that file
        found = [d for f in files for d in idx.by_file.get((f, call.name), []) if not d.container]
    if not found and files and len(path) > 1:  # grep::printer::f(), after `pub extern crate grep_printer as printer` in grep
        given = [i.files for f in files for i in [idx.imports.get(f, {}).get(path[-1])] if i is not None and i.files and i.symbol is None]
        found = idx.lookup(given[0], call.name) if given else []
    return [(d, "sure") for d in found[:2]] if found else None


def _in_package(found: list[Def], call: Call, caller: Def, idx: Index) -> list[Def]:
    """Go: of methods on same-named types, those of the package the receiver's type names. caddyconfig.Adapter
    (an interface) is not caddyfile.Adapter (a struct), and a plain Adapter is the package's own."""
    if caller.family != "go" or not found or not call.typed_receiver or not call.recv_type:
        return found
    m = re.search(rf"(?<![\w.])(?:(\w+)\.)?{re.escape(call.hint or '')}\b", call.recv_type)
    written = getattr(call, "hint_path", None) or (caller.path if call.recv_expr is None else None)
    if not m or written is None:
        return found  # a field's type: which file declared it is not kept
    if m.group(1):
        i = idx.imports.get(written, {}).get(m.group(1))
        if i is None or not i.files:
            return found
        where = {posixpath.dirname(f) for f in i.files}
    else:
        where = {posixpath.dirname(written)}
    return [d for d in found if posixpath.dirname(d.path) in where]


def _library_type(call: Call, caller: Def, idx: Index) -> bool:
    """Go and Python: is the receiver's type one the caller imports from outside the repo? `r httpx.Request` is
    not the repo's own Request, nor http.Client its own Client."""
    if caller.family not in ("go", "python", *LEXICAL) or not call.typed_receiver or not call.hint or not call.recv_type:
        return False
    imp = idx.imports.get(caller.path, {})
    if caller.family in LEXICAL:
        where = getattr(call, "hint_path", None) or (caller.path if call.recv_expr is None else None)
        if where is None:
            return False
        imp = idx.imports.get(where, {})
        m = re.search(rf"(?<![\w.:])(\w+)(?:\.|::)(?:\w+(?:\.|::))*{re.escape(call.hint)}\b", call.recv_type)
        if m and m.group(1) not in ("crate", "self", "super"):  # walkdir::Error is not this repo's Error
            if m.group(1) in imp or caller.family == "js":
                return m.group(1) in imp and imp[m.group(1)].files is EXTERNAL
            return m.group(1) not in idx.mods.get(where, ()) and idx.layout is not None \
                and rust_files([m.group(1)], where, idx.layout) is EXTERNAL
        return call.hint in imp and imp[call.hint].files is EXTERNAL
    m = re.search(rf"(?<![\w.])((?:\w+\.)*){re.escape(call.hint)}\b", call.recv_type)
    if not m or getattr(call, "hint_path", None):
        return False
    first = m.group(1).split(".")[0] or (call.hint if caller.family == "python" else "")
    return first in imp and imp[first].files is EXTERNAL


MAX_IMPLEMENTATIONS = 8
MAX_CHANGED_IMPLEMENTATIONS = 40


def _few(found: list, idx: Index) -> list:
    """Three guesses at most, but every changed method among them: a reviewer must see what may call it."""
    ours = [x for x in found if id(x[0]) in idx.changed][:MAX_CHANGED_IMPLEMENTATIONS]
    return (ours + [x for x in found if id(x[0]) not in idx.changed])[:max(3, len(ours))]


def _capped(impls: list[Def], idx: Index) -> list[Def]:
    """At most eight implementations, plus the ones the PR changes: a changed method must not lose its callers
    for coming late in the alphabet."""
    impls = sorted(impls, key=lambda d: (d.path, d.start))
    ours = [d for d in impls if id(d) in idx.changed][:MAX_CHANGED_IMPLEMENTATIONS]
    return ours + [d for d in impls if id(d) not in idx.changed][:max(0, MAX_IMPLEMENTATIONS - len(ours))]


def implementations(target: Def, call: Call | None, idx: Index) -> list[Def]:
    """Methods a call to `target` may land in at run time: the overrides in classes that extend or implement
    target's class. Only where a call can dispatch: interfaces and traits; virtual, abstract and override
    methods in C#; any non-static, non-final method in Java, Python and TypeScript."""
    if target.kind not in ("method", "property") or not target.container or target.family == "go":
        return []
    mods = target.modifiers
    if mods & {"static", "private", "final", "sealed", "staticmethod"}:
        return []
    fam = target.family
    iface = (fam, target.container) in idx.interfaces
    if fam == "rust" and not iface:
        return []
    kids = idx.descendants(fam, target.container)
    if not kids:
        return []
    out = [d for d in idx.by_name.get((fam, target.name), []) if d.container in kids and d.kind == target.kind]
    if fam == "csharp" and not iface:
        out = [d for d in out if "override" in d.modifiers]
    if call is not None:
        out = [d for d in out if fit(d.params, call, False)[0] is not False]
    out = [d for d in out if _same_parameters(d, target)]
    return _capped(_twins_of(out, target, target.container, idx), idx)


def sole_implementation(target: Def, impls: list[Def], idx: Index) -> Def | None:
    """The one place a call to `target` can run, when target has no code of its own (an interface or abstract
    method) and the repo has exactly one implementation of it outside its tests: OrderService.place and its
    only OrderServiceImpl.place. Same-named classes elsewhere count too, so no twin is hidden. A library's
    interface may be implemented by its users, outside the repo; that is not knowable here."""
    if target.has_body and "abstractmethod" not in target.modifiers:  # Python's abstract methods have a body
        return None
    live = [d for d in impls if not is_test_path(d.path)]
    if len(live) != 1:
        return None
    kids = idx.descendants(target.family, target.container)
    twins = [d for d in idx.by_name.get((target.family, target.name), [])
             if d.container in kids and d.kind == target.kind and not is_test_path(d.path)
             and _same_parameters(d, target)]
    return live[0] if len(twins) == 1 else None


def _same_parameters(override: Def, base: Def) -> bool:
    """An override takes the same parameter types as the method it overrides: read(char[]) does not override
    read(CharBuffer). Where either side's types are not written (Python, JavaScript), the count decides."""
    a = [p for p in override.params or [] if p.kind in ("req", "opt", "var")]
    b = [p for p in base.params or [] if p.kind in ("req", "opt", "var")]
    if override.params is None or base.params is None:
        return True
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x.type_text and y.type_text:
            tx, ty = type_name(x.type_text, override.container, override.lang), type_name(y.type_text, base.container, base.lang)
            arr = x.type_text.replace(" ", "").endswith("[]") != y.type_text.replace(" ", "").endswith("[]")
            generic = ty in base.tparams or ty in base.ctparams or tx in override.tparams
            if (tx != ty or arr) and not generic:
                return False
    return True


def _nearest_twins(defs: list[Def], near: Def) -> list[Def]:
    """Classes are matched by name, so httpx's sync and async packages each have a Connection extending
    their own Transport. Of same-named classes, keep the ones nearest `near`."""
    groups: dict[str, list[Def]] = defaultdict(list)
    for d in defs:
        groups[d.container].append(d)
    return [d for g in groups.values() for d in (_nearest(g, near) if len({x.path for x in g}) > 1 else g)]


def _twins_of(defs: list[Def], near: Def, base: str, idx: Index) -> list[Def]:
    """The same for what implements `base`, except where the repo has one `base`: then both of axum's structs named
    Form implement that one trait, and a call through it may reach either."""
    if near.family == "rust" and len(idx.traits.get(base, ())) == 1:
        return defs
    return _nearest_twins(defs, near)


def _via_imports(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]] | None:
    """What the caller's own imports say. None when they say nothing about this call;
    [] when the name comes from outside the repo."""
    imp = idx.imports.get(caller.path)
    if not imp:
        return None
    if _is_variable(call):
        return None
    if caller.family in ("go", "python") and call.receiver and call.receiver in caller.locals and caller.kind != "module":
        return None  # a local or parameter with the name of a module: auth.login() where auth is a fixture
    if call.kind == "other" and call.recv_expr is not None and call.receiver is None:
        files = idx.module_of(call.recv_expr, caller)  # flask.json.dumps(…), pkg.mod.run()
        if files:
            ds = [d for d in idx.lookup(files, call.name)] or idx.ctor_in(files, call.name)
            if ds:
                return [(d, "sure") for d in ds[:2]]
    if call.kind in ("bare", "ctor", "ref") and call.name in imp:
        i = imp[call.name]
        if i.files is EXTERNAL:
            return []
        if i.files and i.symbol and i.symbol not in ("default", "*"):
            ds = idx.lookup(i.files, i.symbol) or idx.ctor_in(i.files, i.symbol)
            if ds:
                return [(d, "sure") for d in ds[:2]]
        return None
    if call.kind == "other" and call.receiver and call.receiver in imp:
        i = imp[call.receiver]
        if i.files is EXTERNAL:
            return []
        if i.files and i.symbol is None:  # module alias: utils.helper(), pkg.Func()
            ds = idx.lookup(i.files, call.name) or idx.ctor_in(i.files, call.name)
            if ds:
                return [(d, "sure") for d in ds[:2]]
    return None


def _resolve_value(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """A name used as a value in Go or Python. Nearly every such name is a variable or a field, so only proof
    counts: the name's own scope, an import, or a receiver whose type is known. Never the name alone."""
    fam = caller.family
    cands = idx.by_name.get((fam, call.name), [])
    if fam in ("python", "js"):  # reading x.size runs the property's getter, writing it the setter
        cands = [d for d in cands if (d.accessor == "set") == (call.value == "store")
                 and not (call.value == "store" and d.accessor is None)]
    makes = call.value in ("arg", "applied")  # a class passed on is there to be made; one merely named is not
    imp = idx.imports.get(caller.path, {})

    if getattr(call, "_makes", False):  # Repo::new
        made = _java_class(idx.ctors.get((fam, call.name), []), call, caller, idx)
        return [(d, "sure" if len(made) == 1 else "likely") for d in made[:3]]

    def of_class(cls: str, where: str | None = None) -> list[tuple[Def, str]]:
        for c in idx.lineage(fam, cls):
            named = [d for d in cands if d.container == c]
            if c != cls:
                named = idx.trait_only(fam, c, named)
            if c == cls and named:
                kept = _at_home(_in_package(named, call, caller, idx), call, caller, idx)
                if not kept and fam in LEXICAL:
                    return []
                named = kept
            hit = _nearest(named, caller)
            if hit:
                hit = [d for d in hit if where and d.path == where] or hit
                one = len({_class_identity(d, idx) for d in hit}) == 1
                return [(d, "sure" if one else "likely") for d in hit[:2]]
            if call.name in idx.members.get((fam, c), {}) and (fam, c) not in idx.interfaces:
                return []  # a field of that name
        # h.Serve where h is an interface: any type that implements it.
        kids = idx.descendants(fam, cls)
        impls = _nearest_twins([d for d in cands if d.container in kids], caller)
        return [(d, "likely") for d in _capped(impls, idx)] if (fam, cls) in idx.interfaces else []

    if call.plain and fam in LEXICAL:
        return _by_scope(call, caller, idx, cands) or []
    if call.plain and fam == "csharp":  # the class's own member, or one of a class around it or below it
        if call.name in caller.locals or not caller.container:
            return []
        outer = caller.qual.split(".")[-3::-1]
        for cls in dict.fromkeys([caller.container, *outer]):
            if (fam, cls) in idx.classes:
                hit = of_class(cls)
                own = next((t for c in idx.lineage(fam, cls) for t in [idx.members.get((fam, c), {}).get(call.name)] if t), None)
                if getattr(call, "_base", None) and own and type_name(own, None, caller.lang) == call.name:
                    if call._base in SINGLETONS or type_name(idx.members.get((fam, call.name), {}).get(call._base), None,
                                                             caller.lang) == call.name:
                        return []  # LogLevel.Trace, a value the type itself holds: the type, not the property LogLevel
                    return [(d, "likely") for d, _ in hit]  # CancellationToken.None: the property, or its type?
                if hit or call.name in idx.members.get((fam, cls), {}):
                    return hit
        return []
    if call.plain:
        if call.name in imp:
            i = imp[call.name]
            if not i.files or not i.symbol:
                return []
            found = idx.lookup(i.files, i.symbol) or (idx.ctor_in(i.files, i.symbol) if makes else [])
            return [(d, "sure") for d in found[:2]]
        funcs = [d for d in cands if not d.container and d.kind != "module"]
        here = [d for d in funcs if d.path == caller.path]
        if not here and fam == "go":  # the rest of the package; its test files only from other test files
            here = [d for d in funcs if posixpath.dirname(d.path) == posixpath.dirname(caller.path)
                    and (is_test_path(caller.path) or not is_test_path(d.path))]
        body = caller.container if caller.kind == "alias" else getattr(call, "_in_class", None)
        if not here and body:  # in a class body: tag = to_json, choices = property(_get, _set)
            here = [d for d in cands if d.container == body and d.path == caller.path]
        if not here and makes:
            here = [d for d in idx.ctors.get((fam, call.name), []) if d.path == caller.path]
        if not here and fam == "python":
            stars = [f for k, i in imp.items() if k.startswith("*") and i.files for f in i.files]
            here = idx.lookup(stars, call.name) if stars else []
        return [(here[-1] if fam == "python" else here[0], "sure")] if here else []
    if call.typed_receiver and call.hint:
        return of_class(call.hint, getattr(call, "hint_path", None))
    if fam == "rust":
        found = _in_module(call, caller, idx)
        if found is not None or not call.receiver:
            return found or []
        call.hint = call.receiver
        return of_class(call.receiver)
    r = (call.receiver or "").strip("(*)")
    if not r or (r.split(".")[0] in caller.locals and fam != "js") or _is_variable(call):
        return []
    files = idx.module_of(call.recv_expr, caller) if fam == "python" else []
    if files or (r in imp and imp[r].symbol is None):  # a module or package: lib.target, pkg.lib.target
        files = files or imp[r].files or []
        found = [d for d in idx.lookup(files, call.name) if d in cands] or (idx.ctor_in(files, call.name) if makes else [])
        return [(d, "sure") for d in found[:2]]
    cls = r.split(".")[-1]
    if (fam, cls) in idx.classes and (r not in imp or imp[r].files is not EXTERNAL):
        call.hint = call.hint or (cls if fam == "js" else None)
        return of_class(cls)  # Srv.stat, (*Srv).Handle, store.Repo.Save
    return []


def _is_variable(call: Call) -> bool:
    """JavaScript: is the receiver a variable or parameter declared in this file, not an import?"""
    return getattr(call, "_recv_bound", None) is not None and getattr(call, "_recv_bound")[1]


def _may_be(hint: str, this: str, d: Def, idx: Index) -> bool:
    """C#: may a library type `hint` be what an extension method on `this` wants? Only what it implements."""
    if this in d.tparams or this in ("object", hint):
        return True
    return ("csharp", this) not in idx.classes and bool(re.match(r"I[A-Z]", this)) and (hint in COLLECTIONS or not re.match(r"I[A-Z]", hint)
                                                                                        ) and hint not in CS_KEYWORD_TYPES


CS_KEYWORD_TYPES = {"string", "int", "long", "bool", "char", "double", "float", "decimal", "byte", "short", "object",
                    "uint", "ulong", "ushort", "sbyte"}


def _is_library(call: Call, caller: Def, idx: Index) -> bool:
    """C#, Java: is the receiver of a type, or a class named as it stands, that the repo does not have?"""
    fam, hint = caller.family, call.hint
    if (fam, hint) in idx.classes or (fam, hint) in idx.interfaces or (fam, hint) in idx.aliases \
            or hint in caller.tparams or hint in caller.ctparams:
        return False
    return call.typed_receiver or fam == "csharp" and hint in CS_KEYWORD_TYPES or \
        call.receiver == hint and hint not in caller.locals and hint[:1].isupper()


def _java_scope(call: Call, caller: Def) -> list[str]:
    """The classes around a call, the innermost first."""
    scope = getattr(call, "_scope", None)
    if scope is None:
        scope = caller.within
    of = getattr(call, "_of", None)
    scope = scope[::-1]
    return scope[scope.index(of):][:1] if of in scope else scope


def _java_members(cls: str, call: Call, caller: Def, idx: Index, cands: list[Def]) -> list[Def]:
    """Java: every method of that name a class has, its own first, then the inherited ones it does not override,
    those of a JDK class it extends too (they have no path)."""
    seen: list[Def] = []
    shapes: list[list] = []
    line = idx.lineage("java", cls)
    if len(line) > 2:  # what a class inherits from its superclasses goes before an interface's default method
        line = line[:1] + sorted(line[1:], key=lambda c: ("java", c) in idx.interfaces)
    for c in line:
        own = [d for d in cands if d.container == c]
        if own:
            own = [d for d in own if d.path == caller.path] or _nearest(own, caller)
        elif c in jdk() and ("java", c) not in idx.classes:
            own = [d for d in jdk_methods(c, call.name) if d.container != "Object"]
        for d in own:
            shape = [_erased(p.type_text) for p in d.params or []]
            if shape in shapes or d.path == "" and any(len(x) == len(shape) for x in shapes) and any(
                    len(shape) == len(x) and all(y == z or len(z) < 3 or len(y) < 3 for y, z in zip(shape, x)) for x in shapes):
                continue
            shapes.append(shape)
            seen.append(d)
    return seen


def _java_pick(cls: str, call: Call, caller: Def, idx: Index, cands: list[Def]) -> list[tuple[Def, str]] | None:
    """Java: which of a class's methods of that name is called. [] when it is the JDK's, None when it has none."""
    seen = _java_members(cls, call, caller, idx, cands)
    if not seen:
        return None
    found = [(d, "sure") for d in seen]
    if len(found) > 1 or not seen[0].path:
        fits = _java_overload(found, call, caller, idx, True, strict=True)
        whole = _java_is(cls, idx)[1]
        found = fits or ([] if not whole else [(d, "likely") for d in seen[:3]])
    return [(d, c) for d, c in found if d.path]


def _java_own(call: Call, caller: Def, idx: Index, cands: list[Def]) -> list[tuple[Def, str]]:
    """Java: save() is a method of the innermost class around the call that has one of that name, inherited ones
    included; else a static import. Never a method of some other class."""
    for cls in _java_scope(call, caller):
        hit = _java_pick(cls, call, caller, idx, cands)
        if hit is not None:
            return hit
    imp = [n for n in idx.java_imports.get(caller.path, ()) if n.endswith("." + call.name) or n.endswith(".*")]
    for c in dict.fromkeys(c for n in imp for c in idx.java_named(n.split(".")[-2])):
        hit = _java_pick(c, call, caller, idx, cands)
        if hit:
            return hit
    return []


def _java_class(found: list[Def], call: Call, caller: Def, idx: Index) -> list[Def]:
    """Java: the constructors of the class made here; same-named ones were told apart when the file was read (java.py)."""
    return [d for d in found if d.path == caller.path] or _nearest(found, caller)


def _resolve_raw(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """Best guess at which definitions a call refers to. 'sure' or 'likely'."""
    fam = caller.family
    if call.value:
        return _resolve_value(call, caller, idx)
    cands = idx.by_name.get((fam, call.name), [])
    if fam in LEXICAL and call.kind in ("bare", "ctor", "ref"):
        found = _by_scope(call, caller, idx, [d for d in cands if d.kind != "constructor"])
        if found is not None:
            return found
    if fam == "rust" and call.kind == "other":
        found = _in_module(call, caller, idx)
        if found is not None:
            return found
    by_import = _via_imports(call, caller, idx)
    if by_import is not None:
        return by_import

    if fam == "python" and call.kind in ("bare", "ctor"):
        # A bare name is this file's own or an import's; open(…) is not some other file's open().
        imp = idx.imports.get(caller.path, {})
        if call.name not in imp and not any(k.startswith("*") for k in imp) and caller.path in idx.imports:
            own = [d for d in cands if d.path == caller.path and not d.container]
            made = [d for d in idx.ctors.get((fam, call.name), []) if d.path == caller.path]
            return [(d, "sure") for d in (own or made)[-1:]]
    if call.kind == "ctor" or (call.kind == "bare" and fam == "python" and (fam, call.name) in idx.classes):
        c = _nearest(idx.ctors.get((fam, getattr(call, "_cls", call.name)), []), caller)
        if fam == "java":
            c = _java_class(c, call, caller, idx)
            rec = idx.records.get(getattr(call, "_cls", call.name))
            if rec is not None and call.args == len(rec):  # new Size(1, 2) when only Size(String) is written: the record's own
                shape = [_erased(t) for _, t in rec]
                if not any([_erased(p.type_text) for p in d.params or []] == shape for d in c):
                    own = [Def("", "java", "java", call.name, call.name, call.name, "constructor", 0, 0, "", call.name)]
                    own[0].params = [Param(n, "req", t) for n, t in rec]
                    same = [d for d in c if d.params is not None and len(d.params) == len(rec) or any(p.kind == "var" for p in d.params or [])]
                    got = _java_overload([(d, "sure") for d in same + own], call, caller, idx, True) if same else []
                    return [(d, k) for d, k in got if d.path]
        if fam == "csharp":
            c = _nested(c, call, caller)
            around = [x for x in caller.qual.split(".")[:-1]]
            for n in range(len(around), 0, -1) if not getattr(call, "_outer", None) else ():  # the class inside this one, which may have no constructor written
                q = ".".join([*around[:n], getattr(call, "_cls", call.name)])
                if q in idx.quals.get(caller.path, ()):
                    c = [d for d in c if ".".join(d.qual.split(" #")[0].split(".")[:-1]) == q]
                    break
        return [(d, "sure" if len(c) == 1 else "likely") for d in c]
    if not cands:
        return []

    if call.kind == "self" and fam == "java":
        return _java_own(call, caller, idx, cands)
    if call.kind == "self":
        same = [d for d in cands if d.container and d.container == caller.container]
        if fam == "csharp" and same and not any(_takes(d, call, idx) for d in same):
            # Transform(x) in a class whose own Transform takes something else: a base's, or object's Equals(a, b).
            up = next((ds for b in idx.lineage(fam, caller.container)[1:]
                       for ds in [[d for d in cands if d.container == b and _takes(d, call, idx)]] if ds), None)
            if up or call.name in OBJECT_METHODS:
                return [(d, "sure") for d in up or []]
        if same:
            local = [d for d in same if d.path == caller.path] or same
            return [(d, "sure") for d in local]
        # Inherited from a base the repo defines: sure. Otherwise (Java's static imports) a guess.
        if caller.container:
            for base in idx.lineage(fam, caller.container)[1:]:
                inherited = _nearest(idx.trait_only(fam, base, [d for d in cands if d.container == base]), caller)
                if inherited:
                    return [(d, "sure" if len({_class_identity(x, idx) for x in inherited}) == 1 else "likely")
                            for d in inherited]
        line = idx.lineage(fam, caller.container) if caller.container else []
        # A base class calling what only its subclasses write: `protected abstract getHeaders(event)`. In Rust also
        # `impl<T> Expected for T where T: Visitor`, where self is any Visitor.
        above = caller.container
        if fam == "rust" and above in (*caller.tparams, *caller.ctparams):
            above = type_name(caller.tparams.get(above), None, "rust")
        below = idx.descendants(fam, above) if above else set()
        written = [d for d in cands if d.container in below]
        if written and (fam != "js" or not any("=>" in (idx.members.get((fam, c), {}).get(call.name) or "") for c in line)):
            call._below, call._dispatch = f"{above}.{call.name}", True
            return [(d, "likely") for d in _capped(_twins_of(written, caller, above, idx), idx)]
        if any(call.name in idx.members.get((fam, c), {}) for c in line):
            return []  # self.app(scope), app a field that holds a function
        meths = [d for d in cands if d.container]
        return [(d, "likely") for d in meths] if 0 < len(meths) <= 2 else []

    # Go, Python: `client.Do(…)` where client is a variable of unknown type, not the type or module `client`.
    local = (fam in ("go", "python") and not call.typed_receiver and call.receiver is not None
             and call.receiver == call.hint and call.receiver in caller.locals and caller.kind != "module") or (
                 not call.typed_receiver and _is_variable(call))
    if getattr(call, "_foreign", False):
        return []  # a value a library gave back
    if fam == "java" and call.hint and ((fam, call.hint) in idx.classes or (fam, call.hint) in idx.interfaces) \
            and (call.typed_receiver or call.receiver == call.hint and call.hint not in caller.locals):
        hit = _java_pick(call.hint, call, caller, idx, cands)
        if hit is not None:
            return hit
    if call.hint:
        named = [d for d in cands if d.container == call.hint] if not local else []
        kept = _at_home(_in_package(named, call, caller, idx), call, caller, idx)
        if named and not kept and fam in LEXICAL:
            return []  # another type of that name
        hinted = _nearest(kept, caller)
        if fam == "csharp" and hinted and call.typed_receiver and not any(_takes(d, call, idx) for d in hinted):
            up = next((ds for b in idx.lineage(fam, call.hint)[1:]
                       for ds in [[d for d in cands if d.container == b and _takes(d, call, idx)]] if ds), None)
            if not up:  # none of its own takes these arguments: an extension method does
                ext = [(d, c) for d, c in _extensions(cands, call.hint, fam, idx) if _takes(d, call, idx)]
                if ext:
                    return ext
            hinted = up or ([] if call.name in OBJECT_METHODS else hinted)
        if not hinted and (call.typed_receiver or fam == "rust" and getattr(call, "_path", None) and call.hint[:1].isupper()):
            for base in idx.lineage(fam, call.hint)[1:]:  # inherited, or a Go embedded struct's
                hinted = _nearest(idx.trait_only(fam, base, [d for d in cands if d.container == base]), caller)
                if hinted:
                    break
            if not hinted and fam == "csharp":
                ext = _extensions(cands, call.hint, fam, idx)
                if ext:
                    return ext
            if not hinted and fam == "go" and (fam, call.hint) in idx.interfaces:
                # conf.Adapter, an interface, may hold any type with its methods, file.Adapter among them.
                kids = idx.descendants(fam, call.hint) | {call.hint}
                impls = [d for d in cands if d.container in kids]
                if impls:
                    return [(d, "likely") for d in _capped(impls, idx)]
            if not hinted and getattr(call, "_super", False):
                return []  # super.read() in a class extending a library class: the library's method
            if not hinted:
                # An interface or trait that declares the method without a body (TypeScript, Rust, Go
                # embedding aside): any class implementing it may be the one called.
                kids = idx.descendants(fam, call.hint)
                if fam == "rust" and not call.typed_receiver and call.hint not in idx.traits:
                    kids = ()  # Default::default(): a library's trait, and nothing here says which type is meant
                impls = _twins_of([d for d in cands if d.container in kids], caller, call.hint, idx)
                if impls:
                    call._dispatch = True
                    return [(d, "likely") for d in _capped(impls, idx)]
        where = getattr(call, "hint_path", None)
        if hinted and where and fam in ("python", "js", "java"):
            # The value came from a constructor in a known file (httpx.HTTPParser(...)): that file's class.
            hinted = [d for d in hinted if d.path == where] or hinted
        if hinted:
            # Two classes of that name in different places (httpx's sync and async twins): not sure which.
            one = len({_class_identity(d, idx) for d in (kept if fam in LEXICAL and set(map(id, hinted)) <= set(map(id, kept))
                                                         and not where else hinted)}) == 1
            return [(d, "sure" if one else "likely") for d in hinted]
        # module.function() / pkg.Func()
        by_module = [d for d in cands if not local and not d.container and
                     (_stem(d.path) == call.hint or posixpath.basename(posixpath.dirname(d.path)) == call.hint)]
        if by_module:
            return [(d, "sure" if len(by_module) == 1 else "likely") for d in by_module[:2]]
        # factory.make() where the class is Factory: a common naming habit, not proof.
        loose = [d for d in cands if d.container and d.container.lower() == call.hint.lower().lstrip("_")]
        if loose:
            return [(d, "likely") for d in _nearest(loose, caller)]
        if call.typed_receiver and (fam, call.hint) in idx.classes:
            return []  # a repo class without it, nor its bases: the method comes from a library base

    if call.kind == "ref":
        # A name passed as a value: only trust it in the same file, or for one top-level function.
        same = [d for d in cands if d.path == caller.path]
        if same:
            return [(same[0], "sure")]
        funcs = [d for d in cands if not d.container and not is_test_path(d.path)]
        return [(funcs[0], "likely")] if len(funcs) == 1 and len(call.name) > 2 else []

    if call.kind == "bare":
        funcs = [d for d in cands if not d.container]
        if fam == "js" and not funcs:
            funcs = [d for d in cands if d.kind == "function" and
                     (d.path == caller.path or not is_test_path(d.path))]
        same_file = [d for d in funcs if d.path == caller.path]
        if same_file:
            return [(same_file[0], "sure")]
        if fam == "go":
            same_pkg = [d for d in funcs if posixpath.dirname(d.path) == posixpath.dirname(caller.path)]
            if same_pkg:  # one file per platform may each declare it: prune_unix.go, prune_other.go
                live = [d for d in same_pkg if not is_test_path(d.path)] or same_pkg
                return [(d, "sure") for d in live[:4]]
        funcs = _nearest(funcs, caller)
        if len(funcs) == 1:
            return [(funcs[0], "sure")]
        if len(funcs) == 2:
            return [(d, "likely") for d in funcs]
        return []

    # kind == "other": receiver type unknown.
    if fam in ("go", "python") and call.typed_receiver and call.hint and not (
            (fam, call.hint) in idx.classes or (fam, call.hint) in idx.interfaces or (fam, call.hint) in idx.aliases
            or call.hint in caller.tparams or call.hint in caller.ctparams or call.hint in ("Any", "any", "object")):
        return []  # known, and not a type of the repo: xs: list, r: *http.Request
    if fam == "rust" and call.typed_receiver and call.hint and not (
            (fam, call.hint) in idx.classes or (fam, call.hint) in idx.homes or (fam, call.hint) in idx.aliases
            or call.hint in caller.tparams or call.hint in caller.ctparams):
        return []  # a PathBuf, a Vec
    if fam == "rust" and getattr(call, "_path", None):
        # TimeoutLayer::new(…): a type whose own method would have been found above. Left are the methods a trait gives
        # it, Opt::command() after #[derive(Parser)], and impls named by a longer path: impl SinkError for io::Error.
        given = [d for d in cands if d.container in idx.traits or (d.container or "").split("::")[-1] == call.hint]
        return [(d, "likely") for d in given] if len(given) < 3 and call.name not in COMMON else []
    if fam in ("csharp", "java") and call.hint and _is_library(call, caller, idx):
        ext = [d for d in cands if d.this_type and call.typed_receiver and call.hint != "dynamic"
               and _may_be(call.hint, type_name(d.this_type, None, d.lang) or "", d, idx)]  # at most an extension method
        return [(d, "likely") for d in ext[:2]]
    if call.name in COMMON or call.name.startswith("__"):
        return []
    if fam in ("rust", "java", "csharp"):
        cands = [d for d in cands if d.container]  # x.f() can only reach a method in these languages
    if fam == "js" and idx.declared(call.name) > len({d.container for d in cands}):
        return []  # an interface or type has a member of that name too: x.query() may well be that one
    cands = _nearest(cands, caller)
    if len(cands) == 1:
        return [(cands[0], "likely")]
    if len(cands) == 2:
        return [(d, "likely") for d in cands]
    return []


def imports_name(text: str, name: str, family: str) -> bool:
    """Does this file import `name`? Evidence that a call refers to that definition and not to
    a local with the same name (hono's tests have `const log = vi.fn()`; hono removed a private `log`)."""
    n = re.escape(name)
    if family == "js":
        pats = [rf"\bimport\s+(type\s+)?\{{[^}}]*\b{n}\b[^}}]*\}}",   # import { a, name } from
                rf"\bimport\s+{n}\b",                                 # import name from
                rf"\{{[^}}]*\b{n}\b[^}}]*\}}\s*=\s*require\(",           # const { name } = require(
                rf"\b(const|let|var)\s+{n}\s*=\s*require\("]
    elif family == "python":
        pats = [rf"^\s*from\s+[\w.]+\s+import\s+[^\n(]*\b{n}\b",
                rf"^\s*from\s+[\w.]+\s+import\s*\([^)]*\b{n}\b[^)]*\)",
                rf"^\s*import\s+[^\n]*\b{n}\b"]
    elif family == "java":
        pats = [rf"^\s*import\s+static\s+[\w.]+\.{n}\s*;"]
    elif family == "rust":
        pats = [rf"^\s*use\s+[^;]*\b{n}\b[^;]*;"]
    else:
        return False
    return any(re.search(p, text, re.M) for p in pats)


def may_be_inherited(removed: Def, idx: Index) -> str | None:
    """A base class from outside the repo that may have a method of this name: click's own TextWrapper extends the
    standard library's, so self._handle_long_word() goes on working once click drops its version."""
    if not removed.container:
        return None
    fam, own = removed.family, removed.container
    if fam == "python" and own in idx.bases.get((fam, own), ()) and \
            len({d.path for ds in idx.by_name.values() for d in ds if d.container == own and d.family == fam}) < 2:
        return own  # class TextWrapper(textwrap.TextWrapper)
    plain_bases = {"object", "ABC", "Generic", "Protocol", "Exception", "BaseModel", "Enum", "Object"}
    return next((b for b in sorted({*idx.bases.get((removed.family, removed.container), ()), *(
        b for c in idx.lineage(removed.family, removed.container) for b in idx.bases.get((removed.family, c), ()))})
        if (removed.family, b) not in idx.classes and (removed.family, b) not in idx.interfaces and b not in plain_bases), None) \
        if removed.family in ("python", "java", "csharp", "js") else None


def evidence_for_removed(caller: Def, call_hint: str | None, removed: Def, file_text: str) -> bool:
    if caller.path == removed.path:
        return True
    if removed.container and call_hint == removed.container:
        return True
    if removed.family == "go":
        same_pkg = posixpath.dirname(caller.path) == posixpath.dirname(removed.path)
        return same_pkg or call_hint == posixpath.basename(posixpath.dirname(removed.path))
    if call_hint and (call_hint == _stem(removed.path) or call_hint == posixpath.basename(posixpath.dirname(removed.path))):
        return True
    return imports_name(file_text, removed.name, removed.family)
