# freshfeed-youtube

A personal, local feed of YouTube videos that are provably new to one viewer.
YouTube is used as a video host; novelty is enforced by local rule, not by asking
the recommendation system for it.

Status: **Phase 1 closed 2026-11-29 — live and unattended.** See
`CLOSEOUT-PHASE-1.md` and `verification-phase1-20261129.md`.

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
| `CLOSEOUT-PHASE-1.md` | Phase closeout: delivered, runbook, limits, rollback |
| `verification-phase1-20261129.md` | Test and live-state evidence |
| `SPEC.md` | The specification: sources, schema, pipeline, failure model, acceptance tests |
| `DECISIONS.md` | Decision record: design choices, review verdicts, corrections |
| `freshfeed/` | The program (stdlib Python) |
| `bin/` | `freshfeed` (run from anywhere) and `freshfeed-open` (push, then FreeTube) |
| `systemd/` | Unit and timer to copy into `~/.config/systemd/user` |
| `tools/` | `measure_takeout.py` — baseline metrics from a Takeout export |
| `tests/` | 28 unit tests and the RSS fixture |
| `README.md` | This file |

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

The seed comes from a Google Takeout export: `watch-history.html` plus
`subscriptions.csv`. The export is private and is processed locally; only video IDs,
timestamps and channel IDs are retained. It is not copied into this project.

Note: Google produced **HTML** even though JSON was selected. The parser handles both.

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
python3 -m freshfeed verify      # asserts the hard guarantees, exits 1 on failure
python3 -m freshfeed add-channel https://www.youtube.com/channel/UC...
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

## Status

**Phase 1 closed 2026-11-29.** Live and unattended.

- 28 unit tests green; `verify` green on all four guarantees.
- 2,956 channels known (469 active), 6,983 videos stored, 50 served today,
  52% from never-watched channels.
- Discovery: 8 buckets, ~100 new videos per morning, no API key.
- FreeTube: `FreshFeed <date>` playlist (50) plus 133 never-watched subscriptions.
- Timer next run 06:30, `Persistent=true`.

Deferred (see `CLOSEOUT-PHASE-1.md`): per-bucket minimum quotas, the optional Data API
path, a local dismissal UI, FreeTube `history.db` cross-check, phone/TV delivery.

## Tests

```fish
python3 -m unittest discover -s tests
```

## Install contract

The project folder is referenced by absolute path in three places, because a timer
and a desktop launcher cannot guess it:

- `~/.config/systemd/user/freshfeed.service` — `WorkingDirectory`
- `~/.local/share/applications/freetube-freshfeed.desktop` — `Exec`
- `~/.local/share/applications/freshfeed.desktop` — `Exec`

`bin/freshfeed-open` resolves its own location, so the launcher survives a move.
If you move or rename the folder, re-run the timer install (below) and edit the two
desktop files. Nothing else depends on the location.

## Constraints

- Single user, single desktop. No service, no web app, no multi-user.
- No downloading or archiving. YouTube account is never used.
- FreeTube's databases are written only while the app is closed, always with a
  backup and a read-back check; the guard refuses otherwise.
- Every source may fail; the run must still produce a feed or a clear reason it could not.

## Git

Not authorized. Nothing to push; this is a local tool until the user says otherwise.
