"""Command line: init, seed, run, stats."""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import (
    __version__,
    bands,
    config,
    corpus,
    db,
    discover,
    dup,
    expand,
    freetube,
    lang,
    queries,
    quality,
    web,
    render,
    report,
    rss,
    select,
    takeout,
    telemetry,
)

# Cap at 1080p: YouTube's own ceiling for most videos and the owner's choice.
YOUTUBE_FORMAT = "bv*[height<=1080]+ba/b[height<=1080]/b"


def _connect(cfg: config.Config) -> sqlite3.Connection:
    conn = db.connect(cfg.path(cfg.db_path))
    db.init(conn)
    return conn


def _daily_budget(cfg: config.Config, conn: sqlite3.Connection) -> discover.DailyBudget:
    """The per-day anti-throttling budget, backed by the database ``rules`` table."""
    day = db.local_day()
    return discover.DailyBudget(
        get=lambda: db.requests_today(conn, day),
        bump=lambda: db.bump_request(conn, day),
        cap=cfg.daily_budget,
    )


def _limiter(cfg: config.Config, conn: sqlite3.Connection) -> discover.YoutubeLimiter:
    """A throttled limiter wired to the shared per-day budget."""
    return discover.YoutubeLimiter(
        request_delay=cfg.discover.request_delay,
        request_jitter=cfg.discover.request_jitter,
        request_budget=cfg.discover.request_budget,
        daily=_daily_budget(cfg, conn),
    )


def cmd_seed(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)

    root = Path(args.takeout).expanduser()
    if root.is_file():
        root = root.parent

    history = takeout.find_history(root)
    subs_file = takeout.find_subscriptions(root)
    if history is None:
        print(f"no watch-history.(json|html) under {root}", file=sys.stderr)
        return 2

    search_file = takeout.find_search_history(root)
    searches = 0
    if search_file:
        for query, when in takeout.iter_searches(search_file):
            db.add_search(conn, query, when.isoformat() if when else None, "takeout")
            searches += 1

    events = 0
    ids = 0
    per_channel: dict[str, list[datetime]] = {}
    counts: dict[str, int] = {}

    for ev in takeout.iter_history(history):
        events += 1
        if ev.video_id:
            db.add_watched(
                conn,
                ev.video_id,
                ev.when.isoformat() if ev.when else None,
                "takeout",
                title=ev.title,
            )
            ids += 1
        if ev.channel_id:
            counts[ev.channel_id] = counts.get(ev.channel_id, 0) + 1
            if ev.when:
                per_channel.setdefault(ev.channel_id, []).append(ev.when)

    saved = takeout.load_saved(root)
    for video_id, when in saved:
        db.add_watched(conn, video_id, when, "saved")

    subs: list[takeout.Subscription] = []
    if subs_file:
        subs = takeout.load_subscriptions(subs_file)
    sub_ids = {s.channel_id for s in subs}

    for cid, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        last = max(per_channel.get(cid, []), default=None)
        db.upsert_channel(
            conn,
            cid,
            origin="takeout_watch",
            watch_count=n,
            last_watched_at=last.isoformat() if last else None,
            subscribed=1 if cid in sub_ids else 0,
            active=1,
        )
    for s in subs:
        db.upsert_channel(
            conn,
            s.channel_id,
            name=s.title,
            origin="takeout_subs",
            subscribed=1,
            active=1,
        )

    # Active set = every subscription + the N most-watched channels. Only the
    # Takeout-derived channels are reset; discovery/manual state is preserved so a
    # re-seed does not undo promotion or dismissal.
    conn.execute(
        "UPDATE channels SET active = 0 WHERE origin IN ('takeout_watch', 'takeout_subs')"
    )
    conn.execute(
        "UPDATE channels SET active = 1 WHERE subscribed = 1 OR origin = 'manual'"
    )
    conn.execute(
        """UPDATE channels SET active = 1 WHERE channel_id IN (
               SELECT channel_id FROM channels
                WHERE origin = 'takeout_watch'
                ORDER BY watch_count DESC LIMIT ?)""",
        (cfg.max_watched_channels,),
    )

    db.set_rule(conn, "seeded", "1")
    db.set_rule(conn, "seeded_at", db.utcnow())
    conn.commit()

    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=cfg.lookback_days)
    ).isoformat()
    pool_a = conn.execute(
        "SELECT COUNT(*) AS n FROM channels WHERE last_watched_at IS NULL OR last_watched_at < ?",
        (cutoff,),
    ).fetchone()["n"]
    total = conn.execute("SELECT COUNT(*) AS n FROM channels").fetchone()["n"]
    active_n = conn.execute(
        "SELECT COUNT(*) AS n FROM channels WHERE active = 1"
    ).fetchone()["n"]

    print(f"history file      {history.name}")
    print(f"events            {events:,}")
    print(f"video ids         {ids:,}")
    print(f"searches          {searches:,}")
    print(f"channels watched  {len(counts):,}")
    print(f"subscriptions     {len(subs):,}")
    print(f"channels total    {total:,}  ({active_n:,} active, polled in rotation)")
    print(f"pool A now        {pool_a:,}  (never watched or > {cfg.lookback_days}d)")
    if pool_a < cfg.target_items * 2:
        print(
            "warning: pool A is thin; expect pool-B items to fill the gap",
            file=sys.stderr,
        )
    return 0


def _poll_one(cid: str, cfg: config.Config):
    feed = rss.parse_feed(
        rss.fetch(rss.FEED_URL.format(cid=cid), cfg.fetch_timeout), cid
    )
    return feed


def _discovery_specs(cfg: config.Config, conn: sqlite3.Connection, corp=None):
    """The query specs for this run: generated from the corpus, or the pinned buckets."""
    if cfg.discover.generated:
        pool = [
            r["title"]
            for r in conn.execute("SELECT title FROM videos WHERE title IS NOT NULL")
        ]
        return queries.generate(corp, pool, cfg)
    return [
        discover.QuerySpec(
            query=b.query,
            bucket=b.name,
            bucket_kind="pinned",
            date_range=cfg.discover_range,
        )
        for b in cfg.buckets
    ]


def _ingest_discovery(
    conn: sqlite3.Connection,
    cfg: config.Config,
    corp=None,
    limiter: discover.YoutubeLimiter | None = None,
) -> tuple[int, int, list[str]]:
    specs = _discovery_specs(cfg, conn, corp)
    found, errors = discover.discover(specs, limiter)
    kept = 0
    for item in found:
        if not item.channel_id:
            continue
        row = conn.execute(
            "SELECT channel_id FROM channels WHERE channel_id = ?", (item.channel_id,)
        ).fetchone()
        if row is None:
            # Newly discovered channels stay inactive until they prove useful, so
            # polling volume does not explode on day one.
            db.upsert_channel(
                conn, item.channel_id, name=item.channel_name, origin="query", active=0
            )
        elif item.channel_name:
            db.upsert_channel(conn, item.channel_id, name=item.channel_name)
        conn.execute(
            "UPDATE channels SET bucket = COALESCE(bucket, ?) WHERE channel_id = ?",
            (item.bucket, item.channel_id),
        )
        if db.upsert_video(
            conn,
            item.video_id,
            item.channel_id,
            item.title,
            item.published_at,
            item.is_short,
            None,
            "discover",
            item.bucket,
            bucket_kind=item.bucket_kind,
        ):
            kept += 1

    # Promote a discovery channel only when it has produced eligible candidates,
    # not merely raw rows: shorts, stale and already-seen videos do not count.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=cfg.max_age_days)).isoformat()
    conn.execute(
        """
        UPDATE channels SET active = 1
         WHERE origin = 'query' AND active = 0
           AND (SELECT COUNT(*) FROM videos v
                 WHERE v.channel_id = channels.channel_id
                   AND v.source = 'discover'
                   AND v.is_short = 0
                   AND v.served_on IS NULL
                   AND v.published_at >= ?
                   AND NOT EXISTS (
                         SELECT 1 FROM watched w WHERE w.video_id = v.video_id)) >= 3
        """,
        (cutoff,),
    )
    real, stops = _split_budget_stops(errors)
    db.log_run(
        conn,
        "discover",
        len(found),
        kept,
        None
        if not real
        else f"{len(real)} buckets failed: {', '.join(real[:4])}",
        error_kind="budget" if stops and not real else None,
    )
    return len(found), kept, errors


