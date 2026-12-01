# Decision record — freshfeed-youtube

Append-only. Newest decisions at the bottom. Each entry: date, decision, why.

---

## 2026-11-29 — Review round 1 (architecture)

Reviewer: `deepseek/deepseek-v4-pro#high`, arch agent, read-only, one pass.
Scope: the "own the feed" pipeline as first proposed.

Verdict: sound, not over-built. Two fragile joints (cold-start supply, source
reliability). Adopted:

- Seed channels derived from the user's own Takeout history — free cold start.
- Invidious demoted from primary source to best-effort (T4).
- Dedupe owned by the pipeline, not by FreeTube's `history.db`.
- The "no topic above 40%" rule dropped: unverifiable without a taxonomy.
- `runs` health table added; a dead source must yield empty, not a crash.

## 2026-11-29 — Review round 2 (decision sign-off)

Same reviewer, on the written spec. Result: **13 ACCEPT, 1 CHANGE, 0 REJECT.**

| # | Decision | Verdict |
|---|---|---|
| D1 | Python 3.11+, stdlib only, no venv | ACCEPT — dependency rot is the real long-term killer |
| D2 | `watched` authoritative; FreeTube DB is cross-check only | ACCEPT |
| D3 | Served once = never offered again, watched or not | ACCEPT — matches the actual complaint (repeats) |
| D4 | ≥50% never-watched, 1/channel/day, 10–15 items, no taxonomy | ACCEPT |
| D5 | Top-150 by watch count active, 120 polled/run | ACCEPT (see corrections) |
| D6 | Shorts detected via `/shorts/` link in RSS | ACCEPT — structural, RSS has no duration |
| D7 | UTC storage, local run date as the partition | ACCEPT |
| D8 | API key in 0600 file/env, never in config | ACCEPT |
| D9 | systemd user timer with `Persistent=true` | ACCEPT |
| D10 | Any source may return empty; exit 0 unless DB/config fails | ACCEPT |
| D11 | Static `today.html`, `queue.txt`, `latest.json`; `freetube://` | ACCEPT |
| D12 | Discovery only from Takeout, subs, query results, manual list | ACCEPT (thin joint, see corrections) |
| D13 | Data API key optional, RSS-only must still work | ACCEPT |
| JC1 | 120 RSS fetches/day | ACCEPT — far under any limit |
| JC2 | Max 3 per bucket per day | **CHANGE** — inert: buckets only existed on search results |

Corrections applied to the spec the same day:

1. **Channel-ID resolution added.** Takeout gives URLs and handles; RSS needs bare
   `UC…`. Resolve ladder plus an `aliases` cache, or run one yields unpollable channels.
2. **Pool A given a supply line.** It now includes the 90-day-stale channels *and*
   never-watched subscriptions, with `channels.last_watched_at` to compute it, and a
   seed-time warning if the pool is thinner than `2 × target_items`.
3. **Streaming parse.** A whole-file `json.load` on a multi-hundred-MB export would stall
   or exhaust memory. Chunked reader, one object at a time.
4. **Bucket cap made real.** `channels.bucket` added so the per-bucket limit applies to
   RSS items, not just search results.

## 2026-11-29 — Empirical correction (real export)

The first real export overturned two assumptions in the spec:

- **History retention is ~90 days** (91 days of data ending today). So "watched more than
  90 days ago" is structurally empty — 16 channels. The `watched` table must accumulate
  from day one; the export is a starting point, not a history.
- **Pool A = 133 channels**, the never-watched subscriptions, not stale history. Enough
  for 14 days × 8/day with 21 spare, so M1 must activate subscriptions.
- **Format is HTML by default**, not JSON. Parser handles both.

Baseline: 5,653 watch events, 5,321 unique videos, 332 repeats (5.9%), 2,708 channels,
top-10 channel share 14.2%. The loop is same-video resurfacing, not channel concentration.

## 2026-11-29 — Naming and location

Project is `freshfeed-youtube/` (user, 2026-11-29). Spec lives here, not in
`/tmp/opencode`. Not registered in the desktop app; registration is a separate decision.

## 2026-11-29 — Review round 3 (code review) and fixes

Reviewer: `deepseek/deepseek-v4-pro#high`, reviewer agent, read-only, on the M1 code.
Result: 4 MEDIUM, 7 LOW; no HIGH. All addressed, 18 tests green.

The one that mattered: **"1 per channel per day" was enforced per run, not per day**,
so a same-day second run could serve a second video from the same channel. Fixed in
`select.candidates` with a channel/served_on exclusion and a regression test.

Also fixed: HTML timestamps ignored the timezone abbreviation; failed channels advanced
`last_polled` (delaying retry); nested `<div>` truncation and whole-file HTML reads;
`video_id` validated before interpolation; `origin` no longer overwritten on upsert;
one `runs` row per run instead of N+1; BOM and non-array JSON handled; TOML errors
reported instead of traced; `mark_served` records `origin='served'` in `watched`.

Accepted as-is: the 50% pool-A quota warns and fails `verify` rather than refusing to
produce a feed. Refusing would leave the user with no page; the failure is visible in
both the header and `verify`.

## 2026-11-29 — Review round 4 (fix verification)

Re-review of the round-3 fixes: 9 RESOLVED, 2 still open, 5 new findings.
All closed:

