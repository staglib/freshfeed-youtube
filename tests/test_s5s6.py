"""S5/S6 tests: related expansion, V5-V9 verification, and the report.

No network (the ``next_*`` fixtures replace it), no writes outside in-memory
databases and ``tmp``.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from freshfeed import cli, config, db, expand, report

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")


def new_conn():
    conn = db.connect(":memory:")
    db.init(conn)
    return conn


def _cid(i: int) -> str:
    return f"UC{i:022d}"


def _vid(i: int) -> str:
    return f"v{i:010d}"


def _rvid(i: int) -> str:
    return f"r{i:010d}"


def make_cfg(floor=2):
    b = config.BandsConfig(discovery_floor=floor)
    return config.Config(bands=b)


def add_served(
    conn, vid, cid, source="rss", band=None, bucket=None, pool="A", day=TODAY
):
    db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
    db.upsert_video(conn, vid, cid, "t", None, 0, 100, source, bucket)
    conn.execute(
        "UPDATE videos SET served_on=?, served_pool=?, band=? WHERE video_id=?",
        (day, pool, band, vid),
    )


def add_adjacent_served(conn, vid, cid, day="2026-11-28"):
    add_served(conn, vid, cid, source="rss", band="adjacent", pool="A", day=day)


def add_session(
    conn, vid, coverage=60.0, duration=100.0, band="adjacent", started=None
):
    db.add_session(
        conn,
        vid,
        started or "2026-11-28T00:00:00+00:00",
        "2026-11-28T00:01:00+00:00",
        duration,
        coverage,
        coverage,
        coverage,
        0,
        0,
        0,
    )


def _lockup_payload(items):
    """A minimal lockupViewModel payload (unknown channels, no publish)."""
    locks = []
    for vid, title, cid, cname in items:
        lock = {
            "contentId": vid,
            "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
            "metadata": {
                "lockupMetadataViewModel": {
                    "title": {"content": title},
                    "metadata": {
                        "contentMetadataViewModel": {
                            "metadataRows": [
                                {"metadataParts": [{"text": {"content": cname}}]},
                            ]
                        }
                    },
                }
            },
        }
        if cid:
            lock["browseId"] = cid
        locks.append({"lockupViewModel": lock})
    return {"lockups": locks}


class TestExpandParsing(unittest.TestCase):
    def test_parse_lockups_fixture(self):
        payload = json.loads((FIXTURES / "next_lockup.json").read_text())
        found = expand.parse_lockups(payload, "related:seed", NOW)
        self.assertEqual(len(found), 3)
        self.assertEqual(found[0].video_id, "djV11Xbc914")
        self.assertIn("Take On Me", found[0].title)
        self.assertTrue(found[0].channel_id.startswith("UC"))
        self.assertTrue(found[0].channel_name)
        self.assertEqual(found[0].bucket, "related:seed")
        self.assertEqual(found[0].bucket_kind, "related")
        for f in found:
            self.assertEqual(len(f.video_id), 11)

    def test_parse_compact_fixture(self):
        payload = json.loads((FIXTURES / "next_compact.json").read_text())
        found = expand.parse_compact(payload, "related:seed", NOW)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].video_id, "E8gmARGvPlI")
        self.assertIn("Last Christmas", found[0].title)
        self.assertTrue(found[0].channel_id.startswith("UC"))
        self.assertEqual(found[0].bucket_kind, "related")


class TestSeedSelection(unittest.TestCase):
    def test_prefers_engaged_adjacent(self):
        conn = new_conn()
        try:
            for i in range(3):
                add_adjacent_served(conn, _vid(i), _cid(i), day=f"2026-11-{26 + i}")
            # B (v1, 11-27) and C (v2, 11-28) are engaged; A (v0) is not.
            add_session(conn, _vid(1), band="adjacent")
            add_session(conn, _vid(2), band="adjacent")
            seeds = expand.choose_seeds(conn, limit=20)
            # engaged only, newest first
            self.assertEqual(seeds, [_vid(2), _vid(1)])
        finally:
            conn.close()

    def test_fallback_without_sessions(self):
        conn = new_conn()
        try:
            for i in range(3):
                add_adjacent_served(conn, _vid(i), _cid(i), day=f"2026-11-{26 + i}")
            seeds = expand.choose_seeds(conn, limit=20)
            self.assertEqual(seeds, [_vid(2), _vid(1), _vid(0)])
        finally:
            conn.close()


class TestHorizontalFilter(unittest.TestCase):
    def test_filter(self):
        conn = new_conn()
        try:
            db.upsert_channel(
                conn, _cid(1), name="sub", origin="test", active=1, subscribed=1
            )
            db.upsert_channel(conn, _cid(2), name="inactive", origin="test", active=0)
            self.assertFalse(expand._is_horizontal(conn, _cid(1)))  # subscribed/active
            self.assertTrue(expand._is_horizontal(conn, _cid(2)))  # inactive
            self.assertTrue(expand._is_horizontal(conn, _cid(3)))  # unknown
        finally:
            conn.close()

    def test_expand_rejects_subscribed_channel(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.max_candidates = 100
            add_adjacent_served(conn, _vid(0), _cid(0))
            db.upsert_channel(
                conn, _cid(100), name="sub", origin="test", active=1, subscribed=1
            )

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload([(_rvid(0), "Related", _cid(100), "Sub")])

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch)
            self.assertEqual(result.kept, 0)
            self.assertIsNone(
                conn.execute("SELECT 1 FROM videos WHERE source='related'").fetchone()
            )
        finally:
            conn.close()

    def test_expand_keeps_unknown_channel(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.max_candidates = 100
            add_adjacent_served(conn, _vid(0), _cid(0))

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload([(_rvid(0), "Related", _cid(200), "New")])

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch)
            self.assertEqual(result.kept, 1)
            row = conn.execute(
                "SELECT * FROM videos WHERE video_id=?", (_rvid(0),)
            ).fetchone()
            self.assertEqual(row["source"], "related")
            self.assertEqual(row["bucket"], f"related:{_vid(0)}")
            self.assertEqual(row["bucket_kind"], "related")
            self.assertEqual(row["date_source"], "first_seen")  # no real timestamp
        finally:
            conn.close()


class TestExpandCapAndDryRun(unittest.TestCase):
    def test_caps_at_max_candidates(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.max_candidates = 5
            add_adjacent_served(conn, _vid(0), _cid(0))

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload(
                    [(_rvid(i), "T", _cid(1000 + i), "C") for i in range(20)]
                )

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch)
            self.assertEqual(result.kept, 5)
            stored = conn.execute(
                "SELECT COUNT(*) FROM videos WHERE source='related'"
            ).fetchone()[0]
            self.assertEqual(stored, 5)
        finally:
            conn.close()

    def test_dry_run_writes_nothing(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.max_candidates = 100
            add_adjacent_served(conn, _vid(0), _cid(0))

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload([(_rvid(0), "T", _cid(300), "C")])

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch, dry_run=True)
            self.assertEqual(result.kept, 1)
            self.assertIsNone(
                conn.execute("SELECT 1 FROM videos WHERE source='related'").fetchone()
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM channels WHERE origin='related'"
                ).fetchone()[0],
                0,
            )
        finally:
            conn.close()


def _verify(conn, cfg, history_db_path="/nonexistent/history.db"):
    rows = cli.verify(conn, cfg, now=NOW, history_db_path=history_db_path)
    return {name: ok for name, ok, _ in rows}


class TestV5(unittest.TestCase):
    def _fill_days(self, conn, per_day):
        for i, n in enumerate(per_day):
            day = (NOW - timedelta(days=6 - i)).strftime("%Y-%m-%d")
            for k in range(n):
                add_served(
                    conn,
                    _vid(i * 100 + k),
                    _cid(i * 100 + k),
                    source="discover",
                    band="adjacent",
                    pool="A",
                    day=day,
                )

    def _fill_served(self, conn, day, n, source="discover", start=0):
        for k in range(n):
            add_served(
                conn,
                _vid(start + k),
                _cid(start + k),
                source=source,
                band="adjacent",
                pool="A",
                day=day,
            )

    def _v5(self, conn, cfg):
        rows = cli.verify(conn, cfg, now=NOW, history_db_path="/nonexistent/history.db")
        return next(r for r in rows if r[0] == "V5 discovery reaches feed")

    def test_pass_all_days(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=2)
            self._fill_days(conn, [2, 2, 2, 2, 2, 2, 2])  # 14 >= 5*2, each day >= 1
            self.assertTrue(_verify(conn, cfg)["V5 discovery reaches feed"])
        finally:
            conn.close()

    def test_idle_days_ignored(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=2)
            for i, d in enumerate(["2026-11-27", "2026-11-28", "2026-11-29"]):
                self._fill_served(conn, d, 4, start=i * 100)
            name, ok, detail = self._v5(conn, cfg)
            self.assertTrue(ok, detail)
            # idle days are not listed; only served days, newest first; the
            # weekly target is pro-rated to 3 served days (ceil(30/7) = 5)
            self.assertEqual(
                detail,
                "days 2026-11-29=4, 2026-11-28=4, 2026-11-27=4; week 12/5 over 3d",
            )
        finally:
            conn.close()

    def test_zero_discovery_served_day_fails(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=2)
            self._fill_served(conn, "2026-11-29", 50, source="rss")
            name, ok, detail = self._v5(conn, cfg)
            self.assertFalse(ok)
            self.assertEqual(detail, "days 2026-11-29=0; week 0/2 over 1d")
        finally:
            conn.close()

    def test_no_served_days_fails(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=2)
            name, ok, detail = self._v5(conn, cfg)
            self.assertFalse(ok)
            self.assertEqual(detail, "no items served in window")
        finally:
            conn.close()

    def test_single_day_44_floor10_passes(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=10)
            self._fill_served(conn, "2026-11-29", 44)
            name, ok, detail = self._v5(conn, cfg)
            self.assertTrue(ok, detail)
            # one served day: pro-rated weekly target is ceil(5*10*1/7) = 8
            self.assertEqual(detail, "days 2026-11-29=44; week 44/8 over 1d")
        finally:
            conn.close()

    def test_seven_days_full_floor10_passes(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=10)
            self._fill_days(conn, [8, 8, 8, 8, 8, 8, 8])  # 56 >= 5*10
            name, ok, detail = self._v5(conn, cfg)
            self.assertTrue(ok, detail)
            self.assertIn("week 56/50 over 7d", detail)
        finally:
            conn.close()

    def test_seven_days_short_floor10_fails(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=10)
            self._fill_days(conn, [3, 3, 3, 3, 3, 3, 2])  # 20 < 50
            name, ok, detail = self._v5(conn, cfg)
            self.assertFalse(ok)
            self.assertIn("week 20/50 over 7d", detail)
        finally:
            conn.close()


class TestV6(unittest.TestCase):
    def test_v6a_pass(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            db.set_rule(
                conn,
                f"quota:{TODAY}",
                json.dumps({"depth": 10, "adjacent": 5, "novel": 0}),
            )
            for i in range(10):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="A", day=TODAY)
            for i in range(10, 15):
                add_served(conn, _vid(i), _cid(i), band="adjacent", pool="B", day=TODAY)
            self.assertTrue(_verify(conn, cfg)["V6a band split"])
        finally:
            conn.close()

    def test_v6a_fail_drift(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            db.set_rule(
                conn,
                f"quota:{TODAY}",
                json.dumps({"depth": 10, "adjacent": 0, "novel": 0}),
            )
            for i in range(20):  # 20 depth vs quota 10 -> drift 10 > 3
                add_served(conn, _vid(i), _cid(i), band="depth", pool="A", day=TODAY)
            self.assertFalse(_verify(conn, cfg)["V6a band split"])
        finally:
            conn.close()

    def test_v6b_pass(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for i in range(4):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="A", day=TODAY)
            for i in range(4, 6):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="B", day=TODAY)
            self.assertTrue(_verify(conn, cfg)["V6b pool A interaction"])
        finally:
            conn.close()

    def test_v6b_fail_share(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for i in range(2):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="A", day=TODAY)
            for i in range(2, 6):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="B", day=TODAY)
            self.assertFalse(_verify(conn, cfg)["V6b pool A interaction"])
        finally:
            conn.close()


class TestV7(unittest.TestCase):
    def test_pass(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for i in range(10):
                add_served(
                    conn, _vid(i), _cid(i), band="depth", bucket=f"q{i % 4}", day=TODAY
                )
            self.assertTrue(_verify(conn, cfg)["V7 query concentration"])
        finally:
            conn.close()

    def test_fail_flood(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for i in range(10):
                add_served(
                    conn, _vid(i), _cid(i), band="depth", bucket="depth:a", day=TODAY
                )
            # 10 served, one bucket at 10 > 0.35*10
            self.assertFalse(_verify(conn, cfg)["V7 query concentration"])
        finally:
            conn.close()


class TestV8(unittest.TestCase):
    def test_pass(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for d in ["2026-11-27", "2026-11-28"]:
                db.set_rule(
                    conn,
                    f"thresholds:{d}",
                    json.dumps(
                        {"depth_min": 0.40, "novel_max": 0.10, "weak_supply": False}
                    ),
                )
            self.assertTrue(_verify(conn, cfg)["V8 threshold sanity"])
        finally:
            conn.close()

    def test_fail_clamp(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            db.set_rule(
                conn,
                f"thresholds:{TODAY}",
                json.dumps(
                    {"depth_min": 0.90, "novel_max": 0.10, "weak_supply": False}
                ),
            )
            self.assertFalse(_verify(conn, cfg)["V8 threshold sanity"])
        finally:
            conn.close()


class TestV9(unittest.TestCase):
    def test_pass_no_history(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            self.assertTrue(_verify(conn, cfg)["V9 telemetry liveness"])
        finally:
            conn.close()

    def test_fail_id_match(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            for i in range(5):
                add_session(conn, _vid(i), band="adjacent")  # none are served/watched
            add_served(conn, _vid(99), _cid(99), band="depth", pool="A", day=TODAY)
            add_session(conn, _vid(99), band="depth")  # 1 of 6 matches
            self.assertFalse(_verify(conn, cfg)["V9 telemetry liveness"])
        finally:
            conn.close()

    def test_fail_not_attached_when_history_moved(self):
        conn = new_conn()
        try:
            cfg = make_cfg(floor=0)
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as fh:
                path = fh.name
            os.utime(path, (NOW.timestamp(), NOW.timestamp()))  # moved now
            try:
                self.assertFalse(
                    _verify(conn, cfg, history_db_path=path)["V9 telemetry liveness"]
                )
            finally:
                os.unlink(path)
        finally:
            conn.close()


class TestReport(unittest.TestCase):
    def test_renders_sections_and_attention(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            for i in range(3):
                add_served(conn, _vid(i), _cid(i), band="depth", pool="A", day=TODAY)
            # a depth session with coverage 50/100 -> attention 0.50
            db.add_session(
                conn,
                _vid(0),
                "2026-11-29T00:00:00+00:00",
                "2026-11-29T00:01:00+00:00",
                100.0,
                50.0,
                50.0,
                50.0,
                0,
                0,
                1,
            )
            conn.execute(
                "UPDATE watch_sessions SET band='depth' WHERE video_id=?", (_vid(0),)
            )
            add_served(
                conn,
                _vid(3),
                _cid(3),
                source="discover",
                band="adjacent",
                bucket="depth:a",
                pool="A",
                day=TODAY,
            )
            text = report.render_report(conn, cfg, now=NOW, days=7)
            self.assertIn("depth", text)
            self.assertIn("adjacent", text)
            self.assertIn("novel", text)
            self.assertIn("discover", text)
            self.assertIn("related", text)
            self.assertIn("freetube_cache", text)
            self.assertIn("0.50", text)  # median attention for depth
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
