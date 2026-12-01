"""SQLite store: schema, connections, and small write helpers."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
  channel_id      TEXT PRIMARY KEY,
  name            TEXT,
  origin          TEXT,
  watch_count     INTEGER DEFAULT 0,
  last_watched_at TEXT,
  bucket          TEXT,
  subscribed      INTEGER DEFAULT 0,
  last_polled     TEXT,
  active          INTEGER DEFAULT 1,
  added_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aliases (
  alias       TEXT PRIMARY KEY,
  channel_id  TEXT NOT NULL,
  resolved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
  video_id     TEXT PRIMARY KEY,
  channel_id   TEXT NOT NULL,
  title        TEXT NOT NULL,
  published_at TEXT,
  is_short     INTEGER DEFAULT 0,
  views        INTEGER,
  source       TEXT,
  bucket       TEXT,
  content_fp   TEXT,
  first_seen   TEXT NOT NULL,
  served_on    TEXT,
  served_pool  TEXT,
  dismissed    INTEGER DEFAULT 0,
  affinity     REAL,
  band         TEXT,
  bucket_kind  TEXT,
  date_source  TEXT
);

CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id);
CREATE INDEX IF NOT EXISTS idx_videos_served  ON videos(served_on);

CREATE TABLE IF NOT EXISTS searches (
  query  TEXT NOT NULL,
  ts     TEXT,
  source TEXT
);

CREATE TABLE IF NOT EXISTS watched (
  video_id   TEXT PRIMARY KEY,
  watched_at TEXT,
  origin     TEXT,
  title      TEXT
);

CREATE TABLE IF NOT EXISTS rules (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS feedback (
  video_id   TEXT PRIMARY KEY,       -- one current verdict per video
  channel_id TEXT,
  verdict    TEXT NOT NULL,          -- 'up' | 'down'
  ts         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_audit (
  ts    TEXT NOT NULL,
  key   TEXT NOT NULL,
  value TEXT
);

CREATE TABLE IF NOT EXISTS dismissed (
  video_id TEXT PRIMARY KEY,
  reason   TEXT,
  ts       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  ts      TEXT NOT NULL,
  source  TEXT NOT NULL,
  fetched INTEGER,
  kept    INTEGER,
  error   TEXT,
  error_kind TEXT
);

CREATE TABLE IF NOT EXISTS watch_sessions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id   TEXT,
  started_at TEXT NOT NULL,
  ended_at   TEXT,
  duration_s REAL,
  played_s   REAL NOT NULL DEFAULT 0,
  coverage_s REAL NOT NULL DEFAULT 0,
  max_pos_s  REAL NOT NULL DEFAULT 0,
  seeks      INTEGER NOT NULL DEFAULT 0,
  pauses     INTEGER NOT NULL DEFAULT 0,
  completed  INTEGER NOT NULL DEFAULT 0,
  served_on  TEXT,
  band       TEXT
);

CREATE INDEX IF NOT EXISTS idx_sessions_video ON watch_sessions(video_id);
CREATE INDEX IF NOT EXISTS idx_sessions_start ON watch_sessions(started_at);

-- Real audio language, resolved by yt-dlp (titles are not reliable: Hindi and
-- Polish channels often post English titles). code '' means "checked, unknown".
CREATE TABLE IF NOT EXISTS video_lang (
  video_id   TEXT PRIMARY KEY,
  code       TEXT,
  checked_at TEXT NOT NULL
);
"""


