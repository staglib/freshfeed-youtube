# freshfeed-youtube

A personal, local feed of YouTube videos that are provably new to one viewer.
YouTube is used as a video host; novelty is enforced by local rule, not by asking
the recommendation system for it.

Status: **Phase 2 closed 2026-11-30 — bands, generated queries, related expansion and
watch telemetry.** Phase 1 closeout is `CLOSEOUT-PHASE-1.md`; Phase 2 closeout is
`CLOSEOUT-PHASE-2.md`; the Phase 2 design and its three review rounds are
`PHASE-2-PROPOSAL.md` (rev 4, signed off).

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
| `bin/` | `freshfeed`, `freshfeed-open` (push, then FreeTube), `freshfeed-telemetry` |
| `systemd/` | Units and timer to copy into `~/.config/systemd/user` |
| `tools/` | `measure_takeout.py` — baseline metrics from a Takeout export |
| `tests/` | 144 unit tests plus RSS and `next` fixtures |
| `README.md` | This file |

Inside `freshfeed/`, Phase 2 added `corpus.py` (affinity), `bands.py` (quota ledger),
`queries.py` (generated searches), `expand.py` (related videos), `cdp.py` +
`telemetry.py` (the sidecar) and `report.py`.

Live data is **not** kept here:

- config `~/.config/freshfeed/config.toml`
- database `~/.local/state/freshfeed/feed.db`
- output `~/.local/share/freshfeed/out/` (`today.html`, `latest.json`,
  `discovery-subscriptions.csv`), push log beside the database

## Runtime and dependencies

- Python 3.11+ (runs on 3.14), stdlib only — no venv, no third-party packages.
- `sqlite3` CLI present for inspection; `mpv` present but unused.
- FreeTube **is installed**: v0.26.0 Beta, `/usr/bin/freetube` (native package, not Flatpak).
  Data lives in `~/.config/FreeTube/` (`playlists.db`, `profiles.db`, `history.db`, …),
  stored as NeDB newline-delimited JSON. The tool writes playlists and subscriptions
  only while FreeTube is closed.
- `yt-dlp` is **not installed** and is not required; the page links open in FreeTube.
- systemd user timer, not cron; `Persistent=true` covers missed runs after suspend.

## Data

The seed comes from a Google Takeout export: `watch-history.html`,
`search-history.html` and `subscriptions.csv`. The export is private and is processed
locally; only video IDs, timestamps and channel IDs are retained. It is not copied
into this project.

Note: Google produced **HTML** even though JSON was selected. The parser handles both.

Phase 2 also reads, read-only, FreeTube's own `history.db` (titles and descriptions)
and `subscription-cache.db` (videos already fetched, which are ingested as
`freetube_cache` and never counted as discovery).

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

# run the discovery buckets now (no API key needed)
python3 -m freshfeed discover

# add the never-watched channels to FreeTube profiles (FreeTube must be closed)
python3 -m freshfeed subscribe

# push today's picks into FreeTube as a playlist (FreeTube must be closed)
python3 -m freshfeed push
python3 -m freshfeed push --dry-run
python3 -m freshfeed push --force   # only if you accept it may be overwritten

# inspect
python3 -m freshfeed stats
python3 -m freshfeed verify      # 10 checks, exits 1 on failure
python3 -m freshfeed add-channel https://www.youtube.com/channel/UC...

# phase 2: see and explain the day's generated queries
python3 -m freshfeed queries --explain
python3 -m freshfeed affinity --rebuild   # rebuild the TF-IDF corpus, print thresholds

# related-video expansion from engaged adjacent-band items
python3 -m freshfeed expand --dry-run

# watch telemetry sidecar (FreeTube must be running with its DevTools port,
# which the launcher sets). `--once` samples briefly and exits.
python3 -m freshfeed telemetry --once

