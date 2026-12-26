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
- in Java, the JDK's own methods (`prmap/jdk.json.gz`, made by
  `scripts/java_refs/Jdk.java`), so `repos.stream().collect(groupingBy(Repo::name))`
  is a map of lists of `Repo`
- a generic return filled in from the call. That covers an explicit type
  argument (`Resolve<Repo>()`), a class argument (`get(Repo)`,
  `make(Repo.class)`), the receiver's type arguments (`Box<Repo>.get()`), and
  C# extension methods (`static TB AddTimeout<TB>(this TB b)`, so
  `new Builder().AddTimeout(5).Build()` stays a builder)

A function also counts as used where it is named without being called: passed
(`reg(s.handle)`, `.map(Repo::open)`), stored (`{"save": save}`, `Opts{Fn: run}`,
`s.next = run`, `Click += form.Save`), returned, given as a default, or applied as
a decorator. So do properties (Python, C#, JavaScript getters and setters), whose
code runs when they are read or set. Most names in a value position are ordinary
variables, so these link only on proof (the file or package, an import, the
receiver's known type), never on the name alone. They show as "used as a value",
except decorators and properties, which run on the spot and show as calls.

In JavaScript, TypeScript and Rust a bare name is looked up the way the compiler
does it: the innermost block that declares it, then the file, then the imports.
Imports are followed through re-exports, `tsconfig.json` paths, workspace packages
and crates, and renames (`import { Hono as HonoBase }`). In Rust a later `let` of
the same name takes over, `if let Some(x)` and `match` arms type what they bind,
and calls inside macros like `assert_eq!(…)` and `vec![…]` are read.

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
compares the parameter count, and in C# and Java what the lambda gives back: it types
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

## Go and Python: whole repositories

`scripts/measure_refs.py` treats every method in a repository as changed and
compares every link with a type checker: go/types for Go, Pyright for Python.
It was written in December 2026, after callbacks turned out to be missed in daily
use. The older checks below had missed that: they covered 6 callers in Go and 14
in Python.

Six repositories were used to write the rules (chi, cobra, gin, flask, httpx,
starlette). Five more were measured once unseen, then read for further bugs
(memos, caddy, requests, Django REST framework, celery). The four below were
picked after that and measured once, before and after the work:

| Repository | Calls found | Used as a value, found | Properties found | Solid links the checker has too |
|---|---|---|---|---|
| task (Go) | 2286 → 2300 of 2318 | 7 → 104 of 104 | | 100% → 99.8% |
| soft-serve (Go) | 2287 → 2300 of 2317 | 11 → 84 of 84 | | 98.5% → 99.7% |
| mitmproxy (Python) | 7381 → 7900 of 8336 | 42 → 355 of 366 | 0 → 1095 of 1310 | 98.1% → 99.2% |
| uvicorn (Python) | 1668 → 1674 of 1735 | 45 → 184 of 205 | 0 → 49 of 49 | 99.1% → 99.8% |

Over the four, functions used as values went from 105 of 759 found to 727, calls
from 13,622 of 14,706 to 14,174, and properties from 0 of 1,359 to 1,144. One
later fix (Go's `new`, channels and type switches, Python's `isinstance`), made
after a caddy PR lost a correct link, moved these by at most 4 points, all up.

The weakest repository is celery: 92% of calls and 91% of values, with much of
what is left going through mocks and objects made at run time.

How to read it:

- The checker names the interface method, not what runs, so links "through" an
  interface are left out of the last column.
- Pyright cannot type everything. A solid link it does not have is not always
  wrong: many of those read by hand were right.
- Of the dashed links that are not through an interface, the checkers confirm 556
  of 1,513 (37%) in these four. They are guesses by name.

The same work was run on 26 merged PRs. The 12 in Java, Rust, C# and TypeScript
did not change then. In Go and Python no correct link was lost, and five wrong ones in
mitmproxy went away: calls in production code that had pointed at a test's mock.

`tests/test_value_references.py` keeps one small case per pattern, including
names that must not link: a built-in, a library's type of the same name, a
closure's own parameter.

The table is as measured then. After the later work on TypeScript, C#, Rust and Java
the same four gave 14,185 of 14,706 calls.

## TypeScript, C# and Rust: whole repositories

The same script, against the TypeScript compiler, Roslyn (`scripts/cs_refs`) and
rust-analyzer. Eight repositories were used to write the rules (hono, trpc, Polly,
MediatR, serilog, ripgrep, axum, clap). The six below were picked after that,
before any was run, and measured before and after the work; their misses were not
read.

| Repository | Calls found | Used as a value, found | Properties found | Solid links the checker has too |
|---|---|---|---|---|
| excalidraw (TypeScript) | 21363 → 21541 of 22342 | 139 → 622 of 633 | 0 → 331 of 393 | 96.6% → 99.8% |
| nest (TypeScript) | 24230 → 25676 of 25849 | 185 → 501 of 516 | 10 → 534 of 651 | 97.0% → 99.9% |
| FluentValidation (C#) | 5276 → 5446 of 5633 | 1 → 9 of 12 | 25 → 679 of 706 | 97.3% → 98.3% |
| quartznet (C#) | 58561 → 69829 of 71659 | 306 → 448 of 460 | 277 → 8355 of 8990 | 99.0% → 99.4% |
| bat (Rust) | 794 → 1297 of 1351 | 0 → 10 of 11 | | 99.1% → 97.9% |
| just (Rust) | 11094 → 11392 of 11650 | 0 → 88 of 93 | | 99.2% → 99.9% |

Over the six, functions used as values went from 631 of 1,725 found to 1,678,
calls from 121,318 of 138,484 to 135,181, properties from 312 of 10,740 to 9,899,
and solid links the checker has too from 98.1% to 99.5%. In bat that last figure
fell by a point while more was found. Dashed guesses by name fell from 20,293 to
8,928, and the checkers confirm 54% of those left.

The six were measured twice after the work began: once after functions used as
values, and again at the end of December 2026, which is what the table shows.
quartznet's 86% of calls the first time is why C# overloads were worked on, but its
misses were not read.

Two more were measured the same way: Autofac (C#) finds 10,244 of 10,380 calls, and
h3 (TypeScript) 2,268 of 2,270. h3 agrees with the checker on only 84% of solid
links, so its disagreements were read. h3 writes each class twice, once as a type
and once as code; the checker names the type and prmap the code.

The C# numbers here were measured with version 0.24 of the C# grammar. Version 0.25
reads `x?.Run()` and `var (a, b) = …` as different trees; prmap handles both, and the
calls found in the eight C# repositories stay within 0.2 points.

Where it is weakest:

- axum, one of the eight: 93% of calls (2,273 of 2,444).
- Properties in TypeScript: 82% to 84% in excalidraw and nest.
- A name the checker could not resolve itself (a missing package, code for another
  platform) is left out of the count, so these figures say nothing about it.

On the 18 merged PRs below, 20 links appeared and three hono ones went away. The
three were wrong: a test's own `class Context` and another test's local `after`.

`tests/test_value_references_more.py` keeps one small case per pattern for these
languages.

## Java: whole repositories

The same script, against javac (`scripts/java_refs/JavaRefs.java`). The libraries come
from Maven Central; nothing in the repository is built or run. Five repositories were
used to write the rules (gson, commons-lang, commons-io, jackson-databind,
spring-petclinic). The three below were picked after that and measured once, before
and after; their misses were not read.

| Repository | Calls found | Used as a value, found | Solid links the checker has too | Dashed guesses |
|---|---|---|---|---|
| jsoup | 15925 → 16369 of 16380 | 24 → 42 of 42 | 99.2% → 99.98% | 2064 → 76 |
| mybatis-3 | 13749 → 14191 of 14214 | 49 → 76 of 76 | 99.6% → 99.99% | 2240 → 34 |
| failsafe | 3020 → 3389 of 3410 | 8 → 11 of 11 | 98.8% → 99.9% | 1547 → 65 |

What changed: classes that share a name (every `Builder`) are told apart by where the
name stands; overloads are picked in the order javac tries them; a lambda's parameters
are typed from where it is handed (`sort(comparing(i -> i.name()))`,
`handler = (r, c) -> …`); patterns, records and inherited generics are read; and the
JDK's methods say what they give back.

- All three are Maven libraries with their tests. No large application was measured
  apart from petclinic, which is small (all 260 of its calls are found).
- An enum constant with a body counts as a disagreement: for `Mode.FAST.cost()` prmap
  names FAST's own `cost`, javac the enum's.
- Where javac cannot see a class (protobuf's generated ones), which overload is called
  is left out of the count.

`tests/test_java.py` keeps one small case per pattern.

## Merged pull requests, per language

`scripts/rough_test.py` maps recently merged pull requests and lists what looks wrong: a changed method with no
callers although some line seems to call it, a file that seems to call it but is not on the map, a "BREAKS" on
code that was merged, a removed method "still called", a crash. Each is a suspicion to read, since a library
function of the same name looks the same to a text search.

In December 2026 it ran on 491 pull requests in three sets, three of which fell in two sets. Counted by the files they change (a pull request may
count for two languages):

| | Pull requests | Repositories |
|---|---|---|
| Python | 85 | 12 |
| Go | 77 | 9 |
| Rust | 75 | 8 |
| Java | 67 | 8 |
| TypeScript, JavaScript | 64 | 10 |
| C# | 61 | 7 |

- **First set, 148.** Eight false "BREAKS" on two of them. Its search for missed callers was broken on macOS, so
  it says nothing about those; it was run again after the fixes below.
- **Second set, 235, all but two unseen**, with 2,651 changed methods and 7,923 links. No crash. Two of them had a
  false "BREAKS" (uvicorn's click command, called as `main()`), and one a false "still called" (a method of
  click's that the standard library's base class also has). Of 138 missed-caller suspicions, most were
  library functions of the same name. Rust had the most real misses, about twenty methods; Python had
  eight, all from one call on a union type; TypeScript and Java had one each; none were found in Go and C#.
- **Third set, 111, all but one unseen**, run after fixing those, with 960 changed methods and 2,842 links. No
  crash, no false "BREAKS", no false "still called". Fifty suspicions, with real misses in seven of the pull
  requests, five in Rust and two in Go. Those are fixed too, so no set is left that these fixes have not seen.

48 links drawn at random from the second set (12 each in Rust, C#, Java and TypeScript) were read by hand: 47
right, and one dashed guess that named the wrong overload of `read`.

What the misses had in common: a type reached through a conversion's bound (`impl Into<Repo>`), a derive
(`Opts::parse()`), a `match`, a type alias or a union; a base class calling what only its subclasses write; a
trait from a library; code a macro writes; one function per platform; and a type the code never says. For the
last, a method with no callers now says how many calls to a method of its name could not be told apart, and where.

Whole-repository figures after this work, calls found: ripgrep 97.3%, clap 97.8%, axum 93.6%, just 97.9%, bat
98.3%, uvicorn 98.6%, Django REST framework 97.5%, caddy 99.0%. bat's mistakes were read this time and one fix
came from them, so it no longer counts as a repository the rules have not seen. The tables above are as measured
before.

## All six languages: the PR checks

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
