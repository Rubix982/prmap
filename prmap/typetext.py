"""Types as the code writes them, read as text: "Optional[Repo]", "ValueTask<TResult>", "[]*Repo",
"Func<CancellationToken, ValueTask>", "int | str".

From these prmap tells which class a value is, what a function-typed value gives back when it is
called, what a collection holds, and whether an argument can go into a parameter. Nothing here
looks at syntax trees; langs.py collects the texts and analyze.py decides what to do with them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

# A value of these is used as the thing inside: Box<Repo>.save(), (await task).save(), maybe?.save().
# Per language, so a Java class called Box or a TypeScript class called Ref stays itself.
_WRAP = {
    "rust": {"Option", "Box", "Rc", "Arc", "Ref", "RefMut", "Cell", "RefCell", "Result", "Mutex", "RwLock",
             "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard", "Pin", "Cow"},
    "python": {"Optional", "Final", "ClassVar", "Annotated", "Required", "NotRequired", "ReadOnly", "Awaitable",
               "Coroutine"},
    "js": {"Promise", "Readonly", "Awaited", "PromiseLike"},
    "csharp": {"Nullable", "Lazy", "Task", "ValueTask"},
    "java": {"CompletableFuture", "Future", "AtomicReference"},
    "go": set(),
}
_FAMILY = {"python": "python", "javascript": "js", "typescript": "js", "tsx": "js", "go": "go", "java": "java",
           "rust": "rust", "csharp": "csharp", "js": "js"}
WRAPPERS = set().union(*_WRAP.values())


def wrappers(lang: str | None) -> set:
    return _WRAP.get(_FAMILY.get(lang or "", ""), WRAPPERS)


NULLABLE = {"Optional", "Nullable"}  # Rust's Option needs Some(x), so it is not here
NULLS = {"None", "null", "undefined", "nil", "NoneType", "void"}

# Iterating over these gives their (first) type argument.
COLLECTIONS = {
    "list", "List", "Sequence", "MutableSequence", "Iterable", "Iterator", "AsyncIterable", "AsyncIterator",
    "Generator", "AsyncGenerator", "set", "Set", "frozenset", "FrozenSet", "AbstractSet", "MutableSet", "deque",
    "Deque", "Collection", "Reversible", "tuple", "Tuple",
    "Array", "ReadonlyArray", "ReadonlySet", "IterableIterator",
    "Vec", "VecDeque", "HashSet", "BTreeSet", "LinkedList", "BinaryHeap", "IndexSet", "SmallVec",
    "ArrayList", "Queue", "Stack", "SortedSet", "TreeSet", "Stream", "Enumeration", "CopyOnWriteArrayList",
    "IEnumerable", "IList", "ICollection", "IReadOnlyList", "IReadOnlyCollection", "ISet", "IReadOnlySet",
    "ImmutableArray", "ImmutableList", "ImmutableHashSet", "Span", "ReadOnlySpan", "Memory", "ReadOnlyMemory",
    "IAsyncEnumerable", "ConcurrentBag", "ConcurrentQueue", "ConcurrentStack", "ObservableCollection",
    "IOrderedEnumerable", "HashSet",
}
# Maps: indexing gives the value; iterating gives the key in Python and the value in Go's `range`.
MAPS = {"dict", "Dict", "Mapping", "MutableMapping", "DefaultDict", "defaultdict", "OrderedDict", "ChainMap",
        "Map", "ReadonlyMap", "Record", "HashMap", "BTreeMap", "IndexMap", "Dictionary", "IDictionary",
        "IReadOnlyDictionary", "ConcurrentDictionary", "SortedDictionary", "ImmutableDictionary", "TreeMap",
        "LinkedHashMap", "ConcurrentHashMap", "SortedMap", "NavigableMap", "map"}

TEXT_T = {"str", "string", "String", "char", "CharSequence", "Text", "rune", "&str"}
NUM_T = {"int", "float", "double", "long", "short", "byte", "decimal", "number", "bigint", "complex",
         "i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128", "usize", "f32", "f64",
         "int8", "int16", "int32", "int64", "uint", "uint8", "uint16", "uint32", "uint64", "uintptr",
         "float32", "float64", "Integer", "Long", "Double", "Float", "Short", "Byte", "BigInteger", "BigDecimal",
         "Decimal", "sbyte", "ushort", "ulong", "nint", "nuint", "Int32", "Int64", "Double", "Single"}
BOOL_T = {"bool", "boolean", "Boolean"}
ANY_T = {"Any", "any", "object", "Object", "unknown", "dynamic", "interface{}", "T", "Self"}

_MODS = re.compile(r"\b(mut|const|readonly|ref|out|in|dyn|impl|scoped|final|volatile|unsafe|params|this)\b|[&*]")


def clean(text: str | None) -> str | None:
    """One line, single spaces, no quotes (Python forward references), no outer modifiers."""
    if not text:
        return None
    t = re.sub(r"\s+", " ", text).strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    t = re.sub(r"^:\s*", "", t)  # TypeScript's type_annotation keeps the colon
    return t or None


def top_args(inner: str) -> list[str]:
    """'A, B<C, D>, E' -> ['A', 'B<C, D>', 'E'] (commas inside brackets do not split)."""
    out, depth, cur = [], 0, ""
    for ch in inner:
        if ch in "<[({":
            depth += 1
        elif ch in ">])}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _split_top(text: str, sep: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in text:
        if ch in "<[({":
            depth += 1
        elif ch in ">])}":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return [p for p in out if p]


def union(text: str | None) -> list[str] | None:
    """The members of a union type, or None when it is not one: 'int | None', 'Union[a, b]',
    'Optional[X]' (X or None), 'int?' (C#'s nullable)."""
    t = clean(text)
    if not t:
        return None
    parts = _split_top(t, "|")
    if len(parts) > 1:
        return parts
    m = re.match(r"^(?:typing\.)?(Union|Optional)\[(.*)\]$", t)
    if m:
        inner = top_args(m.group(2))
        return inner + (["None"] if m.group(1) == "Optional" else [])
    if t.endswith("?") and len(t) > 1:
        return [t[:-1], "null"]
    return None


def split(text: str | None) -> tuple[str, list[str]] | None:
    """('ValueTask', ['TResult']) for ValueTask<TResult>; ('[]', ['Repo']) for Repo[], []*Repo, &[Repo];
    ('map', [K, V]) for Go's map[K]V; ('func', [...]) for a function type. The outer name loses its
    namespace (System.Threading.Tasks.Task -> Task). None for what cannot be read."""
    t = clean(text)
    if not t:
        return None
    t = _MODS.sub(" ", t).strip()
    t = re.sub(r"\?$", "", t).strip()
    if not t:
        return None
    if t.startswith("[]"):  # Go slice
        return "[]", [t[2:].strip()]
    m = re.match(r"^\[\d*\](.+)$", t)  # Go array
    if m:
        return "[]", [m.group(1).strip()]
    m = re.match(r"^map\[(.+?)\](.+)$", t)
    if m:
        return "map", [m.group(1).strip(), m.group(2).strip()]
    m = re.match(r"^\[([^;\]]+)(;.*)?\]$", t)  # Rust slice or array
    if m:
        return "[]", [m.group(1).strip()]
    if t.endswith("[]"):
        return "[]", [t[:-2].strip()]
    if re.match(r"^(func\b|\(.*\)\s*=>|fn\s*\(|Fn(Mut|Once)?\s*\()", t):
        return "func", []
    m = re.match(r"^([\w.:`]+)\s*(?:::)?\s*([<\[])(.*)([>\]])$", t)
    if m:
        outer = re.split(r"\.|::", m.group(1))[-1]
        return outer, top_args(m.group(3))
    if re.fullmatch(r"[\w.:`]+", t):
        return re.split(r"\.|::", t)[-1], []
    if t.startswith("(") and t.endswith(")"):
        return "()", top_args(t[1:-1])
    return None


def type_name(text: str | None, container: str | None = None, lang: str | None = None) -> str | None:
    """The class a value of this type is: `&mut Self` -> the container, `Optional[Repo]` -> Repo,
    `*pkg.Server` -> Server, `Task<Repo>` -> Repo. C# keeps a generic class's arity (Pipe<int> -> Pipe`1),
    since Pipe and Pipe<T> are two classes there."""
    t = clean(text)
    if not t:
        return None
    members = union(t)
    if members and len(members) > 1:
        real = [m for m in members if m not in NULLS]
        if len(real) != 1:
            return None
        t = real[0]
    for _ in range(6):
        s = split(t)
        if s is None:
            return None
        outer, args = s
        if outer in wrappers(lang):
            if not args:
                return outer
            t = args[0]
            continue
        if outer in ("[]", "map", "func", "()"):
            return None
        if outer == "Self":
            return container
        if lang == "csharp" and args and "`" not in outer:
            return f"{outer}`{len(args)}"
        return outer if re.fullmatch(r"[A-Za-z_]\w*(`\d+)?", outer) else None
    return None


def args_of(text: str | None, lang: str | None = None) -> list[str]:
    """The type arguments of the class a value is: Holder<Repo> -> [Repo], Option<Arc<Vec<T>>> -> [T]."""
    t = clean(text)
    for _ in range(6):
        s = split(t)
        if s is None:
            return []
        outer, args = s
        if outer in wrappers(lang) and args:
            t = args[0]
            continue
        return args
    return []


def element(text: str | None, how: str = "iter", lang: str | None = None) -> str | None:
    """What one item of a collection is: iterating ('iter') or indexing ('index') a list[Repo] gives a Repo.
    Maps give their key when Python iterates them, and their value when indexed or ranged over in Go."""
    t = clean(text)
    for _ in range(6):
        s = split(t)
        if s is None:
            return None
        outer, args = s
        if outer in wrappers(lang) and outer not in ("Task", "ValueTask", "Promise") and args:
            t = args[0]
            continue
        if outer == "[]" and args:
            return args[0]
        if outer in COLLECTIONS and args:
            return args[0]
        if outer in MAPS and len(args) == 2:
            if how == "index" or lang == "go":
                return args[1]
            return args[0] if lang == "python" else None
        if outer in ("str", "string", "String"):
            return t
        return None
    return None


def delegate_return(text: str | None) -> str | None:
    """What calling a value of this function type gives back: Func<A, R> -> R, Callable[[A], R] -> R,
    (a: A) => R -> R, func(a A) (R, error) -> R, impl Fn(A) -> R -> R. 'void' when it gives nothing,
    None when the text is not a function type."""
    t = clean(text)
    if not t:
        return None
    s = split(t)
    if s and s[0] in ("Box", "Rc", "Arc") and s[1]:
        t = clean(s[1][0])
    t = re.sub(r"^(dyn|impl)\s+", "", t)
    if re.match(r"^(?:System\.)?Action\b", t):
        return "void"
    m = re.match(r"^(?:System\.)?Func\s*<(.*)>$", t)
    if m:
        return top_args(m.group(1))[-1]
    m = re.match(r"^(?:typing\.|collections\.abc\.)?Callable\[\s*(?:\[.*?\]|\.\.\.)\s*,\s*(.*)\]$", t)
    if m:
        return m.group(1).strip()
    m = re.match(r"^\(.*?\)\s*=>\s*(.+)$", t)
    if m:
        return m.group(1).strip()
    m = re.match(r"^(?:fn|Fn|FnMut|FnOnce)\s*\(.*?\)\s*(?:->\s*(.+))?$", t)
    if m:
        return (m.group(1) or "()").strip()
    m = re.match(r"^func\s*\((.*)$", t)
    if m:  # func(a, b int) R, func() (R, error)
        rest, depth, i = m.group(1), 1, 0
        while i < len(rest) and depth:
            depth += {"(": 1, ")": -1}.get(rest[i], 0)
            i += 1
        out = rest[i:].strip()
        if not out:
            return "void"
        if out.startswith("("):
            out = top_args(out[1:-1])[0] if out.endswith(")") else out
        return out
    return None


def delegate_arity(text: str | None) -> int | None:
    """How many parameters a function-typed parameter takes: Func<A, R>, Action<A>, Callable[[A], R],
    (a: A) => R, impl Fn(A) -> R, func(a int) error."""
    t = clean(text) or ""
    s = split(t)
    if s and s[0] in ("Box", "Rc", "Arc") and s[1]:
        t = clean(s[1][0]) or ""
    t = re.sub(r"^(dyn|impl)\s+", "", t)
    m = re.match(r"^(?:System\.)?(Func|Action)\s*(?:<(.*)>)?$", t)
    if m:
        args = top_args(m.group(2)) if m.group(2) else []
        return len(args) - 1 if m.group(1) == "Func" else len(args)
    m = re.match(r"^(?:typing\.)?Callable\[\s*\[(.*?)\]\s*,", t)
    if m:
        return len(top_args(m.group(1)))
    m = re.match(r"^\((.*)\)\s*=>", t)
    if m:
        return len(top_args(m.group(1)))
    m = re.search(r"^(?:Fn|FnMut|FnOnce|fn)\s*\((.*?)\)", t)
    if m:
        return len(top_args(m.group(1)))
    m = re.match(r"^func\s*\((.*?)\)", t)
    if m:
        return len(top_args(m.group(1)))
    return None


def delegate_gives_value(text: str | None):
    """What a function type wants its lambda to give back: True (a value: Func<…, int>, Func<…, ValueTask<T>>),
    False (a bare Task: Func<…, ValueTask>), "void" (nothing: Action), or None when the text is not one."""
    r = delegate_return(text)
    if r is None:
        return None
    if r in ("void", "()", "None"):
        return "void"
    if re.fullmatch(r"(?:System\.Threading\.Tasks\.)?(Task|ValueTask)|Promise<void>|Awaitable\[None\]", r):
        return False
    return True


def substitute(text: str, mapping: dict[str, str]) -> str:
    """Put type arguments in for type parameters: ValueTask<TResult> with TResult=int -> ValueTask<int>."""
    if not mapping:
        return text
    pat = re.compile(r"(?<![\w`])(" + "|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)) + r")(?![\w`])")
    return pat.sub(lambda m: mapping[m.group(1)], text)


def mentions(text: str | None, names) -> bool:
    if not text or not names:
        return False
    return any(re.search(r"(?<![\w`])" + re.escape(n) + r"(?![\w`])", text) for n in names)


def unify(param: str | None, arg: str | None, names: set, out: dict[str, str]):
    """Learn type parameters from one argument: param T with arg Repo gives T=Repo; Box<T> with Box<Repo>
    the same; Class<T>, type[T] and Type<T> also take a class itself (see unify_class)."""
    p, a = clean(param), clean(arg)
    if not p or not a:
        return
    bare = _MODS.sub(" ", p).strip()
    if bare in names:
        out.setdefault(bare, a)
        return
    sp, sa = split(p), split(a)
    if sp and sa and sp[0] == sa[0] and len(sp[1]) == len(sa[1]):
        for x, y in zip(sp[1], sa[1]):
            unify(x, y, names, out)


def unify_class(param: str | None, cls: str, names: set, out: dict[str, str]):
    """get(Class<T> c) called with Repo.class, get(t: type[T]) with Repo, Get(Type<T>) with typeof(Repo)."""
    s = split(param)
    if s and s[0] in ("Class", "type", "Type", "KClass") and len(s[1]) == 1 and s[1][0] in names:
        out.setdefault(s[1][0], cls)


def family(t: str | None) -> str | None:
    if t in TEXT_T:
        return "text"
    if t in NUM_T:
        return "number"
    if t in BOOL_T:
        return "bool"
    return None


@dataclass
class Ctx:
    """What a compatibility check needs to know about the repo and the method being called."""
    lang: str
    classes: set = field(default_factory=set)  # class names defined in the repo (this language)
    ancestors: Callable[[str], set] = lambda t: set()
    tparams: dict = field(default_factory=dict)  # the method's and its class's type parameters -> bound text
    alias: Callable[[str], str | None] = lambda t: None  # a named function type -> its text

    @property
    def nominal(self) -> bool:
        # TypeScript and Go check shapes, not names, and Rust converts with traits: a different class
        # name there is not proof of a mismatch.
        return self.lang in ("java", "csharp", "python")

    def expand(self, text: str) -> str:
        name = (split(text) or ("", []))[0]
        return self.alias(name) or text if name else text


def _is_null(t: str) -> bool:
    return t in NULLS


def compat_type(arg: str | None, param: str | None, ctx: Ctx, depth: int = 0) -> bool | None:
    """Can a value of type `arg` go into a parameter of type `param`? True, False, or None when the text
    cannot tell (generics without bounds, conversions, types from outside the repo)."""
    a, p = clean(arg), clean(param)
    if not a or not p or depth > 4:
        return None
    pu = union(p)
    if pu and len(pu) > 1:
        if ctx.lang == "csharp" and p.endswith("?"):
            pu = [p[:-1]]  # int? takes an int; it is not a union to choose from
        else:
            verdicts = [compat_type(a, m, ctx, depth + 1) for m in pu if not _is_null(m)]
            if True in verdicts:
                return True
            return False if verdicts and all(v is False for v in verdicts) else None
    au = union(a)
    if au and len(au) > 1:
        verdicts = [compat_type(m, p, ctx, depth + 1) for m in au if not _is_null(m)]
        if verdicts and all(v is True for v in verdicts):
            return True
        return False if verdicts and all(v is False for v in verdicts) else None
    sp, sa = split(p), split(a)
    if sp is None or sa is None:
        return None
    po, pargs = sp
    ao, aargs = sa
    if po in ANY_T and not pargs and po not in ctx.tparams:
        return None
    if po in ctx.tparams and not pargs:  # a type parameter: anything within its bound
        bound = ctx.tparams[po]
        if bound and depth < 3:
            v = compat_type(a, bound, Ctx(ctx.lang, ctx.classes, ctx.ancestors, {}, ctx.alias), depth + 1)
            return False if v is False else None
        return None
    if po in NULLABLE and len(pargs) == 1 and ctx.lang in ("python", "csharp", "typescript", "tsx"):
        return compat_type(a, pargs[0], ctx, depth + 1) if ao != po else compat_type(aargs[0] if aargs else None, pargs[0], ctx, depth + 1)
    pfam, afam = family(po), family(ao)
    if pfam or afam:
        if pfam and afam:
            if ctx.lang == "python" and afam == "bool" and pfam == "number":
                return True
            return pfam == afam
        other = po if afam else ao
        return False if other in ctx.classes and not pargs and not aargs else None
    if po == ao:
        if len(pargs) != len(aargs):
            if not pargs or not aargs:
                return None  # Task<int> is a Task; a raw List takes any List
            return False if ctx.lang == "csharp" and po in ctx.classes else None
        verdicts = [compat_type(x, y, ctx, depth + 1) for x, y in zip(aargs, pargs)]
        # List<Order> for List<Repo> is wrong, but List<Derived> for IEnumerable<Base> is fine:
        # variance rules are not worth guessing, so a mismatch inside says nothing.
        return None if False in verdicts else True
    # Different outer names.
    an = f"{ao}`{len(aargs)}" if ctx.lang == "csharp" and aargs else ao
    pn = f"{po}`{len(pargs)}" if ctx.lang == "csharp" and pargs else po
    anc = ctx.ancestors(an) | ctx.ancestors(ao)
    if pn in anc or po in anc:
        return True
    if ao in ("[]", "map", "func", "()") or po in ("[]", "map", "func", "()"):
        return None
    a_cls = an in ctx.classes or ao in ctx.classes
    p_cls = pn in ctx.classes or po in ctx.classes
    if a_cls and p_cls and ctx.nominal:
        if "Protocol" in ctx.ancestors(po) or "Protocol" in ctx.ancestors(pn):
            return None  # structural in Python too
        return False
    return None


def compat_lit(kind: str, param: str | None, ctx: Ctx) -> bool | None:
    """A literal (text, number, bool, null) for a parameter of this type."""
    p = clean(param)
    if not p:
        return None
    pu = union(p)
    if pu and len(pu) > 1:
        if kind == "null":
            return True if any(_is_null(m) for m in pu) else None
        if ctx.lang == "csharp" and p.endswith("?"):
            pu = [p[:-1]]
        else:
            vs = [compat_lit(kind, m, ctx) for m in pu if not _is_null(m)]
            if True in vs:
                return True
            return False if vs and all(v is False for v in vs) else None
    if kind == "null":
        return None
    s = split(p)
    if s is None:
        return None
    po, pargs = s
    if po in ctx.tparams and not pargs:
        bound = ctx.tparams[po]
        if bound:
            v = compat_lit(kind, bound, Ctx(ctx.lang, ctx.classes, ctx.ancestors, {}, ctx.alias))
            return False if v is False else None
        return None
    if po in NULLABLE and len(pargs) == 1:
        return compat_lit(kind, pargs[0], ctx)
    pfam = family(po)
    if pfam:
        return kind == pfam or (ctx.lang == "python" and kind == "bool" and pfam == "number")
    if po in ctx.tparams or po in ANY_T:
        return None
    return False if (po in ctx.classes and not pargs) else None


def compat_lambda(n_params: int, gives_value: bool | None, param: str | None, ctx: Ctx) -> bool | None:
    p = clean(param)
    if not p:
        return None
    pu = union(p)
    if pu and len(pu) > 1:
        vs = [compat_lambda(n_params, gives_value, m, ctx) for m in pu if not _is_null(m)]
        if True in vs:
            return True
        return False if vs and all(v is False for v in vs) else None
    p = ctx.expand(p)
    n = delegate_arity(p)
    if n is not None and n != n_params:
        return False
    wants = delegate_gives_value(p)
    # Only C# picks overloads by what a lambda returns; TypeScript's `=> void` takes anything.
    if ctx.lang == "csharp" and gives_value is not None and wants is not None and gives_value != wants:
        open_result = delegate_return(p) in ctx.tparams  # Func<…, TResult>: TResult could be a Task too
        async_for_action = gives_value is False and wants == "void"  # async void: allowed, never preferred
        if not open_result and not async_for_action:
            return False
        if async_for_action:
            return None
    return True if n is not None else None
