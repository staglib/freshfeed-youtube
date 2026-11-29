# Phase 1 closeout — freshfeed-youtube

Closed: 2026-11-29 · Status: **live, unattended, monitored by its own checks**

## What this phase was for

Stop YouTube serving the same videos by replacing its recommendation surface with a
local one that enforces novelty as a rule. YouTube is used only as a video host.

## Delivered

| Area | State |
|---|---|
| Ingestion | Channel RSS (469 active channels, 150/day rotation) |
| Discovery | 8 query buckets via YouTube search, date-windowed, no API key |
| Dedupe | 4 layers: watched, saved (playlists/Watch Later), served, dismissed |
| Selection | 50 items/day, 1/channel/day, 8/bucket, ≥50% from never-watched channels |
| Output | `today.html`, `latest.json`, FreeTube playlist, FreeTube subscriptions |
| Scheduling | systemd user timer, 06:30 daily, `Persistent=true` |
| Self-check | `verify` asserts all four guarantees; `stats` for state |
| Tests | 28, all passing |

## Verified

See `verification-phase1-20261129.md`: tests, `verify` green, live counts, timer
scheduled, playlist and subscriptions confirmed inside the running app.

## Operating runbook

```fish
cd ~/Documents/opencode-projects/freshfeed-youtube

python3 -m freshfeed run            # do it now (discovery + RSS + select + push)
python3 -m freshfeed verify         # guarantees; exits 1 on failure
python3 -m freshfeed stats          # what is stored
python3 -m freshfeed today          # today's items with ids
python3 -m freshfeed dismiss <id>   # never offer again
python3 -m freshfeed discover       # run the buckets without the rest
systemctl --user list-timers freshfeed.timer
```

Automatic: 06:30 daily. It writes the FreeTube playlist only if FreeTube is closed;
if it is open, the run logs `skipped` and the page still works.

**Open FreeTube through the launcher** (`FreeTube (FreshFeed)` in the app menu) so
today's playlist is written *before* the app starts.

## Where things live

| Thing | Path |
|---|---|
| Source | `~/Documents/opencode-projects/freshfeed-youtube/` |
| Config | `~/.config/freshfeed/config.toml` |
| Database | `~/.local/state/freshfeed/feed.db` |
| Output | `~/.local/share/freshfeed/out/` |
| Push log | `~/.local/state/freshfeed/push.log` |
| Units | `~/.config/systemd/user/freshfeed.{service,timer}` |
| Entries | `~/.local/share/applications/{freshfeed,freetube-freshfeed}.desktop` |

## Known limits

1. **Impressions are unknowable.** What YouTube showed and the user scrolled past is
   not exported. Layers 1–4 are proxies; only "served" is exact, and only for this
   tool's own page.
2. **FreeTube's files are a private format.** NeDB JSON, no compatibility contract.
   Writes are refused while the app runs, backed up, verified after write, and pruned
   to three backups. A schema change would make the playlist silently absent, not
   corrupt the app.
3. **Pool A is finite.** 266 never-watched channels with candidates; at 25/day the
   50% rule leans on discovery to replenish. If it thins, `verify` fails loudly.
4. **30-day age window.** Older-but-unseen videos are deliberately excluded.
5. **Science bucket is weak** (1 result); query needs sharpening.

## Deferred

- Per-bucket *minimum* quotas (e.g. at least one item from every bucket).
- The optional YouTube Data API path (code exists as config, unused — discovery needs
  no key).
- Local web UI for dismissing from the page (currently CLI).
- FreeTube `history.db` cross-check (`origin='freetube'`).
- Phone/TV delivery.
- Thumbnails in the FreeTube playlist entries (FreeTube fetches them itself).

## Rollback

```fish
systemctl --user disable --now freshfeed.timer
rm -f ~/.config/systemd/user/freshfeed.{service,timer}
rm -f ~/.local/share/applications/{freshfeed,freetube-freshfeed}.desktop
# data can stay, or:
rm -rf ~/.local/state/freshfeed ~/.local/share/freshfeed ~/.config/freshfeed
```

FreeTube: delete the `freshfeed-*` documents from `~/.config/FreeTube/playlists.db`,
or restore `playlists.db.bak-*` / `profiles.db.bak-*` (three kept).

Nothing outside these paths was modified. No Git repository, no remote.

## Review trail

Four review rounds by `deepseek/deepseek-v4-pro#high` (architecture, design sign-off,
code, end-to-end). Findings and fixes: `DECISIONS.md`. Nothing above LOW remains open.
