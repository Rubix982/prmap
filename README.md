# prmap

An interactive map of a pull request, drawn at the level of methods.

Every method the PR adds, changes or removes is a box. Boxes sit inside their
component (folder), and lines show who calls whom. Methods outside the PR that
call into the changed code appear as dashed boxes, so you can see who is
affected. Select a box to see its callers, what it calls, and the diff of
that one method.

The side panel starts with a short list of things worth checking:

- a removed method that something still calls
- a changed signature whose callers were not touched by the PR
- changed methods with many callers outside the PR
- new methods nothing calls yet

Reads Python, JavaScript, TypeScript (including TSX/JSX), Go, Java, Rust and C#.
Each has been run on real pull requests and its call links checked by hand
(see "How accurate the lines are").

## Setup (once)

You need Python 3.10 or newer and git. For PR links and PR numbers you also
need the [GitHub CLI](https://cli.github.com) (`gh`), logged in with `gh auth login`.

```bash
git clone https://github.com/Rubix982/prmap.git
cd prmap
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt       # the exact versions prmap was tested with
pip install -e . --no-deps
```

To use it from any folder without activating the environment, put
`.venv/bin/prmap` on your `PATH`, or add an alias to your shell's startup file:

```bash
alias prmap=/path/to/prmap/.venv/bin/prmap
```

## What it reads and talks to

prmap runs on your machine. It asks GitHub about the pull request, reads the
code from git without checking anything out, and writes one HTML file. The
page it writes fetches nothing except its fonts.

```mermaid
---
title: System context diagram for prmap
config:
  flowchart:
    wrappingWidth: 260
---
flowchart TB
  dev(["<b>Developer</b><br/>[Person]<br/>Runs prmap on a pull request"]):::person
  prmap["<b>prmap</b><br/>[Software system]<br/>Maps the methods a PR touches and who calls them"]:::system
  gh["<b>GitHub</b><br/>[External system]<br/>Holds the pull request and its commits"]:::external
  git["<b>Git repository</b><br/>[External system]<br/>Your clone, or prmap's cached clone"]:::external
  page["<b>Map page</b><br/>[File: one HTML page]<br/>The map, with the code of every changed method"]:::system
  reviewer(["<b>Reviewer</b><br/>[Person]<br/>Reads the map in a browser"]):::person
  fonts["<b>Google Fonts</b><br/>[External system]<br/>Serves the page's two typefaces"]:::external
  dev -->|"runs it with a PR link, a PR number or two branches"| prmap
  prmap -->|"asks for the PR's title and branches, and fetches its commits"| gh
  prmap -->|"reads files at the two commits, without a checkout"| git
  prmap -->|"writes the map, with the diff of each changed method"| page
  reviewer -->|"opens it in a browser"| page
  page -->|"loads fonts, and nothing else"| fonts
  subgraph key[Key]
    k1(["Person"]):::person
    k2["prmap and what it makes"]:::system
    k3["System outside prmap's control"]:::external
  end
  fonts ~~~ key
  style key fill:#ffffff,stroke:#aaaaaa,stroke-dasharray:4 3
  classDef person fill:#08427b,color:#fff,stroke:#052e56
  classDef system fill:#1168bd,color:#fff,stroke:#0b4884
  classDef external fill:#8a8a8a,color:#fff,stroke:#5c5c5c
```
*Figure 1. Only prmap talks to GitHub; the page it writes holds the PR's code and loads nothing but fonts.*

Because the page contains the code of every changed method, share it only
with people who may see the repository.

## Use

```bash
prmap https://github.com/owner/repo/pull/123   # any GitHub PR
prmap 123                                      # PR #123 of the repo you're in
prmap                                          # your current branch vs the default branch
prmap --base main --head my-branch             # any two refs in a local repo
```

It writes `prmap-….html` in the current folder and opens it in your browser.
The page is one self-contained file, so you can send it to someone.

Options: `-o FILE` to choose the output, `--no-open`, `--depth N` to choose how
many folder levels make a component (default picks one automatically),
`--max-callers N` for how many outside callers to draw per method (default 12;
the rest are listed in the side panel), `--json` to also save the analysis.

**PR mode needs the GitHub CLI** (`gh`, logged in). For a PR from a repo you
haven't cloned, prmap makes a blobless clone in `~/.cache/prmap/`, which it
keeps so the next run is quick; `prmap --clear-cache` deletes it. In a repo you
have cloned, it fetches the PR into `refs/prmap/…` for the run, removes those
refs afterwards, and never touches your branches or working tree. A GitHub
question that gets no answer in a minute, or a clone or fetch that takes more
than 15 minutes, stops with a message instead of hanging.

## On the page

- **Select a box** to see who calls it, with the calling line itself
  (`order = service.create_order(cart, None)`), what it calls, and its diff,
  coloured by the same parser prmap uses to read the code.
- **What breaks**: a removed method lists every line that still calls it,
  right above its removed code. A changed signature checks each caller
  against the new parameters: "fits the new signature", or why not
  ("doesn't fit: leaves out price").
- **List view** (`L`, or Map / List in the bar): every method in a table you
  can sort by kind, name, component, size of change, callers, or callers
  outside the PR. Filters and search apply to it too.
- **Mini-map**: when the map is bigger than the window, a small overview
  above the zoom controls; click or drag it to move around.
- **Show only its neighbours** (`F`): the map shrinks to the selected method,
  its callers (three levels up) and what it calls. Selecting another box in
  this view moves the view to that box, so you can walk up the call chain.
- **Zoom** with `−` `+` and Fit (`0`), or Ctrl/⌘ + scroll, or a pinch.
- **Copy review notes** puts the summary, the warnings and the changed
  methods on your clipboard as Markdown, ready to paste into the PR.
- **Theme** follows your system, or pick light or dark. The side panel can be
  dragged wider, and long diff lines can wrap.
- **Keys:** `/` find, `F` neighbours, `L` map or list, `−` `+` `0` zoom, `Esc` back.

What the boxes and lines mean:

- `+` new, `~` changed, `−` removed, dashed box: unchanged code outside the PR
  that calls something the PR changed.
- Columns run from callers (left) to what they call (right).
- Solid line: a call prmap is sure about. Dashed: a probable call. Either the
  receiver's type is unknown (`x.save()`), the call fits two overloads equally,
  or it goes through an interface or base class and may land in this override
  (the side panel says "through IRepo.Save").
- Hover or select a box: blue lines are its callers (faint blue, their callers),
  dark lines are what it calls.
- The chips at the top filter by kind. Tests are hidden at first when there are
  more than 12 of them.
- `Esc` goes back to the overview. A selected box's link (`…html#b12`) reopens it.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

They cover what prmap reports for the demo PR, one test for each bug found on
real PRs, each language's extractor, a check of the per-method diff on many
generated inputs, and the page in headless Chromium: it draws, responds to
clicks, and shows hostile PR text without running it. The browser tests skip
if no Chromium is found; point `PRMAP_CHROME` at one to run them.

## Try it on the demo

```bash
python examples/make_demo.py /tmp/demo-shop
cd /tmp/demo-shop && prmap --base main --head rate-limit-checkout
```

Or open `examples/demo.html` directly.

## How accurate the lines are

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

I checked the lines by drawing random caller links, at most two per method,
from nine real PRs (hono #5693, cobra #2356, flask #5928, httpx #3673,
gson #3185, commons-lang #1927, axum #3981, Polly #3313, MediatR #1192) and
reading each call site.

- **Solid lines**: in the latest round, 70 lines turned solid, and I read all
  70: all correct. No solid line went away. Earlier rounds: 28 of 28, then
  samples of 30 of 30, 45 of 45 and 30 of 30.
- **Dashed lines**: I read all 20 that are left, and none is wrong. Nine are
  calls through an interface or base class that may land in that override.
  Ten are httpx's sync and async twins, which a test that imports neither
  cannot tell apart, so each call links to both and one is right. One is
  the only, correct link.
- **Over the rounds**, on the same nine PRs, solid lines went from 224 to 398
  to 425 to 497. Dashed lines went from 173 to 113 to 131 to 20. Polly, the
  hardest case with its generic and plain overloads, has no dashed lines left.
- **Signature checks**: on those nine merged PRs, which compile, every one of
  108 caller checks said "fits", so the check raised no false alarms there.
- **Missed callers**: for four methods, prmap found every call site that a
  text search for `name(` finds. A text search cannot see functions passed
  as values, so this is not a full count of what it misses.

These are small samples from nine repositories. Treat a dashed line as a lead
to check, not a fact.

## Known rough edges

- There is no full type inference. prmap knows only a handful of library
  members and calls; a value whose type comes from any other library call, or
  from a `with … as x` block or a Python tuple, is matched by name. Common
  names on such values (`get`, `save`, `Dispose`, …) are skipped instead of
  guessed.
- Go interfaces are satisfied by shape, with no `implements` to read, so a call
  through a Go interface is matched by name, not traced to its implementations.
- Lambda typing follows C#'s rules for overloads; other languages' lambdas are
  checked by parameter count only.
- The signature check counts all numbers as one kind apart from `1.5` for an
  integer (`int` to `long` passes), knows variance only for the common library
  collections and for C# interfaces that declare `out`/`in`, and says nothing
  about unbounded type parameters. Plain JavaScript is not checked at all.
- No links between languages (a TS frontend calling a Python API).
- Changes outside any method (imports, constants, config) aren't boxes; those
  files are listed under "Changed files not on the map".
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- Fonts load from Google Fonts. Offline, it falls back to system fonts.
- The page shows other people's code. Everything is inserted as text, and the
  page's security policy only lets its own script run, so a hostile PR cannot
  run code in your browser through it.

## Licence

MIT; see `LICENSE`. prmap's runtime dependencies (tree-sitter and its seven
grammars) are MIT as well. The page loads its typefaces from Google Fonts.