- **Schema migration** — `CREATE TABLE IF NOT EXISTS` cannot add a column to an
  existing DB, so `served_pool` had no upgrade path. `db._migrate()` now adds
  `videos.served_pool` and `channels.subscribed` via `PRAGMA table_info`. This was
  the only finding that could crash a real upgraded install.
- **origin overwritten on upsert** — provenance is now insert-only.
- **stats repeat metric** — filters `origin <> 'served'`, so a normal serve no longer
  looks like a guarantee-1 violation.
- **verify false positive on re-seed** — compares the watch date against `served_on`.
- **pool A share** — now the worst of the last 7 served days, not just the latest, so
  one good day cannot mask a bad one.
- **render** — `video_id` escaped as defence in depth.

## 2026-11-29 — FreeTube integration (push)

FreeTube has no plugin API, but its `.db` files are **NeDB** (newline-delimited
JSON), not SQLite. A playlist is an ordinary document with a `videos` array, so
`freshfeed push` writes `FreshFeed <date>` into `~/.config/FreeTube/playlists.db`
and it appears under Playlists.

Constraints, deliberately enforced:

- Refuses to write while FreeTube is running (the app holds the file in memory and
  would overwrite the change). `--force` exists but is not the default.
- Read-modify-write with a timestamped backup, atomic `os.replace`, original file
  mode preserved.
- Minimal video fields only (`videoId`, `title`, `author`, `authorId`,
  `lengthSeconds`, `playlistItemId`, `timeAdded`, `type`), so a schema change is
  more likely to ignore the entry than to crash the app.
- Keeps the last 7 daily playlists, prunes older `freshfeed-*` documents only.
- Config `[freetube] push = true` wires it into the morning run; if FreeTube is
  open at 06:30 it logs "skipped" and the page still works.

This is an unsupported private format. The safe fallback remains the HTML page.

## 2026-11-29 — FreeTube subscriptions + 50-item playlist

- `freshfeed subscribe` writes the 133 never-watched channels into every FreeTube
  profile (`{id, name, thumbnail}` objects), same NeDB read-modify-verify path as
  the playlist. Channels page is populated; both profiles carry the list.
- `is_running()` now matches **argv**, not the joined command line: a shell whose
  command text merely mentioned `app.asar` was a false positive that blocked writes.
- `target_items` raised 12 -> 50 at the user's request. Today's playlist: 50 videos,
  52% from never-watched channels, `verify` green. Pool A had 146 candidates, so at
  25 unseen/day the unseen pool lasts about a week before leaning on pool B.
- Verified in the running app: playlist card shows 50, subscriptions feed populated.

## 2026-11-29 — Discovery buckets (no API key required)

Tested YouTube's own search endpoint before building: HTTP 200, results returned,
and the **date-window filters still work** (`EgIIAw==` = this week, `EgIIBA==` =
this month) even though the upload-date *sort* is gone (`CAI=` is ignored).

So discovery needs no Google Cloud project and no key:

- `freshfeed/discover.py` posts to `youtubei/v1/search` with a bucket query and a
  date window, then orders locally by the parsed "N days ago" text.
- Eight buckets by default (longform, technical, linux, history, science, craft,
  cooking, music); each returns ~17–20 videos per run.
- Discovered videos are inserted with their bucket; discovered channels are added
  inactive and only activated after producing three candidates, so polling volume
  does not explode.
- First live run: 109 results, 100 new videos; never-watched candidates 282 (was
  ~146); 459 distinct channels with candidates.
- `max_per_bucket` raised 3 -> 8, otherwise eight buckets would cap a 50-item feed
  at 24 real-bucket items.

## 2026-11-29 — Review round 5 (end-to-end) and fixes

Reviewer: `deepseek/deepseek-v4-pro#high`. Result: 4 MEDIUM, 6 LOW, no HIGH.

- **Observability (M):** `kept` was shared between discovery and RSS, so the `rss`
  row logged both. Separate counters now; each source logs only its own inserts.
- **Silent discovery failure (M):** `discover()` swallowed per-bucket exceptions
  and always logged `error=None`, so a throttled morning looked healthy. It now
  returns `(found, errors)` and the run log carries the failing bucket names.
- **Hard-coded paths (M):** the launcher resolves its own directory; the unit and
  desktop files are documented as an install contract in the README.
- **Duplicate `_id` lines (M):** NeDB appends updates, and a shutdown race had left
  two lines per profile. `read_docs` now collapses duplicates (last wins) before
  any write, so subscriptions cannot be appended to phantom duplicates.
- **LOW:** vacuous test fixed (it asserted `X and None`); Shorts detection from
  `lengthText` (<= 60 s); channel promotion now counts *eligible* candidates, not
  raw rows; backups pruned to the last 3; `is_running` also matches Flatpak.
- 26 tests green; live discovery logged `discover 102/30` and `rss` separately.

## 2026-11-29 — "Unseen" is not enough: seen-elsewhere and dismissal

User objection: never-watched is not the same as never-seen; a video can have been
offered and ignored. Correct, and now handled in four layers:

1. **watched** — every id from Takeout history.
2. **saved** — every id in any Takeout playlist, including Watch Later. Saving is
   intent: the video was considered, so it is never served as new.