def cmd_discover(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    corp = None
    if cfg.discover.generated:
        corp = corpus.load_corpus(conn, cfg.path(cfg.db_path))
    limiter = _limiter(cfg, conn)
    found, kept, errors = _ingest_discovery(conn, cfg, corp, limiter=limiter)
    conn.commit()
    if cfg.discover.generated:
        n = len(_discovery_specs(cfg, conn, corp))
        print(f"queries    {n} generated")
    else:
        print(f"buckets    {len(cfg.buckets)}")
    print(f"found      {found}")
    print(f"new videos {kept}")
    if errors:
        print(f"failed     {len(errors)} buckets: {', '.join(errors)}")
    active = conn.execute(
        "SELECT COUNT(*) FROM channels WHERE origin='query' AND active=1"
    ).fetchone()[0]
    print(f"channels   {active} discovery channels active")
    return 0


def _merge_warnings(conn: sqlite3.Connection, day: str, warnings: list[str]) -> None:
    """Append this run's warnings to the day's, one per kind.

    A warning whose text before the first colon matches an existing one replaces
    it, so two runs do not leave "discovery floor partial: 6/10" and "… 1/10" on
    the page at the same time.
    """
    key = f"warn:{day}"
    try:
        stored = json.loads(db.get_rule(conn, key, "[]") or "[]")
    except ValueError:
        stored = []
    if not isinstance(stored, list):
        stored = []

    def kind(text: str) -> str:
        """Warnings of the same kind replace each other.

        Most warnings are "kind: detail"; the few without a colon (e.g. "only
        47/50 items available") key on their first word so repeated runs cannot
        stack them.
        """
        head = text.split(":", 1)[0]
        if ":" in text:
            return head
        words = head.split()
        return words[0].lower() if words else text

    replaced = {kind(w) for w in warnings}
    merged = [w for w in stored if kind(w) not in replaced]
    merged += [w for w in warnings if w not in merged]
    db.set_rule(conn, key, json.dumps(merged))


def _split_budget_stops(errors: list[str]) -> tuple[list[str], list[str]]:
    """Separate deliberate budget stops from real source failures.

    The split has to happen where the list is still a list. Once the causes are
    joined into one string, a substring test cannot tell "a real timeout plus a
    budget stop" from "only a budget stop", and the whole run is excused.
    """
    stops = [e for e in errors if "budget" in e.lower()]
    real = [e for e in errors if "budget" not in e.lower()]
    return real, stops


def _record_round(
    conn: sqlite3.Connection,
    day: str,
    *,
    gap: int,
    picked: int,
    before: int,
    dropped: int,
    blocked: bool,
) -> None:
    """Append one selection/verify round to the day's trail.

    Without this a round is invisible: a rejected pick clears `served_on`,
    deletes the `watched` row and decrements the count, so the day ends shorter
    with no record of what happened. The 2026-12-01 audit could not account for
    four slots for exactly that reason.
    """
    key = f"rounds:{day}"
    try:
        trail = json.loads(db.get_rule(conn, key, "[]") or "[]")
    except ValueError:
        trail = []
    if not isinstance(trail, list):
        trail = []
    after = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE served_on = ?", (day,)
    ).fetchone()[0]
    trail.append(
        {
            "round": len(trail) + 1,
            "gap": gap,
            "picked": picked,
            "served_before": before,
            "dropped": dropped,
            "blocked": bool(blocked),
            "served_after": after,
        }
    )
    db.set_rule(conn, key, json.dumps(trail))
    # set_rule does not commit, and the last round runs after the final
    # mark_served commit: without this the trail is rolled back on close.
    conn.commit()


def _verify_served(
    conn: sqlite3.Connection, cfg: config.Config, day: str
) -> tuple[int, bool]:
    """Resolve served items' real audio language with yt-dlp; drop disallowed.

    Titles cannot tell: Hindi and Polish channels publish English titles.
    Answers are cached in ``video_lang`` so a video is only fetched once; a
    failed lookup is *not* cached, so it is retried on the next run.

    Two behaviours learned the hard way (2026-11-30): lookups are paced, and the
    first explicit YouTube block stops the batch and sets a cooldown, because
    grinding through 50 videos with a 65 s backoff each is what deepens the block.
    Returns ``(dropped, blocked)``.
    """
    languages = cfg.filters.languages
    if not languages:
        return 0, False
    if not lang.ytdlp_path():
        print(
            "warning:    yt-dlp not found; language filter uses titles only",
            file=sys.stderr,
        )
        return 0, False

    now = datetime.now(timezone.utc)
    cooldown_until = None
    stored = db.get_rule(conn, "lang_blocked_until")
    if stored:
        try:
            cooldown_until = datetime.fromisoformat(stored)
        except ValueError:
            cooldown_until = None
    if cooldown_until and now < cooldown_until:
        note = (
            "language check paused after a YouTube block "
            f"(retries from {cooldown_until:%Y-%m-%d %H:%M} UTC)"
        )
        print(f"language   {note}", file=sys.stderr)
        _merge_warnings(conn, day, [note])
        conn.commit()
        return 0, True

    rows = conn.execute(
        "SELECT video_id, title, channel_id FROM videos WHERE served_on = ?", (day,)
    ).fetchall()
    checked = dropped = 0
    for row in rows:
        known, code = db.video_lang(conn, row["video_id"])
        if not known:
            if checked:
                time.sleep(cfg.filters.verify_delay)
            result = lang.detect(row["video_id"], timeout=cfg.filters.ytdlp_timeout)
            if result.blocked:
                until = now + timedelta(hours=cfg.filters.block_cooldown_h)
                db.set_rule(conn, "lang_blocked_until", until.isoformat())
                note = (
                    "language check stopped: YouTube refused this IP; "
                    f"retries from {until:%Y-%m-%d %H:%M} UTC"
                )
                print(f"language   {note}", file=sys.stderr)
                _merge_warnings(conn, day, [note])
                conn.commit()
                return dropped, True
            if not result.ok:
                continue  # transient failure: retry next run, never cache it
            code = lang.normalize(result.raw)
            db.set_video_lang(conn, row["video_id"], code)
            db.set_video_duration(conn, row["video_id"], result.duration)
            db.set_channel_lang(conn, row["channel_id"], code)
            checked += 1
        if not select.allowed_row(conn, row["video_id"], row["title"], languages):
            conn.execute(
                "UPDATE videos SET served_on = NULL, dismissed = 1 WHERE video_id = ?",
                (row["video_id"],),
            )
            conn.execute(
                "DELETE FROM watched WHERE video_id = ? AND origin = 'served'",
                (row["video_id"],),
            )
            dropped += 1
    if checked or dropped:
        print(f"language   checked {checked}, dropped {dropped}")
    conn.commit()
    return dropped, False


