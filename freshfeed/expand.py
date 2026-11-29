"""Related-video expansion: grow the pool one horizontal hop at a time.

For each seed (up to ``[expand] seeds``, adjacent-band served items), one
``youtubei/v1/next`` call returns the watch-page "related" shelf.  The WEB
client yields ``lockupViewModel`` entries (``contentId`` + nested metadata);
when a response has none, the seed is retried once with the embedded
``TVHTML5_SIMPLY_EMBEDDED_PLAYER`` client, which yields ``compactVideoRenderer``.

Only candidates whose channel is unknown or inactive are kept — that is what
makes the hop horizontal rather than a re-serve of channels you already poll
(the ``[expand] require_unseen_channel`` flag turns this filter off).
The request, client key, and age/length parsers are reused from
:mod:`freshfeed.discover`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import db
from .discover import (
    CLIENT_KEY,
    CLIENT_VERSION,
    USER_AGENT,
    Blocked,
    BudgetExhausted,
    Found,
    YoutubeLimiter,
    _http_post_json,
    _walk,
    parse_age,
    parse_length,
)

NEXT_URL = "https://www.youtube.com/youtubei/v1/next"
EMBEDDED_CLIENT = "TVHTML5_SIMPLY_EMBEDDED_PLAYER"
EMBEDDED_VERSION = "2.0"
MAX_SEEDS = 10  # cap on related lookups per run (part of the throttle posture)


@dataclass
class ExpandResult:
    seeds: int = 0
    fetched: int = 0
    kept: int = 0
    errors: list[str] = field(default_factory=list)


def fetch_next(
    video_id: str,
    client_name: str = "WEB",
    client_version: str = CLIENT_VERSION,
    timeout: int = 20,
    limiter: YoutubeLimiter | None = None,
) -> dict:
    """One ``youtubei/v1/next`` call for a seed video."""
    body = {
        "context": {
            "client": {
                "clientName": client_name,
                "clientVersion": client_version,
                "hl": "en",
                "gl": "CA",
            }
        },
        "videoId": video_id,
    }

    def make_request() -> dict:
        return _http_post_json(
            f"{NEXT_URL}?key={CLIENT_KEY}", json.dumps(body).encode(), timeout
        )

    if limiter is not None:
        return limiter.call("expand", make_request)
    return make_request()


# -- parsing -----------------------------------------------------------


def _runs_text(node) -> str:
    if isinstance(node, dict):
        if node.get("simpleText"):
            return node["simpleText"]
        runs = node.get("runs") or []
        return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
    return ""


def _first(node, key):
    out = []
    _walk(node, key, out)
    return out[0] if out else None


def _lockup_title(lockup: dict) -> str | None:
    cvr = _first(lockup, "contentVideoRenderer")
    if cvr:
        title = _runs_text(cvr.get("title"))
        if title:
            return title.strip()
    lmv = _first(lockup, "lockupMetadataViewModel")
    if lmv:
        title = (lmv.get("title") or {}).get("content")
        if title:
            return title.strip()
    return None


def _lockup_channel_id(lockup: dict) -> str | None:
    ids = []
    _walk(lockup, "browseId", ids)
    for bid in ids:
        if isinstance(bid, str) and bid.startswith("UC"):
            return bid
    return None


def _lockup_channel_name(lockup: dict) -> str | None:
    lmv = _first(lockup, "lockupMetadataViewModel")
    if not lmv:
        return None
    rows = ((lmv.get("metadata") or {}).get("contentMetadataViewModel") or {}).get(
        "metadataRows"
    ) or []
    if rows:
        parts = rows[0].get("metadataParts") or []
        if parts:
            return (parts[0].get("text") or {}).get("content")
    return None


def _lockup_length(lockup: dict) -> int | None:
    badges = []
    _walk(lockup, "thumbnailBadgeViewModel", badges)
    for b in badges:
        if isinstance(b, dict) and b.get("text"):
            length = parse_length(b["text"])
            if length is not None:
                return length
    return None


def _lockup_published(lockup: dict, now: datetime) -> str | None:
    texts = []
    _walk(lockup, "content", texts)
    _walk(lockup, "accessibilityLabel", texts)
    for t in texts:
        if isinstance(t, str):
            pub = parse_age(t, now)
            if pub:
                return pub
    return None


def parse_lockups(
    payload: dict, bucket: str, now: datetime | None = None
) -> list[Found]:
    """Parse ``lockupViewModel`` entries (WEB client)."""
    now = now or datetime.now(timezone.utc)
    lockups = []
    _walk(payload, "lockupViewModel", lockups)
    found: list[Found] = []
    for lock in lockups:
        if not isinstance(lock, dict):
            continue
        vid = lock.get("contentId")
        if not isinstance(vid, str) or len(vid) != 11:
            continue
        length = _lockup_length(lock)
        found.append(
            Found(
                video_id=vid,
                title=_lockup_title(lock) or "(untitled)",
                channel_id=_lockup_channel_id(lock),
                channel_name=_lockup_channel_name(lock),
                published_at=_lockup_published(lock, now),
                bucket=bucket,
                is_short=1 if length is not None and length <= 60 else 0,
                bucket_kind="related",
            )
        )
    return found


def parse_compact(
    payload: dict, bucket: str, now: datetime | None = None
) -> list[Found]:
    """Parse ``compactVideoRenderer`` entries (embedded fallback client)."""
    now = now or datetime.now(timezone.utc)
    renderers = []
    _walk(payload, "compactVideoRenderer", renderers)
    found: list[Found] = []
    for r in renderers:
        if not isinstance(r, dict):
            continue
        vid = r.get("videoId")
        if not isinstance(vid, str) or len(vid) != 11:
            continue
        channel_id = None
        channel_name = None
        for key in ("longBylineText", "shortBylineText", "ownerText"):
            runs = (r.get(key) or {}).get("runs") or []
            if not runs:
                continue
            channel_name = runs[0].get("text")
            browse = (
                (runs[0].get("navigationEndpoint") or {})
                .get("browseEndpoint", {})
                .get("browseId")
            )
            if browse and browse.startswith("UC"):
                channel_id = browse
            break
        length = parse_length(_runs_text(r.get("lengthText")))
        published = parse_age(_runs_text(r.get("publishedTimeText")), now)
        found.append(
            Found(
                video_id=vid,
                title=_runs_text(r.get("title")) or "(untitled)",
                channel_id=channel_id,
                channel_name=channel_name,
                published_at=published,
                bucket=bucket,
                is_short=1 if length is not None and length <= 60 else 0,
                bucket_kind="related",
            )
        )
    return found


# -- seeds and the horizontal filter -----------------------------------


def choose_seeds(conn: sqlite3.Connection, limit: int = 20) -> list[str]:
    """Seed ids: adjacent-band served items, engaged-with first.

    Preferred are adjacent-band served items that have a telemetry session with
    ``coverage_s >= 0.5 * duration_s``; with no such sessions the fallback is
    every adjacent-band served item.  Deterministic: newest first, then id.
    """
    rows = conn.execute(
        """
        SELECT v.video_id
          FROM videos v
          JOIN watch_sessions s ON s.video_id = v.video_id
         WHERE v.band = 'adjacent' AND v.served_on IS NOT NULL
           AND s.duration_s > 0 AND s.coverage_s >= 0.5 * s.duration_s
         ORDER BY v.served_on DESC, v.video_id
         LIMIT ?
        """,
        (limit,),
    ).fetchall()
    if rows:
        return [r["video_id"] for r in rows]
    rows = conn.execute(
        """
        SELECT video_id FROM videos
         WHERE band = 'adjacent' AND served_on IS NOT NULL
         ORDER BY served_on DESC, video_id
         LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [r["video_id"] for r in rows]


