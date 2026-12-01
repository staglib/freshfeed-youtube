"""Phase 2 tests: corpus, band ledger, query generation, and migration.

Groups 1-11 of the proposal's test plan plus migration idempotency, plus the
search-history and FreeTube-cache readers added in S1/S2.  No network, no
writes outside ``tmp``/in-memory databases.
"""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from freshfeed import bands, cli, config, corpus, db, queries, takeout, freetube

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
DAY = "2026-11-29"

PHASE1_SCHEMA = """
CREATE TABLE channels (
  channel_id TEXT PRIMARY KEY, name TEXT, origin TEXT, watch_count INTEGER,
  last_watched_at TEXT, bucket TEXT, subscribed INTEGER DEFAULT 0,
  last_polled TEXT, active INTEGER DEFAULT 1, added_at TEXT NOT NULL
);
CREATE TABLE videos (
  video_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL, title TEXT NOT NULL,
  published_at TEXT, is_short INTEGER DEFAULT 0, views INTEGER, source TEXT,
  bucket TEXT, content_fp TEXT, first_seen TEXT NOT NULL, served_on TEXT,
  served_pool TEXT, dismissed INTEGER DEFAULT 0
);
CREATE TABLE watched (video_id TEXT PRIMARY KEY, watched_at TEXT, origin TEXT);
CREATE TABLE rules (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE dismissed (video_id TEXT PRIMARY KEY, reason TEXT, ts TEXT NOT NULL);
CREATE TABLE runs (ts TEXT NOT NULL, source TEXT NOT NULL, fetched INTEGER,
  kept INTEGER, error TEXT);
"""


class _DummyCorpus:
    def affinity(self, title):
        return 0.0


def _iso(days_ago: int) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def _vid(i: int) -> str:
    return f"v{i:010d}"


def _cid(i: int) -> str:
    return f"UC{i:022d}"


def make_cfg(target=50, **bands_kw):
    b = config.BandsConfig(**bands_kw)
    return config.Config(
        target_items=target, max_age_days=30, lookback_days=90, bands=b
    )


def add_channel(conn, cid, last_watched=None, name=None):
    db.upsert_channel(
        conn,
        cid,
        name=name or cid,
        origin="test",
        last_watched_at=last_watched,
        active=1,
    )


def add_video(
    conn,
    vid,
    cid,
    title="t",
    published=None,
    source="rss",
    bucket=None,
    bucket_kind=None,
    affinity=None,
    first_seen=None,
):
    db.upsert_video(
        conn,
        vid,
        cid,
        title,
        published,
        0,
        100,
        source,
        bucket,
        bucket_kind=bucket_kind,
    )
    if affinity is not None:
        conn.execute("UPDATE videos SET affinity=? WHERE video_id=?", (affinity, vid))
    if first_seen is not None:
        conn.execute(
            "UPDATE videos SET first_seen=? WHERE video_id=?", (first_seen, vid)
        )


def new_conn():
    conn = db.connect(":memory:")
    db.init(conn)
    return conn


class TestThresholds(unittest.TestCase):
    def test_percentiles_and_clamps(self):
        thr = corpus.thresholds([0.5] * 20)
        self.assertEqual(thr.depth_min, 0.50)
        self.assertEqual(thr.novel_max, 0.25)  # q10 = 0.5, clamped to upper
        self.assertFalse(thr.weak_supply)  # 20 candidates, not pinned low

    def test_weak_supply_small_and_pinned(self):
        thr = corpus.thresholds([0.01, 0.02, 0.03])
        self.assertTrue(thr.weak_supply)  # < 20 candidates
        self.assertEqual(thr.depth_min, 0.20)
        # 25 candidates but depth_min pinned at the lower clamp
        thr2 = corpus.thresholds([0.1] * 25)
        self.assertEqual(thr2.depth_min, 0.20)
        self.assertTrue(thr2.weak_supply)

    def test_empty_candidates(self):
        thr = corpus.thresholds([])
        self.assertTrue(thr.weak_supply)
        self.assertEqual(thr.depth_min, 0.20)
        self.assertEqual(thr.novel_max, 0.05)