3. **served** — every id this tool has ever put on the page, clicked or not. The
   page marks `served_on` at render time, so ignoring an item removes it forever.
4. **dismissed** — a new `dismissed` table plus `freshfeed dismiss` and
   `freshfeed dismiss-channel`, for anything known from elsewhere.

Known limit, stated plainly: YouTube's own impressions (what it showed and the user
scrolled past) are not in Takeout and cannot be reconstructed. Layers 1–4 are the
best available proxies; layer 3 is exact for everything this tool shows.

Seed re-imports playlists as `origin='saved'` (10 ids here) and no longer resets the
active flag on discovery/manual channels, so a re-seed does not undo promotion.

## 2026-11-29 — Phase 1 closed

Delivered and running unattended: RSS + discovery ingestion, four-layer dedupe,
50-item daily selection with quotas, static page, FreeTube playlist (50) and
subscriptions (133), systemd timer at 06:30, `verify` on all four guarantees,
28 tests.

Evidence: `verification-phase1-20261129.md`.
Operating runbook, limits and rollback: `CLOSEOUT-PHASE-1.md`.

Deferred, with reasons in the closeout: per-bucket minimums, the optional Data API
path (discovery works without a key), a local dismissal UI, FreeTube `history.db`
cross-check, phone/TV delivery.

No Git repository; the Proton Documents mirror is the only backup.

## 2026-11-29 — Phase 2 proposal, three review rounds

`PHASE-2-PROPOSAL.md` (rev 4) sets out discovery, selection and telemetry changes.
Three adversarial rounds by `deepseek/deepseek-v4-pro#high` against the source files;
36 findings, all closed. Verdicts: round 1 "not sound enough to implement as written"
(6 HIGH), round 2 "not sound" (3 NEW HIGH from the round-1 rewrite), round 3 "sound
with fixes" (2 NEW MEDIUM from the round-2 arithmetic).

What the rounds changed, not just polished:

- Selection quotas are computed in one fill-up pass, not transferred between bands.
  Both transfer formulations were wrong: rev 2 moved quota to the band that could not
  fill it; rev 3 left a stale surplus that over-donated and a shortfall with nowhere
  to go (list at 45 of 50 with supply available).
- `coverage_s` restored as an interval union. Summing deltas made it identical to
  `played_s`, which reduced the attention metric to played/duration (>1 on re-watch).
- Stage order: cache ingestion before the floor depends on it, novel band armed only
  once bridge/probe queries exist, S1 floor 6 rather than 10.
- Telemetry: port 0 + `DevToolsActivePort` (verified: file written, 127.0.0.1 only);
  flush requires `readyState >= 3` so a buffer stall is not an exit.
- `next` verified with our pinned client version: 21 `lockupViewModel`, no
  `compactVideoRenderer` — related expansion works without a version change.

Own finding the review missed, caught by writing the allocation as an executable
check (`/tmp/opencode/ff_alloc_check.py`, 8 cases): the novel-band growth step did not
cap at `supply[novel]`, so a thin novel pool would over-allocate. Fixed; all 8 pass.

Fork decision recorded: not needed for telemetry (CDP proven), AGPL + ~1,700
commits/yr + an import whitelist that drops unknown fields make it a poor trade.

No code changed. `PHASE-2-PROPOSAL.md` is a proposal awaiting owner approval.

## 2026-11-29 — Phase 2 build (S0–S6), signed off

Built by `deepseek/deepseek-v4-pro#high` (Executor) under this session (Supervisor),
three implementation rounds plus five correction rounds, 115 tests green, three stage
commits pushed to `staglib/freshfeed-youtube` (private) — see README §Git.

Defects the reviews and the Supervisor's own tests caught *before* deployment:

- Quota arithmetic (proposal rev 2/3): 52 items, then 45 of 50. Final: one fill-up pass.
- `per_query_cap` collapsed to 1 when the trailing window was empty, capping the
  discovery floor at 8/10. Now: no effective cap below one day of history.
- `--config` with a missing path silently fell back to **live** defaults and migrated
  the live DB. Now: exit 2, no fallback.
- `find_port(port)` was called positionally, so the `[telemetry] port` override crashed
  and never worked. Found by the first live attach, not by unit tests. Now keyword-only.
- V5 counted idle days as failures, then demanded an unreachable week total on a
  partial window. Now: served days only, pro-rated target.

Two proposal claims were corrected by measurement during the build: the real
`lockupViewModel` carries metadata in `lockupMetadataViewModel` (not a nested
`contentVideoRenderer`), and the FreeTube route `#/watch/<id>` was confirmed live.

Live activations are recorded in the session journal; the repo holds the code only.

## 2026-11-29 — FreeTube SABR reload loop: root cause + anti-poisoning

The "Reloading player according to SABR request" loop was traced to YouTube
throttling the machine's egress IP (a Proton VPN datacenter IP). FreeTube's local
API uses the `WEB` innertube client; from the throttled IP that returns
`UNPLAYABLE`, and the SABR fallback path then fails its `googlevideo.com` segments
and reloads. Fix is network-level: take YouTube off the VPN (disconnect, or
app-based split-tunnel on `/usr/lib/electron41/electron`).

Independently, the feed's own fetching could flag the IP, so the following were
added (and the FreeTube-playback diagnosis was corrected in BACKLOG.md):

