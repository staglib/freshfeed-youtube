"""Channel quality: parsing, scoring, caching, and the design-A guard."""

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from freshfeed import bands, config, db, quality

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _iso(days_ago: int = 1) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


class _Corpus:
    def affinity(self, title):
        return 0.0


def _cfg(target=1, **quality_kw):
    return config.Config(
        target_items=target,
        max_age_days=30,
        lookback_days=90,
        bands=config.BandsConfig(discovery_floor=0),
        quality=config.QualityConfig(**quality_kw),
    )


def _add_channel(conn, cid, quality_value=None, coverage=None):
    db.upsert_channel(conn, cid, name=cid, origin="test", active=1)
    if quality_value is not None or coverage is not None:
        conn.execute(
            "UPDATE channels SET quality = ?, coverage = ?, quality_at = ? "
            "WHERE channel_id = ?",
            (quality_value, coverage, NOW.isoformat(), cid),
        )


def _add_video(conn, vid, cid, published=None):
    db.upsert_video(
        conn,
        vid,
        cid,
        "title " + vid,
        published or _iso(1),
        0,
        None,
        "rss",
        None,
    )


class TestParseSubscribers(unittest.TestCase):
    def test_suffixes(self):
        self.assertEqual(quality.parse_subscribers("15.6M subscribers"), 15_600_000)
        self.assertEqual(quality.parse_subscribers("306K subscribers"), 306_000)
        self.assertEqual(quality.parse_subscribers("1,234 subscribers"), 1_234)

    def test_words(self):
        self.assertEqual(
            quality.parse_subscribers("6.97 million subscribers"), 6_970_000
        )
        self.assertEqual(
            quality.parse_subscribers("1.2 billion subscribers"), 1_200_000_000
        )

    def test_explicit_none_and_noise(self):
        self.assertEqual(quality.parse_subscribers("No subscribers"), 0)
        self.assertIsNone(quality.parse_subscribers("79K views"))
        self.assertIsNone(quality.parse_subscribers(""))
        self.assertIsNone(quality.parse_subscribers(None))


class TestHeaderIsolation(unittest.TestCase):
    """The response repeats other channels' counts in shelves; only the header counts."""

    def test_takes_the_channel_header_not_a_shelf(self):
        data = {
            "header": {
                "pageHeaderRenderer": {
                    "content": {
                        "pageHeaderViewModel": {
                            "metadata": {
                                "contentMetadataViewModel": {
                                    "metadataRows": [
                                        {
                                            "metadataParts": [
                                                {"text": {"content": "@chan"}}
                                            ]
                                        },
                                        {
                                            "metadataParts": [
                                                {
                                                    "text": {
                                                        "content": "15.6M subscribers"
                                                    }
                                                },
                                                {"text": {"content": "12K videos"}},
                                            ]
                                        },
                                    ]
                                }
                            }
                        }
                    }
                }
            },
            "contents": {"shelf": [{"text": {"content": "6.97 million subscribers"}}]},
        }
        self.assertEqual(quality.subscribers_from_json(data), 15_600_000)

    def test_legacy_layout(self):
        data = {
            "header": {
                "c4TabbedHeaderRenderer": {
                    "subscriberCountText": {"simpleText": "42K subscribers"}
                }
            }
        }
        self.assertEqual(quality.subscribers_from_json(data), 42_000)

    def test_no_count(self):
        self.assertIsNone(quality.subscribers_from_json({}))


class TestScore(unittest.TestCase):
    def test_renormalises_over_known_inputs(self):
        qc = config.QualityConfig()
        # only subscribers known: score is that term, coverage is its weight
        value, coverage = quality.score(1_000_000, None, None, qc)
        self.assertAlmostEqual(coverage, 0.6)
        self.assertAlmostEqual(value, 6 / 7, places=3)

    def test_all_known_weighted_mean(self):
        qc = config.QualityConfig()
        value, coverage = quality.score(10_000_000, 1825, 6, qc)
        self.assertAlmostEqual(coverage, 1.0)
        self.assertAlmostEqual(value, 1.0, places=3)

    def test_unknown_is_not_neutral(self):
        qc = config.QualityConfig()
        self.assertEqual(quality.score(None, None, None, qc), (None, 0.0))
        # a measured weak channel scores below the old flat 0.5 midpoint
        weak, _ = quality.score(200, 30, 0, qc)
        self.assertLess(weak, 0.5)


