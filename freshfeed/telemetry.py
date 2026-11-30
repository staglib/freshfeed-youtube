"""Watch telemetry sidecar: attach to FreeTube's CDP port and record sessions.

Reads Chromium's ``DevToolsActivePort`` file, attaches to the *player* target
(the page whose media element actually has a ``<video>``), samples the media
element once per second, and turns those samples into ``watch_sessions`` rows
via the pure :class:`SessionTracker` state machine (§5.5).  Everything is local:
the only writes are to the FreshFeed database.
"""

from __future__ import annotations

import logging
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import cdp, db

log = logging.getLogger("freshfeed.telemetry")

DEFAULT_USER_DATA_DIR = "~/.config/FreeTube"
HASH_RE = re.compile(r"/watch/([\w-]{11})")

# One Runtime.evaluate per sample.  Returns null when the page has no <video>.
# Element choice follows §5.5: prefer !paused && readyState > 0, else a
# blob:-backed element, else the largest duration.
STATE_JS = """
(() => {
  const vids = Array.from(document.querySelectorAll('video'));
  if (!vids.length) return null;
  const playing = vids.filter(v => !v.paused && v.readyState > 0);
  const blob = vids.filter(v => (v.currentSrc || '').indexOf('blob:') === 0);
  const byDur = vids.slice().sort((a, b) => (b.duration || 0) - (a.duration || 0));
  const pick = playing[0] || blob[0] || byDur[0];
  return {
    vcount: vids.length,
    t: pick.currentTime || 0,
    d: pick.duration || 0,
    p: !!pick.paused,
    e: !!pick.ended,
    r: pick.readyState || 0,
    src: pick.currentSrc || '',
    hash: location.hash || '',
    title: document.title || ''
  };
})()
"""


def find_port(
    *, port: int | None = None, user_data_dir: str | Path | None = None
) -> int | None:
    """The DevTools port, from an explicit override or the active-port file.

    Reads the first line of ``<user_data_dir>/DevToolsActivePort`` (default
    ``~/.config/FreeTube``).  Returns ``None`` when the file is absent or
    unreadable, so the caller can wait and retry quietly.  Both arguments are
    keyword-only so a configured ``port`` cannot be mistaken for a path.
    """
    if port:
        return port
    d = Path(user_data_dir or DEFAULT_USER_DATA_DIR).expanduser()
    try:
        text = (d / "DevToolsActivePort").read_text(encoding="utf-8")
    except OSError:
        return None
    first = text.splitlines()[0].strip() if text else ""
    try:
        return int(first)
    except ValueError:
        return None


def extract_video_id(hash_: str | None) -> str | None:
    """Parse a YouTube video id from ``location.hash``, or ``None``."""
    if not hash_:
        return None
    m = HASH_RE.search(hash_)
    return m.group(1) if m else None


def _to_sample(probe: dict) -> dict:
    """Normalise a CDP probe result into a tracker sample dict."""
    return {
        "t": float(probe.get("t") or 0.0),
        "d": float(probe.get("d") or 0.0),
        "p": bool(probe.get("p")),
        "e": bool(probe.get("e")),
        "r": int(probe.get("r") or 0),
        "id": extract_video_id(probe.get("hash")),
        "title": probe.get("title") or "",
    }


@dataclass
class Session:
    """One flushed watch session, ready to persist."""

    video_id: str | None
    started_at: float
    ended_at: float
    duration_s: float
    played_s: float
    coverage_s: float
    max_pos_s: float
    seeks: int
    pauses: int
    completed: int
    title: str | None = None

    @property
    def attention(self) -> float:
        if self.duration_s > 0:
            return min(1.0, self.coverage_s / self.duration_s)
        return 0.0


