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

### Per-item feedback: thumbs up / down (owner, 2026-11-30)

The engine currently learns only from what is *watched*, and the watch sidecar is
gone, so it learns from almost nothing. The owner wants a **thumbs up / thumbs
down** on each served video to teach it directly.

- **Up** — reinforce: raise the channel's and topic's weight in the affinity
  corpus and prefer more from that channel/band.
- **Down** — suppress: stop offering that channel (or topic), or drop its weight
  hard. A signal about the *source*, not just the one video (that is `dismiss`).
- **Needs a writable surface.** A static page cannot record a click; this belongs
  with the local web UI option below: a stdlib `http.server` on loopback with a
  `feedback(video_id, verdict, ts)` table and a token.
- Must not bypass `verify`; feedback is a config/weight write and needs an audit
  trail like any other knob.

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

## FreeTube playback: root cause and resolution (closed 2026-11-30)

**FreeTube is not broken.** The "Reloading player according to SABR request"
loop is YouTube greylisting the machine's egress IP. Confirmed live: from the
home **Starlink** IP (AS14593, shared CGNAT), the `WEB` innertube client (which
FreeTube's local API uses) returns `UNPLAYABLE` / "The page needs to be reloaded"
with 0 formats, while the `IOS` client from the same IP returns `OK`. FreeTube
then falls back to the Server-ABR (SABR) streaming path, whose `googlevideo.com`
segments fail under throttling, and each failure triggers `onSabrReloadRequested`
→ full view reload. It was intermittent, which is why it was once misread as
"transient".

**Correction:** an earlier version of this note blamed a Proton VPN datacenter IP.
Wrong — the exit address was Starlink the whole time; the VPN was a red herring
and is retracted.

**Owner's decision (2026-11-30): accept as-is, stop fiddling.** Playback now
works — the "YouTube blocked your IP" banner still appears, but the video plays.
FreeTube settings were reverted to stock (local backend); Proton split-tunnel was
reverted to its original app list. No further FreeTube or Proton changes.

**Feed self-poisoning (the part that is ours):** the daily fetch also flags the
IP. Guarded with a per-day request budget (`collect.daily_budget`) and gentler
pacing (`collect.request_delay`) — see DECISIONS.

**Mistakes made and reverted:** patching a user-level copy of `app.asar` to
force the IOS client, setting `externalPlayer=true` to a shim that never fired,
and switching FreeTube to Invidious. All removed; settings reverted to stock.

**Still true and useful:** `freshfeed play` (Haruna + yt-dlp) remains a working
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

## FreeTube in-app playback: PoToken / client switch (attempted 2026-11-29, ABANDONED 2026-11-30)

Abandoned: playback is accepted as-is (see the section above); no further FreeTube
changes. Left here only as a record of what was tried and why it did not work.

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

**Today's answer:** `freshfeed play` (Haruna + yt-dlp), verified working.
