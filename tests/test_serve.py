"""`prmap serve`: only this computer and the printed link get in, changes must be JSON from the page
itself, and a pasted link becomes a map the page can fetch.

A stand-in for prmap writes the map and its analysis, so these tests need no network."""

import http.client
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from prmap import reviewlog, serve

STATIC = Path(serve.__file__).parent / "static"

FAKE_PRMAP = r'''
import json, sys, pathlib
url, out = sys.argv[1], pathlib.Path(sys.argv[2])
print("prmap: asking GitHub about it", file=sys.stderr, flush=True)
if url.endswith("/pull/13"):
    print("prmap: GitHub says no such pull request", file=sys.stderr)
    sys.exit(1)
out.write_text("<!DOCTYPE html><title>#5 Fake &amp; &lt;script&gt;alert(1)&lt;/script&gt;</title><p>the map</p>",
               encoding="utf-8")
out.with_suffix(".json").write_text(json.dumps({"meta": {"title": "Fake & <script>"}, "boxes": []}), encoding="utf-8")
'''


@pytest.fixture
def running(tmp_path):
    app = serve.App(tmp_path / "maps", log=tmp_path / "review-log.md",
                    command=lambda url, out: [sys.executable, "-c", FAKE_PRMAP, url, str(out)],
                    find_prs=lambda: [{"slug": "o/r", "number": 7, "title": "Waiting <for> you"}])
    server = serve.make_server(app, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app.waiting()
    app.prs_ready.wait(5)
    yield app
    server.shutdown()
    server.server_close()


def ask(app, method, path, *, body=None, host=None, cookie=True, origin="own", kind="application/json"):
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{app.port}"}
    if cookie:
        headers["Cookie"] = f"prmap{app.port}={app.token}"
    if origin == "own":
        origin = f"http://127.0.0.1:{app.port}"
    if origin:
        headers["Origin"] = origin
    data = None
    if body is not None:
        data = json.dumps(body) if kind == "application/json" else body
        headers["Content-Type"] = kind
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    return r.status, dict(r.getheaders()), r.read().decode("utf-8")


def finish(app, name):
    for _ in range(100):
        status, _, body = ask(app, "GET", f"/api/job/{name}")
        state = json.loads(body)
        if state["done"]:
            return state
        time.sleep(0.1)
    raise AssertionError("the map was never made")


def test_answers_only_to_its_own_name(running):
    # A page on another domain that resolves to 127.0.0.1 sends its own Host.
    assert ask(running, "GET", "/", host="attacker.example")[0] == 403


def test_needs_the_printed_key(running):
    assert ask(running, "GET", "/", cookie=False)[0] == 403
    assert ask(running, "GET", "/api/state", cookie=False)[0] == 403
    assert ask(running, "GET", "/?key=wrong", cookie=False)[0] == 403
    status, headers, _ = ask(running, "GET", "/?key=" + running.token, cookie=False)
    assert status == 303 and headers["Location"] == "/"
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]


@pytest.mark.parametrize("origin, kind, expected", [
    ("https://attacker.example", "application/json", 403),
    (None, "application/json", 403),  # no Origin: not from the page
    ("own", "application/x-www-form-urlencoded", 400),  # what a form on another site could send
    ("own", "text/plain", 400),
])
def test_changes_only_from_the_page_itself(running, origin, kind, expected):
    body = {"pr": "o/r#5"} if kind == "application/json" else "pr=o%2Fr%235"
    assert ask(running, "POST", "/api/make", body=body, origin=origin, kind=kind)[0] == expected
    assert not running.jobs


def test_a_bad_link_is_refused_with_a_reason(running):
    status, _, body = ask(running, "POST", "/api/make", body={"pr": "not a <link>"})
    assert status == 400 and json.loads(body)["error"] == "That is not a pull request link."


@pytest.mark.parametrize("text, expected", [
    ("https://github.com/pallets/flask/pull/5918", ("pallets/flask", 5918)),
    ("github.com/pallets/flask/pull/5918/files#diff-1", ("pallets/flask", 5918)),
    ("  pallets/flask#5918 ", ("pallets/flask", 5918)),
    ("https://github.com/pallets/flask/pull/5918abc", None),
    ("https://github.com/-x/flask/pull/1", None),
    ("pallets/flask#0", None),
    ("https://gitlab.com/o/r/pull/1", None),
    ("o/..#1", None),
])
def test_reads_pr_links(text, expected):
    assert serve.parse_pr(text) == expected


def test_paste_wait_fetch_and_log(running):
    status, _, body = ask(running, "POST", "/api/make", body={"pr": "https://github.com/o/r/pull/5"})
    assert status == 200 and json.loads(body)["name"] == "o_r_5"
    state = finish(running, "o_r_5")
    assert state["error"] == "" and state["lines"] == ["asking GitHub about it"]

    status, headers, body = ask(running, "GET", "/api/model/o_r_5")
    assert status == 200 and headers["Content-Type"] == "application/json"
    assert json.loads(body)["meta"]["title"] == "Fake & <script>"

    status, headers, body = ask(running, "GET", "/map/o_r_5")
    assert status == 200
    assert headers["Content-Security-Policy"] == "frame-ancestors 'self'"

    home = json.loads(ask(running, "GET", "/api/state")[2])
    assert [m["name"] for m in home["maps"]] == ["o_r_5"]
    assert home["maps"][0]["title"] == "Fake & <script>alert(1)</script>"
    assert home["waiting"] == [{"slug": "o/r", "number": 7, "title": "Waiting <for> you", "name": "o_r_7", "made": False}]

    assert json.loads(ask(running, "GET", "/api/log/o_r_5")[2]) == {"row": None, "enabled": True}
    status, _, body = ask(running, "POST", "/api/log", body={"name": "o_r_5", "helped": True, "note": "a | caller"})
    assert status == 200
    [row] = reviewlog.rows(running.log)
    assert row[1:4] == ["[o/r#5](https://github.com/o/r/pull/5)", "yes", "no"]
    assert json.loads(body)["row"] == row


def test_a_failed_run_says_why(running):
    ask(running, "POST", "/api/make", body={"pr": "o/r#13"})
    state = finish(running, "o_r_13")
    assert state["error"] == "GitHub says no such pull request"
    assert ask(running, "GET", "/api/model/o_r_13")[0] == 404


@pytest.mark.parametrize("path", ["/map/index", "/map/..%2Findex.json", "/map/o_r_99", "/api/model/../index",
                                  "/api/model/.o_r_5.part", "/static/../serve.py", "/static/.hidden.js",
                                  "/static/three.js", "/api/model/index"])
def test_serves_only_what_it_should(running, path):
    assert ask(running, "GET", path)[0] == 404


def test_the_page_and_its_script_policy(running):
    status, headers, body = ask(running, "GET", "/")
    assert status == 200 and '<script type="module" src="/static/app.js">' in body
    policy = headers["Content-Security-Policy"]
    assert "script-src 'self'" in policy and "unsafe" not in policy.replace("style-src 'self'", "")
    for name in ("app.js", "app.css"):
        assert ask(running, "GET", f"/static/{name}")[0] == 200
    assert "frame-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert json.loads(ask(running, "GET", "/api/model/example")[2])["meta"]["repo_name"] == "demo-shop"


def test_the_page_never_parses_pr_text_as_html():
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "outerHTML" not in script


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node to check the script's syntax")
def test_the_script_parses():
    r = subprocess.run(["node", "--check", str(STATIC / "app.js")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
