# Phase 3 closeout — page, duplicates, quality, language, feedback

**Closed 2026-11-30.** Phase 3 started as "knobs in a UI" and became the phase that
fixed what the first real 50-item day exposed: repeats, a blunt language check, and
no way to give feedback.

- Tests: **252 green** (`python3 -m unittest discover -s tests`).
- `freshfeed verify`: **10/10**, no violations.
- Feed at close: 50 items, 50 distinct channels, 54 h 12 min of known runtime.
- Commits: `e4efbf1` … `929b901`.
- Reviewers: `opencode-go/hungerg-free` (design review, before HungerG was
  deprecated) and `opencode-go/qwen3.8-flash` (three rounds on the shipped code).

## What shipped

| Area | What it does | Where |
|---|---|---|
| Page | Thumbnail is a link; thumbnail, title and "watch" all autoplay on one click; keyboard `Enter` uses the item's own anchor | `freshfeed/render.py` |
| Duplicates | Named-subject duplicates and same-genre repeats are refused; **enabled by the owner** after a dark run | `freshfeed/dup.py`, `bands.select` |
| Quality | Channel score from subscribers, a labelled age lower bound and cross-links; orders the page and can cost a measured-poor channel the last slot | `freshfeed/quality.py` |
| Language | Typed `ok/failed/blocked`, pacing, a 6 h cooldown after a block, a channel prior that is invalidated when a video contradicts it | `freshfeed/lang.py`, `cli._verify_served` |
| Feedback | `freshfeed serve`: loopback page with 👍/👎 and tier-1 knobs; 👍 undoes a 👎 | `freshfeed/web.py`, `cli.cmd_serve` |
| Knobs | Overrides stored in the database with an audit trail, never by rewriting the TOML; `freshfeed knobs --reset` | `config.apply_overrides`, `cli.cmd_knobs` |

## Decisions the owner made

- Group-by-channel view cancelled: one video per channel per day made it 50 groups of one.
- Autoplay on all three links.
- Similarity gate: measure first, then enable — done, and enabled 2026-11-30.
- Quality weight: design **A** (display order plus a measured-poor guard), not B.
- Reviewer for the final rounds: Qwen flash, after HungerG was deprecated.

## What the reviews changed

Design review (HungerG): quality-primary sorting was **not** "reorder only", it
changes slot membership — caught before any code; unknown quality must not be scored
0.5; the duplicate gate had to prefilter before `allocate()` and report its own
shortage; channel language must be a prior, never authority.

Code review (Qwen, three rounds) found, and the code now fixes:

1. a shared "closer look" phrase clustered unrelated titles — `theme_df_min` was not
   passed by the guard;
2. a 👎 could never be undone (feedback keyed on `(video_id, ts)`; the page showed a
   tick and nothing changed);
3. `freshfeed knobs --reset` was documented but did not exist;
4. bad knob values were stored with a 200 OK and silently zeroed the band thresholds;
5. a database migration that could lose votes on a crash, and a read-then-lock window
   that could drop a vote arriving mid-rebuild.

Each has a regression test.

## Honest limitations

- **Channel quality is thinly measured.** The IP was throttled for most of the phase,
  so only 6 of 50 channels had a score at close; the rest stay unmeasured, which is
  neutral by design. It fills at `quality.max_lookups` per run when YouTube is not
  refusing.
- **The language check is degraded, not fixed.** Every yt-dlp client, the watch page
  and the innertube player return `LOGIN_REQUIRED` from this IP. The code now stops
  at the first refusal, cools down and says so on the page; the underlying block is
  per-IP and time-based.
- **Duplicate detection is a title heuristic.** It catches named subjects well and
  genres approximately; a few false positives remain visible in `dup-report` (e.g.
  "Company of Heroes 3" vs "Heroes 3"). Arabic titles have no case to key on, so only
  digits/versions make them "named".
- **Autoplay is best-effort.** A click is user activation, but YouTube can still
  refuse (account setting, stalled handoff); the page stays correct when it does.
- **The settings panel is an API, not a UI.** `/api/knobs` exists; the page shows
  thumbs only.

## Rollback

- Duplicate gate: `enabled = false` in `[dup]` (backup of the pre-enable config at
  `/tmp/opencode/freshfeed-config-before-dup.toml`).
- Feedback and knobs: `freshfeed knobs --clear-feedback` / `--reset-all`.
- Language pacing/cooldown: `filters.verify_delay` and `filters.block_cooldown_h`.
- Whole phase: `git revert` the range `e4efbf1..929b901`; no deployment step, the
  project runs from source.

## Still open

Carried into `BACKLOG.md` (checkbox list at the top of that file):

- [ ] Settings panel in the page (the knob API exists)
- [ ] "More like this" as an item signal, separate from a channel vote
- [ ] Quality design B behind a config weight (default 0)
- [ ] Undated discovery rows rank as "fresh"
- [ ] Per-bucket minimums
- [ ] Phone/TV delivery