def utcnow() -> str:
    """UTC timestamp with microseconds.

    Second precision made a down/up pair within the same second a tie, and the
    "latest verdict wins" query then had no tiebreak — a channel could stay
    muted after an up-vote.
    """
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def local_day() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def connect(path: str | Path) -> sqlite3.Connection:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that CREATE TABLE IF NOT EXISTS cannot add to an old DB."""
    vcols = {row["name"] for row in conn.execute("PRAGMA table_info(videos)")}
    if "served_pool" not in vcols:
        conn.execute("ALTER TABLE videos ADD COLUMN served_pool TEXT")
    for name, decl in (
        ("affinity", "REAL"),
        ("band", "TEXT"),
        ("bucket_kind", "TEXT"),
        ("date_source", "TEXT"),
        ("duration_s", "INTEGER"),
    ):
        if name not in vcols:
            conn.execute(f"ALTER TABLE videos ADD COLUMN {name} {decl}")
    ccols = {row["name"] for row in conn.execute("PRAGMA table_info(channels)")}
    for name, decl in (
        ("subscribed", "INTEGER DEFAULT 0"),
        ("subscribers", "INTEGER"),
        ("quality", "REAL"),
        ("coverage", "REAL"),
        ("cross_links", "INTEGER"),
        ("age_days", "INTEGER"),
        ("age_source", "TEXT"),
        ("quality_at", "TEXT"),
        ("audio_lang", "TEXT"),
        ("lang_mixed", "INTEGER DEFAULT 0"),
    ):
        if name not in ccols:
            conn.execute(f"ALTER TABLE channels ADD COLUMN {name} {decl}")
    rcols = {row["name"] for row in conn.execute("PRAGMA table_info(runs)")}
    if "error_kind" not in rcols:
        conn.execute("ALTER TABLE runs ADD COLUMN error_kind TEXT")
        # Freeze the old string heuristic once: historical rows keep the
        # treatment they were reported under, and nothing after this migration
        # relies on the text of an error message.
        conn.execute(
            "UPDATE runs SET error_kind = 'budget' "
            "WHERE error IS NOT NULL AND lower(error) LIKE '%budget%'"
        )
    _rebuild_feedback(conn)
    wcols = {row["name"] for row in conn.execute("PRAGMA table_info(watched)")}
    if "title" not in wcols:
        conn.execute("ALTER TABLE watched ADD COLUMN title TEXT")


def upsert_channel(
    conn: sqlite3.Connection,
    channel_id: str,
    name: str | None = None,
    origin: str | None = None,
    watch_count: int | None = None,
    last_watched_at: str | None = None,
    active: int | None = None,
    subscribed: int | None = None,
) -> None:
    now = utcnow()
    row = conn.execute(
        "SELECT channel_id FROM channels WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    if row is None:
        conn.execute(
            """INSERT INTO channels
               (channel_id, name, origin, watch_count, last_watched_at, subscribed,
                active, added_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                channel_id,
                name,
                origin,
                watch_count or 0,
                last_watched_at,
                subscribed or 0,
                1 if active is None else active,
                now,
            ),
        )
    else:
        sets, vals = [], []
        if name:
            sets.append("name = ?")
            vals.append(name)
        # `origin` records where the channel came from and is set once, on insert.
        # Updating it here would relabel watched channels as subscriptions.
        if watch_count is not None:
            sets.append("watch_count = ?")
            vals.append(watch_count)
        if last_watched_at:
            sets.append("last_watched_at = ?")
            vals.append(last_watched_at)
        if active is not None:
            sets.append("active = ?")
            vals.append(active)
        if subscribed is not None:
            sets.append("subscribed = ?")
            vals.append(subscribed)
        if sets:
            vals.append(channel_id)
            conn.execute(
                f"UPDATE channels SET {', '.join(sets)} WHERE channel_id = ?", vals
            )


def upsert_video(
    conn: sqlite3.Connection,
    video_id: str,
    channel_id: str,
    title: str,
    published_at: str | None,
    is_short: int,
    views: int | None,
    source: str,
    bucket: str | None = None,
    bucket_kind: str | None = None,
    date_source: str | None = None,
) -> bool:
    """Insert a video if new. Returns True when a row was added.

    `date_source` records which timestamp ranked the row (`published` or
    `first_seen`); it defaults from whether `published_at` is present so
    discovery rows with no parseable age are admitted via `first_seen` instead of
    being dropped.
    """
    if date_source is None:
        date_source = "published" if published_at else "first_seen"
    fp = f"{channel_id}|{title.strip().lower()}"
    cur = conn.execute(
        """INSERT OR IGNORE INTO videos
           (video_id, channel_id, title, published_at, is_short, views, source,
            bucket, bucket_kind, date_source, content_fp, first_seen)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            video_id,
            channel_id,
            title,
            published_at,
            is_short,
            views,
            source,
            bucket,
            bucket_kind,
            date_source,
            fp,
            utcnow(),
        ),
    )
    return cur.rowcount > 0


def add_search(
    conn: sqlite3.Connection, query: str, ts: str | None, source: str
) -> None:
    """Record a Takeout search-history entry, deduplicated on (query, ts)."""
    if not query or not query.strip():
        return
    query = query.strip()
    row = conn.execute(
        "SELECT 1 FROM searches WHERE query = ? AND ts IS ?", (query, ts)
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO searches (query, ts, source) VALUES (?, ?, ?)",
            (query, ts, source),
        )


def add_watched(
    conn: sqlite3.Connection,
    video_id: str,
    when: str | None,
    origin: str,
    title: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO watched (video_id, watched_at, origin, title) VALUES (?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
          origin = CASE WHEN watched.origin = 'served' THEN excluded.origin
                        ELSE watched.origin END,
          watched_at = CASE WHEN watched.origin = 'served' THEN excluded.watched_at
                            ELSE watched.watched_at END,
          title = COALESCE(excluded.title, watched.title)
        """,
        (video_id, when, origin, title),
    )


