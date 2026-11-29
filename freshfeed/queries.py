"""Queries: generate depth / bridge / probe search queries from the corpus.

Three deterministic families, each writing a distinct ``videos.bucket`` string
(``"<family>:<slug>"``) so the 7-day concentration check can see a single query
flooding.  Every query is explainable in one line.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass

from .config import Config
from .corpus import Corpus, STOPWORDS, tokenize

log = logging.getLogger("freshfeed.queries")

# YouTube search filter params (protobuf, verified).  Date filters live in
# discover.DATE_PARAMS; these two are the "last hour" and "long-form" filters.
LAST_HOUR_PARAMS = "EgIIAQ=="
LONGFORM_PARAMS = "EgIYAg=="

# Bridge-term search bounds.  ``BRIDGE_CANDIDATE_LIMIT`` caps how many candidate
# bridge terms are scored per anchor pair: the full pool vocabulary is ~5k terms
# and scoring every one against every anchor is the O(n_terms x n_titles) hot
# loop that made the daily run take minutes.  ``BRIDGE_POOL_LIMIT`` and
# ``BRIDGE_OP_BUDGET`` are hard guards so a pathological pool cannot stall the
# run; they return fewer queries rather than hang.
BRIDGE_CANDIDATE_LIMIT = 500
BRIDGE_POOL_LIMIT = 50000
BRIDGE_OP_BUDGET = 1_000_000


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
    """Top specific keyphrases, preferring phrases over their component tokens.

    Bigrams are emitted first (phrases are more specific than tokens), then any
    unigram that is not a component of an emitted bigram fills the budget.  A
    unigram whose bigram exists is suppressed: "machine learning" is emitted,
    "machine" and "learning" are not.
    """
    keyphrases = corpus.keyphrases()
    bigrams = [k for k in keyphrases if " " in k[0]]
    covered = {w for term, _, _ in bigrams for w in term.split()}
    chosen: list[tuple[str, int, float]] = list(bigrams)
    for term, count, score in keyphrases:
        if " " not in term and term not in covered:
            chosen.append((term, count, score))
    out: list[Query] = []
    for term, count, _score in chosen[:n]:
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


def pmi(a: str, b: str, postings: dict[str, set[int]], n_titles: int) -> float:
    """Pointwise mutual information over a pool of tokenised titles.

    ``postings`` maps ``term -> set(title_idx)`` and is built once per
    generation; ``n_titles`` is the pool size.  Co-occurrence counts come from a
    C-level set intersection, not a scan over every title.
    """
    pa = postings.get(a)
    pb = postings.get(b)
    if not pa or not pb:
        return float("-inf")
    ca = len(pa)
    cb = len(pb)
    cab = len(pa & pb)
    if cab == 0:
        return float("-inf")
    return math.log((cab / n_titles) / ((ca / n_titles) * (cb / n_titles)))


def bridge_term(
    anchor_a: str,
    anchor_c: str,
    postings: dict[str, set[int]],
    n_titles: int,
    candidates: list[str],
) -> str | None:
    """``argmax_b min(PMI(b,a), PMI(b,c))`` over candidate bridge terms."""
    best: str | None = None
    best_score = float("-inf")
    for b in candidates:
        score = min(
            pmi(b, anchor_a, postings, n_titles), pmi(b, anchor_c, postings, n_titles)
        )
        if score > best_score:
            best_score = score
            best = b
    return best


def pick_anchor_pairs(
    corpus: Corpus, max_cos: float = 0.35, n_pairs: int = 3, limit: int = 30
) -> list[tuple[str, str]]:
    """Most-dissimilar bigram-keyphrase pairs whose cosine is below ``max_cos``.

    Anchors must be phrases (bigrams), so a bridge is a real cross-topic link
    rather than a single common token.
    """
    kp = [t for t, _, _ in corpus.keyphrases() if " " in t][:limit]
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


def _build_postings(title_terms: list[set[str]]) -> dict[str, set[int]]:
    """``term -> set(title_idx)`` postings over the pool, built once."""
    postings: dict[str, set[int]] = {}
    for i, ts in enumerate(title_terms):
        for term in ts:
            postings.setdefault(term, set()).add(i)
    return postings


def _bridge_candidates(corpus: Corpus, postings: dict[str, set[int]]) -> list[str]:
    """Pool terms with corpus ``df >= 2``, top ``BRIDGE_CANDIDATE_LIMIT`` by df*idf.

    Never score the whole pool vocabulary against every anchor: rare terms
    (``df < 2``), boilerplate/URL tokens, and low-scoring terms are dropped up
    front.
    """
    scored: list[tuple[float, str]] = []
    for term in postings:
        if term in STOPWORDS:
            continue  # boilerplate / URL artefact (defensive; tokenize already drops it)
        d = corpus.df.get(term, 0.0)
        if d < 2.0:
            continue
        scored.append((d * corpus.idf.get(term, 0.0), term))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [term for _, term in scored[:BRIDGE_CANDIDATE_LIMIT]]


def bridge_queries(
    corpus: Corpus, pool_titles: list[str], n: int, date_range: str = "month"
) -> list[Query]:
    title_terms = [_terms_of(t) for t in pool_titles]
    n_titles = len(title_terms)
    if n_titles > BRIDGE_POOL_LIMIT:
        log.warning(
            "bridge: pool of %d titles exceeds guard %d; skipping bridges",
            n_titles,
            BRIDGE_POOL_LIMIT,
        )
        return []
    postings = _build_postings(title_terms)
    candidates = _bridge_candidates(corpus, postings)
    pairs = pick_anchor_pairs(corpus)
    work = len(pairs) * len(candidates)
    if work > BRIDGE_OP_BUDGET:
        log.warning(
            "bridge: %d pair x candidate ops exceed budget %d; truncating candidates",
            work,
            BRIDGE_OP_BUDGET,
        )
        candidates = candidates[: max(1, BRIDGE_OP_BUDGET // (len(pairs) or 1))]
    out: list[Query] = []
    for a, c in pairs:
        if len(out) >= n:
            break
        b = bridge_term(a, c, postings, n_titles, candidates)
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
    depth_phrases: list[str],
    gl_pool: list[str],
    date_range: str = "week",
    n: int | None = None,
) -> list[Query]:
    """Probe the top depth phrases, one phrase per probe (round-robin).

    Never repeat the first phrase for every region: the last-hour, long-form and
    region probes each carry a different depth phrase.
    """
    if not depth_phrases:
        return []
    region_count = len(gl_pool) if n is None else max(0, n - 2)
    specs: list[tuple[str, str | None, str | None, str]] = [
        ("hour", LAST_HOUR_PARAMS, None, "last hour"),
        ("long", LONGFORM_PARAMS, None, "long-form"),
    ]
    for gl in gl_pool[:region_count]:
        specs.append((gl.lower(), None, gl, f"region {gl}"))
    out: list[Query] = []
    for i, (suffix, params, gl, filter_) in enumerate(specs):
        phrase = depth_phrases[i % len(depth_phrases)]
        count = int(corpus.df.get(phrase, 0))
        slug = _slug(phrase)
        out.append(
            Query(
                family="probe",
                query=phrase,
                bucket=f"probe:{slug}_{suffix}",
                bucket_kind="probe",
                source_terms=[phrase],
                corpus_count=count,
                date_range=None if params else date_range,
                params=params,
                gl=gl,
                hl=None,
                filter=filter_,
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
    depth_phrases = [q.query for q in depth]
    bridge = bridge_queries(corpus, pool_titles, bridge_target)
    probe = (
        probe_queries(corpus, depth_phrases, dcfg.gl_pool, n=probe_target)
        if depth_phrases
        else []
    )
    return (depth + bridge + probe)[: dcfg.max_queries]
