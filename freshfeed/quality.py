"""Channel quality: the inputs we can actually measure, the score, and the cache.

Owner decision (2026-11-30, design A): quality changes the **display order** of
the day's items, and a channel we have measured as poor can lose the last slot to
any other candidate. It never boosts a channel for being large, never excludes a
channel that nothing else can replace, and an unmeasured channel is never assumed
to be bad.

What is measured, and what it really means:

- subscribers — reach, not quality. From the innertube ``browse`` endpoint that
  discovery already uses (verified 2026-11-30); one request per channel, cached.
- channel age — a **lower bound** from the oldest video we have stored. YouTube
  no longer returns the join date to the WEB client, so this is labelled
  ``approx_oldest_upload`` rather than presented as the real thing.
- cross-links — how many distinct expansion seeds surfaced the channel, read
  from ``videos.bucket = 'related:<seed>'``. Local SQL, no network.
"""

from __future__ import annotations

import json
import math
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import db
from .config import Config, QualityConfig

_BROWSE_URL = "https://www.youtube.com/youtubei/v1/browse"
# Public web-client key, the same one discover.py ships with.
_CLIENT_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
_CLIENT_VERSION = "2.20240101.00.00"

_MULTIPLIER = {
    "k": 1_000,
    "m": 1_000_000,
    "b": 1_000_000_000,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
}

_NUMBER = re.compile(r"([\d][\d,.]*)\s*(k|m|b|thousand|million|billion)?")

AGE_SATURATION_DAYS = 1825.0  # five years
SUBS_SATURATION_LOG = 7.0  # 10^7 = 10M subscribers
CROSS_SATURATION = 6.0


def parse_subscribers(text: str | None) -> int | None:
    """Turn "15.6M subscribers" / "6.97 million" / "1,234" into a count.

    ``None`` when there is no number to read; ``0`` for the explicit "No
    subscribers" label, which is a real answer.
    """
    if not text:
        return None
    low = text.strip().lower()
    if "no subscribers" in low:
        return 0
    if "subscriber" not in low and "subscribers" not in low:
        return None
    match = _NUMBER.search(low)
    if not match:
        return None
    try:
        value = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    if match.group(2):
        value *= _MULTIPLIER[match.group(2)]
    if value < 0 or value != value:  # negative or NaN
        return None
    return int(round(value))


def _header_texts(data: dict) -> list[str]:
    """Texts from the channel's own header, never from a shelf of other channels."""
    header = data.get("header") or {}
    view_model = ((header.get("pageHeaderRenderer") or {}).get("content") or {}).get(
        "pageHeaderViewModel"
    ) or {}
    rows = (
        (view_model.get("metadata") or {}).get("contentMetadataViewModel") or {}
    ).get("metadataRows") or []
    out: list[str] = []
    for row in rows:
        for part in row.get("metadataParts") or []:
            text = (part.get("text") or {}).get("content")
            if text:
                out.append(text)
    if not out:
        # Older/layout-different response.
        legacy = (header.get("c4TabbedHeaderRenderer") or {}).get(
            "subscriberCountText"
        ) or {}
        text = legacy.get("simpleText")
        if text:
            out.append(text)
    return out


def subscribers_from_json(data: dict) -> int | None:
    for text in _header_texts(data):
        if "subscriber" in text.lower():
            return parse_subscribers(text)
    return None


def fetch_subscribers(channel_id: str, timeout: int = 20) -> int | None:
    """One innertube browse call. Raises on a transport error; returns None when
    the response simply carries no subscriber count."""
    from . import discover  # local import: keeps module import order simple

    body = {
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": _CLIENT_VERSION,
                "hl": "en",
                "gl": "US",
            }
        },
        "browseId": channel_id,
    }
    data = discover._http_post_json(
        f"{_BROWSE_URL}?key={_CLIENT_KEY}", json.dumps(body).encode(), timeout
    )
    return subscribers_from_json(data)


def cross_links(conn: sqlite3.Connection, channel_id: str) -> int:
    """Distinct expansion seeds that surfaced this channel."""
    row = conn.execute(
        "SELECT COUNT(DISTINCT bucket) FROM videos "
        "WHERE channel_id = ? AND bucket LIKE 'related:%'",
        (channel_id,),
    ).fetchone()
    return int(row[0] or 0)


