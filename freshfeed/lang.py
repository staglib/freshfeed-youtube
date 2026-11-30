"""Cheap language gate for feed candidates.

Titles are the only text available before a video is served, so this is a
heuristic, not a language model:

- **Script detection is reliable.** Arabic is accepted. Any other non-Latin
  script (Cyrillic, CJK, Hangul, Devanagari, Thai, Greek, Hebrew, ...) is
  rejected outright when it dominates the title.
- **Latin-script text is classified by function words** (English, Spanish,
  French, German, Portuguese, Italian). English wins ties and is the default
  for ambiguous short titles, so genuine English is never dropped; clearly
  foreign Latin-script titles are.

Known limit: a short Latin-script title in a language with no common function
words (a brand name, another Latin-script language) is indistinguishable and is
kept. This is a filter, not a detector; it is biased toward keeping English.
"""

from __future__ import annotations

# Arabic script blocks (base + supplement + extended + presentation forms).
_ARABIC_RANGES = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)
# Latin letters: ASCII, Latin-1/Extended, and Latin Extended Additional.
_LATIN_RANGES = (
    (0x0041, 0x005A),
    (0x0061, 0x007A),
    (0x00C0, 0x024F),
    (0x1E00, 0x1EFF),
)


def _in(ch: str, ranges) -> bool:
    o = ord(ch)
    for lo, hi in ranges:
        if lo <= o <= hi:
            return True
    return False


def _is_arabic(ch: str) -> bool:
    return _in(ch, _ARABIC_RANGES)


def _is_latin(ch: str) -> bool:
    return _in(ch, _LATIN_RANGES)


_EN = frozenset(
    """the and you your yours is are was were be been being to of in on at for
    with from by as an or but if not how why what when where who this that these
    those it its my me we our us they them their he she his her him do does did
    can could will would should may might must have has had just get gets got
    make makes made new best top vs than then so all any more most much very
    about into over under up down out off again here there now today review
    vs. full part episode""".replace(".", " ").split()
)

_ES = frozenset(
    """el la los las que una unos unas con por para del como más está este esto
    estos pero muy cuando porque sobre entre hasta desde también sin hay ser son
    fue era yo tú él ella nosotros vosotros ellos ellas mi tu su sus nuestro
    algo nada todo todos bien mal cómo dónde cuándo qué quien""".split()
)

_FR = frozenset(
    """le les des une un est que pour dans avec sur pas plus vous nous sont cette
    cet ces mais comme au aux du il elle ils elles je tu on ne se ce qui quoi
    dont où très aussi entre sans sous vers chez leur leurs notre nos votre vos
    être avoir fait faire""".split()
)

_DE = frozenset(
    """der die das und ist sind nicht ein eine einen einem einer mit für von zu
    dem den des im ins auf aus bei nach über unter zwischen durch gegen ohne um
    ich du er sie wir ihr mich dich sich uns euch mein dein sein ihre unser euer
    auch oder aber wie wenn was wer wann wo warum sehr mehr schon noch nur
    nicht""".split()
)

_PT = frozenset(
    """os as um uma uns umas com não por para que dos das como mais mas seu
    sua seus suas está são foi era eu tu ele ela nós eles elas você vocês muito
    também quando onde porque sobre entre até desde sem há""".split()
)

_IT = frozenset(
    """il lo la gli le un uno una dei delle con per che non sono più ma come
    questo questa quello quella anche quando dove perché molto tra fra senza
    fino verso degli dalla dalle nel nella loro suo sua""".split()
)

_STOPWORDS = {"en": _EN, "es": _ES, "fr": _FR, "de": _DE, "pt": _PT, "it": _IT}


def _tokens(text: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in text.lower():
        if ch.isalpha() or ch == "'":
            cur.append(ch)
        elif cur:
            out.append("".join(cur))
            cur = []
    if cur:
        out.append("".join(cur))
    return out


def classify(title: str) -> str:
    """Return ``'en'``, ``'ar'`` or ``'other'`` (best guess for the title)."""
    text = title or ""
    arabic = sum(1 for ch in text if _is_arabic(ch))
    latin = sum(1 for ch in text if _is_latin(ch))
    other = sum(
        1 for ch in text if ch.isalpha() and not _is_arabic(ch) and not _is_latin(ch)
    )
    if other > latin + arabic:
        return "other"
    if arabic > latin:
        return "ar"

    tokens = _tokens(text)
    if not tokens:
        return "en"
    scores = {
        code: sum(t in words for t in tokens) for code, words in _STOPWORDS.items()
    }
    # Highest score wins; ties go to English so English is never dropped.
    best = max(scores, key=lambda k: (scores[k], k == "en"))
    # Require at least two foreign function words, so a single ambiguous token
    # ("UN", "la", "die", "in") never drops an English title.
    if best == "en" or scores[best] < 2 or scores["en"] >= scores[best]:
        return "en"
    return "other"


def allowed(title: str, languages) -> bool:
    """True if ``title`` passes the language allow-list.

    An empty/absent list disables filtering (everything passes).
    """
    langs = [str(x).strip().lower() for x in (languages or []) if str(x).strip()]
    if not langs:
        return True
    return classify(title) in langs