- **Per-day request budget** (`collect.daily_budget`, default 250) shared across
  discovery + RSS + expand, tracked in the `rules` table
  (`yt_requests:<day>`). Repeated runs on one day stop fetching once spent.
- `collect.request_delay` raised 0.4 s → 1.2 s so RSS polling is no more
  aggressive than discovery.
- Standalone `freshfeed discover` previously fetched with **no limiter** (no
  delay, no budget); it now shares the throttled limiter + daily budget.
- `discover.YoutubeLimiter` takes an optional `DailyBudget` guard; a new
  `DailyBudgetExhausted` error stops the source cleanly.

Verified: 144 tests green, `freshfeed verify` 10/10.

## 2026-11-30 — Root cause corrected; playback accepted; Phase 2 closed

Correction to the entry above: the throttled egress IP was **Starlink** (AS14593,
shared CGNAT), not a Proton VPN datacenter IP. The VPN was never changing the exit
address; that attribution was wrong and is retracted. The mechanism stands
unchanged: YouTube greylists the shared IP for the WEB innertube client (UNPLAYABLE)
while IOS from the same IP returns OK, so FreeTube's local API falls back to SABR and
reload-loops.

Owner decision, 2026-11-30: playback is accepted as-is. The "YouTube blocked your IP"
banner still appears but the video plays fine. No further changes to FreeTube or
Proton settings. FreeTube reverted to stock (local backend); Proton split-tunnel
reverted to its original app list. The PoToken / client-switch patch experiment is
abandoned.

Phase 2 closed: 144 tests green, `verify` 10/10. See `CLOSEOUT-PHASE-2.md`.
Deferred to Phase 3 (blocked on real per-band attention): the UI knobs and in-app
controls in `BACKLOG.md`.

## 2026-11-30 — Schedule moved 06:30 → 09:00; FreeTube default quality 1080p

- The daily run moved to **09:00** (`OnCalendar=*-*-* 09:00:00`; the PC is usually
  asleep at 06:00, so a 06:30 run was firing late via `Persistent=true` catch-up).
  `RandomizedDelaySec=600` is kept, so it fires 09:00–09:10.
- FreeTube's player default was 720p (`defaultQuality` defaults to `"720"`); set
  `defaultQuality = "1080"` in `~/.config/FreeTube/settings.db` while the app was
  closed (backup taken).

## 2026-11-30 — FreeTube retired; HTML page + browser is the playback path

Owner decision: abandon FreeTube (its player keeps SABR-reloading on this IP; see the
corrected Starlink root cause above). FreeTube `0.26.0` and `electron41` were
uninstalled with `pacman -Rns` (~299 MB freed).

What changed:

- `today.html` title/links now point at `https://youtu.be/<id>` with `target="_blank"`
  (opens the browser in a new tab) instead of `freetube://`.
- Telemetry sidecar removed: `freshfeed-telemetry.service` (installed + repo) and
  `bin/freshfeed-telemetry` deleted; V9 reports "skipped (telemetry disabled)" and
  `verify` passes the rest. The `[telemetry] enabled` flag (default true) is set
  `false` in the live config.
- FreeTube playlist push off (`[freetube] push = false`); `freetube-freshfeed.desktop`
  and `bin/freshfeed-open` removed.
- `FreshFeed (MPV)` desktop shortcut (mpv + yt-dlp) remains as the optional in-app
  player.

`verify` green (V9 skipped), tests green. FreeTube user data under
`~/.config/FreeTube/` was left on disk (harmless; the corpus uses it if present).

## 2026-11-30 — Language filter: English + Arabic only

Owner: never serve videos that are not English or Arabic. Added a `[filters]
languages` allow-list (empty disables) and `freshfeed/lang.py`, which classifies a
title:

- Arabic and any other non-Latin script are detected by **script** (reliable).
- Latin-script text is classified by **function-word votes** over en/es/fr/de/pt/it.
- Biased toward keeping English: an ambiguous short title defaults to English, and a
  foreign winner needs **≥2** function words (so a single ambiguous token such as
  "UN" or "la" never drops an English title).

Hooked at `select.candidates` + `bands.candidates` (future picks) and at
`picks_for_day` (page, `today`, `play`). Live config: `["en", "ar"]`. Tests:
`tests/test_lang.py`. 153 tests green, `verify` green.

Known limit: a short Latin-script title in another language with no common function
words (a brand name) still passes. This is a filter, not a detector; it favours
never dropping English.

## 2026-11-30 — FreeTube cache ingestion removed (it broke the daily run)

The 09:06 scheduled run failed with `TypeError: '<=' not supported between
instances of 'str' and 'int'` in `freetube.py`: FreeTube's `subscription-cache.db`
stores 1,924 `lengthSeconds` values as clock text (`"0:00"`), which the code
compared to `60`. The run aborted before fetching anything, so the feed silently
stayed on yesterday's page.

Removed the whole cache-ingestion path — `_ingest_freetube_cache` and its call in
`cmd_run`, plus `iter_subscription_cache` / `CachedVideo` / `default_cache_path` in
`freetube.py`. FreeTube is uninstalled, so the path could only ever fail. FreeTube's
playlist **push** code is untouched (still gated on `freetube.push = false`).
`freetube_cache` stays in `report.SOURCES` so historical rows still report.

