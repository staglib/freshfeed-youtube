"""Google Takeout readers: watch history (HTML or JSON) and subscriptions CSV."""

from __future__ import annotations

import csv
import json
import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

VID = re.compile(r"(?:watch\?v=|/shorts/)([A-Za-z0-9_-]{11})")
CHAN = re.compile(r"youtube\.com/channel/(UC[A-Za-z0-9_-]{22})")
DATE_HTML = re.compile(
    r"([A-Z][a-z]{2} \d{1,2}, \d{4}, \d{1,2}:\d{2}:\d{2}\s*[AP]M)\s*([A-Z]{2,5})?"
)
SLUG = re.compile(
    r"^(?:https?://)?(?:www\.)?youtube\.com/"
    r"(?:channel/(UC[A-Za-z0-9_-]{22})|@([A-Za-z0-9._-]+))"
)

# Takeout writes local wall-clock time plus an abbreviation. Unknown zones fall
# back to UTC rather than pretending the wall clock is UTC.
TZ_OFFSETS = {
    "UTC": 0,
    "GMT": 0,
    "EST": -5,
    "EDT": -4,
    "CST": -6,
    "CDT": -5,
    "MST": -7,
    "MDT": -6,
    "PST": -8,
    "PDT": -7,
    "BST": 1,
    "CET": 1,
    "CEST": 2,
    "IST": 5.5,
    "AEST": 10,
    "AEDT": 11,
}


@dataclass
class WatchEvent:
    video_id: str | None
    channel_id: str | None
    when: datetime | None
    title: str | None = None


@dataclass
class Subscription:
    channel_id: str
    title: str


def _parse_html_date(text: str) -> datetime | None:
    match = DATE_HTML.search(text)
    if not match:
        return None
    stamp = " ".join(match.group(1).split())
    tz_name = (match.group(2) or "UTC").upper()
    offset = TZ_OFFSETS.get(tz_name, 0)
    for fmt in ("%b %d, %Y, %I:%M:%S %p", "%d %b %Y, %I:%M:%S"):
        try:
            naive = datetime.strptime(stamp, fmt)
        except ValueError:
            continue
        return naive.replace(tzinfo=timezone(timedelta(hours=offset))).astimezone(
            timezone.utc
        )
    return None


class _CellParser(HTMLParser):
    """Streaming extractor for Takeout's content-cell blocks.

    Handles nested elements by tracking div depth, so a cell that contains an
    inner <div> is not truncated at the first closing tag.  Links are recorded
    as ``(href, anchor_text)`` pairs so the video title can be recovered.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[tuple[list[tuple[str, str]], str]] = []
        self._depth: int | None = None
        self._links: list[list[str]] = []
        self._text: list[str] = []
        self._in_a = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div":
            if self._depth is None:
                if "content-cell" in (attrs.get("class") or ""):
                    self._depth = 0
                    self._links = []
                    self._text = []
            else:
                self._depth += 1
        elif tag == "a" and self._depth is not None:
            self._links.append([attrs.get("href") or "", ""])
            self._in_a = True

    def handle_endtag(self, tag):
        if tag == "a" and self._in_a:
            self._in_a = False
            return
        if tag != "div" or self._depth is None:
            return
        if self._depth == 0:
            self.cells.append((self._links, "".join(self._text)))
            self._depth = None
        else:
            self._depth -= 1

    def handle_data(self, data):
        if self._depth is None:
            return
        self._text.append(data)
        if self._in_a and self._links:
            self._links[-1][1] += data


def iter_history_html(path: str | Path, chunk_size: int = 1 << 20):
    """Yield WatchEvent from Takeout's watch-history.html, streamed."""
    parser = _CellParser()
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            parser.feed(chunk)
    parser.close()

    for links, text in parser.cells:
        video_id = None
        channel_id = None
        title = None
        for href, anchor in links:
            if video_id is None:
                match = VID.search(href)
                if match:
                    video_id = match.group(1)
                    title = anchor.strip() or None
            if channel_id is None:
                match = CHAN.search(href)
                if match:
                    channel_id = match.group(1)
        if not video_id:
            continue  # removed videos, ads, "Products: YouTube" explainers
        yield WatchEvent(video_id, channel_id, _parse_html_date(text), title)


