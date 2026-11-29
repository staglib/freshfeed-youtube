import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from freshfeed import config, db, rss, select, takeout

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"

HTML_SAMPLE = """<!doctype html><html><body>
<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">Watched
<a href="https://www.youtube.com/watch?v=aaaaaaaaaaa">First</a><br>
<a href="https://www.youtube.com/channel/UC1111111111111111111111">Chan One</a><br>
Nov 29, 2026, 2:49:17 PM EST<br></div>

<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1"></div>

<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">Watched
<a href="https://www.youtube.com/shorts/bbbbbbbbbbb">A Short</a><br>
<a href="https://www.youtube.com/channel/UC2222222222222222222222">Chan Two</a><br>
Nov 13, 2026, 5:12:01 PM EST<br></div>

<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">
Watched a video that has been removed<br>Nov 1, 2026, 1:00:00 PM EST<br></div>
</body></html>"""


class TestTakeout(unittest.TestCase):
    def test_html(self):
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write(HTML_SAMPLE)
            path = fh.name
        events = list(takeout.iter_history(path))
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].video_id, "aaaaaaaaaaa")
        self.assertEqual(events[0].channel_id, "UC1111111111111111111111")
        self.assertIsNotNone(events[0].when)
        self.assertEqual(events[1].video_id, "bbbbbbbbbbb")

    def test_json_stream(self):
        rows = [
            {
                "title": "Watched A",
                "titleUrl": "https://www.youtube.com/watch?v=ccccccccccc",
                "subtitles": [
                    {
                        "name": "Chan",
                        "url": "https://www.youtube.com/channel/UC3333333333333333333333",
                    }
                ],
                "time": "2026-11-20T10:00:00Z",
            },
            {"title": "Watched a video that has been removed"},
            {
                "title": "Watched B",
                "titleUrl": "https://www.youtube.com/watch?v=ddddddddddd",
                "details": [{"name": "From Google Ads"}],
                "time": "2026-11-21T10:00:00Z",
            },
            {
                "title": "Watched C",
                "titleUrl": "https://www.youtube.com/watch?v=eeeeeeeeeee",
                "subtitles": [
                    {"name": "Handle", "url": "https://www.youtube.com/@someone"}
                ],
                "time": "2026-11-22T10:00:00Z",
            },
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(rows, fh, indent=2)
            path = fh.name

        events = list(takeout.iter_history(path))
        self.assertEqual([e.video_id for e in events], ["ccccccccccc", "eeeeeeeeeee"])
        self.assertEqual(events[0].channel_id, "UC3333333333333333333333")
        self.assertIsNone(events[1].channel_id)  # handle not resolved here

        # Force many tiny reads to exercise the sliding buffer.
        self.assertEqual(len(list(takeout.iter_json_array(path, chunk_size=7))), 4)


class TestRss(unittest.TestCase):
    def test_real_feed(self):
        raw = (FIXTURES / "feed.xml").read_bytes()
        feed = rss.parse_feed(raw)
        self.assertEqual(feed.channel_id, "UCkRfArvrzheW2E7b6SVT7vQ")
        self.assertTrue(feed.videos)
        self.assertEqual(len(feed.videos), 15)
        for v in feed.videos:
            self.assertEqual(len(v.video_id), 11)
            self.assertIn(v.is_short, (0, 1))

    def test_channel_id_from_id_element(self):
        raw = (FIXTURES / "feed.xml").read_bytes()
        # <yt:channelId> is missing the UC prefix; the parser must not use it.
        self.assertIn(b"<yt:channelId>kRfArvrzheW2E7b6SVT7vQ</yt:channelId>", raw)
        self.assertEqual(rss.parse_channel_id(raw), "UCkRfArvrzheW2E7b6SVT7vQ")

    def test_shorts_flag(self):
        raw = (FIXTURES / "feed.xml").read_bytes()
        feed = rss.parse_feed(raw)
        shorts = [v for v in feed.videos if v.is_short]
        self.assertTrue(shorts, "fixture should contain at least one /shorts/ upload")


class TestTakeoutEdgeCases(unittest.TestCase):
    def test_timezone_is_applied(self):
        dt = takeout._parse_html_date("Nov 29, 2026, 2:49:17 PM EST")
        self.assertEqual(dt.isoformat(), "2026-11-29T19:49:17+00:00")

    def test_nested_div_is_not_truncated(self):
        sample = """<div class="content-cell mdl"><div class="inner">x</div>
        Watched <a href="https://www.youtube.com/watch?v=aaaaaaaaaaa">T</a><br>
        <a href="https://www.youtube.com/channel/UC1111111111111111111111">C</a><br>
        Nov 29, 2026, 2:49:17 PM EST<br></div>"""
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write(sample)
            path = fh.name
        events = list(takeout.iter_history(path))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].channel_id, "UC1111111111111111111111")
        self.assertIsNotNone(events[0].when)

    def test_json_with_bom(self):
        rows = [
            {
                "title": "Watched",
                "titleUrl": "https://www.youtube.com/watch?v=aaaaaaaaaaa",
            }
        ]
        path = tempfile.mktemp(suffix=".json")
        with open(path, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + json.dumps(rows).encode())
        events = list(takeout.iter_history(path))
        self.assertEqual([e.video_id for e in events], ["aaaaaaaaaaa"])

    def test_json_not_an_array_is_loud(self):
        path = tempfile.mktemp(suffix=".json")
        with open(path, "w") as fh:
            fh.write('{"not": "an array"}')
        with self.assertRaises(ValueError):
            list(takeout.iter_history(path))