Stale user data was moved out of the way to
`~/.local/state/freshfeed/archive/freetube-config-20261130/` (not deleted; contains
history/playlists/settings, no credentials). Two obsolete tests were removed and one
converted to assert the ingestion API is gone: 151 tests green, `verify` green.

## 2026-11-30 — `freshfeed play` hands the playlist to Haruna, not mpv

Owner: mpv has poor playlist management; feed into **Haruna** instead.

Haruna 1.9.1 accepts a positional file and detects the m3u by **mime type**
(`audio/x-mpegurl`), expanding it into individual playlist items
(`PlaylistModel::handleLocalFile` → `addM3uItems`). A *single* positional file
**replaces** its default playlist (`PlaylistManager::initialize` uses
`Behavior::Clear`), so each FreshFeed launch is a clean list instead of appending to
yesterday's. That is exactly the m3u we already write, so the playlist format did not
change — only the player invocation.

- `cmd_play` builds `haruna <m3u> --ytdl-format-selection=<fmt>`, keeping the same
  1080p cap as before; `--player mpv` (or Haruna missing) falls back to
  `mpv --playlist=<m3u> --force-window=yes --ytdl-format=<fmt>`.
- Playback is still yt-dlp: Haruna finds `yt-dlp` on `PATH`, so `cmd_play` keeps
  prepending `~/.local/bin` to the child environment.
- `--player {auto,haruna,mpv}` added; default `auto` = Haruna if installed.
- The shortcut is now "FreshFeed (Haruna)" (`freshfeed-play.desktop`); its `Exec` is
  unchanged. Tests: `tests/test_play.py` (5). `bin/ff-player` stays but is now dead
  (legacy FreeTube shim).

## 2026-11-30 — Language filter: verify the real audio language, not the title

Owner reported Hindi and Polish videos still served. Root cause: titles do not
describe the spoken language — T-Series and Hindi gaming channels publish English
titles, Polish titles often lack diacritics, and Brazilian channels post English
titles. The title heuristic can never fix this.

What works: `yt-dlp --skip-download --print "%(language)s"` returns YouTube's
`defaultAudioLanguage` (`hi`, `pl`, `en-US`, `pt-BR`, or `NA`). Measured on today's
items: 12 checked in 47 s, which caught `hi`, `hi`, `pl`, `pt-BR` and 8 `en`.

Implementation:

- `db.video_lang` table (`video_id`, `code`, `checked_at`) caches answers; `code = ''`
  means "checked, YouTube said NA". A failed lookup is **not** cached, so it retries.
- `select.allowed_row` (used by `select.candidates`, `bands.candidates`,
  `picks_for_day`) prefers the cached real language and falls back to the title
  heuristic only when there is no answer.
- `cmd_run` verifies the day's served items (`cli._verify_served`), sets rejects to
  `dismissed = 1` with `served_on = NULL`, deletes their `origin='served'` row and
  re-selects for the gap (max 3 rounds). It also verifies before selecting, so a
  re-run repairs an already-rendered day.
- Config: `[filters] verify_with_ytdlp = true` (default), `ytdlp_timeout = 30`.
  Off = title heuristic only. Cost ≈ 4 s per newly served video, cached afterwards.
- Tests: `tests/test_langcheck.py` (8). 164 tests green.

### Follow-ups the same day

- **Top-up rounds must not rewrite the day's quota.** The first implementation re-wrote
  `quota:{day}` on every top-up select, so V6a compared 50 served items against a
  6-item plan and failed. The quota and thresholds are now written once per day;
  warnings are merged. Today's rule was repaired to `effective_split(50)` = 30/20/0.
- **`NA` titles are judged strictly.** YouTube reports no language for some videos
  (streams); a Polish title such as "Ostatni dzień listopada" has no stopwords from the
  sets, so `allowed(..., strict=True)` also rejects letters English does not use
  (`ą ć ę ł ń ś ź ż`, Turkish/Czech/Hungarian marks). Verified by unit test.
- **Tartube was evaluated and removed.** It is a download manager: `--help` exposes no
  URL/import option (`GApplicationFlags.FLAGS_NONE`, argv ignored), "Play video" only
  plays already-downloaded files, and its thumbnail widget needs a thumbnail file on
  disk. It cannot replace Haruna for the feed. Removing the package also removed the
  distro `yt-dlp`/`deno`; the user's `~/.local/bin/yt-dlp` still resolves YouTube
  (falls back to `/usr/bin/node` for JS challenges) and was re-tested.

## 2026-11-30 — yt-dlp's JS runtime: Node via user config

Removing Tartube also removed its dependencies `yt-dlp`, `yt-dlp-ejs` and `deno`, so the
surviving `~/.local/bin/yt-dlp` lost its JavaScript challenge solver and warned that
"some formats may be missing". Second opinion requested from `opencode-go/glm-5.3-flash`,
which verified the documented fix and advised plain `node` without an absolute path.

`~/.config/yt-dlp/config` now holds `--js-runtimes node`. Verified:

- `yt-dlp -v` with no flags reports `JS runtimes: node-24.22.3` and `[jsc:node] Solving JS
  challenges using node` (solver lib v0.8.0).
- `lang.detect_remote()` honours it: `en-US` -> `en`, `hi` -> `hi`.
- A wrong runtime path only warns and still returns data, so a future Node removal
  degrades rather than breaks.
