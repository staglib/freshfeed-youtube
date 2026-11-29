"""Discovery: find videos and channels outside the subscription list.

Uses YouTube's own search endpoint (the one the web player calls). No Google
Cloud project, no API key. Only the date-window filters are used, because the
"sort by upload date" parameter was removed in 2026; results are ordered locally.
"""

from __future__ import annotations

import json
import random
import re
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

SEARCH_URL = "https://www.youtube.com/youtubei/v1/search"
# Public web-client key, the same one the browser build ships with.
CLIENT_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
CLIENT_VERSION = "2.20241126.01.00"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"
)

# Protobuf-encoded search filters ("this week", "this month").
DATE_PARAMS = {"week": "EgIIAw==", "month": "EgIIBA=="}

AGE = re.compile(r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago", re.I)
UNIT = {
    "second": 1 / 86400,
    "minute": 1 / 1440,
    "hour": 1 / 24,
    "day": 1,
    "week": 7,
    "month": 30,
    "year": 365,
}


@dataclass
class Found:
    video_id: str
    title: str
    channel_id: str | None
    channel_name: str | None
    published_at: str | None
    bucket: str
    is_short: int = 0
    bucket_kind: str = "pinned"


@dataclass
class QuerySpec:
    """One search query with its date/filter/region parameters.

    ``params`` (a protobuf filter token) overrides ``date_range`` when set.
    """

    query: str
    bucket: str
    bucket_kind: str = "pinned"
    date_range: str = "week"
    params: str | None = None
    gl: str = "CA"
    hl: str = "en"


def parse_age(text: str, now: datetime) -> str | None:
    match = AGE.search(text or "")
    if not match:
        return None
    amount = float(match.group(1)) * UNIT[match.group(2).lower()]
    return (now - timedelta(days=amount)).replace(microsecond=0).isoformat()


def _walk(node, key, out):
    if isinstance(node, dict):
        if key in node:
            out.append(node[key])
        for value in node.values():
            _walk(value, key, out)
    elif isinstance(node, list):
        for value in node:
            _walk(value, key, out)


def parse_length(text: str) -> int | None:
    """'3:45' -> 225 seconds. None for live/unknown durations."""
    parts = (text or "").strip().split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


def parse_search(
    payload: dict,
    bucket: str,
    now: datetime | None = None,
    bucket_kind: str = "pinned",
) -> list[Found]:
    now = now or datetime.now(timezone.utc)
    renderers: list[dict] = []
    _walk(payload, "videoRenderer", renderers)

    found: list[Found] = []
    for item in renderers:
        video_id = item.get("videoId")
        if not video_id or len(video_id) != 11:
            continue
        title = "".join(
            r.get("text", "") for r in item.get("title", {}).get("runs", [])
        )
        channel_name = None
        channel_id = None
        for text_key in ("ownerText", "longBylineText", "shortBylineText"):
            runs = item.get(text_key, {}).get("runs") or []
            if not runs:
                continue
            channel_name = runs[0].get("text")
            browse = (
                runs[0]
                .get("navigationEndpoint", {})
                .get("browseEndpoint", {})
                .get("browseId")
            )
            if browse and browse.startswith("UC"):
                channel_id = browse
            if channel_id:
                break
        # Rows without a parseable age keep published_at = None; they are NOT
        # invented, only ranked later by first_seen with date_source='first_seen'.
        published = parse_age(
            item.get("publishedTimeText", {}).get("simpleText", ""), now
        )
        length = parse_length(item.get("lengthText", {}).get("simpleText", ""))
        # A one-minute ceiling is the only signal the search payload gives about
        # short-form; Shorts otherwise hide in ordinary videoRenderer entries.
        is_short = 1 if length is not None and length <= 60 else 0
        found.append(
            Found(
                video_id=video_id,
                title=title.strip() or "(untitled)",
                channel_id=channel_id,
                channel_name=channel_name,
                published_at=published,
                bucket=bucket,
                is_short=is_short,
                bucket_kind=bucket_kind,
            )
        )
    return found


def search(
    query: str,
    date_range: str = "week",
    params: str | None = None,
    gl: str = "CA",
    hl: str = "en",
    timeout: int = 20,
) -> dict:
    body = {
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": CLIENT_VERSION,
                "hl": hl,
                "gl": gl,
            }
        },
        "query": query,
        "params": params or DATE_PARAMS.get(date_range, DATE_PARAMS["week"]),
    }
    req = urllib.request.Request(
        f"{SEARCH_URL}?key={CLIENT_KEY}",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def discover(specs, delay: float = 0.4) -> tuple[list[Found], list[str]]:
    """Query every spec once, tolerating per-query date/params/region overrides.

    A spec is any object carrying ``query``/``bucket`` attributes (a
    ``QuerySpec`` or a generated ``queries.Query``); ``bucket_kind`` defaults to
    ``pinned``.  One failed query must not stop the rest, but the failures are
    reported so the run log can distinguish "nothing new" from "broken source".
    """
    out: list[Found] = []
    errors: list[str] = []
    for index, spec in enumerate(specs):
        query = getattr(spec, "query", None)
        bucket = getattr(spec, "bucket", None) or "query"
        bucket_kind = getattr(spec, "bucket_kind", "pinned")
        date_range = getattr(spec, "date_range", "week") or "week"
        params = getattr(spec, "params", None)
        gl = getattr(spec, "gl", "CA") or "CA"
        hl = getattr(spec, "hl", "en") or "en"
        try:
            payload = search(query, date_range, params=params, gl=gl, hl=hl)
            out.extend(parse_search(payload, bucket, bucket_kind=bucket_kind))
        except Exception as exc:  # noqa: BLE001 - a failed query is an empty bucket
            errors.append(f"{bucket}:{type(exc).__name__}")
        if index < len(specs) - 1:
            time.sleep(delay + random.uniform(0, delay / 2))
    return out, errors
