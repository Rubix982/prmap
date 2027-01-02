"""Which new methods nothing calls: the one rule behind "is new and nothing calls it yet".

No caller on the map is not enough to say so. A function can be looked up by key (SORTS[column](row)), handed to
whatever takes it, run by a framework that found it by its decorator or its base class, or named in a string or a
configuration file. Each of those leaves a trace, and a method with one is left out: the claim is read by people who
will delete code because of it, so it is better missed than wrong.

On scout #57 the old rule (no caller found) made 24 claims and 8 were false."""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import gitio
from .model import Def
from .resolve import is_test_path

MAX_NAMES = 200   # new methods looked for by name in one PR; past that, nothing is claimed about the rest
MAX_FILES = 400   # files read to look at where a name is mentioned
DOCS = {".md", ".mdx", ".rst", ".txt", ".adoc", ".lock", ".snap", ".map"}  # a mention here calls nothing
# Decorators and annotations that change how a method behaves or is checked, and register it nowhere.
QUIET = re.compile(r"@?(?:[\w.]*\.)?(?:staticmethod|classmethod|cache|lru_cache|wraps|override|overload|final|contextmanager|"
                   r"asynccontextmanager|no_type_check|deprecated|Deprecated|Nullable|NonNull|NotNull|SuppressWarnings|"
                   r"SafeVarargs|CheckReturnValue|Obsolete|MethodImpl|inline|must_use|allow|doc|cfg|track_caller|cold|expect)\b")
# Statements that pass a name on without using it: what they name still needs a caller.
PASSED_ON = re.compile(
    r"^[ \t]*export\s*(?:type\s*)?\{[^}]*\}(?:\s*from\s*['\"][^'\"\n]*['\"])?|^[ \t]*import\b[^;'\"]*?from\s*['\"][^'\"\n]*['\"]"
    r"|^[ \t]*from\s+[\w.]+\s+import\s+(?:\([^)]*\)|[^\n;]*)|^[ \t]*import\s+[^\n;]*"
    r"|^__all__\s*(?:\+?=)\s*[\[(][^\])]*[\])]|^[ \t]*(?:pub(?:\([^)]*\))?\s+)?use\s+[^;]*;|^[ \t]*using\s+[^;\n]*;", re.M)
RENAMED = re.compile(r"([\w$]+)\s+as\s+(?!\1(?![\w$]))[\w$]+")  # what follows uses the new name, so the old one counts as used


def candidate(b: dict, d: Def, base: str | None) -> bool:
    """A new method without callers that nothing about the method itself explains. `base` is a base class from
    outside the repository that may be what calls it."""
    if b["status"] != "added" or b["callers"] or b["test"] or b.get("unclear"):
        return False
    if b["kind"] not in ("function", "method") or b["name"].startswith(("__", "test", "Test", "pytest_")) or b["name"] in ("main", "init"):
        return False
    if (b.get("reach") or {}).get("entry") or d.accessor or d.in_object or base or not (d.has_body or d.family == "js"):
        return False
    if d.modifiers & {"override", "abstract", "virtual"} or any("Override" in m for m in d.marks):
        return False
    if d.family == "rust" and not d.crate_only and not d.text.lstrip().startswith("pub"):
        return False  # in `impl Display for X`: whoever uses the trait calls it
    if d.family == "go" and d.container and d.name[:1].isupper():
        return False  # may be what makes its type an http.Handler or a Stringer, which Go does not write down
    return all(QUIET.match(m.lstrip("#[ ")) for m in d.marks)


def _left(until: float | None) -> float | None:
    """Seconds to go. None: git's own limit."""
    if until is None:
        return None
    if (left := until - time.time()) <= 0:
        raise gitio.GitError("out of time")
    return left


def _blank(m: re.Match) -> str:
    """Nothing, on as many lines, but for the names it gives another name to."""
    renamed = " ".join(x.group(1) for x in RENAMED.finditer(m.group()))
    return renamed + "\n" * m.group().count("\n")


def mentioned(repo: Path, head: str, defs: list[Def], tests: bool = True, until: float | None = None) -> set[int]:
    """Of these methods, the ids of those whose name appears outside their own code, in anything but documentation
    and statements that only pass it on. When that cannot be found out (`until`, a
    time.time(), has passed, or git failed), all of them."""
    everything = {id(d) for d in defs}
    names = sorted({d.name for d in defs})
    if not names:
        return set()
    if len(names) > MAX_NAMES:
        return everything
    args = ["grep", "-l", "-z", "-I", "-w", "-F"]
    for n in names:
        args += ["-e", n]
    try:
        raw = gitio.git(repo, *args, head, "--", fine=(0, 1), timeout=_left(until))  # 1: no file has any of them
    except (gitio.GitError, OSError):  # OSError: names too long for a command line
        return everything
    paths = [p.split(":", 1)[1] for p in raw.split("\0") if ":" in p]
    paths = [p for p in paths if Path(p).suffix.lower() not in DOCS and not gitio.unusual(p)]
    if not tests:
        paths = [p for p in paths if not is_test_path(p)]
    if len(paths) > MAX_FILES:
        return everything
    out: set[int] = set()
    words = {n: re.compile(rf"(?<![\w$]){re.escape(n)}(?![\w$])") for n in names}
    for p in paths:
        try:
            text = gitio.git(repo, "show", f"{head}:{p}", timeout=_left(until))
        except (gitio.GitError, OSError):
            return everything
        text = PASSED_ON.sub(_blank, text)
        lines = text.split("\n")
        for d in defs:
            if id(d) in out:
                continue
            rest = lines if p != d.path else lines[:d.start - 1] + lines[d.end:]
            if words[d.name].search("\n".join(rest)):
                out.add(id(d))
    return out