def iter_json_array(path: str | Path, chunk_size: int = 1 << 20):
    """Yield objects from a top-level JSON array without loading the file."""
    decoder = json.JSONDecoder()
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        buf = ""
        pos = 0
        started = False
        eof = False

        def compact() -> None:
            nonlocal buf, pos
            if pos > chunk_size:
                buf = buf[pos:]
                pos = 0

        while True:
            compact()
            rest = buf[pos:].lstrip("\ufeff \t\r\n")
            if rest.startswith(","):
                rest = rest[1:].lstrip()
            if not started:
                if rest.startswith("["):
                    rest = rest[1:].lstrip()
                    started = True
                    pos = len(buf) - len(rest)
                elif rest == "" and not eof:
                    chunk = fh.read(chunk_size)
                    if chunk == "":
                        eof = True
                        continue
                    buf += chunk
                    continue
                else:
                    raise ValueError(
                        f"expected a JSON array at the top level of {path}"
                    )
            if rest.startswith("]"):
                return
            if rest == "":
                if eof:
                    return
                chunk = fh.read(chunk_size)
                if chunk == "":
                    eof = True
                else:
                    buf += chunk
                continue
            try:
                obj, end = decoder.raw_decode(rest)
            except ValueError:
                if eof:
                    return
                chunk = fh.read(chunk_size)
                if chunk == "":
                    eof = True
                    continue
                buf += chunk
                continue
            yield obj
            pos = len(buf) - len(rest) + end


def _parse_iso(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def iter_history_json(path: str | Path):
    """Yield WatchEvent from Takeout's watch-history.json."""
    for obj in iter_json_array(path):
        url = obj.get("titleUrl") or ""
        match = VID.search(str(url))
        if not match:
            continue
        details = " ".join(
            str(d.get("name", ""))
            for d in obj.get("details", [])
            if isinstance(d, dict)
        )
        if "Ads" in details:
            continue
        channel_id = None
        for sub in obj.get("subtitles", []) or []:
            slug = SLUG.match(str(sub.get("url", "")))
            if slug and slug.group(1):
                channel_id = slug.group(1)
                break
        yield WatchEvent(
            video_id=match.group(1),
            channel_id=channel_id,
            when=_parse_iso(str(obj.get("time", ""))),
            title=obj.get("title") or None,
        )


def find_history(root: str | Path) -> Path | None:
    root = Path(root)
    for name in ("watch-history.json", "watch-history.html"):
        hits = sorted(root.rglob(name))
        if hits:
            return hits[0]
    return None


def find_subscriptions(root: str | Path) -> Path | None:
    hits = sorted(Path(root).rglob("subscriptions.csv"))
    return hits[0] if hits else None


def iter_history(path: str | Path):
    """Dispatch on suffix."""
    p = Path(path)
    if p.suffix == ".json":
        return iter_history_json(p)
    if p.suffix in (".html", ".htm"):
        return iter_history_html(p)
    raise ValueError(f"unsupported history format: {p.suffix}")


def load_saved(root: str | Path) -> list[tuple[str, str | None]]:
    """Videos the user saved to a playlist but may never have watched.

    Takeout writes one CSV per playlist under `playlists/`, with a `Video ID`
    column. Saving is intent: it means the video was considered, so it must not
    later be presented as something new.
    """
    out: list[tuple[str, str | None]] = []
    for path in sorted(Path(root).rglob("playlists/*.csv")):
        with path.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                vid = (row.get("Video ID") or "").strip()
                if len(vid) == 11:
                    out.append(
                        (vid, (row.get("Playlist Video Creation Timestamp") or None))
                    )
    return out


def load_subscriptions(path: str | Path) -> list[Subscription]:
    out: list[Subscription] = []
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            cid = (row.get("Channel Id") or "").strip()
            if cid.startswith("UC") and len(cid) == 24:
                out.append(Subscription(cid, (row.get("Channel Title") or "").strip()))
    return out


SEARCH_Q = re.compile(r"search_query=([^&\"']+)")
SEARCHED_FOR = re.compile(r"searched for\s+(.+)", re.I)


def _decode_query(value: str) -> str:
    return urllib.parse.unquote_plus(value.strip())


def iter_searches_html(path: str | Path):
    """Yield ``(query, when)`` from Takeout's search-history.html, streamed."""
    parser = _CellParser()
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            parser.feed(chunk)
    parser.close()

    for links, text in parser.cells:
        query = None
        for href, _anchor in links:
            match = SEARCH_Q.search(href)
            if match:
                query = _decode_query(match.group(1))
                break
        if not query:
            match = SEARCHED_FOR.search(text)
            if match:
                query = match.group(1).strip()
        if not query:
            continue
        yield (query, _parse_html_date(text))


def iter_searches_json(path: str | Path):
    """Yield ``(query, when)`` from Takeout's search-history.json."""
    for obj in iter_json_array(path):
        url = str(obj.get("titleUrl") or "")
        match = SEARCH_Q.search(url)
        if not match:
            continue
        query = _decode_query(match.group(1))
        yield (query, _parse_iso(str(obj.get("time", ""))))


def find_search_history(root: str | Path) -> Path | None:
    hits = sorted(Path(root).rglob("search-history.html"))
    if not hits:
        hits = sorted(Path(root).rglob("search-history.json"))
    return hits[0] if hits else None


def iter_searches(path: str | Path):
    """Dispatch search history on suffix."""
    p = Path(path)
    if p.suffix == ".json":
        return iter_searches_json(p)
    if p.suffix in (".html", ".htm"):
        return iter_searches_html(p)
    raise ValueError(f"unsupported search-history format: {p.suffix}")
