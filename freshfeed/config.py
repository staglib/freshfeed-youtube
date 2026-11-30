"""Configuration: defaults, file loading, and path resolution."""

from __future__ import annotations

import os
import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BUCKETS = [
    {"name": "longform", "query": "documentary essay"},
    {"name": "technical", "query": "technical deep dive"},
]


@dataclass
class Bucket:
    name: str
    query: str


@dataclass
class BandsConfig:
    enabled: bool = True
    depth: int = 30
    adjacent: int = 12
    novel: int = 8
    novel_enabled: bool = False
    discovery_floor: int = 10
    pool_a_min_pct: float = 0.5
    per_query_week_cap: float = 0.35
    depth_clamp: tuple[float, float] = (0.20, 0.60)
    novel_clamp: tuple[float, float] = (0.05, 0.25)


@dataclass
class DiscoverConfig:
    generated: bool = True
    max_queries: int = 24
    min_depth_queries: int = 6
    min_bridge_queries: int = 6
    min_probe_queries: int = 4
    gl_pool: list[str] = field(default_factory=lambda: ["US", "DE", "JP", "BR"])
    last_hour_slices: int = 2
    request_delay: float = 1.2
    request_jitter: float = 1.8
    request_budget: int = 40


@dataclass
class ExpandConfig:
    enabled: bool = True
    seeds: int = 20
    max_candidates: int = 400
    require_unseen_channel: bool = True


@dataclass
class FiltersConfig:
    """Language allow-list for served items. Empty = no filtering."""

    languages: list[str] = field(default_factory=list)
    # Ask yt-dlp for the real audio language. Titles cannot tell: Hindi and
    # Polish channels frequently publish English titles.
    verify_with_ytdlp: bool = True
    ytdlp_timeout: int = 30
    # Paced lookups plus a cooldown after an explicit block: a burst of 50
    # unpaced calls is what got this IP throttled on 2026-11-30.
    verify_delay: float = 2.0
    block_cooldown_h: float = 6.0


@dataclass
class FeedbackConfig:
    """How many 👎 before a channel is muted.

    One click must never silence a channel: a 👎 is "not this one" plus a penalty,
    and the channel is only muted once it has ``mute_after`` more downs than ups.
    """

    mute_after: int = 3


@dataclass
class DupConfig:
    """Near-duplicate / same-theme suppression.

    ``enabled = False`` is deliberate: the gate ships dark. It still measures
    what it would have dropped and reports it as a warning, so the thresholds can
    be judged against a real day before anything is refused.
    """

    enabled: bool = False
    dark: bool = True
    lookback_days: int = 14
    cosine: float = 0.18
    trigram: float = 0.12
    theme_cap: int = 2


@dataclass
class QualityConfig:
    """Channel-quality weighting (design A: display order + a poor-channel guard).

    ``poor_below`` only applies to a channel whose score rests on at least
    ``poor_min_coverage`` of the available weight, so a single guessed input can
    never cost a channel a slot.
    """

    enabled: bool = True
    poor_below: float = 0.25
    poor_min_coverage: float = 0.5
    refresh_days: int = 90
    max_lookups: int = 10
    subs_weight: float = 0.6
    age_weight: float = 0.2
    cross_weight: float = 0.2


@dataclass
class TelemetryConfig:
    enabled: bool = True
    sample_ms: int = 1000
    min_session_s: int = 5
    count_as_watched_s: int = 30
    count_as_watched_frac: float = 0.5
    port: int = 0  # explicit override for testing; 0 = read DevToolsActivePort