class TestRefresh(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        _add_channel(self.conn, "UC1")
        _add_video(self.conn, "v1", "UC1")
        self.cfg = _cfg()

    def tearDown(self):
        self.conn.close()

    def test_stores_inputs_and_score(self):
        stats = quality.refresh(self.conn, self.cfg, fetch=lambda cid: 250_000)
        self.assertEqual(stats["measured"], 1)
        row = self.conn.execute(
            "SELECT subscribers, quality, coverage, cross_links, age_source "
            "FROM channels WHERE channel_id = 'UC1'"
        ).fetchone()
        self.assertEqual(row["subscribers"], 250_000)
        self.assertIsNotNone(row["quality"])
        # subs + age + cross-links (0 is a measured value, not "unknown")
        self.assertAlmostEqual(row["coverage"], 1.0)
        self.assertEqual(row["cross_links"], 0)
        self.assertEqual(row["age_source"], "approx_oldest_upload")

    def test_cached_value_is_not_refetched(self):
        quality.refresh(self.conn, self.cfg, fetch=lambda cid: 250_000)
        calls = []

        def boom(cid):
            calls.append(cid)
            raise AssertionError("should not fetch a fresh channel")

        quality.refresh(self.conn, self.cfg, fetch=boom)
        self.assertEqual(calls, [])

    def test_failed_lookup_leaves_it_unmeasured(self):
        def bad(cid):
            raise RuntimeError("network")

        stats = quality.refresh(self.conn, self.cfg, fetch=bad)
        self.assertEqual(stats["measured"], 0)
        self.assertEqual(stats["skipped"], 1)
        row = self.conn.execute(
            "SELECT quality FROM channels WHERE channel_id = 'UC1'"
        ).fetchone()
        self.assertIsNone(row["quality"])

    def test_disabled_does_nothing(self):
        cfg = _cfg(enabled=False)
        self.assertEqual(
            quality.refresh(self.conn, cfg, fetch=lambda cid: 1)["measured"], 0
        )

    def test_channels_on_todays_page_are_measured_first(self):
        _add_channel(self.conn, "UCSERVED")
        _add_video(self.conn, "s1", "UCSERVED")
        self.conn.execute(
            "UPDATE videos SET served_on = ? WHERE video_id = 's1'", ("2026-11-30",)
        )
        order = quality.pending(self.conn, self.cfg.quality, NOW, day="2026-11-30")
        self.assertEqual(order[0], "UCSERVED")


class TestGuard(unittest.TestCase):
    def _cand(self, quality_value, coverage):
        return bands.Candidate(
            video_id="v",
            channel_id="c",
            channel_name="c",
            title="t",
            published_at=_iso(1),
            first_seen=_iso(1),
            views=None,
            bucket=None,
            bucket_kind=None,
            source="rss",
            affinity=0.0,
            last_watched_at=None,
            quality=quality_value,
            coverage=coverage,
        )

    def test_only_measured_poor_is_poor(self):
        cfg = _cfg(poor_below=0.25, poor_min_coverage=0.5)
        self.assertTrue(bands._measured_poor(self._cand(0.10, 0.80), cfg))
        self.assertFalse(bands._measured_poor(self._cand(0.10, 0.30), cfg))
        self.assertFalse(bands._measured_poor(self._cand(None, 0.0), cfg))
        self.assertFalse(bands._measured_poor(self._cand(0.60, 0.80), cfg))

    def test_poor_channel_loses_the_slot(self):
        conn = db.connect(":memory:")
        db.init(conn)
        _add_channel(conn, "UCGOOD", quality_value=0.90, coverage=0.8)
        _add_channel(conn, "UCPOOR", quality_value=0.05, coverage=0.8)
        _add_video(conn, "vgood", "UCGOOD")
        _add_video(conn, "vpoor", "UCPOOR")
        cfg = _cfg(target=1)
        sel = bands.select(conn, cfg, _Corpus(), now=NOW, day="2026-11-30")
        self.assertEqual([p.video_id for p in sel.items], ["vgood"])
        conn.close()

    def test_poor_channel_is_still_served_when_nothing_else_exists(self):
        conn = db.connect(":memory:")
        db.init(conn)
        _add_channel(conn, "UCPOOR", quality_value=0.05, coverage=0.8)
        _add_video(conn, "vpoor", "UCPOOR")
        cfg = _cfg(target=1)
        sel = bands.select(conn, cfg, _Corpus(), now=NOW, day="2026-11-30")
        self.assertEqual([p.video_id for p in sel.items], ["vpoor"])
        conn.close()


if __name__ == "__main__":
    unittest.main()