def age_days(
    conn: sqlite3.Connection, channel_id: str, now: datetime
) -> tuple[int | None, str]:
    """Lower bound on channel age, from the oldest upload we have stored."""
    row = conn.execute(
        "SELECT MIN(published_at) FROM videos "
        "WHERE channel_id = ? AND published_at IS NOT NULL",
        (channel_id,),
    ).fetchone()
    oldest = row[0] if row else None
    if not oldest:
        return None, "unknown"
    try:
        then = datetime.fromisoformat(str(oldest).replace("Z", "+00:00"))
    except ValueError:
        return None, "unknown"
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    days = int((now - then).total_seconds() // 86400)
    if days < 0:
        return None, "unknown"
    return days, "approx_oldest_upload"


def score(
    subs: int | None, age: int | None, cross: int | None, qc: QualityConfig
) -> tuple[float | None, float]:
    """Weighted mean over the inputs that are known, plus the weight they carry.

    Unknown inputs are *left out* rather than scored 0.5: a flat midpoint would
    let an unmeasured channel out-rank a channel we measured and found weak.
    The second return value is the coverage (sum of known weights, 0..1), so a
    score resting on one guessed input is never presented as if it were measured.
    """
    parts: list[tuple[float, float]] = []
    if subs is not None:
        parts.append(
            (qc.subs_weight, min(1.0, math.log10(max(subs, 100)) / SUBS_SATURATION_LOG))
        )
    if age is not None:
        parts.append((qc.age_weight, min(1.0, age / AGE_SATURATION_DAYS)))
    if cross is not None:
        parts.append((qc.cross_weight, min(1.0, cross / CROSS_SATURATION)))
    if not parts:
        return None, 0.0
    total = sum(w for w, _ in parts)
    if total <= 0:
        return None, 0.0
    return sum(w * v for w, v in parts) / total, total


def store(
    conn: sqlite3.Connection,
    channel_id: str,
    qc: QualityConfig,
    now: datetime,
    subs: int | None,
    age: int | None,
    age_source: str,
    cross: int | None,
) -> float | None:
    quality, coverage = score(subs, age, cross, qc)
    db.set_channel_quality(
        conn,
        channel_id,
        subscribers=subs,
        quality=quality,
        coverage=coverage,
        cross_links=cross,
        age_days=age,
        age_source=age_source,
        at=now.isoformat(),
    )
    return quality


def pending(
    conn: sqlite3.Connection,
    qc: QualityConfig,
    now: datetime,
    day: str | None = None,
) -> list[str]:
    """Channels whose quality is stale or missing, most useful first.

    Channels already on today's page come first: their score is what the display
    order shows, so measuring them is what makes the feature visible. Unserved
    candidates follow, since they are what the next run will weigh.
    """
    cutoff = (now - timedelta(days=qc.refresh_days)).isoformat()
    rows = conn.execute(
        """
        SELECT c.channel_id,
               EXISTS (SELECT 1 FROM videos v
                        WHERE v.channel_id = c.channel_id
                          AND v.served_on = ?) AS on_page
          FROM channels c
         WHERE (c.quality_at IS NULL OR c.quality_at < ?)
           AND EXISTS (
                 SELECT 1 FROM videos v
                  WHERE v.channel_id = c.channel_id
                    AND (v.served_on = ? OR (v.served_on IS NULL AND v.dismissed = 0)))
         ORDER BY on_page DESC, c.quality_at IS NOT NULL, c.added_at, c.channel_id
         LIMIT ?
        """,
        (day, cutoff, day, qc.max_lookups),
    ).fetchall()
    return [r["channel_id"] for r in rows]


def refresh(
    conn: sqlite3.Connection,
    cfg: Config,
    limiter=None,
    now: datetime | None = None,
    fetch=None,
    day: str | None = None,
) -> dict[str, int]:
    """Fill in quality for as many stale channels as the budget allows.

    Quality is the lowest-priority caller of YouTube: it paces itself, spends the
    shared daily budget, and **stops at the first failure**. One 403 means the IP
    is being throttled, and grinding through the rest with three retries and
    5/15/45 s backoff each only deepens the block. Unmeasured channels are
    neutral, so stopping early costs nothing.

    ``fetch`` is injectable for tests.
    """
    qc = cfg.quality
    stats = {"looked_up": 0, "measured": 0, "skipped": 0}
    if not qc.enabled:
        return stats
    now = now or datetime.now(timezone.utc)
    fetch = fetch or (lambda cid: fetch_subscribers(cid, cfg.fetch_timeout))
    daily = getattr(limiter, "daily", None)
    delay = getattr(limiter, "request_delay", 1.5)
    jitter = getattr(limiter, "request_jitter", 0.0)
    budget = getattr(limiter, "budget", qc.max_lookups)

    for channel_id in pending(conn, qc, now, day=day):
        if getattr(limiter, "blocked", False) or stats["looked_up"] >= budget:
            stats["skipped"] += 1
            continue
        if daily is not None and not daily.spend():
            stats["skipped"] += 1
            continue
        if limiter is not None:
            time.sleep(delay + random.uniform(0, jitter))
        try:
            subs = fetch(channel_id)
        except Exception:  # blocked / throttled / network: stop the whole refresh
            stats["skipped"] += 1
            if limiter is not None:
                limiter.blocked = True
            break
        stats["looked_up"] += 1
        age, age_source = age_days(conn, channel_id, now)
        cross = cross_links(conn, channel_id)
        if store(conn, channel_id, qc, now, subs, age, age_source, cross) is not None:
            stats["measured"] += 1
    conn.commit()
    return stats
