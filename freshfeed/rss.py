"""Channel RSS: fetch and parse YouTube's per-channel feed."""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

ATOM = "http://www.w3.org/2005/Atom"
YT = "http://www.youtube.com/xml/schemas/2015"
MEDIA = "http://search.yahoo.com/mrss/"

FEED_URL = "https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
CHANNEL_HREF = re.compile(r"/channel/(UC[A-Za-z0-9_-]{22})")
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
USER_AGENT = "freshfeed/0.1 (+local, single user; one request per channel per day)"


@dataclass
class FeedVideo:
    video_id: str
    channel_id: str
    title: str
    published_at: str | None
    is_short: int
    views: int | None


@dataclass
class Feed:
    channel_id: str
    channel_name: str | None
    videos: list[FeedVideo]


class ChannelGone(Exception):
    """The channel no longer exists (404/410). Deactivate it, do not count it as a fault."""


class RateLimited(Exception):
    """YouTube is throttling this IP. Stop the run rather than making it worse."""


def fetch(url: str, timeout: int = 15, retries: int = 2) -> bytes:
    last: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise ChannelGone(url) from exc
            if exc.code in (429, 403):
                raise RateLimited(f"HTTP {exc.code} for {url}") from exc
            last = exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"fetch failed for {url}: {last}")


def parse_channel_id(xml_bytes: bytes) -> str | None:
    """Recover the UC… channel id.

    Both `<id>yt:channel:…</id>` and `<yt:channelId>` drop the leading "UC";
    only the canonical link carries the full id.
    """
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None

    for link in root.findall(f"{{{ATOM}}}link"):
        if link.get("rel") == "alternate":
            match = CHANNEL_HREF.search(link.get("href", ""))
            if match:
                return match.group(1)

    node = root.find(f"{{{ATOM}}}id")
    if node is not None and node.text and node.text.startswith("yt:channel:"):
        cid = node.text.split(":", 2)[2]
        if len(cid) == 24 and cid.startswith("UC"):
            return cid
        if len(cid) == 22:
            return "UC" + cid

    uri = root.find(f"{{{ATOM}}}author/{{{ATOM}}}uri")
    if uri is not None and uri.text:
        match = CHANNEL_HREF.search(uri.text)
        if match:
            return match.group(1)

    return None


def parse_feed(xml_bytes: bytes, fallback_channel: str | None = None) -> Feed:
    root = ET.fromstring(xml_bytes)
    channel_id = parse_channel_id(xml_bytes) or fallback_channel or ""

    name_node = root.find(f"{{{ATOM}}}title")
    channel_name = (
        name_node.text.strip() if name_node is not None and name_node.text else None
    )

    videos: list[FeedVideo] = []
    for entry in root.findall(f"{{{ATOM}}}entry"):
        vid_node = entry.find(f"{{{YT}}}videoId")
        if vid_node is None or not vid_node.text:
            id_node = entry.find(f"{{{ATOM}}}id")
            if (
                id_node is None
                or not id_node.text
                or not id_node.text.startswith("yt:video:")
            ):
                continue
            video_id = id_node.text.split(":", 2)[2]
        else:
            video_id = vid_node.text.strip()

        title_node = entry.find(f"{{{ATOM}}}title")
        title = (title_node.text or "").strip() if title_node is not None else ""

        if not VIDEO_ID.match(video_id):
            continue  # malformed id: never interpolate it into HTML or SQL

        published_node = entry.find(f"{{{ATOM}}}published")
        published = (
            published_node.text.strip()
            if published_node is not None and published_node.text
            else None
        )

        href = ""
        for link in entry.findall(f"{{{ATOM}}}link"):
            if link.get("rel") == "alternate" and link.get("href"):
                href = link.get("href", "")
                break
        is_short = 1 if "/shorts/" in href else 0

        views = None
        stats = entry.find(f"{{{MEDIA}}}group/{{{MEDIA}}}statistics")
        if stats is not None and stats.get("views"):
            try:
                views = int(stats.get("views", ""))
            except ValueError:
                views = None

        videos.append(
            FeedVideo(
                video_id=video_id,
                channel_id=channel_id,
                title=title,
                published_at=published,
                is_short=is_short,
                views=views,
            )
        )

    return Feed(channel_id=channel_id, channel_name=channel_name, videos=videos)
