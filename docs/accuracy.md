# How accurate the lines are

prmap matches a call to a definition using, in order: the caller's imports,
the type of the receiver, and finally the name. The receiver's type can come
from:

- a declaration: `IRepo repo`, `other: Self`, `s *Server`, `const app = new Hono()`
- a field: `self.repo = Repo()`, or `self.app = app` where `app: Flask`
- what a call returns: `get_repo().save()`, `Router::new().nest()`,
  `repo = get_repo(); repo.save()`
- a static property or constant: `Pipe.Empty`, declared `static Pipe Empty`.
  A library type's `CancellationToken.None` and `TimeSpan.Zero` count as that type.
- a module-level variable, in the same file, an imported one, or one from the
  same Go package: `LIMITER = RateLimiter()`
- a loop over a typed collection: `for c in self.conns`, `for (const c of conns)`,
  `for _, c := range conns`, `foreach (var c in conns)`
- calling a function-typed value: `factory()` where `factory: Callable[[], Repo]`,
  `Func<Repo>`, or a named delegate type
- a lambda's parameter, from the parameter it is passed to. In Polly's
  `Component.ExecuteCore((context, state) => state(context), context, callback)`,
  `state` is whatever `callback` is. A library collection method's lambda
  (`repos.forEach(r => …)`, `items.Select(x => …)`) gets one item of the collection.
- a few library members and calls that come up all the time:
  `cts.Token`, `Task.Delay(…)`, `client.GetAsync(…)`, static factories like
  `TimeSpan.FromSeconds(1)` and `Duration::from_secs(1)`, and generics that
  hand back their type argument (`sp.GetRequiredService<IRepo>()`)
- a generic return filled in from the call. That covers an explicit type
  argument (`Resolve<Repo>()`), a class argument (`get(Repo)`,
  `make(Repo.class)`), the receiver's type arguments (`Box<Repo>.get()`), and
  C# extension methods (`static TB AddTimeout<TB>(this TB b)`, so
  `new Builder().AddTimeout(5).Build()` stays a builder)

A method the receiver's class inherits counts as its own, and so do a Go
struct's embedded structs. A call to an interface or base method also links,
dashed and marked "through IRepo.Save", to the overrides it may land in at run
time: in implementing classes, and in subclasses (in C#, only `override`
methods; same-named classes in twin packages only to their own twin). So a
changed implementation shows who reaches it. A call to a parameter or local (`callback()`) is
not a call to some function elsewhere with that name. When two classes of the
same name live in different places (httpx's sync and async twins) and the
type doesn't say which, the line stays dashed.

Among overloads, prmap picks by the number of arguments, then by their types.
For literals, typed values and `new X()` it compares the types, generics
included: `new ValueTask<int>(…)` takes the generic overload. For lambdas it
compares the parameter count, and in C# what the lambda gives back: it types
what the lambda returns (`ct => GetMemberAsync(ct)` gives a `ValueTask<Member>`)
and knows that an async lambda awaiting a bare Task gives nothing. A method
passed by name (`ExecuteAsync(DoSomething)`) counts as its delegate type.
C# cannot infer a type parameter from `null`, `default` or a lambda that only
throws, so an overload whose `TResult` only that argument could fill is ruled
out, as the compiler does. These are checked against `Func<…>`, `Action<…>`,
`Callable[…]`, `Fn(…)`, `(a) => b`, `func(…)` and named delegate types. prmap also rules out what the caller cannot reach:
`private` members of other classes, and Rust items without `pub` in another
crate.

The signature check uses the same comparison. Union types (`int | None`,
`Optional[X]`, `A | B`) fit if any member fits. A class's type parameters are
filled in from the receiver, so `Box<Store>.Put("text")` breaks. A method's
bounded type parameter takes only what its bound takes (`where R : Store`).
Unbounded type parameters say nothing. C# `implicit operator`s count as fitting
(`Charge(10)` where `Money` has `implicit operator Money(decimal)`), and `1.5`
does not fit an `int`. Generic arguments follow each language's variance: a
`List<Derived>` fits an `IEnumerable<Base>` (C#) or a `Sequence[Base]`
(Python) but not a `List<Base>`, and Java's `List<? extends Base>` takes it.
TypeScript and Go compare shapes, not names, so passing a different class is
not called a break there.

Accuracy was checked in three ways. All the PRs below were cloned and run by
`scripts/check_links.py`, and the call sites were read by hand.

**On the nine PRs the rules were built on** (hono #5693, cobra #2356, flask
#5928, httpx #3673, gson #3185, commons-lang #1927, axum #3981, Polly #3313,
MediatR #1192): every link that turned solid in a round was read, and all were
correct. That was 70 in the round before last and 40 in the last; earlier rounds
sampled 28 of 28, 30 of 30, 45 of 45 and 30 of 30. Solid lines went from 224 to
398, 425, 497 and now 537 over the rounds. Of the 24 dashed lines left, 23 are
calls through an interface, base class or enum that may land in that override,
labelled as such; one is a single correct link. The signature check said "fits"
for all 103 callers it checked on these merged PRs, which compile, so it raised
no false alarm there.

**On nine PRs picked afterwards** by a fixed rule and never used for tuning
(gin #4878, chi #1269, jackson-databind #6555, commons-io #952, clap #6569,
ripgrep #3630, starlette #3736, trpc #8274, serilog #2343): 29 sampled solid
lines, all correct. Fixes made since added 25 links there, each read, all
correct (79 links now: 76 solid, 3 dashed through a base class).

**Against each language's own "find references"** (`scripts/find_references.py`,
up to six changed methods per PR, picked at random, tests excluded): how many
of the callers the tool found prmap also found.

| | Built-on PRs | Fresh PRs |
|---|---|---|
| Go (gopls) | 1 of 1 | 5 of 5 |
| Rust (rust-analyzer) | 5 of 5 | 8 of 8 |
| C# (csharp-ls) | 46 of 46 | 11 of 11 |
| Python (jedi) | 12 of 13 | 1 of 1 |
| TypeScript (tsc) | 124 of 125 | 5 of 5 |
| Java (jdtls) | 63 of 78 | 30 of 95 |

The Python and TypeScript gaps are not calls: an attribute named in a tuple, and
a field assigned another field. The Java gaps are mostly not either: for a method
that overrides a library method (`equals`, `hashCode`, `java.io.Reader.read`),
jdtls counts every call of that method on any type in the hierarchy, including
`Object`-typed values and other `Reader` classes that cannot reach the changed
one (65 of the 95 on the fresh PRs), and other enum constants' overrides; one
is a documentation link. prmap also found callers the tools missed: 37 hono
adapter tests that import the package by name (the TypeScript compiler needs
`node_modules` to follow that) and two flask tests jedi could not type. The
comparison found real gaps too, now fixed: test callbacks did not see their
describe block's variables, top-level code was not typed, `super` calls, Java
try-with-resources and enum constants, Polly's local helper functions, and Java
array creation (`new char[1]`).

These are a few hundred links from eighteen repositories. Treat a dashed line as
a lead to check, not a fact.
