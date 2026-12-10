"""`prmap serve`: a page on this computer where you paste a pull request link and get its map.

The server runs prmap with your own git and GitHub login, so anyone who could reach it could read
every repository you can. So it listens on 127.0.0.1 only, answers only requests addressed to that
name (a web page cannot reach it by pointing a domain of its own at 127.0.0.1), and only a browser
that opened the link with the random key printed at start.
"""

from __future__ import annotations

import argparse
import hmac
import html
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from . import gitio, reviewlog
from .cli import CACHE

MAPS = CACHE / "_maps"  # no GitHub login contains "_", so this folder never meets a clone
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "demo.html"
NAME = re.compile(r"[A-Za-z0-9-]+_[A-Za-z0-9._-]+_[0-9]+\.html")
PR_TEXT = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?"
    r"|([^/\s#]+)/([^/\s#]+)#(\d+)"
)
HARD_LIMIT = 1200  # seconds before a run is stopped, whatever it is doing
LIST_TTL = 120  # seconds before the list of PRs waiting for review is asked for again
MAX_FORM = 8192

e = html.escape


def parse_pr(text: str) -> tuple[str, int] | None:
    """owner/repo and number from a PR link or owner/repo#N; None for anything else."""
    m = PR_TEXT.fullmatch(text.strip())
    if not m:
        return None
    owner, repo, number = m.group(1, 2, 3) if m.group(1) else m.group(4, 5, 6)
    slug = f"{owner}/{repo}"
    if not gitio.SLUG.match(slug) or int(number) == 0:
        return None
    return slug, int(number)


def map_name(slug: str, number: int) -> str:
    return f"{slug.replace('/', '_')}_{number}.html"


def title_of(path: Path) -> str:
    """The PR title from a map's <title>, without the leading #N."""
    with path.open(encoding="utf-8", errors="replace") as f:
        head = f.read(8192)
    m = re.search(r"<title>(.*?)</title>", head, re.S)
    return re.sub(r"^#\d+\s+", "", html.unescape(m.group(1)).strip()) if m else ""


def prmap_command(url: str, out: Path) -> list[str]:
    return [sys.executable, "-m", "prmap", url, "-o", str(out), "--no-open"]


def review_requests() -> list[dict]:
    """Open PRs that ask for your review, from the GitHub CLI; empty if it can't say."""
    try:
        r = subprocess.run(["gh", "search", "prs", "--review-requested=@me", "--state=open", "--sort=updated",
                            "--limit=8", "--json", "number,title,repository"],
                           capture_output=True, text=True, timeout=20)
        items = json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []
    found = []
    for item in items:
        slug = str((item.get("repository") or {}).get("nameWithOwner", ""))
        if gitio.SLUG.match(slug) and isinstance(item.get("number"), int):
            found.append({"slug": slug, "number": item["number"], "title": str(item.get("title", ""))})
    return found


@dataclass
class Job:
    slug: str
    number: int
    name: str
    started: float = field(default_factory=time.time)
    lines: list[str] = field(default_factory=list)
    done: bool = False
    error: str = ""
    proc: subprocess.Popen | None = None

    @property
    def url(self) -> str:
        return f"https://github.com/{self.slug}/pull/{self.number}"


