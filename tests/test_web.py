"""The loopback server: token, thumbs, knobs, and the effect on selection."""

import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from freshfeed import bands, config, db, select, web

DAY = "2026-11-30"


class _Corpus:
    def affinity(self, title):
        return 0.0


def _setup() -> tuple[config.Config, Path]:
    root = Path(tempfile.mkdtemp())
    cfg_path = root / "config.toml"
    cfg_path.write_text(
        "[general]\ntarget_items = 2\n[output]\n"
        f'dir = "{root / "out"}"\ndb_path = "{root / "feed.db"}"\n',
        encoding="utf-8",
    )
    (root / "out").mkdir()
    (root / "out" / "today.html").write_text(
        '<!doctype html><html><body data-view="list">page</body></html>',
        encoding="utf-8",
    )
    cfg = config.load(str(cfg_path))
    conn = db.connect(cfg.path(cfg.db_path))
    db.init(conn)
    for i, (vid, cid) in enumerate((("v1", "UC1"), ("v2", "UC2"))):
        db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
        db.upsert_video(
            conn, vid, cid, f"Title {i}", "2026-11-30T10:00:00+00:00", 0, 100, "rss"
        )
    conn.commit()
    conn.close()
    return cfg, root


class Server(unittest.TestCase):
    def setUp(self):
        self.cfg, self.root = _setup()
        self.httpd, self.url = web.serve(self.cfg, port=0)
        self.token = web.load_token(self.cfg)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _post(self, path, payload, token=None):
        data = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-FreshFeed-Token"] = token
        req = urllib.request.Request(
            self.url.rstrip("/") + path, data=data, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_page_gets_the_token_injected(self):
        with urllib.request.urlopen(self.url, timeout=5) as resp:
            body = resp.read().decode()
        self.assertIn(f'data-feedback-token="{self.token}"', body)

    def test_feedback_needs_the_token(self):
        code, _ = self._post("/api/feedback", {"video_id": "v1", "verdict": "up"})
        self.assertEqual(code, 403)

    def test_feedback_is_recorded_against_the_channel(self):
        code, body = self._post(
            "/api/feedback", {"video_id": "v1", "verdict": "down"}, token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(body["downs"], 1)
        conn = db.connect(self.cfg.path(self.cfg.db_path))
        row = conn.execute("SELECT channel_id, verdict FROM feedback").fetchone()
        conn.close()
        self.assertEqual((row["channel_id"], row["verdict"]), ("UC1", "down"))

    def test_bad_payload_is_refused(self):
        code, _ = self._post("/api/feedback", {"video_id": "v1"}, token=self.token)
        self.assertEqual(code, 400)

    def test_knob_is_stored_as_an_override_and_audited(self):
        code, body = self._post(
            "/api/knob", {"name": "bands.discovery_floor", "value": 4}, token=self.token
        )
        self.assertEqual(code, 200)
        self.assertEqual(body["value"], 4)
        conn = db.connect(self.cfg.path(self.cfg.db_path))
        stored = db.get_rule(conn, config.override_key("bands.discovery_floor"))
        audited = conn.execute(
            "SELECT COUNT(*) FROM config_audit WHERE key = 'bands.discovery_floor'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(json.loads(stored), 4)
        self.assertEqual(audited, 1)
        # and a fresh load of the config picks it up without touching the TOML
        reloaded = config.load(self.cfg.config_path)
        self.assertEqual(reloaded.bands.discovery_floor, 4)
        self.assertNotIn("discovery_floor", self.cfg_path().read_text())

    def cfg_path(self) -> Path:
        return Path(self.cfg.config_path)

    def test_unknown_knob_is_refused(self):
        code, _ = self._post("/api/knob", {"name": "system.root"}, token=self.token)
        self.assertEqual(code, 400)


class FeedbackEffect(unittest.TestCase):
    def test_a_down_vote_removes_the_channel_from_candidates(self):
        cfg, _root = _setup()
        conn = db.connect(cfg.path(cfg.db_path))
        db.add_feedback(conn, "v1", "UC1", "down")
        conn.commit()
        rows = bands.candidates(
            conn,
            cfg,
            now=__import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ),
            day=DAY,
        )
        conn.close()
        self.assertEqual([r.video_id for r in rows], ["v2"])

    def test_an_up_vote_sorts_the_channel_first(self):
        cfg, _root = _setup()
        conn = db.connect(cfg.path(cfg.db_path))
        db.add_feedback(conn, "v1", "UC1", "up")
        conn.commit()
        sel = bands.select(conn, cfg, _Corpus(), day=DAY, target=1)
        conn.close()
        self.assertEqual(sel.items[0].video_id, "v1")


if __name__ == "__main__":
    unittest.main()
