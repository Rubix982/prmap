"""`prmap serve`: only this computer and the printed link get in, and a pasted link becomes a map.

A stand-in for prmap writes the map, so these tests need no network."""

import http.client
import sys
import threading
import time
import urllib.parse

import pytest

from prmap import reviewlog, serve

FAKE_PRMAP = r'''
import sys, pathlib
url, out = sys.argv[1], pathlib.Path(sys.argv[2])
print("prmap: asking GitHub about it", file=sys.stderr, flush=True)
if url.endswith("/pull/13"):
    print("prmap: GitHub says no such pull request", file=sys.stderr)
    sys.exit(1)
out.write_text("<!DOCTYPE html><title>#5 Fake &amp; &lt;script&gt;alert(1)&lt;/script&gt;</title><p>the map</p>",
               encoding="utf-8")
'''


@pytest.fixture
def running(tmp_path):
    app = serve.App(tmp_path / "maps", log=tmp_path / "review-log.md",
                    command=lambda url, out: [sys.executable, "-c", FAKE_PRMAP, url, str(out)],
                    find_prs=lambda: [{"slug": "o/r", "number": 7, "title": "Waiting <for> you"}])
    server = serve.make_server(app, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app.waiting()
    app.prs_ready.wait(5)
    yield app
    server.shutdown()
    server.server_close()


def ask(app, method, path, *, form=None, host=None, cookie=True, origin=None):
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{app.port}"}
    if cookie:
        headers["Cookie"] = f"prmap{app.port}={app.token}"
    if origin:
        headers["Origin"] = origin
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    conn.request(method, path, body=body, headers=headers)
    r = conn.getresponse()
    return r.status, dict(r.getheaders()), r.read().decode("utf-8")


def wait_for_map(app, job_path):
    for _ in range(100):
        status, headers, body = ask(app, "GET", job_path)
        if status == 303 or "Could not map" in body:
            return status, headers, body
        time.sleep(0.1)
    raise AssertionError("the map was never made")


def test_answers_only_to_its_own_name(running):
    # A page on another domain that resolves to 127.0.0.1 sends its own Host.
    status, _, _ = ask(running, "GET", "/", host="attacker.example")
    assert status == 403


def test_needs_the_printed_key(running):
    assert ask(running, "GET", "/", cookie=False)[0] == 403
    assert ask(running, "GET", "/?key=wrong", cookie=False)[0] == 403
    status, headers, _ = ask(running, "GET", "/view/example?key=" + running.token, cookie=False)
    assert status == 303 and headers["Location"] == "/view/example"
    assert "HttpOnly" in headers["Set-Cookie"] and "SameSite=Strict" in headers["Set-Cookie"]


def test_refuses_forms_from_other_pages(running):
    status, _, _ = ask(running, "POST", "/make", form={"pr": "o/r#5"}, origin="https://attacker.example")
    assert status == 403
    assert not running.jobs


def test_a_bad_link_is_explained_and_kept(running):
    status, _, body = ask(running, "POST", "/make", form={"pr": "not a <link>"})
    assert status == 400
    assert "That is not a pull request link" in body
    assert 'value="not a &lt;link&gt;"' in body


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


def test_paste_wait_view_and_log(running):
    status, headers, _ = ask(running, "POST", "/make", form={"pr": "https://github.com/o/r/pull/5"},
                             origin=f"http://127.0.0.1:{running.port}")
    assert status == 303 and headers["Location"] == "/job/o_r_5.html"

    status, headers, _ = wait_for_map(running, "/job/o_r_5.html")
    assert headers["Location"] == "/view/o_r_5.html"

    status, _, body = ask(running, "GET", "/view/o_r_5.html")
    assert status == 200
    assert '<iframe src="/map/o_r_5.html"' in body
    assert "Fake &amp; &lt;script&gt;" in body and "<script>" not in body
    assert "Add to the review log" in body

    status, headers, body = ask(running, "GET", "/map/o_r_5.html")
    assert status == 200 and "the map" in body
    assert headers["Content-Security-Policy"] == "frame-ancestors 'self'"

    status, _, _ = ask(running, "POST", "/log",
                       form={"name": "o_r_5.html", "helped": "on", "note": "found a | caller"})
    assert status == 303
    [row] = reviewlog.rows(running.log)
    assert row[1:4] == ["[o/r#5](https://github.com/o/r/pull/5)", "yes", "no"]
    assert "In the review log: helped." in ask(running, "GET", "/view/o_r_5.html")[2]

    home = ask(running, "GET", "/")[2]
    assert "Maps made here" in home and 'href="/view/o_r_5.html"' in home
    assert "Waiting &lt;for&gt; you" in home


def test_a_failed_run_shows_why(running):
    ask(running, "POST", "/make", form={"pr": "o/r#13"})
    status, _, body = wait_for_map(running, "/job/o_r_13.html")
    assert status == 200
    assert "GitHub says no such pull request" in body
    assert ask(running, "GET", "/view/o_r_13.html")[0] == 404


@pytest.mark.parametrize("path", ["/map/index.json", "/map/..%2Findex.json", "/map/o_r_99.html",
                                  "/view/../index.json", "/map/.o_r_5.html.part"])
def test_serves_only_maps_it_made(running, path):
    assert ask(running, "GET", path)[0] == 404