def cmd_run(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)

    if not db.get_rule(conn, "seeded"):
        print("not seeded: run `freshfeed seed --takeout <dir>` first", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    today = db.local_day()

    corp = None
    if cfg.bands.enabled or cfg.discover.generated:
        corp = corpus.load_corpus(conn, cfg.path(cfg.db_path))

    rows = conn.execute(
        """
        SELECT channel_id FROM channels
         WHERE active = 1
         ORDER BY last_polled IS NOT NULL, last_polled ASC, channel_id
         LIMIT ?
        """,
        (cfg.max_channels_per_run,),
    ).fetchall()
    targets = [r["channel_id"] for r in rows]

    fetched = kept = errors = gone = 0
    failures: list[str] = []
    rate_limited = False
    daily_cut = False
    discovered = 0
    daily = _daily_budget(cfg, conn)
    limiter = discover.YoutubeLimiter(
        request_delay=cfg.discover.request_delay,
        request_jitter=cfg.discover.request_jitter,
        request_budget=cfg.discover.request_budget,
        daily=daily,
    )
    if not args.no_fetch and cfg.discover_enabled:
        discovered, new_from_search, disc_errors = _ingest_discovery(
            conn, cfg, corp, limiter=limiter
        )
        n_queries = len(_discovery_specs(cfg, conn, corp))
        print(
            f"discover   {discovered} results from {n_queries} queries, "
            f"{new_from_search} new"
        )
        if disc_errors:
            print(
                f"discover   {len(disc_errors)} queries failed: "
                f"{', '.join(disc_errors[:4])}",
                file=sys.stderr,
            )
    if not args.no_fetch and cfg.expand.enabled:
        result = expand.expand(conn, cfg, now=now, limiter=limiter)
        if result.kept:
            print(f"expand     {result.kept} related kept ({result.seeds} seeds)")
        if result.errors:
            print(
                f"expand     {len(result.errors)} seeds failed: "
                f"{', '.join(result.errors[:4])}",
                file=sys.stderr,
            )
            real, stops = _split_budget_stops(result.errors)
            db.log_run(
                conn,
                "expand",
                result.fetched,
                result.kept,
                None
                if not real
                else f"{len(real)} failed: {', '.join(real[:4])}",
                error_kind="budget" if stops and not real else None,
            )
    if args.no_fetch:
        print(f"skip fetch (--no-fetch): {len(targets)} channels would be polled")
    elif targets:
        # Sequential and paced on purpose. A burst of parallel requests is what
        # gets the IP throttled, and the throttle then breaks playback in FreeTube.
        for index, cid in enumerate(targets, 1):
            if not daily.spend():
                failures.append(
                    f"daily budget {daily.used()}/{daily.cap} reached; stopping"
                )
                daily_cut = True
                break
            try:
                feed = _poll_one(cid, cfg)
            except rss.ChannelGone:
                gone += 1
                conn.execute(
                    "UPDATE channels SET active = 0 WHERE channel_id = ?", (cid,)
                )
                continue
            except rss.RateLimited as exc:
                rate_limited = True
                failures.append(str(exc))
                break
            except Exception as exc:  # noqa: BLE001 - a dead channel must not stop the run
                errors += 1
                failures.append(f"{cid}:{type(exc).__name__}")
                # Do NOT advance last_polled: a failed channel must be retried
                # on the next run, not pushed to the back of the rotation.
                continue
            fetched += len(feed.videos)
            for v in feed.videos:
                if db.upsert_video(
                    conn,
                    v.video_id,
                    v.channel_id or cid,
                    v.title,
                    v.published_at,
                    v.is_short,
                    v.views,
                    "rss",
                ):
                    kept += 1
            conn.execute(
                "UPDATE channels SET last_polled = ?, name = COALESCE(?, name) WHERE channel_id = ?",
                (db.utcnow(), feed.channel_name, cid),
            )
            if index % 25 == 0:
                conn.commit()
            time.sleep(cfg.request_delay + random.uniform(0, cfg.request_delay / 2))

        if daily_cut:
            real, _stops = _split_budget_stops(failures)
            db.log_run(
                conn,
                "rss",
                fetched,
                kept,
                None
                if not real
                else f"{len(real)} channels failed: {', '.join(real[:5])}",
                error_kind="budget" if not real else None,
            )
            print(
                f"info: {failures[-1]}; fetching resumes tomorrow.",
                file=sys.stderr,
            )
        elif rate_limited:
            db.log_run(
                conn,
                "rss",
                fetched,
                kept,
                "rate limited: stopped early",
                error_kind="rate_limit",
            )
            print(
                "warning: YouTube started throttling this IP; stopped polling. "
                "Lower request_delay or wait before the next run.",
                file=sys.stderr,
            )
        else:
            real, stops = _split_budget_stops(failures)
            db.log_run(
                conn,
                "rss",
                fetched,
                kept,
                None
                if not real
                else f"{len(real)} channels failed: {', '.join(real[:5])}",
                error_kind="budget" if stops and not real else None,
            )

    conn.commit()

    # Channel quality (design A). Cache-only when fetching is disabled: a
    # --no-fetch run must not spend network requests. A block or an exhausted
    # budget leaves channels unmeasured, which is neutral, never an error.
    if cfg.quality.enabled and not args.no_fetch:
        q_limiter = discover.YoutubeLimiter(
            request_delay=cfg.discover.request_delay,
            request_jitter=cfg.discover.request_jitter,
            request_budget=cfg.quality.max_lookups,
            daily=daily,
        )
        q_stats = quality.refresh(conn, cfg, limiter=q_limiter, now=now, day=today)
        if q_stats["measured"]:
            print(f"quality    {q_stats['measured']} channel(s) measured")

    sel = None
    want_verify = bool(cfg.filters.languages) and cfg.filters.verify_with_ytdlp
    # Verify what the day already holds first (a re-run repairs yesterday's
    # mistakes before topping up).
    if want_verify:
        before = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE served_on = ?", (today,)
        ).fetchone()[0]
        first_dropped, first_blocked = _verify_served(conn, cfg, today)
        _record_round(
            conn,
            today,
            gap=0,
            picked=0,
            before=before,
            dropped=first_dropped,
            blocked=first_blocked,
        )
    # A rejected pick leaves a hole; verify after each round and top up.
    for _ in range(3 if want_verify else 1):
        already = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE served_on = ?", (today,)
        ).fetchone()[0]
        gap = max(0, cfg.target_items + args.more - already)
        if gap <= 0:
            break
        if cfg.bands.enabled:
            sel = bands.select(conn, cfg, corp, now, day=today, target=gap)
            if sel and sel.items:
                bands.mark_served(conn, sel, today)
                _merge_warnings(conn, today, sel.warnings)
                # The day's plan is written once: a top-up round must not
                # overwrite the 50-item allocation with its own 6-item one.
                if db.get_rule(conn, f"quota:{today}") is None:
                    db.set_rule(conn, f"quota:{today}", json.dumps(sel.quota))
                if (
                    sel.thresholds is not None
                    and db.get_rule(conn, f"thresholds:{today}") is None
                ):
                    db.set_rule(
                        conn,
                        f"thresholds:{today}",
                        json.dumps(
                            {
                                "depth_min": sel.thresholds.depth_min,
                                "novel_max": sel.thresholds.novel_max,
                                "weak_supply": sel.thresholds.weak_supply,
                            }
                        ),
                    )
                conn.commit()
        else:
            sel = select.select(conn, cfg, now, target=gap, day=today)
            if sel:
                select.mark_served(conn, sel.items, today)
                _merge_warnings(conn, today, sel.warnings)
                conn.commit()
        picked = len(sel.items) if sel and getattr(sel, "items", None) else 0
        if not want_verify:
            _record_round(
                conn,
                today,
                gap=gap,
                picked=picked,
                before=already,
                dropped=0,
                blocked=False,
            )
            break
        _dropped, blocked = _verify_served(conn, cfg, today)
        _record_round(
            conn,
            today,
            gap=gap,
            picked=picked,
            before=already,
            dropped=_dropped,
            blocked=blocked,
        )
        if blocked or not _dropped:
            break

    already = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE served_on = ?", (today,)
    ).fetchone()[0]

    # Render the whole day, not just this run, so a second run tops up rather
    # than replacing the page.
    items = select.picks_for_day(conn, today, cfg.filters.languages)
    day_sel = select.Selection(items=items)
    day_sel.pool_a_used = sum(1 for p in items if p.pool == "A")
    if sel:
        day_sel.warnings = sel.warnings
        day_sel.pool_a_available = sel.pool_a_available
        day_sel.pool_b_available = sel.pool_b_available
    else:
        stored = db.get_rule(conn, f"warn:{today}", "[]")
        try:
            day_sel.warnings = json.loads(stored or "[]")
        except ValueError:
            day_sel.warnings = []

    out_dir = cfg.path(cfg.output_dir)
    render.render_html(conn, day_sel, out_dir / "today.html", now, cfg.lookback_days)
    render.render_json(day_sel, out_dir / "latest.json", now)

    print(
        f"polled     {len(targets)} channels, {fetched} entries, {kept} new, "
        f"{errors} errors, {gone} gone"
    )
    print(
        f"day        {len(items)}/{cfg.target_items} items ({already} already served)"
    )
    if sel:
        print(
            f"pool A     {sel.pool_a_available} available, {sel.pool_a_used} used this run"
        )
        print(f"pool B     {sel.pool_b_available} available")
        for w in sel.warnings:
            print(f"warning:   {w}", file=sys.stderr)
    print(f"output     {out_dir / 'today.html'}")

    if cfg.freetube_push:
        try:
            result = freetube.push(
                items, today, name=cfg.freetube_playlist, keep_days=cfg.freetube_keep
            )
            print(
                f"freetube   '{cfg.freetube_playlist} {today}' ({result.written} videos)"
            )
        except freetube.FreeTubeError as exc:
            print(f"freetube   skipped: {exc}", file=sys.stderr)
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    rows = verify(conn, cfg)
    bad = 0
    for name, ok, detail in rows:
        print(f"{'PASS' if ok else 'FAIL'}  {name:<32} {detail}")
        bad += 0 if ok else 1
    return 1 if bad else 0


