"""`prmap serve`: one page on this computer where you paste a pull request link and its map builds.

The page is static (prmap/static/) and talks to this server in small JSON requests: start a map,
ask how it is going, fetch the finished analysis. The 2D map prmap has always written is kept too,
at /map/<name>.

The server runs prmap with your own git and GitHub login, so anyone who could reach it could read
every repository you can. So it listens on 127.0.0.1 only, answers only requests addressed to that
name (a web page cannot reach it by pointing a domain of its own at 127.0.0.1), and only a browser
that opened the link with the random key printed at start. Requests that change anything must be
JSON from the page's own origin, which a form on another site cannot send.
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
from .render import model_of, render

MAPS = CACHE / "_maps"  # no GitHub login contains "_", so this folder never meets a clone
STATIC = Path(__file__).resolve().parent / "static"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
NAME = re.compile(r"[A-Za-z0-9-]+_[A-Za-z0-9._-]+_[0-9]+")
PR_TEXT = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#]\S*)?"
    r"|([^/\s#]+)/([^/\s#]+)#(\d+)"
)
HARD_LIMIT = 1200  # seconds before a run is stopped, whatever it is doing
LIST_TTL = 120  # seconds before the list of PRs waiting for review is asked for again
MAX_BODY = 8192
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/json", ".txt": "text/plain; charset=utf-8"}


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
    return f"{slug.replace('/', '_')}_{number}"


def title_of(path: Path) -> str:
    """The PR title from a 2D map's <title>, without the leading #N."""
    with path.open(encoding="utf-8", errors="replace") as f:
        head = f.read(8192)
    m = re.search(r"<title>(.*?)</title>", head, re.S)
    return re.sub(r"^#\d+\s+", "", html.unescape(m.group(1)).strip()) if m else ""


def prmap_command(url: str, out: Path) -> list[str]:
    return [sys.executable, "-m", "prmap", url, "-o", str(out), "--json", "--no-open"]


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

    def state(self) -> dict:
        return {"name": self.name, "slug": self.slug, "number": self.number, "lines": self.lines[-12:],
                "done": self.done, "error": self.error, "elapsed": round(time.time() - self.started, 1)}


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
        if not NAME.fullmatch(name) or not (self.out_dir / f"{name}.html").is_file():
            return None
        return self.read_index().get(name)

    def file(self, name: str, suffix: str) -> Path | None:
        """The map's file with this suffix (.html or .json), if this server made it."""
        if name == "example":
            path = EXAMPLES / f"demo{suffix}"
            return path if path.is_file() else None
        if self.entry(name) is None:
            return None
        path = self.out_dir / f"{name}{suffix}"
        return path if path.is_file() else None

    def maps(self) -> list[dict]:
        found = [{"name": n, "slug": v.get("slug", ""), "number": v.get("number", 0), "title": v.get("title", ""),
                  "made": v.get("made", 0)}
                 for n, v in self.read_index().items()
                 if isinstance(v, dict) and NAME.fullmatch(n) and (self.out_dir / f"{n}.html").is_file()]
        return sorted(found, key=lambda m: m["made"], reverse=True)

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
        part = self.out_dir / f".{job.name}.part.html"
        part_json = part.with_suffix(".json")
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
                if part_json.is_file():
                    os.replace(part_json, self.out_dir / f"{job.name}.json")
                os.replace(part, self.out_dir / f"{job.name}.html")
                self.remember(job, title_of(self.out_dir / f"{job.name}.html"))
            elif code < 0:
                job.error = f"Stopped after {HARD_LIMIT // 60} minutes."
            else:
                job.error = job.lines[-1] if job.lines else f"prmap stopped with exit code {code}."
        except OSError as err:
            job.error = str(err)
        finally:
            part.unlink(missing_ok=True)
            part_json.unlink(missing_ok=True)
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

    # -- what the page shows at the start --------------------------------------------------

    def state(self) -> dict:
        made = self.maps()
        names = {m["name"] for m in made}
        waiting = [{**pr, "name": map_name(pr["slug"], pr["number"]),
                    "made": map_name(pr["slug"], pr["number"]) in names} for pr in (self.waiting() or [])]
        log = None
        if self.log:
            log = " ".join(reviewlog.tally(self.log).splitlines()[:2])
        return {"maps": made, "running": [j.state() for j in self.running()], "waiting": waiting,
                "example": (EXAMPLES / "demo.json").is_file(), "log": log}

    def log_row(self, name: str) -> list[str] | None:
        entry = self.entry(name)
        if self.log is None or entry is None:
            return None
        return reviewlog.find(self.log, f"https://github.com/{entry['slug']}/pull/{entry['number']}")


# -- the server ------------------------------------------------------------------------------

