# FreshFeed — V1.1 specification

Status: **implemented; Phase 1 closed 2026-11-29.** This document remains the design
record; `CLOSEOUT-PHASE-1.md` records what was actually delivered and what was
deferred, and `verification-phase1-20261129.md` holds the evidence.
Working name: `freshfeed` (provisional; rename freely)

## Status against this spec

| Spec area | State |
|---|---|
| §6 sources T1 RSS, T2 search, T3 manual, T5 wildcard | T1 and T2 implemented; T4 Invidious dropped (not needed); T5 not built |
| §7 schema | Implemented, plus `aliases` unused and `dismissed` added |
| §8 pipeline | Implemented; discovery precedes collection; `queue.txt` not built |
| §9 config | Implemented; `[discover]` and `[freetube]` sections added |
| §10 outputs | `today.html` and `latest.json`; FreeTube playlist replaces `queue.txt` |
| §11 scheduling | systemd user timer 09:00, `Persistent=true` |
| §12 observability | `runs` table, `verify`, per-source failure strings |
| §14 acceptance | `verify` asserts 1, 2 and 4; `stats` reports the rest |

### Phase 2 (2026-11-29) — see `PHASE-2-PROPOSAL.md` rev 4

| Spec area | State |
|---|---|
| §7 schema | `videos` gains `affinity`, `band`, `bucket_kind`, `date_source`; new `searches` and `watch_sessions` |
| §8 pipeline | Selection is a quota ledger (`bands.py`); discovery queries are generated (`queries.py`); one-hop related expansion (`expand.py`) |
| §9 config | `[bands]`, `[discover]`, `[expand]`, `[telemetry]` added |
| §11 scheduling | unchanged timer; new user service `freshfeed-telemetry` |
| §12 observability | `verify` extended with V5–V9; `report` prints per-band attention and per-bucket yield |
| §16 telemetry | Per-video `played_s`, `coverage_s`, `seeks`, `pauses`, completion via CDP; no fork of FreeTube |
| §14 acceptance | Discovery floor is now a checked guarantee, not a hope |

### Phase 3 (2026-11-30) — see `CLOSEOUT-PHASE-3.md`

| Spec area | State |
|---|---|
| §7 schema | `feedback` (one current verdict per video), `config_audit`; `channels` gains quality inputs, `audio_lang`, `lang_mixed`; `videos` gains `duration_s` |
| §8 pipeline | Selection refuses named-subject duplicates, caps a genre at 2/day, excludes channels whose latest verdict is 👎, and orders by channel quality (design A) |
| §9 config | `[dup]`, `[quality]` added; `filters.verify_delay` and `block_cooldown_h`; tier-1 knobs can be overridden from the local page and are stored in `rules`, not in the file |
| §10 outputs | `today.html` gains grid, filter/sort, durations, language, context, thumbs (when served locally) and click-to-play links |
| §12 observability | Language lookups report `ok/failed/blocked`; a block sets a cooldown and one page warning; `dup-report` is the dry run for the gate |
| §13 security | The local page is loopback-only with a per-database 0600 token; writes need a header, not a URL |
| §14 acceptance | Duplicate suppression measured before it was enabled; enabling checked not to starve a 50-item day |

## 1. Problem

YouTube's home and Up Next surfaces converge on the collaborative-filter cluster nearest
the user's history. Feedback controls are channel-scoped; history resets change the input,
not the candidate pool; autoplay reinforces the current cluster per-video. The result is a
feed that reshuffles rather than refreshes.

## 2. Goal

A daily, bounded list of videos that are **provably new to this user**, sourced from outside
the subscription set, with YouTube used only as a video host. Novelty is enforced by local
rule, not by asking the platform for it.

## 3. Non-goals (V1)

- Downloading or archiving media.
- Writing to FreeTube's databases.
- Any YouTube account automation, login, or scraping of personalised surfaces.
- Beating or reverse-engineering the recommendation model.
- Multi-user support, web service, mobile app.

## 4. Constraints

- Single user, single Linux desktop (CachyOS / KDE / fish).
- Python 3.11+ (for `tomllib`), SQLite. Stdlib only for M1–M2.
- `mpv` present. `yt-dlp` and `freetube` are optional and installed separately.
- Must run unattended from a systemd user timer and never hard-fail.

## 5. Architecture

