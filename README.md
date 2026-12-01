---
status: active
summary: "Personal YouTube feed that shows only videos you have not seen; Phase 3 closed 2026-11-30, audited 2026-12-01 — click-to-play page, duplicate gate on, thumbs via a local server."
updated: 2026-12-01
---

# freshfeed-youtube

A personal, local feed of YouTube videos that are provably new to one viewer.
YouTube is used as a video host; novelty is enforced by local rule, not by asking
the recommendation system for it.

Status: **Phase 3 closed 2026-11-30 — click-to-play page, duplicate/theme gate on,
channel quality, language checks, local votes and knobs. Audited 2026-12-01; six
defects corrected, including a duplicate cut-off that never took effect.** Phase 1
closeout is `CLOSEOUT-PHASE-1.md`; Phase 2 closeout is `CLOSEOUT-PHASE-2.md`; the
design and its review rounds are `PHASE-2-PROPOSAL.md` (rev 4, signed off).

## Where to look

- [BACKLOG.md](BACKLOG.md) — open work and Phase 3 items.
- [SPEC.md](SPEC.md) — the behaviour the feed must have.
- [DECISIONS.md](DECISIONS.md) — settled design questions and their reasons.
- [CLOSEOUT-PHASE-3.md](CLOSEOUT-PHASE-3.md) — Phase 3 closeout, review rounds, rollback, limitations.
- [verification-audit-20261201.md](verification-audit-20261201.md) — independent audit of the Phase 3 claims, the six fixes it produced, and what remains unexplained.
- [CLOSEOUT-PHASE-2.md](CLOSEOUT-PHASE-2.md) — Phase 2 closeout and test evidence.
- [PHASE-2-PROPOSAL.md](PHASE-2-PROPOSAL.md) — design and review rounds (rev 4, signed off).
- [PHASE-3-PLAN.md](PHASE-3-PLAN.md) — page, duplicate gate, quality weight, language checks, and what the reviewers changed.
- [verification-phase1-20261129.md](verification-phase1-20261129.md) — Phase 1 verification record.

## Why this exists

The home feed and Up Next converge on the collaborative-filter cluster nearest the
viewer's history. Feedback controls are channel-scoped, history resets change the input
but not the candidate pool, and autoplay reinforces the current cluster per video. The
result is a feed that reshuffles instead of refreshing — and no built-in setting fixes it.

Measured on the real export (2026-11-29): 5.9% of watch events are repeats and the top
10 channels account for only 14.2% of watches. The problem is the **same videos
resurfacing**, not a channel monoculture. Dedupe is the load-bearing feature.

## Layout

| Path | What it is |
|---|---|
| `PHASE-2-PROPOSAL.md` | Phase 2 design, three review rounds, 36 findings closed |
| `PHASE-2-ARCHITECTURE.drawio` | Data-flow diagram (open in draw.io) |
| `CLOSEOUT-PHASE-1.md` | Phase 1 closeout: delivered, runbook, limits, rollback |
| `CLOSEOUT-PHASE-2.md` | Phase 2 closeout: delivered, runbook, limits, playback resolution |
| `verification-phase1-20261129.md` | Phase 1 test and live-state evidence |
| `SPEC.md` | The specification: sources, schema, pipeline, failure model, acceptance tests |
| `DECISIONS.md` | Decision record: design choices, review verdicts, corrections |
| `freshfeed/` | The program (stdlib Python) |
| `bin/` | `freshfeed` (CLI wrapper), `ff-player` (legacy FreeTube mpv shim, unused) |
| `systemd/` | Units and timer to copy into `~/.config/systemd/user` |
| `tools/` | `measure_takeout.py` — baseline metrics from a Takeout export |
| `tests/` | 144 unit tests plus RSS and `next` fixtures |
| `README.md` | This file |

Inside `freshfeed/`, Phase 2 added `corpus.py` (affinity), `bands.py` (quota ledger),
`queries.py` (generated searches), `expand.py` (related videos), `cdp.py` +
`telemetry.py` (the sidecar, now unused) and `report.py`. `lang.py` is the language
filter.

Live data is **not** kept here:

- config `~/.config/freshfeed/config.toml`
- database `~/.local/state/freshfeed/feed.db`
- output `~/.local/share/freshfeed/out/` (`today.html`, `latest.json`,
  `discovery-subscriptions.csv`), push log beside the database

## Runtime and dependencies

- Python 3.11+ (runs on 3.14), stdlib only — no venv, no third-party packages.
- `sqlite3` CLI present for inspection.
- **FreeTube was removed** 2026-11-30 (its player kept SABR-reloading on this IP).
  The feed is a static HTML page whose title links open `youtu.be` in a new browser
  tab; **Haruna** + `yt-dlp` (`~/.local/bin/yt-dlp`) is the optional in-app player,
  reached through `freshfeed play` and the "FreshFeed (Haruna)" shortcut. Haruna
  expands the generated m3u into a real playlist; `mpv --playlist` is the fallback
  when Haruna is not installed (`freshfeed play --player mpv` forces it).
