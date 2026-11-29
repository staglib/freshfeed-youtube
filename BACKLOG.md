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
