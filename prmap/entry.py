"""Where outside code comes in: a method that a framework calls, read from its annotations, attributes or
decorators. A trace back from a changed method stops at one of these, and names it: "GET /owners/{id}".

Covered: Spring MVC and JAX-RS, scheduled jobs and message listeners, and the code Spring runs around
requests (interceptors, servlet filters, aspects, controller-wide exception handlers) (Java); ASP.NET Core
controllers, middleware and action filters (C#); Flask, FastAPI, Celery and click, and Flask's before- and
after-request hooks (Python); a main method. Handlers registered by passing a function to a router call
(Express, Hono, gin, axum, minimal APIs) are not recognised: those traces end at a method that nothing in
the repo calls, unnamed.

`evidence` returns the annotations an entry point was recognised from, as written, so a reader can check a
label without opening the file."""

from __future__ import annotations

import re

from .model import Def

HTTP = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')

JAVA_VERBS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE",
              "PatchMapping": "PATCH"}
JAVA_JOBS = {"Scheduled": "scheduled job", "EventListener": "event listener",
             "TransactionalEventListener": "event listener", "KafkaListener": "message listener",
             "RabbitListener": "message listener", "JmsListener": "message listener",
             "SqsListener": "message listener", "StreamListener": "message listener",
             "PostConstruct": "on startup"}
# Code that runs around requests rather than at one route: it reaches every request it is registered for.
INTERCEPTORS = {"HandlerInterceptor", "AsyncHandlerInterceptor", "HandlerInterceptorAdapter", "WebRequestInterceptor"}
FILTERS = {"Filter", "OncePerRequestFilter", "GenericFilterBean", "HttpFilter"}
ADVICE = {"Around": "around", "Before": "before", "After": "after", "AfterReturning": "after",
          "AfterThrowing": "when they throw"}
CS_VERBS = {f"Http{v.title()}": v for v in HTTP}
PY_VERBS = {"get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE", "patch": "PATCH"}


def _split(mark: str) -> tuple[str, str]:
    """('GetMapping', 'value = "/x"') from '@GetMapping(value = "/x")'; the name keeps its dots (app.route)."""
    m = re.match(r"@?\s*([\w.]+)\s*(?:\((.*)\))?\s*$", mark, re.S)
    return (m.group(1), m.group(2) or "") if m else ("", "")


def _strings(args: str) -> list[str]:
    return [a or b for a, b in STRING.findall(args)]  # each match fills one of the two groups


def _path(args: str, keys: tuple[str, ...] = ("value", "path")) -> str | None:
    """The path an annotation names: the strings after value= or path=, else the first string written."""
    for k in keys:
        m = re.search(rf"\b{k}\s*=\s*(\{{[^}}]*\}}|\"(?:[^\"\\]|\\.)*\")", args)
        if m:
            got = _strings(m.group(1))
            return got[0] if got else ""
    if re.match(r"\s*\w+\s*=", args):  # only named arguments, none of them the path
        return None
    got = _strings(args)
    return got[0] if got else None


def _join(*parts: str | None) -> str:
    out = "/".join(p.strip("/") for p in parts if p and p.strip("/"))
    return "/" + out


def _named(marks: list[str], suffix: str = "") -> dict[str, str]:
    """Each mark's last name (Route for [Microsoft.AspNetCore.Mvc.RouteAttribute]) -> its arguments."""
    out = {}
    for m in marks:
        name, args = _split(m)
        name = name.split(".")[-1]
        out[name.removesuffix(suffix) if suffix and name != suffix else name] = args
    return out


def entry_of(d: Def) -> str | None:
    """How a framework reaches `d`, in a few words ("GET /api/orders/{id}", "scheduled job"), or None."""
    if d.lang == "java":
        return _java(d)
    if d.lang == "csharp":
        return _csharp(d)
    if d.lang == "python":
        return _python(d)
    return None