- `yt-dlp` needs a JavaScript runtime for YouTube's signature challenge. This machine
  points it at Node (`~/.config/yt-dlp/config`: `--js-runtimes node`); without one
  yt-dlp warns and may drop formats. Deno, if installed, takes priority automatically.
- systemd user timer, not cron; `Persistent=true` covers missed runs after suspend.

## Data

The seed comes from a Google Takeout export: `watch-history.html`,
`search-history.html` and `subscriptions.csv`. The export is private and is processed
locally; only video IDs, timestamps and channel IDs are retained. It is not copied
into this project.

Note: Google produced **HTML** even though JSON was selected. The parser handles both.

Phase 2 could also read FreeTube's own `history.db` (titles and descriptions). FreeTube
is gone now, so this is optional: if the file is absent the corpus simply uses the
Takeout export. Its `subscription-cache.db` ingestion was **removed** on 2026-11-30 —
the file stores some durations as text (`"0:00"`), which crashed the whole run, and the
feature was pointless once FreeTube was uninstalled.

Served videos are filtered by language with `[filters] languages` (an allow-list;
here `["en", "ar"]`). Titles are the only text available before a video is served, so
the first pass is heuristic (`freshfeed/lang.py`): Arabic and any other non-Latin script
are detected by script, and Latin-script text by function words. That first pass is
biased toward keeping English — an ambiguous short title defaults to English and a
foreign winner needs ≥2 function words.

Titles cannot describe the *spoken* language (Hindi and Polish channels routinely post
English titles), so each day's picks are then verified for real: `yt-dlp --print
"%(language)s"` reads YouTube's `defaultAudioLanguage` (`en-US`, `hi`, `pl`, ...), the
answer is cached in the `video_lang` table, and anything outside the allow-list is
dismissed and replaced. Items YouTube reports as `NA` (no language) fall back to the
title heuristic, judged strictly: letters English does not use (`ą ć ę ł ń ś ź ż`,
Turkish/Czech/Hungarian marks) reject the title. Cost is about 4 s per newly served
video (≈50 per day, cached); `verify_with_ytdlp = false` turns it off.

## Usage

```fish
# one-time: import a Google Takeout export (directory or its parent)
python3 -m freshfeed seed --takeout /path/to/Takeout

# daily run: poll channels, pick, render
python3 -m freshfeed run

# render from stored data without touching the network
python3 -m freshfeed run --no-fetch

# see today's items with ids, then dismiss one you already know about
python3 -m freshfeed today
python3 -m freshfeed dismiss <video-id>
python3 -m freshfeed dismiss-channel https://www.youtube.com/channel/UC...

# lean-back playback: today's list as an m3u, opened in Haruna
# (mpv fallback; --player mpv|haruna, --limit N, --dry-run, --day)
python3 -m freshfeed play

# run the discovery buckets now (no API key needed)
python3 -m freshfeed discover

# inspect
python3 -m freshfeed stats
python3 -m freshfeed verify      # 10 checks, exits 1 on failure
python3 -m freshfeed add-channel https://www.youtube.com/channel/UC...

# phase 2: see and explain the day's generated queries
python3 -m freshfeed queries --explain
python3 -m freshfeed affinity --rebuild   # rebuild the TF-IDF corpus, print thresholds

# related-video expansion from engaged adjacent-band items
python3 -m freshfeed expand --dry-run

# per-band attention, per-bucket yield, discovery funnel
python3 -m freshfeed report --days 7
```

First run writes `~/.config/freshfeed/config.toml` with defaults; edit it and re-run.
The page lands at `~/.local/share/freshfeed/out/today.html`; open it (the **FreshFeed**
shortcut does this) and click a title to open it on YouTube in a new browser tab.
Re-running the same day tops the list up to `target_items` instead of replacing it.

The page is static and server-less. Without JavaScript it is a plain list of links;
with it, the list gains a **grid/list toggle**, **filter** and **sort** (feed order,
newest, views, channel), **copy link / copy all**, and **j/k/Enter/`/`** keyboard
navigation. Each item shows its length, verified audio language, pool and band, how it
was found (rss / discover / related), a title/history *match* score (similarity, not a
probability), and the channel's **imported Takeout history** — labelled as imported
because the feed no longer tracks live watches. Durations come free: the language check
already calls yt-dlp once per video, and the same call now prints `%(duration)s`.

### Local page: thumbs and knobs

A static file cannot record a click, so the feedback loop needs a small server:

```fish
python3 -m freshfeed serve --port 8765 --open
```

It binds **127.0.0.1 only**, reads a token from
`~/.local/state/freshfeed/web-token` (0600, created on first run) and injects it
into the page it serves. A `file://` copy of `today.html` stays a plain page: the
vote buttons are inert without that token.

- 👍 raises the channel's items' position in the next selection.
- 👎 removes the **channel** from the candidate pool — a signal about the source,
  not just the one video.
- Tier-1 knobs can be set from `/api/knobs` / `/api/knob`: the exploration triple,
  the discovery floor, the strictness clamp, `target_items` and
  `max_per_channel`. A change is stored as an override in the database (never by
  rewriting your TOML) and recorded in `config_audit`.