class TestRssEdgeCases(unittest.TestCase):
    def test_invalid_video_id_rejected(self):
        xml = f"""<?xml version="1.0"?>
        <feed xmlns="{rss.ATOM}" xmlns:yt="{rss.YT}" xmlns:media="{rss.MEDIA}">
          <id>yt:channel:abc</id><title>C</title>
          <link rel="alternate" href="https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa"/>
          <entry><id>yt:video:x</id><yt:videoId>bad id!!</yt:videoId>
            <title>bad</title><published>2026-11-29T00:00:00Z</published></entry>
          <entry><yt:videoId>bbbbbbbbbbb</yt:videoId><title>good</title>
            <published>2026-11-29T00:00:00Z</published>
            <link rel="alternate" href="https://www.youtube.com/watch?v=bbbbbbbbbbb"/></entry>
        </feed>""".encode()
        feed = rss.parse_feed(xml)
        self.assertEqual([v.video_id for v in feed.videos], ["bbbbbbbbbbb"])
        self.assertEqual(feed.channel_id, "UCaaaaaaaaaaaaaaaaaaaaaa")


class TestDiscover(unittest.TestCase):
    def test_parse_age(self):
        from freshfeed import discover

        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(discover.parse_age("3 days ago", now)[:10], "2026-11-26")
        self.assertEqual(discover.parse_age("7 hours ago", now)[11:13], "05")
        self.assertEqual(discover.parse_age("2 weeks ago", now)[:10], "2026-11-15")
        # "Streamed 1 year ago" is a valid publish age and must still parse.
        self.assertEqual(
            discover.parse_age("Streamed 1 year ago", now)[:10], "2025-11-29"
        )
        self.assertIsNone(discover.parse_age("", now))

    def test_parse_search(self):
        from freshfeed import discover

        payload = {
            "contents": {
                "twoColumnSearchResultsRenderer": {
                    "primaryContents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "itemSectionRenderer": {
                                        "contents": [
                                            {
                                                "videoRenderer": {
                                                    "videoId": "aaaaaaaaaaa",
                                                    "title": {
                                                        "runs": [{"text": "A title"}]
                                                    },
                                                    "ownerText": {
                                                        "runs": [
                                                            {
                                                                "text": "Chan",
                                                                "navigationEndpoint": {
                                                                    "browseEndpoint": {
                                                                        "browseId": "UC1111111111111111111111"
                                                                    }
                                                                },
                                                            }
                                                        ]
                                                    },
                                                    "publishedTimeText": {
                                                        "simpleText": "2 days ago"
                                                    },
                                                }
                                            },
                                            {"videoRenderer": {"videoId": "short"}},
                                        ]
                                    }
                                }
                            ]
                        }
                    }
                }
            }
        }
        now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
        found = discover.parse_search(payload, "tech", now)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].video_id, "aaaaaaaaaaa")
        self.assertEqual(found[0].channel_id, "UC1111111111111111111111")
        self.assertEqual(found[0].bucket, "tech")
        self.assertEqual(found[0].published_at[:10], "2026-11-27")


