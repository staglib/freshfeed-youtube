"""Corpus: a weighted TF-IDF model of what the user already watches and searches.

Sources are weighted so explicit intent outranks passive history:

    search           3.0   (Takeout search history, ``searches`` table)
    watch            1.0   (Takeout watch history titles)
    freetube_history 1.5   (FreeTube history title+description — wired in a
                            later stage; the weight is reserved)
    subscription     0.5   (channel names)
    telemetry        1.0   (``watch_sessions`` titles, ``coverage_s >= 30``)

Vectorisation is sublinear TF-IDF over unigrams + bigrams, lowercased and
stopworded, with a document-frequency filter ``2 <= df <= 0.25*N``.  Weights are
applied when a document is *added*: they multiply its document frequency, so a
term that appears in one search query still clears the ``df >= 2`` floor and
ranks higher as a keyphrase.  Cosine affinity is scale-free, so a per-document
weight does not change the nearest-neighbour direction; it changes which terms
survive the filter and how strongly they score.

The built model is cached as JSON beside the database (never inside the repo)
and can be rebuilt from the source tables at any time.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

SOURCE_WEIGHTS = {
    "search": 3.0,
    "watch": 1.0,
    "freetube_history": 1.5,
    "subscription": 0.5,
    "telemetry": 1.0,
}

# A compact English stopword list: enough to drop function words, question
# words, media boilerplate, and URL/hashtag artefacts without shipping a
# dependency.  Boilerplate like "video"/"official"/"4k" and URL tokens like
# "fyp"/"com"/"youtu" would otherwise surface as "topic" queries.
STOPWORDS = frozenset(
    """a an and are as at be but by for from has have he her his i if in is it
    its me my nor not of on or our so such that the their them then there these
    they this to too was we were what when where which who why will with you your
    also about after again all any because been before being between both did do
    does doing down during each few more most no once only other out over own
    same should some than until up very am can could did just like may might
    must now off re s shall should shouldn t this those through under vs whats
    when whenever wherever whilst yours herself himself myself yourself
    how why what when who where which does did
    video videos full official new live hd 4k 8k shorts clip episode ep part
    vol best top feat remix mix vs
    com www http https fyp watch amp youtu be youtube
    """.split()
)

_WORD = re.compile(r"[a-z0-9']+")

# Bumped when tokenize() changes in a way that invalidates the cached corpus
# (e.g. a stopword change).  The cache stores this so a stale cache is rebuilt
# instead of silently serving old tokenisations.
TOKENIZER_VERSION = 2


def tokenize(text: str) -> list[str]:
    """Lowercase, strip stopwords/numbers/tiny tokens, emit unigrams + bigrams.

    Tokens shorter than 3 characters and pure numbers are dropped (they are
    punctuation/noise, not topics), and stopwords never form a bigram.
    """
    words = [
        w
        for w in _WORD.findall((text or "").lower())
        if w not in STOPWORDS and len(w) >= 3 and not w.isdigit()
    ]
    out = list(words)
    for i in range(len(words) - 1):
        out.append(f"{words[i]} {words[i + 1]}")
    return out


@dataclass
class Document:
    text: str
    weight: float = 1.0


@dataclass
class Thresholds:
    depth_min: float
    novel_max: float
    weak_supply: bool


def quantile(values: list[float], q: float) -> float:
    """Linear-interpolated quantile (numpy default), deterministic."""
    vals = sorted(values)
    n = len(vals)
    if n == 0:
        return 0.0
    if n == 1:
        return vals[0]
    pos = q * (n - 1)
    lo = int(pos)
    hi = lo + 1
    if hi >= n:
        return vals[-1]
    frac = pos - lo
    return vals[lo] * (1.0 - frac) + vals[hi] * frac


def thresholds(
    affinities: list[float],
    depth_clamp: tuple[float, float] = (0.20, 0.60),
    novel_clamp: tuple[float, float] = (0.05, 0.25),
) -> Thresholds:
    """Depth/novel cut points from the day's *candidate* affinity distribution.

    ``weak_supply`` is set when there are fewer than 20 candidates or when
    ``depth_min`` is pinned at the lower clamp (a bad day must not promote noise
    into "depth").
    """
    lo_d, hi_d = depth_clamp
    lo_n, hi_n = novel_clamp
    n = len(affinities)
    if n == 0:
        return Thresholds(lo_d, lo_n, True)
    depth_min = min(hi_d, max(lo_d, quantile(affinities, 0.75)))
    novel_max = min(hi_n, max(lo_n, quantile(affinities, 0.10)))
    weak_supply = n < 20 or depth_min <= lo_d + 1e-9
    return Thresholds(depth_min, novel_max, weak_supply)


class Corpus:
    """A fitted TF-IDF corpus with an inverted index for fast affinity lookup."""

    def __init__(self, docs) -> None:
        df: dict[str, float] = defaultdict(float)
        tokenized: list[tuple[list[str], float]] = []
        self._docs: list[tuple[str, float]] = []
        for d in docs:
            text, weight = (d.text, d.weight) if isinstance(d, Document) else d
            terms = tokenize(text)
            tokenized.append((terms, weight))
            self._docs.append((text, weight))
            for t in Counter(terms):
                df[t] += weight

        self.N = len(self._docs)
        self.df = dict(df)
        self.idf = {
            t: math.log((1.0 + self.N) / (1.0 + d)) + 1.0 for t, d in df.items()
        }
        lo = 2.0
        # Upper bound is 25% of the corpus; floored at the lower bound so a tiny
        # corpus never collapses to an empty vocabulary (df=2 terms always pass).
        hi = max(2.0, 0.25 * self.N)
        self.vocab = {t for t, d in df.items() if lo <= d <= hi}

        self._vectors: list[dict[str, float]] = []
        for terms, weight in tokenized:
            vec: dict[str, float] = {}
            for t, c in Counter(terms).items():
                if t in self.vocab:
                    vec[t] = (1.0 + math.log(c)) * self.idf[t] * weight
            norm = math.sqrt(sum(v * v for v in vec.values()))
            if norm > 0:
                vec = {t: v / norm for t, v in vec.items()}
            self._vectors.append(vec)

        self._index: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for i, vec in enumerate(self._vectors):
            for t, w in vec.items():
                self._index[t].append((i, w))

        # Precomputed doc_idx -> weight maps, so term_cosine does not rebuild a
        # dict per call (it runs over every keyphrase pair, 435 times at
        # limit=30).
        self._posting_maps: dict[str, dict[int, float]] = {
            t: dict(posts) for t, posts in self._index.items()
        }

    def affinity(self, title: str) -> float:
        """``max cosine(title, doc)`` over the corpus (nearest neighbour)."""
        terms = tokenize(title)
        if not terms:
            return 0.0
        q: dict[str, float] = {}
        for t, c in Counter(terms).items():
            if t in self.vocab:
                q[t] = (1.0 + math.log(c)) * self.idf[t]
        qnorm = math.sqrt(sum(v * v for v in q.values()))
        if qnorm <= 0:
            return 0.0
        q = {t: v / qnorm for t, v in q.items()}
        accum: dict[int, float] = {}
        for t, qw in q.items():
            for doc_idx, dw in self._index[t]:
                accum[doc_idx] = accum.get(doc_idx, 0.0) + qw * dw
        return max(accum.values()) if accum else 0.0

    def keyphrases(
        self, min_count: float = 3.0, limit: int | None = None
    ) -> list[tuple[str, int, float]]:
        """Top terms as ``(term, corpus_count, score)``, ranked by df * idf.

        Keyphrases must be specific: ``3 <= df <= max(6, ceil(0.02*N))``.  A
        term that appears in 200 of 5,760 documents is furniture, not a topic.
        ``min_count`` can only raise the lower bound further.
        """
        lo = max(min_count, 3.0)
        hi = max(6.0, math.ceil(0.02 * self.N))
        scored: list[tuple[float, str, float]] = []
        for t, d in self.df.items():
            if not (lo <= d <= hi):
                continue
            scored.append((d * self.idf[t], t, d))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if limit is not None:
            scored = scored[:limit]
        return [(t, int(round(d)), s) for s, t, d in scored]

    def term_cosine(self, a: str, b: str) -> float:
        """Cosine similarity between two terms in document space."""
        va = self._posting_maps.get(a)
        vb = self._posting_maps.get(b)
        if not va or not vb:
            return 0.0
        dot = sum(w * vb.get(i, 0.0) for i, w in va.items())
        na = math.sqrt(sum(w * w for w in va.values()))
        nb = math.sqrt(sum(w * w for w in vb.values()))
        if na == 0 or nb == 0:
            return 0.0
        return dot / (na * nb)

    def save(self, path: str | Path) -> None:
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "tokenizer": TOKENIZER_VERSION,
            "N": self.N,
            "df": self.df,
            "idf": self.idf,
            "vocab": sorted(self.vocab),
            "vectors": self._vectors,
            "index": {
                t: [[i, w] for i, w in posts] for t, posts in self._index.items()
            },
        }
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(p)

    @classmethod
    def load(cls, path: str | Path) -> "Corpus | None":
        p = Path(path).expanduser()
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if data.get("tokenizer") != TOKENIZER_VERSION:
                return None  # stale tokenisation; rebuild
            c = cls.__new__(cls)
            c.N = int(data["N"])
            c.df = {t: float(d) for t, d in data["df"].items()}
            c.idf = {t: float(i) for t, i in data["idf"].items()}
            c.vocab = set(data["vocab"])
            c._vectors = [
                {t: float(w) for t, w in vec.items()} for vec in data["vectors"]
            ]
            c._index = defaultdict(list)
            for t, posts in data["index"].items():
                c._index[t] = [(int(i), float(w)) for i, w in posts]
            c._posting_maps = {t: dict(posts) for t, posts in c._index.items()}
            c._docs = []
            return c
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            # A cache written by a different version (or a half-written one) is
            # discarded, never fatal: the caller rebuilds from the source tables.
            return None


def cache_path_for(db_path: str | Path) -> Path:
    """The rebuildable cache lives beside the database, never in the repo."""
    p = Path(db_path).expanduser()
    return p.with_name(p.name + ".corpus.json")


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def documents_from_db(conn: sqlite3.Connection) -> list[Document]:
    """Gather weighted corpus documents from whatever source tables exist."""
    docs: list[Document] = []
    if _table_exists(conn, "searches"):
        for row in conn.execute("SELECT query FROM searches WHERE query IS NOT NULL"):
            docs.append(Document(row["query"], SOURCE_WEIGHTS["search"]))
    if _table_exists(conn, "watched"):
        for row in conn.execute(
            "SELECT DISTINCT title FROM watched WHERE title IS NOT NULL AND title != ''"
        ):
            docs.append(Document(row["title"], SOURCE_WEIGHTS["watch"]))
    if _table_exists(conn, "channels"):
        for row in conn.execute(
            "SELECT name FROM channels "
            "WHERE subscribed = 1 AND name IS NOT NULL AND name != ''"
        ):
            docs.append(Document(row["name"], SOURCE_WEIGHTS["subscription"]))
    if _table_exists(conn, "watch_sessions") and _table_exists(conn, "videos"):
        for row in conn.execute(
            "SELECT v.title FROM watch_sessions s "
            "JOIN videos v ON v.video_id = s.video_id "
            "WHERE s.coverage_s >= 30 AND v.title IS NOT NULL AND v.title != ''"
        ):
            docs.append(Document(row["title"], SOURCE_WEIGHTS["telemetry"]))
    return docs


def load_corpus(
    conn: sqlite3.Connection, db_path: str | Path, rebuild: bool = False
) -> Corpus:
    """Load the cached corpus, or (re)build it from the database tables."""
    cache = cache_path_for(db_path)
    if not rebuild:
        cached = Corpus.load(cache)
        if cached is not None:
            return cached
    corpus = Corpus(documents_from_db(conn))
    corpus.save(cache)
    return corpus
