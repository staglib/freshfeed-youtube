# Backlog

Not started. Ordered roughly by value, not by effort. Each entry says what it is,
why it matters, and what must be true before it starts.

Phase 3 closed 2026-11-30 — see [CLOSEOUT-PHASE-3.md](CLOSEOUT-PHASE-3.md).
Audited 2026-12-01, six defects corrected — see
[verification-audit-20261201.md](verification-audit-20261201.md).

## Open work

- [x] Page: thumbnail is a link, one click autoplays (all three links), keyboard Enter follows the anchor
- [x] Channel quality, design A: display order plus a measured-poor guard
- [x] Duplicate/theme gate: shipped dark, then enabled by the owner 2026-11-30 after `dup-report`
- [x] Language checks: typed result, pacing, block cooldown, channel prior, degraded warning
- [x] Local serve: thumbs up/down and tier-1 knob API on loopback; the FreshFeed shortcut now starts it
- [x] A 👎 is a vote, not a ban: the channel is muted only after 3 net downs
- [x] Settings panel in the page: tier-1 knobs, saved straight to the override store with a confirmation
- [ ] "More like this" as an item signal, separate from a channel vote → [context](PHASE-3-PLAN.md#the-loop-that-makes-it-worth-building)
- [ ] Quality design B: let quality influence which slots fill (config weight, default 0) → [context](PHASE-3-PLAN.md#3-channel-quality-weight)
- [ ] Undated discovery rows rank as "fresh" → [detail](#smaller-items-already-known-unscheduled)
- [ ] Per-bucket minimums (one item from every query family per day) → [detail](#smaller-items-already-known-unscheduled)
- [ ] In-app dismiss from the page (the CLI has `freshfeed dismiss`) → [detail](#smaller-items-already-known-unscheduled)
- [ ] Publish `watchlog` as a standalone MIT sidecar → [detail](#smaller-items-already-known-unscheduled)
- [ ] Phone/TV delivery → [detail](#smaller-items-already-known-unscheduled)
- [ ] V6a: treat a short day as short, not as band drift → [context](verification-audit-20261201.md#residual-risk)
- [ ] Cover the run loop's source-error paths with tests (discover, expand, rss) → [context](verification-audit-20261201.md#residual-risk)
- [ ] Explain the four unaccounted slots from 2026-12-01 if the round trail shows a recurrence → [context](verification-audit-20261201.md#the-four-unaccounted-slots)

## Phase 3 — owner requests (2026-11-30)

Captured after the first real 50-item day. These outrank the knobs plan below.
Working plan and open questions: `PHASE-3-PLAN.md`.

### A. Page: thumbnail click, autoplay (grouping CANCELLED)

- **Group by channel — CANCELLED (owner, 2026-11-30).** Selection enforces one
  video per channel per day (`bands.admissible`), so the view would have been 50
  headings with one item each. Not worth building.
- **Thumbnail is a link.** `.thumb` is currently a bare `div`; wrap it in the same
  anchor as the title.
- **Autoplay on click, all three links** (thumbnail, title, "watch"; DECIDED).
  Anchors point at `watch?v=…&autoplay=1` so one click starts playback instead of
  landing paused. Keep the clean URL in `data-url` so copy-link, the `.m3u` and
  the Haruna path stay canonical.

### B. Suppress near-duplicates and same-subject items

The owner's complaint: "too similar to others I've seen" and "the exact topic
covered by another youtuber". The 2026-11-30 feed shows both (50 items, 50
distinct channels — so this is not a channel problem):

| repeat | items on 2026-11-30 |
|---|---|
| "from scratch" cooking | lasagna, giant lobster, freezer cooking, turducken |
| car restoration | 3 items |
| **Pop!_OS 26.04** | 2 channels, same release |
| Linux desktop | Ubuntu, VMware-vs-Parallels, Pop!_OS ×2, Mint-vs-CachyOS, KDE |
| same story | 2 Trump posts, 2 Rufus-the-bull clips |

Why the current guards miss it: `max_per_bucket` counts *queries*, not subjects
(all six Linux videos are different buckets), and `per_query_week_cap` never binds
at 50 items/day. There is no candidate-to-candidate comparison at all.

Plan — a title-similarity gate at selection time, reusing `corpus.tokenize`
and the IDF table (no new network calls):

1. reject a candidate whose title cosine against an **already-picked** item is
   above a threshold (intra-day);
2. reject a candidate too close to a title **served in the last N days**
   (the "seen this before" case);
3. both threshold and window are config knobs; count suppressions and surface
   them as a warning so an over-aggressive gate is visible, not silent.

**Dry-run first (DECIDED).** And the first dry run already shows the current
tokeniser is not good enough: it drops every digit, so "Pop!_OS 26.04" loses the
version and the two same-release videos score below an unrelated how-to pair.
Tokenizer v3 + calibration is part of this item — see `PHASE-3-PLAN.md` §2 for the
measured pairs.

### C. Channel quality weight

Weight selection by a channel-quality score, not just by title relevance:

- **Subscriber count** — available now from the innertube `browse` call the
  discovery client already makes. Verified 2026-11-30: returns
  `"6.97 million subscribers"`. One request per new channel, cached.
- **Channel age** — the About-tab `joinedDateText` did **not** appear in the WEB
  browse response on 2026-11-30 (UNVERIFIED whether another client returns it).
  Until proven, approximate age from the oldest upload already stored for the
  channel, and say so in the field name.
- **Cross-links** — how many distinct seeds/parents surfaced the channel.
  `videos.bucket` is `related:<seed>` for expansion rows, so this is a local
  `COUNT(DISTINCT)`, no network.

Shape: `channels.quality REAL` plus its inputs and a `quality_at` timestamp via
`_migrate`; multiply the ranking score by `(1 - w) + w * quality` so a weak
channel is down-weighted, never banned. Must be deterministic, cached,
budget-aware (inside `collect.daily_budget`) and must not change `verify`.

Open question to settle before coding: quality should modulate *ranking*, but the
day's allocation is quota-driven. **Decided 2026-11-30: reorder within a band
only**, not the allocation ledger — a weak channel loses a tie, it is never
excluded.

**Corrected after the HungerG review:** sorting a bucket by quality is *not*
reorder-only — it changes which candidates fill the last slots. So the decision
needed restating, and `PHASE-3-PLAN.md` §3 offered A (true display reorder) and B
(soft prioritisation, which pushes the feed toward big old channels).

**SHIPPED 2026-11-30 — owner chose A.** `freshfeed/quality.py` + a `[quality]`
config section: display order plus a narrow "measured poor, measured enough, so
it loses the last slot" guard. Unknown inputs are excluded rather than scored
0.5, and coverage gates the guard so a channel with one weak input is never
judged. B remains available as a future config weight, defaulting to off.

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

### Per-item feedback: thumbs up / down (owner, 2026-11-30) — SHIPPED 2026-11-30

Implemented as `freshfeed serve`: loopback server, token, 👎 suppresses the
channel, 👍 lifts it. The settings panel over the same API is still open.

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
- **In-app dismiss** — the CLI has `freshfeed dismiss`; the page has no route. Open.
- **FreeTube upstream telemetry hook — DROPPED 2026-11-30.** FreeTube was retired
  (SABR loop on the Starlink IP), so the hook has nothing to attach to. The idea
  below is kept only as history.
- **Publish `watchlog`** as a standalone MIT sidecar, same section. Open.
- **Per-bucket minimums** (at least one item from every query family per day).
- **Language verification depends on yt-dlp, which is IP-blocked.** On 2026-11-30,
  after roughly 50 unpaced lookups, the existing `%(language)s|%(duration)s` call
  started returning "Sign in to confirm you're not a bot". Checked: every player
  client fails (`default`, `tv_simply`, `tv`, `ios`, `mweb`, `web_embedded`,
  `android_vr`), the watch page HTML itself is `LOGIN_REQUIRED`, and innertube
  `player` is `LOGIN_REQUIRED` for WEB/IOS/MWEB — so it is an IP block, not a
  client or version problem. `search`/`browse` still work. Degradation is safe
  (`_verify_served` caches nothing, the strict title heuristic decides) but new
  videos get the weaker check. **Mitigation shipped 2026-11-30** (`PHASE-3-PLAN.md`
  §4): paced lookups, a per-day cap, a 6 h cooldown that stops the batch on the
  first challenge, a per-channel language cache and a "verification degraded"
  warning. What remains open is the block itself; cookies from a dedicated
  throwaway account are the only thing that reliably clears it, and that is an
  owner decision, not a default.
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