- Session PATH starts with `~/.local/bin`, so a desktop-launched Haruna finds yt-dlp;
  `freshfeed play` also prepends it. Haruna reached MPRIS `Playing` on today's first item.

Deno remains the stricter sandbox; if it is installed it takes priority and this config
becomes inert. Not installed (40 MB) — not needed.

## 2026-11-30 — Page upgrade: grid, filter/sort, duration, context, keyboard

Owner asked for quick wins on `today.html` (grid view, more info). Plan reviewed by
`opencode-go/hungerg-free`, which approved with changes; its conditions were followed.

Kept: grid/list toggle (localStorage, list is the no-JS default), client-side filter and
sort, real copy-link/copy-all (the old "copy link" was a second navigation link), keyboard
j/k/Enter/`/`, sticky controls, language chip, duration badge + known-only total runtime,
and per-item context (pool, band, bucket, source, title/history match, imported channel
history).

Cut on the reviewer's advice: an inline YouTube iframe player. `youtube-nocookie` + `rel=0`
still loads a third-party player that serves same-channel recommendations, which is the
surface this project exists to avoid; external links and Haruna remain the playback paths.

Reviewer conditions implemented:

- **Progressive enhancement.** Controls live in the HTML but are hidden until the script
  adds `.js`; without JS the page is the previous list of links. No `innerHTML`
  (`textContent` only), localStorage and clipboard are wrapped with fallbacks.
- **Honest labels.** Channel counts say "imported history" (Takeout, not live tracking);
  affinity is labelled "match … similarity, not a probability".
- **No writes.** The page only filters, sorts and copies the server-rendered items.
- **Durations are known-only.** `lang.detect_meta` prints `%(language)s|%(duration)s` in the
  same yt-dlp call; `duration_s` is a nullable `videos` column via the existing `_migrate`.
  Cached or unfiltered rows simply stay NULL, and the header says "n/m timed" when partial.
  A one-off backfill filled today's 50.

Tests: `tests/test_render.py` (12) covers the no-JS baseline, escaping, duration/runtime,
language chip, imported-history label, grid hooks and JSON fields; `test_langcheck` adds
`detect_meta` parsing and duration storage. 185 tests green, `verify` green.

## 2026-11-30 — Channel quality (design A) and the page autoplay links

Owner chose **A**: quality changes the order the page shows and can cost a
channel the last slot; it never decides membership on its own.

- **Measured inputs only.** Subscribers from the channel page (the same innertube
  client discovery already uses, one cached request per channel); channel age as
  a *lower bound* from the oldest stored video, labelled `approx_oldest_upload`
  because YouTube no longer returns the join date to this client (checked
  2026-11-30); cross-links from `videos.bucket = 'related:<seed>'`, which is
  local SQL. Stored per channel with the raw inputs, the score and a `coverage`
  value, so the number can be explained later.
- **Unknown is excluded, not scored 0.5.** The review showed a flat midpoint
  would let an unmeasured channel out-rank a channel measured and found weak. The
  score is a weighted mean over the inputs that are known; coverage is the weight
  they carry.
- **The guard needs coverage.** A channel is "poor" only below
  `quality.poor_below` *and* with at least `quality.poor_min_coverage` of the
  weight known. Unmeasured channels are never poor, and the guard never starves a
  band: `take()` runs a second pass that admits poor channels once everything
  else is exhausted.
- **What it is not.** Subscribers measure reach, age measures tenure, cross-links
  measure exposure. All three favour the established, so nothing is ever boosted
  for being big; the score orders and, at the margin, demotes.
- **Budget.** `quality.max_lookups` per run, charged to the shared daily budget
  and skipped under `--no-fetch`. Channels already on today's page are measured
  first, since that is where the display order shows.
- **Page.** Thumbnail is now a link and all three anchors (thumbnail, title,
  "watch") use `watch?v=…&autoplay=1`; the clean `youtu.be` URL stays in
  `data-url` so copy-link, the `.m3u` and Haruna are unchanged. Keyboard Enter now
  opens the item's anchor instead of `data-url`, which had been silently
  bypassing autoplay.

Tests: `tests/test_quality.py` (17) covers parsing, header isolation, score and
coverage, caching, failure, the on-page priority and both sides of the guard.

### Follow-up the same evening: the block detector was too greedy

While seeding quality, the first live batch stopped after 6 of 20 lookups, and
the next batch stopped on its first request. Two things came out of it:

- `discover._is_blocked_body` treated the **word** "blocked" anywhere in a
  response as a block page. A channel page or description can legitimately
  contain it, and one false positive marks the whole source blocked for the run.
  It now requires a real block-page phrase, or "blocked" together with "try
  again".
- `quality.refresh` went through `YoutubeLimiter.call`, whose 3 retries with
  5/15/45 s backoff cost over a minute on the first refusal. Quality is the
  lowest-priority caller: it now paces itself, spends the shared daily budget,
  and **stops at the first failure**. An unmeasured channel is neutral, so
  stopping early costs nothing.
- `quality.max_lookups` default lowered 20 → 10. The IP is throttled after
  roughly 30 requests in a day, so a smaller batch that succeeds is worth more
  than a large one that trips the wall.

