"""Turn a git range into the map model: touched methods, their callers, components, hints."""

from __future__ import annotations

import posixpath
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

from . import gitio
from .imports import EXTERNAL, Imported, RepoLayout, parse_imports
from .langs import (CONSTRUCTOR_NAMES, FAMILY, Call, Ctx, Def, Param, arg_compat, extract, extract_full, fit,
                    highlight, lang_for)
from .typetext import (FACTORY, LIBRARY, LIBRARY_CALLS, args_of, clean, delegate_params, delegate_return, element, mentions, split,
                       substitute, top_args, type_name, unify, unify_class)

SKIP_DIRS = {
    "node_modules", "vendor", "third_party", "third-party", "dist", "build", ".venv", "venv",
    "site-packages", "__pycache__", ".git", "target", "out", "coverage", ".next", ".nuxt",
    "bower_components", ".tox", ".mypy_cache", "generated", "__generated__",
}
MAX_FILE_BYTES = 400_000
MAX_DIFF_ROWS = 400
MAX_CONTEXT_BOXES = 300  # outside callers drawn in total; the rest are listed in the side panel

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
trim_end split_at starts_with ends_with parse unwrap_or unwrap_or_else ok_or map_err and_then poll ready
""".split())

TEST_DIR = re.compile(r"(^|/)(tests?|Tests?|__tests__|specs?|testing|e2e|[^/]+\.(Unit|Integration)?Tests?)(/|$)")
TEST_FILE = re.compile(
    r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go)|[^/]*\.(test|spec)\.[jt]sx?|[^/]*Tests?\.(java|cs)|conftest\.py)$"
)


def is_test_path(path: str) -> bool:
    return bool(TEST_DIR.search(path) or TEST_FILE.search(path))


def skip_path(path: str) -> bool:
    parts = path.split("/")
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return True
    name = parts[-1]
    return name.endswith((".min.js", ".bundle.js")) or name.endswith(".d.ts")


# ---------------------------------------------------------------- model pieces


@dataclass
class Box:
    id: str
    d: Def  # head def, or base def when removed
    status: str  # added | modified | deleted | context
    old: Def | None = None
    note: str = ""
    callers: dict[str, dict] = field(default_factory=dict)  # caller key -> info
    callees: dict[str, dict] = field(default_factory=dict)
    component: str = ""
    gained: set = field(default_factory=set)  # names this change starts calling
    lost: list = field(default_factory=list)  # names it no longer calls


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
    class_tparams: dict[tuple[str, str], list] = field(default_factory=dict)  # (family, class) -> [T, ...]
    globals: dict[tuple[str, str], tuple] = field(default_factory=dict)  # (file, name) -> (expression, module def)
    aliases: dict[tuple[str, str], tuple] = field(default_factory=dict)  # (family, name) -> (type params, text)
    interfaces: set = field(default_factory=set)  # (family, name) of interfaces and traits
    variance: dict = field(default_factory=dict)  # (family, class) -> "o", "in", ... per type parameter
    conv_into: dict = field(default_factory=dict)  # (family, class) -> types an implicit operator turns into it
    _anc: dict = field(default_factory=dict)
    _names: dict = field(default_factory=dict)
    _kids: dict = field(default_factory=dict)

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

    def lookup(self, files: list[str], symbol: str, depth: int = 3) -> list[Def]:
        """Defs named `symbol` in these files, following re-exports (index.ts, __init__.py)."""
        out = [d for f in files for d in self.by_file.get((f, symbol), []) if not d.container]
        if out or depth == 0:
            return out
        for f in files:
            imp = self.imports.get(f, {})
            i = imp.get(symbol)
            if i is not None and i.files:
                out += self.lookup(i.files, i.symbol or symbol, depth - 1)
            for k, star in imp.items():
                if k.startswith("*") and star.files:
                    out += self.lookup(star.files, symbol, depth - 1)
        return out

    def ctor_in(self, files: list[str], cls: str) -> list[Def]:
        return [d for f in files for d in self.by_file.get((f, cls), []) if d.kind == "constructor"] or \
               [d for f in files for (ff, _n), ds in self.by_file.items() if ff == f
                for d in ds if d.kind == "constructor" and d.container == cls]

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
    for d in defs:
        if d.kind in ("module", "test"):
            continue
        by_name[(d.family, d.name)].append(d)
        by_file[(d.path, d.name)].append(d)
        if d.container:
            classes.add((d.family, d.container))
        if d.kind == "constructor" and d.container:
            ctors[(d.family, d.container)].append(d)
    idx = Index(by_name, ctors, classes, by_file=dict(by_file), bases=bases)
    for path, ft in (types or {}).items():
        lang = lang_for(path)
        if lang is None:
            continue
        fam = FAMILY[lang]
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
        idx.interfaces |= {(fam, c) for c in ft.interfaces}
        for cls, v in ft.variance.items():
            if v:
                idx.variance.setdefault((fam, cls), v)
        for src, dst in ft.conversions:
            b = type_name(dst, None, lang)
            if b:
                idx.conv_into.setdefault((fam, b), set()).add(src)
    return idx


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
    """C#'s Pipe`1 (the generic Pipe<T>) as a reader writes it."""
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
        return (d.container,)
    if d.family == "go":
        return (posixpath.dirname(d.path), d.container)
    if d.family == "rust":
        return (idx.crate_of(d.path), d.container)
    return (d.path, d.container)


def _drop_receiver(call: Call, d: Def) -> bool:
    # Class.method(obj, x) in Python, Type::method(value, x) in Rust: the receiver is an argument.
    return (call.kind == "other" and bool(call.hint) and call.hint == d.container and not call.typed_receiver
            and call.receiver == call.hint and d.family in ("python", "rust"))


def _extensions(cands: list[Def], hint: str, fam: str, idx: Index) -> list[tuple[Def, str]]:
    """C# extension methods a value of type `hint` can call: `this IServiceProvider sp`, or
    `this TBuilder b` where TBuilder : ResiliencePipelineBuilderBase."""
    line = {hint} | idx.ancestors(fam, hint)
    out = []
    for d in cands:
        if not d.this_type:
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