class App:
    def __init__(self, out_dir: Path, log: Path | None = None,
                 command: Callable[[str, Path], list[str]] = prmap_command,
                 find_prs: Callable[[], list[dict]] = review_requests):
        self.out_dir = out_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        self.log = log
        self.command = command
        self.find_prs = find_prs
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.prs: list[dict] | None = None
        self.prs_at = 0.0
        self.prs_loading = False
        self.prs_ready = threading.Event()

    # -- maps made so far ------------------------------------------------------------------

    @property
    def index_path(self) -> Path:
        return self.out_dir / "index.json"

    def read_index(self) -> dict:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def entry(self, name: str) -> dict | None:
        if not NAME.fullmatch(name) or not (self.out_dir / name).is_file():
            return None
        return self.read_index().get(name)

    def maps(self) -> list[dict]:
        found = [{"name": n, **v} for n, v in self.read_index().items()
                 if isinstance(v, dict) and NAME.fullmatch(n) and (self.out_dir / n).is_file()]
        return sorted(found, key=lambda m: m.get("made", 0), reverse=True)

    def remember(self, job: Job, title: str) -> None:
        with self.lock:
            index = self.read_index()
            index[job.name] = {"slug": job.slug, "number": job.number, "title": title, "made": time.time()}
            self.index_path.write_text(json.dumps(index, indent=1), encoding="utf-8")

    # -- making a map ----------------------------------------------------------------------

    def start(self, slug: str, number: int) -> Job:
        name = map_name(slug, number)
        with self.lock:
            job = self.jobs.get(name)
            if job and not job.done:
                return job
            job = self.jobs[name] = Job(slug, number, name)
        threading.Thread(target=self.run, args=(job,), daemon=True).start()
        return job

    def run(self, job: Job) -> None:
        part = self.out_dir / f".{job.name}.part"
        try:
            proc = job.proc = subprocess.Popen(
                self.command(job.url, part), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, errors="replace")
            timer = threading.Timer(HARD_LIMIT, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                for line in proc.stderr:
                    line = line.strip()
                    if line:
                        job.lines.append(line.removeprefix("prmap: ")[:400])
                        del job.lines[:-60]
                code = proc.wait()
            finally:
                timer.cancel()
            if code == 0 and part.is_file():
                os.replace(part, self.out_dir / job.name)
                self.remember(job, title_of(self.out_dir / job.name))
            elif code < 0:
                job.error = f"Stopped after {HARD_LIMIT // 60} minutes."
            else:
                job.error = job.lines[-1] if job.lines else f"prmap stopped with exit code {code}."
        except OSError as err:
            job.error = str(err)
        finally:
            part.unlink(missing_ok=True)
            job.done = True

    def running(self) -> list[Job]:
        return [j for j in self.jobs.values() if not j.done]

    def stop(self) -> None:
        for job in self.running():
            if job.proc:
                job.proc.kill()

    # -- PRs waiting for review ------------------------------------------------------------

    def waiting(self) -> list[dict] | None:
        with self.lock:
            if time.time() - self.prs_at > LIST_TTL and not self.prs_loading:
                self.prs_loading = True
                threading.Thread(target=self._load_prs, daemon=True).start()
            return self.prs

    def _load_prs(self) -> None:
        try:
            prs = self.find_prs()
        except Exception:  # the list is a convenience; the page works without it
            prs = []
        with self.lock:
            self.prs, self.prs_at, self.prs_loading = prs, time.time(), False
        self.prs_ready.set()


# -- pages -----------------------------------------------------------------------------------

CSS = """
:root {
  --paper: #E4E9EF; --card: #FFFFFF; --ink: #16202C; --ink2: #4A5666; --rule: #C7D0DB;
  --focus: #2350D6; --focus-bg: #E3EAFD; --bad: #B3342B; --bad-bg: #F9E2DF; --good: #127A53;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root { --paper: #12161C; --card: #1B222C; --ink: #E6EBF1; --ink2: #A3AFBF; --rule: #2F3A48;
          --focus: #8FA8FF; --focus-bg: #1F2A48; --bad: #F2948A; --bad-bg: #3A1F1D; --good: #6FD3A4; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink);
       font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 46rem; margin: 0 auto; padding: 4rem 1.5rem 3rem; }
h1 { font-size: 1.75rem; line-height: 1.2; font-weight: 700; letter-spacing: -0.015em; margin: 0; }
h2 { font-size: 1rem; font-weight: 650; margin: 2.6rem 0 0.5rem; }
p { margin: 0.4rem 0; }
a { color: var(--focus); }
.lede { color: var(--ink2); margin: 0.4rem 0 2.2rem; max-width: 36rem; }
label.big { display: block; font-weight: 650; margin-bottom: 0.45rem; }
.row { display: flex; gap: 0.5rem; }
input.link { flex: 1; min-width: 0; font: 14.5px/1.2 var(--mono); padding: 0.75rem 0.85rem;
             border: 1px solid var(--rule); border-radius: 6px; background: var(--card); color: var(--ink); }
input.note { font: inherit; font-size: 0.9rem; padding: 0.3rem 0.55rem; width: 17rem; max-width: 40vw;
             border: 1px solid var(--rule); border-radius: 5px; background: var(--paper); color: var(--ink); }
input:focus-visible, button:focus-visible, a:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px; }
button { font: inherit; font-weight: 600; padding: 0.7rem 1.05rem; border-radius: 6px; cursor: pointer;
         border: 1px solid var(--focus); background: var(--focus); color: var(--card); white-space: nowrap; }
button.quiet { background: transparent; color: var(--focus); border-color: var(--rule);
               font-weight: 500; font-size: 0.9rem; padding: 0.3rem 0.7rem; }
.hint { color: var(--ink2); font-size: 0.9rem; }
.error { background: var(--bad-bg); color: var(--bad); padding: 0.65rem 0.85rem; border-radius: 6px; margin-top: 0.9rem; }
ul.prs { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--rule); }
ul.prs li { display: flex; align-items: baseline; gap: 0.8rem; padding: 0.6rem 0; border-bottom: 1px solid var(--rule); }
ul.prs form { margin: 0; }
.ref { font: 0.85rem/1.4 var(--mono); color: var(--ink2); white-space: nowrap; }
.t { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.when { color: var(--ink2); font-size: 0.85rem; white-space: nowrap; font-variant-numeric: tabular-nums; }
ol.steps { margin: 1.5rem 0; padding-left: 1.3rem; color: var(--ink2); font: 0.85rem/1.7 var(--mono); }
ol.steps li:last-child { color: var(--ink); }
pre.out { font: 0.8rem/1.5 var(--mono); color: var(--ink2); white-space: pre-wrap; overflow-wrap: anywhere; }
footer { margin-top: 3.5rem; color: var(--ink2); font-size: 0.85rem; }
footer code { font-family: var(--mono); font-size: 0.8rem; }
body.wide { height: 100vh; display: flex; flex-direction: column; }
.bar { display: flex; flex-wrap: wrap; align-items: center; gap: 0.45rem 1.1rem; padding: 0.5rem 1rem;
       background: var(--card); border-bottom: 1px solid var(--rule); font-size: 0.9rem; }
.bar .home { font-weight: 650; }
.bar .end { margin-left: auto; }
.bar form { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem 0.75rem; margin: 0; }
.bar label { white-space: nowrap; }
.logged { color: var(--good); }
iframe { flex: 1; width: 100%; border: 0; display: block; background: var(--paper); }
@media (max-width: 560px) {
  ul.prs li { flex-wrap: wrap; gap: 0.15rem 0.8rem; }
  ul.prs .t { flex-basis: 100%; order: 3; }
  .row { flex-direction: column; }
}
"""


def page(title: str, body: str, *, refresh: int | None = None, wide: bool = False) -> str:
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">{meta}'
            f"<title>{e(title)}</title><style>{CSS}</style></head>"
            f'<body class="{"wide" if wide else ""}">{body}</body></html>')