PAGE_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-src 'self'; "
               "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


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

    def send(self, status: int, body: str | bytes, *, kind: str = "text/plain; charset=utf-8",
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
        self.wfile.write(data)

    def send_json(self, status: int, value) -> None:
        self.send(status, json.dumps(value), kind="application/json")

    def redirect(self, to: str, headers: dict | None = None) -> None:
        self.send(303, "", headers={"Location": to, **(headers or {})})

    def refuse(self, text: str) -> None:
        self.send(403, text)

    # -- checks

    @property
    def cookie_name(self) -> str:
        return f"prmap{self.app.port}"

    def authorised(self) -> bool:
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return False
        morsel = jar.get(self.cookie_name)
        return morsel is not None and hmac.compare_digest(morsel.value, self.app.token)

    def body(self) -> dict | None:
        """The request's JSON object, or None if it is not one, or too long."""
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY:
            return None
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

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
            cookie = f"{self.cookie_name}={self.app.token}; Path=/; HttpOnly; SameSite=Strict"
            return self.redirect(path or "/", {"Set-Cookie": cookie})
        if not self.authorised():
            return self.refuse("Open this page from the link prmap printed when it started "
                               "(run ./start.sh or prmap serve again if that terminal is closed).")

        if method == "POST":
            origin = self.headers.get("Origin")
            if origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return self.refuse("prmap takes requests only from its own page.")
            body = self.body()
            if body is None:
                return self.send_json(400, {"error": "Send a JSON object."})
            if path == "/api/make":
                return self.make(body)
            if path == "/api/log":
                return self.add_to_log(body)
            return self.send_json(404, {"error": "Nothing to send there."})

        if path == "/":
            return self.static("index.html")
        if path.startswith("/static/"):
            return self.static(path.removeprefix("/static/"))
        if path == "/api/state":
            return self.send_json(200, self.app.state())
        if path.startswith("/api/job/"):
            return self.job(path.removeprefix("/api/job/"))
        if path.startswith("/api/model/"):
            return self.model(path.removeprefix("/api/model/"))
        if path.startswith("/api/log/"):
            return self.send_json(200, {"row": self.app.log_row(path.removeprefix("/api/log/")),
                                        "enabled": self.app.log is not None})
        if path.startswith("/map/"):
            return self.flat_map(path.removeprefix("/map/"))
        return self.send(404, "Not found.")

    def static(self, name: str) -> None:
        path = STATIC / name
        if "/" in name or name.startswith(".") or path.suffix not in TYPES or not path.is_file():
            return self.send(404, "Not found.")
        return self.send(200, path.read_bytes(), kind=TYPES[path.suffix])

    def make(self, body: dict) -> None:
        parsed = parse_pr(str(body.get("pr", "")))
        if not parsed:
            return self.send_json(400, {"error": "That is not a pull request link."})
        return self.send_json(200, self.app.start(*parsed).state())

    def job(self, name: str) -> None:
        job = self.app.jobs.get(name)
        if job is not None:
            return self.send_json(200, job.state())
        entry = self.app.entry(name)
        if entry is not None:
            return self.send_json(200, {"name": name, "slug": entry.get("slug"), "number": entry.get("number"),
                                        "lines": [], "done": True, "error": "", "elapsed": 0})
        return self.send_json(404, {"error": "No map of that name is being made."})

    def model(self, name: str) -> None:
        path = self.app.file(name, ".json")
        if path is None:
            return self.send_json(404, {"error": "No analysis of that name here."})
        return self.send(200, path.read_bytes(), kind="application/json")

    def flat_map(self, name: str) -> None:
        path = self.app.file(name, ".html")
        if path is None:
            return self.send(404, "No map of that name here.")
        # Drawn again from its analysis (the JSON beside it, or the copy inside the file itself), so
        # every map has the current look.
        body = path.read_bytes()
        try:
            analysis = self.app.file(name, ".json")
            model = (json.loads(analysis.read_text(encoding="utf-8")) if analysis is not None
                     else model_of(body.decode("utf-8", errors="replace")))
            if model is not None:
                body = render(model).encode("utf-8")
        except (OSError, ValueError, KeyError, TypeError):
            pass  # the file as it was written
        # The map keeps its own policy, in the page; this adds that only this server's page may frame it.
        return self.send(200, body, kind=TYPES[".html"], policy="frame-ancestors 'self'")

    def add_to_log(self, body: dict) -> None:
        name = str(body.get("name", ""))
        entry = self.app.entry(name)
        if self.app.log is None or entry is None:
            return self.send_json(404, {"error": "There is no review log, or no map of that name."})
        url = f"https://github.com/{entry['slug']}/pull/{entry['number']}"
        try:
            reviewlog.add(self.app.log, url, bool(body.get("helped")), bool(body.get("wrong")),
                          str(body.get("note", ""))[:1000])
        except reviewlog.AlreadyLogged:
            pass  # the answer carries the line already there
        return self.send_json(200, {"row": self.app.log_row(name), "enabled": True})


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
                                             "link and its map builds.")
    ap.add_argument("--port", type=int, default=8765, help="port to listen on (default 8765, or a free one if taken)")
    ap.add_argument("--out-dir", type=Path, default=MAPS, help=f"where maps are saved (default {MAPS})")
    ap.add_argument("--log", type=Path, help="a review log to add a line to from each map "
                                             "(a Markdown table, made if it does not exist)")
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