```
            ┌──────────────── sources (tiered) ────────────────┐
            │ T1 channel RSS        T2 Data API search         │
            │ T3 Hype/manual        T4 Invidious (best effort) │
            │ T5 wildcard                                       │
            └───────────────────────┬──────────────────────────┘
                                    ▼
                        collect  →  videos table
                                    ▼
              select (dedupe, quotas, 1/channel/day)
                                    ▼
        ┌───────────────┬───────────────┬─────────────────┐
        │ today.html    │ queue.txt     │ latest.json     │
        │ freetube://   │ mpv playlist  │ machine-readable│
        └───────────────┴───────────────┴─────────────────┘
                                    ▼
                    user watches → pipe records served_on
                                    ▼
                       FreeTube history.db (cross-check only)
```

## 6. Data sources

| Tier | Source | Cost | Failure behaviour |
|---|---|---|---|
| T1 | Channel RSS `youtube.com/feeds/videos.xml?channel_id=` | free, 15 entries | skip channel, log |
| T2 | Data API `search.list?order=date&publishedAfter=` | 100 queries/day | skip bucket, log |
| T3 | Manual seed list / Hype leaderboard | free | optional, skip |
| T4 | Invidious `/api/v1/channels/:id/videos`, `/search` | free, unreliable | best effort, never required |
| T5 | Wildcard: astronaut.io / petittube | free | optional, 0–1/day |