def _java(d: Def) -> str | None:
    own, cls = _named(d.marks), _named(d.class_marks)
    prefix = _path(cls["RequestMapping"]) if "RequestMapping" in cls else (
        _path(cls["Path"], ("value",)) if "Path" in cls else None)
    for name, verb in JAVA_VERBS.items():
        if name in own:
            return f"{verb} {_join(prefix, _path(own[name]))}"
    if "RequestMapping" in own:
        args = own["RequestMapping"]
        verbs = re.findall(r"RequestMethod\.(\w+)", args)
        return f"{'|'.join(verbs) or 'ANY'} {_join(prefix, _path(args))}"
    jaxrs = [v for v in HTTP if v in own]
    if jaxrs:
        return f"{jaxrs[0]} {_join(prefix, _path(own.get('Path', ''), ('value',)))}"
    for name, what in JAVA_JOBS.items():
        if name in own:
            return what
    bases = _bases(d)
    if d.name in ("preHandle", "postHandle", "afterCompletion") and bases & INTERCEPTORS:
        return f"interceptor: runs {'before' if d.name == 'preHandle' else 'after'} each request it is registered for"
    if d.name in ("doFilter", "doFilterInternal") and bases & FILTERS:
        return "filter: runs on each request it is registered for"
    if "Aspect" in cls:
        for name, when in ADVICE.items():
            if name in own:
                cut = _strings(own[name])
                return f"aspect: runs {when} the methods matching {cut[0] if cut else own[name].strip()}"
    if "ExceptionHandler" in own and cls.keys() & {"ControllerAdvice", "RestControllerAdvice"}:
        types = re.findall(r"(\w+)\.class", own["ExceptionHandler"])
        return f"exception handler: runs when a controller throws {' or '.join(types) or 'an exception'}"
    if d.name == "main" and "static" in d.modifiers:
        return "main"
    return None


def _bases(d: Def) -> set[str]:
    """The simple names of the class's bases: OncePerRequestFilter for org.x.OncePerRequestFilter<T>."""
    return {re.sub(r"<.*", "", b).split(".")[-1] for b in d.bases}


def evidence(d: Def) -> list[str]:
    """The annotations, attributes or decorators an entry point was recognised from, class ones first."""
    keep = {*JAVA_VERBS, "RequestMapping", "Path", *HTTP, *JAVA_JOBS, "Aspect", *ADVICE, "ExceptionHandler",
            "ControllerAdvice", "RestControllerAdvice", "Route", *CS_VERBS, "ApiController"}
    def wanted(m: str) -> bool:
        name = _split(m)[0].split(".")[-1].removesuffix("Attribute")
        return name in keep or (d.lang == "python" and "." in _split(m)[0])
    found = [m for m in d.class_marks if wanted(m)] + [m for m in d.marks if wanted(m)]
    base = sorted(_bases(d) & (INTERCEPTORS | FILTERS | {"IActionFilter", "IAsyncActionFilter", "ActionFilterAttribute",
                                                        "IResultFilter", "IAsyncResultFilter"}))
    return found + [f"class {d.container} extends {b}" for b in base]


def _csharp(d: Def) -> str | None:
    own, cls = _named(d.marks, "Attribute"), _named(d.class_marks, "Attribute")
    controller = (d.container or "").split("`")[0].removesuffix("Controller")

    def fill(t: str | None) -> str | None:
        return t.replace("[controller]", controller).replace("[action]", d.name) if t else t

    prefix = fill(_path(cls["Route"], ("template",))) if "Route" in cls else None
    for name, verb in CS_VERBS.items():
        if name in own:
            path = fill(_path(own[name], ("template",)))
            if path is None and "Route" in own:
                path = fill(_path(own["Route"], ("template",)))
            if path and path.startswith(("/", "~/")):
                return f"{verb} {_join(path.lstrip('~'))}"
            return f"{verb} {_join(prefix, path)}"
    if "Route" in own:
        return f"ANY {_join(prefix, fill(_path(own['Route'], ('template',))))}"
    if d.name in ("Invoke", "InvokeAsync") and (d.params or []) and "HttpContext" in (d.params[0].type_text or ""):
        return "middleware: runs on each request it is registered for"
    if d.name.startswith(("OnActionExecut", "OnResultExecut")) and _bases(d) & {
            "IActionFilter", "IAsyncActionFilter", "ActionFilterAttribute", "IResultFilter", "IAsyncResultFilter"}:
        return "action filter: runs around each action it applies to"
    if d.name == "Main" and "static" in d.modifiers:
        return "main"
    return None


def _python(d: Def) -> str | None:
    for mark in d.marks:
        name, args = _split(mark)
        parts = name.split(".")
        last = parts[-1]
        if len(parts) >= 2 and last in ("route", "api_route", *PY_VERBS):
            path = _path(args, ("rule", "path"))
            if path is None:
                continue
            if last in PY_VERBS:
                verb = PY_VERBS[last]
            else:
                found = re.search(r"methods\s*=\s*[\[(]([^\])]*)", args)
                verb = "|".join(s.upper() for s in _strings(found.group(1))) if found else "GET"
            return f"{verb} {_join(path)}"
        if last in ("before_request", "before_app_request"):
            return "runs before each request"
        if last in ("after_request", "after_app_request"):
            return "runs after each request"
        if last in ("task", "shared_task"):
            return "task"
        if last == "command" and len(parts) >= 2:
            return "command"
    return None