def ref(slug: str, number: int) -> str:
    return f'<span class="ref">{e(slug)}#{number}</span>'


def when(ts: float) -> str:
    t = time.localtime(ts)
    return f"{t.tm_mday} {time.strftime('%b, %H:%M', t)}"


def make_button(url: str, label: str, quiet: bool = True) -> str:
    return (f'<form method="post" action="/make"><input type="hidden" name="pr" value="{e(url)}">'
            f'<button{" class=quiet" if quiet else ""}>{e(label)}</button></form>')


def home_page(app: App, error: str = "", typed: str = "") -> str:
    made = app.maps()
    made_names = {m["name"] for m in made}
    parts = [
        "<main><h1>prmap</h1>",
        '<p class="lede">A map of the methods a pull request adds, changes or removes, grouped by part of the '
        "code, with who calls them and which callers a changed signature breaks.</p>",
        '<form method="post" action="/make"><label class="big" for="pr">Pull request</label>'
        f'<div class="row"><input class="link" id="pr" name="pr" value="{e(typed)}" '
        'placeholder="https://github.com/owner/repo/pull/123" autocomplete="off" autofocus required>'
        "<button>Make the map</button></div>"
        '<p class="hint">A link, or owner/repo#123. The first map of a repository takes longest, while prmap '
        "copies the repository's history.</p>",
    ]
    if error:
        parts.append(f'<p class="error" role="alert">{e(error)}</p>')
    parts.append("</form>")

    running = app.running()
    if running:
        parts.append("<h2>Being made</h2><ul class=prs>")
        for job in running:
            step = job.lines[-1] if job.lines else "starting"
            parts.append(f'<li>{ref(job.slug, job.number)}<a class="t" href="/job/{e(job.name)}">{e(step)}</a>'
                         f'<span class="when">{int(time.time() - job.started)} s</span></li>')
        parts.append("</ul>")

    waiting = app.waiting()
    if waiting:
        parts.append("<h2>Waiting for your review</h2><ul class=prs>")
        for pr in waiting:
            name = map_name(pr["slug"], pr["number"])
            url = f"https://github.com/{pr['slug']}/pull/{pr['number']}"
            have = f'<a href="/view/{e(name)}">Open the map</a>' if name in made_names else ""
            label = "Make it again" if have else "Make the map"
            parts.append(f'<li>{ref(pr["slug"], pr["number"])}<span class="t">{e(pr["title"])}</span>'
                         f"{have}{make_button(url, label)}</li>")
        parts.append("</ul>")

    if made:
        parts.append("<h2>Maps made here</h2><ul class=prs>")
        for m in made:
            parts.append(f'<li>{ref(m.get("slug", ""), m.get("number", 0))}'
                         f'<a class="t" href="/view/{e(m["name"])}">{e(m.get("title") or m["name"])}</a>'
                         f'<span class="when">{when(m.get("made", 0))}</span></li>')
        parts.append("</ul>")
    elif EXAMPLE.is_file():
        parts.append('<p class="hint" style="margin-top:2.6rem">To see a map before making one, '
                     '<a href="/view/example">open the example</a>, made from a small shop app.</p>')

    if app.log:
        tally = reviewlog.tally(app.log).splitlines()
        parts.append(f"<h2>Review log</h2><p>{e(' '.join(tally[:2]))}</p>")

    parts.append(f"<footer><p>Maps are saved in <code>{e(str(app.out_dir))}</code>. Only this computer can open "
                 "this page. Stop it with Ctrl-C in the terminal it was started from.</p></footer></main>")
    return page("prmap", "".join(parts))