Right now the server exposes the API and the page's thumbs; a full settings panel
is still on the backlog.

### Language verification

Each served item's audio language is checked with yt-dlp (cached in
`video_lang`), because a title cannot tell — Hindi and Polish channels publish
English titles. Three behaviours keep that from making things worse:

- lookups are **paced** (`filters.verify_delay`, default 2 s);
- the first explicit YouTube refusal ("Sign in to confirm you're not a bot")
  **stops the batch** and sets a cooldown (`filters.block_cooldown_h`, default
  6 h). A timeout is *not* a refusal and never abandons the day's checks;
- a channel's first verified language becomes a **prior** that fills in when a
  video has no answer of its own. A contradicting video marks the channel `mixed`
  and the prior stops applying, so bilingual channels cannot hide a video.

A block or an active cooldown puts one line on the page saying the language check
is degraded, rather than silently letting titles decide.

### Channel quality

Each served channel carries a quality score built from what can actually be
measured:

| input | source | caveat |
|---|---|---|
| subscribers | the channel page (innertube), one cached request per channel | reach, not quality |
| channel age | oldest video we have stored for the channel | a **lower bound**; YouTube no longer returns the join date |
| cross-links | distinct discovery seeds that surfaced the channel (`related:<seed>`) | local SQL |

Design A, decided by the owner: the score **orders the page** (better-measured
first, newest as the tie-break) and a channel **measured** as poor loses the last
slot to any other candidate — but is still served when nothing else can fill it.
It never boosts a channel for being large, and an unmeasured channel is neither
praised nor punished: unknown inputs are left out of the mean and the result
carries a `coverage` value, so a score resting on one input is not used to judge
a channel.

`quality.max_lookups` bounds the extra requests per run; a block or an exhausted
daily budget leaves channels unmeasured and the run still succeeds. The raw
inputs are stored next to the score so the number can be explained later.

### Timer

```fish
mkdir -p ~/.config/systemd/user
cp systemd/freshfeed.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now freshfeed.timer
systemctl --user list-timers freshfeed.timer
```

Undo with `systemctl --user disable --now freshfeed.timer`.

## Status

**Phase 3 closed 2026-11-30.** 252 tests green, `verify` 10/10. See
[`CLOSEOUT-PHASE-3.md`](CLOSEOUT-PHASE-3.md). It added click-to-play links and a
thumbnail link, a duplicate/same-genre gate (enabled after a dark run), channel
quality ordering with a measured-poor guard, a block-aware language check, and a
local page for 👍/👎 plus tier-1 knobs.

**Phase 2 closed 2026-11-30.** 144 tests green, `verify` 10/10. See
`CLOSEOUT-PHASE-2.md` for the full record.

- Selection is a budget ledger: depth / adjacent / novel quotas with a global
  discovery floor, pool A ≥ 50%, and a per-query weekly cap. Novel is armed only, and
  only for items whose provenance is a corpus-derived query.
- Discovery is generated from the owner's own corpus: depth, PMI bridge and
  out-of-region/probe families, plus one-hop related expansion that keeps only
  channels not already followed.
- Anti-poisoning: a hard per-day request budget and gentle pacing, so the feed's own
  fetching stops greylisting the IP.

FreeTube was retired 2026-11-30: its player kept hitting the SABR reload loop because
YouTube greylists this IP's WEB client. The feed is now a static HTML page whose links
open YouTube in the browser (new tab), with the "FreshFeed (Haruna)" shortcut as an
optional in-app player (Haruna gets the m3u positionally and expands it into a real
playlist; mpv remains the fallback). The FreeTube-only pieces (watch telemetry sidecar,
playlist push, subscription push, launcher) were removed; `verify` now reports the
telemetry check as "skipped (telemetry disabled)".

Still deferred: Phase 3 (knobs in a UI), an in-app dismiss control, and phone/TV
delivery (see `BACKLOG.md`).

## Tests

```fish
python3 -m unittest discover -s tests
```

## Install contract

The project folder is referenced by absolute path in two places, because a timer
and a desktop launcher cannot guess it:

- `~/.config/systemd/user/freshfeed.service` — `WorkingDirectory`
- `~/.local/share/applications/freshfeed-play.desktop` — `Exec`, `Icon` (points at
  `bin/freshfeed` and `assets/freshfeed-play.svg`)

`bin/freshfeed` resolves its own location, so most uses survive a move. The `FreshFeed`
page shortcut (`freshfeed.desktop`) points at the output dir, not the project. If you
move the folder, re-run the unit install and edit `freshfeed-play.desktop`. Nothing
else depends on the location.

## Constraints

- Single user, single desktop. No service, no web app, no multi-user.
- No downloading or archiving. YouTube account is never used.
- Every source may fail; the run must still produce a feed or a clear reason it could not.

## Git

Authorized 2026-11-29 by the owner; made public 2026-11-30 under the MIT License
(`LICENSE`). Remote: `https://github.com/staglib/freshfeed-youtube` (branch `main`).
Commit per stage with the verification result in the message; never commit a change
that fails `verify`.
