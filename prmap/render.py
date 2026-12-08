from __future__ import annotations

import html
import json
from pathlib import Path

TEMPLATE = Path(__file__).with_name("template.html")


def render(model: dict) -> str:
    data = json.dumps(model, separators=(",", ":"), ensure_ascii=False)
    # Keep the JSON from closing the script element or opening a comment.
    data = data.replace("</", "<\\/").replace("<!--", "<\\!--")
    meta = model["meta"]
    title = meta.get("title") or "Pull request map"
    if meta.get("pr"):
        title = f"#{meta['pr']} {title}"
    page = TEMPLATE.read_text(encoding="utf-8")
    return page.replace("__TITLE__", html.escape(title)).replace("__DATA__", data)
