"""Push today's picks into FreeTube as a local playlist.

FreeTube stores its data with NeDB: one JSON document per line in
`~/.config/FreeTube/<name>.db`. A playlist document is a normal record with a
`videos` array, so we can add one while the app is closed.

This is an unsupported integration point: it works with FreeTube 0.26, it can
break on a future schema change, and it must never be written while FreeTube is
running (the app holds the file in memory and would overwrite the change).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PLAYLIST_PREFIX = "freshfeed-"


class FreeTubeError(RuntimeError):
    pass


def _backup(path: Path, keep: int = 3) -> Path:
    """Copy the file aside and keep only the most recent backups."""
    backup = path.with_suffix(f".db.bak-{int(time.time())}")
    shutil.copy2(path, backup)
    older = sorted(
        path.parent.glob(path.name + ".bak-*"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in older[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass
    return backup


def default_db_path() -> Path:
    return Path(os.path.expanduser("~/.config/FreeTube/playlists.db"))


def default_profiles_path() -> Path:
    return Path(os.path.expanduser("~/.config/FreeTube/profiles.db"))


def default_cache_path() -> Path:
    return Path(os.path.expanduser("~/.config/FreeTube/subscription-cache.db"))


@dataclass
class CachedVideo:
    video_id: str
    channel_id: str
    channel_name: str | None
    title: str
    published_at: str | None
    is_short: int
    views: int | None


def iter_subscription_cache(path: Path | None = None):
    """Read FreeTube's subscription cache (NeDB) read-only.

    Yields one :class:`CachedVideo` per stored video.  The file is a private
    format with no compatibility contract, so an absent or malformed file yields
    nothing rather than raising.
    """
    p = path or default_cache_path()
    if not p.exists():
        return
    with open(p, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except json.JSONDecodeError:
                continue
            channel_id = doc.get("_id") or ""
            for v in doc.get("videos", []) or []:
                if not isinstance(v, dict):
                    continue
                vid = v.get("videoId") or ""
                if len(vid) != 11 or not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                    continue
                if v.get("isUpcoming") or v.get("isStation"):
                    continue
                published_at = None
                published = v.get("published")
                if isinstance(published, (int, float)):
                    try:
                        published_at = (
                            datetime.fromtimestamp(published / 1000, tz=timezone.utc)
                            .replace(microsecond=0)
                            .isoformat()
                        )
                    except (OverflowError, OSError, ValueError):
                        published_at = None
                length = v.get("lengthSeconds") or 0
                is_short = 1 if length and length <= 60 else 0
                yield CachedVideo(
                    video_id=vid,
                    channel_id=channel_id,
                    channel_name=v.get("author"),
                    title=v.get("title") or "(untitled)",
                    published_at=published_at,
                    is_short=is_short,
                    views=v.get("viewCount"),
                )


def push_subscriptions(
    channels: list[tuple[str, str]],
    db_path: Path | None = None,
    force: bool = False,
) -> int:
    """Add channels to every FreeTube profile. Returns how many were added."""
    path = db_path or default_profiles_path()
    if (
        path.expanduser().resolve() == default_profiles_path().resolve()
        and is_running()
        and not force
    ):
        raise FreeTubeError(
            "FreeTube is running; close it first so the subscriptions are not "
            "overwritten. Use --force only if you accept that."
        )

    docs = read_docs(path)
    if not docs:
        raise FreeTubeError(f"no profiles found in {path}")

    added = 0
    for doc in docs:
        subs = doc.setdefault("subscriptions", [])
        have = {s.get("id") for s in subs if isinstance(s, dict)}
        for channel_id, name in channels:
            if channel_id in have:
                continue
            subs.append({"id": channel_id, "name": name, "thumbnail": ""})
            have.add(channel_id)
            added += 1

    _backup(path)
    write_docs(path, docs)

    check = read_docs(path)
    expected = {cid for cid, _ in channels}
    for doc in check:
        got = {s.get("id") for s in doc.get("subscriptions", []) if isinstance(s, dict)}
        if not expected.issubset(got):
            raise FreeTubeError(
                "wrote profiles.db but could not read the subscriptions back"
            )
    return added


def is_running() -> bool:
    """Look for FreeTube's main process without depending on pgrep.

    Matches on argv, not the joined command line: a shell running a command that
    merely mentions the app.asar path must not count as FreeTube.
    """
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        args = [a.decode("utf-8", "replace") for a in raw.split(b"\x00") if a]
        if not args:
            continue
        if args[0].endswith("/freetube"):
            return True
        for arg in args:
            low = arg.lower()
            if low.endswith("/freetube/app.asar") or "io.freetubeapp.freetube" in low:
                return True
    return False
    return False


def read_docs(path: Path) -> list[dict]:
    """Read NeDB lines, collapsing duplicate `_id`s (last one wins).

    NeDB appends updates, so a file can legitimately hold several lines for the
    same document; the app compacts on load. Writing them back verbatim would
    duplicate subscriptions, so we compact on read too.
    """
    if not path.exists():
        return []
    by_id: dict[str, dict] = {}
    order: list[str] = []
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                doc = json.loads(line)
            except json.JSONDecodeError as exc:
                raise FreeTubeError(
                    f"{path}:{lineno} is not valid JSON: {exc}"
                ) from exc
            key = str(doc.get("_id", f"__no_id_{lineno}"))
            if key not in by_id:
                order.append(key)
            by_id[key] = doc
    return [by_id[key] for key in order]


def write_docs(path: Path, docs: list[dict]) -> None:
    """Atomic replace: a half-written playlist file would break FreeTube."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = (path.stat().st_mode & 0o777) if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".playlists.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for doc in docs:
                fh.write(json.dumps(doc, ensure_ascii=False) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def build_playlist(items, day: str, name: str = "FreshFeed") -> dict:
    now_ms = int(time.time() * 1000)
    videos = []
    for pick in items:
        videos.append(
            {
                "videoId": pick.video_id,
                "title": pick.title,
                "author": pick.channel_name or pick.channel_id,
                "authorId": pick.channel_id,
                "lengthSeconds": 0,
                "playlistItemId": f"{day}-{pick.video_id}",
                "timeAdded": now_ms,
                "type": "video",
            }
        )
    return {
        "_id": f"{PLAYLIST_PREFIX}{day}",
        "playlistName": f"{name} {day}",
        "protected": False,
        "description": f"Unseen picks for {day}, generated locally.",
        "videos": videos,
        "createdAt": now_ms,
        "lastUpdatedAt": now_ms,
    }


def prune(docs: list[dict], today: date, keep_days: int = 7) -> list[dict]:
    cutoff = (today - timedelta(days=keep_days - 1)).isoformat()
    out = []
    for doc in docs:
        doc_id = str(doc.get("_id", ""))
        if doc_id.startswith(PLAYLIST_PREFIX):
            day = doc_id[len(PLAYLIST_PREFIX) :]
            if day < cutoff:
                continue
        out.append(doc)
    return out


@dataclass
class PushResult:
    path: Path
    written: int
    replaced: bool
    verified: bool


def verify_written(path: Path, playlist_id: str, expected: int) -> bool:
    """Read the file back: a silent vanish is the failure mode that matters."""
    docs = read_docs(path)
    for doc in docs:
        if doc.get("_id") == playlist_id:
            return len(doc.get("videos", [])) == expected
    return False


def push(
    items,
    day: str,
    db_path: Path | None = None,
    name: str = "FreshFeed",
    keep_days: int = 7,
    force: bool = False,
) -> PushResult:
    if not items:
        raise FreeTubeError("nothing was served today; run `freshfeed run` first")
    path = db_path or default_db_path()
    if (
        path.expanduser().resolve() == default_db_path().resolve()
        and is_running()
        and not force
    ):
        raise FreeTubeError(
            "FreeTube is running; close it first (its copy of playlists.db would "
            "overwrite the change). Use --force only if you accept that."
        )

    docs = read_docs(path)
    today = datetime.strptime(day, "%Y-%m-%d").date()
    existing = {str(d.get("_id", "")) for d in docs}
    playlist = build_playlist(items, day, name)
    docs = [d for d in docs if d.get("_id") != playlist["_id"]]
    docs.append(playlist)
    docs = prune(docs, today, keep_days)

    if path.exists():
        _backup(path)

    write_docs(path, docs)

    if not verify_written(path, playlist["_id"], len(playlist["videos"])):
        raise FreeTubeError(
            f"wrote {path} but could not read the playlist back; FreeTube may have "
            "replaced it. Close FreeTube and try again."
        )

    return PushResult(
        path=path,
        written=len(playlist["videos"]),
        replaced=playlist["_id"] in existing,
        verified=True,
    )