class TestFreeTube(unittest.TestCase):
    def test_playlist_shape(self):
        from freshfeed import freetube
        from freshfeed.select import Pick

        items = [
            Pick(
                "aaaaaaaaaaa",
                "UC1",
                "Chan",
                "Title",
                "2026-11-29T00:00:00+00:00",
                5,
                "b",
                "A",
            )
        ]
        doc = freetube.build_playlist(items, "2026-11-29")
        self.assertEqual(doc["_id"], "freshfeed-2026-11-29")
        self.assertEqual(doc["playlistName"], "FreshFeed 2026-11-29")
        video = doc["videos"][0]
        for key in ("videoId", "title", "author", "authorId", "playlistItemId", "type"):
            self.assertIn(key, video)
        self.assertEqual(video["playlistItemId"], "2026-11-29-aaaaaaaaaaa")

    def test_prune_keeps_recent_days(self):
        from datetime import date

        from freshfeed import freetube

        docs = [
            {"_id": f"freshfeed-2026-11-{d:02d}", "videos": []} for d in range(10, 30)
        ]
        docs.append({"_id": "favorites", "playlistName": "Favorites"})
        out = freetube.prune(docs, date(2026, 11, 29), keep_days=7)
        ids = [d["_id"] for d in out]
        self.assertIn("favorites", ids)
        self.assertIn("freshfeed-2026-11-29", ids)
        self.assertNotIn("freshfeed-2026-11-10", ids)
        self.assertEqual(len([i for i in ids if i.startswith("freshfeed-")]), 7)

    def test_roundtrip_and_preserves_other_playlists(self):
        from freshfeed import freetube
        from freshfeed.select import Pick

        original = freetube.is_running
        freetube.is_running = lambda: False
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "playlists.db"
                path.write_text(
                    '{"_id":"favorites","playlistName":"Favorites","videos":[]}\n'
                )
                items = [Pick("aaaaaaaaaaa", "UC1", "Chan", "T", None, 1, "b", "A")]
                freetube.push(items, "2026-11-29", db_path=path)
                docs = freetube.read_docs(path)
                ids = [d["_id"] for d in docs]
                self.assertIn("favorites", ids)
                self.assertIn("freshfeed-2026-11-29", ids)
                self.assertEqual(len(freetube.read_docs(path)[-1]["videos"]), 1)
                self.assertTrue(list(Path(tmp).glob("playlists.db.bak-*")))
        finally:
            freetube.is_running = original

    def test_duplicate_ids_collapse_on_read(self):
        from freshfeed import freetube

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profiles.db"
            path.write_text(
                '{"_id":"p1","subscriptions":[]}\n'
                '{"_id":"p1","subscriptions":[{"id":"UC1"}]}\n'
            )
            docs = freetube.read_docs(path)
            self.assertEqual(len(docs), 1)
            self.assertEqual(len(docs[0]["subscriptions"]), 1)

    def test_refuses_when_running(self):
        from freshfeed import freetube
        from freshfeed.select import Pick

        original_run = freetube.is_running
        original_default = freetube.default_db_path
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "playlists.db"
            freetube.is_running = lambda: True
            freetube.default_db_path = lambda: target
            try:
                with self.assertRaises(freetube.FreeTubeError):
                    freetube.push(
                        [Pick("aaaaaaaaaaa", "UC1", "C", "T", None, 1, "b", "A")],
                        "2026-11-29",
                    )
                self.assertFalse(target.exists())
            finally:
                freetube.is_running = original_run
                freetube.default_db_path = original_default