def resolve(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """Best guess at which definitions a call refers to, then narrowed when there are several:
    a method of the caller's own type wins, then the ones the arguments fit; overloads that
    still tie are only 'likely'."""
    # f() or g(f) where f is a parameter or a local: that value is called or passed, not a def elsewhere.
    if (call.plain or (call.kind == "ref" and not call.hint)) and caller.kind != "module" and call.name in caller.locals:
        return []
    found = _resolve_raw(call, caller, idx)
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
    if len(found) < 2:
        return found
    if call.kind == "other" and caller.container and call.receiver and "." not in call.receiver:
        same = [x for x in found if x[0].container == caller.container]
        if same and len(same) < len(found):
            found = same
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
            slots = [p for p in (d.params or []) if p.kind in ("req", "opt")]
            infos = call.arg_info[1:] if _drop_receiver(call, d) else call.arg_info
            verdicts = [compat(i, p) for i, p in zip(infos, slots)]
            if False not in verdicts:
                scored.append((sum(1 for v in verdicts if v), d, conf))
        if scored:
            best = max(x[0] for x in scored)
            top = [x for x in scored if x[0] == best]
            if len(top) < len(found):
                found = [(d, c) for _, d, c in top]
                if overloads and len(found) == 1 and type_known:
                    found = [(found[0][0], "sure")]  # the argument types picked the one overload
    if len(found) > 1 and len({_overload_key(d) for d, _ in found}) == 1:
        found = [(d, "likely") for d, _ in found]  # overloads the arguments cannot tell apart
    return found[:3]


SINGLETONS = {"Empty", "None", "Default", "Instance", "Shared", "Zero", "One", "MaxValue", "MinValue", "Infinite",
              "EMPTY", "NONE", "DEFAULT", "INSTANCE", "ZERO", "ONE"}
# Library methods that hand back the value they were called on (or a view of the same collection),
# and ones that hand back one item of it. Only used when the method is not defined in the repo.
SAME_VALUE = {"unwrap", "expect", "clone", "to_owned", "as_ref", "as_mut", "borrow", "borrow_mut", "unwrap_or_default",
              "ConfigureAwait", "lock", "iter", "iter_mut", "into_iter", "ToList", "ToArray", "AsEnumerable",
              "Where", "OrderBy", "OrderByDescending", "ToImmutableArray", "ToImmutableList", "filter", "slice",
              "stream", "toList", "copy", "Distinct", "Skip", "Take"}
ONE_ITEM = {"First", "FirstOrDefault", "Single", "SingleOrDefault", "Last", "LastOrDefault", "ElementAt", "find",
            "pop", "first", "last", "get", "next", "peek", "popleft", "front", "back", "at"}
SAME_AS_ARG = {"list", "sorted", "tuple", "reversed", "iter", "set", "frozenset"}
# Library generics that hand back a value of their one type argument.
GIVES_TYPE_ARG = {"GetRequiredService", "GetService", "GetRequiredKeyedService", "GetKeyedService", "Resolve",
                  "CreateInstance", "Deserialize", "DeserializeObject", "GetBean", "getBean", "inject", "fromJson",
                  "readValue", "Get", "get"}
# Library methods whose first lambda gets one item of the collection: xs.map(x => …), repos.ForEach(r => …).
ITEM_CALLBACKS = {"map", "forEach", "filter", "find", "findIndex", "findLast", "some", "every", "flatMap", "Select",
                  "Where", "ForEach", "First", "FirstOrDefault", "Single", "SingleOrDefault", "Last", "LastOrDefault",
                  "Any", "All", "Count", "SelectMany", "OrderBy", "OrderByDescending", "ThenBy", "GroupBy", "Sum",
                  "Max", "Min", "TakeWhile", "SkipWhile", "for_each", "any", "all", "position", "filter_map",
                  "find_map", "inspect", "removeIf", "anyMatch", "allMatch", "noneMatch", "sort", "sortBy"}
TASKS = ("Task", "ValueTask", "Promise", "Awaitable", "Coroutine", "Future", "CompletableFuture", "PromiseLike")
MAX_IMPLEMENTATIONS = 8


class Typer:
    """Types what the code does not write down, from what it does: get_repo().save() is Repo.save once
    get_repo is known to return a Repo; so is repo.save() after `repo = get_repo()`, `for repo in
    self.repos`, `Pipe.Empty.Run()` once Empty is declared a Pipe, and `factory()` when factory is a
    Func<Repo>. A returned T is filled in from the call: Get<Repo>(), get(Repo.class), box.get() on a
    Box<Repo>, b.AddX() on an extension method `this TBuilder b`. A lambda's parameters take their
    types from the parameter it is passed to: ExecuteCore((context, state) => state(context), ctx, callback)."""

    def __init__(self, idx: Index):
        self.idx = idx
        self.memo: dict[int, list] = {}
        self.gmemo: dict[tuple, str | None] = {}
        self.rmemo: dict[int, str | None] = {}
        self.active: set[int] = set()  # calls being typed right now: `x = x.strip()` refers to itself

    def targets(self, call: Call, caller: Def) -> list[tuple[Def, str]]:
        key = id(call)
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = []  # a call chain that loops back resolves to nothing
        self._prepare(call, caller)
        if self._delegate_field(call, caller) is not None:
            return []  # state.callback(...): calling a function-typed field, not a method
        out = resolve(call, caller, self.idx)
        self.memo[key] = out
        # What each lambda argument returns can only be typed once its parameters are known, and
        # they come from the overloads just found. Then pick again with that.
        if self._type_lambdas(call, caller):
            out = resolve(call, caller, self.idx)
            self.memo[key] = out
        return out

    # ---- what an expression is
    def type_of(self, e, caller: Def, depth: int = 0) -> str | None:
        if e is None or depth > 10:
            return None
        k = e[0]
        if k == "type":
            return e[1]
        if k == "call":
            return self.returns(e[1], caller)
        if k == "name":
            g = self.global_type(e[1], caller)
            if g is None and caller.container and caller.lang in ("csharp", "java"):
                g = self.member_of(caller.container, e[1], caller)  # a bare name is the class's own member there
            return g
        if k == "lparam":
            return self.lambda_param(e[1], e[2], e[3], caller)
        if k == "await":
            t = self.type_of(e[1], caller, depth + 1)
            s = split(t) if t else None
            if s and s[0] in TASKS:
                return s[1][-1] if s[1] else "void"  # await Task<Repo> -> Repo; await Task -> nothing
            return t
        if k == "tuple":
            parts = [f"{(self.type_of(x, caller, depth + 1) if x else None) or 'object'} {n}" for n, x in e[1]]
            return "(" + ", ".join(parts) + ")"
        if k in ("iter", "index"):
            bt = self.type_of(e[1], caller, depth + 1)
            return element(bt, k, caller.lang) if bt else None
        if k == "member":
            base, name = e[1], e[2]
            if base[0] == "name":
                x = base[1]
                g = self.global_type(x, caller)
                if g:
                    return self.member_of(g, name, caller)
                files = self.module_files(x, caller)
                if files:
                    return self.global_in(files, name)
                if (caller.family, x) in self.idx.classes:  # a static member: Pipe.Empty, as the class declares it
                    return self.member_of(x, name, caller)
                lib = LIBRARY.get(caller.family, {}).get((x, name))
                if lib:
                    return lib  # Task.CompletedTask
                if x[:1].isupper() and name in SINGLETONS and caller.lang in ("csharp", "java", "rust"):
                    return x  # CancellationToken.None, TimeSpan.Zero, BigDecimal.ZERO
                own = self.type_of(base, caller, depth + 1)  # Component.Options: a member of this class's member
                return self.member_of(own, name, caller) if own else None
            bt = self.type_of(base, caller, depth + 1)
            return self.member_of(bt, name, caller) if bt else None
        return None

    def member_of(self, owner: str, name: str, caller: Def) -> str | None:
        """The type of `name` on a value of type `owner`, looking through its bases; for a library class,
        the few members prmap knows (CancellationTokenSource.Token)."""
        o = clean(owner) or ""
        if o.startswith("(") and o.endswith(")"):  # a C# tuple: (Func<…> callback, TState state)
            for el in top_args(o[1:-1]):
                ty, _, nm = el.rpartition(" ")
                if nm == name and ty and ty != "object":
                    return ty
            return None
        cls = type_name(owner, caller.container, caller.lang)
        if not cls:
            return None
        fam = caller.family
        lib = LIBRARY.get(fam, {})
        for c in self.idx.lineage(fam, cls):
            t = self.idx.members.get((fam, c), {}).get(name)
            if t:
                tps = self.idx.class_tparams.get((fam, c))
                if tps and c == cls:
                    args = args_of(owner, caller.lang)
                    if len(args) == len(tps):
                        t = substitute(t, dict(zip(tps, args)))
                return re.sub(r"\bSelf\b", c, t)
            if (c.split("`")[0], name) in lib:
                return lib[(c.split("`")[0], name)]
        return None

    def lambda_param(self, call: Call, i: int, j: int, caller: Def) -> str | None:
        """The type of parameter j of the lambda passed as argument i: read off the parameter that argument
        goes into (Func<ResilienceContext, TState, …> with TState filled in from the other arguments), or,
        for a library collection method like map or ForEach, one item of the collection."""
        found = self.targets(call, caller)
        outs = set()
        for d, _ in found:
            slots = [p for p in d.params or [] if p.kind in ("req", "opt")]
            k = i - (1 if _drop_receiver(call, d) else 0)
            if not (0 <= k < len(slots)) or not slots[k].type_text:
                continue
            pt = substitute(slots[k].type_text, self.bindings(d, call))
            pt = self.idx.alias_text(d.family, pt) or pt
            ps = delegate_params(pt)
            if ps is not None and j < len(ps) and ps[j] not in ("any", "object", "_"):
                outs.add(ps[j])
        if len(outs) == 1:
            return outs.pop()
        if not found and call.kind == "other" and i == 0 and j == 0 and call.name in ITEM_CALLBACKS:
            recv = call.recv_type or (self.type_of(call.recv_expr, caller) if call.recv_expr is not None else None)
            return element(recv, "iter", caller.lang) if recv else None
        return None

    def global_type(self, name: str, caller: Def) -> str | None:
        """A module-level variable seen from the caller: its own file's, its Go package's, or imported."""
        hits = []
        if (caller.path, name) in self.idx.globals:
            hits.append((caller.path, name))
        elif caller.family == "go":
            here = posixpath.dirname(caller.path)
            hits += [k for k in self.idx.globals if k[1] == name and posixpath.dirname(k[0]) == here]
        else:
            imp = self.idx.imports.get(caller.path, {}).get(name)
            if imp is not None and imp.files and imp.symbol and imp.symbol not in ("default", "*"):
                hits += [(f, imp.symbol) for f in imp.files if (f, imp.symbol) in self.idx.globals]
        if len(hits) != 1:
            return None
        key = hits[0]
        if key not in self.gmemo:
            self.gmemo[key] = None  # guards a = b; b = a
            expr, owner = self.idx.globals[key]
            self.gmemo[key] = self.type_of(expr, owner)
        return self.gmemo[key]

    def module_files(self, name: str, caller: Def) -> list[str] | None:
        imp = self.idx.imports.get(caller.path, {}).get(name)
        return imp.files if imp is not None and imp.files and imp.symbol is None else None

    def global_in(self, files: list[str], name: str) -> str | None:
        found = {t for f in files if (f, name) in self.idx.globals
                 for t in [self.global_type(name, self.idx.globals[(f, name)][1])] if t}
        return found.pop() if len(found) == 1 else None

    # ---- what a call gives back
    def returns(self, call: Call, caller: Def) -> str | None:
        key = id(call)
        if key in self.rmemo:
            return self.rmemo[key]
        if key in self.active:
            return None
        self.active.add(key)
        try:
            out = self._returns(call, caller)
        finally:
            self.active.discard(key)
        self.rmemo[key] = out
        return out

    def _delegate_text(self, t: str | None, fam: str) -> str | None:
        """What calling a value of type t gives back, if t is a function type: None when it is not one."""
        if not t:
            return None
        r = delegate_return(self.idx.alias_text(fam, t) or t)
        return None if r is None else ("" if r in ("void", "()", "None") else r)

    def _delegate_field(self, call: Call, caller: Def) -> str | None:
        if call.kind != "other" or not call.recv_type:
            return None
        return self._delegate_text(self.member_of(call.recv_type, call.name, caller), caller.family)

    def _returns(self, call: Call, caller: Def) -> str | None:
        fam = caller.family
        if call.plain and caller.kind != "module" and call.name in caller.locals:
            # factory() or state(context) where the name is a parameter, a local or a lambda's parameter
            r = self._delegate_text(self.type_of(call.callee, caller) if call.callee is not None else None, fam)
            return r or None
        found = self.targets(call, caller)
        field = self._delegate_field(call, caller)
        if field is not None:
            return field or None  # state.callback(...) on a (Func<…> callback, TState state) tuple
        types = set()
        for d, _ in found:
            if d.returns:
                t = self.instantiate(d, call)
                if t:
                    types.add(t)
        if len(types) == 1:
            return types.pop()
        if found:
            return None
        if (fam, call.name) in self.idx.classes and (call.kind in ("bare", "ctor")
                                                     or (fam == "python" and call.name[:1].isupper())):
            return call.name  # Repo() for a class with no constructor of its own; httpx.Client()
        if call.kind == "other" and (call.recv_type or call.recv_expr is not None):
            recv = call.recv_type or self.type_of(call.recv_expr, caller)
            if recv and call.name in SAME_VALUE:
                return recv
            if recv and call.name in ONE_ITEM:
                return element(recv, "index", caller.lang)
        if (call.kind == "other" and not call.typed_receiver and call.hint and call.hint[:1].isupper()
                and caller.lang in ("csharp", "java", "rust") and (fam, call.hint) not in self.idx.classes
                and call.recv_expr in (None, ("name", call.hint)) and FACTORY.match(call.name)
                and not self.global_type(call.hint, caller)):
            return call.hint  # TimeSpan.FromSeconds(1), Duration.ofSeconds(5), Duration::from_secs(1)
        owner = type_name(call.recv_type, None, caller.lang) if call.recv_type else (call.hint if not call.typed_receiver else None)
        lib = LIBRARY_CALLS.get(fam, {}).get((owner, call.name)) if owner and (fam, owner) not in self.idx.classes else None
        if lib:
            return lib  # Task.Delay(…), client.GetAsync(…)
        if call.type_args and len(call.type_args) == 1 and call.name in GIVES_TYPE_ARG:
            return call.type_args[0]  # sp.GetRequiredService<IRepo>(), JsonSerializer.Deserialize<Order>(json)
        if call.plain and call.name in SAME_AS_ARG and call.arg_info and call.arg_info[0] is not None \
                and call.arg_info[0][0] == "type":
            return call.arg_info[0][1]
        return None

    def bindings(self, d: Def, call: Call) -> dict[str, str]:
        """d's type parameters as this call fills them in: from the receiver's type arguments, explicit
        type arguments, an extension method's `this`, and the argument types."""
        names = set(d.tparams) | set(d.ctparams)
        m: dict[str, str] = {}
        if not names:
            return m
        if d.ctparams and call.recv_type:
            args = args_of(call.recv_type, d.lang)
            if len(args) == len(d.ctparams):
                m.update(zip(d.ctparams, args))
        own = [n for n in d.tparams if n not in d.ctparams]
        if own and call.type_args and len(call.type_args) == len(own):
            m.update(zip(own, call.type_args))
        if d.this_type and call.recv_type:
            unify(d.this_type, call.recv_type, names, m)
        slots = [p for p in d.params or [] if p.kind in ("req", "opt")]
        infos = call.arg_info[1:] if _drop_receiver(call, d) else call.arg_info
        for p, info in zip(slots, infos):
            if info is None or not p.type_text:
                continue
            if info[0] == "type":
                unify(p.type_text, info[1], names, m)
            elif info[0] == "classref":
                unify_class(p.type_text, info[1], names, m)
        return {k: v for k, v in m.items() if v not in names}

    def instantiate(self, d: Def, call: Call) -> str | None:
        """d's return type with its type parameters filled in from this call, or None if some stay open."""
        rt = d.returns
        names = set(d.tparams) | set(d.ctparams)
        if not names or not mentions(rt, names):
            return rt
        out = substitute(rt, self.bindings(d, call))
        if not mentions(out, names):
            return out
        # Hono<E, S, MergePath<BasePath, SubPath>>: the arguments stay open, but the class is known.
        outer = type_name(out, d.container, d.lang)
        return out if outer and outer not in names else None

    def _method_group(self, name: str, caller: Def) -> str | None:
        """ExecuteAsync(DoSomething): a C# method passed by name, as the delegate type it converts to."""
        if caller.lang != "csharp":
            return None
        defs = [d for d in self.idx.by_name.get((caller.family, name), [])
                if d.kind == "method" and (d.container == caller.container or d.path == caller.path)]
        texts = set()
        for d in defs:
            if not d.ret_text or d.params is None:
                return None
            ps = [p.type_text or "object" for p in d.params if p.kind in ("req", "opt")]
            texts.add((f"Action<{', '.join(ps)}>" if ps else "Action") if d.ret_text == "void"
                      else f"Func<{', '.join(ps + [d.ret_text])}>")
        return texts.pop() if len(texts) == 1 else None

    def _type_lambdas(self, call: Call, caller: Def) -> bool:
        """Type what each lambda argument returns (now that its parameters can be typed): `ct => Run(ct)`
        where Run gives a ValueTask is a bare-Task lambda, `ct => GetAsync(ct)` a value-giving one."""
        changed = False
        for i, a in enumerate(call.arg_info):
            if a is None or a[0] != "lambda" or len(a) < 4 or not a[3].get("rets") or "ret" in a[3]:
                continue
            extra = a[3]
            types = [self.type_of(r, caller) if r is not None else None for r in extra["rets"]]
            if not types or None in types or len(set(types)) != 1:
                continue
            t, is_async, gives = types[0], extra.get("async", False), a[2]
            if t == "void":  # it awaits a bare Task
                gives, t = (False if is_async else "void"), None
            elif is_async:
                gives = True
            else:
                s = split(t)
                gives = False if s and s[0] in ("Task", "ValueTask") and not s[1] else True
            call.arg_info[i] = ("lambda", a[1], gives, dict(extra, ret=t))
            changed = True
        return changed

    def _prepare(self, call: Call, caller: Def):
        if call.kind == "other" and not call.typed_receiver and call.recv_expr is not None:
            t = self.type_of(call.recv_expr, caller)
            tn = type_name(t, caller.container, caller.lang) if t else None
            if t:
                call.recv_type = t
            if tn:
                call.hint, call.typed_receiver = tn, True
        for i, a in enumerate(call.arg_info):
            if a is not None and a[0] == "expr":
                e = a[1]
                if e[0] == "name" and (caller.family, e[1]) in self.idx.classes and not self.global_type(e[1], caller):
                    call.arg_info[i] = ("classref", e[1])  # get(Repo) in Python passes the class itself
                    continue
                t = self.type_of(e, caller)
                if t is None and e[0] == "name":
                    t = self._method_group(e[1], caller)
                call.arg_info[i] = ("type", t) if t else None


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
    return sorted(_nearest_twins(out, target), key=lambda d: (d.path, d.start))[:MAX_IMPLEMENTATIONS]


def _nearest_twins(defs: list[Def], near: Def) -> list[Def]:
    """Classes are matched by name, so httpx's sync and async packages each have a Connection extending
    their own Transport. Of same-named classes, keep the ones nearest `near`."""
    groups: dict[str, list[Def]] = defaultdict(list)
    for d in defs:
        groups[d.container].append(d)
    return [d for g in groups.values() for d in (_nearest(g, near) if len({x.path for x in g}) > 1 else g)]


def _via_imports(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]] | None:
    """What the caller's own imports say. None when they say nothing about this call;
    [] when the name comes from outside the repo."""
    imp = idx.imports.get(caller.path)
    if not imp:
        return None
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


