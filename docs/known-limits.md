# Known limits

- There is no full type inference. A value whose type comes from a library call prmap does not know is matched
  by name, and common names on such values (`get`, `save`, `Dispose`, …) are skipped instead of guessed.
- In Rust, calls in the code a macro writes are matched by name only, and other things it generates are not seen. In
  C# and Java neither are generators' files (protobuf); a getter Lombok writes is read as its field.
- Routes are read from annotations, decorators and the classes a handler extends (Spring, JAX-RS, ASP.NET,
  Flask, FastAPI). A handler registered by passing a function to a router call (Express, Hono, gin, axum,
  ASP.NET minimal APIs) is not named; its chains start at the handler.
- Only code in these languages is read. SQL in mapper XML, templates and configuration are not, and there
  are no links between languages (a TypeScript frontend calling a Python API).
- Branches are read only in the plainest case: a call under `if (flag)` from a caller that passes `true` or
  `false` written out is marked "likely not taken". A chain through any other branch can name a route a
  request never takes that way.

## In more detail

- prmap knows a short list of library members and calls, chosen because they settle overloads (`cts.Token`,
  `Task.Delay`, `HttpClient.GetAsync`, `TimeSpan.FromSeconds`), and stops there on purpose: more tables are
  easy to write and hard to review. A value whose type comes from any other library call or
  a Python tuple is matched by name; in Go and Python it is not linked when the value plainly comes from a library.
- Python: a class made inside a function has no box of its own, a field set to different types in different
  methods has no known type, and mocks and `getattr` are not followed. Go: the fields of an unnamed struct (a
  test table) have no known type.
- A call through a library type (`Object`, `java.io.Reader`) is not linked to the repository's overrides of
  that method: any implementation in the world could be behind it. Calls through the repository's own
  interfaces and base classes are.
- Lambdas are typed from the parameter they are passed to in every language, but only C# and Java pick
  overloads by what a lambda returns.
- The signature check counts all numbers as one kind apart from `1.5` for an integer (`int` to `long`
  passes), knows variance only for the common library collections and for C# interfaces that declare
  `out`/`in`, and says nothing about unbounded type parameters. Plain JavaScript is not checked at all.
- A NestJS controller, or a handler registered by passing a function to a router call, is not named as a
  route. For an interceptor, the text quotes where it is registered; it does not work out which routes its
  path patterns cover.
- Changes outside any method (imports, constants, config) are not boxes; those files are listed under
  "Changed files not on the map", and the text carries their changed lines.
- Moves and renames are found when the body is at least 80% the same.
- Very large PRs (hundreds of methods) render, but the map gets long.
- `prmap mcp` has been used by Claude Code in the token test runs, not yet by Codex. `prmap checks --ask` has
  been run with Claude Haiku on one real PR and the test repository.
- `prmap referee` reads claims only where comments write code names in backticks or as calls, and only a few
  phrasings ("calls", "is called from", "is never called", "has no callers", "throws"). A raise it cannot see
  in a method's own code is "not checkable", not a "no".
- `prmap description` counts a name as named only when it is written as code; it does not read what a
  plain-English description means.
- `prmap findings` places a comment by the file and line it names; a comment about a method that names no
  line is listed but not placed.
- `prmap split` cuts by whole files and sees only calls between methods, so a part can still need a constant,
  a field or configuration from a later one; build and test each part.
- `prmap self-check --hook` has been run by the tests, not yet as a real Claude Code hook. Whether Claude Code
  tells the hook it is already continuing because of it (so the hook can let it stop the second time) was not
  confirmed in its docs; the hook handles that signal if it comes.
- `prmap coverage` counts what the tools it knows show (Read, Grep, cat, sed, nl, head, tail, git diff and
  show, grep and rg with their output). A file an agent read another way, or had in its prompt, does not
  count.
