# Backlog

Not started. Ordered roughly by value, not by effort. Each entry says what it is,
why it matters, and what must be true before it starts.

## Phase 3 — knobs in a UI

Captured 2026-11-29. Owner wants to **test Phase 2 first**; do not start until the
current build has been used for a couple of weeks and the per-band attention numbers
exist (the `report` command needs sessions to say anything).

Idea: every useful setting is currently a number in `~/.config/freshfeed/config.toml`.
That is fine for building, wrong for tuning. Expose the ones that change the feel of
the feed, next to the measurements that justify changing them.

### Knobs worth exposing

**Tier 1 — day-to-day**

| Knob | Effect |
|---|---|
| Exploration dose (depth / adjacent / novel triple) | the biggest lever on how the feed feels |
| Discovery floor (`bands.discovery_floor`) | how many slots must come from outside the subscriptions |
| Strictness (`depth_clamp` percentile) | one scale from "only obvious likes" to "wider" |
| Per-item actions: dismiss, dismiss channel, **more like this** | "more like this" is the one affordance every recommender has and this tool does not |

**Tier 2 — weekly**

Per-query weekly cap (`bands.per_query_week_cap`), max per channel per day
(`general.max_per_channel`), pool A minimum and lookback, expansion on/off and seed
count, and the generated-query list with provenance (pin, unpin, edit one query).

**Tier 3 — set once**

`target_items`, `max_age_days`, telemetry thresholds (`min_session_s`,
`count_as_watched_s`, `count_as_watched_frac`), scheduler pause / run-now.

### The loop that makes it worth building

`freshfeed report` already prints served / sessions / median attention per band.
Each band row should carry "more slots / fewer slots", which writes the quota
directly. That closes the loop between what is actually watched and how the feed is
allocated, which is the point of the whole project.

### Media (options, not decided)

1. **Local web UI** — stdlib `http.server`, loopback + token file, one page: feed with
   per-item actions, knobs with validation, run-now, the report. Extra always-on
   process, but settings + actions + report in one dependency-free place. Recommended.
2. **Controls injected into FreeTube via the existing CDP sidecar** — a "dismiss"
   overlay where viewing actually happens. No extra process; only works while the app
   runs; a settings panel there would be a fork by injection.
3. **CLI/TUI only** — cheapest, poorest discoverability, no feedback loop.

### Research before designing

- User-facing controls in recommenders (2023–2026 studies on sliders and transparency
  panels: what users change, what they ignore).
- **NewsBlur's intelligence trainer** and Tiny Tiny RSS filters — the closest working
  precedents for per-item "more/less like this" that feeds a model.
- How FreeTube / NewPipe / Grayjay expose settings.
- Safety: every knob change is a live config write → needs an audit trail and must be
  unable to bypass `verify`.

## Smaller items (already known, unscheduled)

- **Undated discovery rows rank as "fresh".** `bands.Candidate.rank_key` is
  `published_at or first_seen`, so a row whose age text did not parse sorts as if
  published today and jumps its bucket. Fix: a separate lower tier for undated rows.
- **In-app dismiss** — see Phase 3 option 2.
- **FreeTube upstream telemetry hook** — replace the DevTools port with an opt-in POST
  on pause/end (`PHASE-2-PROPOSAL.md` §12).
- **Publish `watchlog`** as a standalone MIT sidecar, same section.
- **Per-bucket minimums** (at least one item from every query family per day).
- **Phone/TV delivery.**

## FreeTube playback: what actually happened (2026-11-29)

**FreeTube is not broken and does not need patching.** Stock v0.26.0 plays
normally; verified by watching `6QjjgA-kzFc` for 776 s and again after the fix
below (currentTime 3.8 -> 21.7 s, duration 504, readyState 4).

The failure was transient and had two causes, both external:

1. YouTube throttled the machine's IP after a day of heavy fetching (the
   "blocked your IP" error). Playback broke mid-session, including a
   "Reloading player according to SABR request" loop.
2. The user switched to a US VPN. A bare `youtubei/v1/player` request from that
   address returns `UNPLAYABLE` with 0 formats (PoToken gating applies to
   unauthenticated clients), which is what produced the wrong diagnosis. The
   app's own session carries visitorData/cookies from startup and is fine.

**Mistakes made and reverted:** patching a user-level copy of `app.asar` to
force the IOS client (it fetched 23 adaptive streams but FreeTube's parser left
`basic_info` empty, so no player mounted), and setting `externalPlayer=true` to a
shim that never fired. Both removed; settings reverted to stock. Lesson: verify
the stock path before modifying the application, and never diagnose from a
single failing moment.

**Still true and useful:** `freshfeed play` (mpv + yt-dlp) remains a working
alternative, and yt-dlp at `~/.local/bin/yt-dlp` is what makes it work.

## Smaller items (already known, unscheduled)

- **Undated discovery rows rank as "fresh".** `bands.Candidate.rank_key` is
  `published_at or first_seen`, so a row whose age text did not parse sorts as if
  published today and jumps its bucket. Fix: a separate lower tier for undated rows.
- **In-app dismiss** — see Phase 3 option 2.
- **FreeTube upstream telemetry hook** — replace the DevTools port with an opt-in POST
  on pause/end (`PHASE-2-PROPOSAL.md` §12).
- **Publish `watchlog`** as a standalone MIT sidecar, same section.
- **Per-bucket minimums** (at least one item from every query family per day).
- **Phone/TV delivery.**

## FreeTube in-app playback: PoToken / client switch (attempted 2026-11-29, unfinished)

**Diagnosis (proven):** FreeTube 0.26.0's local API asks the **WEB** client, which YouTube now gates behind a PoToken. Same video, same IP, same minute:
`WEB` → `playabilityStatus: UNPLAYABLE`, 0 formats. `IOS` client → `OK`, 112 formats. yt-dlp succeeds because it asks the visionOS/IOS client and needs no PO token provider.

**Attempted (user-writable copy at `~/.local/share/freshfeed/freetube-patched/`, stock untouched):**
- extract `dist/renderer.js` with `npx @electron/asar`
- replace the PoToken block with `s=void 0;` (anchor: `Local API, poToken generation failed`)
- add `__ffIosPlayer(vid)` that POSTs `youtubei/v1/player` with `clientName:"IOS"`, `clientVersion:"20.10.4"`, `deviceModel:"iPhone16,2"`, `osVersion:"18.3.2.22D82"`, headers `X-Youtube-Client-Name: 5`
- unconditionally override the player response with it, just before the `r.data.videoDetails?.isLive` branch

**Result:** IOS fetch succeeds (`{"ok":1,"st":"OK","ad":23}`) but the `<video>` element stays `duration NaN, readyState 0`. The IOS response carries only `adaptiveFormats` (no muxed `formats`), and FreeTube's WEB-constructed player cannot turn it into a playable source.

**Next step if resumed:** build the IOS session with FreeTube's own client instead of a raw fetch — `hz({clientType:"IOS", withPlayer:!0}).getInfo(videoId)` (minified `createInnertube` is `hz`) — and splice `.streaming_data` / `.playability_status` into the existing `info`. If that is not immediately clear, stop: this is a re-implementation of the extraction path, not a patch.

**Vehicle if it ever works:** patching `~/.local/share/.../app.asar` is only for iteration. A durable install needs either the real `/usr/lib/freetube/app.asar` (requires the owner's sudo) or a pacman post-transaction hook; a home-directory copy drifts from upstream, is not what the launcher starts, and shares `~/.config/FreeTube` with the stock app (SingletonLock collisions).

**Today's answer:** `freshfeed play` (mpv + yt-dlp), verified working.