def job_page(job: Job) -> str:
    steps = "".join(f"<li>{e(line)}</li>" for line in job.lines[-12:]) or "<li>starting</li>"
    if job.error:
        body = (f"<main><h1>Could not map {e(job.slug)}#{job.number}</h1>"
                f'<p class="error" role="alert">{e(job.error)}</p>'
                f'<pre class="out">{e(chr(10).join(job.lines))}</pre>'
                f'<div class="row" style="margin-top:1.5rem">{make_button(job.url, "Try again", quiet=False)}'
                '<a href="/" style="align-self:center">Back to the start</a></div></main>')
        return page(f"Could not map #{job.number}", body)
    body = (f"<main><h1>Mapping {e(job.slug)}#{job.number}</h1><ol class=steps>{steps}</ol>"
            f'<p class="hint">{int(time.time() - job.started)} seconds so far. '
            '<a href="/">Back to the start</a>; the map keeps being made.</p></main>')
    return page(f"Mapping #{job.number}", body, refresh=1)


def view_page(app: App, name: str, entry: dict) -> str:
    slug, number = entry.get("slug", ""), entry.get("number", 0)
    url = f"https://github.com/{slug}/pull/{number}"
    bar = ['<header class="bar"><a class="home" href="/">All maps</a>']
    if name == "example":
        bar.append('<span class="hint">The example, from a small shop app. Make your own from the start page.</span>')
    else:
        if app.log:
            row = reviewlog.find(app.log, url)
            if row:
                verdict = ("helped" if row[2] == "yes" else "did not help") + (
                    ", got something wrong" if row[3] == "yes" else "")
                bar.append(f'<span class="logged">In the review log: {e(verdict)}.</span>')
            else:
                bar.append('<form method="post" action="/log" class="log">'
                           f'<input type="hidden" name="name" value="{e(name)}">'
                           '<label><input type="checkbox" name="helped"> Showed me something the diff didn\'t</label>'
                           '<label><input type="checkbox" name="wrong"> Got something wrong</label>'
                           '<input class="note" name="note" placeholder="What it showed, or got wrong" '
                           'aria-label="Note">'
                           '<button class="quiet">Add to the review log</button></form>')
        bar.append(f'<span class="end">{make_button(url, "Make it again")}</span>')
    bar.append("</header>")
    label = f"Map of {slug}#{number}" if number else "Example map"
    frame = f'<iframe src="/map/{e(name)}" title="{e(label)}"></iframe>'
    return page(f"#{number} {entry.get('title', '')}" if number else "prmap example", "".join(bar) + frame, wide=True)


