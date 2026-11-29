"""Sign-off fix tests: cache active-flag safety, Takeout titles in the corpus,
cache rebuild on wrong shape, the unseen-channel toggle, report window bound,
and the query budget / probe params.

No network, no writes outside in-memory databases and ``tmp``.
"""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from freshfeed import (
    cli,
    config,
    corpus,
    db,
    expand,
    freetube,
    queries,
    report,
    takeout,
)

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


def _cached(video_id, channel_id, channel_name):
    return freetube.CachedVideo(
        video_id=video_id,
        channel_id=channel_id,
        channel_name=channel_name,
        title="T",
        published_at=None,
        is_short=0,
        views=None,
    )


def _lockup_payload(items):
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


def add_adjacent_served(conn, vid, cid, day="2026-11-28"):
    db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
    db.upsert_video(conn, vid, cid, "t", None, 0, 100, "rss")
    conn.execute(
        "UPDATE videos SET band='adjacent', served_on=? WHERE video_id=?", (day, vid)
    )


def add_served(conn, vid, cid, band, pool="A", day=TODAY):
    db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
    db.upsert_video(conn, vid, cid, "t", None, 0, 100, "rss")
    conn.execute(
        "UPDATE videos SET served_on=?, served_pool=?, band=? WHERE video_id=?",
        (day, pool, band, vid),
    )