def verify(
    conn: sqlite3.Connection,
    cfg: config.Config,
    now: datetime | None = None,
    history_db_path: str | None = None,
) -> list[tuple[str, bool, str]]:
    """Check the hard guarantees (Phase 1) plus V5-V9 against the database.

    Denominators come from the database (actually served items in the window),
    never from ``7 * target_items``.
    """
    out: list[tuple[str, bool, str]] = []
    now = now or datetime.now(timezone.utc)
    bands_cfg = cfg.bands
    window_start = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    days = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]

    # --- Phase 1 (unchanged) -------------------------------------------

    n = conn.execute(
        "SELECT COUNT(*) FROM videos v JOIN watched w ON w.video_id = v.video_id "
        "WHERE v.served_on IS NOT NULL AND w.origin <> 'served' "
        "AND (w.watched_at IS NULL OR substr(w.watched_at, 1, 10) < v.served_on)"
    ).fetchone()[0]
    out.append(("served video was watched first", n == 0, f"{n} violations"))

    n = conn.execute(
        "SELECT COUNT(*) FROM (SELECT channel_id, served_on, COUNT(*) c FROM videos "
        "WHERE served_on IS NOT NULL GROUP BY channel_id, served_on HAVING c > ?)",
        (cfg.max_per_channel,),
    ).fetchone()[0]
    out.append(("per-channel per-day cap", n == 0, f"{n} violations"))

    days_served = conn.execute(
        "SELECT served_on, COUNT(*) AS total, SUM(served_pool = 'A') AS pool_a "
        "FROM videos WHERE served_on IS NOT NULL "
        "GROUP BY served_on ORDER BY served_on DESC LIMIT 7"
    ).fetchall()
    if days_served:

        def share(row) -> float:
            return (row["pool_a"] or 0) / row["total"] if row["total"] else 0.0

        worst = min(days_served, key=share)
        ok = share(worst) >= cfg.min_unwatched_pct
        out.append(
            (
                f"pool A share, last {len(days_served)}d",
                ok,
                f"worst {share(worst):.0%} of {worst['total']} on {worst['served_on']}",
            )
        )
    else:
        out.append(("pool A share", False, "nothing served yet"))

    since = (now - timedelta(days=1)).isoformat()
    # Switch on the recorded kind, never on the error text: a run may log a real
    # failure and a deliberate budget stop in the same row, and a substring test
    # used to excuse both (2026-12-01 audit).
    failed = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE error IS NOT NULL AND ts >= ? "
        "AND COALESCE(error_kind, '') != 'budget'",
        (since,),
    ).fetchone()[0]
    out.append(("source errors in last 24h", failed == 0, f"{failed} failed runs"))

    # --- V5: discovery reaches the feed ---------------------------------

    floor = bands_cfg.discovery_floor
    need_per_day = (floor + 1) // 2  # ceil(floor / 2)
    per_day = {
        r["served_on"]: r["n"]
        for r in conn.execute(
            "SELECT served_on, COUNT(*) AS n FROM videos "
            "WHERE served_on >= ? AND source IN ('discover', 'related') "
            "GROUP BY served_on",
            (window_start,),
        )
    }
    served_days = {
        r["served_on"]
        for r in conn.execute(
            "SELECT DISTINCT served_on FROM videos "
            "WHERE served_on >= ? AND served_on IS NOT NULL",
            (window_start,),
        )
    }
    week_total = sum(per_day.values())
    # A day with nothing served at all is not a floor failure — it is a day no
    # run happened (the Phase 1 "source errors in last 24h" check covers that).  The weekly total is
    # pro-rated by how many of the 7 window days actually have served items, so
    # a single served day is not held to a full week's 5*floor.  For a complete
    # window the factor is 7/7 and expect_total is 5*floor again; the factor 5
    # (not 7) tolerates a couple of short days — the floor is a weekly budget,
    # not a daily promise.
    if not served_days:
        out.append(("V5 discovery reaches feed", False, "no items served in window"))
    else:
        # ceil(5 * floor * len(served_days) / 7)
        expect_total = (5 * floor * len(served_days) + 6) // 7
        ordered = sorted(served_days, reverse=True)
        short_days = [d for d in ordered if per_day.get(d, 0) < need_per_day]
        ok = not short_days and week_total >= expect_total
        detail = (
            "days "
            + ", ".join(f"{d}={per_day.get(d, 0)}" for d in ordered)
            + f"; week {week_total}/{expect_total} over {len(served_days)}d"
        )
        out.append(("V5 discovery reaches feed", ok, detail))

    # --- V6a: band split vs logged quota --------------------------------

    drift = []
    quota_days = 0
    for d in days:
        raw = db.get_rule(conn, f"quota:{d}")
        if not raw:
            continue
        try:
            quota = json.loads(raw)
        except ValueError:
            continue
        quota_days += 1
        total_served = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE served_on = ?", (d,)
        ).fetchone()[0]
        quota_total = sum(q for q in quota.values() if q > 0)
        # A manual `--more N` makes the day longer than the allocation. Compare
        # the shares the quota implies at that length, so a deliberate top-up is
        # not reported as a drift.
        if (
            quota_total
            and quota_total == cfg.target_items
            and total_served > quota_total
        ):
            quota = {
                b: round(q * total_served / quota_total) for b, q in quota.items()
            }
        actual = {
            r["band"]: r["n"]
            for r in conn.execute(
                "SELECT band, COUNT(*) AS n FROM videos "
                "WHERE served_on = ? AND band IS NOT NULL GROUP BY band",
                (d,),
            )
        }
        for band, q in quota.items():
            if q <= 0:  # not armed
                continue
            if abs(actual.get(band, 0) - q) > 3:
                drift.append(f"{d}:{band}={actual.get(band, 0)}/{q}")
    if quota_days == 0:
        out.append(("V6a band split", True, "no bands run logged"))
    else:
        out.append(
            ("V6a band split", not drift, "; ".join(drift) if drift else "within ±3")
        )

    # --- V6b: pool A >= 50% and no pool A short warning ------------------

    served_total = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE served_on >= ?", (window_start,)
    ).fetchone()[0]
    pool_a = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE served_on >= ? AND served_pool = 'A'",
        (window_start,),
    ).fetchone()[0]
    pool_a_share = pool_a / served_total if served_total else 0.0
    short_warns = []
    for d in days:
        raw = db.get_rule(conn, f"warn:{d}")
        if not raw:
            continue
        try:
            for msg in json.loads(raw):
                if "pool A short" in msg:
                    short_warns.append(d)
        except ValueError:
            pass
    ok = pool_a_share >= bands_cfg.pool_a_min_pct and not short_warns
    out.append(
        (
            "V6b pool A interaction",
            ok,
            f"share {pool_a_share:.0%} ({pool_a}/{served_total})"
            + (f"; short on {','.join(short_warns)}" if short_warns else ""),
        )
    )

    # --- V7: query concentration ----------------------------------------

    over = []
    if served_total:
        cap = bands_cfg.per_query_week_cap * served_total
        for r in conn.execute(
            "SELECT bucket, COUNT(*) AS n FROM videos "
            "WHERE served_on >= ? AND bucket IS NOT NULL GROUP BY bucket",
            (window_start,),
        ):
            if r["n"] > cap:
                over.append(f"{r['bucket']}={r['n']}")
    out.append(("V7 query concentration", not over, "; ".join(over) if over else "ok"))

    # --- V8: threshold sanity -------------------------------------------

    thr_logs = []
    for d in sorted(days):
        raw = db.get_rule(conn, f"thresholds:{d}")
        if not raw:
            continue
        try:
            thr_logs.append((d, json.loads(raw)))
        except ValueError:
            continue
    dlo, dhi = bands_cfg.depth_clamp
    nlo, nhi = bands_cfg.novel_clamp
    bad = []
    for d, t in thr_logs:
        dm = t.get("depth_min")
        nm = t.get("novel_max")
        if dm is None or not (dlo <= dm <= dhi):
            bad.append(f"{d}:depth_min={dm}")
        if nm is None or not (nlo <= nm <= nhi):
            bad.append(f"{d}:novel_max={nm}")
    unstable = []
    for (d1, t1), (d2, t2) in zip(thr_logs, thr_logs[1:]):
        if abs((t1.get("depth_min") or 0) - (t2.get("depth_min") or 0)) > 0.10:
            unstable.append(f"{d1}->{d2}:depth_min")
        if abs((t1.get("novel_max") or 0) - (t2.get("novel_max") or 0)) > 0.10:
            unstable.append(f"{d1}->{d2}:novel_max")
    weak_streak = 0
    weak3 = False
    for _, t in thr_logs:
        weak_streak = weak_streak + 1 if t.get("weak_supply") else 0
        if weak_streak >= 3:
            weak3 = True
    if not thr_logs:
        out.append(("V8 threshold sanity", True, "no thresholds logged"))
    else:
        problems = bad + unstable + (["weak_supply 3 days running"] if weak3 else [])
        out.append(
            (
                "V8 threshold sanity",
                not problems,
                "; ".join(problems) if problems else "ok",
            )
        )

    # --- V9: telemetry liveness -----------------------------------------

    if not cfg.telemetry.enabled:
        out.append(("V9 telemetry liveness", True, "skipped (telemetry disabled)"))
        return out

    hist_path = Path(history_db_path or "~/.config/FreeTube/history.db").expanduser()
    hist_moved = False
    if hist_path.exists():
        mtime = datetime.fromtimestamp(hist_path.stat().st_mtime, tz=timezone.utc)
        hist_moved = mtime >= now - timedelta(hours=48)
    attached = True
    if hist_moved:
        since48 = (now - timedelta(hours=48)).isoformat()
        attached = len(db.sessions_since(conn, since48)) > 0
    sessions = conn.execute(
        "SELECT video_id FROM watch_sessions WHERE video_id IS NOT NULL"
    ).fetchall()
    matched = 0
    for s in sessions:
        vid = s["video_id"]
        # The sidecar records whatever is played in FreeTube, including videos
        # from its own subscriptions feed.  What V9 guards is broken id parsing,
        # so an id counts when it resolves to any video we know about — served
        # or merely stored.
        known = conn.execute(
            "SELECT 1 FROM videos WHERE video_id = ? "
            "UNION SELECT 1 FROM watched WHERE video_id = ? LIMIT 1",
            (vid, vid),
        ).fetchone()
        if known:
            matched += 1
    match_rate = matched / len(sessions) if sessions else 1.0
    ok = attached and match_rate >= 0.80
    out.append(
        (
            "V9 telemetry liveness",
            ok,
            f"history moved={hist_moved} attached={attached} id-match {match_rate:.0%}",
        )
    )

    return out