def message_page(title: str, text: str) -> str:
    return page(title, f'<main><h1>{e(title)}</h1><p>{e(text)}</p><p><a href="/">Back to the start</a></p></main>')


# -- the server ------------------------------------------------------------------------------

PAGE_POLICY = ("default-src 'none'; style-src 'unsafe-inline'; frame-src 'self'; form-action 'self'; "
               "base-uri 'none'; frame-ancestors 'none'")


class Handler(BaseHTTPRequestHandler):
    server: "Server"
    server_version = "prmap"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:  # keep the terminal quiet
        pass

    @property
    def app(self) -> App:
        return self.server.app

    def do_GET(self) -> None:
        self.route("GET")

    def do_POST(self) -> None:
        self.route("POST")

    # -- answers

    def send(self, status: int, body: str | bytes, *, kind: str = "text/html; charset=utf-8",
             policy: str = PAGE_POLICY, headers: dict | None = None) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Security-Policy", policy)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def redirect(self, to: str, headers: dict | None = None) -> None:
        self.send(303, "", headers={"Location": to, **(headers or {})})

    def refuse(self, text: str) -> None:
        self.send(403, text, kind="text/plain; charset=utf-8")

    # -- checks

    def authorised(self) -> bool:
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return False
        morsel = jar.get(self.app_cookie)
        return morsel is not None and hmac.compare_digest(morsel.value, self.app.token)

    @property
    def app_cookie(self) -> str:
        return f"prmap{self.app.port}"

    def form(self) -> dict[str, str] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 0 or length > MAX_FORM:
            return None
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    # -- routes

    def route(self, method: str) -> None:
        port = self.app.port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self.refuse("prmap answers only at 127.0.0.1.")
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        key = urllib.parse.parse_qs(url.query).get("key")
        if method == "GET" and key:
            if not hmac.compare_digest(key[0], self.app.token):
                return self.refuse("That key is not this server's. Use the link prmap printed when it started.")
            cookie = f"{self.app_cookie}={self.app.token}; Path=/; HttpOnly; SameSite=Strict"
            return self.redirect(path or "/", {"Set-Cookie": cookie})
        if not self.authorised():
            return self.refuse("Open this page from the link prmap printed when it started "
                               "(run ./start.sh or prmap serve again if that terminal is closed).")
        if method == "POST":
            origin = self.headers.get("Origin")
            if origin is not None and origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return self.refuse("prmap takes forms only from its own pages.")
            form = self.form()
            if form is None:
                return self.send(413, message_page("Too long", "That form was too long to read."))
            if path == "/make":
                return self.make(form)
            if path == "/log":
                return self.add_to_log(form)
            return self.send(404, message_page("Not found", "There is nothing to send there."))

        if path == "/":
            return self.send(200, home_page(self.app))
        if path.startswith("/job/"):
            return self.job(path.removeprefix("/job/"))
        if path.startswith("/view/"):
            return self.view(path.removeprefix("/view/"))
        if path.startswith("/map/"):
            return self.map_file(path.removeprefix("/map/"))
        return self.send(404, message_page("Not found", "There is no page here."))

    def make(self, form: dict[str, str]) -> None:
        typed = form.get("pr", "")
        parsed = parse_pr(typed)
        if not parsed:
            error = ("That is not a pull request link. Paste one like https://github.com/owner/repo/pull/123, "
                     "or write owner/repo#123.")
            return self.send(400, home_page(self.app, error=error, typed=typed[:300]))
        job = self.app.start(*parsed)
        return self.redirect(f"/job/{job.name}")

    def job(self, name: str) -> None:
        job = self.app.jobs.get(name)
        if job is None:
            if self.app.entry(name):
                return self.redirect(f"/view/{name}")
            return self.send(404, message_page("Not found", "No map of that name is being made."))
        if job.done and not job.error:
            return self.redirect(f"/view/{name}")
        return self.send(200, job_page(job))

    def view(self, name: str) -> None:
        if name == "example" and EXAMPLE.is_file():
            return self.send(200, view_page(self.app, name, {}))
        entry = self.app.entry(name)
        if entry is None:
            return self.send(404, message_page("Not found", "There is no map of that name here."))
        return self.send(200, view_page(self.app, name, entry))

    def map_file(self, name: str) -> None:
        path = EXAMPLE if name == "example" else (self.app.out_dir / name if self.app.entry(name) else None)
        if path is None or not path.is_file():
            return self.send(404, message_page("Not found", "There is no map of that name here."))
        # The map keeps its own policy, in the page; this adds only who may frame it.
        return self.send(200, path.read_bytes(), policy="frame-ancestors 'self'")

    def add_to_log(self, form: dict[str, str]) -> None:
        name = form.get("name", "")
        entry = self.app.entry(name)
        if self.app.log is None or entry is None:
            return self.send(404, message_page("Not found", "There is no review log or map of that name."))
        url = f"https://github.com/{entry['slug']}/pull/{entry['number']}"
        try:
            reviewlog.add(self.app.log, url, "helped" in form, "wrong" in form, form.get("note", "")[:1000])
        except reviewlog.AlreadyLogged:
            pass  # the page shows the line already there
        return self.redirect(f"/view/{name}")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    app: App