Verified properties of RSS (checked 2026-11-29):
- 15 entries maximum; incremental only, no backfill.
- Entries carry `videoId`, `title`, `published` (ISO8601 UTC), `media:statistics views`.
- A Shorts upload's `<link rel="alternate">` points at `/shorts/<id>` — reliable Shorts marker.
- No duration field (confirmed by FreeTube's own docs).
- **Gotcha:** `<yt:channelId>` is missing its `UC` prefix — a real feed returned
  `kRfArvrzheW2E7b6SVT7vQ` for channel `UCkRfArvrzheW2E7b6SVT7vQ`. Always take the id from
  `<id>yt:channel:UC…</id>`.
- A channel page embeds its own RSS link, so an `@handle` can be resolved to `UC…` with one
  fetch. (Reported by tooling guides; confirm at build before relying on it.)

## 7. Data model

Single SQLite file, WAL mode, idempotent DDL.

```sql
CREATE TABLE IF NOT EXISTS channels (
  channel_id      TEXT PRIMARY KEY,
  name            TEXT,
  origin          TEXT,     -- takeout_watch | takeout_subs | manual | query | hype
  watch_count     INTEGER DEFAULT 0,
  last_watched_at TEXT,     -- ISO8601 UTC, from Takeout; NULL = never watched
  bucket          TEXT,     -- primary bucket, so per-bucket caps apply to RSS items too
  last_polled     TEXT,     -- ISO8601 UTC
  active          INTEGER DEFAULT 1,
  added_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS aliases (
  alias      TEXT PRIMARY KEY,   -- '@handle', '/c/name', '/user/name', '/channel/UC…'
  channel_id TEXT NOT NULL,
  resolved_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
  video_id     TEXT PRIMARY KEY,
  channel_id   TEXT NOT NULL,
  title        TEXT NOT NULL,
  published_at TEXT,     -- ISO8601 UTC
  is_short     INTEGER DEFAULT 0,
  views        INTEGER,
  source       TEXT,
  bucket       TEXT,
  content_fp   TEXT,     -- advisory only: normalize(channel_id||title)
  first_seen   TEXT NOT NULL,
  served_on    TEXT,     -- local run date 'YYYY-MM-DD'
  dismissed    INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS watched (
  video_id   TEXT PRIMARY KEY,
  watched_at TEXT,
  origin     TEXT     -- takeout | served | freetube
);

CREATE TABLE IF NOT EXISTS rules (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  ts      TEXT NOT NULL,
  source  TEXT NOT NULL,
  fetched INTEGER,
  kept    INTEGER,
  error   TEXT
);
```

**Dedupe authority:** `watched` is authoritative, seeded from Takeout and appended by the
pipeline when it serves an ID. `history.db` is a cross-check that adds rows with
`origin='freetube'`; it is never required and never authoritative.

**Dedupe key:** `video_id` only. `content_fp` may flag likely reuploads for human review;
it never auto-drops.

## 8. Pipeline stages

1. **load** config, open DB, apply schema.
2. **resolve + seed** (first run or `--seed`):
   - **resolve**: every channel reference must become a bare `UC…` id before it can be
     polled. Ladder: `/channel/UC…` → take the id; `@handle`, `/c/`, `/user/` → fetch the
     channel page once and read its RSS link; unknown → skip and count as unresolved.
     Cache every mapping in `aliases`; never resolve the same alias twice.
   - **parse**: stream the history file. Auto-detect format: Google produces **HTML by
     default** even when JSON is requested — the first real export arrived as
     `watch-history.html`. Support both:
     - JSON: incremental array reader (chunked read, brace-depth scan, `raw_decode` per
       object), never `json.load` a file that can be hundreds of MB.
     - HTML: block split on `class="content-cell"`, then per block extract the first
       `watch?v=` id, the first `channel/UC…` href, and the trailing date.
     Skip blocks with no video id (removed videos, "Products: YouTube" explainers) and
     entries whose details mention Ads.
   - insert ids into `watched`; aggregate `channels.watch_count` and
     `channels.last_watched_at`.
   - parse `subscriptions.csv`; channels never watched become `origin='takeout_subs'` and
     are the strongest pool-A supply.
   - classify: top 150 by watch count become active. Channels last watched within
     `lookback_days` are pool B; the rest (including never-watched subscriptions) are
     pool A supply. Print the pool-A count and warn if it is below `2 × target_items`.
   - set `rules.seeded = 1`.
3. **collect**: poll up to `max_channels_per_run` (default 120) active channels, least
   recently polled first. Upsert videos; compute `is_short` from the `/shorts/` link.
4. **enrich** (optional): for today's query bucket(s), one Data API `search.list`
   `order=date` call each. Insert new channels discovered in results as `origin='hype'`-like
   `origin='query'` candidates (inactive until promoted).
5. **select**:
   - candidates: `served_on IS NULL`, `video_id NOT IN watched`, `dismissed=0`,
     `is_short=0`, `published_at >= now-14d`.
   - Pool A = channels whose `last_watched_at` is older than `lookback_days`, or null —
     stale history plus never-watched subscriptions, not "never watched ever".
   - Pool B = the rest.
   - take 8 from A, remainder to 15 from B; at most 1 per `channel_id`; at most
     `max_per_bucket` per bucket, where bucket =
     `COALESCE(videos.bucket, channels.bucket, 'unassigned')`; newest first within a pool.
   - if A yields less than `min_unwatched_90d_pct` of the target, widen: add T3/T4/T5
     candidates before falling back to B.
6. **render**: `today.html`, `queue.txt`, `latest.json`. Mark selected `served_on=today`.
7. **log** one `runs` row per source.

## 9. Config (`~/.config/freshfeed/config.toml`)

```toml
[general]
target_items      = 12
max_per_channel   = 1
max_per_bucket    = 3
max_age_days      = 14
min_unwatched_90d_pct = 0.5
lookback_days     = 90

[collect]
max_channels_per_run = 120

[api]
enabled   = false
key_file  = "~/.config/freshfeed/api_key"   # chmod 600; never inline

[output]
dir = "~/.local/share/freshfeed/out"

[[buckets]]
name   = "longform-tech"
query  = "technical deep dive -shorts"

[[buckets]]
name   = "documentary"
query  = "documentary essay -shorts"
```

## 10. Outputs

- `today.html` — self-contained, inline CSS, no JS. Thumbnails `i.ytimg.com/vi/<id>/mqdefault.jpg`.
  Primary link `freetube://https://youtu.be/<id>`; secondary plain URL for copy.
  Header shows run time, source health, and item counts per pool.
- `queue.txt` — one URL per line, for `mpv --playlist=queue.txt`.
- `latest.json` — the same list, machine-readable, for future clients.

## 11. Scheduling

systemd user units, not cron:

```
freshfeed.service   Type=oneshot, ExecStart=... --run
freshfeed.timer     OnCalendar=*-*-* 09:00  Persistent=true
```

`Persistent=true` covers missed runs after suspend. Failure surfaces via `systemctl --user
status freshfeed` and the stale banner in `today.html`.

## 12. Observability and degradation

- Every source run writes to `runs`, success or failure.
- A source that returns 0 for 3 consecutive days is marked degraded and its queries widen.
- `today.html` header prints `T1 ok · T2 skipped (no key) · T4 degraded`.
- Any single source failure produces an empty contribution and exit 0.
- Only a DB write failure or a missing config exits non-zero.

## 13. Security and privacy

- API key read from a 0600 file or `FRESHFEED_API_KEY`; never logged, never in config,
  never printed.
- Takeout JSON is reduced to video ID, timestamp and channel at seed time; titles are
  discarded unless needed for the advisory fingerprint.
- Outbound traffic: channel RSS, `googleapis.com` (if enabled), `i.ytimg.com` thumbnails.
  Nothing is uploaded.
- No account credentials are stored or used by the pipeline.

## 14. Acceptance criteria (day 14)

1. 10–15 items daily, zero watched or duplicate IDs — asserted by SQL, not by eye.
2. ≥50% of served items from channels with no watch in the prior 90 days — proved by query.
3. 7 consecutive unattended runs; a deliberately broken source logs and degrades, no crash.
4. Manual novelty marking over 14 days: **>60%** "YouTube would not have shown me this".
5. No manual fixes required in week 2.

## 15. Build order

| Milestone | Content | Done when |
|---|---|---|
| M1 | seed + RSS + select + `today.html` | a real page appears from real data |
| M2 | systemd timer + `runs` logging | 3 unattended mornings in a row |
| M3 | Data API enrichment + buckets | a bucket produces items RSS could not |
| M4 | health/degradation + stale banner | broken source test passes |
| M5 | `queue.txt` + mpv path | lean-back playback works |

## 16. Measured baseline — real export, 2026-11-29

First export (`takeout-20261129T201113Z-1-001.tgz`, 587 KB) parsed with
`measure.py`. HTML format; ~3 months of history.

| Metric | Value |
|---|---|
| watch events | 5,653 |
| unique videos | 5,321 |
| repeat watches | 332 (5.9%) |
| unique channels | 2,708 |
| date range | 2026-08-30 → 2026-11-29 (91 days) |
| subscriptions | 317 |
| subscriptions never watched | 133 |
| top-10 channels | 14.2% of watches |
| single top channel | 5.2% |

**Two findings that change the design:**

1. **Retention is 90 days.** The export covers exactly 91 days ending today, which is
   consistent with watch-history auto-delete at 3 months. Consequence: ">90 days" is
   structurally empty (16 channels), and `watched` can only dedupe the last 90 days.
   Older videos are invisible to the seed and would resurface. The pipeline's own
   `watched` table therefore has to accumulate from day one; the export is a starting
   point, not a history.
2. **Pool A is 133 channels, not 149 and not thousands** — it is the never-watched
   subscriptions, not stale history. That still clears the `8/day × 14` requirement of
   112, but with little slack, so query-discovered channels are load-bearing sooner than
   planned.

Repeat rate 5.9% and low channel concentration (14.2%) together say the problem is not
a channel monoculture but **the same videos resurfacing** — which is exactly the layer
this pipeline owns.

## 17. Open questions

- Does `yt-dlp`'s date-sorted search still work after YouTube's Feb 2026 patch? (test, do not assume)
- Exact `history.db` schema and whether FreeTube migrates it. (inspect before writing the reader)
- Is the Hype leaderboard reachable without the mobile app? If not, drop T3's Hype source.
- Which query buckets actually surface unseen channels? (iterate from real runs, not theory)
- Does the user want phone/TV consumption in V1 at all?
- **Handle resolution: measured, not a risk.** 5,653 events produced 2,708 distinct
  `channel/UC…` links and exactly 1 `@handle` link. The resolve ladder is still needed for
  future manual seeds, but the export itself needs almost none.
- **Pool A is 133 channels** (never-watched subscriptions) — enough for 14 days at 8/day
  with 21 to spare, so M1 must activate subscriptions, not only the top 150 watched.
- **Is watch-history auto-delete on?** 91 days of data says almost certainly yes. If an
  older Takeout exists on disk, import it to extend dedupe backwards; otherwise the first
  run starts the permanent record.

## 18. Implementation notes (2026-11-29)

Where the code differs from the text above, and why:

- **`max_age_days` default is 30, not 14.** With a 90-day history window and many
  dormant subscriptions, 14 days starved pool A. 30 days still means "recent", and
  novelty is about unseen, not fresh.
- **Serving writes to `watched` as `origin='served'`.** Dedupe then holds even if
  `served_on` were ever cleared. A later real watch upgrades the origin; `verify`
  ignores `served` when checking for watched-then-served violations.
- **404/410 is not an error.** `rss.ChannelGone` deactivates the channel and counts it
  as "gone". The `verify` health check looks at failures in the last 24 hours only.
- **The day's page is rebuilt from the database** (`picks_for_day`), not from the
  current run's picks, so a second run tops up instead of replacing it.
- **`verify` exists as a command.** It asserts the hard guarantees in SQL and exits
  non-zero on a violation; this is the day-14 acceptance check, runnable any day.
- **Channel-ID recovery** uses the canonical link, because both `<id>` and
  `<yt:channelId>` drop the `UC` prefix.