def cmd_push(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    day = args.day or db.local_day()
    items = select.picks_for_day(conn, day, cfg.filters.languages)
    if not items:
        print(f"nothing served on {day}", file=sys.stderr)
        return 2

    path = Path(args.db).expanduser() if args.db else freetube.default_db_path()
    if args.dry_run:
        print(f"would add 'FreshFeed {day}' with {len(items)} videos to {path}")
        for p in items[:5]:
            print(f"  {p.video_id}  {p.title[:60]}")
        print(f"  ... {len(items) - 5} more" if len(items) > 5 else "")
        return 0

    try:
        result = freetube.push(
            items,
            day,
            db_path=path,
            name=args.name,
            keep_days=args.keep,
            force=args.force,
        )
    except freetube.FreeTubeError as exc:
        print(f"cannot push: {exc}", file=sys.stderr)
        return 3

    print(f"playlist  {args.name} {day}")
    print(f"videos    {result.written}")
    print(f"file      {result.path}")
    print(f"verified  {result.verified}")
    print("restart FreeTube to see it under Playlists")
    return 0


def cmd_export_subs(args: argparse.Namespace) -> int:
    """Write a Takeout-format subscriptions CSV of channels you never watch."""
    cfg = config.load(args.config)
    conn = _connect(cfg)
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=cfg.lookback_days)
    ).isoformat()
    rows = conn.execute(
        """
        SELECT channel_id, name FROM channels
         WHERE subscribed = 1
           AND (last_watched_at IS NULL OR last_watched_at < ?)
         ORDER BY name COLLATE NOCASE
        """,
        (cutoff,),
    ).fetchall()
    if not rows:
        print("no unseen subscription channels to export", file=sys.stderr)
        return 2

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Channel Id", "Channel Url", "Channel Title"])
        for row in rows:
            writer.writerow(
                [
                    row["channel_id"],
                    f"http://www.youtube.com/channel/{row['channel_id']}",
                    row["name"] or row["channel_id"],
                ]
            )
    print(f"channels  {len(rows)}")
    print(f"file      {out}")
    print("FreeTube: Settings > Data Settings > Import Subscriptions")
    return 0


