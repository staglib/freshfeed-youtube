"""Acceptance tests for query quality (defect A) and throttling (defect B).

No network: the throttling tests use a stubbed fetcher and a mocked clock.
"""

import unittest
from unittest.mock import patch

from freshfeed import config, corpus, db, discover, queries

URL_AND_BOILERPLATE = {
    "how",
    "video",
    "new",
    "official",
    "com",
    "www",
    "https",
    "http",
    "fyp",
    "watch",
    "youtu",
    "youtube",
    "shorts",
    "full",
    "4k",
    "8k",
}


def _topics_corpus():
    docs = []
    for a, b in [
        ("alpha", "beta"),
        ("gamma", "delta"),
        ("epsilon", "zeta"),
        ("eta", "theta"),
        ("iota", "kappa"),
        ("lambda", "mu"),
    ]:
        docs.append((f"{a} {b} guide", 1.0))
        docs.append((f"{a} {b} guide tutorial", 1.0))
        docs.append((f"{a} {b} guide basics", 1.0))
    return corpus.Corpus(docs)


class TestTokenizeFilters(unittest.TestCase):
    def test_stopwords_urls_numbers_short(self):
        toks = corpus.tokenize("how to video https www youtube com 4k 8k 12 345 ai")
        for t in toks:
            self.assertNotIn(t, corpus.STOPWORDS)
            self.assertGreaterEqual(len(t), 3)
            self.assertFalse(t.isdigit())

    def test_no_junk_in_generated_queries(self):
        docs = [
            ("machine learning tutorial", 1.0),
            ("machine learning advanced", 1.0),
            ("machine learning basics", 1.0),
            ("cooking pasta tutorial", 1.0),
            ("cooking pasta sauce", 1.0),
            ("cooking pasta dough", 1.0),
        ]
        pool = [
            "machine learning tutorial https www youtube com",
            "cooking pasta tutorial fyp watch new video",
        ]
        c = corpus.Corpus(docs)
        qs = queries.generate(c, pool, config.Config())
        self.assertTrue(qs)
        for q in qs:
            for term in q.query.split():
                self.assertNotIn(term, corpus.STOPWORDS)
                self.assertNotIn(term, URL_AND_BOILERPLATE)


class TestQuerySpecificity(unittest.TestCase):
    def test_depth_queries_multiword_or_below_ceiling(self):
        c = _topics_corpus()
        ceiling = max(6, (2 * c.N + 99) // 100)  # ceil(0.02 * N)
        for q in queries.depth_queries(c, 20):
            is_phrase = " " in q.query
            df = c.df[q.query]
            self.assertTrue(is_phrase or df <= ceiling, q.query)

    def test_probe_uses_distinct_phrases(self):
        c = _topics_corpus()
        depth = [q.query for q in queries.depth_queries(c, 20)]
        probes = queries.probe_queries(c, depth, ["US", "DE", "JP", "BR"])
        phrases = {q.query for q in probes}
        self.assertGreaterEqual(len(phrases), 2)

    def test_bridge_anchors_are_phrases(self):
        c = _topics_corpus()
        for a, b in queries.pick_anchor_pairs(c):
            self.assertIn(" ", a)
            self.assertIn(" ", b)


class TestThrottle(unittest.TestCase):
    def test_delay_applied(self):
        limiter = discover.YoutubeLimiter(1.2, 1.8, 10)
        sleeps = []
        with (
            patch("freshfeed.discover.time.sleep", side_effect=sleeps.append),
            patch("freshfeed.discover.random.uniform", return_value=0.9),
        ):
            limiter.call("search", lambda: {"ok": True})
        self.assertEqual(sleeps, [1.2 + 0.9])

    def test_backoff_sequence_and_abort(self):
        limiter = discover.YoutubeLimiter(0.0, 0.0, 10)
        sleeps = []

        def mk():
            raise discover._BlockedResponse()

        with patch("freshfeed.discover.time.sleep", side_effect=sleeps.append):
            with self.assertRaises(discover.Blocked) as cm:
                limiter.call("search", mk)
        self.assertEqual(cm.exception.source, "search")
        self.assertTrue(limiter.blocked)
        self.assertEqual(sleeps, [0.0, 5, 15, 45])  # jitter delay + 5/15/45

    def test_budget_stops_at_n(self):
        limiter = discover.YoutubeLimiter(0.0, 0.0, 3)
        with patch("freshfeed.discover.time.sleep"):
            for _ in range(3):
                limiter.call("search", lambda: {"ok": True})
            with self.assertRaises(discover.BudgetExhausted) as cm:
                limiter.call("search", lambda: {"ok": True})
        self.assertEqual(cm.exception.source, "search")
        self.assertEqual(limiter.used, 3)


class TestDailyBudget(unittest.TestCase):
    def test_spend_until_cap(self):
        state = {"n": 0}
        b = discover.DailyBudget(
            lambda: state["n"], lambda: state.__setitem__("n", state["n"] + 1), 3
        )
        self.assertEqual(b.used(), 0)
        self.assertEqual(b.left(), 3)
        self.assertTrue(b.spend())
        self.assertTrue(b.spend())
        self.assertTrue(b.spend())
        self.assertEqual(b.used(), 3)
        self.assertEqual(b.left(), 0)
        self.assertFalse(b.spend())  # cap reached
        self.assertEqual(state["n"], 3)  # never over-bumped

    def test_limiter_respects_daily_cap(self):
        state = {"n": 2}
        daily = discover.DailyBudget(
            lambda: state["n"], lambda: state.__setitem__("n", state["n"] + 1), 3
        )
        limiter = discover.YoutubeLimiter(0.0, 0.0, 10, daily=daily)
        with patch("freshfeed.discover.time.sleep"):
            limiter.call("search", lambda: {"ok": True})  # spends to 3
            with self.assertRaises(discover.DailyBudgetExhausted):
                limiter.call("search", lambda: {"ok": True})
        self.assertEqual(state["n"], 3)

    def test_limiter_without_daily_unaffected(self):
        limiter = discover.YoutubeLimiter(0.0, 0.0, 10)
        with patch("freshfeed.discover.time.sleep"):
            self.assertEqual(limiter.call("search", lambda: {"ok": 1}), {"ok": 1})


class TestDailyLedger(unittest.TestCase):
    def test_requests_today_roundtrip(self):
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db.init(conn)
        self.assertEqual(db.requests_today(conn, "2026-11-29"), 0)
        self.assertEqual(db.bump_request(conn, "2026-11-29"), 1)
        self.assertEqual(db.bump_request(conn, "2026-11-29"), 2)
        self.assertEqual(db.requests_today(conn, "2026-11-29"), 2)
        # A different local day has its own ledger.
        self.assertEqual(db.requests_today(conn, "2026-11-30"), 0)


if __name__ == "__main__":
    unittest.main()
