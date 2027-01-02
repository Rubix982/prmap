"""The records prmap passes around: a definition (Def), the calls inside it (Call), its parameters (Param)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(eq=False)
class Call:
    name: str
    kind: str  # bare | self | other | ctor | ref
    hint: str | None  # receiver / qualifier text, e.g. "Foo" in Foo.bar() or Foo::bar()
    line: int  # 1-based
    args: int | None = None  # positional arguments passed; None when unknown (spreads, *args)
    kwargs: tuple = ()  # names of keyword / named arguments
    receiver: str | None = None  # `other` in other.f(); None for chains like a.b().f()
    typed_receiver: bool = False  # the receiver's type was read from a declaration
    recv_expr: tuple | None = None  # what the receiver is, to be typed later (see Extractor._bind)
    recv_type: str | None = None  # the receiver's type as written, generics kept: Box<Repo>
    arg_info: list = field(default_factory=list)  # per positional argument, see describe_arg()
    type_args: list = field(default_factory=list)  # Get<Repo>(), get::<Repo>(): explicit type arguments
    plain: bool = False  # called by its bare name, f() or Method(), with no receiver
    callee: tuple | None = None  # f() where f is a local or parameter: what f is (see Extractor._bind)
    value: str | None = None  # names used as values: "arg" (passed, or put in a collection),
    #                           "applied" (a decorator), "store" (x.name = …) or "read" (anywhere else)


@dataclass
class Param:
    name: str
    kind: str  # req | opt | var (*args, ...rest, params) | kwreq | kwopt (keyword-only) | kwvar (**kwargs)
    type_text: str | None = None  # as written: "int", "Func<CancellationToken, ValueTask>", "&mut Self"


@dataclass
class Def:
    path: str
    lang: str
    family: str
    name: str
    container: str | None  # enclosing class / impl / receiver type
    qual: str  # Container.name or name
    kind: str  # function | method | constructor | module
    start: int  # 1-based, inclusive
    end: int
    text: str
    signature: str
    calls: list[Call] = field(default_factory=list)
    call_code: dict[int, str] = field(default_factory=dict)  # line -> code, for top-level calls
    params: list[Param] | None = None  # None when unknown
    typed: bool = True  # do wrong argument counts fail? (not in plain JavaScript)
    private: bool = False  # `private`: callable only from its own class (Java, C#, TypeScript)
    crate_only: bool = False  # Rust without `pub`: callable only inside its own crate
    returns: str | None = None  # the type it returns as written (ValueTask<TResult>), declared or plainly built
    bases: set = field(default_factory=set)  # the container's base classes and interfaces
    tparams: dict = field(default_factory=dict)  # its own type parameters -> their bound (T extends Base)
    ctparams: list = field(default_factory=list)  # its class's type parameters, in order (Box<T>: [T])
    this_type: str | None = None  # C# extension methods: the type of the `this` parameter
    var_types: dict = field(default_factory=dict)  # parameters and locals with a written type
    modifiers: set = field(default_factory=set)  # static, abstract, virtual, override, ... as written
    gives: list = field(default_factory=list)  # JavaScript, no return type written: what each `return x` gives, see Typer
    ret_text: str | None = None  # the return type exactly as declared, void and Task included
    locals: set = field(default_factory=set)  # every name bound inside it: f() then calls the local, not a def
    has_body: bool = True  # False for an interface or abstract method declared without code
    marks: list = field(default_factory=list)  # annotations, attributes, decorators as written: @GetMapping("/x")
    class_marks: list = field(default_factory=list)  # the same on its class: @RequestMapping("/api")
    scope: int | None = None  # JavaScript, Rust: the block it is declared in (see Extractor._binding)
    within: list = field(default_factory=list)  # Java: the classes around it, the outermost first, by their marked names
    in_object: bool = False  # JavaScript: a function in an object literal, which may be looked up by its key
    getset: str | None = None  # JavaScript `get size()`, `set size(n)`: "get" or "set"

    def code_at(self, line: int) -> str:
        """The source line a call sits on, trimmed."""
        if self.kind == "module":
            text = self.call_code.get(line, "")
        else:
            lines = self.__dict__.get("_lines")
            if lines is None:  # asked once per call: a method of thousands of lines is split once
                lines = self.__dict__["_lines"] = self.text.split("\n")
            i = line - self.start
            text = lines[i] if 0 <= i < len(lines) else ""
        text = text.strip()
        return text if len(text) <= 160 else text[:159] + "…"

    @property
    def accessor(self) -> str | None:
        """"get" or "set" for a property, whose code runs when the attribute is read or written. A C# property
        is one definition with both; it counts as "get"."""
        if self.getset or self.kind == "property":
            return self.getset or "get"
        for m in self.marks:
            if re.match(r"@([\w.]*\.)?(cached_)?property\b|@[\w.]+\.getter$", m):
                return "get"
            if m.endswith(".setter"):
                return "set"
        return None

    @property
    def key(self) -> str:
        return f"{self.path}::{self.qual}"