def cmd_subscribe(args: argparse.Namespace) -> int:
    """Write the never-watched channels into FreeTube's profiles."""
    cfg = config.load(args.config)
    conn = _connect(cfg)
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=cfg.lookback_days)
    ).isoformat()
    rows = conn.execute(
        """
        SELECT channel_id, name FROM channels
         WHERE subscribed = 1
           AND (last_watched_at IS NULL OR last_watched_at < ?)
         ORDER BY name COLLATE NOCASE
        """,
        (cutoff,),
    ).fetchall()
    channels = [(r["channel_id"], r["name"] or r["channel_id"]) for r in rows]
    if not channels:
        print("no unseen subscription channels to add", file=sys.stderr)
        return 2
    try:
        added = freetube.push_subscriptions(channels, force=args.force)
    except freetube.FreeTubeError as exc:
        print(f"cannot subscribe: {exc}", file=sys.stderr)
        return 3
    print(f"channels   {len(channels)} considered")
    print(f"added      {added}")
    print("restart FreeTube to see them under Channels")
    return 0


def _video_arg(text: str) -> str | None:
    match = re.search(r"(?:v=|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})", text)
    if match:
        return match.group(1)
    return text if re.fullmatch(r"[A-Za-z0-9_-]{11}", text) else None


def _channel_arg(text: str) -> str | None:
    match = re.search(r"/channel/(UC[A-Za-z0-9_-]{22})", text)
    if match:
        return match.group(1)
    return text if re.fullmatch(r"UC[A-Za-z0-9_-]{22}", text) else None