# per-band attention, per-bucket yield, discovery funnel
python3 -m freshfeed report --days 7
```

First run writes `~/.config/freshfeed/config.toml` with defaults; edit it and re-run.
The page lands at `~/.local/share/freshfeed/out/today.html`; open it and click a title
to hand the video to FreeTube. Re-running the same day tops the list up to
`target_items` instead of replacing it.

### Timer

```fish
mkdir -p ~/.config/systemd/user
cp systemd/freshfeed.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now freshfeed.timer
systemctl --user list-timers freshfeed.timer
```

Undo with `systemctl --user disable --now freshfeed.timer`.

### Telemetry sidecar

The daily run cannot see what you actually watch. The sidecar attaches to FreeTube's
DevTools port and records per-video `played_s`, `coverage_s`, `seeks`, `pauses` and
completion into `watch_sessions`.

```fish
cp systemd/freshfeed-telemetry.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now freshfeed-telemetry
systemctl --user status freshfeed-telemetry
```

FreeTube must be started through the launcher, which passes
`--remote-debugging-port=0`; Chromium writes the chosen port to
`~/.config/FreeTube/DevToolsActivePort` and binds **127.0.0.1 only**. A debugger
attached to the renderer can run JavaScript as you, so the port exists only while
the app runs, only on loopback, and only if you launch it that way. Undo by disabling
the unit and removing the flag from `bin/freshfeed-open`.

## Status

**Phase 2 closed 2026-11-30.** 144 tests green, `verify` 10/10. See
`CLOSEOUT-PHASE-2.md` for the full record.

- Selection is a budget ledger: depth / adjacent / novel quotas with a global
  discovery floor, pool A ≥ 50%, and a per-query weekly cap. Novel is armed only, and
  only for items whose provenance is a corpus-derived query.
- Discovery is generated from the owner's own corpus: depth, PMI bridge and
  out-of-region/probe families, plus one-hop related expansion that keeps only
  channels not already followed.
- Watch telemetry records what actually got played (played/coverage/seek/pause), so
  `report` can show per-band attention instead of guessing.
- Anti-poisoning: a hard per-day request budget and gentle pacing, so the feed's own
  fetching stops greylisting the IP and breaking FreeTube playback.

FreeTube playback (the "SABR reload" loop) was diagnosed as YouTube greylisting the
Starlink egress IP for the WEB client; the owner accepted the current state — the
"blocked IP" banner still appears but video plays fine — and no further FreeTube or
Proton changes will be made. Details in `CLOSEOUT-PHASE-2.md` and `BACKLOG.md`.

Still deferred: Phase 3 (knobs in a UI), an in-app dismiss control, phone/TV
delivery, and the FreeTube upstream telemetry hook (see `BACKLOG.md`).

## Tests

```fish
python3 -m unittest discover -s tests
```

## Install contract

The project folder is referenced by absolute path in five places, because a timer
and a desktop launcher cannot guess it:

- `~/.config/systemd/user/freshfeed.service` — `WorkingDirectory`
- `~/.config/systemd/user/freshfeed-telemetry.service` — `WorkingDirectory`, `ExecStart`
- `~/.local/share/applications/freetube-freshfeed.desktop` — `Exec`
- `~/.local/share/applications/freshfeed-play.desktop` — `Exec`, `Icon` (points at
  `bin/freshfeed` and `assets/freshfeed-play.svg`)
- `~/.local/share/applications/freshfeed.desktop` — `Exec`

`bin/freshfeed-open` resolves its own location, so the launcher survives a move.
If you move or rename the folder, re-run the unit installs (above) and edit the three
desktop files. Nothing else depends on the location.

## Constraints

- Single user, single desktop. No service, no web app, no multi-user.
- No downloading or archiving. YouTube account is never used.
- FreeTube's databases are written only while the app is closed, always with a
  backup and a read-back check; the guard refuses otherwise.
- Every source may fail; the run must still produce a feed or a clear reason it could not.
- The telemetry sidecar needs a loopback DevTools port on FreeTube. That is a real
  exposure (an attached debugger can run JavaScript as you) and is accepted only while
  the app runs, only on 127.0.0.1, and only when launched through the launcher.

## Git

Authorized 2026-11-29 by the owner; made public 2026-11-30 under the MIT License
(`LICENSE`). Remote: `https://github.com/staglib/freshfeed-youtube` (branch `main`).
Commit per stage with the verification result in the message; never commit a change
that fails `verify`.
