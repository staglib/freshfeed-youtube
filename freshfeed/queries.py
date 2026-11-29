"""Queries: generate depth / bridge / probe search queries from the corpus.

Three deterministic families, each writing a distinct ``videos.bucket`` string
(``"<family>:<slug>"``) so the 7-day concentration check can see a single query
flooding.  Every query is explainable in one line.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .config import Config
from .corpus import Corpus, tokenize

# YouTube search filter params (protobuf, verified).  Date filters live in
# discover.DATE_PARAMS; these two are the "last hour" and "long-form" filters.
LAST_HOUR_PARAMS = "EgIIAQ=="
LONGFORM_PARAMS = "EgIYAg=="


@dataclass
class Query:
    family: str
    query: str
    bucket: str
    bucket_kind: str
    source_terms: list[str]
    corpus_count: int
    date_range: str | None
    params: str | None
    gl: str | None
    hl: str | None
    filter: str

    def explain(self) -> str:
        terms = "+".join(self.source_terms) or "-"
        return (
            f"{self.family:<7} terms={terms} count={self.corpus_count} "
            f"filter={self.filter} gl={self.gl or '-'} "
            f"params={self.params or self.date_range or '-'} "
            f'query="{self.query}" bucket={self.bucket}'
        )


def _slug(term: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", term.lower()).strip("_") or "term"


def depth_queries(corpus: Corpus, n: int, date_range: str = "week") -> list[Query]:
    """Top TF-IDF keyphrases used verbatim."""
    out: list[Query] = []
    for term, count, _score in corpus.keyphrases(min_count=2.0):
        if len(out) >= n:
            break
        out.append(
            Query(
                family="depth",
                query=term,
                bucket=f"depth:{_slug(term)}",
                bucket_kind="depth",
                source_terms=[term],
                corpus_count=count,
                date_range=date_range,
                params=None,
                gl=None,
                hl=None,
                filter=f"last {date_range}, videos, medium/long",
            )
        )
    return out


def _terms_of(title: str) -> set[str]:
    return set(tokenize(title))


def pmi(a: str, b: str, title_terms: list[set[str]]) -> float:
    """Pointwise mutual information over a pool of tokenised titles."""
    n = len(title_terms)
    if n == 0:
        return 0.0
    ca = sum(1 for ts in title_terms if a in ts)
    cb = sum(1 for ts in title_terms if b in ts)
    cab = sum(1 for ts in title_terms if a in ts and b in ts)
    if ca == 0 or cb == 0 or cab == 0:
        return float("-inf")
    return math.log((cab / n) / ((ca / n) * (cb / n)))


def bridge_term(
    anchor_a: str, anchor_c: str, title_terms: list[set[str]], candidates: list[str]
) -> str | None:
    """``argmax_b min(PMI(b,a), PMI(b,c))`` over candidate bridge terms."""
    best: str | None = None
    best_score = float("-inf")
    for b in candidates:
        score = min(pmi(b, anchor_a, title_terms), pmi(b, anchor_c, title_terms))
        if score > best_score:
            best_score = score
            best = b
    return best


def pick_anchor_pairs(
    corpus: Corpus, max_cos: float = 0.35, n_pairs: int = 3, limit: int = 30
) -> list[tuple[str, str]]:
    """Most-dissimilar keyphrase pairs whose term-cosine is below ``max_cos``."""
    kp = [t for t, _, _ in corpus.keyphrases(min_count=2.0, limit=limit)]
    scored: list[tuple[float, str, str]] = []
    for i in range(len(kp)):
        for j in range(i + 1, len(kp)):
            a, c = kp[i], kp[j]
            cos = corpus.term_cosine(a, c)
            if cos < max_cos:
                scored.append((cos, a, c))
    scored.sort(key=lambda x: (x[0], x[1], x[2]))
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    for _cos, a, c in scored:
        if len(pairs) >= n_pairs:
            break
        if a in used or c in used:
            continue
        pairs.append((a, c))
        used.add(a)
        used.add(c)
    return pairs


def bridge_queries(
    corpus: Corpus, pool_titles: list[str], n: int, date_range: str = "month"
) -> list[Query]:
    title_terms = [_terms_of(t) for t in pool_titles]
    words: set[str] = set()
    for ts in title_terms:
        words.update(ts)
    candidates = sorted(words)
    out: list[Query] = []
    for a, c in pick_anchor_pairs(corpus):
        if len(out) >= n:
            break
        b = bridge_term(a, c, title_terms, candidates)
        if b is None:
            continue
        for anchor in (a, c):
            query = f"{anchor} {b}"
            out.append(
                Query(
                    family="bridge",
                    query=query,
                    bucket=f"bridge:{_slug(query)}",
                    bucket_kind="bridge",
                    source_terms=[anchor, b],
                    corpus_count=int(corpus.df.get(anchor, 0)),
                    date_range=date_range,
                    params=None,
                    gl=None,
                    hl=None,
                    filter=f"last {date_range}, PMI bridge",
                )
            )
            if len(out) >= n:
                break
    return out[:n]


def probe_queries(
    corpus: Corpus,
    depth_phrase: str,
    gl_pool: list[str],
    date_range: str = "week",
    n: int | None = None,
) -> list[Query]:
    count = int(corpus.df.get(depth_phrase, 0))
    slug = _slug(depth_phrase)
    out: list[Query] = [
        Query(
            family="probe",
            query=depth_phrase,
            bucket=f"probe:{slug}_hour",
            bucket_kind="probe",
            source_terms=[depth_phrase],
            corpus_count=count,
            date_range=None,
            params=LAST_HOUR_PARAMS,
            gl=None,
            hl=None,
            filter="last hour",
        ),
        Query(
            family="probe",
            query=depth_phrase,
            bucket=f"probe:{slug}_long",
            bucket_kind="probe",
            source_terms=[depth_phrase],
            corpus_count=count,
            date_range=None,
            params=LONGFORM_PARAMS,
            gl=None,
            hl=None,
            filter="long-form",
        ),
    ]
    region_count = len(gl_pool) if n is None else max(0, n - 2)
    for gl in gl_pool[:region_count]:
        out.append(
            Query(
                family="probe",
                query=depth_phrase,
                bucket=f"probe:{slug}_{gl.lower()}",
                bucket_kind="probe",
                source_terms=[depth_phrase],
                corpus_count=count,
                date_range=date_range,
                params=None,
                gl=gl,
                hl=None,
                filter=f"region {gl}",
            )
        )
    return out


def _fill_targets(mins: tuple[int, int, int], budget: int) -> tuple[int, int, int]:
    """Allocate ``budget`` across the three families.

    Each family gets at least its configured minimum, then the remainder is
    split in proportion to the minimums (largest remainder).  The minimums are
    floors, not caps, so a rich corpus can use the full ``max_queries`` budget.
    """
    total_min = sum(mins)
    if total_min <= 0:
        return (0, 0, 0)
    if total_min >= budget:
        return mins
    remaining = budget - total_min
    shares = [remaining * m / total_min for m in mins]
    floors = [int(s) for s in shares]
    leftover = remaining - sum(floors)
    order = sorted(range(3), key=lambda i: shares[i] - floors[i], reverse=True)
    for i in order[:leftover]:
        floors[i] += 1
    return (mins[0] + floors[0], mins[1] + floors[1], mins[2] + floors[2])


def generate(corpus: Corpus, pool_titles: list[str], cfg: Config) -> list[Query]:
    dcfg = cfg.discover
    depth_target, bridge_target, probe_target = _fill_targets(
        (dcfg.min_depth_queries, dcfg.min_bridge_queries, dcfg.min_probe_queries),
        dcfg.max_queries,
    )
    depth = depth_queries(corpus, depth_target)
    depth_phrase = depth[0].query if depth else None
    bridge = bridge_queries(corpus, pool_titles, bridge_target)
    probe = (
        probe_queries(corpus, depth_phrase, dcfg.gl_pool, n=probe_target)
        if depth_phrase
        else []
    )
    return (depth + bridge + probe)[: dcfg.max_queries]