def make_server(app: App, port: int) -> Server:
    try:
        server = Server(("127.0.0.1", port), Handler)
    except OSError:
        server = Server(("127.0.0.1", 0), Handler)  # taken: any free port
    server.app = app
    app.port = server.server_address[1]
    return server


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="prmap serve",
                                 description="Start a page on this computer where you paste a pull request "
                                             "link and get its map.")
    ap.add_argument("--port", type=int, default=8765, help="port to listen on (default 8765, or a free one if taken)")
    ap.add_argument("--out-dir", type=Path, default=MAPS, help=f"where maps are saved (default {MAPS})")
    ap.add_argument("--log", type=Path, help="a review log to add a line to from each map's page "
                                             "(a Markdown table, like docs/review-log.md)")
    ap.add_argument("--no-open", action="store_true", help="don't open the page in a browser")
    args = ap.parse_args(argv)

    app = App(args.out_dir.expanduser().resolve(), args.log.expanduser().resolve() if args.log else None)
    server = make_server(app, args.port)
    app.waiting()  # start asking GitHub for PRs waiting for review
    link = f"http://127.0.0.1:{app.port}/?key={app.token}"
    print(f"prmap: the page is at {link}\n"
          "prmap: only this computer can open it. Ctrl-C stops it.", file=sys.stderr)
    if not args.no_open:
        app.prs_ready.wait(5)
        webbrowser.open(link)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nprmap: stopped", file=sys.stderr)
    finally:
        server.server_close()
        app.stop()
    return 0
