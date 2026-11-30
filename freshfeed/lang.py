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

Because titles cannot describe the *spoken* language, served picks are also
resolved with yt-dlp (:func:`detect_remote`), which reads YouTube's
``defaultAudioLanguage`` (``hi``, ``pl``, ``en-US``, ...). The title heuristic is
the fallback for ``NA``/failed lookups.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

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

# Letters English does not use. Only consulted in strict mode (YouTube answered
# "NA"), where the title is the sole evidence — a Polish title such as
# "Ostatni dzień listopada" has no function words from the sets above.
_FOREIGN_LATIN = frozenset("ąćęłńśźżğışřěřůőűșțơưđ")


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


def allowed(title: str, languages, strict: bool = False) -> bool:
    """True if ``title`` passes the language allow-list.

    ``strict`` is used when YouTube reported no audio language (``NA``) and the
    title is the only evidence: it also rejects letters that English does not
    use (``ą ć ę ł ń ś ź ż``, Turkish/Czech/Hungarian marks), which catches
    Polish and similar titles that the function-word vote misses.

    An empty/absent list disables filtering (everything passes).
    """
    langs = [str(x).strip().lower() for x in (languages or []) if str(x).strip()]
    if not langs:
        return True
    text = title or ""
    if strict and any(ch in _FOREIGN_LATIN for ch in text.lower()):
        return False
    return classify(text) in langs


def normalize(code: str | None) -> str:
    """``'en-US'`` -> ``'en'``, ``'pt-BR'`` -> ``'pt'``, ``'NA'`` -> ``''``."""
    if not code:
        return ""
    value = code.strip()
    if not value or value.upper() == "NA":
        return ""
    return value.split("-")[0].lower()


def ytdlp_path() -> str | None:
    """Locate yt-dlp. The systemd unit's PATH has no ``~/.local/bin``."""
    candidates = [
        Path.home() / ".local" / "bin" / "yt-dlp",
        shutil.which("yt-dlp"),
        Path("/usr/bin/yt-dlp"),
    ]
    for path in candidates:
        if path and Path(path).is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


# The three states a lookup can end in. "failed" is transient and must not be
# cached; "blocked" means YouTube refused this IP and the batch should stop.
OK, FAILED, BLOCKED = "ok", "failed", "blocked"

_BLOCK_MARKERS = (
    "sign in to confirm",
    "not a bot",
    "confirm you\u2019re not a bot",
)


@dataclass
class Lookup:
    status: str = FAILED
    raw: str = ""
    duration: int | None = None

    @property
    def ok(self) -> bool:
        return self.status == OK

    @property
    def blocked(self) -> bool:
        return self.status == BLOCKED


def _is_blocked(text: str) -> bool:
    low = (text or "").lower()
    return any(marker in low for marker in _BLOCK_MARKERS)


def detect(video_id: str, timeout: int = 30) -> Lookup:
    """Resolve audio language + duration, with the failure distinguished.

    ``Lookup(status=BLOCKED)`` is what lets a batch stop on the first refusal
    instead of pretending each video simply had no answer.
    """
    exe = ytdlp_path()
    if not exe:
        return Lookup(FAILED)
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        proc = subprocess.run(
            [
                exe,
                "--skip-download",
                "--no-warnings",
                "--print",
                "%(language)s|%(duration)s",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return Lookup(FAILED)
    if proc.returncode != 0:
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if _is_blocked(combined):
            return Lookup(BLOCKED)
        return Lookup(FAILED)
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return Lookup(FAILED)
    language, _, raw_duration = lines[0].partition("|")
    duration: int | None = None
    try:
        seconds = float(raw_duration.strip())
        if 0 < seconds < 10_000_000:
            duration = int(round(seconds))
    except ValueError:
        pass
    return Lookup(OK, language.strip(), duration)


def detect_meta(video_id: str, timeout: int = 30) -> tuple[str, int | None] | None:
    """``(raw language, duration seconds)`` or ``None`` when the lookup failed.

    Thin compatibility wrapper over :func:`detect`; callers that need to tell a
    block from a transient failure use ``detect`` directly.
    """
    result = detect(video_id, timeout)
    if not result.ok:
        return None
    return result.raw, result.duration
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        proc = subprocess.run(
            [
                exe,
                "--skip-download",
                "--no-warnings",
                "--print",
                "%(language)s|%(duration)s",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return None
    language, _, raw_duration = lines[0].partition("|")
    duration: int | None = None
    try:
        seconds = float(raw_duration.strip())
        if 0 < seconds < 10_000_000:
            duration = int(round(seconds))
    except ValueError:
        pass
    return language.strip(), duration


def detect_remote(video_id: str, timeout: int = 30) -> str | None:
    """Real audio language reported by YouTube, or ``None`` if unavailable.

    Returns the raw value (``'en-US'``, ``'hi'``, ``'NA'``) so the caller can
    tell "unknown" from "lookup failed". A failed lookup is not cached.
    """
    meta = detect_meta(video_id, timeout)
    return None if meta is None else meta[0]