def _resolve_raw(call: Call, caller: Def, idx: Index) -> list[tuple[Def, str]]:
    """Best guess at which definitions a call refers to. 'sure' or 'likely'."""
    fam = caller.family
    by_import = _via_imports(call, caller, idx)
    if by_import is not None:
        return by_import
    cands = idx.by_name.get((fam, call.name), [])

    if call.kind == "ctor" or (call.kind == "bare" and fam == "python" and (fam, call.name) in idx.classes):
        c = _nearest(idx.ctors.get((fam, call.name), []), caller)
        return [(d, "sure" if len(c) == 1 else "likely") for d in c]
    if not cands:
        return []

    if call.kind == "self":
        same = [d for d in cands if d.container and d.container == caller.container]
        if same:
            local = [d for d in same if d.path == caller.path] or same
            return [(d, "sure") for d in local]
        # Inherited from a base the repo defines: sure. Otherwise (Java's static imports) a guess.
        if caller.container:
            for base in idx.lineage(fam, caller.container)[1:]:
                inherited = _nearest([d for d in cands if d.container == base], caller)
                if inherited:
                    return [(d, "sure" if len({_class_identity(x, idx) for x in inherited}) == 1 else "likely")
                            for d in inherited]
        meths = [d for d in cands if d.container]
        return [(d, "likely") for d in meths] if 0 < len(meths) <= 2 else []

    if call.hint:
        hinted = _nearest([d for d in cands if d.container == call.hint], caller)
        if not hinted and call.typed_receiver:
            for base in idx.lineage(fam, call.hint)[1:]:  # inherited, or a Go embedded struct's
                hinted = _nearest([d for d in cands if d.container == base], caller)
                if hinted:
                    break
            if not hinted and fam == "csharp":
                ext = _extensions(cands, call.hint, fam, idx)
                if ext:
                    return ext
            if not hinted and getattr(call, "_super", False):
                return []  # super.read() in a class extending a library class: the library's method
            if not hinted:
                # An interface or trait that declares the method without a body (TypeScript, Rust, Go
                # embedding aside): any class implementing it may be the one called.
                kids = idx.descendants(fam, call.hint)
                impls = sorted(_nearest_twins([d for d in cands if d.container in kids], caller),
                               key=lambda d: (d.path, d.start))
                if impls:
                    return [(d, "likely") for d in impls[:MAX_IMPLEMENTATIONS]]
        if hinted:
            # Two classes of that name in different places (httpx's sync and async twins): not sure which.
            one = len({_class_identity(d, idx) for d in hinted}) == 1
            return [(d, "sure" if one else "likely") for d in hinted]
        # module.function() / pkg.Func()
        by_module = [d for d in cands if not d.container and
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
            if same_pkg:
                return [(same_pkg[0], "sure")]
        funcs = _nearest(funcs, caller)
        if len(funcs) == 1:
            return [(funcs[0], "sure")]
        if len(funcs) == 2:
            return [(d, "likely") for d in funcs]
        return []

    # kind == "other": receiver type unknown.
    if call.name in COMMON or call.name.startswith("__"):
        return []
    if fam in ("rust", "java", "csharp"):
        cands = [d for d in cands if d.container]  # x.f() can only reach a method in these languages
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


# ---------------------------------------------------------------- diffs


def diff_rows(old: Def | None, new: Def | None, hl_old: dict | None = None,
              hl_new: dict | None = None) -> tuple[list, int, int]:
    a = old.text.split("\n") if old else []
    b = new.text.split("\n") if new else []
    a0 = old.start if old else 0
    b0 = new.start if new else 0
    rows: list = []
    plus = minus = 0
    sm = SequenceMatcher(None, a, b, autojunk=False)
    groups = list(sm.get_grouped_opcodes(3)) if (a and b) else [sm.get_opcodes()]
    for gi, group in enumerate(groups):
        if gi > 0:
            rows.append(["h", None, None, "…"])
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for k in range(i2 - i1):
                    rows.append(["c", a0 + i1 + k, b0 + j1 + k, a[i1 + k]])
            if tag in ("replace", "delete"):
                for k in range(i1, i2):
                    rows.append(["d", a0 + k, None, a[k]])
                    minus += 1
            if tag in ("replace", "insert"):
                for k in range(j1, j2):
                    rows.append(["a", None, b0 + k, b[k]])
                    plus += 1
    if len(rows) > MAX_DIFF_ROWS:
        extra = len(rows) - MAX_DIFF_ROWS
        rows = rows[:MAX_DIFF_ROWS] + [["h", None, None, f"… {extra} more lines"]]
    if hl_old is not None or hl_new is not None:
        for r in rows:
            kind, o, n = r[0], r[1], r[2]
            spans = (hl_new or {}).get(n) if kind in ("a", "c") else (hl_old or {}).get(o) if kind == "d" else None
            r.append(spans or [])
    return rows, plus, minus


def _body_without_name(d: Def) -> str:
    return d.text.replace(d.name, "\0", 1)


def pair_moves(added: list[Def], deleted: list[Def]) -> list[tuple[Def, Def]]:
    """Match removed and added defs whose bodies are near-identical: moves and renames."""
    if not added or not deleted:
        return []
    cross_file = len(added) * len(deleted) <= 6000
    scored = []
    for n in added:
        nb = _body_without_name(n)
        for o in deleted:
            if o.family != n.family or (not cross_file and o.path != n.path):
                continue
            if abs(len(o.text) - len(n.text)) > 0.3 * max(len(o.text), len(n.text), 1):
                continue
            sm = SequenceMatcher(None, _body_without_name(o), nb, autojunk=False)
            if sm.real_quick_ratio() < 0.8 or sm.quick_ratio() < 0.8:
                continue
            r = sm.ratio()
            if r >= 0.8:
                scored.append((r, n, o))
    scored.sort(key=lambda t: -t[0])
    used_n, used_o, pairs = set(), set(), []
    for _r, n, o in scored:
        if id(n) in used_n or id(o) in used_o:
            continue
        used_n.add(id(n))
        used_o.add(id(o))
        pairs.append((n, o))
    return pairs


def _params(d: Def) -> str:
    s = d.signature
    return s[len(d.name):] if s.startswith(d.name) else s


# ---------------------------------------------------------------- components


def _auto_depth(dirs: list[list[str]], limit: int) -> int:
    """Skip a prefix every path shares (src/, packages/app/src/, ...), then take the deepest
    grouping that still gives at most `limit` components."""
    common = 0
    while dirs and all(len(d) > common for d in dirs) and len({d[common] for d in dirs}) == 1:
        common += 1
    best = 1
    for dd in range(1, 5):
        if len({"/".join(d[: common + dd]) for d in dirs}) <= limit:
            best = dd
    return max(1, common + best)


MAX_COMPONENT_BOXES = 40


def assign_components(touched: dict[str, int], others: list[str], depth: int | None) -> dict[str, str]:
    """Map each file to a component (a folder). `touched` maps the files the PR changed to how
    many boxes each holds; `others` are files of outside callers."""

    def parts(p: str) -> list[str]:
        return p.split("/")[:-1]

    def key(p: str, k: int) -> str:
        return "/".join(parts(p)[:k]) or "(root)"

    auto = depth is None
    if auto:
        depth = _auto_depth([parts(p) for p in touched] or [parts(p) for p in others], 8)
    level = {p: depth for p in touched}
    # A crowded component splits into its subfolders (hono v5 put 855 boxes in `src`).
    for _ in range(8 if auto else 0):
        sizes: dict[str, int] = defaultdict(int)
        for p, n in touched.items():
            sizes[key(p, level[p])] += n
        deeper = [p for p in touched if sizes[key(p, level[p])] > MAX_COMPONENT_BOXES and len(parts(p)) > level[p]]
        if not deeper:
            break
        for p in deeper:
            level[p] += 1
    out = {p: key(p, level[p]) for p in touched}

    homes = sorted({c for c in out.values() if c != "(root)"}, key=len, reverse=True)

    def home(p: str) -> str | None:
        d = "/".join(parts(p))
        if not d:
            return "(root)" if "(root)" in out.values() else None
        return next((h for h in homes if d == h or d.startswith(h + "/")), None)

    rest = [p for p in others if p not in out]
    # Outside callers join the touched component they live in; the rest are grouped coarser
    # and coarser until they fit in a handful of extra components.
    for k in range(depth, 0, -1):
        strays = {key(p, k) for p in rest if home(p) is None}
        if len(strays) <= 4 or k == 1:
            for p in rest:
                out[p] = home(p) or key(p, k)
            break
    return out


def rank_components(comps: list[str], edges: set[tuple[str, str]]) -> dict[str, int]:
    """Columns, left to right, so most calls point rightwards: callers left of callees."""
    out = defaultdict(set)
    for a, b in edges:
        if a != b:
            out[a].add(b)
    # Break cycles with a DFS; drop back edges.
    state: dict[str, int] = {}
    keep: dict[str, set] = defaultdict(set)

    def dfs(u: str):
        state[u] = 1
        for v in sorted(out[u]):
            if state.get(v) == 1:
                continue  # back edge
            keep[u].add(v)
            if v not in state:
                dfs(v)
        state[u] = 2

    sys.setrecursionlimit(max(1000, len(comps) * 4))
    for c in sorted(comps, key=lambda c: -len(out[c])):
        if c not in state:
            dfs(c)
    rank = {c: 0 for c in comps}
    changed = True
    guard = 0
    while changed and guard < len(comps) + 2:
        changed = False
        guard += 1
        for u in comps:
            for v in keep[u]:
                if rank[v] < rank[u] + 1:
                    rank[v] = rank[u] + 1
                    changed = True
    # Components with no calls at all go to the emptiest column.
    linked = {a for a, b in edges if a != b} | {b for a, b in edges if a != b}
    loners = [c for c in comps if c not in linked]
    for c in loners:
        rank.pop(c)
    ncols = max(rank.values(), default=-1) + 1
    for c in loners:
        counts = [sum(1 for v in rank.values() if v == k) for k in range(max(ncols, 1))]
        k = counts.index(min(counts)) if counts else 0
        rank[c] = k
    return rank


# ---------------------------------------------------------------- main entry


def log(msg: str):
    print(f"  {msg}", file=sys.stderr)


def analyze(repo: Path, base: str, head: str, meta: dict, depth: int | None = None,
            max_callers: int = 12, time_limit: float = 600) -> dict:
    t0 = time.time()
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 8000))  # long call chains are typed link by link
    base_sha = gitio.rev_parse(repo, base)
    head_sha = gitio.rev_parse(repo, head)
    mb = gitio.git(repo, "merge-base", "--end-of-options", base_sha, head_sha).strip() or base_sha
    changes = gitio.changed_files(repo, mb, head_sha)
    log(f"{len(changes)} files changed between {mb[:8]} and {head_sha[:8]}")

    tree_paths = gitio.list_tree(repo, head_sha)
    head_paths = [p for p in tree_paths if lang_for(p) and not skip_path(p)]
    layout = RepoLayout(set(tree_paths),
                        crate_roots=sorted({posixpath.dirname(p) for p in tree_paths if p.endswith("Cargo.toml")},
                                           key=len, reverse=True))
    imports_by_path: dict[str, dict[str, Imported]] = {}
    head_defs: dict[str, list[Def]] = {}
    file_types: dict = {}
    old_defs: dict[str, list[Def]] = {}
    partly_read: list[str] = []  # files where some code could not be parsed, so methods may be missing
    unread: dict[str, str] = {}  # files not read at all, and why
    hl_head: dict[str, dict] = {}
    hl_base: dict[str, dict] = {}
    changed_new = {c.new_path for c in changes if c.new_path}
    with gitio.BlobReader(repo) as blobs:
        gomod = blobs.read(head_sha, "go.mod") if "go.mod" in layout.paths else None
        if gomod:
            m = re.search(r"^module\s+(\S+)", gomod.decode("utf-8", "replace"), re.M)
            layout.go_module = m.group(1) if m else None
        # Packages that live in this repo: imports of them are not "outside the repo".
        for manifest in [p for p in layout.paths if posixpath.basename(p) in ("package.json", "Cargo.toml", "go.mod",
                                                                                "pyproject.toml", "setup.cfg")]:
            if skip_path(manifest):
                continue
            raw = blobs.read(head_sha, manifest)
            text = raw.decode("utf-8", "replace") if raw else ""
            if manifest.endswith("package.json"):
                m = re.search(r'"name"\s*:\s*"([^"]+)"', text)
            elif manifest.endswith("go.mod"):
                m = re.search(r"^module\s+(\S+)", text, re.M)
            else:
                m = re.search(r'^name\s*=\s*["\']([^"\']+)["\']', text, re.M)
            if m:
                layout.local_packages.add(m.group(1).replace("-", "_") if not manifest.endswith(("package.json", "go.mod")) else m.group(1))
        for p in head_paths:
            if time.time() - t0 > time_limit:
                unread.setdefault(p, "not read: prmap ran out of time")
                continue
            src = blobs.read(head_sha, p)
            if src is None:
                continue
            if len(src) > MAX_FILE_BYTES:
                unread[p] = f"too large to read (over {MAX_FILE_BYTES // 1000} KB), so its methods are not on the map"
                continue
            if p in changed_new:
                try:
                    hl_head[p] = highlight(p, src)
                except Exception as e:  # colouring is a nicety; the map does without it
                    log(f"could not colour {p}: {e}")
            try:
                imports_by_path[p] = parse_imports(p, src.decode("utf-8", "replace"), FAMILY[lang_for(p)], layout)
            except Exception as e:  # a strange import line costs that file its imports, nothing more
                log(f"could not read imports of {p}: {e}")
            try:
                head_defs[p], health, file_types[p] = extract_full(p, src)
                if health == "partial":
                    partly_read.append(p)
            except Exception as e:  # a grammar hiccup should not sink the whole map
                log(f"skipped {p}: {e}")
                partly_read.append(p)
        for c in changes:
            if c.old_path and lang_for(c.old_path) and not skip_path(c.old_path):
                src = blobs.read(mb, c.old_path)
                if src is not None and len(src) > MAX_FILE_BYTES:
                    unread.setdefault(c.path, f"too large to read (over {MAX_FILE_BYTES // 1000} KB), so its methods are not on the map")
                elif src is not None:
                    try:
                        old_defs[c.old_path] = extract(c.old_path, src)
                        hl_base[c.old_path] = highlight(c.old_path, src)
                    except Exception as e:
                        log(f"skipped the old {c.old_path}: {e}")
                        partly_read.append(c.path)
    log(f"parsed {len(head_defs)} source files in {time.time() - t0:.1f}s"
        + (f"; {len(partly_read)} only partly (methods there may be missing)" if partly_read else ""))

    # ---- what the PR touched
    added: list[Def] = []
    deleted: list[Def] = []
    modified: list[tuple[Def, Def]] = []
    off_map = []
    for c in changes:
        lang_ok = lang_for(c.path) is not None and not skip_path(c.path)
        if gitio.unusual(c.path) or c.path in unread or (c.old_path and c.old_path in unread):
            # Not read, so its changes are unknown: say so rather than "changes outside any method".
            why = unread.get(c.path) or unread.get(c.old_path or "") or "file name with control characters or bytes that are not UTF-8; not read"
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted, "reason": why})
            if lang_ok:
                partly_read.append(c.path)
            continue
        if c.binary or not lang_ok:
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted,
                            "reason": "binary file" if c.binary else "not a supported source file"})
            continue
        old = {d.qual: d for d in old_defs.get(c.old_path or "", []) if d.kind != "module"}
        new = {d.qual: d for d in head_defs.get(c.new_path or "", []) if d.kind != "module"}
        touched_here = 0
        for q, d in new.items():
            # An alias is only worth a box when a real function became one.
            if d.kind == "alias" and (q not in old or old[q].kind == "alias"):
                continue
            if q not in old:
                added.append(d)
                touched_here += 1
            elif old[q].text != d.text:
                modified.append((old[q], d))
                touched_here += 1
        for q, d in old.items():
            if q not in new and d.kind != "alias":
                deleted.append(d)
                touched_here += 1
        if touched_here == 0:
            off_map.append({"path": c.path, "added": c.added, "deleted": c.deleted,
                            "reason": "changes outside any method"})

    moves = pair_moves(added, deleted)
    moved_new = {id(n) for n, _ in moves}
    moved_old = {id(o) for _, o in moves}
    added = [d for d in added if id(d) not in moved_new]
    deleted = [d for d in deleted if id(d) not in moved_old]

    boxes: dict[str, Box] = {}

    def add_box(d: Def, status: str, old: Def | None = None, note: str = "") -> Box:
        bid = f"b{len(boxes)}"
        b = Box(bid, d, status, old, note)
        boxes[bid] = b
        return b

    for o, n in modified:
        add_box(n, "modified", o)
    for n, o in moves:
        if o.path != n.path and o.name == n.name:
            note = f"Moved from {o.path}"
        elif o.path != n.path:
            note = f"Moved from {o.path} and renamed from {o.qual}"
        elif o.qual != n.qual and o.container != n.container:
            note = f"Moved from {o.qual}"
        else:
            note = f"Renamed from {o.qual}"
        add_box(n, "modified", o, note)
    for d in added:
        add_box(d, "added")
    for d in deleted:
        add_box(d, "deleted", d)

    touched_by_key: dict[str, Box] = {}
    for b in boxes.values():
        touched_by_key[("old:" if b.status == "deleted" else "") + b.d.key] = b

    # ---- call graph (only edges that start or end at a touched method)
    all_head = [d for ds in head_defs.values() for d in ds]
    idx = build_index(all_head, deleted, file_types)
    idx.crate_roots = layout.crate_roots
    idx.imports = imports_by_path
    head_box = {b.d.key: b for b in boxes.values() if b.status != "deleted"}
    del_box = {id(b.d): b for b in boxes.values() if b.status == "deleted"}

    def box_for(d: Def) -> Box | None:
        if id(d) in del_box:
            return del_box[id(d)]
        b = head_box.get(d.key)
        return b if b is not None and b.d is d else None

    callers_of: dict[str, dict[str, dict]] = defaultdict(dict)  # target box id -> caller key -> info
    caller_defs: dict[str, Def] = {}
    typer = Typer(idx)
    out_of_time = False
    for d in all_head:
        src_box = box_for(d)
        if time.time() - t0 > time_limit:
            log(f"stopped linking calls after {time_limit:.0f}s; some callers may be missing")
            out_of_time = True
            break
        for call in d.calls:
            try:
                found = typer.targets(call, d)
            except RecursionError:  # a crafted chain thousands of calls long: leave that call unlinked
                found = []
            links = [(t, c, None) for t, c in found]
            direct = {id(t) for t, _ in found}
            # A call to an interface or base method may land in any override: link those too, dashed,
            # so a changed implementation does not look as if nothing calls it.
            for t, _ in found if not getattr(call, "_super", False) else []:  # super.f() never dispatches
                for impl in implementations(t, call, idx):
                    if id(impl) not in direct:
                        direct.add(id(impl))
                        links.append((impl, "likely", pretty(t.qual)))
            if call.typed_receiver and call.hint:  # through an interface the repo has no body for (TS, Rust traits)
                links = [(t, c, v or (pretty(call.hint) if t.container != call.hint
                                       and t.container in idx.descendants(t.family, call.hint) else None))
                         for t, c, v in links]
            for target, conf, via in links:
                if target is d:
                    continue
                tbox = box_for(target)
                if tbox is None and src_box is None:
                    continue
                if src_box is not None:
                    e = src_box.callees.setdefault(target.key if tbox is None or tbox.status != "deleted" else "old:" + target.key, {
                        "def": target, "box": tbox, "confidence": conf, "line": call.line, "kind": call.kind})
                    if conf == "sure" and e["confidence"] != "sure":
                        e.update(confidence="sure", line=call.line, kind=call.kind)
                if tbox is not None:
                    info = callers_of[tbox.id].setdefault(d.key, {
                        "def": d, "box": src_box, "confidence": conf, "line": call.line, "kind": call.kind,
                        "hint": call.hint, "call": call, "via": via})
                    if conf == "sure" and info["confidence"] != "sure":
                        # Show the call that earned "sure", not the first one that was only a guess.
                        info.update(confidence="sure", line=call.line, kind=call.kind, hint=call.hint, call=call,
                                    via=None)
                    elif via is None and info.get("via"):
                        info.update(confidence=conf, line=call.line, kind=call.kind, hint=call.hint, call=call,
                                    via=None)  # a direct call beats one through an interface
                    caller_defs[d.key] = d

    # A call only reaches a removed definition with evidence (same file, an import, a qualifier):
    # otherwise "removed but still called" fires on every local that happens to share the name.
    removed_ids = {b.id: b for b in boxes.values() if b.status == "deleted"}
    need = {c["def"].path for tid in removed_ids for c in callers_of.get(tid, {}).values()}
    texts: dict[str, str] = {}
    if need:
        with gitio.BlobReader(repo) as blobs:
            for path in need:
                raw = blobs.read(head_sha, path)
                texts[path] = raw.decode("utf-8", "replace") if raw else ""
    for tid, rb in removed_ids.items():
        callers = callers_of.get(tid, {})
        for key in [k for k, c in callers.items()
                    if not evidence_for_removed(c["def"], c.get("hint"), rb.d, texts.get(c["def"].path, ""))]:
            dropped = callers.pop(key)
            src = dropped["box"]
            if src is not None:
                src.callees.pop("old:" + rb.d.key, None)

    # A link found only by name, whose call fits neither the method's old signature nor its new
    # one, is not a call to that method (Python's ContextVar.reset(token) is not HTTPParser.reset()).
    for tid, callers in callers_of.items():
        tb = boxes[tid]
        if tb.status == "deleted" or tb.d.params is None:
            continue
        for key in [k for k, c in callers.items() if c["confidence"] == "likely" and c["kind"] != "ref"]:
            c = callers[key]
            now_ok = fit(tb.d.params, c["call"], _drop_receiver(c["call"], tb.d), idx.compat(tb.d, c["call"]))[0]
            if now_ok is not False:
                continue
            old_ok = (fit(tb.old.params, c["call"], _drop_receiver(c["call"], tb.old), idx.compat(tb.old, c["call"]))[0]
                      if tb.old is not None and tb.old.params is not None else False)
            if old_ok is False:
                dropped = callers.pop(key)
                if dropped["box"] is not None:
                    dropped["box"].callees.pop(tb.d.key, None)

    # Calls a changed method gained or lost, by name.
    for b in boxes.values():
        if b.status == "modified" and b.old is not None:
            old_names = {c.name for c in b.old.calls if c.kind != "ref"}
            new_names = {c.name for c in b.d.calls if c.kind != "ref"}
            b.gained = new_names - old_names
            b.lost = sorted(old_names - new_names)

    # ---- outside callers become context boxes (capped per target)
    context: dict[str, Box] = {}
    caller_total: dict[str, int] = {}
    for tid, callers in callers_of.items():
        outside = [c for c in callers.values() if c["box"] is None]
        caller_total[tid] = len(callers)
        outside.sort(key=lambda c: (is_test_path(c["def"].path), c["confidence"] != "sure", c["def"].path, c["def"].start))
        for c in outside[:max_callers]:
            k = c["def"].key
            if k not in context:
                if len(context) >= MAX_CONTEXT_BOXES:
                    c["box"] = None
                    continue
                context[k] = add_box(c["def"], "context")
            c["box"] = context[k]
        for c in outside[max_callers:]:
            c["box"] = None

    # ---- components
    per_file: dict[str, int] = defaultdict(int)
    for b in boxes.values():
        if b.status != "context":
            per_file[b.d.path] += 1
    comp_of_path = assign_components(dict(per_file), sorted({b.d.path for b in boxes.values()}), depth)
    for b in boxes.values():
        b.component = comp_of_path[b.d.path]

    edges = []
    for tid, callers in callers_of.items():
        for c in callers.values():
            if c["box"] is not None:
                edges.append({"from": c["box"].id, "to": tid, "confidence": c["confidence"],
                              "ref": c["kind"] == "ref"})
    comp_edges = {(boxes[e["from"]].component, boxes[e["to"]].component) for e in edges}
    comps = sorted({b.component for b in boxes.values()})
    rank = rank_components(comps, comp_edges)

    # Order components inside each column by where their callers sit (fewer crossings).
    cols: dict[int, list[str]] = defaultdict(list)
    for c in comps:
        cols[rank[c]].append(c)
    pos: dict[str, float] = {}
    for k in sorted(cols):
        def bary(c):
            src = [pos[a] for a, b2 in comp_edges if b2 == c and a in pos and a != c]
            return (sum(src) / len(src)) if src else 1e9
        cols[k].sort(key=lambda c: (bary(c), c))
        for i, c in enumerate(cols[k]):
            pos[c] = i

    # ---- serialise
    def loc(d: Def) -> dict:
        return {"path": d.path, "line": d.start}

    out_boxes = []
    for b in boxes.values():
        d = b.d
        rows, plus, minus = ([], 0, 0)
        if b.status in ("added", "modified", "deleted"):
            old_d = b.old if b.status != "added" else None
            new_d = d if b.status != "deleted" else None
            rows, plus, minus = diff_rows(old_d, new_d,
                                          hl_base.get(old_d.path) if old_d else None,
                                          hl_head.get(new_d.path) if new_d else None)
        sig_changed = bool(b.status == "modified" and b.old is not None and
                           re.sub(r"\s+", "", _params(b.old)) != re.sub(r"\s+", "", _params(d)))
        callers = []
        check_fit = sig_changed and d.typed and d.params is not None
        for c in sorted(callers_of.get(b.id, {}).values(), key=lambda c: (c["box"] is None, c["def"].path, c["line"])):
            cb = c["box"]
            verdict, why = (None, "")
            if check_fit and c["kind"] != "ref":
                verdict, why = fit(d.params, c["call"], _drop_receiver(c["call"], d), idx.compat(d, c["call"]))
            callers.append({
                "id": cb.id if cb else None, "name": pretty(c["def"].qual), "path": c["def"].path,
                "line": c["line"], "confidence": c["confidence"], "ref": c["kind"] == "ref",
                "via": c.get("via"),
                "touched": bool(cb and cb.status != "context"), "test": is_test_path(c["def"].path),
                "code": c["def"].code_at(c["line"]),
                "fit": None if verdict is None else ("ok" if verdict else "breaks"), "fit_reason": why,
            })
        callees = []
        if b.status != "context":
            for c in sorted(b.callees.values(), key=lambda c: c["line"]):
                cb = c["box"]
                callees.append({
                    "id": cb.id if cb else None, "name": pretty(c["def"].qual), "path": c["def"].path,
                    "line": c["def"].start, "confidence": c["confidence"], "ref": c["kind"] == "ref",
                    "touched": bool(cb and cb.status != "context"),
                    "new": c["def"].name in b.gained,
                    "removed_target": bool(cb and cb.status == "deleted"),
                    "call_line": c["line"], "code": d.code_at(c["line"]),
                })
        out_boxes.append({
            "id": b.id, "name": d.name, "qual": pretty(d.qual), "container": pretty(d.container or "") or None, "kind": d.kind,
            "status": b.status, "path": d.path, "line": d.start, "end": d.end, "lang": d.lang,
            "sig": d.signature, "old_sig": b.old.signature if sig_changed and b.old else None,
            "sig_changed": sig_changed, "note": b.note, "plus": plus, "minus": minus,
            "test": is_test_path(d.path), "component": b.component, "diff": rows,
            "callers": callers, "caller_total": caller_total.get(b.id, 0), "callees": callees,
            "lost_calls": b.lost,
            "base_side": b.status == "deleted",
        })

    by_id = {b["id"]: b for b in out_boxes}
    components = []
    for c in comps:
        members = [b for b in out_boxes if b["component"] == c]
        files: dict[str, list[str]] = defaultdict(list)
        for b in sorted(members, key=lambda b: (b["path"], b["line"])):
            files[b["path"]].append(b["id"])
        components.append({
            "id": c, "name": c, "rank": rank[c], "order": pos[c],
            "test": all(b["test"] for b in members),
            "files": [{"path": p, "short": p[len(c) + 1:] if c != "(root)" and p.startswith(c + "/") else p,
                       "boxes": ids} for p, ids in files.items()],
            "counts": {s: sum(1 for b in members if b["status"] == s)
                       for s in ("added", "modified", "deleted", "context")},
        })

    # ---- hints for the reviewer
    hints = []
    for b in out_boxes:
        if b["status"] == "deleted":
            live = b["callers"]
            if live:
                sure = [c for c in live if c["confidence"] == "sure"]
                n = len(sure) or len(live)
                hints.append({"level": "danger" if sure else "warn", "box": b["id"],
                              "text": f"{b['qual']} is removed, but {n} "
                                      f"{'place' if n == 1 else 'places'} {'' if sure else 'probably '}"
                                      f"still {'calls' if n == 1 else 'call'} it"})
    for b in out_boxes:
        if b["sig_changed"]:
            outside = [c for c in b["callers"] if not c["touched"]]
            broken = [c for c in b["callers"] if c["fit"] == "breaks"]
            if broken:
                left = sum(1 for c in broken if not c["touched"])
                n = len(broken)
                hints.append({"level": "danger", "box": b["id"],
                              "text": f"{b['qual']} changed its signature, and {n} {'call' if n == 1 else 'calls'} "
                                      f"no longer {'fits' if n == 1 else 'fit'} it"
                                      + (f" ({left} outside this PR)" if left else "")})
            elif outside and all(c["fit"] == "ok" for c in outside):
                hints.append({"level": "info", "box": b["id"],
                              "text": f"{b['qual']} changed its signature; its {len(outside)} "
                                      f"{'caller' if len(outside) == 1 else 'callers'} outside this PR still "
                                      f"{'fits' if len(outside) == 1 else 'fit'} it"})
            elif outside:
                tests = sum(1 for c in outside if c["test"])
                note = "" if not tests else (" (it is a test)" if len(outside) == 1 else
                                             f" ({'all' if tests == len(outside) else tests} of them tests)")
                hints.append({"level": "warn", "box": b["id"],
                              "text": f"{b['qual']} changed its signature, and {len(outside)} of its callers "
                                      f"{'is' if len(outside) == 1 else 'are'} not part of this PR{note}"})
    busy = sorted((b for b in out_boxes if b["status"] == "modified" and not b["sig_changed"]),
                  key=lambda b: -sum(1 for c in b["callers"] if not c["touched"]))
    for b in busy[:3]:
        n = sum(1 for c in b["callers"] if not c["touched"])
        if n >= 2:
            hints.append({"level": "info", "box": b["id"],
                          "text": f"{b['qual']} changed, and {n} callers outside this PR depend on it"})
    for b in out_boxes:
        if (b["status"] == "added" and not b["callers"] and not b["test"] and b["kind"] not in ("constructor", "test")
                and not b["name"].startswith(("__", "test", "Test")) and b["name"] not in ("main", "init")):
            hints.append({"level": "info", "box": b["id"],
                          "text": f"{b['qual']} is new, and nothing in the repo calls it yet"})
    order = {"danger": 0, "warn": 1, "info": 2}
    hints = sorted(hints, key=lambda h: order[h["level"]])[:14]

    def count(status, tests):
        return sum(1 for b in out_boxes if b["status"] == status and b["test"] == tests)

    n_add, n_mod, n_del = count("added", False), count("modified", False), count("deleted", False)
    t_add, t_mod, t_del = count("added", True), count("modified", True), count("deleted", True)
    n_ctx = len({c["path"] + c["name"] for b in out_boxes if b["status"] != "context"
                 for c in b["callers"] if not c["touched"]})
    log(f"{n_add} new, {n_mod} changed, {n_del} removed, {t_add + t_mod + t_del} tests touched, {n_ctx} outside callers, "
        f"{len(components)} components ({time.time() - t0:.1f}s)")

    blob_base = None
    if meta.get("slug") and meta.get("pr"):
        blob_base = f"https://github.com/{meta['slug']}/blob/"

    return {
        "meta": {**meta, "base_sha": mb, "head_sha": head_sha, "blob_base": blob_base,
                 "generated": time.strftime("%Y-%m-%d %H:%M")},
        "summary": {"added": n_add, "modified": n_mod, "deleted": n_del, "outside_callers": n_ctx,
                    "tests": {"added": t_add, "modified": t_mod, "deleted": t_del},
                    "components": len([c for c in components if c["counts"]["context"] < sum(c["counts"].values())]),
                    "files": len(changes), "off_map": len(off_map)},
        "components": components,
        "boxes": out_boxes,
        "edges": edges,
        "hints": hints,
        "off_map": off_map,
        "partly_read": {"changed": sorted(set(partly_read) & {c.path for c in changes}),
                        "total": len(partly_read)},
        "stopped_early": int(time_limit) if out_of_time or any(v.startswith("not read: prmap ran out")
                                                               for v in unread.values()) else 0,
    }
