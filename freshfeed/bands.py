"""Bands: the allocation ledger and selection pass for the daily feed.

Replaces ``select.select`` when ``bands.enabled``.  Quotas are computed once by
fill-up (never transferred between bands), candidates are classified into
depth / adjacent / novel from the day's affinity thresholds, then three passes
fill the list: a global discovery floor, pool A first, then any source.
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .config import BandsConfig, Config
from .corpus import Thresholds, thresholds
from . import db, dup
from .select import Pick, allowed_row as _allowed_row, mark_served as _mark_served

BANDS = ("depth", "adjacent", "novel")
# Provenance that makes a low-affinity row novel-eligible (§5.2 P3).
NOVEL_KINDS = frozenset({"bridge", "probe", "related"})
DISCOVERY_SOURCES = frozenset({"discover", "related"})


@dataclass
class Candidate:
    video_id: str
    channel_id: str
    channel_name: str | None
    title: str
    published_at: str | None
    first_seen: str
    views: int | None
    bucket: str | None
    bucket_kind: str | None
    source: str
    affinity: float | None
    last_watched_at: str | None
    band: str = ""
    pool: str = "B"
    # Channel quality (design A). None means "not measured", never "bad".
    quality: float | None = None
    coverage: float = 0.0
    boost: int = 0

    @property
    def rank_key(self) -> str:
        """Published date, or first-seen for rows with no parseable age."""
        return self.published_at or self.first_seen or ""


def allocate(
    T: int,
    configured: tuple[int, int, int],
    supply: tuple[int, int, int],
    novel_ceiling: int,
) -> tuple[tuple[int, int, int], int]:
    """Compute band quotas by fill-up.  Returns ``(q, short)``.

    ``configured`` and ``supply`` are ``(depth, adjacent, novel)``.  No transfer
    between bands: every band starts at ``min(configured, supply)``, the deficit
    grows depth then adjacent up to their supply, then novel up to its ceiling,
    and whatever cannot be filled is ``short``.
    """
    q = [min(configured[i], supply[i]) for i in range(3)]
    D = T - sum(q)
    for i in (0, 1):
        grow = min(D, supply[i] - q[i])
        q[i] += grow
        D -= grow
    grow = min(D, novel_ceiling - q[2], supply[2] - q[2])
    q[2] += grow
    D -= grow
    return (q[0], q[1], q[2]), D


def effective_split(bands: BandsConfig, T: int) -> tuple[int, int, int]:
    """The configured split, with novel folded into adjacent when disabled."""
    if bands.novel_enabled:
        base = (bands.depth, bands.adjacent, bands.novel)
    else:
        base = (bands.depth, bands.adjacent + bands.novel, 0)
    total = sum(base)
    if total <= 0 or T == total:
        return base
    scaled = [round(x * T / total) for x in base]
    scaled[-1] += T - sum(scaled)
    return (scaled[0], scaled[1], scaled[2])


def classify(
    affinity: float,
    bucket_kind: str | None,
    thr: Thresholds,
    novel_enabled: bool,
) -> str:
    """Map a candidate to its band from affinity, provenance and thresholds.

    Provenance gate: a low-affinity row is novel only when ``bucket_kind`` is
    ``bridge``/``probe``/``related``.  Legacy discovery rows (and pinned/cache/
    RSS rows) have ``bucket_kind IS NULL`` and therefore can never be
    novel-eligible — this is deliberate (P3: relevance must be carried by a
    corpus-derived query), not a defect, so do not "fix" it by backfilling
    ``bucket_kind`` for old rows.
    """
    if novel_enabled and affinity < thr.novel_max and bucket_kind in NOVEL_KINDS:
        return "novel"
    if affinity >= thr.depth_min:
        return "depth"
    return "adjacent"


def per_query_cap(served_7d: int, pct: float, T: int) -> int:
    """Cap on items from any one non-NULL bucket in the trailing window.

    With no meaningful history the cap must not bind: a fresh or cleared DB has
    ``served_7d < T``, and a cap of 1 there would stop the discovery floor early
    (e.g. 8 legacy buckets × 1 = 8 of a 10-item floor).  ``cap = T`` is no
    effective cap, since a single run never serves more than ``T`` items total.
    """
    if served_7d < T:
        return T
    return max(1, int(pct * served_7d))


@dataclass
class BandSelection:
    items: list[Pick] = field(default_factory=list)
    pool_a_available: int = 0
    pool_b_available: int = 0
    pool_a_used: int = 0
    warnings: list[str] = field(default_factory=list)
    quota: dict[str, int] = field(default_factory=dict)
    used: dict[str, int] = field(default_factory=dict)
    short_day: int = 0
    weak_supply: bool = False
    floor_partial: int = 0
    thresholds: Thresholds | None = None
    bands: dict[str, str] = field(default_factory=dict)
    affinities: dict[str, float] = field(default_factory=dict)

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


def _measured_poor(r: Candidate, cfg: Config) -> bool:
    """True only for a channel measured as poor with enough coverage to say so.

    An unmeasured channel, or one whose score rests on a single weight, is never
    treated as poor — that is what stops the guard from punishing unknowns.
    """
    qc = cfg.quality
    if r.quality is None:
        return False
    if r.coverage < qc.poor_min_coverage:
        return False
    return r.quality < qc.poor_below


def candidates(
    conn: sqlite3.Connection, cfg: Config, now: datetime, day: str
) -> list[Candidate]:
    """Eligible rows, including discovery rows with no ``published_at``.

    Those rows are admitted on ``first_seen`` instead of being dropped, with
    ``published_at`` left NULL (never invented).
    """
    cutoff = (now - timedelta(days=cfg.max_age_days)).isoformat()
    rows = conn.execute(
        """
        SELECT v.video_id, v.channel_id, v.title, v.published_at, v.views,
               v.bucket, v.bucket_kind, v.source, v.first_seen, v.affinity,
               c.name AS channel_name, c.last_watched_at,
               c.quality AS channel_quality, c.coverage AS channel_coverage,
               (SELECT COUNT(*) FROM feedback f
                 WHERE f.channel_id = v.channel_id AND f.verdict = 'up') AS channel_ups
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
         WHERE v.served_on IS NULL
           AND v.dismissed = 0
           AND v.is_short = 0
           AND NOT EXISTS (SELECT 1 FROM watched w WHERE w.video_id = v.video_id)
           AND NOT EXISTS (SELECT 1 FROM dismissed d WHERE d.video_id = v.video_id)

           AND NOT EXISTS (SELECT 1 FROM videos s
                            WHERE s.channel_id = v.channel_id AND s.served_on = ?
                            GROUP BY s.channel_id HAVING COUNT(*) >= ?)
           AND (v.published_at >= ? OR (v.published_at IS NULL AND v.first_seen >= ?))
        """,
        (day, max(1, cfg.max_per_channel), cutoff, cutoff),
    ).fetchall()
    muted = db.muted_channels(conn, cfg.feedback.mute_after)
    out = []
    languages = cfg.filters.languages
    for r in rows:
        if r["channel_id"] in muted:
            continue
        if languages and not _allowed_row(
            conn, r["video_id"], r["title"], languages, r["channel_id"]
        ):
            continue
        out.append(
            Candidate(
                video_id=r["video_id"],
                channel_id=r["channel_id"],
                channel_name=r["channel_name"],
                title=r["title"],
                published_at=r["published_at"],
                first_seen=r["first_seen"],
                views=r["views"],
                bucket=r["bucket"],
                bucket_kind=r["bucket_kind"],
                source=r["source"],
                affinity=r["affinity"],
                last_watched_at=r["last_watched_at"],
                quality=r["channel_quality"],
                coverage=r["channel_coverage"] or 0.0,
                boost=int(r["channel_ups"] or 0),
            )
        )
    return out


def select(
    conn: sqlite3.Connection,
    cfg: Config,
    corpus,
    now: datetime | None = None,
    day: str | None = None,
    target: int | None = None,
) -> BandSelection:
    now = now or datetime.now(timezone.utc)
    day = day or datetime.now().strftime("%Y-%m-%d")
    T = cfg.target_items if target is None else target
    bands = cfg.bands

    split = effective_split(bands, T)
    configured = dict(zip(BANDS, split))
    ceiling_novel = math.ceil(1.5 * configured["novel"])

    rows = candidates(conn, cfg, now, day)
    for r in rows:
        if r.affinity is None:
            r.affinity = corpus.affinity(r.title)
    thr = thresholds(
        [r.affinity or 0.0 for r in rows], bands.depth_clamp, bands.novel_clamp
    )

    watched_cutoff = now - timedelta(days=cfg.lookback_days)

    def is_pool_a(r: Candidate) -> bool:
        last = _dt(r.last_watched_at)
        return last is None or last < watched_cutoff

    for r in rows:
        r.band = classify(r.affinity or 0.0, r.bucket_kind, thr, bands.novel_enabled)
        r.pool = "A" if is_pool_a(r) else "B"

    # Duplicate handling. Thresholds were fitted above, before any filtering, so
    # the band distribution does not shift because of the gate.
    dup_stats = {"cross_day": 0, "duplicate": 0, "theme": 0}
    guard = None
    if (cfg.dup.enabled or cfg.dup.dark) and rows:
        window = (now - timedelta(days=cfg.dup.lookback_days)).strftime("%Y-%m-%d")
        served_titles = [
            row["title"]
            for row in conn.execute(
                "SELECT title FROM videos WHERE served_on IS NOT NULL AND served_on >= ?",
                (window,),
            )
        ]
        # Rarity is counted against the feed (served window), not the whole
        # candidate pool: a subject in 10 of 2,400 candidates is still a repeat
        # when it shows up twice in today's list.
        # With almost nothing served yet a feed-based count is noise, so fall
        # back to the pool index until there is a real window (>= 10 titles).
        served_df = (
            dup.Index(served_titles).df if len(served_titles) >= 10 else None
        )
        # The cut-offs must be expressed in the same units as the df they are
        # compared against. Rarity is counted over the feed, so the cut-offs are
        # a fraction of the feed: passing them to scaled() and letting it
        # recompute pool ratios discarded them entirely (2026-12-01 audit).
        feed_dup_max, feed_theme_max = dup.feed_cutoffs(len(served_titles))
        rules = dup.Rules(
            cosine=cfg.dup.cosine,
            trigram=cfg.dup.trigram,
            theme_cap=cfg.dup.theme_cap,
        ).scaled(
            len(served_titles) + len(rows),
            dup_df_max=feed_dup_max,
            theme_df_max=feed_theme_max,
        )
        dup_index = dup.Index([r.title for r in rows] + served_titles)
        hits = dup.cross_day(
            served_titles, [r.title for r in rows], rules, index=dup_index, df=served_df
        )
        dup_stats["cross_day"] = sum(1 for hit in hits if hit)
        if cfg.dup.enabled:
            rows = [r for r, hit in zip(rows, hits) if hit is None]
        guard = dup.Guard(dup_index, rules, df=served_df)
        # A top-up runs selection again; without this the guard forgets what the
        # earlier round already served and the same subject slips through twice.
        for row in conn.execute(
            "SELECT title FROM videos WHERE served_on = ?", (day,)
        ):
            guard.add(row["title"])

    supply = Counter(r.band for r in rows)
    q, short = allocate(
        T,
        split,
        (supply["depth"], supply["adjacent"], supply["novel"]),
        ceiling_novel,
    )
    quota = dict(zip(BANDS, q))

    # Per-query trailing-7-day cap (non-NULL bucket only).  The denominator is
    # read from the database, never assumed to be T*7.
    window_start = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    served_7d = conn.execute(
        "SELECT COUNT(*) FROM videos WHERE served_on >= ?", (window_start,)
    ).fetchone()[0]
    cap = per_query_cap(served_7d, bands.per_query_week_cap, T)
    bucket_window: dict[str, int] = {
        r["bucket"]: r["n"]
        for r in conn.execute(
            "SELECT bucket, COUNT(*) AS n FROM videos "
            "WHERE served_on >= ? AND bucket IS NOT NULL GROUP BY bucket",
            (window_start,),
        )
    }

    band_rows = {b: [r for r in rows if r.band == b] for b in BANDS}
    discovery_rows = [r for r in rows if r.source in DISCOVERY_SOURCES]

    used = {"depth": 0, "adjacent": 0, "novel": 0}
    accepted: list[Candidate] = []
    # Seed with what earlier rounds already served today. Without it a top-up
    # round sees an empty counter and can hand the same channel its full cap a
    # second time (caught by the across-rounds test).
    per_channel: Counter[str] = Counter(
        r["channel_id"]
        for r in conn.execute(
            "SELECT channel_id FROM videos WHERE served_on = ?", (day,)
        )
    )
    pool_a_used = 0
    bands_map: dict[str, str] = {}
    affinities: dict[str, float] = {}

    def admissible(r: Candidate) -> bool:
        # The bands engine used to hard-cap one video per channel and ignored
        # general.max_per_channel entirely, so the dial did nothing here.
        return per_channel[r.channel_id] < max(1, cfg.max_per_channel)

    def accept(r: Candidate, guard_add: bool = True) -> None:
        nonlocal pool_a_used
        accepted.append(r)
        used[r.band] += 1
        per_channel[r.channel_id] += 1
        bands_map[r.video_id] = r.band
        affinities[r.video_id] = r.affinity or 0.0
        if r.pool == "A":
            pool_a_used += 1
        if guard is not None and guard_add:
            guard.add(r.title)

    def take(rows_: list[Candidate], budget: int, only_pool_a: bool = False) -> int:
        """Fill from ``rows_``, deferring measured-poor channels to a second pass.

        Design A: quality must not exclude a channel that nothing else can
        replace. A poor channel therefore loses a slot to any other candidate,
        but is still admitted when the band would otherwise stay short.
        """
        taken = _take(rows_, budget, only_pool_a, allow_poor=False)
        if taken < budget:
            taken += _take(rows_, budget - taken, only_pool_a, allow_poor=True)
        return taken

    def _take(
        rows_: list[Candidate],
        budget: int,
        only_pool_a: bool,
        allow_poor: bool,
    ) -> int:
        taken = 0
        by_bucket: dict[str, list[Candidate]] = {}
        for r in sorted(rows_, key=lambda r: (r.boost, r.rank_key), reverse=True):
            by_bucket.setdefault(r.bucket or "", []).append(r)
        buckets = sorted(by_bucket)
        cursors = {b: 0 for b in buckets}
        progressed = True
        while taken < budget and progressed:
            progressed = False
            for b in buckets:
                if taken >= budget:
                    break
                lst = by_bucket[b]
                while cursors[b] < len(lst):
                    r = lst[cursors[b]]
                    cursors[b] += 1
                    progressed = True
                    if not admissible(r):
                        continue
                    if used[r.band] >= quota[r.band]:
                        continue
                    if only_pool_a and r.pool != "A":
                        continue
                    if not allow_poor and _measured_poor(r, cfg):
                        continue
                    if r.bucket and bucket_window.get(r.bucket, 0) >= cap:
                        continue
                    gate_refused = False
                    if guard is not None:
                        reason = guard.check(r.title)
                        if reason is not None:
                            dup_stats[reason.split(":", 1)[0]] += 1
                            if cfg.dup.enabled:
                                continue
                            # Dark mode: keep the item, but do NOT add it to the
                            # guard — enabled mode would have refused it, so the
                            # simulated cluster must not include it either.
                            gate_refused = True
                    accept(r, guard_add=not gate_refused)
                    bucket_window[r.bucket] = bucket_window.get(r.bucket, 0) + 1
                    taken += 1
                    break
        return taken

    # Pass 0 — global discovery floor, charged to each item's own band.
    taken_floor = take(discovery_rows, bands.discovery_floor)
    floor_partial = bands.discovery_floor - taken_floor

    # Pass 1 — pool A first, across bands.
    P = math.ceil(T * bands.pool_a_min_pct)
    for b in BANDS:
        budget = min(quota[b] - used[b], P - pool_a_used)
        if budget <= 0:
            continue
        take(band_rows[b], budget, only_pool_a=True)

    # Pass 2 — fill remaining band quota from any source.
    for b in BANDS:
        budget = quota[b] - used[b]
        if budget <= 0:
            continue
        take(band_rows[b], budget)

    items = [
        Pick(
            video_id=r.video_id,
            channel_id=r.channel_id,
            channel_name=r.channel_name,
            title=r.title,
            published_at=r.published_at,
            views=r.views,
            bucket=r.bucket or "unassigned",
            pool=r.pool,
        )
        for r in accepted
    ]

    # A gate refusal after `allocate` can leave the day short; `short` was
    # computed from pre-gate supply, so the real deficit has to win.
    short = max(short, T - len(accepted))

    pool_a_available = sum(1 for r in rows if r.pool == "A")
    warnings: list[str] = []
    if short > 0:
        warnings.append(
            f"short day: {short} of {T} slots could not be filled "
            f"(quotas {quota}, supply {dict(supply)})"
        )
    if floor_partial > 0:
        warnings.append(
            f"discovery floor partial: {taken_floor}/{bands.discovery_floor}"
        )
    if pool_a_used < P:
        warnings.append(
            f"pool A short: {pool_a_used}/{P} slots filled "
            f"({pool_a_available} available)"
        )

    dup_total = sum(dup_stats.values())
    if dup_total and cfg.dup.enabled:
        warnings.append(
            "topic gate dropped "
            f"{dup_stats['duplicate']} duplicate(s), {dup_stats['theme']} over the "
            f"theme cap and {dup_stats['cross_day']} repeat(s) of recent days"
        )
    elif dup_total:
        warnings.append(
            "topic gate (dry run) flagged "
            f"{dup_stats['duplicate']} duplicate(s), {dup_stats['theme']} over the "
            f"theme cap and {dup_stats['cross_day']} repeat(s) of recent days "
            "(approximate: the day still fills with the gate off)"
        )

    return BandSelection(
        items=items,
        pool_a_available=pool_a_available,
        pool_b_available=len(rows) - pool_a_available,
        pool_a_used=pool_a_used,
        warnings=warnings,
        quota=quota,
        used=used,
        short_day=short,
        weak_supply=thr.weak_supply,
        floor_partial=floor_partial,
        thresholds=thr,
        bands=bands_map,
        affinities=affinities,
    )


def mark_served(conn: sqlite3.Connection, selection: BandSelection, day: str) -> None:
    """Mark the day's picks served, recording their band and affinity."""
    _mark_served(conn, selection.items, day)
    conn.executemany(
        "UPDATE videos SET band = ?, affinity = ? WHERE video_id = ?",
        [
            (selection.bands[p.video_id], selection.affinities[p.video_id], p.video_id)
            for p in selection.items
        ],
    )