After the change: the IP was still throttled, the refresh stopped in under a
second with one skip, and the day's page still rendered correctly (6 of 50
channels measured, display order applied, no console errors).

## 2026-11-30 — Duplicate / same-subject suppression (ships dark)

Owner complaint: "too similar to others I've seen" and "the exact topic covered by
another youtuber". Both are real on the 2026-11-30 feed (50 items, 50 distinct
channels), so this is not a channel problem and `max_per_channel` cannot help.

**Measured first.** On the live pool (~9,000 candidates) a plain cosine gate is
unusable: real duplicates score 0.2–0.34 while unrelated pairs reach 0.15 on
character trigrams alone. The signal that separates them is a *shared name*.

Three designs were tried and two failed on real data:

1. tokeniser + cosine alone — the two Pop!_OS 26.04 videos scored **below** an
   unrelated how-to pair, because the old tokeniser dropped digits;
2. "any rare shared token" — "everything", "know" and "closer look" are rare in a
   small pool, so "Float Card Review … What You Need to Know" was paired with
   "Pop!_OS … Everything You Need To Know";
3. **shipped shape**: a duplicate needs a shared *named* token (proper noun or a
   token with a digit), plus cosine and trigram corroboration; a *theme* needs two
   shared content tokens that appear in at least `theme_df_min` titles, so a
   phrase two titles happen to share cannot cluster them.

Consequences differ by kind, because they mean different things:

- **duplicate** — the same named subject from another channel. One a day.
- **theme** — the third cooking/restoration/Linux video. `theme_cap` per day,
  default 2.

`df` cut-offs scale with the pool (0.1% for a name, 1% for a theme) so they do not
drift as the candidate pool grows. Cross-day suppression is duplicate-only: the
theme quota is a per-day budget, and yesterday's cooking video must not block
today's.