def _is_horizontal(conn: sqlite3.Connection, channel_id: str) -> bool:
    """True when the channel is unknown or inactive (not a channel we poll)."""
    row = conn.execute(
        "SELECT active FROM channels WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    return row is None or row["active"] == 0


def _already_stored(conn: sqlite3.Connection, video_id: str) -> bool:
    return (
        conn.execute("SELECT 1 FROM videos WHERE video_id = ?", (video_id,)).fetchone()
        is not None
    )


# -- orchestration -----------------------------------------------------


def _fetch_and_parse(
    seed: str, bucket: str, now: datetime, fetch, errors: list[str]
) -> list[Found]:
    try:
        payload = fetch(seed)
    except (Blocked, BudgetExhausted):
        raise
    except Exception as exc:  # noqa: BLE001 - one dead seed must not stop the run
        errors.append(f"{seed}:{type(exc).__name__}")
        return []
    found = parse_lockups(payload, bucket, now)
    if found:
        return found
    # No lockups: retry once with the embedded client (compactVideoRenderer).
    try:
        payload = fetch(
            seed, client_name=EMBEDDED_CLIENT, client_version=EMBEDDED_VERSION
        )
    except (Blocked, BudgetExhausted):
        raise
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{seed}:{type(exc).__name__}")
        return []
    return parse_compact(payload, bucket, now)


def expand(
    conn: sqlite3.Connection,
    cfg,
    now: datetime | None = None,
    fetch=None,
    dry_run: bool = False,
    limiter: YoutubeLimiter | None = None,
) -> ExpandResult:
    """Expand the pool from related videos.  ``dry_run`` counts but writes nothing.

    ``limiter`` applies the shared delay/backoff/budget; when discovery already
    hit a block this run, expansion is skipped entirely.
    """
    now = now or datetime.now(timezone.utc)
    if limiter is not None and limiter.blocked:
        return ExpandResult(
            seeds=0,
            fetched=0,
            kept=0,
            errors=["expand: skipped (YouTube already blocked this run)"],
        )
    if fetch is None:
        fetch = (
            lambda seed, client_name="WEB", client_version=CLIENT_VERSION, timeout=20: (
                fetch_next(  # noqa: E731
                    seed,
                    client_name=client_name,
                    client_version=client_version,
                    timeout=timeout,
                    limiter=limiter,
                )
            )
        )
    seeds = choose_seeds(conn, min(cfg.expand.seeds, MAX_SEEDS))
    kept = 0
    fetched = 0
    errors: list[str] = []
    try:
        for seed in seeds:
            bucket = f"related:{seed}"
            found = _fetch_and_parse(seed, bucket, now, fetch, errors)
            fetched += len(found)
            for item in found:
                if kept >= cfg.expand.max_candidates:
                    break
                if not item.channel_id:
                    continue
                # The horizontal-hop filter is on by default; when disabled the
                # expansion also admits channels the user already polls.
                if cfg.expand.require_unseen_channel and not _is_horizontal(
                    conn, item.channel_id
                ):
                    continue
                if dry_run:
                    if not _already_stored(conn, item.video_id):
                        kept += 1
                    continue
                db.ensure_inactive_channel(
                    conn,
                    item.channel_id,
                    name=item.channel_name,
                    origin="related",
                )
                if db.upsert_video(
                    conn,
                    item.video_id,
                    item.channel_id,
                    item.title,
                    item.published_at,
                    item.is_short,
                    None,
                    "related",
                    bucket,
                    bucket_kind="related",
                ):
                    kept += 1
            if kept >= cfg.expand.max_candidates:
                break
    except (Blocked, BudgetExhausted) as exc:
        errors.append(str(exc))
    return ExpandResult(seeds=len(seeds), fetched=fetched, kept=kept, errors=errors)