class TestCacheActiveFlag(unittest.TestCase):
    def test_existing_subscribed_channel_stays_active(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            db.upsert_channel(
                conn, _cid(1), name="sub", origin="takeout_subs", active=1, subscribed=1
            )
            with patch.object(
                freetube,
                "iter_subscription_cache",
                return_value=[_cached(_vid(0), _cid(1), "sub")],
            ):
                cli._ingest_freetube_cache(conn, cfg)
            row = conn.execute(
                "SELECT active, subscribed FROM channels WHERE channel_id=?", (_cid(1),)
            ).fetchone()
            self.assertEqual(row["active"], 1)
            self.assertEqual(row["subscribed"], 1)
        finally:
            conn.close()

    def test_unknown_channel_inserted_inactive(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            with patch.object(
                freetube,
                "iter_subscription_cache",
                return_value=[_cached(_vid(0), _cid(2), "new")],
            ):
                cli._ingest_freetube_cache(conn, cfg)
            row = conn.execute(
                "SELECT active FROM channels WHERE channel_id=?", (_cid(2),)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["active"], 0)
        finally:
            conn.close()


class TestWatchedTitles(unittest.TestCase):
    def test_documents_from_db_reads_watched_titles(self):
        conn = new_conn()
        try:
            db.add_watched(
                conn, _vid(0), None, "takeout", title="Machine Learning Guide"
            )
            db.add_watched(conn, _vid(1), None, "takeout", title="")  # empty skipped
            db.add_watched(conn, _vid(2), None, "takeout")  # None skipped
            docs = corpus.documents_from_db(conn)
            watch = [d for d in docs if d.text == "Machine Learning Guide"]
            self.assertEqual(len(watch), 1)
            self.assertEqual(watch[0].weight, corpus.SOURCE_WEIGHTS["watch"])
            self.assertNotIn("", {d.text for d in docs})
        finally:
            conn.close()

    def test_source_weights_mapping(self):
        self.assertEqual(
            corpus.SOURCE_WEIGHTS,
            {
                "search": 3.0,
                "watch": 1.0,
                "freetube_history": 1.5,
                "subscription": 0.5,
                "telemetry": 1.0,
            },
        )

    def test_html_and_json_titles_parsed(self):
        html = (
            '<div class="content-cell mdl-cell">Watched '
            '<a href="https://www.youtube.com/watch?v=aaaaaaaaaaa">First Title</a><br>'
            '<a href="https://www.youtube.com/channel/UC1111111111111111111111">Chan</a><br>'
            "Nov 29, 2026, 2:49:17 PM EST<br></div>"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write(html)
            html_path = fh.name
        try:
            ev = list(takeout.iter_history(html_path))[0]
            self.assertEqual(ev.title, "First Title")
        finally:
            Path(html_path).unlink()

        js = [
            {
                "title": "Watched JSON Title",
                "titleUrl": "https://www.youtube.com/watch?v=bbbbbbbbbbb",
                "time": "2026-11-20T10:00:00Z",
            }
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(js, fh)
            json_path = fh.name
        try:
            ev = list(takeout.iter_history(json_path))[0]
            self.assertEqual(ev.title, "Watched JSON Title")
        finally:
            Path(json_path).unlink()


class TestCorpusCacheResilience(unittest.TestCase):
    def test_wrong_shape_cache_rebuilds(self):
        conn = new_conn()
        try:
            db.add_watched(conn, _vid(0), None, "takeout", title="Some Title")
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "feed.db"
                cache = Path(tmp) / "feed.db.corpus.json"
                cache.write_text(json.dumps({"totally": "wrong"}))
                c = corpus.load_corpus(conn, db_path)  # must rebuild, not raise
                self.assertIsNotNone(c)
                self.assertGreaterEqual(c.N, 1)
        finally:
            conn.close()

    def test_wrong_shape_load_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "x.corpus.json"
            cache.write_text(json.dumps({"totally": "wrong"}))
            self.assertIsNone(corpus.Corpus.load(cache))


class TestUnseenChannelToggle(unittest.TestCase):
    def test_require_unseen_true_rejects_subscribed(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.require_unseen_channel = True
            add_adjacent_served(conn, _vid(0), _cid(0))
            db.upsert_channel(
                conn, _cid(100), name="sub", origin="test", active=1, subscribed=1
            )

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload([(_rvid(0), "R", _cid(100), "Sub")])

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch)
            self.assertEqual(result.kept, 0)
        finally:
            conn.close()

    def test_require_unseen_false_admits_subscribed(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            cfg.expand.seeds = 1
            cfg.expand.require_unseen_channel = False
            add_adjacent_served(conn, _vid(0), _cid(0))
            db.upsert_channel(
                conn, _cid(100), name="sub", origin="test", active=1, subscribed=1
            )

            def fake_fetch(seed, client_name="WEB", client_version="x"):
                return _lockup_payload([(_rvid(0), "R", _cid(100), "Sub")])

            result = expand.expand(conn, cfg, now=NOW, fetch=fake_fetch)
            self.assertEqual(result.kept, 1)
            # and it must not have deactivated the subscribed channel
            row = conn.execute(
                "SELECT active FROM channels WHERE channel_id=?", (_cid(100),)
            ).fetchone()
            self.assertEqual(row["active"], 1)
        finally:
            conn.close()


class TestReportWindow(unittest.TestCase):
    def test_sessions_bound_to_window(self):
        conn = new_conn()
        try:
            cfg = config.Config()
            add_served(conn, _vid(0), _cid(0), band="depth")
            # session OUTSIDE the 7-day window (started 2026-11-01)
            db.add_session(
                conn,
                _vid(1),
                "2026-11-01T00:00:00+00:00",
                "2026-11-01T00:01:00+00:00",
                100.0,
                100.0,
                100.0,
                100.0,
                0,
                0,
                1,
            )
            conn.execute(
                "UPDATE watch_sessions SET band='depth' WHERE video_id=?", (_vid(1),)
            )
            text = report.render_report(conn, cfg, now=NOW, days=7)
            # the out-of-window session has played_s=100.0 and must not be counted
            self.assertNotIn("100.0", text)
            self.assertIn("0.00", text)
        finally:
            conn.close()


def _rich_corpus():
    docs = [
        ("apple banana", 1.0),
        ("apple cherry", 1.0),
        ("banana cherry", 1.0),
        ("dog emu", 1.0),
        ("dog fox", 1.0),
        ("emu fox", 1.0),
        ("grape honey", 1.0),
        ("grape iris", 1.0),
        ("honey iris", 1.0),
        ("jazz kite", 1.0),
        ("jazz lemon", 1.0),
        ("kite lemon", 1.0),
        ("mango nut", 1.0),
        ("mango olive", 1.0),
        ("nut olive", 1.0),
        ("pear quince", 1.0),
        ("pear raisin", 1.0),
        ("quince raisin", 1.0),
        ("strawberry tangerine", 1.0),
        ("strawberry ugli", 1.0),
        ("tangerine ugli", 1.0),
        ("vanilla walnut", 1.0),
        ("vanilla xigua", 1.0),
        ("walnut xigua", 1.0),
    ]
    return corpus.Corpus(docs)


class TestQueryBudget(unittest.TestCase):
    def test_rich_corpus_uses_budget(self):
        c = _rich_corpus()
        # A pool where one common word ("zebra") co-occurs with many anchors, so
        # bridge_queries can find a bridge term for every anchor pair.
        pool = [
            "apple zebra",
            "dog zebra",
            "banana zebra",
            "emu zebra",
            "cherry zebra",
            "fox zebra",
            "grape zebra",
            "jazz zebra",
            "mango zebra",
            "pear zebra",
            "vanilla zebra",
            "strawberry zebra",
        ]
        cfg = config.Config()
        qs = queries.generate(c, pool, cfg)
        self.assertGreater(len(qs), 18)
        self.assertLessEqual(len(qs), cfg.discover.max_queries)
        # minimums are floors: depth and bridge at least their minimums
        families = {}
        for q in qs:
            families.setdefault(q.family, []).append(q)
        self.assertGreaterEqual(
            len(families.get("depth", [])), cfg.discover.min_depth_queries
        )
        self.assertGreaterEqual(
            len(families.get("bridge", [])), cfg.discover.min_bridge_queries
        )

    def test_probe_params_exact(self):
        c = corpus.Corpus(
            [("alpha beta", 1.0), ("alpha gamma", 1.0), ("delta beta", 1.0)]
        )
        qs = queries.probe_queries(c, "alpha", ["US", "DE", "JP", "BR"])
        self.assertEqual(queries.LAST_HOUR_PARAMS, "EgIIAQ==")
        self.assertEqual(queries.LONGFORM_PARAMS, "EgIYAg==")
        self.assertEqual(qs[0].params, "EgIIAQ==")
        self.assertEqual(qs[1].params, "EgIYAg==")
        # region probes carry a gl from the configured pool
        gls = [q.gl for q in qs[2:]]
        self.assertEqual(gls, ["US", "DE", "JP", "BR"])


if __name__ == "__main__":
    unittest.main()