@dataclass
class Config:
    target_items: int = 12
    max_per_channel: int = 1
    max_per_bucket: int = 8
    max_age_days: int = 14
    min_unwatched_pct: float = 0.5
    lookback_days: int = 90
    max_channels_per_run: int = 150
    max_watched_channels: int = 150
    request_delay: float = 1.2
    fetch_timeout: int = 15
    daily_budget: int = 250
    api_enabled: bool = False
    api_key_file: str = "~/.config/freshfeed/api_key"
    freetube_push: bool = False
    freetube_playlist: str = "FreshFeed"
    freetube_keep: int = 7
    discover_enabled: bool = True
    discover_range: str = "week"
    output_dir: str = "~/.local/share/freshfeed/out"
    db_path: str = "~/.local/state/freshfeed/feed.db"
    config_path: str = "~/.config/freshfeed/config.toml"
    buckets: list[Bucket] = field(default_factory=list)
    bands: BandsConfig = field(default_factory=BandsConfig)
    discover: DiscoverConfig = field(default_factory=DiscoverConfig)
    expand: ExpandConfig = field(default_factory=ExpandConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    quality: QualityConfig = field(default_factory=QualityConfig)
    dup: DupConfig = field(default_factory=DupConfig)
    feedback: FeedbackConfig = field(default_factory=FeedbackConfig)

    def path(self, value: str) -> Path:
        return Path(os.path.expanduser(value))


def default_config_text() -> str:
    return """# FreshFeed configuration. Edit, then re-run `freshfeed run`.
[general]
target_items = 12
max_per_channel = 1
max_per_bucket = 8
max_age_days = 14
min_unwatched_pct = 0.5
lookback_days = 90

[filters]
# Language allow-list for served videos. Empty = no filter.
# Codes: "en" (English), "ar" (Arabic).
# Titles are only a first guess; each day's picks are then checked against
# YouTube's real audio language with yt-dlp (cached in the `video_lang` table).
languages = []
verify_with_ytdlp = true
ytdlp_timeout = 30
# Paced, and stopped for block_cooldown_h after YouTube refuses this IP.
verify_delay = 2.0
block_cooldown_h = 6.0

[collect]
max_channels_per_run = 150
max_watched_channels = 150
request_delay = 1.2
fetch_timeout = 15
# Hard cap on YouTube requests per local day, across discovery + RSS + expand.
# A burst of requests from one IP is what gets that IP throttled, and the
# throttle then breaks playback in FreeTube. Repeated runs on the same day stop
# fetching once this is spent.
daily_budget = 250

[feedback]
# A 👎 dismisses that video and counts against the channel. The channel is only
# muted once it has this many more downs than ups, so one click never silences it.
mute_after = 3

[dup]
# Near-duplicate / same-theme suppression. Ships DARK: enabled = false measures
# what it would drop and reports it, but refuses nothing. Run `freshfeed
# dup-report` to see the pairs, then set enabled = true to enforce.
enabled = false
lookback_days = 14
cosine = 0.18
trigram = 0.12
theme_cap = 2

[quality]
# Channel quality. Subscribers come from the channel page (one cached request
# per channel), channel age is a lower bound from the oldest video we have, and
# cross-links count how many seeds surfaced the channel. It orders the page and
# can cost a measured-poor channel the last slot; it never boosts a big channel.
enabled = true
poor_below = 0.25
poor_min_coverage = 0.5
refresh_days = 90
max_lookups = 10
subs_weight = 0.6
age_weight = 0.2
cross_weight = 0.2

[api]
enabled = false
key_file = "~/.config/freshfeed/api_key"

[freetube]
# Add today's picks as a playlist in FreeTube. Only runs when FreeTube is closed.
push = false
playlist = "FreshFeed"
keep = 7

[output]
dir = "~/.local/share/freshfeed/out"
db_path = "~/.local/state/freshfeed/feed.db"

[discover]
# Search YouTube for each bucket below. No API key needed.
enabled = true
date_range = "week"

[[buckets]]
name = "longform"
query = "video essay documentary"

[[buckets]]
name = "technical"
query = "technical deep dive"

[[buckets]]
name = "linux"
query = "linux desktop tutorial"

[[buckets]]
name = "history"
query = "history documentary"

[[buckets]]
name = "science"
query = "science explained"

[[buckets]]
name = "craft"
query = "restoration repair workshop"

[[buckets]]
name = "cooking"
query = "cooking from scratch"

[[buckets]]
name = "music"
query = "music production breakdown"
"""


DEFAULT_CONFIG_PATH = "~/.config/freshfeed/config.toml"


class ConfigError(RuntimeError):
    """A configuration path was given explicitly but could not be used."""


def _pair(value) -> tuple[float, float]:
    """Normalise a TOML array or tuple into a (lo, hi) float pair."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return (float(value[0]), float(value[1]))
    return (0.0, 0.0)


def load(path: str | None = None) -> Config:
    """Load config, writing a default file only when no explicit path is given.

    An explicit path that does not exist is an error: silently falling back to
    the default file would point a caller at live state they did not ask for.
    """
    explicit = path is not None
    cfg_path = Path(os.path.expanduser(path or DEFAULT_CONFIG_PATH))
    if not cfg_path.exists():
        if explicit:
            raise ConfigError(f"config file not found: {cfg_path}")
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(default_config_text(), encoding="utf-8")

    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    general = raw.get("general", {})
    collect = raw.get("collect", {})
    api = raw.get("api", {})
    freetube = raw.get("freetube", {})
    output = raw.get("output", {})
    discover_raw = raw.get("discover", {})
    bands_raw = raw.get("bands", {})
    expand_raw = raw.get("expand", {})
    telemetry_raw = raw.get("telemetry", {})
    filters_raw = raw.get("filters", {})
    quality_raw = raw.get("quality", {})
    dup_raw = raw.get("dup", {})
    feedback_raw = raw.get("feedback", {})

    buckets = [
        Bucket(name=b.get("name", "untitled"), query=b.get("query", ""))
        for b in raw.get("buckets", [])
        if b.get("query")
    ] or [Bucket(**b) for b in DEFAULT_BUCKETS]

    cfg = Config(
        target_items=int(general.get("target_items", 12)),
        max_per_channel=int(general.get("max_per_channel", 1)),
        max_per_bucket=int(general.get("max_per_bucket", 8)),
        max_age_days=int(general.get("max_age_days", 14)),
        min_unwatched_pct=float(general.get("min_unwatched_pct", 0.5)),
        lookback_days=int(general.get("lookback_days", 90)),
        max_channels_per_run=int(collect.get("max_channels_per_run", 150)),
        max_watched_channels=int(collect.get("max_watched_channels", 150)),
        request_delay=float(collect.get("request_delay", 1.2)),
        fetch_timeout=int(collect.get("fetch_timeout", 15)),
        daily_budget=int(collect.get("daily_budget", 250)),
        api_enabled=bool(api.get("enabled", False)),
        api_key_file=str(api.get("key_file", "~/.config/freshfeed/api_key")),
        freetube_push=bool(freetube.get("push", False)),
        freetube_playlist=str(freetube.get("playlist", "FreshFeed")),
        freetube_keep=int(freetube.get("keep", 7)),
        discover_enabled=bool(discover_raw.get("enabled", True)),
        discover_range=str(discover_raw.get("date_range", "week")),
        output_dir=str(output.get("dir", "~/.local/share/freshfeed/out")),
        db_path=str(output.get("db_path", "~/.local/state/freshfeed/feed.db")),
        config_path=str(cfg_path),
        buckets=buckets,
        bands=BandsConfig(
            enabled=bool(bands_raw.get("enabled", True)),
            depth=int(bands_raw.get("depth", 30)),
            adjacent=int(bands_raw.get("adjacent", 12)),
            novel=int(bands_raw.get("novel", 8)),
            novel_enabled=bool(bands_raw.get("novel_enabled", False)),
            discovery_floor=int(bands_raw.get("discovery_floor", 10)),
            pool_a_min_pct=float(bands_raw.get("pool_a_min_pct", 0.5)),
            per_query_week_cap=float(bands_raw.get("per_query_week_cap", 0.35)),
            depth_clamp=_pair(bands_raw.get("depth_clamp", (0.20, 0.60))),
            novel_clamp=_pair(bands_raw.get("novel_clamp", (0.05, 0.25))),
        ),
        discover=DiscoverConfig(
            generated=bool(discover_raw.get("generated", True)),
            max_queries=int(discover_raw.get("max_queries", 24)),
            min_depth_queries=int(discover_raw.get("min_depth_queries", 6)),
            min_bridge_queries=int(discover_raw.get("min_bridge_queries", 6)),
            min_probe_queries=int(discover_raw.get("min_probe_queries", 4)),
            gl_pool=list(discover_raw.get("gl_pool", ["US", "DE", "JP", "BR"])),
            last_hour_slices=int(discover_raw.get("last_hour_slices", 2)),
            request_delay=float(discover_raw.get("request_delay", 1.2)),
            request_jitter=float(discover_raw.get("request_jitter", 1.8)),
            request_budget=int(discover_raw.get("request_budget", 40)),
        ),
        expand=ExpandConfig(
            enabled=bool(expand_raw.get("enabled", True)),
            seeds=int(expand_raw.get("seeds", 20)),
            max_candidates=int(expand_raw.get("max_candidates", 400)),
            require_unseen_channel=bool(expand_raw.get("require_unseen_channel", True)),
        ),
        telemetry=TelemetryConfig(
            enabled=bool(telemetry_raw.get("enabled", True)),
            sample_ms=int(telemetry_raw.get("sample_ms", 1000)),
            min_session_s=int(telemetry_raw.get("min_session_s", 5)),
            count_as_watched_s=int(telemetry_raw.get("count_as_watched_s", 30)),
            count_as_watched_frac=float(
                telemetry_raw.get("count_as_watched_frac", 0.5)
            ),
            port=int(telemetry_raw.get("port", 0)),
        ),
        filters=FiltersConfig(
            languages=[str(x).lower() for x in filters_raw.get("languages", [])],
            verify_with_ytdlp=bool(filters_raw.get("verify_with_ytdlp", True)),
            ytdlp_timeout=int(filters_raw.get("ytdlp_timeout", 30)),
            verify_delay=float(filters_raw.get("verify_delay", 2.0)),
            block_cooldown_h=float(filters_raw.get("block_cooldown_h", 6.0)),
        ),
        quality=QualityConfig(
            enabled=bool(quality_raw.get("enabled", True)),
            poor_below=float(quality_raw.get("poor_below", 0.25)),
            poor_min_coverage=float(quality_raw.get("poor_min_coverage", 0.5)),
            refresh_days=int(quality_raw.get("refresh_days", 90)),
            max_lookups=int(quality_raw.get("max_lookups", 10)),
            subs_weight=float(quality_raw.get("subs_weight", 0.6)),
            age_weight=float(quality_raw.get("age_weight", 0.2)),
            cross_weight=float(quality_raw.get("cross_weight", 0.2)),
        ),
        dup=DupConfig(
            enabled=bool(dup_raw.get("enabled", False)),
            dark=bool(dup_raw.get("dark", True)),
            lookback_days=int(dup_raw.get("lookback_days", 14)),
            cosine=float(dup_raw.get("cosine", 0.18)),
            trigram=float(dup_raw.get("trigram", 0.12)),
            theme_cap=int(dup_raw.get("theme_cap", 2)),
        ),
        feedback=FeedbackConfig(
            mute_after=int(feedback_raw.get("mute_after", 3)),
        ),
    )
    # Knob overrides live in the database, so they only apply when this config
    # actually owns a database: the default config, or one that names its own
    # output.db_path. A throwaway config must never inherit the live knobs.
    return apply_overrides(cfg, use_db=(not explicit) or ("db_path" in output))


# Knobs the local page may change. Everything else stays a file edit.
KNOBS = {
    "bands.depth": int,
    "bands.adjacent": int,
    "bands.novel": int,
    "bands.discovery_floor": int,
    "bands.depth_clamp": _pair,
    "general.target_items": int,
    "general.max_per_channel": int,
}


KNOB_RANGES = {
    "general.target_items": (1, 200),
    "general.max_per_channel": (1, 20),
    "bands.depth": (0, 200),
    "bands.adjacent": (0, 200),
    "bands.novel": (0, 200),
    "bands.discovery_floor": (0, 100),
}


def validate_knob(name: str, raw):
    """Cast and range-check a knob value, or raise ValueError.

    An unparseable clamp tuple used to cast to (0.0, 0.0) and return 200 OK,
    which silently zeroed the band thresholds. Every knob now has a domain.
    """
    caster = KNOBS.get(name)
    if caster is None:
        raise ValueError(f"unknown knob: {name}")
    if caster is _pair:
        pair = _pair(raw)
        lo, hi = pair
        if not (0.0 <= lo < hi <= 1.0):
            raise ValueError(f"{name} needs 0 <= lo < hi <= 1, got {raw!r}")
        return pair
    if isinstance(raw, bool):
        raise ValueError(f"{name} needs a number, got {raw!r}")
    try:
        value = caster(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name} needs a number, got {raw!r}") from None
    lo, hi = KNOB_RANGES[name]
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}, got {value}")
    return value


def override_key(name: str) -> str:
    return f"override:{name}"


def apply_overrides(cfg: Config, use_db: bool = True) -> Config:
    """Apply knob overrides recorded in the database, if there is one.

    The TOML file stays the baseline; a knob changed from the local page is
    stored as ``override:<name>`` in the ``rules`` table so there is an audit
    trail and `freshfeed knobs --reset` can drop it without editing the file.
    """
    if not use_db:
        return cfg
    db_path = Path(os.path.expanduser(cfg.db_path))
    if not db_path.exists():
        return cfg
    try:
        conn = __import__("sqlite3").connect(db_path)
        conn.row_factory = __import__("sqlite3").Row
        rows = conn.execute(
            "SELECT key, value FROM rules WHERE key LIKE 'override:%'"
        ).fetchall()
        conn.close()
    except Exception:  # noqa: BLE001 - a missing/locked db must not break config
        return cfg
    for row in rows:
        name = row["key"].split(":", 1)[1]
        caster = KNOBS.get(name)
        if caster is None:
            continue
        try:
            # Re-validate as well as re-cast: a row edited by hand must not
            # bypass the domain the API enforces.
            value = validate_knob(name, json.loads(row["value"]))
        except (TypeError, ValueError):
            continue
        section, _, field_name = name.partition(".")
        target = cfg.bands if section == "bands" else cfg
        setattr(target, field_name, value)
    return cfg