**Ships dark.** `[dup] enabled = false` measures and reports ("topic gate (dry
run) would drop N duplicate(s), M over the theme cap, K repeat(s) of recent
days") but refuses nothing. `freshfeed dup-report --days 30` prints the pairs for
judgment. The residual false positives are visible in that report (e.g. "Company
of Heroes 3" vs "Heroes 3"), which is why the threshold is the owner's call.

The gate is separate from `corpus.tokenize` on purpose: changing the corpus
tokeniser would move affinity, band thresholds and generated queries at once.

## 2026-11-30 — Language verification: paced, block-aware, channel-prior

The IP block exposed a design flaw: `detect_meta` collapsed *every* failure to
`None`, so a refusal ("Sign in to confirm you're not a bot") was indistinguishable
from a timeout. A batch could not react to a block, and nothing recorded that the
day ran degraded.

- **Typed result.** `lang.detect` returns `Lookup(status, raw, duration)` with
  `ok` / `failed` / `blocked`. `detect_meta` stays as a compatibility wrapper.
  Only `ok` is cached; `failed` is retried next run; `blocked` stops the batch.
- **Stop, don't grind.** The first explicit block ends verification and stores
  `lang_blocked_until` (default `filters.block_cooldown_h = 6`). Later runs skip
  lookups until then and say so. The earlier behaviour — 3 retries with 5/15/45 s
  backoff per video — is exactly what makes a throttle worse.
- **Timeout is not a block.** A transient failure must never abandon the day's
  verification.
- **Paced.** `filters.verify_delay` (default 2 s) between lookups. The 50-video
  backfill with no delay is what triggered the block in the first place.
- **Channel prior, never authority.** A verified video answer always wins. A
  channel's first verified language fills in only when a video has no answer of
  its own. A contradicting video marks the channel `mixed` and the prior stops
  being used, so a bilingual channel cannot hide a video behind one language.
- **Visible.** A block or a cooldown writes one warning on the page ("language
  check paused after a YouTube block …"), not one per item.

## 2026-11-30 — Local serve: thumbs up/down and tier-1 knobs

The static page cannot record a click, and the watch sidecar is gone, so the feed
learned from almost nothing. `freshfeed serve` is a stdlib `ThreadingHTTPServer`
on 127.0.0.1 with no dependency and nothing exposed to the network.

- **Token, not trust.** A 0600 token file is injected into the page the server
  serves as `data-feedback-token`; writes need `X-FreshFeed-Token`. The Host
  header must be a loopback name, which blocks DNS rebinding. The token never
  appears in a URL, so it cannot leak through history or a referrer.
- **Feedback is a signal about the source.** 👎 removes the channel from the
  candidate pool (both the bands engine and the legacy selector); 👍 sorts that
  channel's items first inside their bucket. Both are visible in the query, not
  hidden magic.
- **Knobs are overrides, never file rewrites.** `POST /api/knob` validates against
  `config.KNOBS`, stores `override:<name>` in `rules` and appends a
  `config_audit` row. `config.load` applies overrides only for a config that owns
  a database, so a throwaway config cannot inherit the live knobs (this was a real
  bug the first version had).
- **Why not a form POST.** The page uses `fetch` with an explicit header, so a
  cross-site form cannot submit a verdict without the token.

Not built yet: a settings panel in the page (the API exists), and per-item
"more like this" separate from a channel vote.

### Enabled 2026-11-30 (owner decision)

After seeing what the dry run would drop, the owner turned the gate on for the
live config (`[dup] enabled = true`). The dark-mode default stays in the code and
in the generated config, so a fresh install still measures before it refuses.

Checked before switching: a simulated fresh day still fills 50/50 with the gate
on (66 cross-day repeats removed from supply, no same-day collisions in that
draw), so enabling it cannot starve the feed on current supply. Turning it off
again is one line, and `freshfeed dup-report` keeps working either way.

## 2026-11-30 — Phase 3 closed

Closeout written: `CLOSEOUT-PHASE-3.md`. It records what shipped (page links and
autoplay, duplicate/theme gate, channel quality A, block-aware language checks,
local 👍/👎 and knobs), the four owner decisions, what both review rounds changed,
and the honest limitations — chiefly that channel quality is thinly measured and
the language check is degraded because YouTube refuses this IP.

Rollback is one line per feature; the phase is source-only, so `git revert` of
`e4efbf1..929b901` restores Phase 2 behaviour. Nothing in this closeout rewrites an
earlier record: `CLOSEOUT-PHASE-1.md`, `CLOSEOUT-PHASE-2.md` and the verification
notes keep their original wording.

## 2026-11-30 — Votes looked dead, and a 👎 was too harsh

The owner clicked 👍 on the page and nothing happened. Two separate causes, both
fixed:

- **The page was opened as a file.** Votes need the loopback server (the token is
  injected per request), and the **FreshFeed** shortcut pointed straight at
  `today.html`. A click then did nothing at all — no error, no hint. The page now
  says so when it has no token, the buttons are disabled with that reason, and a
  new `bin/freshfeed-page` wrapper starts the server if it is not running and opens
  the served URL. `freshfeed.desktop` points at it. The server also ignores a query
  string on `/`, which had turned `/?v=123` into a 404 while testing.
- **One 👎 muted the whole channel.** That was too harsh for a single click. A 👎
  now dismisses that video and counts against the channel; the channel is muted
  only after `feedback.mute_after` (default 3) **more downs than ups**, and an 👍
  on any video from it clears the deficit (an up-vote deletes the channel's down
  rows). Verified: one down leaves the channel in the pool, three mutes it, an up
  restores it.

Muting is derived from the feedback rows, not a separate flag, so there is one
source of truth and `freshfeed knobs --clear-feedback` resets everything.

## 2026-11-30 — A vote must say whether it was saved

The owner clicked 👍 and reported "zero feedback if anything actually registered".
A changed glyph is not feedback. Now:

- each item carries a status line that reads **"Saving…"**, then **"Saved: more
  from this channel"** or **"Saved: less like this"**, in colour;
- on failure it says **"NOT saved — the vote server is not answering"** and a page
  banner appears, so a dead server can never look like a successful click;
- on load the page fetches `/api/feedback` and restores every saved verdict, so a
  reload never looks like it forgot;
- the header shows "votes live" when the page is being served.

The item row also gained `data-video`, which the restore path needs — without it a
reload silently showed nothing.

The GLM sweep found no regressions (`regressions: none found`). Its three low
findings are fixed here too: a non-ASCII token header returned a dropped
connection instead of 403; token injection depended on a literal `<body ` in the
page; and three test files kept `unittest.main()` above later test classes.

## 2026-11-30 — Settings panel in the page

The knob API existed with no UI. A collapsed `settings` block now sits under the
toolbar and edits the tier-1 knobs in place: items per day, max per channel, the
exploration triple, the discovery floor and the strictness clamp.

- Values load from `GET /api/knobs` when the panel opens; every change posts to
  `POST /api/knob` and reports the outcome in words ("saved … (next run)" or the
  server's rejection reason), never silently.
- It is `js-only` and hidden without a token, so a `file://` copy shows nothing.
- Changes are overrides in the database; `freshfeed knobs --reset NAME` restores
  the config file value.
- Layout caught by a screenshot: the panel was inside the flex toolbar and the
  clamp pair stacked vertically. It now sits below the toolbar as its own block,
  with the pair inline.

## 2026-12-01 — A cut-off is expressed in the units of the df it is compared to

Rarity moved from the candidate pool to the served feed, but the cut-offs stayed
pool-scaled: `Rules.scaled()` rebuilt the rules and discarded the values the
selector had just computed. The result was a knob that looked calibrated and did
nothing.

A threshold and the count it is compared against must share a denominator. When
the df is counted over the feed, the cut-off is a fraction of the feed
(`dup.feed_cutoffs`), and one definition serves both the selector and
`dup-report` so the diagnostic cannot drift from the engine again.

## 2026-12-01 — A run records why it stopped; failure is never inferred from text

`verify` excused any run whose error string contained "budget". discover and
expand join every cause into one message, so a real timeout logged beside a
deliberate stop was excused with it. One field cannot hold two causes and be read
back reliably.

`runs.error_kind` now names a deliberate stop, and the split happens while the
causes are still a list. Readers switch on the kind. A historical text match is
frozen once by the migration and never evaluated again.

## 2026-12-01 — Every selection round leaves a record

A rejected pick clears `served_on`, deletes the `watched` row and decrements the
day's count, so a round can vanish without trace — which is why four slots from
2026-12-01 remain unexplained. Each round now appends to `rounds:<day>` with its
gap, picks, drops and the count before and after, and commits it.

Corollary: a claim that a day is short "because of X" needs the round record, not
an inference from the final count.
