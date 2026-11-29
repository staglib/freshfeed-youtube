"""Plain-text report of band attention, query buckets, and the discovery funnel.

No dependencies: reads the database directly and formats fixed-width columns.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

BANDS = ("depth", "adjacent", "novel")
SOURCES = ("discover", "related", "freetube_cache")


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    vals = sorted(values)
    n = len(vals)
    if n % 2:
        return vals[n // 2]
    return (vals[n // 2 - 1] + vals[n // 2]) / 2


def render_report(
    conn: sqlite3.Connection, cfg, now: datetime | None = None, days: int = 7
) -> str:
    """Return the report as text."""
    now = now or datetime.now(timezone.utc)
    window_start = (now - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    lines: list[str] = []
    lines.append(f"# freshfeed report — last {days} days (since {window_start})")
    lines.append("")

    # --- per band -------------------------------------------------------
    lines.append("band      served  sessions  attn  played_s  completion")
    for band in BANDS:
        served = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE band = ? AND served_on >= ?",
            (band, window_start),
        ).fetchone()[0]
        srows = conn.execute(
            "SELECT coverage_s, duration_s, played_s, completed "
            "FROM watch_sessions WHERE band = ? AND started_at >= ?",
            (band, window_start),
        ).fetchall()
        attns: list[float] = []
        playeds: list[float] = []
        completed = 0
        for r in srows:
            cov = r["coverage_s"] or 0.0
            dur = r["duration_s"] or 0.0
            attns.append(min(1.0, cov / dur) if dur > 0 else 0.0)
            playeds.append(r["played_s"] or 0.0)
            completed += r["completed"] or 0
        n_sessions = len(srows)
        completion = completed / n_sessions if n_sessions else 0.0
        lines.append(
            f"{band:<8} {served:>7} {n_sessions:>9} "
            f"{_median(attns):>5.2f} {_median(playeds):>8.1f} {completion:>9.0%}"
        )
    lines.append("")

    # --- per bucket -----------------------------------------------------
    lines.append("bucket  stored  served  yield")
    bucket_rows = conn.execute(
        "SELECT bucket, COUNT(*) AS n FROM videos WHERE bucket IS NOT NULL "
        "GROUP BY bucket ORDER BY bucket"
    ).fetchall()
    for r in bucket_rows:
        bucket = r["bucket"]
        served = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE bucket = ? AND served_on >= ?",
            (bucket, window_start),
        ).fetchone()[0]
        stored = r["n"]
        yield_ = served / stored if stored else 0.0
        lines.append(f"{bucket:<40} {stored:>7} {served:>7} {yield_:>6.0%}")
    lines.append("")

    # --- discovery funnel -----------------------------------------------
    lines.append("source           stored  served")
    for source in SOURCES:
        stored = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE source = ?", (source,)
        ).fetchone()[0]
        served = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE source = ? AND served_on >= ?",
            (source, window_start),
        ).fetchone()[0]
        lines.append(f"{source:<15} {stored:>7} {served:>7}")

    return "\n".join(lines) + "\n"