def cmd_dismiss(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    video_id = _video_arg(args.video)
    if not video_id:
        print(f"not a video id or URL: {args.video}", file=sys.stderr)
        return 2
    conn.execute(
        "INSERT INTO dismissed (video_id, reason, ts) VALUES (?, ?, ?) "
        "ON CONFLICT(video_id) DO UPDATE SET reason = excluded.reason",
        (video_id, args.reason, db.utcnow()),
    )
    conn.execute("UPDATE videos SET dismissed = 1 WHERE video_id = ?", (video_id,))
    conn.commit()
    print(f"dismissed  {video_id}")
    return 0


def cmd_dismiss_channel(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    channel_id = _channel_arg(args.channel)
    if not channel_id:
        print(f"not a channel id or URL: {args.channel}", file=sys.stderr)
        return 2
    conn.execute("UPDATE channels SET active = 0 WHERE channel_id = ?", (channel_id,))
    marked = conn.execute(
        "UPDATE videos SET dismissed = 1 WHERE channel_id = ? AND served_on IS NULL",
        (channel_id,),
    ).rowcount
    conn.commit()
    print(f"channel    {channel_id} deactivated")
    print(f"videos     {marked} withdrawn")
    return 0


def cmd_today(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    day = args.day or db.local_day()
    items = select.picks_for_day(conn, day, cfg.filters.languages)
    if not items:
        print(f"nothing served on {day}")
        return 0
    for pick in items:
        print(
            f"{pick.video_id}  [{pick.pool}] {pick.channel_name or ''} :: {pick.title}"
        )
    print(f"\n{len(items)} items. Dismiss one with: freshfeed dismiss <id>")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)

    def one(sql: str, *params):
        return conn.execute(sql, params).fetchone()[0]

    print(f"channels        {one('SELECT COUNT(*) FROM channels'):,}")
    print(f"  active        {one('SELECT COUNT(*) FROM channels WHERE active=1'):,}")
    print(f"videos stored   {one('SELECT COUNT(*) FROM videos'):,}")
    print(
        f"  served        {one('SELECT COUNT(*) FROM videos WHERE served_on IS NOT NULL'):,}"
    )
    print(f"  watched ids   {one('SELECT COUNT(*) FROM watched'):,}")
    print(
        f"repeats served  {one('SELECT COUNT(*) FROM videos WHERE served_on IS NOT NULL AND video_id IN (SELECT video_id FROM watched WHERE origin <> ?)', 'served'):,}"
    )
    for r in conn.execute(
        "SELECT source, MAX(ts) AS last, SUM(error IS NULL) AS ok, SUM(error IS NOT NULL) AS bad "
        "FROM runs GROUP BY source"
    ):
        print(
            f"runs {r['source']:<4}     last {r['last']}  ok {r['ok']}  failed {r['bad']}"
        )
    return 0


def cmd_queries(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    corp = corpus.load_corpus(conn, cfg.path(cfg.db_path))
    pool = [
        r["title"]
        for r in conn.execute("SELECT title FROM videos WHERE title IS NOT NULL")
    ]
    qs = queries.generate(corp, pool, cfg)
    for q in qs:
        if args.explain:
            print(q.explain())
        else:
            print(f"{q.family:<7} {q.bucket:<28} {q.query}")
    print(f"\n{len(qs)} queries")
    return 0


def cmd_telemetry(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    return telemetry.run(cfg, once=args.once)


def cmd_affinity(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    corp = corpus.load_corpus(conn, cfg.path(cfg.db_path), rebuild=args.rebuild)
    now = datetime.now(timezone.utc)
    day = db.local_day()
    rows = bands.candidates(conn, cfg, now, day)
    affs = [
        r.affinity if r.affinity is not None else corp.affinity(r.title) for r in rows
    ]
    thr = corpus.thresholds(affs, cfg.bands.depth_clamp, cfg.bands.novel_clamp)
    print(f"corpus      {corp.N} documents, {len(corp.vocab)} terms")
    print(f"candidates  {len(rows)}")
    print(f"depth_min   {thr.depth_min:.3f}")
    print(f"novel_max   {thr.novel_max:.3f}")
    print(f"weak_supply {thr.weak_supply}")
    return 0


def cmd_expand(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    limiter = _limiter(cfg, conn)
    result = expand.expand(conn, cfg, dry_run=args.dry_run, limiter=limiter)
    if args.dry_run:
        print(f"seeds     {result.seeds}")
        print(f"fetched   {result.fetched}")
        print(f"would keep {result.kept} (dry run, nothing written)")
        return 0
    conn.commit()
    print(f"seeds     {result.seeds}")
    print(f"fetched   {result.fetched}")
    print(f"kept      {result.kept}")
    if result.errors:
        print(f"failed    {len(result.errors)}: {', '.join(result.errors[:4])}")
        real, stops = _split_budget_stops(result.errors)
        db.log_run(
            conn,
            "expand",
            result.fetched,
            result.kept,
            None
            if not real
            else f"{len(real)} failed: {', '.join(real[:4])}",
            error_kind="budget" if stops and not real else None,
        )
        conn.commit()
    return 0


def _player_command(player: str, m3u: Path, exe: str) -> list[str]:
    """Build a player command line. Haruna takes the m3u positionally and
    expands it; mpv needs ``--playlist``."""
    if player == "haruna":
        return [exe, str(m3u), f"--ytdl-format-selection={YOUTUBE_FORMAT}"]
    return [
        exe,
        f"--playlist={m3u}",
        "--force-window=yes",
        f"--ytdl-format={YOUTUBE_FORMAT}",
    ]


def cmd_play(args: argparse.Namespace) -> int:
    """Queue today's items into an m3u and hand it to Haruna (mpv as fallback).

    Haruna detects the m3u by mime type and expands it into real playlist items,
    and a single positional file *replaces* its default playlist, so every
    FreshFeed launch starts from a clean list instead of appending to last
    night's. Playback still goes through yt-dlp, which Haruna drives itself.
    """
    import shutil
    import subprocess

    cfg = config.load(args.config)
    conn = _connect(cfg)
    day = args.day or db.local_day()
    items = select_picks_or_bands(conn, cfg, day)
    if not items:
        print(f"nothing served on {day}", file=sys.stderr)
        return 3
    limit = args.limit or len(items)
    picked = items[:limit]
    out_dir = Path(cfg.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    m3u = out_dir / f"play-{day}.m3u"
    lines = ["#EXTM3U"]
    for pick in picked:
        lines.append(f"#EXTINF:-1,{pick.title[:90]}")
        lines.append(f"https://www.youtube.com/watch?v={pick.video_id}")
    m3u.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"queued     {len(picked)} items -> {m3u}")
    if args.dry_run:
        return 0
    env = dict(os.environ)
    env["PATH"] = f"{Path.home()}/.local/bin:" + env.get("PATH", "/usr/bin:/bin")
    if not (shutil.which("yt-dlp", path=env["PATH"])):
        print(
            "yt-dlp not found on PATH; the player cannot resolve YouTube",
            file=sys.stderr,
        )
        return 2
    player = args.player
    if player == "auto":
        # Haruna first: it is the player with a usable playlist UI.
        player = "haruna" if shutil.which("haruna", path=env["PATH"]) else "mpv"
    exe = shutil.which(player, path=env["PATH"]) or player
    cmd = _player_command(player, m3u, exe)
    print("player     " + " ".join(cmd))
    if args.detach:
        subprocess.Popen(
            cmd,
            env=env,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return 0
    return subprocess.call(cmd, env=env)


def select_picks_or_bands(conn, cfg, day):
    """Today's picks via whichever selector wrote them."""
    return select.picks_for_day(conn, day, cfg.filters.languages)


def cmd_knobs(args: argparse.Namespace) -> int:
    """List, reset or clear what the local page changed."""
    cfg = config.load(args.config)
    conn = _connect(cfg)
    if args.clear_feedback:
        removed = db.clear_feedback(conn)
        db.audit(conn, "feedback", f"cleared {removed}")
        conn.commit()
        print(f"feedback   cleared {removed} verdict(s)")
        conn.close()
        return 0
    if args.reset_all:
        cur = conn.execute("DELETE FROM rules WHERE key LIKE 'override:%'")
        db.audit(conn, "knobs", f"reset all ({cur.rowcount})")
        conn.commit()
        print(f"knobs      removed {cur.rowcount} override(s)")
        conn.close()
        return 0
    if args.reset:
        name = args.reset
        if name not in config.KNOBS:
            print(f"unknown knob: {name}", file=sys.stderr)
            conn.close()
            return 2
        conn.execute(
            "DELETE FROM rules WHERE key = ?", (config.override_key(name),)
        )
        db.audit(conn, name, "reset")
        conn.commit()
        print(f"knobs      reset {name} to the config file")
        conn.close()
        return 0

    current = {
        "general.target_items": cfg.target_items,
        "general.max_per_channel": cfg.max_per_channel,
        "bands.depth": cfg.bands.depth,
        "bands.adjacent": cfg.bands.adjacent,
        "bands.novel": cfg.bands.novel,
        "bands.discovery_floor": cfg.bands.discovery_floor,
        "bands.depth_clamp": list(cfg.bands.depth_clamp),
    }
    overrides = {
        r["key"].split(":", 1)[1]: r["value"]
        for r in conn.execute("SELECT key, value FROM rules WHERE key LIKE 'override:%'")
    }
    for name in config.KNOBS:
        mark = "*" if name in overrides else " "
        print(f" {mark} {name:<26} {current.get(name)}")
    print("  (* = set from the local page; `freshfeed knobs --reset NAME`)")
    ups, downs = conn.execute(
        "SELECT SUM(verdict='up'), SUM(verdict='down') FROM feedback"
    ).fetchone()
    print(f"  feedback: {ups or 0} up, {downs or 0} down  (`--clear-feedback` to drop)")
    conn.close()
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Serve today's page on loopback with thumbs and tier-1 knobs."""
    cfg = config.load(args.config)
    conn = _connect(cfg)
    page = cfg.path(cfg.output_dir) / "today.html"
    conn.close()
    if not page.exists():
        print("no page yet; run `freshfeed run` first", file=sys.stderr)
        return 2
    httpd, url = web.serve(cfg, port=args.port)
    print(f"serving   {url}  (Ctrl-C to stop)")
    print("token     stored in ~/.local/state/freshfeed/web-token (0600)")
    if args.open:
        import webbrowser

        webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.shutdown()
    return 0


def cmd_dup_report(args: argparse.Namespace) -> int:
    """Dry run for the subject gate: what it would have caught, and why."""
    cfg = config.load(args.config)
    conn = _connect(cfg)
    window = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT served_on, title FROM videos "
        "WHERE served_on IS NOT NULL AND served_on >= ? ORDER BY served_on, title",
        (window,),
    ).fetchall()
    titles = [r["title"] for r in rows]
    if len(titles) < 2:
        print(f"not enough served titles in the last {args.days} days ({len(titles)})")
        return 0

    # The report analyses the served window, so it must apply the same
    # feed-calibrated cut-offs the selector applies to that window.
    feed_dup_max, feed_theme_max = dup.feed_cutoffs(len(titles))
    rules = dup.Rules(
        cosine=cfg.dup.cosine,
        trigram=cfg.dup.trigram,
        theme_cap=cfg.dup.theme_cap,
    ).scaled(
        len(titles), dup_df_max=feed_dup_max, theme_df_max=feed_theme_max
    )
    pairs = dup.find_pairs(titles, rules)
    dups = [p for p in pairs if p[0] == "duplicate"]
    themes = [p for p in pairs if p[0] == "theme"]

    print(
        f"{len(titles)} titles served in {args.days} days · "
        f"df cut-offs duplicate<={rules.dup_df_max} theme<={rules.theme_df_max} · "
        f"cosine>={rules.cosine} trigram>={rules.trigram}"
    )
    print(f"\nduplicates (same named subject): {len(dups)}")
    for _kind, tok, cos, jac, i, j in dups[: args.limit]:
        print(f"  {tok:<18} {cos:.2f}/{jac:.2f}  {rows[i]['served_on']}")
        print(f"      {titles[i][:70]}")
        print(f"      {titles[j][:70]}")
    print(f"\ntheme pairs (same genre, capped at {rules.theme_cap}/day): {len(themes)}")
    for _kind, tok, cos, jac, i, j in themes[: args.limit]:
        print(f"  {tok:<18} {cos:.2f}/{jac:.2f}")
        print(f"      {titles[i][:70]}")
        print(f"      {titles[j][:70]}")

    # What the gate would do to a fresh selection today, without changing anything.
    corp = corpus.load_corpus(conn, cfg.path(cfg.db_path))
    sel = bands.select(conn, cfg, corp, day=db.local_day(), target=cfg.target_items)
    gate = [w for w in sel.warnings if "topic gate" in w]
    print("\ndry run against today's candidate pool:")
    for warning in gate:
        print(f"  {warning}")
    if not gate:
        print("  nothing would be dropped")
    print(
        "\nthe gate is "
        + ("ON" if cfg.dup.enabled else "OFF (dark: measured only)")

        + "; set [dup] enabled = true to enforce it"
    )
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    sys.stdout.write(report.render_report(conn, cfg, days=args.days))
    return 0


def cmd_add_channel(args: argparse.Namespace) -> int:
    cfg = config.load(args.config)
    conn = _connect(cfg)
    raw = args.url.strip().rstrip("/")
    cid = None
    if raw.startswith("UC") and len(raw) == 24:
        cid = raw
    elif "/channel/UC" in raw:
        cid = raw.split("/channel/")[1][:24]
    if not cid:
        print(
            "handle/URL resolution is not implemented yet; pass the channel's UC… id "
            "(youtube.com/channel/UC…)",
            file=sys.stderr,
        )
        return 2
    db.upsert_channel(conn, cid, origin="manual", active=1)
    conn.commit()
    print(f"added {cid}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="freshfeed", description="Local novelty-first YouTube feed"
    )
    p.add_argument("--version", action="version", version=f"freshfeed {__version__}")
    p.add_argument("--config", help="path to config.toml", default=None)
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("seed", help="import a Google Takeout export")
    s.add_argument(
        "--takeout", required=True, help="Takeout directory or archive member dir"
    )
    s.set_defaults(func=cmd_seed)

    r = sub.add_parser("run", help="poll channels, select, render")
    r.add_argument(
        "--no-fetch", action="store_true", help="skip network; render from stored data"
    )
    r.add_argument(
        "--more",
        type=int,
        default=0,
        metavar="N",
        help="top up beyond today's target by N items",
    )
    r.set_defaults(func=cmd_run)

    st = sub.add_parser("stats", help="show database summary")
    st.set_defaults(func=cmd_stats)

    ex = sub.add_parser(
        "export-subs", help="write a subscriptions CSV of never-watched channels"
    )
    ex.add_argument(
        "--out",
        default="~/.local/share/freshfeed/out/discovery-subscriptions.csv",
        help="output CSV path",
    )
    ex.set_defaults(func=cmd_export_subs)

    dc = sub.add_parser("discover", help="run the query buckets now")
    dc.set_defaults(func=cmd_discover)

    q = sub.add_parser("queries", help="print the day's generated search queries")
    q.add_argument("--explain", action="store_true", help="show provenance per query")
    q.set_defaults(func=cmd_queries)

    af = sub.add_parser(
        "affinity", help="build the corpus and print threshold decision"
    )
    af.add_argument(
        "--rebuild", action="store_true", help="ignore the cache and rebuild"
    )
    af.set_defaults(func=cmd_affinity)

    ex = sub.add_parser("expand", help="related-video expansion from served seeds")
    ex.add_argument("--dry-run", action="store_true", help="count without writing")
    ex.set_defaults(func=cmd_expand)

    pl = sub.add_parser(
        "play", help="queue today's items into Haruna (yt-dlp playback)"
    )
    pl.add_argument("--limit", type=int, default=None, help="first N items only")
    pl.add_argument("--day", default=None)
    pl.add_argument(
        "--player",
        choices=("auto", "haruna", "mpv"),
        default="auto",
        help="player to launch (default: haruna if installed, else mpv)",
    )
    pl.add_argument(
        "--dry-run", action="store_true", help="write the m3u, do not launch"
    )
    pl.add_argument(
        "--detach", action="store_true", help="launch and return immediately"
    )
    pl.set_defaults(func=cmd_play)

    kn = sub.add_parser("knobs", help="list/reset knobs set from the local page")
    kn.add_argument("--reset", metavar="NAME", help="drop one override")
    kn.add_argument("--reset-all", action="store_true", help="drop every override")
    kn.add_argument(
        "--clear-feedback", action="store_true", help="forget every thumbs verdict"
    )
    kn.set_defaults(func=cmd_knobs)

    sv = sub.add_parser("serve", help="local page with thumbs + knobs (loopback)")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--open", action="store_true", help="open a browser tab")
    sv.set_defaults(func=cmd_serve)

    dp = sub.add_parser(
        "dup-report", help="near-duplicate / same-theme dry run (no changes)"
    )
    dp.add_argument("--days", type=int, default=14, help="window in days (default 14)")
    dp.add_argument("--limit", type=int, default=12, help="pairs to print per kind")
    dp.set_defaults(func=cmd_dup_report)

    rp = sub.add_parser("report", help="band/query attention report")
    rp.add_argument("--days", type=int, default=7, help="window in days (default 7)")
    rp.set_defaults(func=cmd_report)

    di = sub.add_parser("dismiss", help="never offer this video again")
    di.add_argument("video", help="video id or URL")
    di.add_argument("--reason", default=None)
    di.set_defaults(func=cmd_dismiss)

    dch = sub.add_parser(
        "dismiss-channel", help="deactivate a channel and withdraw its videos"
    )
    dch.add_argument("channel", help="channel id or /channel/UC… URL")
    dch.set_defaults(func=cmd_dismiss_channel)

    td = sub.add_parser("today", help="list today's items with ids")
    td.add_argument("--day", default=None)
    td.set_defaults(func=cmd_today)

    sb = sub.add_parser(
        "subscribe", help="add never-watched channels to FreeTube profiles"
    )
    sb.add_argument("--force", action="store_true")
    sb.set_defaults(func=cmd_subscribe)

    v = sub.add_parser("verify", help="check the hard guarantees")
    v.set_defaults(func=cmd_verify)

    te = sub.add_parser(
        "telemetry", help="watch-telemetry sidecar (daemon, or one pass with --once)"
    )
    te.add_argument(
        "--once",
        action="store_true",
        help="attach once, sample a few seconds, print a summary, exit",
    )
    te.set_defaults(func=cmd_telemetry)

    pu = sub.add_parser("push", help="add today's picks as a FreeTube playlist")
    pu.add_argument("--day", help="YYYY-MM-DD (default: today)")
    pu.add_argument(
        "--db",
        help="path to FreeTube playlists.db (default: ~/.config/FreeTube/playlists.db)",
    )
    pu.add_argument("--name", default="FreshFeed", help="playlist name prefix")
    pu.add_argument(
        "--keep", type=int, default=7, help="keep this many daily playlists"
    )
    pu.add_argument("--dry-run", action="store_true")
    pu.add_argument(
        "--force", action="store_true", help="write even if FreeTube is running"
    )
    pu.set_defaults(func=cmd_push)

    a = sub.add_parser("add-channel", help="add a channel by UC… id")
    a.add_argument("url")
    a.set_defaults(func=cmd_add_channel)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except config.ConfigError as exc:
        print(f"fatal: {exc}", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"fatal: {exc}", file=sys.stderr)
        return 1
