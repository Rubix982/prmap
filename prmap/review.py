"""What reviewers found about one commit of a change, kept so the next map of that commit can show it: answers to
caller checks (checks.py), review comments set against the call graph (referee.py), and what a review session
looked at (coverage.py). One JSON file per repository and head commit, under ~/.cache/prmap/reviews (or
$PRMAP_REVIEWS). Nothing here leaves the computer."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


def folder() -> Path:
    return Path(os.environ.get("PRMAP_REVIEWS") or Path.home() / ".cache" / "prmap" / "reviews")


def path_for(meta: dict) -> Path:
    name = meta.get("slug") or meta.get("repo_name") or "repo"
    return folder() / f"{re.sub(r'[^A-Za-z0-9._-]+', '-', name).strip('-')}-{meta['head_sha'][:12]}.json"


def empty(meta: dict) -> dict:
    return {"head_sha": meta["head_sha"], "checks": {}, "claims": [], "coverage": None, "description": None,
            "findings": None}


def load(meta: dict) -> dict:
    p = path_for(meta)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty(meta)
    if not isinstance(data, dict) or data.get("head_sha") != meta["head_sha"]:
        return empty(meta)
    return {**empty(meta), **data}


def save(meta: dict, data: dict) -> Path:
    p = path_for(meta)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**data, "saved": time.strftime("%Y-%m-%d %H:%M")}, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def attach(model: dict, data: dict | None = None) -> dict:
    """The model with what was recorded for its head commit, for the page and the text to show; the model
    itself if nothing was."""
    data = load(model["meta"]) if data is None else data
    checks = [c for c in data.get("checks", {}).values() if c.get("verdict")]
    if not (checks or data.get("claims") or data.get("coverage") or data.get("description") or data.get("findings")):
        return model
    return {**model, "review": {"checks": checks, "claims": data.get("claims") or [],
                                "coverage": data.get("coverage"), "description": data.get("description"),
                                "findings": data.get("findings")}}


def summary(model: dict) -> str | None:
    """One line on what a map carries from reviews, for the terminal."""
    r = model.get("review")
    if not r:
        return None
    parts = []
    if r["checks"]:
        bad = sum(1 for c in r["checks"] if c["verdict"] == "problem")
        parts.append(f"{len(r['checks'])} caller checks ({bad} problem{'' if bad == 1 else 's'})")
    if r["claims"]:
        parts.append(f"{len(r['claims'])} review claims checked")
    if r["coverage"]:
        parts.append(f"what {r['coverage'].get('source', 'a review')} looked at")
    if r.get("description"):
        parts.append("the description set against the change")
    if r.get("findings"):
        parts.append(f"{len(r['findings']['items'])} review findings placed on the map")
    return "with " + ", ".join(parts)