class SessionTracker:
    """Pure playback state machine (§5.5).  No socket, no database.

    Feed it ``(timestamp, state_dict)`` samples; it opens and closes sessions by
    video id and returns flushed :class:`Session` objects.  ``state_dict`` keys:
    ``t`` (position s), ``d`` (duration s), ``p`` (paused), ``e`` (ended),
    ``r`` (readyState), ``id`` (video id or ``None``), optional ``title``.
    """

    def __init__(
        self,
        min_session_s: float = 5.0,
        stall_s: float = 30.0,
        seek_s: float = 3.0,
    ):
        self._min_session_s = min_session_s
        self._stall_s = stall_s
        self._seek_s = seek_s
        self._active = False

    @property
    def current_id(self) -> str | None:
        return self._id if self._active else None

    def feed(self, timestamp: float, state: dict) -> list[Session]:
        """Apply one sample.  Returns any sessions flushed by this sample."""
        flushed: list[Session] = []
        if self._active and state["id"] != self._id:
            rec = self._flush(timestamp)
            if rec is not None:
                flushed.append(rec)
        if not self._active:
            self._start(state, timestamp)
        else:
            self._apply(timestamp, state, flushed)
        return flushed

    def flush(self, ended_at: float | None = None) -> Session | None:
        """Close the open session (disconnect).  Returns it, or ``None``."""
        if not self._active:
            return None
        return self._flush(self._last_ts if ended_at is None else ended_at)

    # -- internals ------------------------------------------------------

    def _start(self, state: dict, timestamp: float) -> None:
        self._id = state["id"]
        self._title = state.get("title")
        self._started_ts = timestamp
        self._last_ts = timestamp
        self._last_t = state["t"]
        self._last_paused = state["p"]
        self._last_advance_ts = timestamp
        self._played = 0.0
        self._intervals: list[tuple[float, float]] = []
        self._seeks = 0
        self._pauses = 0
        self._max_pos = state["t"]
        self._duration = state["d"]
        self._completed = False
        self._active = True
        self._mark_complete(state)

    def _apply(self, timestamp: float, state: dict, flushed: list[Session]) -> None:
        if state["t"] > self._max_pos:
            self._max_pos = state["t"]
        if state["d"] > self._duration:
            self._duration = state["d"]
        self._mark_complete(state)

        if state["p"] and not self._last_paused:
            self._pauses += 1

        dt = state["t"] - self._last_t

        if state["r"] < 3:
            # buffering: a stall is not an exit, and it resets the idle clock
            self._last_advance_ts = timestamp
        elif state["p"]:
            # paused: never flushes, and the pause resets the idle clock
            self._last_advance_ts = timestamp
        elif 0.0 < dt < self._seek_s:
            # accumulate
            self._played += dt
            self._intervals.append((self._last_t, state["t"]))
            self._last_advance_ts = timestamp
        elif abs(dt) >= self._seek_s:
            # seek: count it, add nothing to coverage
            self._seeks += 1
            self._last_advance_ts = timestamp
        elif timestamp - self._last_advance_ts >= self._stall_s:
            # idle while playing for long enough -> flush (abandon)
            rec = self._flush(timestamp)
            if rec is not None:
                flushed.append(rec)

        self._last_ts = timestamp
        self._last_t = state["t"]
        self._last_paused = state["p"]

    def _mark_complete(self, state: dict) -> None:
        if state["e"]:
            self._completed = True
        elif self._duration > 0 and self._max_pos >= 0.95 * self._duration:
            self._completed = True

    def _flush(self, ended_at: float) -> Session | None:
        self._active = False
        rec = Session(
            video_id=self._id,
            started_at=self._started_ts,
            ended_at=ended_at,
            duration_s=round(self._duration, 3),
            played_s=round(self._played, 3),
            coverage_s=round(_union_length(self._intervals), 3),
            max_pos_s=round(self._max_pos, 3),
            seeks=self._seeks,
            pauses=self._pauses,
            completed=1 if self._completed else 0,
            title=self._title,
        )
        if self._played < self._min_session_s:
            return None
        return rec


def _union_length(intervals: list[tuple[float, float]]) -> float:
    """Length of the union of playback intervals (not their sum)."""
    if not intervals:
        return 0.0
    intervals = sorted(intervals)
    total = 0.0
    lo, hi = intervals[0]
    for a, b in intervals[1:]:
        if a <= hi:
            hi = max(hi, b)
        else:
            total += hi - lo
            lo, hi = a, b
    return total + (hi - lo)


# -- CDP attachment ----------------------------------------------------


def _eval_state(client: cdp.CDP, timeout: float = 5.0) -> dict | None:
    result = client.call(
        "Runtime.evaluate",
        {"expression": STATE_JS, "returnByValue": True},
        timeout,
    )
    value = result.get("result", {}).get("value")
    return value or None


def _target_key(probe: dict) -> tuple[int, int, float]:
    """Prefer a playing element, then blob-backed, then largest duration."""
    playing = (not probe.get("p")) and probe.get("r", 0) > 0
    blob = str(probe.get("src") or "").startswith("blob:")
    return (1 if playing else 0, 1 if blob else 0, float(probe.get("d") or 0.0))


def _pick_target(port: int, timeout: float = 5.0) -> tuple[cdp.CDP, dict]:
    """Connect to the player target — the page whose state has a ``<video>``."""
    pages = [t for t in cdp.targets(port, timeout) if t.get("type") == "page"]
    if not pages:
        raise cdp.CDPError("no page targets on the DevTools port")
    best_url: str | None = None
    best_info: dict | None = None
    best_key: tuple[int, int, float] | None = None
    for page in pages:
        ws = page.get("webSocketDebuggerUrl")
        if not ws:
            continue
        try:
            client = cdp.CDP.open(ws, timeout)
        except cdp.CDPError:
            continue
        try:
            info = _eval_state(client, timeout)
        except cdp.CDPError:
            info = None
        finally:
            client.close()
        if not info:
            continue
        key = _target_key(info)
        if best_key is None or key > best_key:
            best_key, best_url, best_info = key, ws, info
    if best_url is None:
        raise cdp.CDPError("no player target with a <video> element found")
    return cdp.CDP.open(best_url, timeout), best_info


