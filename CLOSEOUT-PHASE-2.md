# Phase 2 closeout — freshfeed-youtube

Closed: 2026-11-30 · Status: **live, attended, monitored by its own checks**

## What this phase was for

Turn selection from a flat quota into an allocation that follows what the viewer
actually watches, and close the loop with real watch data. Phase 1 proved *that* a
novel feed could be built; Phase 2 makes it *responsive*: the feed learns the viewer's
affinity from their own history, allocates slots across depth / adjacent / novel bands,
broadens the candidate pool through generated queries and related expansion, and —
for the first time — records what actually got watched instead of guessing.

## Delivered

| Area | State |
|---|---|
| Affinity corpus | TF-IDF over Takeout history + FreeTube `history.db` titles (`corpus.py`, `affinity --rebuild`) |
| Band ledger | depth 30 / adjacent 12 / novel 8 slots, one fill-up pass (`bands.py`) |
| Discovery floor | ≥10 of 50 slots from outside subscriptions, enforced by `verify` V5 |
| Generated queries | depth / PMI-bridge / out-of-region+probe families from the corpus (`queries.py`, `queries --explain`) |
| Related expansion | one-hop `next` results, keeps only channels not already followed (`expand.py`) |
| Watch telemetry | CDP sidecar records `played_s`, `coverage_s`, `seeks`, `pauses`, completion (`cdp.py`, `telemetry.py`) |
| Weekly report | per-band attention, per-bucket yield, discovery funnel (`report.py`, `report --days 7`) |
| Verify coverage | V5–V9 added: discovery reaches feed, band split, pool-A interaction, query concentration, threshold sanity, telemetry liveness |
| Anti-poisoning | per-day request budget (`collect.daily_budget` 250) + gentler pacing (`request_delay` 1.2 s) shared across discovery + RSS + expand |
| Tests | 144, all passing · `verify` 10/10 green |

## Verified

`verify` 10/10 green on live data: served-before-watched, per-channel cap, pool-A
share 92% (46/50), no source errors in 24 h, V5 discovery 47 items over the week
window, band split within ±3, query concentration ok, telemetry liveness
(`history moved=True attached=True id-match 100%`).

144 tests green. Timer scheduled (09:00 daily) and the telemetry sidecar is
`active`/`enabled`.

## Operating runbook

```fish
cd ~/Documents/opencode-projects/freshfeed-youtube

python3 -m freshfeed run              # full daily run
python3 -m freshfeed verify           # 10 checks; exits 1 on failure
python3 -m freshfeed report --days 7  # attention per band, bucket yield, funnel
python3 -m freshfeed queries --explain
python3 -m freshfeed affinity --rebuild
python3 -m freshfeed expand --dry-run
python3 -m freshfeed telemetry --once  # sample the sidecar briefly
systemctl --user list-timers freshfeed.timer
systemctl --user status freshfeed-telemetry
```

Automatic: 09:00 daily (the run), plus the telemetry sidecar (persistent). Watch
through the `FreeTube (FreshFeed)` launcher so the sidecar can attach and the daily
playlist is written before the app starts.

## Where things live

Unchanged from Phase 1 (see `CLOSEOUT-PHASE-1.md`): source in
`~/Documents/opencode-projects/freshfeed-youtube/`, config
`~/.config/freshfeed/config.toml`, DB `~/.local/state/freshfeed/feed.db`, output
`~/.local/share/freshfeed/out/`. Phase 2 added the telemetry unit
`~/.config/systemd/user/freshfeed-telemetry.service` and the `bin/freshfeed-telemetry`
sidecar.

New Phase 2 config knobs (defaults): `[bands]` depth/adjacent/novel, `discovery_floor`,
`per_query_week_cap`, `depth_clamp`/`novel_clamp`; `[expand]`; `[telemetry]`
`min_session_s`/`count_as_watched_s`/`count_as_watched_frac`. The live `config.toml`
carries only the values the owner has set; the rest use these defaults.

## Known limits

1. **Telemetry is best-effort.** The sidecar only sees watches while FreeTube runs
   through the launcher with its loopback DevTools port; sessions outside that window
   are invisible, so `report` under-counts on days FreeTube was not launched that way.
2. **`report` needs sessions to say anything.** Per-band attention is empty until the
   feed has been used for a while — which is why Phase 3 is deliberately deferred.
3. **Novel band is armed but off** (`novel_enabled = False`) until bridge/probe queries
   exist and are trusted.
4. **Related expansion is one-hop and subscription-fenced** — it widens the pool, not
   the taste model.
5. **Same unknowns as Phase 1** still hold (impressions are unknowable; FreeTube's
   NeDB format is private and written only while the app is closed).

## FreeTube playback — resolved by owner, 2026-11-30

The "Reloading player according to SABR request" loop was diagnosed and closed:

- **Root cause:** YouTube greylists the machine's egress IP for the **WEB** innertube
  client (the one FreeTube's local API uses). From that IP the WEB client returns
  `UNPLAYABLE` while the IOS client returns OK. Home internet is **Starlink** (AS14593),
  a shared CGNAT IP, so its reputation is not unique to this machine.
- **Correction:** an earlier note blamed a Proton VPN datacenter IP. That was wrong and
  is retracted — the exit address was Starlink the whole time.
- **The feed's own fetching can worsen the greylist**, so the daily request budget and
  pacing above were added to stop self-poisoning.
- **Owner's decision:** playback now works — the "YouTube blocked your IP" banner still
  appears but the video plays. No further changes to FreeTube or Proton settings.
  FreeTube settings were reverted to stock (local backend); Proton split-tunnel was
  reverted to its original app list. Backups retained under `~/.config/FreeTube/` and
  `~/.config/Proton/VPN/`.

The PoToken / client-switch patch experiment (`BACKLOG.md`) is abandoned — not needed
once playback is accepted.

## Deferred

- **Phase 3 — knobs in a UI** (see `BACKLOG.md`). Blocked on: feed used for a couple
  of weeks so `report` has real per-band attention to justify the knobs.
- Per-bucket minimums, in-app dismiss, FreeTube upstream telemetry hook, publish
  `watchlog`, phone/TV delivery.

## Rollback

Same as Phase 1 (see `CLOSEOUT-PHASE-1.md`), plus the telemetry sidecar:

```fish
systemctl --user disable --now freshfeed-telemetry
systemctl --user disable --now freshfeed.timer
rm -f ~/.config/systemd/user/freshfeed{,-telemetry}.{service,timer}
```

Phase 2 is additive on the same database and config; there is no separate data to
roll back. Git history is the source-level rollback (`git log`).

## Review trail

Phase 2 built by `deepseek/deepseek-v4-pro#high` (Executor) under supervisor review,
across three implementation rounds + five correction rounds. Three adversarial
proposal rounds (36 findings) and a code sign-off preceded it; the build was
re-verified end-to-end (144 tests, `verify` 10/10). Full record: `DECISIONS.md`.
