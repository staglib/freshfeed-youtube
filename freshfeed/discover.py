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
import urllib.error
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
    limiter: "YoutubeLimiter | None" = None,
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

    def make_request() -> dict:
        return _http_post_json(
            f"{SEARCH_URL}?key={CLIENT_KEY}", json.dumps(body).encode(), timeout
        )

    if limiter is not None:
        return limiter.call("search", make_request)
    return make_request()


class Blocked(RuntimeError):
    """YouTube is blocking this IP; stop this source for the run."""

    def __init__(self, source: str):
        self.source = source
        super().__init__(f"{source}: YouTube blocked this IP")


class BudgetExhausted(RuntimeError):
    """The shared per-run request budget is spent."""

    def __init__(self, source: str):
        self.source = source
        super().__init__(f"{source}: request budget reached")


class DailyBudgetExhausted(RuntimeError):
    """The shared per-day request cap is spent; stop fetching for today."""

    def __init__(self, used: int, cap: int):
        self.used = used
        self.cap = cap
        super().__init__(f"daily request budget reached ({used}/{cap})")


class DailyBudget:
    """Persistent per-day cap shared across every YouTube request path.

    ``get`` and ``bump`` are bound by the caller to durable storage (the
    database ``rules`` table); ``spend`` returns False once the day's cap is
    reached, otherwise it records a request and returns True.  This is the
    anti-throttling guard: a burst of requests from one IP is what gets that IP
    flagged, and the throttle then breaks playback in FreeTube, so repeated runs
    on the same day must not keep hammering YouTube.
    """

    def __init__(self, get, bump, cap: int):
        self._get = get
        self._bump = bump
        self.cap = cap

    def used(self) -> int:
        try:
            return int(self._get() or 0)
        except (TypeError, ValueError):
            return 0

    def left(self) -> int:
        return max(0, self.cap - self.used())

    def spend(self) -> bool:
        if self.used() >= self.cap:
            return False
        self._bump()
        return True


class _BlockedResponse(Exception):
    """A single request came back blocked (403/429 or a block page)."""


def _is_blocked_body(raw: str) -> bool:
    """True only for YouTube's block page, not for the word "blocked" anywhere.

    A channel page or a video description can legitimately contain "blocked"
    (titles, country restrictions, a channel called "Blocked"), and treating
    that as a block stops the whole source for the run. The check therefore
    requires a block-page phrase, or "blocked" together with "try again".
    """
    low = raw.lower()
    if "your access to youtube was blocked" in low:
        return True
    if "unavailable, try again" in low:
        return True
    return "blocked" in low and "try again" in low


class YoutubeLimiter:
    """One place that decides when to stop asking YouTube.

    Jittered delay before every request (``base + uniform(0, jitter)``),
    exponential backoff (5/15/45 s) on a 403/429 or a blocked body, and a
    shared per-run budget across search and related lookups.
    """

    BACKOFF = (5, 15, 45)

    def __init__(
        self,
        request_delay: float = 1.2,
        request_jitter: float = 1.8,
        request_budget: int = 40,
        daily: "DailyBudget | None" = None,
    ):
        self.request_delay = request_delay
        self.request_jitter = request_jitter
        self.budget = request_budget
        self.used = 0
        self.blocked = False
        self.daily = daily

    def delay(self) -> None:
        """Sleep the jittered pre-request delay."""
        time.sleep(self.request_delay + random.uniform(0, self.request_jitter))

    def call(self, source: str, make_request):
        """Run one request (with delay, budget and backoff).

        Returns ``make_request()`` on success.  Raises :class:`Blocked` after
        three blocked responses (backing off 5/15/45 s), or
        :class:`BudgetExhausted` when the budget is spent.
        """
        if self.blocked:
            raise Blocked(source)
        if self.daily is not None and not self.daily.spend():
            raise DailyBudgetExhausted(self.daily.used(), self.daily.cap)
        if self.used >= self.budget:
            raise BudgetExhausted(source)
        self.delay()
        self.used += 1
        for attempt in range(3):
            try:
                return make_request()
            except _BlockedResponse:
                time.sleep(self.BACKOFF[attempt])
        self.blocked = True
        raise Blocked(source)


def _http_post_json(url: str, body: bytes, timeout: int) -> dict:
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise _BlockedResponse() from exc
        raise
    if _is_blocked_body(raw):
        raise _BlockedResponse()
    return json.loads(raw)


def discover(
    specs, limiter: "YoutubeLimiter | None" = None
) -> tuple[list[Found], list[str]]:
    """Query every spec once, tolerating per-query date/params/region overrides.

    A spec is any object carrying ``query``/``bucket`` attributes (a
    ``QuerySpec`` or a generated ``queries.Query``); ``bucket_kind`` defaults to
    ``pinned``.  One failed query must not stop the rest, but the failures are
    reported so the run log can distinguish "nothing new" from "broken source".
    A block or an exhausted budget stops the whole source.
    """
    out: list[Found] = []
    errors: list[str] = []
    for spec in specs:
        query = getattr(spec, "query", None)
        bucket = getattr(spec, "bucket", None) or "query"
        bucket_kind = getattr(spec, "bucket_kind", "pinned")
        date_range = getattr(spec, "date_range", "week") or "week"
        params = getattr(spec, "params", None)
        gl = getattr(spec, "gl", "CA") or "CA"
        hl = getattr(spec, "hl", "en") or "en"
        try:
            payload = search(
                query, date_range, params=params, gl=gl, hl=hl, limiter=limiter
            )
            out.extend(parse_search(payload, bucket, bucket_kind=bucket_kind))
        except (Blocked, BudgetExhausted, DailyBudgetExhausted) as exc:
            errors.append(str(exc))
            break
        except Exception as exc:  # noqa: BLE001 - a failed query is an empty bucket
            errors.append(f"{bucket}:{type(exc).__name__}")
    return out, errors
