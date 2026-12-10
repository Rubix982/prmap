from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from pathlib import Path

TEMPLATE = Path(__file__).with_name("template.html")
MAIN_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)  # the one script tag with no attributes
DATA = re.compile(r'<script id="prmap-data" type="application/json">(.*?)</script>', re.S)


def model_of(page: str) -> dict | None:
    """The analysis a map file carries inside it, so the file can be drawn again with today's look."""
    m = DATA.search(page)
    if not m:
        return None
    try:
        model = json.loads(m.group(1))
    except ValueError:
        return None
    return model if isinstance(model, dict) and isinstance(model.get("meta"), dict) else None


def render(model: dict) -> str:
    data = json.dumps(model, separators=(",", ":"), ensure_ascii=False)
    # Keep the JSON from closing the script element or opening a comment. Both replacements
    # are valid JSON escapes, so the data still parses as the same values.
    data = data.replace("</", "<\\/").replace("<!--", "<\\u0021--")
    meta = model["meta"]
    title = meta.get("title") or "Pull request map"
    if meta.get("pr"):
        title = f"#{meta['pr']} {title}"
    page = TEMPLATE.read_text(encoding="utf-8")
    # The page shows other people's code. Its policy lets only prmap's own script run,
    # named by its hash, so text that slipped past escaping still could not execute.
    script = MAIN_SCRIPT.search(page).group(1)
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode()
    page = page.replace("__SCRIPT_HASH__", f"sha256-{digest}")
    return page.replace("__TITLE__", html.escape(title)).replace("__DATA__", data)
