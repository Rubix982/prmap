"""Types what the code does not write down, from what it does (see Typer)."""

from __future__ import annotations

import posixpath
import re

from .imports import EXTERNAL
from .model import Call, Def
from .java import jdk, jdk_line, jdk_methods
from .resolve import JAVA_BOXES, JAVA_WIDENS, LEXICAL, OVERLOADS, SINGLETONS, Index, _drop_receiver, _java_overload, _library_type, resolve
from .syntax import aligned, fit
from .tstypes import SAME_MEMBERS, shape
from .typetext import (FACTORY, LIBRARY, LIBRARY_CALLS, MAPS, NULLS, args_of, clean, delegate_params, delegate_return, element,
                       mentions, split, substitute, top_args, type_name, unify, unify_class, union)


# Library methods that hand back the value they were called on (or a view of the same collection),
# and ones that hand back one item of it. Only used when the method is not defined in the repo.
SAME_VALUE = {"unwrap", "expect", "clone", "to_owned", "as_ref", "as_mut", "borrow", "borrow_mut", "unwrap_or_default",
              "ConfigureAwait", "lock", "iter", "iter_mut", "into_iter", "ToList", "ToArray", "AsEnumerable",
              "Where", "OrderBy", "OrderByDescending", "ThenBy", "ThenByDescending", "Reverse", "Concat", "Except",
              "TakeWhile", "SkipWhile", "TakeLast", "SkipLast", "ToHashSet", "ToImmutableArray", "ToImmutableList", "filter", "slice",
              "stream", "toList", "copy", "Distinct", "Skip", "Take", "Received", "DidNotReceive",
              "ReceivedWithAnyArgs", "DidNotReceiveWithAnyArgs"}


# What methods every value or collection has give back, whatever they are called on.
BASIC_RESULTS = {"csharp": {"ToString": "string", "GetHashCode": "int", "GetType": "Type", "Equals": "bool", "Any": "bool",
                            "All": "bool", "Contains": "bool", "Count": "int", "StartsWith": "bool", "EndsWith": "bool"},
                 "java": {"toString": "String", "hashCode": "int", "equals": "boolean", "getClass": "Class", "isEmpty": "boolean",
                          "size": "int", "length": "int", "contains": "boolean", "startsWith": "boolean", "endsWith": "boolean"}}
TEXT_RESULTS = {"Join", "Format", "Concat", "Substring", "Trim", "TrimEnd", "TrimStart", "Replace", "ToUpper", "ToLower",
                "ToUpperInvariant", "ToLowerInvariant", "PadLeft", "PadRight", "Insert", "Remove", "join", "format", "concat",
                "substring", "trim", "replace", "replaceAll", "toUpperCase", "toLowerCase", "strip", "repeat"}


MOCKED = {"Setup", "Verify", "SetupGet", "SetupSequence", "VerifyGet", "When", "WhenForAnyArgs"}


ONE_ITEM = {"First", "FirstOrDefault", "Single", "SingleOrDefault", "Last", "LastOrDefault", "ElementAt", "find",
            "pop", "first", "last", "get", "next", "peek", "popleft", "front", "back", "at"}


SAME_AS_ARG = {"list", "sorted", "tuple", "reversed", "iter", "set", "frozenset"}


# Library generics that hand back a value of their one type argument.
GIVES_TYPE_ARG = {"GetRequiredService", "GetService", "GetRequiredKeyedService", "GetKeyedService", "Resolve",
                  "CreateInstance", "Deserialize", "DeserializeObject", "GetBean", "getBean", "inject", "fromJson",
                  "readValue", "Get", "get", "IsType", "IsAssignableFrom", "ShouldBeOfType",
                  "downcast_ref", "downcast_mut", "downcast"}


# Library methods whose first lambda gets one item of the collection: xs.map(x => …), repos.ForEach(r => …).
ITEM_CALLBACKS = {"map", "forEach", "filter", "find", "findIndex", "findLast", "some", "every", "flatMap", "Select",
                  "Where", "ForEach", "First", "FirstOrDefault", "Single", "SingleOrDefault", "Last", "LastOrDefault",
                  "Any", "All", "Count", "SelectMany", "OrderBy", "OrderByDescending", "ThenBy", "GroupBy", "Sum",
                  "Max", "Min", "TakeWhile", "SkipWhile", "for_each", "any", "all", "position", "filter_map",
                  "find_map", "inspect", "removeIf", "anyMatch", "allMatch", "noneMatch", "sort", "sortBy"}


TASKS = ("Task", "ValueTask", "Promise", "Awaitable", "Coroutine", "Future", "CompletableFuture", "PromiseLike")