class TestMigration(unittest.TestCase):
    def test_old_schema_gets_new_columns(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE videos (video_id TEXT PRIMARY KEY, channel_id TEXT, title TEXT,"
            " published_at TEXT, is_short INTEGER, views INTEGER, source TEXT, bucket TEXT,"
            " content_fp TEXT, first_seen TEXT, served_on TEXT, dismissed INTEGER)"
        )
        conn.execute(
            "CREATE TABLE channels (channel_id TEXT PRIMARY KEY, name TEXT, origin TEXT,"
            " watch_count INTEGER, last_watched_at TEXT, bucket TEXT, last_polled TEXT,"
            " active INTEGER, added_at TEXT)"
        )
        db.init(conn)
        vcols = {r["name"] for r in conn.execute("PRAGMA table_info(videos)")}
        ccols = {r["name"] for r in conn.execute("PRAGMA table_info(channels)")}
        self.assertIn("served_pool", vcols)
        self.assertIn("subscribed", ccols)
        conn.close()


class TestDismissAndSaved(unittest.TestCase):
    def test_saved_playlists_are_parsed(self):
        from freshfeed import takeout

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "Takeout" / "YouTube and YouTube Music" / "playlists"
            d.mkdir(parents=True)
            (d / "Watch later-videos.csv").write_text(
                "Video ID,Playlist Video Creation Timestamp\n"
                "aaaaaaaaaaa,2026-05-14T16:39:27+00:00\n"
                "not-an-id,2026-05-13T00:00:00+00:00\n"
            )
            saved = takeout.load_saved(tmp)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0][0], "aaaaaaaaaaa")


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)
        self.now = datetime.now(timezone.utc)
        self.cfg = config.Config(
            target_items=10,
            max_per_channel=1,
            max_per_bucket=3,
            min_unwatched_pct=0.5,
            max_age_days=14,
            lookback_days=90,
        )

    def tearDown(self):
        self.conn.close()

    def _add(self, channel_id, last_watched=None, bucket=None, n=5, short=0):
        db.upsert_channel(
            self.conn,
            channel_id,
            name=channel_id,
            origin="test",
            last_watched_at=last_watched,
            active=1,
        )
        if bucket:
            self.conn.execute(
                "UPDATE channels SET bucket=? WHERE channel_id=?", (bucket, channel_id)
            )
        for i in range(n):
            vid = f"{channel_id[-6:]}{i:05d}"[:11]
            db.upsert_video(
                self.conn,
                vid,
                channel_id,
                f"t{i}",
                self.now.isoformat(),
                short,
                100,
                "test",
            )

    def test_pool_split_and_never_watched(self):
        old = (self.now - timedelta(days=200)).isoformat()
        recent = (self.now - timedelta(days=1)).isoformat()
        self._add("UCaaaaaaaaaaaaaaaaaaaaaa", last_watched=old)  # pool A (stale)
        self._add("UCbbbbbbbbbbbbbbbbbbbbbb")  # pool A (never)
        self._add("UCcccccccccccccccccccccc", last_watched=recent)  # pool B
        self._add("UCdddddddddddddddddddddd", last_watched=recent)  # pool B

        sel = select.select(self.conn, self.cfg, self.now)
        self.assertEqual(sel.pool_a_available, 10)
        self.assertEqual(sel.pool_b_available, 10)
        self.assertEqual(sel.pool_a_used, 2)
        self.assertTrue(any("pool A short" in w for w in sel.warnings))
        # 4 channels x max 1 per channel = 4 items; bucket cap must not interfere.
        self.assertEqual(len(sel.items), 4)
        self.assertEqual(len({p.channel_id for p in sel.items}), 4)  # 1 per channel

    def test_watched_and_shorts_excluded(self):
        self._add("UCaaaaaaaaaaaaaaaaaaaaaa", n=3)
        self._add("UCbbbbbbbbbbbbbbbbbbbbbb", n=3, short=1)
        rows = self.conn.execute("SELECT video_id FROM videos").fetchall()
        db.add_watched(self.conn, rows[0]["video_id"], None, "test")
        sel = select.select(self.conn, self.cfg, self.now)
        picked = {p.video_id for p in sel.items}
        self.assertNotIn(rows[0]["video_id"], picked)
        self.assertTrue(all("bbbbbb" not in v for v in picked))

    def test_dismissed_video_is_never_selected(self):
        self._add("UCaaaaaaaaaaaaaaaaaaaaaa", n=3)
        victim = self.conn.execute("SELECT video_id FROM videos").fetchone()["video_id"]
        self.conn.execute(
            "INSERT INTO dismissed (video_id, reason, ts) VALUES (?, 'test', '2026-11-29')",
            (victim,),
        )
        sel = select.select(self.conn, self.cfg, self.now, target=3)
        self.assertNotIn(victim, {p.video_id for p in sel.items})

    def test_unassigned_bucket_does_not_throttle(self):
        for suffix in ("a", "b", "c", "d", "e"):
            self._add(f"UC{suffix * 22}", n=2)
        sel = select.select(self.conn, self.cfg, self.now)
        self.assertEqual(len(sel.items), 5)  # 1 per channel, bucket cap must not apply
        self.assertTrue(all(p.bucket == "unassigned" for p in sel.items))

    def test_bucket_cap_applies_to_real_buckets(self):
        for suffix in ("a", "b", "c", "d", "e"):
            self._add(f"UC{suffix * 22}", bucket="tech", n=2)
        sel = select.select(self.conn, self.cfg, self.now)
        self.assertEqual(len(sel.items), self.cfg.max_per_bucket)

    def test_verify_passes_and_catches_violation(self):
        from freshfeed import cli

        for s in "abcde":
            self._add(f"UC{s * 22}", n=2)
        sel = select.select(self.conn, self.cfg, self.now, target=5)
        select.mark_served(self.conn, sel.items, "2026-11-29")
        # verify() now also checks V5-V9. This Phase-1 flow has no discovery
        # rows (V5 is only defined once a bands run has happened) and must not
        # read the live FreeTube history.db, so zero the floor and point V9 at
        # an absent history file. The Phase-1 guarantees under test are the
        # same.
        self.cfg.bands.discovery_floor = 0
        results = cli.verify(
            self.conn, self.cfg, history_db_path="/nonexistent/history.db"
        )
        self.assertTrue(all(ok for _, ok, _ in results), results)

        db.add_watched(self.conn, sel.items[0].video_id, None, "test")
        results = cli.verify(
            self.conn, self.cfg, history_db_path="/nonexistent/history.db"
        )
        self.assertFalse(all(ok for _, ok, _ in results))

    def test_no_second_video_from_same_channel_same_day(self):
        self._add("UCaaaaaaaaaaaaaaaaaaaaaa", n=3)
        day = "2026-11-29"
        first = select.select(self.conn, self.cfg, self.now, target=1, day=day)
        self.assertEqual(len(first.items), 1)
        select.mark_served(self.conn, first.items, day)
        # Same day: the channel has already been served, so nothing more from it.
        second = select.select(self.conn, self.cfg, self.now, target=5, day=day)
        self.assertEqual(second.items, [])
        # Next day it is eligible again.
        third = select.select(self.conn, self.cfg, self.now, target=1, day="2026-11-30")
        self.assertEqual(len(third.items), 1)

    def test_served_day_is_complete_after_rerun(self):
        for s in "abcde":
            self._add(f"UC{s * 22}", n=3)
        day = "2026-11-29"
        first = select.select(self.conn, self.cfg, self.now, target=5)
        select.mark_served(self.conn, first.items, day)
        self.assertEqual(len(select.picks_for_day(self.conn, day)), 5)

        # A re-run with no remaining budget must add nothing and keep the page.
        second = select.select(self.conn, self.cfg, self.now, target=0)
        self.assertEqual(second.items, [])
        self.assertEqual(len(select.picks_for_day(self.conn, day)), 5)
        self.assertTrue(
            all(p.pool in ("A", "B") for p in select.picks_for_day(self.conn, day))
        )

    def test_mark_served_is_idempotent(self):
        self._add("UCaaaaaaaaaaaaaaaaaaaaaa", n=3)
        sel = select.select(self.conn, self.cfg, self.now, target=1)
        self.assertEqual(len(sel.items), 1)
        first = sel.items[0].video_id
        select.mark_served(self.conn, sel.items, "2026-11-29")
        again = select.select(self.conn, self.cfg, self.now, target=1, day="2026-11-29")
        self.assertEqual(again.items, [])  # same day, same channel: nothing
        self.assertNotIn(first, {p.video_id for p in again.items})
        nextday = select.select(
            self.conn, self.cfg, self.now, target=1, day="2026-11-30"
        )
        self.assertEqual(len(nextday.items), 1)  # next day it is eligible again


if __name__ == "__main__":
    unittest.main()
