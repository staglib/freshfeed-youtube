"""Rendering: today.html, latest.json."""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .select import Pick, Selection


def _age(published: str | None, now: datetime) -> str:
    if not published:
        return ""
    try:
        dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return ""
    delta = now - dt
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() // 60)}m"
    if hours < 48:
        return f"{int(hours)}h"
    return f"{int(hours // 24)}d"


def _views(n: int | None) -> str:
    if not n:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M views"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K views"
    return f"{n} views"


def _health(conn: sqlite3.Connection) -> list[str]:
    since = (
        (datetime.now(timezone.utc) - timedelta(days=3))
        .replace(microsecond=0)
        .isoformat()
    )
    rows = conn.execute(
        """
        SELECT source, MAX(ts) AS last_ts, SUM(CASE WHEN error IS NULL THEN 1 ELSE 0 END) AS ok,
               SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS failed
          FROM runs
         WHERE ts >= ?
         GROUP BY source
         ORDER BY source
        """,
        (since,),
    ).fetchall()
    out = []
    for r in rows:
        status = "ok" if (r["failed"] or 0) == 0 else f"{r['failed']} failed"
        out.append(f"{r['source']}: {status}")
    return out


CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; padding: 32px 20px 64px; background: #14161a; color: #e6e8eb;
       font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 860px; margin: 0 auto; }
h1 { font-size: 20px; margin: 0 0 4px; font-weight: 600; }
.meta { color: #9aa3ad; font-size: 13px; margin-bottom: 8px; }
.warn { border-left: 3px solid #d9a441; background: #241f14; color: #f0d9a8;
        padding: 8px 12px; margin: 12px 0; font-size: 13px; border-radius: 4px; }
ul { list-style: none; padding: 0; margin: 20px 0 0; }
li { display: flex; gap: 14px; padding: 14px 0; border-top: 1px solid #242a31; }
li:first-child { border-top: 0; }
img { width: 168px; height: 94px; object-fit: cover; border-radius: 6px; background: #0b0d10; flex: none; }
.body { min-width: 0; }
.title { font-size: 15px; font-weight: 600; margin: 0 0 4px; }
.title a { color: #e6e8eb; text-decoration: none; }
.title a:hover { text-decoration: underline; }
.sub { color: #9aa3ad; font-size: 13px; }
.sub .chan { color: #c8cdd3; }
.tags { margin-top: 6px; font-size: 12px; color: #7f8892; }
.tags span { margin-right: 10px; }
.links { margin-top: 6px; font-size: 12px; }
.links a { color: #6ea8fe; text-decoration: none; margin-right: 12px; }
footer { margin-top: 36px; color: #6f7780; font-size: 12px; }
"""


def render_html(
    conn: sqlite3.Connection,
    selection: Selection,
    out: Path,
    now: datetime,
    lookback_days: int = 90,
) -> None:
    rows = []
    for p in selection.items:
        vid = html.escape(p.video_id, quote=True)
        thumb = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
        watch = f"https://youtu.be/{vid}"
        rows.append(
            f"""<li>
  <img src="{thumb}" alt="" loading="lazy">
  <div class="body">
    <p class="title"><a href="{watch}" target="_blank" rel="noopener noreferrer">{html.escape(p.title)}</a></p>
    <div class="sub"><span class="chan">{html.escape(p.channel_name or p.channel_id)}</span>
      &middot; {_age(p.published_at, now)} ago &middot; {_views(p.views)}</div>
    <div class="tags"><span>pool {p.pool}</span><span>{html.escape(p.bucket)}</span></div>
    <div class="links"><a href="{watch}" target="_blank" rel="noopener noreferrer">watch on YouTube</a>
      <a href="{watch}">copy link</a></div>
  </div>
</li>"""
        )

    warns = "".join(
        f'<div class="warn">{html.escape(w)}</div>' for w in selection.warnings
    )
    health = " &middot; ".join(html.escape(h) for h in _health(conn))
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FreshFeed — {now:%Y-%m-%d}</title>
<style>{CSS}</style></head>
<body><main>
<h1>FreshFeed</h1>
<div class="meta">{now:%A %d %B %Y, %H:%M} &middot; {len(selection.items)} items
 &middot; {selection.pool_a_used} from never-watched channels ({selection.pool_a_share:.0%})</div>
<div class="meta">{health}</div>
{warns}
<ul>{"".join(rows)}</ul>
<footer>pool A = no watch in {lookback_days} days or never watched.
 Seen here once, clicked or not, it is never offered again.
 Dismiss anything else: <code>freshfeed dismiss &lt;video-id&gt;</code>.
</footer>
</main></body></html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")


def render_json(selection: Selection, out: Path, now: datetime) -> None:
    payload = {
        "generated_at": now.isoformat(),
        "pool_a_used": selection.pool_a_used,
        "pool_a_available": selection.pool_a_available,
        "pool_b_available": selection.pool_b_available,
        "warnings": selection.warnings,
        "items": [
            {
                "video_id": p.video_id,
                "channel_id": p.channel_id,
                "channel": p.channel_name,
                "title": p.title,
                "published_at": p.published_at,
                "views": p.views,
                "bucket": p.bucket,
                "pool": p.pool,
                "url": f"https://youtu.be/{p.video_id}",
            }
            for p in selection.items
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
