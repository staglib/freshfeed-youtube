"""Configuration: defaults, file loading, and path resolution."""

from __future__ import annotations

import os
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
class Config:
    target_items: int = 12
    max_per_channel: int = 1
    max_per_bucket: int = 8
    max_age_days: int = 14
    min_unwatched_pct: float = 0.5
    lookback_days: int = 90
    max_channels_per_run: int = 150
    max_watched_channels: int = 150
    request_delay: float = 0.4
    fetch_timeout: int = 15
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

[collect]
max_channels_per_run = 150
max_watched_channels = 150
request_delay = 0.4
fetch_timeout = 15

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


def load(path: str | None = None) -> Config:
    """Load config, writing a default file when none exists."""
    cfg_path = Path(os.path.expanduser(path or "~/.config/freshfeed/config.toml"))
    if not cfg_path.exists():
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(default_config_text(), encoding="utf-8")

    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    general = raw.get("general", {})
    collect = raw.get("collect", {})
    api = raw.get("api", {})
    freetube = raw.get("freetube", {})
    output = raw.get("output", {})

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
        request_delay=float(collect.get("request_delay", 0.4)),
        fetch_timeout=int(collect.get("fetch_timeout", 15)),
        api_enabled=bool(api.get("enabled", False)),
        api_key_file=str(api.get("key_file", "~/.config/freshfeed/api_key")),
        freetube_push=bool(freetube.get("push", False)),
        freetube_playlist=str(freetube.get("playlist", "FreshFeed")),
        freetube_keep=int(freetube.get("keep", 7)),
        discover_enabled=bool(raw.get("discover", {}).get("enabled", True)),
        discover_range=str(raw.get("discover", {}).get("date_range", "week")),
        output_dir=str(output.get("dir", "~/.local/share/freshfeed/out")),
        db_path=str(output.get("db_path", "~/.local/state/freshfeed/feed.db")),
        config_path=str(cfg_path),
        buckets=buckets,
    )
    return cfg
