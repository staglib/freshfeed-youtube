#!/usr/bin/env python3
"""Measure a Google Takeout watch-history export.

Reads the HTML export (the format Google actually produced) and reports
aggregates only: no titles, no channel names.
"""

import csv
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

BLOCK = re.compile(r'<div class="content-cell[^"]*">(.*?)</div>', re.S)
VID = re.compile(r"watch\?v=([A-Za-z0-9_-]{11})")
CHAN = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")
DATE = re.compile(
    r"([A-Z][a-z]{2} \d{1,2}, \d{4}, \d{1,2}:\d{2}:\d{2}\s*[AP]M)\s+[A-Z]{2,5}"
)

HERE = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".")
HIST = HERE / "Takeout/YouTube and YouTube Music/history/watch-history.html"
SUBS = HERE / "Takeout/YouTube and YouTube Music/subscriptions/subscriptions.csv"


def parse_date(text):
    for fmt in ("%b %d, %Y, %I:%M:%S %p", "%d %b %Y, %I:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def main():
    html = HIST.read_text(encoding="utf-8", errors="replace")
    blocks = BLOCK.findall(html)

    videos = Counter()
    chan_last = {}
    chan_count = Counter()
    undated = no_video = 0

    for b in blocks:
        v = VID.search(b)
        c = CHAN.search(b)
        d = DATE.search(b)
        dt = parse_date(d.group(1)) if d else None
        if dt is None:
            undated += 1
        if not v:
            no_video += 1
        if v:
            videos[v.group(1)] += 1
        if c:
            cid = c.group(1)
            chan_count[cid] += 1
            if dt and (cid not in chan_last or dt > chan_last[cid]):
                chan_last[cid] = dt

    subs = set()
    if SUBS.exists():
        with SUBS.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                cid = (row.get("Channel Id") or "").strip()
                if cid.startswith("UC"):
                    subs.add(cid)

    now = max(chan_last.values()) if chan_last else datetime.now(timezone.utc)
    cutoff = now - timedelta(days=90)

    never = subs - set(chan_count)
    stale = {c for c, d in chan_last.items() if d < cutoff} - subs
    recent = {c for c, d in chan_last.items() if d >= cutoff}

    top10 = sum(n for _, n in chan_count.most_common(10))
    total_w = sum(chan_count.values())

    print(f"blocks parsed         {len(blocks):,}")
    print(f"  undated             {undated:,}")
    print(f"  no video id         {no_video:,}")
    print(f"unique videos         {len(videos):,}")
    print(f"repeat watches        {sum(videos.values()) - len(videos):,}")
    print(f"unique channels       {len(chan_count):,}")
    print(
        f"date range            {min(chan_last.values()):%Y-%m-%d} .. {max(chan_last.values()):%Y-%m-%d}"
    )
    print()
    print(f"subscriptions         {len(subs):,}")
    print(f"  never watched       {len(never):,}")
    print()
    print(f"pool B  (<=90 days)   {len(recent):,}")
    print(f"pool A  (>90 days)    {len(stale):,}")
    print(f"pool A  (never sub)   {len(never):,}")
    print(f"pool A total          {len(stale) + len(never):,}")
    print()
    print(f"top-10 channel share  {top10 / total_w * 100:.1f}% of watches")
    print(
        f"single top channel    {chan_count.most_common(1)[0][1] / total_w * 100:.1f}%"
    )
    print()
    need = 8 * 14
    print(f"8/day x 14 days needs {need} distinct channels from pool A")
    print("verdict              ", "OK" if len(stale) + len(never) >= need else "THIN")


if __name__ == "__main__":
    main()