# -- persistence -------------------------------------------------------


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _record_id_miss(conn) -> int:
    n = int(db.get_rule(conn, "telemetry_id_miss", "0") or "0") + 1
    db.set_rule(conn, "telemetry_id_miss", str(n))
    return n


def persist_session(conn, session: Session | None, cfg) -> int | None:
    """Write a flushed session (plus the watched and id-miss bookkeeping).

    Returns the ``watch_sessions`` row id, or ``None`` if there was nothing to
    write.
    """
    if session is None:
        return None
    if session.video_id is None:
        _record_id_miss(conn)
        log.info("session has no video id (title=%r)", session.title)
    row_id = db.add_session(
        conn,
        session.video_id,
        _iso(session.started_at),
        _iso(session.ended_at),
        session.duration_s,
        session.played_s,
        session.coverage_s,
        session.max_pos_s,
        session.seeks,
        session.pauses,
        session.completed,
    )
    tel = cfg.telemetry
    if session.video_id and (
        session.coverage_s >= tel.count_as_watched_s
        or (
            session.duration_s > 0
            and session.coverage_s >= tel.count_as_watched_frac * session.duration_s
        )
    ):
        db.add_watched(conn, session.video_id, _iso(session.ended_at), "telemetry")
    conn.commit()
    log.info(
        "session recorded: id=%s played=%.1fs coverage=%.1fs",
        session.video_id,
        session.played_s,
        session.coverage_s,
    )
    return row_id


# -- entry points ------------------------------------------------------


def run(cfg, once: bool = False) -> int:
    """Run the sidecar.  ``--once`` never touches the database."""
    logging.basicConfig(level=logging.INFO, format="freshfeed-telemetry: %(message)s")
    if once:
        return _run_once(cfg)
    if not cfg.telemetry.enabled:
        print("telemetry disabled ([telemetry] enabled = false)", file=sys.stderr)
        return 0
    conn = db.connect(cfg.path(cfg.db_path))
    db.init(conn)
    try:
        return _run_daemon(cfg, conn)
    finally:
        conn.close()


def _run_once(cfg) -> int:
    """Attach, take a short sample pass, print a one-line summary, exit."""
    port = find_port(port=cfg.telemetry.port or None)
    if port is None:
        print("FreeTube is not running (no DevToolsActivePort)", file=sys.stderr)
        return 3
    try:
        client, info = _pick_target(port)
    except cdp.CDPError as exc:
        print(f"cannot attach: {exc}", file=sys.stderr)
        return 1
    try:
        log.info(
            "attached: %d <video> element(s), src=%s",
            info.get("vcount"),
            info.get("src"),
        )
        tracker = SessionTracker(min_session_s=cfg.telemetry.min_session_s)
        last = None
        t0 = time.time()
        for i in range(3):
            st = _eval_state(client)
            if st is None:
                time.sleep(1.0)
                continue
            sample = _to_sample(st)
            tracker.feed(t0 + i, sample)
            last = sample
            time.sleep(1.0)
        if last is None:
            print("attached but no <video> element found", file=sys.stderr)
            return 1
        vid = last["id"] or "(unknown)"
        print(
            f"telemetry ok: video={vid} pos={last['t']:.1f}s/{last['d']:.1f}s "
            f"paused={last['p']} readyState={last['r']}"
        )
        return 0
    finally:
        client.close()


def _run_daemon(cfg, conn) -> int:
    """Wait for the port, attach, sample, and return to waiting on disconnect."""
    wait = max(1.0, cfg.telemetry.sample_ms / 1000.0)
    while True:
        port = find_port(port=cfg.telemetry.port or None)
        if port is None:
            time.sleep(wait)
            continue
        try:
            _attach_loop(cfg, conn, port)
        except (cdp.CDPError, OSError) as exc:
            log.info("disconnected: %s", exc)
            # Back off before retrying.  Without this the daemon spins: a live
            # FreeTube with no playing <video> makes every attach raise, which
            # burned ~23% of a core for as long as the app was open.
            time.sleep(wait)


def _attach_loop(cfg, conn, port: int) -> None:
    client, info = _pick_target(port)
    log.info(
        "attached: %d <video> element(s), src=%s", info.get("vcount"), info.get("src")
    )
    tracker = SessionTracker(min_session_s=cfg.telemetry.min_session_s)
    sample_s = cfg.telemetry.sample_ms / 1000.0
    try:
        while True:
            st = _eval_state(client)
            now = time.time()
            if st is None:
                time.sleep(sample_s)
                continue
            sample = _to_sample(st)
            if sample["id"] != tracker.current_id:
                log.info(
                    "session start: id=%s hash=%r title=%r",
                    sample["id"],
                    st.get("hash"),
                    st.get("title"),
                )
            for session in tracker.feed(now, sample):
                persist_session(conn, session, cfg)
            time.sleep(sample_s)
    finally:
        client.close()
        session = tracker.flush(time.time())
        if session is not None:
            persist_session(conn, session, cfg)