class TestCorpus(unittest.TestCase):
    def test_affinity_self_high_and_unrelated_zero(self):
        c = corpus.Corpus(
            [
                ("machine learning tutorial", 1.0),
                ("machine learning guide", 1.0),
                ("deep learning tutorial", 1.0),
            ]
        )
        self.assertGreater(c.affinity("machine learning tutorial"), 0.0)
        self.assertEqual(c.affinity("zzzz qqqq"), 0.0)

    def test_df_filter_drops_singleton(self):
        c = corpus.Corpus([("alpha beta gamma", 1.0), ("delta beta gamma", 1.0)])
        self.assertNotIn("alpha", c.vocab)  # df = 1 < 2
        self.assertIn("beta", c.vocab)  # df = 2

    def test_keyphrases_respect_min_count(self):
        c = corpus.Corpus(
            [
                ("alpha beta gamma", 1.0),
                ("alpha beta delta", 1.0),
                ("alpha gamma delta", 1.0),
                ("beta gamma delta", 1.0),
            ]
        )
        # each term appears in 3 docs -> df=3; the specificity floor is 3.
        for term, count, _ in c.keyphrases():
            self.assertGreaterEqual(c.df[term], 3.0)

    def test_cache_roundtrip(self):
        c = corpus.Corpus(
            [("machine learning tutorial", 1.0), ("machine learning guide", 1.0)]
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feed.db.corpus.json"
            c.save(path)
            c2 = corpus.Corpus.load(path)
            self.assertIsNotNone(c2)
            self.assertEqual(c2.N, 2)
            self.assertEqual(c2.vocab, c.vocab)
            self.assertEqual(
                c2.affinity("machine learning tutorial"),
                c.affinity("machine learning tutorial"),
            )


class TestAllocate(unittest.TestCase):
    T = 50
    CFG = (30, 12, 8)
    CEIL = 12

    def test_invariants(self):
        for supply in [
            (100, 40, 20),
            (100, 50, 10),
            (60, 4, 1),
            (33, 4, 13),
            (12, 5, 3),
            (0, 40, 40),
            (1, 1, 1),
            (200, 200, 200),
        ]:
            q, short = bands.allocate(self.T, self.CFG, supply, self.CEIL)
            for i in range(3):
                self.assertLessEqual(q[i], supply[i], supply)
            self.assertLessEqual(q[2], self.CEIL, supply)
            self.assertEqual(sum(q) + short, self.T, supply)
            self.assertLessEqual(sum(q), self.T, supply)

    def test_exact_examples(self):
        cases = [
            ((100, 40, 20), (30, 12, 8), 0),
            ((100, 50, 10), (30, 12, 8), 0),
            ((60, 4, 1), (45, 4, 1), 0),
            ((33, 4, 13), (33, 4, 12), 1),
            ((12, 5, 3), (12, 5, 3), 30),
            ((0, 40, 40), (0, 40, 10), 0),
        ]
        for supply, expected_q, expected_short in cases:
            q, short = bands.allocate(self.T, self.CFG, supply, self.CEIL)
            self.assertEqual(q, expected_q, f"supply={supply}")
            self.assertEqual(short, expected_short, f"supply={supply}")


class TestClassify(unittest.TestCase):
    def test_disabled_novel_folds_to_adjacent(self):
        thr = corpus.Thresholds(depth_min=0.5, novel_max=0.1, weak_supply=False)
        self.assertEqual(bands.classify(0.0, "bridge", thr, False), "adjacent")
        self.assertEqual(bands.classify(0.0, "pinned", thr, False), "adjacent")
        self.assertEqual(bands.classify(0.9, "bridge", thr, False), "depth")

    def test_enabled_novel_requires_provenance(self):
        thr = corpus.Thresholds(depth_min=0.5, novel_max=0.1, weak_supply=False)
        self.assertEqual(bands.classify(0.0, "bridge", thr, True), "novel")
        self.assertEqual(bands.classify(0.0, "related", thr, True), "novel")
        self.assertEqual(bands.classify(0.0, "pinned", thr, True), "adjacent")
        self.assertEqual(bands.classify(0.0, "rss", thr, True), "adjacent")
        self.assertEqual(bands.classify(0.9, "bridge", thr, True), "depth")

    def test_effective_split(self):
        b = config.BandsConfig(novel_enabled=False)
        self.assertEqual(bands.effective_split(b, 50), (30, 20, 0))
        b2 = config.BandsConfig(novel_enabled=True)
        self.assertEqual(bands.effective_split(b2, 50), (30, 12, 8))


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.conn = new_conn()

    def tearDown(self):
        self.conn.close()

    def _fill(
        self, n, published=1, affinity=1.0, start=0, bucket=None, bucket_kind=None
    ):
        ids = []
        for i in range(start, start + n):
            cid = _cid(i)
            add_channel(self.conn, cid)
            vid = _vid(i)
            add_video(
                self.conn,
                vid,
                cid,
                published=_iso(published),
                affinity=affinity,
                bucket=bucket,
                bucket_kind=bucket_kind,
            )
            ids.append(vid)
        return ids

    def test_pool_a_interaction_thin(self):
        # 12 never-watched (pool A) + 38 recently-watched (pool B) = 50 channels.
        recent = _iso(1)
        for i in range(12):
            add_channel(self.conn, _cid(i))
            add_video(self.conn, _vid(i), _cid(i), published=_iso(1), affinity=1.0)
        for i in range(12, 50):
            add_channel(self.conn, _cid(i), last_watched=recent)
            add_video(self.conn, _vid(i), _cid(i), published=_iso(1), affinity=1.0)
        cfg = make_cfg(target=50, discovery_floor=0)
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(len(sel.items), 50)
        self.assertEqual(sel.pool_a_used, 12)
        self.assertTrue(any("pool A short" in w for w in sel.warnings))

    def test_band_disabled_low_affinity_pinned_is_adjacent(self):
        # novel disabled -> split (30,20,0); low-affinity pinned rows go adjacent.
        self._fill(40, affinity=1.0)  # depth
        discovery = []
        for i in range(40, 60):
            cid = _cid(i)
            add_channel(self.conn, cid)
            add_video(
                self.conn,
                _vid(i),
                cid,
                published=_iso(1),
                affinity=0.0,
                source="discover",
                bucket=f"pin:{i}",
                bucket_kind="pinned",
            )
            discovery.append(_vid(i))
        cfg = make_cfg(target=50, novel_enabled=False, discovery_floor=0)
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(sel.quota, {"depth": 30, "adjacent": 20, "novel": 0})
        self.assertEqual(len(sel.items), 50)
        self.assertFalse(any(b == "novel" for b in sel.bands.values()))
        # low-affinity pinned rows are admitted as adjacent, not dropped
        self.assertTrue(set(discovery) <= {p.video_id for p in sel.items})

    def test_discovery_floor_beats_newer_rss(self):
        # rev-1 regression: discovery rows older than every RSS row still served.
        rss = self._fill(50, published=1, affinity=1.0, start=0)
        discovery = []
        for i in range(100, 110):
            cid = _cid(i)
            add_channel(self.conn, cid)
            vid = _vid(i)
            add_video(
                self.conn,
                vid,
                cid,
                published=_iso(10),
                affinity=0.0,
                source="discover",
                bucket=f"pin:{i}",
                bucket_kind="pinned",
            )
            discovery.append(vid)
        cfg = make_cfg(target=50, discovery_floor=10)
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(len(sel.items), 50)
        served = {p.video_id for p in sel.items}
        self.assertTrue(set(discovery) <= served)
        # and the floor did not crowd out the list beyond the target
        self.assertEqual(len(served), 50)

    def test_novel_heavy_floor_capped(self):
        # rev-2 regression: a novel-heavy floor yields exactly 50, at most
        # q[novel] novel items, and reports the partial floor.
        self._fill(50, published=1, affinity=1.0)  # depth
        for i in range(100, 110):
            cid = _cid(i)
            add_channel(self.conn, cid)
            add_video(
                self.conn,
                _vid(i),
                cid,
                published=_iso(1),
                affinity=0.0,
                source="discover",
                bucket=f"bridge:{i}",
                bucket_kind="bridge",
            )
        cfg = make_cfg(target=50, novel_enabled=True, discovery_floor=10)
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(len(sel.items), 50)
        novel_served = sum(1 for b in sel.bands.values() if b == "novel")
        self.assertLessEqual(novel_served, sel.quota["novel"])
        self.assertGreater(sel.floor_partial, 0)

    def test_determinism(self):
        self._fill(60, affinity=1.0)
        for i in range(200, 210):
            cid = _cid(i)
            add_channel(self.conn, cid)
            add_video(
                self.conn,
                _vid(i),
                cid,
                published=_iso(3),
                affinity=0.0,
                source="discover",
                bucket=f"pin:{i}",
                bucket_kind="pinned",
            )
        cfg = make_cfg(target=50, discovery_floor=10)
        a = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        b = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual([p.video_id for p in a.items], [p.video_id for p in b.items])

    def test_first_seen_rows_admitted(self):
        # A discovery row with no published_at is admitted on first_seen.
        self._fill(40, affinity=1.0)
        for i in range(300, 306):
            cid = _cid(i)
            add_channel(self.conn, cid)
            add_video(
                self.conn,
                _vid(i),
                cid,
                published=None,
                first_seen=_iso(1),
                affinity=0.0,
                source="discover",
                bucket=f"pin:{i}",
                bucket_kind="pinned",
            )
        cfg = make_cfg(target=50, discovery_floor=6)
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertGreaterEqual(len(sel.items), 40)


class TestPerQueryCap(unittest.TestCase):
    def test_cap_floor_and_denominator(self):
        # Below a full day's target the cap never binds (empty/partial window).
        self.assertEqual(bands.per_query_cap(0, 0.35, 50), 50)
        self.assertEqual(bands.per_query_cap(49, 0.35, 50), 50)
        # At/above a full day the denominator is the actually-served count.
        self.assertEqual(bands.per_query_cap(100, 0.35, 50), 35)

    def test_floor_met_on_empty_window(self):
        # Regression: a cleared DB (served_7d = 0) must not cap the floor at
        # one item per bucket.  Eight legacy buckets still fill a floor of 10.
        conn = new_conn()
        try:
            for i in range(40):
                add_channel(conn, _cid(i))
                add_video(conn, _vid(i), _cid(i), published=_iso(1), affinity=1.0)
            discovery = []
            for b in range(8):
                for k in range(3):
                    i = 100 + b * 10 + k
                    cid = _cid(i)
                    add_channel(conn, cid)
                    add_video(
                        conn,
                        _vid(i),
                        cid,
                        published=_iso(1),
                        affinity=0.0,
                        source="discover",
                        bucket=f"legacy:{b}",
                        bucket_kind=None,
                    )
                    discovery.append(_vid(i))
            cfg = make_cfg(target=50, discovery_floor=10)
            sel = bands.select(conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
            self.assertEqual(sel.floor_partial, 0)
            served = {p.video_id for p in sel.items}
            self.assertGreaterEqual(len(served & set(discovery)), 10)
        finally:
            conn.close()

    def test_null_bucket_exempt_and_distinct_buckets(self):
        conn = new_conn()
        try:
            # Pre-serve 6 "depth:a" + 6 "depth:b" within the 7-day window:
            # served_7d = 12, target = 10, cap = int(0.35*12) = 4.
            for i, bkt in enumerate(["depth:a"] * 6 + ["depth:b"] * 6):
                cid = _cid(1000 + i)
                add_channel(conn, cid)
                add_video(conn, _vid(1000 + i), cid, published=_iso(2), bucket=bkt)
                conn.execute(
                    "UPDATE videos SET served_on=? WHERE video_id=?",
                    (_iso(2)[:10], _vid(1000 + i)),
                )
            # New candidates: capped buckets + an under-cap bucket + NULL RSS.
            new_a = []
            for i in range(3):
                cid = _cid(2000 + i)
                add_channel(conn, cid)
                add_video(
                    conn,
                    _vid(2000 + i),
                    cid,
                    published=_iso(1),
                    affinity=0.0,
                    source="discover",
                    bucket="depth:a",
                    bucket_kind="depth",
                )
                new_a.append(_vid(2000 + i))
            new_b = []
            for i in range(3, 6):
                cid = _cid(2000 + i)
                add_channel(conn, cid)
                add_video(
                    conn,
                    _vid(2000 + i),
                    cid,
                    published=_iso(1),
                    affinity=0.0,
                    source="discover",
                    bucket="depth:b",
                    bucket_kind="depth",
                )
                new_b.append(_vid(2000 + i))
            new_c = []
            for i in range(6, 9):
                cid = _cid(2000 + i)
                add_channel(conn, cid)
                add_video(
                    conn,
                    _vid(2000 + i),
                    cid,
                    published=_iso(1),
                    affinity=0.0,
                    source="discover",
                    bucket="depth:c",
                    bucket_kind="depth",
                )
                new_c.append(_vid(2000 + i))
            rss_ids = []
            for i in range(20):
                cid = _cid(3000 + i)
                add_channel(conn, cid)
                add_video(conn, _vid(3000 + i), cid, published=_iso(1), affinity=0.0)
                rss_ids.append(_vid(3000 + i))
            cfg = make_cfg(target=10, discovery_floor=0, per_query_week_cap=0.35)
            sel = bands.select(conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
            served = {p.video_id for p in sel.items}
            # depth:a and depth:b are already at/over the cap -> no new rows.
            self.assertFalse(served & set(new_a))
            self.assertFalse(served & set(new_b))
            # depth:c is under the cap -> its rows are served.
            self.assertTrue(set(new_c) <= served)
            # NULL-bucket RSS rows are exempt and fill the list.
            self.assertTrue(served & set(rss_ids))
        finally:
            conn.close()


class TestQueryGeneration(unittest.TestCase):
    def _rich_corpus(self):
        # Eight bigram topics (df=3 each) plus a shared "guide" (df=24) that is
        # too common to be a keyphrase (df > max(6, 0.02*N)) but is a valid
        # bridge term.  Depth queries are the bigram phrases; unigrams are
        # suppressed as their components.
        topics = [
            ("alpha", "beta"),
            ("gamma", "delta"),
            ("epsilon", "zeta"),
            ("eta", "theta"),
            ("iota", "kappa"),
            ("lambda", "mu"),
            ("nu", "xi"),
            ("omicron", "pi"),
        ]
        docs = []
        for a, b in topics:
            docs.append((f"{a} {b} guide", 1.0))
            docs.append((f"{a} {b} guide tutorial", 1.0))
            docs.append((f"{a} {b} guide basics", 1.0))
        return corpus.Corpus(docs)

    def test_family_minimums_and_distinct_buckets(self):
        c = self._rich_corpus()
        pool = [
            "alpha beta guide",
            "gamma delta guide",
            "epsilon zeta guide",
            "eta theta guide",
            "iota kappa guide",
            "lambda mu guide",
        ]
        cfg = config.Config()  # default discover minimums 6/6/4, gl_pool 4
        qs = queries.generate(c, pool, cfg)
        families = {}
        for q in qs:
            families.setdefault(q.family, []).append(q)
        self.assertGreaterEqual(len(families.get("depth", [])), 6)
        self.assertGreaterEqual(len(families.get("bridge", [])), 6)
        self.assertGreaterEqual(len(families.get("probe", [])), 4)
        self.assertLessEqual(len(qs), 24)
        buckets = [q.bucket for q in qs]
        self.assertEqual(len(buckets), len(set(buckets)))
        for q in qs:
            self.assertTrue(q.explain())

    def test_bridge_intended_term(self):
        pool = ["alpha zebra", "beta zebra", "alpha gamma", "beta delta"]
        tt = [queries._terms_of(t) for t in pool]
        postings = queries._build_postings(tt)
        candidates = sorted({"alpha", "beta", "zebra", "gamma", "delta"})
        self.assertEqual(
            queries.bridge_term("alpha", "beta", postings, len(tt), candidates), "zebra"
        )

    def test_no_bridge_when_anchors_similar(self):
        docs = [
            ("a b c", 1.0),
            ("a b c", 1.0),
            ("x1 y1", 1.0),
            ("x2 y2", 1.0),
            ("x3 y3", 1.0),
            ("x4 y4", 1.0),
            ("x5 y5", 1.0),
            ("x6 y6", 1.0),
        ]
        c = corpus.Corpus(docs)
        # a, b, c and their bigrams all co-occur -> cosine 1.0 >= 0.35.
        self.assertEqual(queries.pick_anchor_pairs(c), [])


class TestSearchHistory(unittest.TestCase):
    def test_html_parsed(self):
        html = (
            '<div class="content-cell mdl-cell">Searched for '
            '<a href="https://www.youtube.com/results?search_query=hello+world">'
            "hello world</a><br>Nov 29, 2026, 2:49:17 PM EST<br></div>"
            '<div class="content-cell mdl-cell">Searched for '
            '<a href="https://www.youtube.com/results?search_query=cats">cats</a>'
            "<br>Nov 28, 2026, 1:00:00 PM EST<br></div>"
        )
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write(html)
            path = fh.name
        out = list(takeout.iter_searches(path))
        self.assertEqual([q for q, _ in out], ["hello world", "cats"])
        self.assertIsNotNone(out[0][1])


class TestSubscriptionCache(unittest.TestCase):
    """Retired: FreeTube cache ingestion removed 2026-11-30 (FreeTube uninstalled)."""

    def test_ingestion_path_is_gone(self):
        self.assertFalse(hasattr(freetube, "iter_subscription_cache"))
        self.assertFalse(hasattr(cli, "_ingest_freetube_cache"))


class TestMigrationIdempotency(unittest.TestCase):
    def test_phase1_copy_migrated_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feed.db"
            conn = sqlite3.connect(path)
            conn.executescript(PHASE1_SCHEMA)
            conn.commit()
            conn.close()

            conn = db.connect(path)
            db.init(conn)
            db.init(conn)  # second run must be a no-op
            vcols = {r["name"] for r in conn.execute("PRAGMA table_info(videos)")}
            for col in (
                "affinity",
                "band",
                "bucket_kind",
                "date_source",
                "served_pool",
            ):
                self.assertIn(col, vcols)
            tables = {
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("searches", tables)
            conn.close()


class TestConfigLoad(unittest.TestCase):
    def test_explicit_missing_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "absent.toml")
            with self.assertRaises(config.ConfigError):
                config.load(missing)

    def test_explicit_existing_honored_with_defaults_for_absent_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "cfg.toml"
            p.write_text("[general]\ntarget_items = 7\n")
            c = config.load(str(p))
            self.assertEqual(c.target_items, 7)
            self.assertEqual(c.bands.depth, 30)  # absent [bands] -> defaults
            self.assertEqual(c.bands.enabled, True)
            self.assertEqual(c.bands.discovery_floor, 10)

    def test_no_path_uses_default_and_generates(self):
        old = config.DEFAULT_CONFIG_PATH
        with tempfile.TemporaryDirectory() as tmp:
            config.DEFAULT_CONFIG_PATH = str(Path(tmp) / "freshfeed.toml")
            try:
                c = config.load(None)
                self.assertEqual(c.target_items, 12)
                self.assertTrue(Path(config.DEFAULT_CONFIG_PATH).exists())
            finally:
                config.DEFAULT_CONFIG_PATH = old

    def test_cli_missing_config_exits_2(self):
        from freshfeed import cli

        rc = cli.main(["--config", "/nonexistent/definitely-missing.toml", "stats"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()


class TestFillTargets(unittest.TestCase):
    """The query budget splitter (sign-off LOW: guard the division)."""

    def test_all_zero_minimums_do_not_divide_by_zero(self):
        from freshfeed import queries

        self.assertEqual(queries._fill_targets((0, 0, 0), 24), (0, 0, 0))

    def test_minimums_are_floors_not_caps(self):
        from freshfeed import queries

        self.assertEqual(queries._fill_targets((6, 6, 4), 24), (9, 9, 6))

    def test_minimums_above_budget_returned_unchanged(self):
        from freshfeed import queries

        self.assertEqual(queries._fill_targets((10, 10, 10), 24), (10, 10, 10))


class TestMaxPerChannel(unittest.TestCase):
    """The bands engine used to hard-cap one video per channel, ignoring the knob."""

    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_knob_is_honoured(self):
        for cid in ("UC1", "UC2"):
            add_channel(self.conn, cid)
            for i in range(3):
                add_video(
                    self.conn,
                    f"{cid}v{i}",
                    cid,
                    title=f"{cid} item {i}",
                    published=_iso(1),
                    affinity=1.0,
                )
        cfg = config.Config(
            target_items=4,
            max_per_channel=2,
            bands=config.BandsConfig(discovery_floor=0),
        )
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        per = {}
        for item in sel.items:
            per[item.channel_id] = per.get(item.channel_id, 0) + 1
        self.assertEqual(len(sel.items), 4)
        self.assertEqual(per, {"UC1": 2, "UC2": 2})

    def _channel_with_three(self, cid="UC1"):
        add_channel(self.conn, cid)
        for i in range(3):
            add_video(
                self.conn,
                f"{cid}v{i}",
                cid,
                title=f"{cid} item {i}",
                published=_iso(1),
                affinity=1.0,
            )

    def test_cap_is_honoured_across_top_up_rounds(self):
        """Round 1 served one; a top-up round may still take a second."""
        self._channel_with_three()
        self.conn.execute(
            "UPDATE videos SET served_on = ? WHERE video_id = 'UC1v0'", (DAY,)
        )
        self.conn.commit()
        cfg = config.Config(
            target_items=2,
            max_per_channel=2,
            bands=config.BandsConfig(discovery_floor=0),
        )
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(len(sel.items), 1)
        self.assertEqual(sel.items[0].channel_id, "UC1")

    def test_default_cap_still_blocks_a_second_round(self):
        self._channel_with_three()
        self.conn.execute(
            "UPDATE videos SET served_on = ? WHERE video_id = 'UC1v0'", (DAY,)
        )
        self.conn.commit()
        cfg = config.Config(
            target_items=2, bands=config.BandsConfig(discovery_floor=0)
        )
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(sel.items, [])

    def test_default_is_still_one(self):
        add_channel(self.conn, "UC1")
        for i in range(3):
            add_video(self.conn, f"UC1v{i}", "UC1", published=_iso(1), affinity=1.0)
        cfg = config.Config(target_items=3, bands=config.BandsConfig(discovery_floor=0))
        sel = bands.select(self.conn, cfg, _DummyCorpus(), now=NOW, day=DAY)
        self.assertEqual(len(sel.items), 1)


class TestVerifyTolerance(unittest.TestCase):
    """A deliberate stop must not be reported as a source failure.

    These call ``cli.verify`` itself. The previous version copied verify's SQL
    into the test body, so it could not fail when verify regressed
    (2026-12-01 audit).
    """

    def _source_errors(self, conn):
        rows = cli.verify(conn, make_cfg(), now=datetime.now(timezone.utc))
        return {name: (ok, detail) for name, ok, detail in rows}[
            "source errors in last 24h"
        ]

    def _run(self, conn, error, kind=None):
        conn.execute(
            "INSERT INTO runs (ts, source, fetched, kept, error, error_kind) "
            "VALUES (?,?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(), "discover", 1, 0, error, kind),
        )
        conn.commit()

    def test_budget_stop_is_not_a_source_error(self):
        conn = db.connect(":memory:")
        db.init(conn)
        try:
            self._run(conn, "daily request budget reached (250/250)", "budget")
            ok, detail = self._source_errors(conn)
            self.assertTrue(ok, detail)
        finally:
            conn.close()

    def test_a_real_failure_still_fails(self):
        conn = db.connect(":memory:")
        db.init(conn)
        try:
            self._run(conn, "3 buckets failed: linux:TimeoutError")
            ok, detail = self._source_errors(conn)
            self.assertFalse(ok, detail)
        finally:
            conn.close()

    def test_real_failure_beside_a_budget_stop_is_not_excused(self):
        """The masking case: ONE row that mentions both causes.

        This is the shape the old writer produced by joining every cause into a
        single string. A text filter on "budget" excused the whole row, real
        failure included, so this test fails if verify goes back to matching
        text.
        """
        conn = db.connect(":memory:")
        db.init(conn)
        try:
            self._run(
                conn,
                "2 buckets failed: linux:TimeoutError, daily request budget "
                "reached (250/250)",
            )
            ok, detail = self._source_errors(conn)
            self.assertFalse(ok, detail)
        finally:
            conn.close()


class TestBudgetSplit(unittest.TestCase):
    def test_split_is_case_insensitive_on_the_real_exception_names(self):
        real, stops = cli._split_budget_stops(
            ["linux:DailyBudgetExhausted", "games:BudgetExhausted", "x:TimeoutError"]
        )
        self.assertEqual(real, ["x:TimeoutError"])
        self.assertEqual(len(stops), 2)

    def test_split_separates_stops_from_failures(self):
        real, stops = cli._split_budget_stops(
            [
                "linux:TimeoutError",
                "daily request budget reached (250/250)",
                "games: request budget reached",
            ]
        )
        self.assertEqual(real, ["linux:TimeoutError"])
        self.assertEqual(len(stops), 2)


class TestRoundTrail(unittest.TestCase):
    """A round must survive the connection that wrote it.

    set_rule does not commit, so the last round of a run used to be rolled back
    on close and the audit trail never existed (2026-12-01 review).
    """

    def test_round_is_persisted(self):
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/feed.db"
            conn = db.connect(path)
            db.init(conn)
            cli._record_round(
                conn, "2026-12-01", gap=7, picked=7, before=43, dropped=3,
                blocked=True,
            )
            conn.close()

            reopened = db.connect(path)
            db.init(reopened)
            trail = json.loads(db.get_rule(reopened, "rounds:2026-12-01", "[]"))
            reopened.close()

        self.assertEqual(len(trail), 1)
        self.assertEqual(trail[0]["dropped"], 3)
        self.assertEqual(trail[0]["gap"], 7)
        self.assertTrue(trail[0]["blocked"])