def ensure_inactive_channel(
    conn: sqlite3.Connection,
    channel_id: str,
    name: str | None = None,
    origin: str | None = None,
) -> None:
    """Insert a channel as ``active=0`` if absent; never deactivate an existing one.

    Passive ingestion (FreeTube's subscription cache) must not rewrite a channel
    the user already polls to inactive — that would silently drop it from the
    next run's RSS set.
    """
    row = conn.execute(
        "SELECT 1 FROM channels WHERE channel_id = ?", (channel_id,)
    ).fetchone()
    if row is None:
        upsert_channel(conn, channel_id, name=name, origin=origin, active=0)
    elif name:
        conn.execute(
            "UPDATE channels SET name = ? WHERE channel_id = ?", (name, channel_id)
        )


def set_rule(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO rules (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_rule(
    conn: sqlite3.Connection, key: str, default: str | None = None
) -> str | None:
    row = conn.execute("SELECT value FROM rules WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def requests_today(conn: sqlite3.Connection, day: str) -> int:
    """YouTube requests already made on this local day (anti-throttling ledger)."""
    row = conn.execute(
        "SELECT value FROM rules WHERE key = ?", (f"yt_requests:{day}",)
    ).fetchone()
    try:
        return int(row["value"]) if row else 0
    except (TypeError, ValueError):
        return 0


def bump_request(conn: sqlite3.Connection, day: str) -> int:
    """Record one request and return the new day total."""
    key = f"yt_requests:{day}"
    conn.execute(
        "INSERT INTO rules (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET "
        "value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)",
        (key,),
    )
    row = conn.execute("SELECT value FROM rules WHERE key = ?", (key,)).fetchone()
    return int(row["value"]) if row else 1


def log_run(
    conn: sqlite3.Connection,
    source: str,
    fetched: int = 0,
    kept: int = 0,
    error: str | None = None,
    error_kind: str | None = None,
) -> None:
    """Record one source run.

    ``error_kind`` names a stop that is not a failure ("budget"). Readers must
    switch on it rather than on the text of ``error``: one report used to be
    built by joining several causes into a single string, so a substring match
    could hide a real failure logged beside a deliberate stop.
    """
    conn.execute(
        "INSERT INTO runs (ts, source, fetched, kept, error, error_kind) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (utcnow(), source, fetched, kept, error, error_kind),
    )


def add_session(
    conn: sqlite3.Connection,
    video_id: str | None,
    started_at: str,
    ended_at: str | None,
    duration_s: float | None,
    played_s: float,
    coverage_s: float,
    max_pos_s: float,
    seeks: int,
    pauses: int,
    completed: int,
) -> int:
    """Insert one watch session, linking ``served_on``/``band`` when known.

    ``video_id`` may be ``None`` (the route could not be parsed).  Returns the
    new row's id.
    """
    row = None
    if video_id is not None:
        row = conn.execute(
            "SELECT served_on, band FROM videos WHERE video_id = ?", (video_id,)
        ).fetchone()
    served_on = row["served_on"] if row else None
    band = row["band"] if row else None
    cur = conn.execute(
        """INSERT INTO watch_sessions
           (video_id, started_at, ended_at, duration_s, played_s, coverage_s,
            max_pos_s, seeks, pauses, completed, served_on, band)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            video_id,
            started_at,
            ended_at,
            duration_s,
            played_s,
            coverage_s,
            max_pos_s,
            seeks,
            pauses,
            completed,
            served_on,
            band,
        ),
    )
    return cur.lastrowid


def sessions_since(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    """Watch sessions that started at or after ``since`` (ISO timestamp)."""
    return conn.execute(
        "SELECT * FROM watch_sessions WHERE started_at >= ? ORDER BY started_at",
        (since,),
    ).fetchall()


def video_lang(conn: sqlite3.Connection, video_id: str) -> tuple[bool, str]:
    """Return ``(checked, code)`` for a video's audio language.

    ``code`` is a normalized ISO 639-1 code (``'en'``, ``'hi'``, ...) or an empty
    string when yt-dlp answered but the language is unknown (``NA``). ``checked``
    is False when the video has never been resolved, so a transient failure is
    retried instead of being cached as unknown.
    """
    row = conn.execute(
        "SELECT code FROM video_lang WHERE video_id = ?", (video_id,)
    ).fetchone()
    if row is None:
        return False, ""
    return True, (row["code"] or "")


def set_video_lang(conn: sqlite3.Connection, video_id: str, code: str) -> None:
    conn.execute(
        """INSERT INTO video_lang (video_id, code, checked_at) VALUES (?, ?, ?)
           ON CONFLICT(video_id) DO UPDATE SET
             code = excluded.code, checked_at = excluded.checked_at""",
        (video_id, code or "", utcnow()),
    )


def set_video_duration(
    conn: sqlite3.Connection, video_id: str, seconds: int | None
) -> None:
    """Store a video's length, when yt-dlp reported one.

    Only called with a known value; never invents a duration for rows YouTube
    answers ``NA`` for.
    """
    if seconds is None:
        return
    conn.execute(
        "UPDATE videos SET duration_s = ? WHERE video_id = ?", (int(seconds), video_id)
    )


def set_channel_quality(
    conn: sqlite3.Connection,
    channel_id: str,
    *,
    subscribers: int | None,
    quality: float | None,
    coverage: float,
    cross_links: int | None,
    age_days: int | None,
    age_source: str,
    at: str,
) -> None:
    """Store a channel's quality inputs and the score derived from them.

    The inputs are kept, not just the score, so the number can be explained
    later. A NULL ``quality`` means "not measured", which is deliberately
    different from a measured zero.
    """
    conn.execute(
        """UPDATE channels
              SET subscribers = ?, quality = ?, coverage = ?, cross_links = ?,
                  age_days = ?, age_source = ?, quality_at = ?
            WHERE channel_id = ?""",
        (
            subscribers,
            quality,
            coverage,
            cross_links,
            age_days,
            age_source,
            at,
            channel_id,
        ),
    )


def channel_lang(conn: sqlite3.Connection, channel_id: str) -> tuple[str, bool]:
    """(audio language seen for this channel, whether it is mixed).

    A channel prior is only a shortcut: it fills in when a video has no answer of
    its own, and a contradicting video marks the channel mixed so the prior stops
    being used. It never overrides a per-video answer.
    """
    row = conn.execute(
        "SELECT audio_lang, lang_mixed FROM channels WHERE channel_id = ?",
        (channel_id,),
    ).fetchone()
    if row is None:
        return "", False
    return (row["audio_lang"] or ""), bool(row["lang_mixed"])


def set_channel_lang(conn: sqlite3.Connection, channel_id: str, code: str) -> None:
    """Record a verified language as the channel prior, or mark it mixed."""
    prior, _mixed = channel_lang(conn, channel_id)
    if not prior:
        conn.execute(
            "UPDATE channels SET audio_lang = ?, lang_mixed = 0 WHERE channel_id = ?",
            (code, channel_id),
        )
    elif code and code != prior:
        conn.execute(
            "UPDATE channels SET lang_mixed = 1 WHERE channel_id = ?", (channel_id,)
        )


def add_feedback(
    conn: sqlite3.Connection, video_id: str, channel_id: str | None, verdict: str
) -> None:
    """Record the current verdict for a video.

    The primary key is the *video*, not (video, timestamp): a second click has to
    replace the first, otherwise "down" is a one-way door and a mis-click mutes a
    channel forever. An up-vote also clears any mute on that channel, so the
    signal is always reversible from the page.
    """
    if verdict == "up" and channel_id:
        conn.execute(
            "DELETE FROM feedback WHERE channel_id = ? AND verdict = 'down'",
            (channel_id,),
        )
    conn.execute(
        "INSERT OR REPLACE INTO feedback (video_id, channel_id, verdict, ts) "
        "VALUES (?, ?, ?, ?)",
        (video_id, channel_id, verdict, utcnow()),
    )


def clear_feedback(conn: sqlite3.Connection, channel_id: str | None = None) -> int:
    if channel_id:
        cur = conn.execute("DELETE FROM feedback WHERE channel_id = ?", (channel_id,))
    else:
        cur = conn.execute("DELETE FROM feedback")
    return cur.rowcount or 0


def cleared_feedback(conn: sqlite3.Connection, channel_id: str | None = None) -> int:
    return clear_feedback(conn, channel_id)


def channel_feedback(conn: sqlite3.Connection, channel_id: str) -> tuple[int, int]:
    """(ups, downs) recorded for a channel."""
    row = conn.execute(
        "SELECT SUM(verdict = 'up') AS ups, SUM(verdict = 'down') AS downs "
        "FROM feedback WHERE channel_id = ?",
        (channel_id,),
    ).fetchone()
    return int(row["ups"] or 0), int(row["downs"] or 0)


def audit(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO config_audit (ts, key, value) VALUES (?, ?, ?)",
        (utcnow(), key, value),
    )


def _rebuild_feedback(conn: sqlite3.Connection) -> None:
    """Move the first-version feedback table to one row per video, atomically.

    The old table was keyed ``(video_id, ts)``, so a verdict could not be
    changed. The rebuild is a single transaction: a crash mid-way must not leave
    a committed, empty table that the next run would accept as already migrated.
    The old column set is checked rather than assumed — the earliest table may
    predate ``channel_id``.
    """
    cols = [c["name"] for c in conn.execute("PRAGMA table_info(feedback)")]
    if not cols:
        return
    pk = [c["name"] for c in conn.execute("PRAGMA table_info(feedback)") if c["pk"]]
    if pk == ["video_id"]:
        return

    channel_expr = "channel_id" if "channel_id" in cols else "NULL"
    order = "ts" if "ts" in cols else "rowid"
    ts_expr = "ts" if "ts" in cols else "''"
    # Read INSIDE the write lock. Reading first leaves a window where the server
    # (running against the same file) can insert a vote between the read and the
    # rename, and the rename/drop then silently discards it.
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            f"SELECT video_id, {channel_expr}, verdict, {ts_expr} FROM feedback "
            f"ORDER BY {order}, rowid"
        ).fetchall()
        conn.execute("ALTER TABLE feedback RENAME TO feedback_old")
        conn.execute(
            """CREATE TABLE feedback (
                 video_id   TEXT PRIMARY KEY,
                 channel_id TEXT,
                 verdict    TEXT NOT NULL,
                 ts         TEXT NOT NULL
               )"""
        )
        conn.executemany(
            "INSERT OR REPLACE INTO feedback (video_id, channel_id, verdict, ts) "
            "VALUES (?, ?, ?, ?)",
            [(r[0], r[1], r[2], r[3]) for r in rows],
        )
        conn.execute("DROP TABLE feedback_old")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def muted_channels(conn: sqlite3.Connection, mute_after: int = 3) -> set[str]:
    """Channels the owner has muted by down-voting several of their videos.

    A single 👎 is a vote, not a ban: the channel is muted only once it has
    ``mute_after`` more downs than ups. Up-voting anything from the channel
    clears the deficit because `add_feedback` removes its down rows.
    """
    rows = conn.execute(
        "SELECT channel_id, "
        "       SUM(verdict = 'down') AS downs, "
        "       SUM(verdict = 'up') AS ups "
        "  FROM feedback WHERE channel_id IS NOT NULL GROUP BY channel_id"
    ).fetchall()
    return {
        r["channel_id"]
        for r in rows
        if (r["downs"] or 0) >= mute_after and (r["downs"] or 0) > (r["ups"] or 0)
    }