class Located(str):
    """A type text that also knows the file its class is defined in, when it came from a constructor:
    httpx's sync and async packages both have an HTTPParser, and httpx.HTTPParser(...) says which."""

    def __new__(cls, text: str, path: str):
        obj = super().__new__(cls, text)
        obj.path = path
        return obj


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
        self.fielding: set[tuple] = set()  # Python fields being typed right now
        self.field_types: dict[tuple, str | None] = {}
        self.finding: set[int] = set()  # calls being resolved right now
        self.wanting: set[int] = set()  # Java: calls whose place is being asked what it wants
        self.active: set[int] = set()  # calls being typed right now: `x = x.strip()` refers to itself

    def targets(self, call: Call, caller: Def) -> list[tuple[Def, str]]:
        key = id(call)
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = []  # a call chain that loops back resolves to nothing
        self.finding.add(key)
        try:
            return self._targets(call, caller)
        finally:
            self.finding.discard(key)

    def _java_class(self, name: str) -> bool:
        return ("java", name) in self.idx.classes or ("java", name) in self.idx.interfaces or name in jdk()

    def jdk_targets(self, call: Call, caller: Def) -> list[tuple[Def, str]]:
        """Java: the JDK method a call goes to: path.toString(), Integer.valueOf(1), list.stream(), or one a repo
        class inherits from the JDK."""
        if caller.lang != "java" or call.kind not in ("other", "self"):
            return []
        if call.kind == "self":
            cls = (getattr(call, "_scope", None) or caller.within or [None])[-1]
        elif call.recv_type:
            cls = type_name(call.recv_type, caller.container, "java")
            if (call.recv_type or "").endswith("[]"):
                return []
        else:
            cls = call.hint if call.hint and call.receiver == call.hint and call.hint not in caller.locals else None
        for c in self.idx.lineage("java", cls) if cls else []:
            if ("java", c) in self.idx.classes or c not in jdk():
                continue
            found = [(d, "sure") for d in jdk_methods(c, call.name)]
            fits = [x for x in found if len(x[0].params) == call.args or x[0].params and x[0].params[-1].kind == "var"] or found
            if len(fits) > 1:
                fits = [x for x in _java_overload(fits, call, caller, self.idx, True)]
            if fits:
                return fits
        for n in self.idx.java_imports.get(caller.path, ()) if call.kind == "self" else ():  # import static …Collectors.toList
            of, _, name = n.rpartition(".")
            if name in (call.name, "*") and (c := of.rpartition(".")[2]) in jdk():
                found = [(d, "sure") for d in jdk_methods(c, call.name) if "static" in d.modifiers]
                if found:
                    return _java_overload(found, call, caller, self.idx, True) if len(found) > 1 else found
        return []

    def _targets(self, call: Call, caller: Def) -> list[tuple[Def, str]]:
        key = id(call)
        if call.value and (caller.family, call.name) not in self.idx.by_name and \
                (caller.family, call.name) not in self.idx.ctors and \
                not (call.plain and caller.family in LEXICAL and call.name in self.idx.imports.get(caller.path, {})):
            return []  # an ordinary variable or field, as most names are
        self._prepare(call, caller)
        if self._delegate_field(call, caller) is not None:
            # state.callback(...): calling a function-typed field, not a method. A getter that gives back a
            # function still runs: c.status(204) with `get status(): (code) => void`. So does a function written as
            # the field's value: fetch: Fetch = (request) => { … }.
            out = [(d, c) for d, c in resolve(call, caller, self.idx) if d.accessor == "get"
                   or call.name in self.idx.file_members.get((d.path, d.container), {})] if caller.family == "js" else []
            self.memo[key] = out
            return out
        out = resolve(call, caller, self.idx)
        if getattr(call, "_by_field", False):
            out = [(d, "likely") for d, _ in out]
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
            if g is None and caller.lang == "rust" and e[1][:1].isupper() and ("rust", e[1]) in self.idx.classes:
                return e[1]  # Hidden.update(…) on a struct without fields
            if g is None and caller.lang == "java":  # a field of the class, or of one around it
                for c in reversed(caller.within):
                    g = g or self.member_of(c, e[1], caller)
            elif g is None and caller.container and caller.lang == "csharp":
                g = self.member_of(caller.container, e[1], caller)  # a bare name is the class's own member there
            return g
        if k == "fparam" and caller.family == "js":  # (): MiddlewareHandler => async (c, next) => …
            if e[1][0] == "argof":
                return self.lambda_param(e[1][1], e[1][2], e[2], caller)
            t = self.type_of(e[1], caller, depth + 1)
            return self._agree([ps for ps, _ in self.js_functions(t, caller.path)], e[2]) if t else None
        if k == "fret" and caller.family == "js":
            t = self.type_of(e[1], caller, depth + 1)
            return self._same_class([r for _, r in self.js_functions(t, caller.path)]) if t else None
        if k == "arith" and caller.lang == "java":
            x, y = (self.type_of(z, caller, depth + 1) if z else None for z in e[2:])
            if e[1] == "+" and "String" in (x, y):
                return "String"
            x, y = JAVA_BOXES.get(x, x), JAVA_BOXES.get(y, y)
            if x == y == "boolean":
                return x
            ranks = [JAVA_WIDENS.get(z, 2 if z == "char" else None) for z in (x, y)]
            if None in ranks:
                return None
            top = max(2, *ranks) if e[1] not in ("<<", ">>", ">>>") else max(2, ranks[0])
            return next(n for n, r in JAVA_WIDENS.items() if r == top)
        if k == "arrayof":
            t = self.type_of(e[1], caller, depth + 1)
            return t + "[]" if t else None
        if k == "argof" and caller.family == "js":  # serve({ fetch: (req) => … }): what serve takes there
            return self._same_class(self.js_slots(e[1], e[2], caller))
        if k == "lparam":
            return self.lambda_param(e[1], e[2], e[3], caller)
        if k == "each":  # a variable set more than once: its type if every value has it
            ts = set()
            for x in e[1]:
                if x[0] == "call" and (id(x[1]) in self.active or id(x[1]) in self.finding):
                    continue  # q = q.copy_set(…), asked while finding q's own type
                ts.add(self.type_of(x, caller, depth + 1))
            return ts.pop() if len(ts) == 1 else None
        if k == "or":  # Python: repo or Repo()
            a, b = (self.type_of(x, caller, depth + 1) for x in e[1])
            real = [m for m in union(a) or [] if m not in NULLS]
            return b if b and (real[0] if len(real) == 1 else clean(a)) == clean(b) else None
        if k == "recv":  # Go: <-ch, or range over it
            m = re.match(r"^(?:<-\s*)?chan\b(?:\s*<-)?\s*(.+)$", self.type_of(e[1], caller, depth + 1) or "")
            return m.group(1) if m else None
        if k == "enter":  # with Session() as s
            return self.entered(self.type_of(e[1], caller, depth + 1), caller)
        if k == "await":
            t = self.type_of(e[1], caller, depth + 1)
            m = re.match(r"^(?:impl |dyn )?(?:\w+::)*Future\s*<(?:Output\s*=\s*)?(.+)>$", t or "")
            if m and caller.family == "rust":
                return m.group(1)
            if t and caller.family == "rust":  # impl IntoFuture for Request { type Output = Response; … }
                return self.idx.members.get(("rust", type_name(t, caller.container, "rust")), {}).get("type Output") or t
            s = split(t) if t else None
            if s and s[0] in TASKS:
                return s[1][-1] if s[1] else "void"  # await Task<Repo> -> Repo; await Task -> nothing
            return t
        if k == "errof":  # Err(e) of a Result<T, E>
            s = split(self.type_of(e[1], caller, depth + 1) or "")
            return s[1][1] if s and len(s[1]) == 2 else None
        if k == "variant":
            of = e[2] or type_name(self.type_of(e[1], caller, depth + 1), caller.container, caller.lang)
            t = self.idx.members.get(("rust", of), {}).get(e[3]) if of else None
            home = self.idx.homes.get(("rust", of), ()) if t else ()
            if len(home) == 1:
                t = Located(t, next(iter(home)))  # Walkdir(walkdir::DirEntry) is not this repo's DirEntry
            if t is None and not e[2]:  # `Raw(x)` after `use Inner::*`: the one enum with such a variant
                by = self.idx.variants(e[3])
                t, at = by.pop() if len(by) == 1 else (None, None)
                t = Located(t, at) if t and at else t
            return t
        if k == "tuple":
            parts = [f"{(self.type_of(x, caller, depth + 1) if x else None) or 'object'} {n}" for n, x in e[1]]
            return "(" + ", ".join(parts) + ")"
        if k == "wrap":  # Some(repo), Arc::new(repo)
            t = self.type_of(e[1], caller, depth + 1)
            if t and caller.lang == "python":  # [repo], {"a": repo}
                return f"{e[2]}{t}]"
            return None if not t else Located(f"{e[2]}<{t}>", t.path) if isinstance(t, Located) else f"{e[2]}<{t}>"
        if k == "item":  # let (a, b) = f();
            s = split(re.sub(r"^(Task|ValueTask)<(.*)>$", r"\2", self.type_of(e[1], caller, depth + 1) or ""))
            if s and s[0] in ("tuple", "Tuple") and s[1] and caller.lang == "python":
                return s[1][0] if s[1][1:] == ["..."] else s[1][e[2]] if e[2] < len(s[1]) else None
            one = s[1][e[2]] if s and s[0] == "()" and e[2] < len(s[1]) else None
            return re.sub(r"\s+\w+$", "", one) if one and caller.lang == "csharp" else one  # (IMediator mediator, Log output)
        if k == "dparam":  # x.Handler = args => …
            ps = delegate_params(self.idx.alias_text(caller.family, self.type_of(e[1], caller, depth + 1)) or
                                 self.type_of(e[1], caller, depth + 1))
            t = ps[e[2]] if ps and e[2] < len(ps) and ps[e[2]] not in ("any", "object", "_") else None
            return re.sub(r"^\?\s+(extends|super)\s+", "", t) if t and caller.lang == "java" else t
        if k in ("aparam", "argof"):  # Add(new(1)): the type of the parameter it goes to
            found = self.targets(e[1], caller)
            ts = {p[i].type_text for d, _ in found for i in [e[2] - (1 if _drop_receiver(e[1], d) else 0)]
                  for p in [[x for x in d.params or [] if x.kind in ("req", "opt")]] if 0 <= i < len(p)}
            if not found or all(d.kind == "property" for d, _ in found):  # generate(new(context)), Generator!.Invoke(new(context))
                c = e[1]
                t = self.type_of(c.callee, caller, depth + 1) if c.callee is not None else \
                    (c.recv_type or self.type_of(c.recv_expr, caller, depth + 1)) if c.name in ("Invoke", "InvokeAsync") else \
                    self.member_of(c.recv_type or caller.container or "", c.name, caller) if c.recv_type or c.kind == "self" else None
                ps = delegate_params(self.idx.alias_text(caller.family, t) or t) if t else None
                return ps[e[2]] if ps and e[2] < len(ps) else None
            return ts.pop() if len(ts) == 1 else None
        if k in ("iter", "index"):
            bt = self.type_of(e[1], caller, depth + 1)
            if bt and k == "iter" and caller.lang == "java" and not bt.endswith("[]"):
                args = args_of(self.idx.seen_as("java", clean(bt) or "", "Iterable") or "", "java")
                return re.sub(r"^\?\s+(extends|super)\s+", "", args[0]) if args and args[0] != "?" else None
            if bt and caller.lang == "go":
                bt = self.idx.lists.get(type_name(bt, None, "go") or "", bt)
            return element(bt, k, caller.lang) if bt else None
        if k == "member":
            base, name = e[1], e[2]
            if self._java_owner(base, caller) and caller.lang == "java" and not self.type_of(base, caller, depth + 1):
                base = ("name", base[2])  # Outer.Mode.FAST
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
                if caller.lang == "java":
                    for c in jdk_line(x):
                        if name in jdk()[c]["fields"]:
                            return jdk()[c]["fields"][name]  # Long.MAX_VALUE
                if x[:1].isupper() and name in SINGLETONS and caller.lang in ("csharp", "java", "rust"):
                    return x  # CancellationToken.None, TimeSpan.Zero, BigDecimal.ZERO
                own = self.type_of(base, caller, depth + 1)  # Component.Options: a member of this class's member
                return self.member_of(own, name, caller) if own else None
            bt = self.type_of(base, caller, depth + 1)
            return self.member_of(bt, name, caller) if bt else None
        return None

    def entered(self, t: str | None, caller: Def) -> str | None:
        """What `with x as y` gives y: what the class's __enter__ returns, itself more often than not."""
        s = split(t) if t else None
        if s and s[0] in ("Iterator", "Generator", "AsyncIterator", "AsyncGenerator") and s[1]:
            return s[1][0]  # a @contextmanager function
        cls = type_name(t, caller.container, caller.lang) if t else None
        for c in self.idx.lineage(caller.family, cls) if cls else []:
            for n in ("__enter__", "__aenter__"):
                for d in self.idx.by_name.get((caller.family, n), []):
                    if d.container == c:
                        own = re.search(r"^\s*return self\s*$", d.text, re.M)
                        return t if own or d.ret_text in ("Self", "typing.Self") else d.ret_text
        return None

    def member_of(self, owner: str, name: str, caller: Def) -> str | None:
        """The type of `name` on a value of type `owner`, looking through its bases; for a library class,
        the few members prmap knows (CancellationTokenSource.Token)."""
        o = clean(owner) or ""
        if caller.lang == "csharp" and name == "Object" and re.match(r"^(Moq\.)?Mock<", o):
            return args_of(o, "csharp")[0]
        if o.startswith("KeyValuePair<") and name in ("Key", "Value"):
            return args_of(o, "csharp")[name == "Value"]
        if o.startswith("(") and o.endswith(")"):  # a C# tuple: (Func<…> callback, TState state)
            for el in top_args(o[1:-1]):
                ty, _, nm = el.rpartition(" ")
                if nm == name and ty and ty != "object":
                    return ty
            return None
        if caller.lang == "java" and o.endswith("[]"):
            return "int" if name == "length" else None
        if caller.lang == "csharp" and o.endswith("?") and name == "Value":
            return o[:-1]
        fam = caller.family
        if fam == "js":
            t = self.js_member(owner, name, caller.path)
            if t:
                return t
        cls = type_name(owner, caller.container, caller.lang)
        if not cls:
            return None
        lib = LIBRARY.get(fam, {})
        for c in self.idx.lineage(fam, cls):
            t = self.idx.members.get((fam, c), {}).get(name)
            if t:
                tps = self.idx.class_tparams.get((fam, c))
                if tps and (c == cls or fam == "java"):
                    args = args_of(owner if c == cls else self.idx.seen_as(fam, clean(owner) or "", c) or "", caller.lang)
                    if len(args) == len(tps):
                        t = substitute(t, dict(zip(tps, args)))
                return re.sub(r"\bSelf\b", c, t)
            if (c.split("`")[0], name) in lib:
                return lib[(c.split("`")[0], name)]
            if fam == "python":
                t = self._field(c, name)
                if t:
                    return t
        return None

    def _field(self, cls: str, name: str) -> str | None:
        """Python: what self.name is given in the class's methods, if they agree."""
        got = self.idx.field_exprs.get((cls, name))
        if not got or (cls, name) in self.fielding:
            return None
        if (cls, name) not in self.field_types:
            self.fielding.add((cls, name))
            ts = {self.type_of(b, d) if b is not None else None for b, d in got}
            self.fielding.discard((cls, name))
            if self.fielding:  # asked while working out another field, so this may be only part of the answer
                return ts.pop() if len(ts) == 1 else None
            self.field_types[(cls, name)] = ts.pop() if len(ts) == 1 else None
        return self.field_types[(cls, name)]

    def lambda_param(self, call: Call, i: int, j: int, caller: Def) -> str | None:
        """The type of parameter j of the lambda passed as argument i: read off the parameter that argument
        goes into (Func<ResilienceContext, TState, …> with TState filled in from the other arguments), or,
        for a library collection method like map or ForEach, one item of the collection."""
        found = self.targets(call, caller) or self.jdk_targets(call, caller)
        if caller.family == "js":
            t = self._agree([ps for s in self.js_slots(call, i, caller) for ps, _ in self.js_functions(s, caller.path)], j)
            if t:
                return t
        outs = set()
        for d, _ in found:
            slot = next((p for a, p in aligned(d.params, call, _drop_receiver(call, d), d.family in OVERLOADS)
                         if a is not None and a is call.arg_info[i]), None) if i < len(call.arg_info) else None
            if slot is None or not slot.type_text:
                continue
            pt = substitute(slot.type_text, self.bindings(d, call))
            pt = self.idx.alias_text(d.family, pt) or pt
            ps = delegate_params(pt)
            if ps is not None and j < len(ps) and ps[j] not in ("any", "object", "_"):
                outs.add(ps[j])
        if not found and call.plain and call.callee is not None:
            # A local function or a delegate parameter: Check(static (s, t) => s.Run(), …) where Check takes a
            # Func<ResiliencePipeline, Task, ValueTask>.
            t = self.type_of(call.callee, caller)
            ps = delegate_params(self.idx.alias_text(caller.family, t) or t) if t else None
            if ps and i < len(ps):
                inner = delegate_params(self.idx.alias_text(caller.family, ps[i]) or ps[i])
                if inner and j < len(inner) and inner[j] not in ("any", "object", "_"):
                    outs.add(inner[j])
        if len(outs) == 1:
            return outs.pop()
        if not found and caller.lang == "csharp" and call.name in MOCKED and i == 0 and j == 0 and call.recv_type:
            s = split(call.recv_type)  # Moq's mock.Setup(x => x.Save()), NSubstitute's repo.When(x => x.Save())
            return s[1][0] if s and s[0] == "Mock" and s[1] else None if s and s[0] == "Mock" else call.recv_type
        if not found and call.kind == "other" and i == 0 and j == 0 and call.name in ITEM_CALLBACKS:
            recv = call.recv_type or (self.type_of(call.recv_expr, caller) if call.recv_expr is not None else None)
            return element(recv, "iter", caller.lang) if recv else None
        return None

    # ---- TypeScript: what a declared type says about functions and members
    def js_open(self, text: str | None, path: str, depth: int = 0, env: dict | None = None):
        """The plain types behind `text`, written in `path`: aliases followed, unions and intersections taken apart.
        Each is (shape, the file its names are from, what its type parameters stand for)."""
        if not text or depth > 8:
            return
        path = getattr(text, "path", path)
        env = env or {}
        if text in env:
            got = env[text]
            if got:
                yield from self.js_open(got, path, depth + 1)
            return
        s = shape(str(text))
        if s[0] in ("any-of", "all-of"):
            for x in s[1]:
                yield from self.js_open(x, path, depth + 1, env)
        elif s[0] == "member":
            t = next((m for m in [self.js_member(self._fill(s[1], env, path), s[2], path, depth + 1)] if m), None)
            yield from self.js_open(t, path, depth + 1)
        elif s[0] == "ref" and s[1] in SAME_MEMBERS and s[2]:
            yield from self.js_open(s[2][0], path, depth + 1, env)
        elif s[0] == "ref":
            at = self.idx.origin(s[1], path)
            known = self.idx.shapes.get(at) if at else None
            if known is None:
                yield s, path, env
                return
            tps, body = known
            args = [self._fill(a, env, path) for a in s[2]]
            env2 = {n: args[i] if i < len(args) else Located(dflt, at[0]) if dflt and dflt != n else None
                    for i, (n, dflt) in enumerate(tps)}
            for b in self.idx.file_bases.get(at, ()):  # interface A extends B
                yield from self.js_open(b, at[0], depth + 1)
            yield from self.js_open(body, at[0], depth + 1, env2)
        else:
            yield s, path, env

    @staticmethod
    def _fill(text: str | None, env: dict, path: str) -> str | None:
        """A type text with its type parameters filled in, remembering the file its names are from."""
        if not text:
            return None
        if text in env:
            return env[text] or None
        return Located(substitute(text, {k: v for k, v in env.items() if v}), path)

    def js_functions(self, text: str | None, path: str) -> list[tuple[list, str | None]]:
        """The ways a value of this type can be called: (parameters as (name, type, is it ...rest), result)."""
        out = []
        for s, at, env in self.js_open(text, path):
            for ps, ret in [s[1:]] if s[0] == "fn" else s[3] if s[0] == "object" else ():
                out.append(([(n, self._fill(t, env, at), rest) for n, t, rest in ps], self._fill(ret, env, at)))
        return out

    def js_member(self, owner: str | None, name: str, path: str, depth: int = 0) -> str | None:
        """The type of a member as the class, interface or object type of `owner` declares it."""
        if depth > 6:
            return None
        found = []
        for s, at, env in self.js_open(owner, path, depth):
            if s[0] == "object":
                t = self._fill(s[1].get(name), env, at)
                found += [t] if t else []
            elif s[0] == "ref":
                todo, seen = [self.idx.origin(s[1], at)], set()
                while todo:
                    c = todo.pop(0)
                    if c is None or c in seen:
                        continue
                    seen.add(c)
                    t = self.idx.file_members.get(c, {}).get(name)
                    if t:
                        found.append(Located(t, getattr(t, "path", c[0])))
                        break
                    todo += [self.idx.origin(b, c[0]) for b in sorted(self.idx.file_bases.get(c, ()))]
        return self._same_class(found)

    def js_called(self, call: Call, caller: Def) -> list[tuple[list, str | None]]:
        """The call signatures of what is called when that is a value, not a method: app.get, where `get` is a
        field declared as an interface with one signature for each number of handlers."""
        if call.plain:
            t = self.type_of(call.callee, caller) if call.callee is not None else self.global_type(call.name, caller)
        else:
            t = self.js_member(call.recv_type, call.name, caller.path) if call.recv_type else None
        sigs = self.js_functions(t, caller.path) if t else []
        if not sigs and call.recv_type and not call.plain:  # a method an interface declares: store.each(cb)
            for s, at, env in self.js_open(call.recv_type, caller.path):
                for ps, ret in s[2].get(call.name, ()) if s[0] == "object" else ():
                    sigs.append(([(n, self._fill(x, env, at), rest) for n, x, rest in ps], self._fill(ret, env, at)))
        n = len(call.arg_info)
        fit = [s for s in sigs if self._fits(s[0], n)]
        return fit or sigs

    def _fits(self, ps: list, n: int) -> bool:
        if not ps or not ps[-1][2]:
            return n <= len(ps)
        s = shape(str(ps[-1][1] or ""))
        return n == len(ps) - 1 + len(s[1]) if s[0] == "tuple" else n >= len(ps) - 1

    def js_slots(self, call: Call, i: int, caller: Def) -> list[str]:
        """The types argument i of this call may have: one for each method or signature it can go to."""
        out = []
        found = self.targets(call, caller)
        sigs = [([(p.name, self._bound_of(d, p.type_text, call), p.kind == "var") for p in d.params or []], None)
                for d, _ in found] or self.js_called(call, caller)
        for ps, _ in sigs:
            if i < len(ps) and not ps[i][2]:
                t = ps[i][1]
            elif ps and ps[-1][2] and ps[-1][1]:  # ...handlers: [H, H], ...handlers: H[]
                t = ps[-1][1]
                s = shape(str(t))
                at = getattr(t, "path", caller.path)
                t = s[1][i - len(ps) + 1] if s[0] == "tuple" and i - len(ps) + 1 < len(s[1]) else \
                    s[1] if s[0] == "list" else s[2][0] if s[0] == "ref" and s[1] in ("Array", "ReadonlyArray") and s[2] else None
                t = Located(t, at) if t else None
            else:
                t = None
            if t:
                out.append(t)
        return out

    def _bound_of(self, d: Def, text: str | None, call: Call) -> str | None:
        """A parameter's type, its type parameters filled in from the call; one left open counts as its bound."""
        if not text:
            return None
        t = substitute(text, self.bindings(d, call))
        return Located(d.tparams.get(t) or t, d.path)

    def _agree(self, lists: list[list], j: int) -> str | None:
        """The type of parameter j, when all the function types that name one name the same class."""
        ts = []
        for ps in lists:
            if j < len(ps) and not ps[j][2]:
                ts.append(ps[j][1])
        return self._same_class([t for t in ts if t])

    @staticmethod
    def _same_class(ts: list) -> str | None:
        ts = [t for t in ts if t and t not in ("any", "unknown", "object", "never")]
        heads = {type_name(t, None, "typescript") or str(t) for t in ts}
        return ts[0] if len(heads) == 1 else None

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
            if imp is not None and imp.files and imp.symbol and imp.symbol != "*":
                hits += self.idx.variables(imp.files, imp.symbol)
        if len(hits) != 1:
            return None
        key = hits[0]
        if key not in self.gmemo:
            self.gmemo[key] = None  # guards a = b; b = a
            expr, owner = self.idx.globals[key]
            t = self.type_of(expr, owner)
            if t and caller.family in LEXICAL and not isinstance(t, Located):
                t = Located(t, key[0])  # the type as that file names it
            self.gmemo[key] = t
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

    def _delegate_text(self, t: str | None, fam: str, path: str = "") -> str | None:
        """What calling a value of type t gives back, if t is a function type: None when it is not one."""
        if not t:
            return None
        if fam == "js":
            fns = self.js_functions(t, path)
            if fns:
                r = self._same_class([r for _, r in fns])
                return "" if r in (None, "void") else r
        r = delegate_return(self.idx.alias_text(fam, t) or t)
        return None if r is None else ("" if r in ("void", "()", "None") else r)

    def _delegate_field(self, call: Call, caller: Def) -> str | None:
        if call.kind != "other" or not call.recv_type or caller.lang == "java":
            return None  # Java has no way to call a field
        return self._delegate_text(self.member_of(call.recv_type, call.name, caller), caller.family, caller.path)

    def _returns(self, call: Call, caller: Def) -> str | None:
        fam = caller.family
        if call.plain and caller.kind != "module" and call.name in caller.locals and fam != "java" and (
                caller.family not in LEXICAL or (getattr(call, "_bound", None) or (0, False))[1]):
            # factory() or state(context) where the name is a parameter, a local or a lambda's parameter
            r = self._delegate_text(self.type_of(call.callee, caller) if call.callee is not None else None, fam, caller.path)
            return r or None
        found = self.targets(call, caller)
        if call.kind == "ctor" and getattr(call, "_diamond", False):
            return self._diamond(call, found)
        if fam == "js" and (not found or all(c == "likely" or d.accessor for d, c in found)):
            t = self._same_class([r for _, r in self.js_called(call, caller)])  # app.get(…).post(…)
            if t:
                return call.recv_type if t == "this" else t
        field = self._delegate_field(call, caller)
        if field is not None:
            return field or None  # state.callback(...) on a (Func<…> callback, TState state) tuple
        types = set()
        if fam == "csharp" and found and all(d.kind == "property" for d, _ in found):
            t = self._delegate_text(self.member_of(found[0][0].container or "", call.name, caller), fam)  # Factory() with `static Func<Repo> Factory { get { … } }`
            return t or None
        if (fam in LEXICAL or fam == "java") and call.kind == "other" and not call.typed_receiver and found and all(c == "likely" for _, c in found):
            return None  # found by its name alone: no ground to build on
        if fam == "java" and found and all(c == "likely" for _, c in found) and self.jdk_targets(call, caller):
            found = []  # it.next(): what Iterator<Repo> says, not one of the repo's iterators
        for d, _ in found:
            if d.returns:
                t = self.instantiate(d, call)
                if t and fam in LEXICAL:
                    t = self._own_names(t, d)
                if t:
                    types.add(Located(t, d.path) if d.kind == "constructor" or fam in ("go", "js", "rust") else t)
            elif d.gives:  # no return type written: what its return statements give
                t = self.type_of(("each", d.gives) if None not in d.gives else None, d)
                if t:
                    types.add(t if isinstance(t, Located) else Located(t, d.path))
        if len(types) == 1:
            return types.pop()
        if found:
            return None
        if fam == "rust":
            t = self._rust_library(call, caller)
            if t:
                return t
        if fam == "rust" and getattr(call, "_path", None) and f"{call.name}(0)" in self.idx.members.get((fam, call.hint or ""), {}):
            return call.hint  # Error::Io(err)
        if fam == "rust" and call.kind == "other" and call.hint and call.name in self.idx.trait_gives:
            # Opt::command() after #[derive(Parser)], or a method of T: Matcher: what the trait says it returns
            by = self.idx.trait_gives[call.name]
            own = {t for c in self.idx.lineage(fam, call.hint) if (t := by.get(c))} or \
                (set(by.values()) if getattr(call, "_path", None) and len(by) == 1 and (fam, call.hint) in self.idx.homes else set())
            t = own.pop() if len(own) == 1 else None
            if t and not mentions(t, {"Self", "Item", "Error", "Output"}):
                return t
        if fam == "java":
            ts = {self.instantiate(d, call) for d, _ in self.jdk_targets(call, caller)}
            t = ts.pop() if len(ts) == 1 else None
            if t:
                return re.sub(r"^\?\s+(extends|super)\s+", "", t) if t != "?" else None
        if fam == "java" and call.name in ("valueOf", "values") and self._java_class(call.receiver or "") and call.args == (call.name == "valueOf") \
                and ("java", call.receiver) in self.idx.classes:  # an enum's own: Status.valueOf("NEW")
            return call.receiver + ("[]" if call.name == "values" else "")
        if fam == "java" and call.name in ("save", "saveAndFlush", "merge") and call.args == 1 and call.arg_info[0] \
                and call.arg_info[0][0] == "type":  # what a Spring repository or JPA's EntityManager keeps, it gives back
            return call.arg_info[0][1]
        if fam == "java" and call.kind == "other" and call.args == 0 and call.recv_type:  # pair.left(), written by the record itself
            rec = self.idx.records.get(type_name(call.recv_type, caller.container, "java") or "")
            if rec and any(n == call.name for n, _ in rec):
                return self.member_of(call.recv_type, call.name, caller)
        if fam == "java" and call.args == 0 and re.match(r"get[A-Z]", call.name) and (call.recv_type or call.kind == "self"):
            # config.getSandbox(), which Lombok's @Data or @Getter writes: the field's type
            t = self.member_of(call.recv_type or caller.container or "", call.name[3].lower() + call.name[4:], caller)
            if t:
                return t
        if fam == "java" and call.arg_info and call.arg_info[0]:  # Mockito, Guava
            a = call.arg_info[0]
            if call.name in ("mock", "spy", "any", "isA", "eq", "same", "notNull") and a[0] == "classref":
                return a[1]
            if a[0] == "type" and call.name in ("verify", "spy", "checkNotNull", "same", "eq") or a[0] == "type" and call.name == "when" \
                    and call.kind == "other" and call.recv_expr is not None and call.recv_expr[0] == "call" \
                    and call.recv_expr[1].name.startswith(("do", "given", "will")):
                return a[1]
        if (fam, call.name) in self.idx.classes and not self.foreign(("call", call), caller) and (call.kind in ("bare", "ctor")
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
        if call.kind == "other" and caller.lang in ("csharp", "java"):
            t = BASIC_RESULTS[caller.lang].get(call.name)
            if t or owner in ("string", "String") and call.name in TEXT_RESULTS:
                return t or owner
        if call.type_args and len(call.type_args) == 1 and call.name in GIVES_TYPE_ARG:
            return call.type_args[0]  # sp.GetRequiredService<IRepo>(), JsonSerializer.Deserialize<Order>(json)
        if fam == "python":
            t = self._python_builtin(call, caller)
            if t:
                return t
        if call.plain and call.name in SAME_AS_ARG and call.arg_info and call.arg_info[0] is not None \
                and call.arg_info[0][0] == "type":
            return call.arg_info[0][1]
        return None

    def _rust_library(self, call: Call, caller: Def) -> str | None:
        """What the conversions of Rust's library give, going by the bound: x.into() with x: impl Into<Repo>. And what
        a derive writes on a type of the repo: Opts::parse(), Opts::default()."""
        turned = {"into": "Into", "try_into": "TryInto", "as_ref": "AsRef", "as_mut": "AsMut", "borrow": "Borrow"}
        if call.name in turned and call.kind == "other" and call.args == 0 and call.recv_type:
            of = clean(call.recv_type) or ""
            of = caller.tparams.get(of) or of
            m = re.match(rf"^(?:&\s*)?(?:mut\s+)?(?:(?:impl|dyn)\s+)?(?:\w+::)*{turned[call.name]}\s*<(.+)>(?:\s*\+.*)?$", of)
            if m:
                return f"Result<{m.group(1)}, Error>" if call.name == "try_into" else m.group(1)
        path = getattr(call, "_path", None)
        if path and path[-1][:1].isupper() and ("rust", path[-1]) in self.idx.homes:
            if call.name in ("default", "parse", "parse_from"):
                return path[-1]
            if call.name in ("try_parse", "try_parse_from"):
                return f"Result<{path[-1]}, Error>"
        return None

    def _python_builtin(self, call: Call, caller: Def) -> str | None:
        """What enumerate, zip, next and a dict's items() give, going by what they are given."""
        def item(info) -> str | None:
            t = info[1] if info is not None and info[0] == "type" else self.type_of(info[1], caller) \
                if info is not None and info[0] == "expr" else None
            return element(t, "iter", "python") if t else None
        args = call.arg_info
        if call.plain and args:
            if call.name == "enumerate":
                t = item(args[0])
                return f"list[tuple[int, {t}]]" if t else None
            if call.name == "zip":
                ts = [item(a) for a in args]
                return f"list[tuple[{', '.join(t or 'object' for t in ts)}]]" if any(ts) else None
            if call.name in ("next", "max", "min") and (len(args) == 1 or call.name == "next"):
                return item(args[0])
            if call.name == "filter" and len(args) == 2:
                t = item(args[1])
                return f"list[{t}]" if t else None
            if call.name in SAME_AS_ARG:
                t = item(args[0])
                return f"list[{t}]" if t else None
        if call.kind == "other" and call.name in ("items", "values", "keys", "setdefault"):
            recv = call.recv_type or (self.type_of(call.recv_expr, caller) if call.recv_expr is not None else None)
            s = split(recv) if recv else None
            if s and s[0] in MAPS and len(s[1]) == 2:
                k, v = s[1]
                return {"items": f"list[tuple[{k}, {v}]]", "values": f"list[{v}]", "keys": f"list[{k}]", "setdefault": v}[call.name]
        return None

    def _diamond(self, call: Call, found: list) -> str:
        """Java: what new Box<>(repo) makes, a Box<Repo>, going by what its constructor or record takes."""
        name = getattr(call, "_cls", call.name)
        tps = self.idx.class_tparams.get(("java", name)) or [p.split(" ")[0] for p in jdk().get(name, {}).get("tparams", ())]
        wants = [p.type_text for p in found[0][0].params or []] if len(found) == 1 else \
            [t for _, t in self.idx.records.get(name, ())] if not found else []
        m: dict[str, str] = {}
        for info, t in zip(call.arg_info, wants):
            if info is not None and t:
                self._java_unify(t, info, set(tps), m)
        if len(tps) == 1 and not m and name in jdk() and len(call.arg_info) == 1 and call.arg_info[0] and call.arg_info[0][0] == "type":
            of = args_of(self.idx.seen_as("java", clean(call.arg_info[0][1]) or "", "Iterable") or "", "java")  # new ArrayList<>(repos)
            m = dict(zip(tps, of))
        return f"{name}<{', '.join(m.get(n, '?') for n in tps)}>" if m else name

    def _own_names(self, t: str, d: Def) -> str:
        """Rust's `use clap::Result as ClapResult`: a renamed type under the name it was declared with."""
        imp = self.idx.imports.get(d.path, {})
        for w in set(re.findall(r"\w+", t)):
            i = imp.get(w)
            if i is not None and i.symbol and i.symbol != w and i.symbol not in ("default", "*") and i.files is EXTERNAL:
                t = re.sub(rf"\b{w}\b", i.symbol, t)
        return t

    def bindings(self, d: Def, call: Call) -> dict[str, str]:
        """d's type parameters as this call fills them in: from the receiver's type arguments, explicit
        type arguments, an extension method's `this`, and the argument types."""
        names = set(d.tparams) | set(d.ctparams)
        m: dict[str, str] = {}
        if not names:
            return m
        around = getattr(call, "_scope", None) or caller.within if d.family == "java" and (caller := getattr(call, "_in", None)) else []
        if d.ctparams and around and (call.kind == "self" or getattr(call, "_super", False)):  # get() in Shop extends Base<Repo>
            seen = next((t for c in reversed(around) for t in [self.idx.seen_as("java", c, d.container)] if t), None)
            args = args_of(seen or "", "java")
            if len(args) == len(d.ctparams):
                m.update(zip(d.ctparams, args))
        elif d.ctparams and call.recv_type:
            seen = self.idx.seen_as("java", clean(call.recv_type) or "", d.container) if d.family == "java" else call.recv_type
            args = args_of(seen or "", d.lang)
            if len(args) == len(d.ctparams):
                m.update(zip(d.ctparams, args))
        own = [n for n in d.tparams if n not in d.ctparams]
        if own and call.type_args and len(call.type_args) == len(own):
            m.update(zip(own, call.type_args))
        if d.this_type and call.recv_type:
            unify(d.this_type, call.recv_type, names, m)
        for info, p in aligned(d.params, call, _drop_receiver(call, d), d.family in OVERLOADS):
            if info is None or not p.type_text:
                continue
            if d.family == "java":
                self._java_unify(p.type_text, info, names, m)
            elif info[0] == "type":
                unify(p.type_text, info[1], names, m)
            elif info[0] == "classref":
                unify_class(p.type_text, info[1], names, m)
        if d.family == "java" and d.returns and any(n not in m and n not in d.ctparams and mentions(d.returns, {n}) for n in d.tparams):
            want = self._java_wanted(call)
            if want and want[:1].isupper() and clean(want) != "Object":
                more: dict[str, str] = {}
                got = re.sub(r"\?\s+(extends|super)\s+", "", want)
                head = type_name(got, None, "java")
                unify(self.idx.seen_as("java", d.returns, head) or d.returns if head else d.returns, got, names, more)
                for n, t in more.items():
                    if t != "?":
                        m.setdefault(n, t)
        return {k: v for k, v in m.items() if v not in names}

    def _java_wanted(self, call: Call) -> str | None:
        """Java: the type the place around a call asks of it: Comparator<? super Repo> for comparing(…) in
        repos.sort(comparing(…)), or the one written for the variable or result it becomes."""
        caller, into = getattr(call, "_in", None), getattr(call, "_into", None)
        if caller is None or id(call) in self.wanting:
            return None
        self.wanting.add(id(call))
        try:
            if into is None:
                return self.type_of(call._goal, caller) if call._goal is not None else None
            outer, k = into
            recv = outer.recv_type or (self.type_of(outer.recv_expr, caller) if outer.recv_expr is not None else None)
            name = type_name(recv, caller.container, "java") if recv else outer.hint if outer.kind == "other" else outer.name if outer.kind == "ctor" else None
            wants = set()
            for cls in [name] if name else reversed(caller.within) if outer.kind == "self" else ():
                line = self.idx.lineage("java", cls)
                ds = [d for d in self.idx.by_name.get(("java", outer.name), []) if d.container in line] if outer.kind != "ctor" else \
                    self.idx.ctors.get(("java", cls), [])
                for c in line if not ds else ():
                    if c in jdk() and ("java", c) not in self.idx.classes:
                        ds = list(jdk_methods(c, outer.name))
                        break
                for d in ds:
                    slots = aligned(d.params, outer, False, True)
                    if len(slots) != outer.args or fit(d.params, outer)[0] is False or k >= len(slots):
                        continue
                    names, m = {*d.tparams, *d.ctparams}, {}
                    if d.ctparams and recv:
                        args = args_of(self.idx.seen_as("java", clean(recv) or "", d.container) or "", "java")
                        m.update(zip(d.ctparams, args) if len(args) == len(d.ctparams) else ())
                    for j, (info, p) in enumerate(slots):
                        if j != k and info is not None and info[0] in ("type", "classref") and p.type_text:
                            self._java_unify(p.type_text, info, names, m)
                    wants.add(substitute(slots[k][1].type_text or "", {n: "?" for n in names} | m))
                if ds:
                    break
            return wants.pop() if len(wants) == 1 else None
        finally:
            self.wanting.discard(id(call))

    def _java_unify(self, want: str, info: tuple, names: set, m: dict):
        """What one argument says about a Java method's type parameters, `? super T` read as T: a List<Repo> for a
        Collection<T>, Repo.class for a Class<T>, x -> x.name() or Repo::name for a Function<T, R>."""
        want = re.sub(r"\?\s+(extends|super)\s+", "", want)
        if info[0] == "type":
            got = re.sub(r"\?\s+(extends|super)\s+", "", info[1])
            head = type_name(want, None, "java")
            if head and head not in names:
                got = self.idx.seen_as("java", got, head) or got
            box = next((b for b, p in JAVA_BOXES.items() if p == got), got)
            unify(want, box if clean(want) in names else got, names, m)
        elif info[0] == "classref":
            unify_class(want, next((b for b, p in JAVA_BOXES.items() if p == info[1]), info[1]), names, m)
        elif info[0] == "lit" and want in names and info[1] in ("text", "bool", "number"):
            m.setdefault(want, {"text": "String", "bool": "Boolean"}.get(info[1]) or ("Double" if info[2:] == ("float",) else "Integer"))
        elif info[0] in ("lambda", "mref"):
            wants = delegate_return(self.idx.alias_text("java", want) or want)
            gives = info[3].get("ret") if info[0] == "lambda" and len(info) > 3 else \
                self._mref_gives(info[1], info[2]) if info[0] == "mref" else None
            if wants and gives and gives != "void":
                gives = next((b for b, p in JAVA_BOXES.items() if p == gives), gives)
                unify(wants, gives, names, m)

    def _mref_gives(self, of: str | None, name: str) -> str | None:
        cls = type_name(of, None, "java") if of else None
        if name == "new" or not cls:
            return of
        for c in self.idx.lineage("java", cls):
            ds = [d for d in self.idx.by_name.get(("java", name), []) if d.container == c] or \
                (list(jdk_methods(c, name)) if c in jdk() and ("java", c) not in self.idx.classes else [])
            if ds:
                ts = {d.ret_text for d in ds}
                t = ts.pop() if len(ts) == 1 else None
                return None if t is None or mentions(t, {*ds[0].tparams, *ds[0].ctparams}) else t
        return None

    def instantiate(self, d: Def, call: Call) -> str | None:
        """d's return type with its type parameters filled in from this call, or None if some stay open."""
        rt = d.returns
        names = set(d.tparams) | set(d.ctparams)
        if not names or not mentions(rt, names):
            return rt
        known = self.bindings(d, call)
        out = substitute(rt, known)
        if d.family == "java" and rt in names and (out == rt or out.startswith("?")) and d.tparams.get(rt):
            # MapperBuilder<?, ?>, or MapperBuilder alone: what gives back its B is at least a MapperBuilder.
            if out.startswith("? extends "):
                return out[10:]
            return substitute(d.tparams[rt], {**dict.fromkeys(names, "?"), **known})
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

    def _void(self, e, caller: Def) -> str | None:
        """C#, Java: "void" for a call of a method that gives nothing back."""
        if e[0] != "call" or caller.lang not in ("csharp", "java"):
            return None
        found = self.targets(e[1], caller)
        return "void" if found and all(d.ret_text == "void" for d, _ in found) else None

    def _type_lambdas(self, call: Call, caller: Def) -> bool:
        """Type what each lambda argument returns (now that its parameters can be typed): `ct => Run(ct)`
        where Run gives a ValueTask is a bare-Task lambda, `ct => GetAsync(ct)` a value-giving one."""
        changed = False
        for i, a in enumerate(call.arg_info):
            if a is None or a[0] != "lambda" or len(a) < 4 or not a[3].get("rets") or "ret" in a[3]:
                continue
            extra = a[3]
            types = [self.type_of(r, caller) or self._void(r, caller) if r is not None else None for r in extra["rets"]]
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

    def foreign(self, e, caller: Def, depth: int = 0) -> bool:
        """Go, Python: does this value come out of a library? `s = requests.Session()`, `srv := lib.New()`: a
        method of the repo that happens to have the right name is not what s.get() calls."""
        if e is None or depth > 8 or caller.family not in ("go", "python", "rust"):
            return False
        imp = self.idx.imports.get(caller.path, {})
        k = e[0]
        if k == "name":
            return e[1] in imp and imp[e[1]].files is EXTERNAL
        if k == "call":
            c = e[1]
            if caller.family == "rust":  # http::Request::builder().body(…), with Request imported from http
                path = getattr(c, "_path", None)
                if path:  # Request, or an alias for it, has no builder() in the repo
                    return not self.targets(c, caller)
                return False if c.recv_expr is None or self.targets(c, caller) else self.foreign(c.recv_expr, caller, depth + 1)
            if c.kind == "bare" and c.name not in caller.locals:
                return c.name in imp and imp[c.name].files is EXTERNAL
            if c.recv_type:
                return _library_type(c, caller, self.idx)
            return self.foreign(c.recv_expr, caller, depth + 1)
        if k == "each":
            return all(self.foreign(x, caller, depth + 1) for x in e[1])
        if k in ("member", "index", "iter", "await", "enter", "recv"):
            return self.foreign(e[1], caller, depth + 1)
        return False

    def _java_owner(self, e, caller: Def) -> str | None:
        """Java: the class in Outer.Inner.make() or java.util.List.of()."""
        return e[2] if e is not None and e[0] == "member" and e[2][:1].isupper() and self._java_class(e[2]) else None

    def _namespaced(self, e, caller: Def) -> bool:
        """C#: is this expression only names no variable, member or class has: NLog.Common?"""
        while e is not None and e[0] == "member":
            e = e[1]
        return e is not None and e[0] == "name" and e[1][:1].isupper() and e[1] not in caller.locals \
            and ("csharp", e[1]) not in self.idx.classes and not self.type_of(e, caller)

    def _field_in_file(self, e, caller: Def) -> str | None:
        """Rust: this.path_router in `with!(self, mut this => …)`, where the macro says what `this` is, or a field
        reached through Deref. The type itself has no such field, so it is that of the one struct in the file that has."""
        if e[0] != "member" or e[1] != ("type", caller.container) or not caller.container \
                or e[2] in self.idx.members.get(("rust", caller.container), {}):
            return None
        ts = {m[e[2]] for (fam, c), m in self.idx.members.items() if fam == "rust" and e[2] in m
              and caller.path in self.idx.homes.get((fam, c), ())}
        return ts.pop() if len(ts) == 1 else None

    def _prepare(self, call: Call, caller: Def):
        new = getattr(call, "_new_of", None)
        if new is not None:
            call._new_of = None
            tn = type_name(self.type_of(new, caller), None, caller.lang)
            if tn:
                call.name, call._cls = tn.split("`")[0], tn
        if (call.kind == "other" or call.value) and not call.typed_receiver and call.recv_expr is not None:
            t = self.type_of(call.recv_expr, caller)
            if not t and caller.lang == "rust":
                t = self._field_in_file(call.recv_expr, caller)
                call._by_field = bool(t)
            tn = type_name(t, caller.container, caller.lang) if t else None
            if t:
                call.recv_type = t
            if tn:
                call.hint, call.typed_receiver = tn, True
                if isinstance(t, Located):
                    call.hint_path = t.path
            elif not t and caller.family == "csharp" and call.recv_expr[0] == "member" and self._namespaced(call.recv_expr[1], caller):
                call.hint = call.receiver = call.recv_expr[2]  # Common.InternalLogger.Warn(…): a class after its namespace
            elif not t and caller.lang == "java" and self._java_owner(call.recv_expr, caller):
                call.hint = call.receiver = call.recv_expr[2]
                call.recv_expr = ("name", call.hint)
            elif not t and self.foreign(call.recv_expr, caller):
                call._foreign = True
        if caller.family == "python" and call.kind == "other" and call.recv_type and getattr(call, "_either", None) is None:
            # connection: H11 | HttpTools, or `Protocols`, a name for that: any of them may be meant
            of = self.idx.alias_text("python", call.recv_type) or call.recv_type
            names = [type_name(m, None, "python") for m in union(of) or [] if m not in NULLS]
            if len(names) > 1 and all(n and ("python", n) in self.idx.classes for n in names):
                call._either = names
        for i, a in enumerate(call.arg_info):
            if a is not None and a[0] == "expr":
                e = a[1]
                if e[0] == "mref":  # Repo::getName, this::save
                    of = e[1][1] if e[1] and e[1][0] == "name" and self._java_class(e[1][1]) else self.type_of(e[1], caller)
                    call.arg_info[i] = ("mref", of, e[2])
                    continue
                if e[0] == "name" and (caller.family, e[1]) in self.idx.classes and not self.global_type(e[1], caller):
                    call.arg_info[i] = ("classref", e[1])  # get(Repo) in Python passes the class itself
                    continue
                t = self.type_of(e, caller)
                if t is None and e[0] == "name":
                    t = self._method_group(e[1], caller)
                call.arg_info[i] = ("type", t) if t else None
