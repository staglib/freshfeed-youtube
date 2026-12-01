"""Near-duplicate and same-theme detection on titles.

The feed already serves one video per channel per day, so the repetition the
owner reports is *different channels on the same subject*: two reviews of the
same release, four "from scratch" cooking videos, six Linux-desktop items. The
existing guards count the *query* that produced an item, and the generated
queries are fine-grained (``depth:how``, ``cooking`` and
``depth:desktop_environment`` were separate buckets on 2026-11-30), so nothing
compares two items with each other.

Measured on the real feed before choosing anything (2026-11-30, ~9,000-row
candidate pool):

====================  =======  ========  ==========================
pair                  cosine   trigram   shared
====================  =======  ========  ==========================
Pop!_OS 26.04 x2       0.28     0.16      ``26.04`` (df 7)
Internet Cafe x2       0.25     0.17      ``internet cafe`` (df 2)
Kingdom Rush x2        0.25     0.21      ``kingdom rush`` (df 13)
Donald Trump x2        0.22     0.15      ``donald`` (df 4)
cooking "from scratch" 0.11     0.19      ``cook``, ``scratch``
two restorations       0.11     0.19      ``restoration``
unrelated how-tos      0.00     0.15      (none)
====================  =======  ========  ==========================

Three lessons, each learned by breaking the previous version:

1. A global cosine threshold cannot do this job. Real duplicates sit at
   0.2-0.3 because a title is mostly unique words; unrelated pairs reach 0.15 on
   character trigrams alone. The separating signal is a **shared distinctive
   token**.
2. That token has to be a *name* — a proper noun or a version string — not just
   any rare word. Rarity in one day's pool made "everything" and "know" look
   distinctive, and paired "Float Card Review … What You Need to Know" with
   "Pop!_OS … Everything You Need To Know".
3. "Same release" and "third cooking video" need different consequences: a named
   subject is a duplicate (one a day), a genre is a quota (two a day). A genre
   needs **two** shared content words, so one common word cannot cluster
   unrelated titles.

The counts are fitted over the compared set — today's candidates plus the served
window — so a product name nobody has watched yet still counts as rare. This
module keeps its own tokeniser: changing ``corpus.tokenize`` would move affinity,
band thresholds and generated queries at the same time.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

STOP = frozenset(
    """a an and are as at be been being but by can could did do does for from
    had has have he her his how i if in into is it its just like may me more most
    my no not of on or our out over she should so some such than that the their
    them then there these they this those to too under up us very was we were
    what when where which who why will with would you your
    get gets got make makes made new best top full official video videos update
    updates guide tutorial vs part episode ep shorts live hd 4k free
    everything know need review ranked ranking explained finally actually really
    look looks closer first season original things huge giant biggest
    """.split()
)

_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-+][a-z0-9]+)*")
_RAW_WORD = re.compile(r"[^\W_][\w.'\-+_!]*", re.UNICODE)
_YEAR = re.compile(r"^(19|20)\d\d$")


def canonical(title: str) -> str:
    text = (title or "").lower()
    for ch in "_!@#$%^&*()[]{}\\|/,'\"":
        text = text.replace(ch, " ")
    return text


def tokens(title: str, min_len: int = 2) -> list[str]:
    words: list[str] = []
    for tok in _TOKEN.findall(canonical(title)):
        if tok in STOP or _YEAR.match(tok):
            continue
        if len(tok) < min_len and not tok.isdigit():
            continue
        words.append(tok)
    out = list(words)
    for i in range(len(words) - 1):
        out.append(f"{words[i]} {words[i + 1]}")
    return out


def named(title: str) -> set[str]:
    """Words that look like a proper noun or a version string.

    A capitalised word mid-title counts, so does anything with a digit or an
    internal capital (``iPhone``, ``YouTube``). The first word is skipped unless
    it carries a digit, which keeps sentence-case titles ("How to …") from making
    every word look like a name.
    """
    text = title or ""
    letters = [c for c in text if c.isalpha()]
    # A shouting title capitalises every word, which would make every word look
    # like a name. In that case only digits/versions count as distinctive.
    shouty = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.8
    out: set[str] = set()
    for i, word in enumerate(_RAW_WORD.findall(text)):
        low = word.lower()
        if low in STOP or _YEAR.match(low):
            continue
        starts_mid = i > 0 and word[0].isupper()
        inner_cap = any(c.isupper() for c in word[1:])
        has_digit = any(c.isdigit() for c in word)
        if has_digit or (not shouty and (starts_mid or inner_cap)):
            out.add(low)
    return out


def _informative(tok: str) -> bool:
    if tok in STOP:
        return False
    if " " in tok:
        return len(tok) >= 6
    return len(tok) >= 4 or any(c.isdigit() for c in tok)


def trigrams(title: str) -> set[str]:
    text = " ".join(canonical(title).split())
    if len(text) < 3:
        return {text} if text else set()
    return {text[i : i + 3] for i in range(len(text) - 2)}


def trigram_jaccard(a: str, b: str) -> float:
    ta, tb = trigrams(a), trigrams(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


@dataclass
class Rules:
    cosine: float = 0.18
    trigram: float = 0.12
    dup_df_max: int = 8
    theme_df_min: int = 3
    theme_df_max: int = 60
    theme_shared: int = 2
    theme_cap: int = 2

    def scaled(
        self,
        n_docs: int,
        *,
        dup_df_max: int | None = None,
        theme_df_max: int | None = None,
    ) -> "Rules":
        """Ratios with a floor, so the cut-offs do not drift as the pool grows.

        ``dup_df_max`` / ``theme_df_max`` override the pool-derived ratio. The
        caller uses that when rarity is counted over the feed instead of the
        pool: scaling a feed-sized df with a pool-sized cut-off silently
        discards the caller's calibration (2026-12-01 audit).
        """
        return Rules(
            cosine=self.cosine,
            trigram=self.trigram,
            dup_df_max=(
                max(8, int(round(0.001 * n_docs)))
                if dup_df_max is None
                else dup_df_max
            ),
            theme_df_min=self.theme_df_min,
            theme_df_max=(
                max(50, int(round(0.01 * n_docs)))
                if theme_df_max is None
                else theme_df_max
            ),
            theme_shared=self.theme_shared,
            theme_cap=self.theme_cap,
        )


def feed_cutoffs(n_titles: int) -> tuple[int, int]:
    """Cut-offs for a df counted over the served feed.

    One definition, used by the selector and by `dup-report`. When rarity moved
    from the pool to the feed these two drifted apart: the report printed the
    pool ratio while the engine applied the feed one (2026-12-01).
    """
    return max(3, round(0.05 * n_titles)), max(10, round(0.30 * n_titles))


class Index:
    """Titles, IDF vectors, and postings so a pair is never compared blindly."""

    def __init__(self, titles: list[str]) -> None:
        self.titles = list(titles)
        self._docs = [Counter(tokens(t)) for t in self.titles]
        df: Counter[str] = Counter()
        for doc in self._docs:
            df.update(doc.keys())
        self.df = df
        n = max(1, len(self._docs))
        self._idf = {t: math.log((1 + n) / (1 + c)) + 1.0 for t, c in df.items()}
        self._vecs: list[dict[str, float]] = []
        for doc in self._docs:
            weighted = {t: (1.0 + math.log(c)) * self._idf[t] for t, c in doc.items()}
            norm = math.sqrt(sum(v * v for v in weighted.values()))
            self._vecs.append(
                {t: v / norm for t, v in weighted.items()} if norm else {}
            )
        self._postings: dict[str, set[int]] = defaultdict(set)
        for i, doc in enumerate(self._docs):
            for tok in doc:
                if _informative(tok):
                    self._postings[tok].add(i)

    def vector(self, title: str) -> dict[str, float]:
        doc = Counter(tokens(title))
        weighted = {
            t: (1.0 + math.log(c)) * self._idf.get(t, 0.0) for t, c in doc.items()
        }
        norm = math.sqrt(sum(v * v for v in weighted.values()))
        return {t: v / norm for t, v in weighted.items()} if norm else {}

    def cosine(self, a, b) -> float:
        va = a if isinstance(a, dict) else self.vector(a)
        vb = b if isinstance(b, dict) else self.vector(b)
        if not va or not vb:
            return 0.0
        if len(va) > len(vb):
            va, vb = vb, va
        return sum(w * vb.get(t, 0.0) for t, w in va.items())

    def near(self, title: str) -> set[int]:
        out: set[int] = set()
        for tok in set(tokens(title)):
            if _informative(tok):
                posts = self._postings.get(tok)
                if posts:
                    out |= posts
        return out

    def shared_named(self, a: str, b: str, max_df: int, df=None) -> str | None:
        """The rarest *name* two titles share, if it is rare enough.

        ``df`` overrides where rarity is counted from. Rarity must be measured
        against the day's feed, not the whole candidate pool: a subject mentioned
        by 10 of 2,400 candidates is still a duplicate when it appears twice in
        today's 60.
        """
        counts = df if df is not None else self.df
        shared = named(a) & named(b)
        best: tuple[int, str] | None = None
        for tok in shared:
            df_count = counts.get(tok, 0)
            if df_count == 0 or df_count > max_df:
                continue
            if best is None or (df_count, tok) < best:
                best = (df_count, tok)
        return best[1] if best else None

    def shared_content(
        self, a: str, b: str, max_df: int, min_df: int = 1, df=None
    ) -> set[str]:
        """Tokens two titles share that behave like a genre, not like a phrase.

        ``min_df`` is what separates the two: a genre word ("cook", "scratch")
        appears across several titles, while a phrase only two titles happen to
        share ("closer look") is noise and must not cluster them.
        """
        shared = set(tokens(a)) & set(tokens(b))
        out: set[str] = set()
        for tok in shared:
            if not _informative(tok):
                continue
            counts = df if df is not None else self.df
            n = counts.get(tok)
            if n and min_df <= n <= max_df:
                out.add(tok)
        return out

    def is_duplicate(self, a: str, b: str, rules: Rules, df=None) -> bool:
        if self.shared_named(a, b, rules.dup_df_max, df) is None:
            return False
        return (
            self.cosine(a, b) >= rules.cosine and trigram_jaccard(a, b) >= rules.trigram
        )


class Guard:
    """Refuses repeats among the day's accepted items.

    - ``duplicate:<token>`` — the same named subject from another channel.
    - ``theme:<n>`` — this would be the ``theme_cap + 1``-th item sharing two or
      more content words with something already accepted.

    Only consulted when a slot is actually open, so it never runs over the pool.
    """

    def __init__(self, index: Index, rules: Rules, df=None) -> None:
        self.index = index
        self.rules = rules
        self.df = df
        self.titles: list[str] = []

    def check(self, title: str) -> str | None:
        thematic = 0
        for other in self.titles:
            tok = self.index.shared_named(title, other, self.rules.dup_df_max, self.df)
            if tok is not None and (
                self.index.cosine(title, other) >= self.rules.cosine
                and trigram_jaccard(title, other) >= self.rules.trigram
            ):
                return f"duplicate:{tok}"
            if len(
                self.index.shared_content(
                    title, other, self.rules.theme_df_max, self.rules.theme_df_min,
                    self.df,
                )
            ) >= (self.rules.theme_shared):
                thematic += 1
        if thematic >= self.rules.theme_cap:
            return f"theme:{thematic}"
        return None

    def add(self, title: str) -> None:
        self.titles.append(title)


def cross_day(
    served_titles: list[str],
    candidates: list[str],
    rules: Rules,
    index: Index | None = None,
    df=None,
) -> list[str | None]:
    """For each candidate, the recent served title it repeats (or None).

    Duplicates only: the theme quota is a per-day budget, so yesterday's cooking
    video must not make today's impossible. ``index`` must contain the candidates
    followed by the served titles — rarity over a 100-title window alone makes
    every word look distinctive.
    """
    if not served_titles or not candidates:
        return [None] * len(candidates)
    idx = index or Index(list(candidates) + served_titles)
    offset = len(idx.titles) - len(served_titles)
    out: list[str | None] = []
    for title in candidates:
        hit = None
        for j in idx.near(title):
            if j < offset:
                continue
            other = idx.titles[j]
            if idx.is_duplicate(title, other, rules, df):
                hit = other
                break
        out.append(hit)
    return out


def find_pairs(
    titles: list[str], rules: Rules | None = None
) -> list[tuple[str, str, float, float, int, int]]:
    """Every duplicate and theme pair: (kind, token, cosine, trigram, i, j)."""
    rules = (rules or Rules()).scaled(len(titles))
    index = Index(titles)
    out: list[tuple[str, str, float, float, int, int]] = []
    for i, title in enumerate(titles):
        for j in index.near(title):
            if j <= i:
                continue
            cos = index.cosine(titles[i], titles[j])
            jac = trigram_jaccard(titles[i], titles[j])
            tok = index.shared_named(titles[i], titles[j], rules.dup_df_max)
            if tok and cos >= rules.cosine and jac >= rules.trigram:
                out.append(("duplicate", tok, cos, jac, i, j))
                continue
            # A theme pair does not need a similarity score: four cooking videos
            # share "cook"/"scratch" and sit at cosine 0.05-0.11 by design.
            content = index.shared_content(
                titles[i], titles[j], rules.theme_df_max, rules.theme_df_min
            )
            if len(content) >= rules.theme_shared:
                out.append(("theme", ",".join(sorted(content)[:3]), cos, jac, i, j))
    out.sort(key=lambda row: (-row[2], -row[3]))
    return out
