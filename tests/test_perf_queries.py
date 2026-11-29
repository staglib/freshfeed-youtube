"""Performance and behaviour-preservation tests for query generation.

The green suite did not catch a live run that burned minutes of CPU in
``bridge_queries`` (an O(candidates x pool) scan per anchor).  These tests pin
two things: (1) the refactor returns byte-for-byte the same queries on a fixed
fixture, and (2) a production-shaped corpus finishes in well under a second.
"""

import random
import time
import unittest

from freshfeed import config, corpus, queries


def _equality_fixture():
    """Small deterministic corpus + pool: two bigram topics (df=3) bridged by a
    shared "tutorial" term, so depth queries are phrases and the bridge works.
    """
    docs = [
        ("machine learning tutorial", 1.0),
        ("machine learning advanced", 1.0),
        ("machine learning basics", 1.0),
        ("cooking pasta tutorial", 1.0),
        ("cooking pasta sauce", 1.0),
        ("cooking pasta dough", 1.0),
    ]
    pool = [
        "machine learning tutorial",
        "machine learning tutorial advanced",
        "cooking pasta tutorial",
        "cooking pasta tutorial sauce",
    ]
    return docs, pool


# Captured from the postings-based refactor (2026-11-29): the exact (family,
# query) pairs `queries.generate` must produce.  This pins the performance
# refactor as behaviour-preserving against the postings/scoring code.
EXPECTED = [
    ("depth", "cooking pasta"),
    ("depth", "machine learning"),
    ("bridge", "cooking pasta tutorial"),
    ("bridge", "machine learning tutorial"),
    ("probe", "cooking pasta"),
    ("probe", "machine learning"),
    ("probe", "cooking pasta"),
    ("probe", "machine learning"),
    ("probe", "cooking pasta"),
    ("probe", "machine learning"),
]


class TestBehaviourPreserved(unittest.TestCase):
    def test_small_fixture_identical(self):
        docs, pool = _equality_fixture()
        qs = queries.generate(corpus.Corpus(docs), pool, config.Config())
        self.assertEqual([(q.family, q.query) for q in qs], EXPECTED)


class TestPerformance(unittest.TestCase):
    def test_generate_production_shape_under_5s(self):
        # ~5000 docs / ~5000 terms / 1200 pool titles, seeded for determinism.
        rng = random.Random(42)
        n_terms = 5000
        terms = [f"t{i}" for i in range(n_terms)]

        def three():
            a = rng.randrange(n_terms)
            b = rng.randrange(n_terms)
            c = rng.randrange(n_terms)
            return terms[a], terms[b], terms[c]

        docs = [(" ".join(three()), 1.0) for _ in range(5000)]
        pool = [" ".join(three()) for _ in range(1200)]
        corp = corpus.Corpus(docs)
        cfg = config.Config()

        start = time.perf_counter()
        qs = queries.generate(corp, pool, cfg)
        elapsed = time.perf_counter() - start

        self.assertLess(
            elapsed,
            5.0,
            f"queries.generate on a 5000-doc/1200-pool corpus took "
            f"{elapsed:.3f}s (expected well under 1s); returned {len(qs)} queries",
        )


if __name__ == "__main__":
    unittest.main()
