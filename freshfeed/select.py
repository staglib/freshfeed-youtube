"""Selection: turn candidate rows into today's bounded, novelty-enforced list."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import db, lang
from .config import Config


@dataclass
class Pick:
    video_id: str
    channel_id: str
    channel_name: str | None
    title: str
    published_at: str | None
    views: int | None
    bucket: str
    pool: str
    # Extra context for the page. Optional so selection code is unchanged.
    band: str | None = None
    source: str | None = None
    affinity: float | None = None
    duration_s: int | None = None
    lang: str | None = None
    channel_watch_count: int | None = None
    channel_last_watched_at: str | None = None
    # Channel quality, display-only (design A). None = not measured.
    quality: float | None = None


@dataclass
class Selection:
    items: list[Pick] = field(default_factory=list)
    pool_a_available: int = 0
    pool_b_available: int = 0
    pool_a_used: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def pool_a_share(self) -> float:
        return self.pool_a_used / len(self.items) if self.items else 0.0


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def candidates(
    conn: sqlite3.Connection, cfg: Config, now: datetime, day: str
) -> list[sqlite3.Row]:
    published_cutoff = (now - timedelta(days=cfg.max_age_days)).isoformat()
    rows = conn.execute(
        """
        SELECT v.video_id, v.channel_id, v.title, v.published_at, v.views,
               COALESCE(v.bucket, c.bucket, 'unassigned') AS bucket,
               c.name AS channel_name, c.last_watched_at
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
         WHERE v.served_on IS NULL
           AND v.dismissed = 0
           AND v.is_short = 0
           AND v.published_at IS NOT NULL
           AND v.published_at >= ?
           AND NOT EXISTS (SELECT 1 FROM watched w WHERE w.video_id = v.video_id)
           AND NOT EXISTS (SELECT 1 FROM dismissed d WHERE d.video_id = v.video_id)
           AND COALESCE((SELECT f.verdict FROM feedback f
                          WHERE f.channel_id = v.channel_id
                          ORDER BY f.ts DESC, f.rowid DESC LIMIT 1), '') <> 'down'

           AND NOT EXISTS (
                 SELECT 1 FROM videos s
                  WHERE s.channel_id = v.channel_id AND s.served_on = ?)
         ORDER BY v.published_at DESC
        """,
        (published_cutoff, day),
    ).fetchall()
    languages = cfg.filters.languages
    if languages:
        rows = [
            r for r in rows if allowed_row(conn, r["video_id"], r["title"], languages, r["channel_id"])
        ]
    return rows


def select(
    conn: sqlite3.Connection,
    cfg: Config,
    now: datetime | None = None,
    target: int | None = None,
    day: str | None = None,
) -> Selection:
    now = now or datetime.now(timezone.utc)
    day = day or datetime.now().strftime("%Y-%m-%d")
    watched_cutoff = now - timedelta(days=cfg.lookback_days)
    rows = candidates(conn, cfg, now, day)

    pool_a: list[sqlite3.Row] = []
    pool_b: list[sqlite3.Row] = []
    for row in rows:
        last = _dt(row["last_watched_at"])
        if last is None or last < watched_cutoff:
            pool_a.append(row)
        else:
            pool_b.append(row)

    result = Selection(pool_a_available=len(pool_a), pool_b_available=len(pool_b))

    target = cfg.target_items if target is None else target
    want_a = math.ceil(target * cfg.min_unwatched_pct)

    def take(source: list[sqlite3.Row], budget: int, pool: str) -> None:
        per_channel: dict[str, int] = {}
        per_bucket: dict[str, int] = {}
        for pick in result.items:
            per_channel[pick.channel_id] = per_channel.get(pick.channel_id, 0) + 1
            per_bucket[pick.bucket] = per_bucket.get(pick.bucket, 0) + 1
        for row in source:
            if budget <= 0:
                return
            if per_channel.get(row["channel_id"], 0) >= cfg.max_per_channel:
                continue
            # Bucket caps only apply to real buckets; 'unassigned' is not a topic
            # and must not throttle the whole feed.
            if (
                row["bucket"] != "unassigned"
                and per_bucket.get(row["bucket"], 0) >= cfg.max_per_bucket
            ):
                continue
            result.items.append(
                Pick(
                    video_id=row["video_id"],
                    channel_id=row["channel_id"],
                    channel_name=row["channel_name"],
                    title=row["title"],
                    published_at=row["published_at"],
                    views=row["views"],
                    bucket=row["bucket"],
                    pool=pool,
                )
            )
            per_channel[row["channel_id"]] = per_channel.get(row["channel_id"], 0) + 1
            per_bucket[row["bucket"]] = per_bucket.get(row["bucket"], 0) + 1
            budget -= 1
            if pool == "A":
                result.pool_a_used += 1

    take(pool_a, want_a, "A")
    take(pool_b, target - len(result.items), "B")
    if len(result.items) < target:
        # Pool A may still have supply; spend the leftover budget there rather
        # than leaving the day short.
        take(pool_a, target - len(result.items), "A")

    if result.pool_a_used < want_a:
        result.warnings.append(
            f"pool A short: {result.pool_a_used}/{want_a} slots filled "
            f"({result.pool_a_available} available)"
        )
    if len(result.items) < target:
        result.warnings.append(f"only {len(result.items)}/{target} items available")

    result.items.sort(key=lambda p: p.published_at or "", reverse=True)
    return result


def allowed_row(
    conn: sqlite3.Connection,
    video_id: str,
    title: str,
    languages,
    channel_id: str | None = None,
) -> bool:
    """Language gate for one video.

    Precedence: the video's own cached answer, then a channel prior (a shortcut
    that fills in when the video has no answer), then the title heuristic. A
    channel marked mixed never supplies a prior, so a bilingual channel cannot
    hide a video behind one of its languages.
    """
    if not languages:
        return True
    checked, code = db.video_lang(conn, video_id)
    if checked:
        if code:
            return code in languages
        # YouTube reported no language: judge the title strictly.
        return lang.allowed(title, languages, strict=True)
    if channel_id:
        prior, mixed = db.channel_lang(conn, channel_id)
        if prior and not mixed:
            return prior in languages
    return lang.allowed(title, languages)


def mark_served(conn: sqlite3.Connection, picks: list[Pick], day: str) -> None:
    conn.executemany(
        "UPDATE videos SET served_on = ?, served_pool = ? WHERE video_id = ?",
        [(day, p.pool, p.video_id) for p in picks],
    )
    # Record the serving in `watched` too, so the dedupe record is complete even
    # if served_on were ever cleared. origin='served' distinguishes it from a
    # real watch.
    conn.executemany(
        "INSERT OR IGNORE INTO watched (video_id, watched_at, origin) VALUES (?, ?, 'served')",
        [(p.video_id, day) for p in picks],
    )


def picks_for_day(conn: sqlite3.Connection, day: str, languages=None) -> list[Pick]:
    """Everything served on a given local day, newest first.

    Rendering from this (rather than from the current run's picks) keeps the page
    complete when the timer runs twice in one day. ``languages`` filters the
    served items by language (None/empty = no filter).
    """
    rows = conn.execute(
        """
        SELECT v.video_id, v.channel_id, v.title, v.published_at, v.views,
               COALESCE(v.served_pool, '?') AS pool,
               COALESCE(v.bucket, c.bucket, 'unassigned') AS bucket,
               c.name AS channel_name,
               v.band, v.source, v.affinity, v.duration_s,
               l.code AS lang,
               c.watch_count AS channel_watch_count,
               c.last_watched_at AS channel_last_watched_at,
               c.quality AS channel_quality
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
          LEFT JOIN video_lang l ON l.video_id = v.video_id
         WHERE v.served_on = ?
         ORDER BY v.published_at DESC
        """,
        (day,),
    ).fetchall()
    if languages:
        rows = [
            r for r in rows if allowed_row(conn, r["video_id"], r["title"], languages, r["channel_id"])
        ]
    return order_for_display(
        [
            Pick(
                video_id=r["video_id"],
                channel_id=r["channel_id"],
                channel_name=r["channel_name"],
                title=r["title"],
                published_at=r["published_at"],
                views=r["views"],
                bucket=r["bucket"],
                pool=r["pool"],
                band=r["band"],
                source=r["source"],
                affinity=r["affinity"],
                duration_s=r["duration_s"],
                lang=(r["lang"] or None),
                channel_watch_count=r["channel_watch_count"],
                channel_last_watched_at=r["channel_last_watched_at"],
                quality=r["channel_quality"],
            )
            for r in rows
        ]
    )


def order_for_display(items: list[Pick]) -> list[Pick]:
    """Apply the quality display order (design A): better-measured channels first.

    Selection has already happened, so this changes only the order the page
    shows. Newest-first is the tie-break, and unmeasured channels sort last
    rather than being treated as bad.
    """
    items = sorted(items, key=lambda p: p.published_at or "", reverse=True)
    if any(p.quality is not None for p in items):
        items.sort(key=lambda p: (p.quality is None, -(p.quality or 0.0)))
    return items
