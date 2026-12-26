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

from .java import jdk_functional

# A value of these is used as the thing inside: Box<Repo>.save(), (await task).save(), maybe?.save().
# Per language, so a Java class called Box or a TypeScript class called Ref stays itself.
_WRAP = {
    "rust": {"Option", "Box", "Rc", "Arc", "Ref", "RefMut", "Cell", "RefCell", "Result", "Mutex", "RwLock",
             "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard", "Pin", "Cow"},
    "python": {"Optional", "Final", "ClassVar", "Annotated", "Required", "NotRequired", "ReadOnly", "Awaitable",
               "Coroutine"},
    "js": {"Promise", "Readonly", "Awaited", "PromiseLike"},
    "csharp": {"Nullable", "Lazy", "Task", "ValueTask"},
    "java": set(),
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
INT_T = {"int", "long", "short", "byte", "sbyte", "ushort", "uint", "ulong", "nint", "nuint", "Int32", "Int64",
         "i8", "i16", "i32", "i64", "i128", "isize", "u8", "u16", "u32", "u64", "u128", "usize",
         "int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "uintptr",
         "Integer", "Long", "Short", "Byte", "BigInteger"}
ANY_T = {"Any", "any", "object", "Object", "unknown", "dynamic", "interface{}", "T", "Self"}

# What a few very common library members are, where nothing in the repo says: enough to pick overloads.
LIBRARY = {
    "csharp": {("CancellationTokenSource", "Token"): "CancellationToken", ("Task", "CompletedTask"): "Task",
               ("ValueTask", "CompletedTask"): "ValueTask", ("DateTime", "Now"): "DateTime",
               ("DateTime", "UtcNow"): "DateTime", ("DateTimeOffset", "Now"): "DateTimeOffset",
               ("DateTimeOffset", "UtcNow"): "DateTimeOffset", ("Encoding", "UTF8"): "Encoding",
               ("Environment", "NewLine"): "string", ("Exception", "Message"): "string",
               ("HttpResponseMessage", "Content"): "HttpContent", ("TimeProvider", "System"): "TimeProvider",
               ("CancellationToken", "IsCancellationRequested"): "bool", ("Stopwatch", "Elapsed"): "TimeSpan",
               ("CultureInfo", "InvariantCulture"): "CultureInfo", ("CultureInfo", "CurrentCulture"): "CultureInfo"},
    "java": {("System", "out"): "PrintStream", ("System", "err"): "PrintStream"},
    "python": {}, "js": {}, "go": {}, "rust": {},
}
# What a few library methods give back: Task.Delay(…), client.GetAsync(…).
LIBRARY_CALLS = {
    "csharp": {("Task", "Delay"): "Task", ("Task", "WhenAll"): "Task", ("HttpClient", "GetAsync"): "Task<HttpResponseMessage>",
               ("HttpClient", "PostAsync"): "Task<HttpResponseMessage>", ("HttpClient", "PutAsync"): "Task<HttpResponseMessage>",
               ("HttpClient", "DeleteAsync"): "Task<HttpResponseMessage>", ("HttpClient", "SendAsync"): "Task<HttpResponseMessage>",
               ("HttpClient", "PatchAsync"): "Task<HttpResponseMessage>", ("HttpClient", "GetStringAsync"): "Task<string>",
               ("HttpClient", "GetStreamAsync"): "Task<Stream>", ("HttpClient", "GetByteArrayAsync"): "Task<byte[]>",
               ("HttpContent", "ReadAsStringAsync"): "Task<string>", ("HttpContent", "ReadAsStreamAsync"): "Task<Stream>"},
}
# A library class's static method with one of these names hands back that class: TimeSpan.FromSeconds(1),
# Guid.NewGuid(), Duration.ofSeconds(5), Instant.now(), Duration::from_secs(1), String::new().
FACTORY = re.compile(r"^(From[A-Z]\w*|Create\w*|New\w*|Parse|StartNew|of\w*|from\w*|now|parse|valueOf|empty|"
                     r"new\w*|default|with_\w+|from_\w+)$")


_MODS = re.compile(r"\b(mut|const|readonly|ref|out|in|dyn|impl|scoped|final|volatile|unsafe|params|this)\b|[&*]")


def _members_apart(text: str) -> str:
    """TypeScript separates the members of an object type by a new line alone: on one line they need a `;`."""
    out, stack = [], []
    for i, ch in enumerate(text):
        if ch in "{([<":
            stack.append(ch)
        elif ch in "})]" or (ch == ">" and text[i - 1:i] != "="):
            if stack:
                stack.pop()
        elif ch == "\n" and stack and stack[-1] == "{":
            before, after = text[:i].rstrip()[-2:], text[i:].lstrip()[:1]
            if before and before[-1] not in "{;,|&=:?(<" and before != "=>" and after and after not in "}|&,;?:=)>.":
                out.append(";")
        out.append(ch)
    return "".join(out)


def clean(text: str | None) -> str | None:
    """One line, single spaces, no quotes (Python forward references), no outer modifiers."""
    if not text:
        return None
    if "\n" in text and "{" in text:
        text = _members_apart(text)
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
    t = _MODS.sub(" ", re.sub(r"&\s*'\w+(?!['\w])", "&", t)).strip()  # &'a mut Repo
    t = re.sub(r"\?$", "", t).strip()
    if not t:
        return None
    if t.startswith("[]"):  # Go slice
        return "[]", [t[2:].strip()]
    m = re.match(r"^\[\d*\](.+)$", t) or re.match(r"^\[[\w.+* -]+\]([\w*].*)$", t)  # Go array: [4]T, [last + 1]T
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
        args = top_args(m.group(3))
        if "'" in m.group(3) or "=" in m.group(3):  # Rust: Cow<'a, str>, Iterator<Item = &Arg>
            args = [re.sub(r"^\w+\s*=\s*(?!>)", "", a) for a in args if not re.fullmatch(r"'\w+", a)]
        return outer, args
    if re.fullmatch(r"[\w.:`]+", t):
        return re.split(r"\.|::", t)[-1], []
    if t.startswith("(") and t.endswith(")"):
        return "()", top_args(t[1:-1])
    return None


RUST_MARKERS = {"Send", "Sync", "Copy", "Clone", "Sized", "Unpin", "Debug", "Display", "Default", "Hash", "Eq", "PartialEq",
                "Ord", "PartialOrd", "UnwindSafe", "RefUnwindSafe"}


def telling_bound(text: str) -> str | None:
    """Rust: of `Clone + Into<Repo> + 'static`, the bound that says most about the value: Into<Repo>."""
    parts, depth, at = [], 0, 0
    for i, ch in enumerate(text + "+"):
        depth += (ch in "<([") - (ch in ")]" or ch == ">" and text[i - 1:i] != "-")
        if ch == "+" and depth <= 0:
            parts.append(text[at:i].strip())
            at = i + 1
    parts = [re.sub(r"^for\s*<[^<>]*>\s*", "", p) for p in parts if p]  # for<'w> FormatFields<'w>
    named = [p for p in parts if not p.startswith(("'", "?")) and p.rsplit("::", 1)[-1] not in RUST_MARKERS]
    return (named or parts or [None])[0]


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
        if lang == "rust" and "+" in t:  # dyn Matcher + Send
            t = telling_bound(re.sub(r"^(?:dyn|impl)\s+", "", t)) or t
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
            return args[0] if lang == "python" else f"KeyValuePair<{args[0]}, {args[1]}>" if lang == "csharp" else None
        if outer in ("str", "string", "String"):
            return t
        return None
    return None


def _plain_fn(text: str | None) -> str | None:
    """Expression<Func<T, R>> takes the same lambda as Func<T, R>."""
    m = re.match(r"^(?:System\.Linq\.Expressions\.)?Expression<(.*)>\??$", text or "")
    return m.group(1) if m else re.sub(r"\?$", "", text) if text and re.match(r"^(System\.)?(Func|Action)\b", text) else text


def delegate_return(text: str | None) -> str | None:
    """What calling a value of this function type gives back: Func<A, R> -> R, Callable[[A], R] -> R,
    (a: A) => R -> R, func(a A) (R, error) -> R, impl Fn(A) -> R -> R. 'void' when it gives nothing,
    None when the text is not a function type."""
    t = _plain_fn(clean(text))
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
    j = _java_functional(t)
    return j[1] if j else None


def delegate_arity(text: str | None) -> int | None:
    """How many parameters a function-typed parameter takes: Func<A, R>, Action<A>, Callable[[A], R],
    (a: A) => R, impl Fn(A) -> R, func(a int) error."""
    t = _plain_fn(clean(text)) or ""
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
    j = _java_functional(t)
    return len(j[0]) if j else None


# Java's functional interfaces: what each passes to its lambda, and what it wants back.
JAVA_FUNCTIONAL = {
    "Function": (lambda a: a[:1], lambda a: a[1] if len(a) > 1 else None), "BiFunction": (lambda a: a[:2], lambda a: a[2] if len(a) > 2 else None),
    "Supplier": (lambda a: [], lambda a: a[0] if a else None), "Callable": (lambda a: [], lambda a: a[0] if a else None),
    "Consumer": (lambda a: a[:1], lambda a: "void"), "BiConsumer": (lambda a: a[:2], lambda a: "void"),
    "Runnable": (lambda a: [], lambda a: "void"), "Predicate": (lambda a: a[:1], lambda a: "boolean"),
    "BiPredicate": (lambda a: a[:2], lambda a: "boolean"), "UnaryOperator": (lambda a: a[:1], lambda a: a[0] if a else None),
    "BinaryOperator": (lambda a: a[:1] * 2, lambda a: a[0] if a else None),
    "ToIntFunction": (lambda a: a[:1], lambda a: "int"), "ToLongFunction": (lambda a: a[:1], lambda a: "long"),
    "ToDoubleFunction": (lambda a: a[:1], lambda a: "double"), "IntFunction": (lambda a: ["int"], lambda a: a[0] if a else None),
    "Comparator": (lambda a: a[:1] * 2, lambda a: "int"),
}


def _java_functional(t: str):
    """(parameter types, return type) for Function<A, R> and the like; None for anything else."""
    if t.startswith("Callable["):  # Python's Callable[[A], R]
        return None
    s = split(t)
    if not s:
        return None
    args = [re.sub(r"^\?\s+(super|extends)\s+", "", x).strip() for x in s[1]]  # Function<? super T, ? extends R>
    if s[0] not in JAVA_FUNCTIONAL:
        known = jdk_functional(s[0]) if re.match(r"[A-Z]\w+$", s[0]) else None
        if known is None:
            return None
        given = dict(zip(known[0], args)) if len(args) == len(known[0]) else {}
        return [substitute(p, given) for p in known[1]], substitute(known[2], given)
    params, ret = JAVA_FUNCTIONAL[s[0]]
    return params(args), ret(args)


def _go_params(inner: str) -> list[str]:
    """func(a, b int, c string) -> [int, int, string]; func(int, string) -> [int, string]."""
    items = top_args(inner)
    if not any(" " in i.strip() for i in items):
        return items
    out, pending = [], 0
    for it in items:
        it = it.strip()
        if " " in it:
            ty = it.split(" ", 1)[1].strip()
            out += [ty] * (pending + 1)
            pending = 0
        else:
            pending += 1
    return out + ["any"] * pending


def delegate_params(text: str | None) -> list[str] | None:
    """The parameter types a function type passes to its lambda: Func<A, B, R> -> [A, B], Action<A> -> [A],
    Callable[[A], R] -> [A], (a: A) => R -> [A], Fn(A) -> R -> [A], func(a A) R -> [A]."""
    t = _plain_fn(clean(text)) or ""
    s = split(t)
    if s and s[0] in ("Box", "Rc", "Arc") and s[1]:
        t = clean(s[1][0]) or ""
    t = re.sub(r"^(dyn|impl)\s+", "", t)
    m = re.match(r"^(?:System\.)?(Func|Action)\s*(?:<(.*)>)?$", t)
    if m:
        args = top_args(m.group(2)) if m.group(2) else []
        return args[:-1] if m.group(1) == "Func" else args
    m = re.match(r"^(?:typing\.|collections\.abc\.)?Callable\[\s*\[(.*?)\]\s*,", t)
    if m:
        return top_args(m.group(1))
    m = re.match(r"^\((.*?)\)\s*=>", t)
    if m:
        out = []
        for a in top_args(m.group(1)):
            _, _, ty = a.partition(":")
            out.append(clean(ty) or "any")
        return out
    m = re.match(r"^(?:Fn|FnMut|FnOnce|fn)\s*\((.*?)\)", t)
    if m:
        return top_args(m.group(1))
    m = re.match(r"^func\s*\((.*?)\)", t)
    if m:
        return _go_params(m.group(1))
    j = _java_functional(t)
    return j[0] if j else None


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


# Per type argument: o (out: a Derived fits where a Base is wanted), i (in: the reverse), n (exactly the same).
VARIANCE = {
    "csharp": {"IEnumerable": "o", "IEnumerator": "o", "IAsyncEnumerable": "o", "IAsyncEnumerator": "o",
               "IReadOnlyList": "o", "IReadOnlyCollection": "o", "IQueryable": "o", "IOrderedEnumerable": "o",
               "IObservable": "o", "IGrouping": "oo", "IComparer": "i", "IEqualityComparer": "i", "IComparable": "i",
               "IObserver": "i", "IProgress": "i", "Predicate": "i", "Comparison": "i", "Converter": "io",
               "List": "n", "IList": "n", "ICollection": "n", "Dictionary": "nn", "IDictionary": "nn",
               "IReadOnlyDictionary": "no", "HashSet": "n", "ISet": "n", "Queue": "n", "Stack": "n", "Task": "n",
               "ValueTask": "n", "Span": "n", "Memory": "n", "ReadOnlySpan": "n", "ImmutableArray": "n",
               "ImmutableList": "n", "Lazy": "n", "Nullable": "n", "KeyValuePair": "nn"},
    "python": {"list": "n", "List": "n", "dict": "nn", "Dict": "nn", "set": "n", "Set": "n", "MutableSequence": "n",
               "MutableMapping": "nn", "MutableSet": "n", "deque": "n", "Deque": "n", "DefaultDict": "nn",
               "defaultdict": "nn", "OrderedDict": "nn", "Sequence": "o", "Iterable": "o", "Iterator": "o",
               "Collection": "o", "AbstractSet": "o", "frozenset": "o", "FrozenSet": "o", "Reversible": "o",
               "Container": "o", "Mapping": "no", "Awaitable": "o", "AsyncIterable": "o", "AsyncIterator": "o",
               "type": "o", "Type": "o"},
}
# Library collections and the interfaces they implement, with the same type arguments.
LIB_BASES = {
    "csharp": {"List": {"IList", "ICollection", "IEnumerable", "IReadOnlyList", "IReadOnlyCollection"},
               "HashSet": {"ISet", "ICollection", "IEnumerable", "IReadOnlyCollection", "IReadOnlySet"},
               "Dictionary": {"IDictionary", "IReadOnlyDictionary"}, "ImmutableArray": {"IEnumerable", "IReadOnlyList"},
               "IList": {"ICollection", "IEnumerable"}, "ICollection": {"IEnumerable"},
               "IReadOnlyList": {"IReadOnlyCollection", "IEnumerable"}, "IReadOnlyCollection": {"IEnumerable"},
               "Queue": {"IEnumerable", "IReadOnlyCollection"}, "Stack": {"IEnumerable", "IReadOnlyCollection"}},
    "java": {"ArrayList": {"List", "Collection", "Iterable", "AbstractList"}, "LinkedList": {"List", "Deque", "Collection", "Iterable"},
             "List": {"Collection", "Iterable"}, "Set": {"Collection", "Iterable"}, "HashSet": {"Set", "Collection", "Iterable"},
             "TreeSet": {"SortedSet", "NavigableSet", "Set", "Collection", "Iterable"}, "Collection": {"Iterable"},
             "HashMap": {"Map"}, "TreeMap": {"Map", "SortedMap", "NavigableMap"}, "LinkedHashMap": {"Map", "HashMap"}},
    "python": {"list": {"Sequence", "MutableSequence", "Iterable", "Collection", "Reversible", "List"},
               "List": {"Sequence", "MutableSequence", "Iterable", "Collection", "list"},
               "tuple": {"Sequence", "Iterable", "Collection"}, "dict": {"Mapping", "MutableMapping", "Dict"},
               "Dict": {"Mapping", "MutableMapping", "dict"}, "set": {"AbstractSet", "MutableSet", "Iterable", "Collection", "Set"},
               "frozenset": {"AbstractSet", "Iterable", "Collection"}, "Sequence": {"Iterable", "Collection", "Reversible"},
               "MutableSequence": {"Sequence", "Iterable", "Collection"}, "Mapping": {"Collection", "Iterable"}},
}


@dataclass
class Ctx:
    """What a compatibility check needs to know about the repo and the method being called."""
    lang: str
    classes: set = field(default_factory=set)  # class names defined in the repo (this language)
    ancestors: Callable[[str], set] = lambda t: set()
    tparams: dict = field(default_factory=dict)  # the method's and its class's type parameters -> bound text
    alias: Callable[[str], str | None] = lambda t: None  # a named function type -> its text
    variance: Callable[[str], str | None] = lambda t: None  # a repo class's declared variance: "o", "in", ...
    sources: Callable[[str], set] = lambda t: set()  # C# implicit operators: class -> types that convert to it
    solo: dict = field(default_factory=dict)  # parameter name -> type parameters only that argument can fill in

    @property
    def nominal(self) -> bool:
        # TypeScript and Go check shapes, not names, and Rust converts with traits: a different class
        # name there is not proof of a mismatch.
        return self.lang in ("java", "csharp", "python")

    def bare(self) -> "Ctx":
        """The same repo knowledge, without the called method's type parameters (for checking bounds)."""
        return Ctx(self.lang, self.classes, self.ancestors, {}, self.alias, self.variance, self.sources)

    def expand(self, text: str) -> str:
        name = (split(text) or ("", []))[0]
        return self.alias(name) or text if name else text


def _is_null(t: str) -> bool:
    return t in NULLS


def _variances(outer: str, n: int, ctx: Ctx) -> list[str | None]:
    """How each type argument of `outer` may differ: o, i, n (see VARIANCE), or None when unknown."""
    lang = _FAMILY.get(ctx.lang, ctx.lang)
    if outer in ("Func", "Callable") and lang in ("csharp", "python"):
        return ["i"] * (n - 1) + ["o"] if n else []
    if outer == "Expression" and lang == "csharp":
        return ["o"]
    if outer == "Action" and lang == "csharp":
        return ["i"] * n
    if outer in ("tuple", "Tuple") and lang == "python":
        return ["o"] * n
    declared = ctx.variance(f"{outer}`{n}" if lang == "csharp" else outer) or ctx.variance(outer)
    if declared:
        return list(declared)[:n] + [None] * (n - len(declared))
    if lang == "java":
        return ["n"] * n  # Java generics never vary; wildcards say how a parameter may
    table = VARIANCE.get(lang, {}).get(outer)
    if table:
        return (list(table) + [table[-1]] * n)[:n]
    if (outer in ctx.classes or f"{outer}`{n}" in ctx.classes) and lang in ("csharp", "python"):
        return ["n"] * n  # a repo class that declares no variance
    return [None] * n


def _same(a: str, b: str) -> bool:
    sa, sb = split(a), split(b)
    if sa is None or sb is None:
        return clean(a) == clean(b)
    return sa[0] == sb[0] and len(sa[1]) == len(sb[1]) and all(_same(x, y) for x, y in zip(sa[1], sb[1]))


def _arg_verdict(a: str, p: str, v: str | None, ctx: Ctx, depth: int) -> bool | None:
    """One type argument: a (the argument's) against p (the parameter's), with variance v."""
    p = clean(p) or ""
    if p in ctx.tparams:
        bound = ctx.tparams[p]
        if bound:
            r = compat_type(a, bound, ctx.bare(), depth + 1)
            return False if r is False else True
        return True
    if p == "?":
        return True
    m = re.match(r"^\?\s+(extends|super)\s+(.+)$", p)
    if m:  # Java wildcards
        return compat_type(a, m.group(2), ctx, depth + 1) if m.group(1) == "extends" else \
            compat_type(m.group(2), a, ctx, depth + 1)
    if _same(a, p):
        return True
    if v == "o":
        return compat_type(a, p, ctx, depth + 1)
    if v == "i":
        return compat_type(p, a, ctx, depth + 1)
    if v == "n":
        r = compat_type(a, p, ctx, depth + 1)
        if r is True and ctx.nominal:
            return False  # List<Derived> is not a List<Base>
        return r
    return None


# What a C# string or number is besides itself; no conversion leads to any other interface, nor to these classes.
BASIC_IS = {"IEnumerable", "IComparable", "IConvertible", "ICloneable", "IEquatable", "IFormattable", "ISpanFormattable",
            "IParsable", "ISpanParsable", "INumber", "IUtf8SpanFormattable"}
# What a C# array of T converts to, for the same T.
ARRAY_IS = {"IEnumerable", "ICollection", "IList", "IReadOnlyList", "IReadOnlyCollection", "Span", "ReadOnlySpan", "Memory",
            "ReadOnlyMemory"}
# Interfaces and classes that values have without saying so: enums, structs, records.
EVERY_VALUE_IS = {"IEquatable", "IComparable", "IConvertible", "IFormattable", "ISpanFormattable", "Enum", "ValueType", "object",
                  "Object", "dynamic", "Comparable", "Serializable", "Record", "Constable"}
NOT_BASIC = {"Func", "Action", "Predicate", "Expression", "CancellationToken", "TimeSpan", "DateTime", "DateTimeOffset", "Guid",
             "Type", "Encoding", "CultureInfo", "Task", "ValueTask", "List", "Dictionary", "HashSet", "Stream", "Uri",
             "StringBuilder", "TextWriter", "TextReader", "TimeProvider", "Random", "Assembly", "MethodInfo", "Delegate"}


def _never_basic(t: str) -> bool:
    return t in NOT_BASIC or t.endswith("Exception") or bool(re.match(r"^I[A-Z][a-z]", t)) and t not in BASIC_IS


def compat_type(arg: str | None, param: str | None, ctx: Ctx, depth: int = 0) -> bool | None:
    """Can a value of type `arg` go into a parameter of type `param`? True, False, or None when the text
    cannot tell (unbounded generics, types from outside the repo, structural languages)."""
    a, p = clean(arg), clean(param)
    if not a or not p or depth > 5:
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
        if bound and depth < 4:
            v = compat_type(a, bound, ctx.bare(), depth + 1)
            return False if v is False else None
        return None
    # A C# implicit operator turns the argument into the parameter's type.
    an = f"{ao}`{len(aargs)}" if ctx.lang == "csharp" and aargs else ao
    pn0 = f"{po}`{len(pargs)}" if ctx.lang == "csharp" and pargs else po
    for source in ctx.sources(pn0) | ctx.sources(po):
        if _same(source, a) or (depth < 3 and compat_type(a, source, ctx.bare(), depth + 2) is True):
            return True
    if po in NULLABLE and len(pargs) == 1 and ctx.lang in ("python", "csharp", "typescript", "tsx"):
        return compat_type(a, pargs[0], ctx, depth + 1) if ao != po else \
            compat_type(aargs[0] if aargs else None, pargs[0], ctx, depth + 1)
    pfam, afam = family(po), family(ao)
    if pfam or afam:
        if pfam and afam:
            if ctx.lang == "python" and afam == "bool" and pfam == "number":
                return True
            return pfam == afam
        other = po if afam else ao
        if ctx.lang == "csharp" and _never_basic(other):
            return False
        return False if other in ctx.classes and not pargs and not aargs else None
    if po == "[]" and ao == "[]" and pargs and aargs:  # arrays: covariant in C# and Java, not in Go or Rust
        v = {"csharp": "o", "java": "o", "go": "n", "rust": "n"}.get(ctx.lang)
        return _arg_verdict(aargs[0], pargs[0], v, ctx, depth)
    if ao == "[]" and aargs and ctx.lang == "csharp" and len(pargs) == 1 and po in ARRAY_IS:
        return _arg_verdict(aargs[0], pargs[0], "o", ctx, depth)
    if po in ("[]", "map", "func", "()") or ao in ("[]", "map", "func", "()"):
        return None
    if po == ao:
        if len(pargs) != len(aargs):
            if ctx.lang == "csharp" and po in ("ValueTask", "Task") and (bool(pargs) != bool(aargs)):
                # Task<T> is a Task, but a bare Task is not a Task<T>; ValueTask and ValueTask<T> are unrelated.
                return True if po == "Task" and aargs and not pargs else False
            if (not pargs or not aargs) and not (ctx.lang == "csharp" and po == "Action"):
                return None  # a raw List takes any List
            return False if ctx.lang == "csharp" and (po in ctx.classes or po in ("Func", "Action")) else None
        if not pargs:
            return True
        verdicts = [_arg_verdict(x, y, v, ctx, depth) for x, y, v in zip(aargs, pargs, _variances(po, len(pargs), ctx))]
        if False in verdicts:
            return False
        return None if None in verdicts else True
    if ctx.lang == "csharp":  # Expression<Action<T>> is no Expression<Action>, and a repo class is neither
        fn = ("Func", "Action", "Expression")
        if ao in fn and po in fn:
            return False
        if ao not in (*fn, "Delegate", "MulticastDelegate", "LambdaExpression") and po not in ("Delegate",) and an not in ctx.classes \
                and (po in fn or delegate_params(ctx.alias(po) or "") is not None) and not ctx.alias(ao):
            return False  # an Exception is no Func<string>
        if ao.endswith("Exception") and re.match(r"^I[A-Z][a-z]", po) and po != "ISerializable" and an not in ctx.classes:
            return False
        if ao in fn and (pn0 in ctx.classes or po in ctx.classes) or po in fn and (an in ctx.classes or ao in ctx.classes):
            return False
    # Different outer names: a base class, or a library collection's interface (List<T> is an IEnumerable<T>).
    pn = f"{po}`{len(pargs)}" if ctx.lang == "csharp" and pargs else po
    anc = ctx.ancestors(an) | ctx.ancestors(ao)
    if pn in anc or (po in anc and ctx.lang != "csharp"):  # C#: IRequest is not IRequest<T>
        return True
    lib = LIB_BASES.get(_FAMILY.get(ctx.lang, ""), {}).get(ao, set())
    if po in lib and len(pargs) == len(aargs):
        return compat_type(f"{po}<{', '.join(aargs)}>", p, ctx, depth + 1) if pargs else True
    a_cls = an in ctx.classes or ao in ctx.classes
    p_cls = pn in ctx.classes or po in ctx.classes
    if a_cls and not p_cls and ctx.lang in ("csharp", "java") and po not in EVERY_VALUE_IS and all(x in ctx.classes for x in anc):
        return False  # a class of the repo that extends nothing of a library is no IEnumerable<T>
    if a_cls and p_cls and ctx.nominal:
        if "Protocol" in ctx.ancestors(po) or "Protocol" in ctx.ancestors(pn):
            return None  # structural in Python too
        return False
    return None


def compat_lit(kind: str, param: str | None, ctx: Ctx, sub: str | None = None) -> bool | None:
    """A literal (text, number, bool, null) for a parameter of this type. `sub` is "float" for 1.5,
    which an integer parameter does not take."""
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
            vs = [compat_lit(kind, m, ctx, sub) for m in pu if not _is_null(m)]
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
            v = compat_lit(kind, bound, ctx.bare(), sub)
            return False if v is False else None
        return None
    if po in NULLABLE and len(pargs) == 1:
        return compat_lit(kind, pargs[0], ctx, sub)
    pfam = family(po)
    if pfam:
        if kind == "number" and sub == "float" and po in INT_T and ctx.lang in ("csharp", "java", "rust", "go", "python"):
            return False  # 1.5 does not go into an int without a cast
        return kind == pfam or (ctx.lang == "python" and kind == "bool" and pfam == "number")
    if po in ctx.tparams or po in ANY_T:
        return None
    srcs = ctx.sources(po)
    if any(family(type_name(x, None, ctx.lang)) == kind for x in srcs):
        return True  # implicit operator Money(decimal d) takes a number
    if ctx.lang == "csharp" and _never_basic(po):
        return False
    return False if (po in ctx.classes and not pargs) else None


def compat_lambda(n_params: int, gives_value, param: str | None, ctx: Ctx, ret: str | None = None,
                  is_async: bool = False, solo: set | None = None, acts: bool = False) -> bool | None:
    """A lambda with n parameters for a function-typed parameter. `gives_value` is what it hands back
    (True, False for a bare Task, "void", "default" for only `return default`, or None); `ret` the type of
    what it returns, when known."""
    p = clean(param)
    if not p:
        return None
    pu = union(p)
    if pu and len(pu) > 1:
        vs = [compat_lambda(n_params, gives_value, m, ctx, ret, is_async, solo, acts) for m in pu if not _is_null(m)]
        if True in vs:
            return True
        return False if vs and all(v is False for v in vs) else None
    p = ctx.expand(p)
    n = delegate_arity(p)
    if n is not None and n != n_params:
        return False
    if ctx.lang == "java":
        # A block lambda that returns a value is never void-compatible, one with no return never gives a value.
        wants = delegate_gives_value(p)
        if gives_value in (True, "void") and not (acts and gives_value is True) and wants is not None and (gives_value is True) != (wants is True):
            return False
        return True if n is not None else None
    if ctx.lang != "csharp":
        return True if n is not None else None
    if n is None and type_name(p, None, ctx.lang) in ctx.classes:
        return False  # AddMediatR(cfg => …) is not AddMediatR(MediatRServiceConfiguration)
    wants = delegate_gives_value(p)
    dret = delegate_return(p)
    if gives_value == "default":
        # `return default` gives the compiler nothing to infer TResult from: Func<…, ValueTask<TResult>>
        # with a TResult of the method's own cannot take it.
        if dret and mentions(dret, solo or set()):
            return False
        gives_value = None
    if ret and dret and wants is not None:
        want = dret
        if is_async:  # an async lambda returning X is a Task<X>
            sw = split(dret)
            want = sw[1][0] if sw and sw[0] in ("Task", "ValueTask") and sw[1] else ("void" if sw and sw[0] in ("Task", "ValueTask") else dret)
        if want == "void":
            return None if acts else False  # x => x.Save() can be an Action, but a Func goes first
        v = compat_type(ret, want, ctx)
        if v is False:
            return False
        if v is True:
            return True
    if gives_value is not None and wants is not None and gives_value != wants:
        open_result = dret in ctx.tparams  # Func<…, TResult>: TResult could be a Task too
        async_for_action = gives_value is False and wants == "void"  # async void: allowed, never preferred
        if acts and wants == "void":
            return None
        if gives_value == "void" and not is_async:
            return False  # { Save(); } gives nothing for any Func
        if not open_result and not async_for_action:
            return False
        if async_for_action:
            return None
    return True if n is not None else None
