"""A loopback server for the day's page: thumbs and tier-1 knobs.

Why a server at all: a static page cannot record a click. The project needs
feedback (the watch sidecar is gone) and safe knob changes, and both need a
writable surface. This is a stdlib ``http.server`` bound to 127.0.0.1 with a
token file, so there is no dependency and nothing to expose to the network.

Design rules:

- **Loopback only.** The socket binds ``127.0.0.1``; a Host header that is not a
  loopback name is refused, which blocks DNS-rebinding.
- **Token.** Writes need ``X-FreshFeed-Token``; the token lives in a 0600 file
  under the state directory and is injected into the page this server serves.
- **No secret in a URL.** The token never appears in a query string or a log.
- **Every write is audited.** Feedback is stored per video *and* per channel;
  knob changes are recorded in ``config_audit`` and stored as an override, never
  by rewriting the owner's TOML.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from pathlib import Path

from . import config, db

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def token_path(cfg: config.Config) -> Path:
    """Token file next to the database, so a QA copy has its own.

    Previously this was one global file, which meant the test suite created and
    read the owner's real token and two databases shared one credential.
    """
    return Path(cfg.path(cfg.db_path)).expanduser().parent / "web-token"


def load_token(cfg: config.Config) -> str:
    path = token_path(cfg)
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    return token


def _host_ok(host_header: str) -> bool:
    """True for a loopback Host, including the bracketed IPv6 form."""
    value = (host_header or "").strip().lower()
    if not value:
        return False
    if value.startswith("["):
        host = value[1 : value.find("]")] if "]" in value else ""
    else:
        host = value.split(":")[0]
    return host in LOOPBACK


class Handler(BaseHTTPRequestHandler):
    server_version = "FreshFeed/1"
    cfg: config.Config
    token: str

    # -- plumbing -------------------------------------------------------
    def log_message(self, fmt, *args):  # keep the terminal readable
        return

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict):
        self._send(code, json.dumps(payload).encode(), "application/json")

    def _authorised(self) -> bool:
        if not _host_ok(self.headers.get("Host", "")):
            self._json(403, {"error": "loopback only"})
            return False
        supplied = (self.headers.get("X-FreshFeed-Token") or "").encode("utf-8", "replace")
        if not secrets.compare_digest(supplied, self.token.encode()):
            self._json(403, {"error": "bad token"})
            return False
        origin = self.headers.get("Origin")
        if origin and not _host_ok(origin.split("//")[-1]):
            self._json(403, {"error": "cross-origin write refused"})
            return False
        return True

    def _conn(self) -> sqlite3.Connection:
        conn = db.connect(self.cfg.path(self.cfg.db_path))
        db.init(conn)
        return conn

    # -- routes ---------------------------------------------------------
    def do_GET(self):  # noqa: N802 - http.server API
        if not _host_ok(self.headers.get("Host", "")):
            self._json(403, {"error": "loopback only"})
            return
        path = urlsplit(self.path).path  # ignore a cache-busting query string
        if path in ("/", "/index.html"):
            page = self.cfg.path(self.cfg.output_dir) / "today.html"
            if not page.exists():
                self._json(404, {"error": "no page yet; run `freshfeed run`"})
                return
            html = page.read_text(encoding="utf-8")
            # Tell the page it can record votes, and how to authenticate. Render
            # always emits the empty attribute, so this does not depend on a
            # particular tag spelling.
            marker = 'data-feedback-token=""'
            if marker in html:
                html = html.replace(marker, f'data-feedback-token="{self.token}"', 1)
            elif "<body" in html:
                html = html.replace("<body", f'<body data-feedback-token="{self.token}"', 1)
            self._send(200, html.encode(), "text/html; charset=utf-8")
            return
        if path == "/api/feedback":
            if not secrets.compare_digest(
                (self.headers.get("X-FreshFeed-Token") or "").encode("utf-8", "replace"),
                self.token.encode(),
            ):
                self._json(403, {"error": "bad token"})
                return
            conn = self._conn()
            try:
                rows = conn.execute("SELECT video_id, verdict FROM feedback").fetchall()
            finally:
                conn.close()
            self._json(200, {"verdicts": {r["video_id"]: r["verdict"] for r in rows}})
            return
        if path == "/api/knobs":
            # Reload on read: `freshfeed knobs --reset` runs in another process,
            # and a long-running server must not keep serving stale values.
            try:
                self.__class__.cfg = config.load(self.cfg.config_path)
            except config.ConfigError:
                pass
            self._json(200, {"knobs": _current_knobs(self.cfg)})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._authorised():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._json(400, {"error": "bad Content-Length"})
            return
        if length < 0 or length > 4096:
            self._json(413, {"error": "body too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json(400, {"error": "bad json"})
            return

        if urlsplit(self.path).path == "/api/feedback":
            self._feedback(payload)
        elif urlsplit(self.path).path == "/api/knob":
            self._knob(payload)
        else:
            self._json(404, {"error": "not found"})

    def _feedback(self, payload: dict) -> None:
        video_id = str(payload.get("video_id") or "")
        verdict = str(payload.get("verdict") or "")
        if not video_id or verdict not in ("up", "down"):
            self._json(400, {"error": "video_id and verdict (up|down) required"})
            return
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT channel_id FROM videos WHERE video_id = ?", (video_id,)
            ).fetchone()
            if row is None:
                self._json(404, {"error": "unknown video"})
                return
            db.add_feedback(conn, video_id, row["channel_id"], verdict)
            ups, downs = db.channel_feedback(conn, row["channel_id"])
            conn.commit()
        finally:
            conn.close()
        self._json(200, {"ok": True, "ups": ups, "downs": downs})

    def _knob(self, payload: dict) -> None:
        name = str(payload.get("name") or "")
        try:
            value = config.validate_knob(name, payload.get("value"))
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        conn = self._conn()
        try:
            db.set_rule(
                conn,
                config.override_key(name),
                json.dumps(list(value) if isinstance(value, tuple) else value),
            )
            db.audit(conn, name, json.dumps(value))
            conn.commit()
        finally:
            conn.close()
        try:
            self.__class__.cfg = config.load(self.cfg.config_path)
        except config.ConfigError as exc:
            self._json(500, {"error": f"saved, but the config would not reload: {exc}"})
            return
        self._json(200, {"ok": True, "name": name, "value": value})


def _current_knobs(cfg: config.Config) -> dict:
    return {
        "general.target_items": cfg.target_items,
        "general.max_per_channel": cfg.max_per_channel,
        "bands.depth": cfg.bands.depth,
        "bands.adjacent": cfg.bands.adjacent,
        "bands.novel": cfg.bands.novel,
        "bands.discovery_floor": cfg.bands.discovery_floor,
        "bands.depth_clamp": list(cfg.bands.depth_clamp),
    }


def serve(cfg: config.Config, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """Start the server on a background thread. Returns (server, url)."""
    token = load_token(cfg)
    handler = type("FreshFeedHandler", (Handler,), {"cfg": cfg, "token": token})
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"
