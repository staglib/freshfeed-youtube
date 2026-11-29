# FreshFeed Phase 2 — Technical proposal

Status: **rev 5 — three design rounds + one build sign-off applied** · 2026-11-29 ·
supersedes the discovery section of `SPEC.md`
Scope: discovery, selection, and watch telemetry. Ingestion, rendering, FreeTube
writes and the systemd schedule are unchanged except where stated.

Rev 5 changes: the design was built and then audited again against the code. The
sign-off found one deploy-blocking defect (cache ingestion deactivated 134 active
channels), a corpus that did not contain the Takeout titles the design was measured
on, a crash on a wrong-shape cache file, and three drifts. All fixed in code except
three spec corrections recorded here (V5 pro-rating, channel-per-day wording, and the
removed `document.title` fallback). §16 records all four rounds.

---

## 1. Purpose

Phase 1 delivered a feed that is novel by local rule and runs unattended. Measurement
after two live days shows two independent defects:

1. **Discovery has never reached the feed.** 0 of 50 items ever served came from it,
   because selection has no *source* dimension at all.
2. **Selection is a one-hop exploitation feed.** Today's 50 items sit at the same
   topical distance from your watch history as your own videos sit from each other.

The first is why discovery is invisible; the second is why the feed cannot broaden.
They are separate defects with separate fixes (§5.2 and §5.3/§5.4); fixing only the
first would leave a working discovery module feeding an unexploratory feed.

**Non-goals:** downloading or archiving video, any use of the signed-in YouTube
account, changing the rendering/FreeTube-write layer, multi-user support.

---

## 2. Evidence base

Measured on the live installation 2026-11-29. Corpus = 5,656 Takeout watch events
(5,473 usable title vectors). Reproduce with §15.

| # | Measurement | Value | Consequence |
|---|---|---|---|
| E1 | Discovery videos ever served | **0 of 50** | feature non-functional |
| E2 | Discovery share of stored pool | **1.9%** (130 / 6,983) | supply dominated by subscriptions |
| E3 | Discovery rows newer than the oldest item served | **50** (RSS: 284) | eligible, still lost the race |
| E4 | User's 134 distinct searches covered by the 8 bucket queries | **3.2%**; 7 of 8 cover **0** | queries were invented, not derived |
| E5 | Intra-list similarity of today's 50 | **0.001** mean, 0.224 max | the list is already diverse |
| E6 | Affinity of today's 50 to nearest watched video | **0.30** median | one hop from known |
| E7 | Leave-one-out affinity *within* the corpus | **0.365** median, **0.170** p10 | reference scale for E6 |
| E8 | FreeTube telemetry available | resume point only; 25 rows; max 2,855 s | insufficient as a signal alone |
| E9 | FreeTube's own subscription cache | **3,622** videos, **2,149** unknown to us | free offline supply |
| E10 | Live playback read over CDP | `currentTime` 0 → 5.77 s, `duration` 137.8, `paused` false | telemetry without a fork |
| E11 | `youtubei/v1/next` with our pinned client version | **21 `lockupViewModel`**, 0 `compactVideoRenderer` | related expansion works; parser targets lockups |
| E12 | `--remote-debugging-port=0` | writes `DevToolsActivePort`; listener bound **127.0.0.1 only** | no fixed open port needed |

### 2.1 Why discovery loses (two mechanisms, not one)

**Binding mechanism — no source dimension.** `select.py:candidates()` returns every
eligible row ordered by `published_at DESC` and `select()` takes the first N passing
the per-channel check. RSS supplies exact timestamps; discovery derives its timestamp
from relative text, so within the same window discovery rows are systematically older.
Pool A is filled first (~25 slots) from 150 takeout-derived never-watched channels
plus 317 subscriptions; the remaining ~25 go to the freshest rows, where 284 RSS rows
outrank the 50 eligible discovery rows. **E1 follows from the absence of a source
quota.**

**Aggravating mechanism — rows silently dropped.** `candidates()` requires
`published_at IS NOT NULL`, and `discover.parse_age()` returns `None` whenever a
result lacks a parseable "N ago" string (premieres, live, missing
`publishedTimeText`). Those rows are discarded before selection, not merely
out-ordered. §5.1 adds a `first_seen` fallback and records date confidence.

**Separate defect — query quality.** E4 is a *relevance* defect. It does not cause E1
(a quota-less selection starves discovery even with perfect queries) and is fixed
separately in §5.3. Both must be fixed; neither alone is sufficient.

### 2.2 Why the list is one-hop

Admission is "published recently and channel not watched lately". Affinity is never
*selected for*, so it lands at the corpus median by default (E6 ≈ E7). The list is
topically diverse (E5) but never leaves the neighbourhood of what you already watch.

**Confidence, stated honestly.** Title-only TF-IDF cosine on 5–10 token vectors is
sparse and noisy (E5 at 0.001 shows how sparse), and 50 items is a small sample
against 5,473 documents, so the 0.30 vs 0.365 gap has no error bar. The inference is
*provisional*: S1's affinity histogram and §6's per-band attention data will confirm
or refute it. It is not used as an acceptance criterion.

---

## 3. Design principles

| P1 | **Allocate structurally, not adaptively.** At 50 items/day over ~8 buckets a bandit gets ~6 pulls per bucket per day; the 95% interval on a 50% bucket is still ±0.35 after a week. It cannot learn. Fixed quotas with a floor and caps. |
| P2 | **Optimise distance, not similarity.** Intra-list similarity is already 0.001; MMR/diversity re-ranking would change nothing and rewards noise. |
| P3 | **Relevance must be carried by something.** Novel-band items are admitted only when a corpus-derived query carried the relevance; affinity alone never admits them. |
| P4 | **Measure with the signal that exists.** No relevance labels with one user: success = attention per band from real playback. |

Retained Phase 1 constraints: stdlib-only Python; nothing written while FreeTube runs.

---

## 4. Architecture

```
                     ┌──────────────────────────────────────────┐
  Takeout history ──▶│ corpus.py   title/search/description text │
  search history  ──▶│ TF-IDF + inverted index + percentiles     │
  subscription cache▶└───────────────┬──────────────────────────┘
                                     │ affinity, keyphrases, bridges
                     ┌───────────────▼──────────────────────────┐
                     │ queries.py   depth / bridge / probe      │
                     └───────────────┬──────────────────────────┘
   RSS (469 ch) ────┐                │
   FreeTube cache ──┼──▶ collect ────┴──▶ videos (affinity, band, bucket, bucket_kind)
   related endpoint ┘                            │
                                                 ▼
                     ┌──────────────────────────────────────────┐
                     │ bands.py   ledger: quotas, floor, pool A │
                     └───────────────┬──────────────────────────┘
                                     ▼
                        today.html · latest.json · FreeTube playlist
                                     ▲
  FreeTube (CDP) ──▶ telemetry.py ───┘   watch_sessions → watched
```

New modules: `corpus.py`, `queries.py`, `bands.py`, `telemetry.py`, `cdp.py`,
`expand.py`. Modified: `db.py`, `select.py`, `cli.py`, `config.py`, `discover.py`,
`render.py`, `systemd/`, launcher.

**Source vocabulary**, used identically everywhere from here on:

| `videos.source` | Meaning | Counts as "discovery" for the floor? |
|---|---|---|
| `rss` | channel feed, one of your 469 active channels | no |
| `freetube_cache` | FreeTube's own cached subscription feed | no — same channels |
| `discover` | search, pinned or generated (24 queries) | **yes** |
| `related` | one-hop expansion from `youtubei/v1/next` | **yes** |

`discovery` in this document always means `source IN ('discover','related')`.

---

## 5. Detailed design

### 5.1 Corpus and affinity model (`corpus.py`)

**Sources, weighted.** Explicit intent outranks passive history:

| Source | Field | Weight | Notes |
|---|---|---|---|
| Takeout search history | query text | 3.0 | 155 events, 134 unique; strongest signal |
| Takeout watch history | title | 1.0 | 5,656 events; ~90-day retention |
| FreeTube history | title + description | 1.5 | descriptions exist only here |
| Subscriptions | channel name | 0.5 | topical but "more of the same" |
| Telemetry sessions | title, `coverage_s` | 1.0 × | sessions with `coverage_s ≥ 30` only |

**Vectorisation.** TF-IDF, sublinear tf, `2 ≤ df ≤ 0.25·N`, unigrams + bigrams,
lowercased, stopworded. No dependencies. Rationale: in published unsupervised
benchmarks plain TF-IDF scores F@10 35.0 (inspec) vs TextRank 33.95, TopicRank 28.35.

**Affinity.** `affinity(title) = max cosine(title, corpus_doc)` — nearest neighbour,
not centroid: the corpus is multi-modal (12 clusters observed) and a centroid
describes none of them.

**Cost.** Inverted index `term → [(doc_idx, weight)]`; accumulate only over terms
present, take the max. 7,000 candidates × 5,473 docs in pure Python, well under a
second.

**Missing dates.** Discovery rows may lack `published_at` (§2.1). They are admitted
with `date_source='first_seen'` and ranked by `first_seen`; RSS/pool rows keep
`published`. `videos.date_source` records which.

### 5.2 Selection: one budget ledger (`bands.py`, replaces `select.select`)

**Definitions**

| Symbol | Value | Meaning |
|---|---|---|
| `T` | `target_items` (50) | total |
| `q[b]` | depth 30, adjacent 12, novel 8 | band quota, `Σq = T` |
| `F` | `discovery_floor` (10; 6 during S1) | **global** discovery budget, not per band |
| `P` | `ceil(T·0.5)` = 25 | pool A minimum (Phase 1 guarantee) |

When `novel_enabled = false` (S1), `q[novel]` is moved to `adjacent` at load time, so
the split becomes **30 / 20 / 0** and `Σq = T` still holds. No row is "dropped
because it is novel": with the band disabled, low-affinity rows classify as
`adjacent` (see Classification).

**Thresholds.** Computed from the **candidate** affinity distribution of the day, not
from corpus self-affinity (rev 1 compared two different distributions on different
scales):

```
depth_min = quantile(candidate_affinity, 0.75)   clamped to [0.20, 0.60]
novel_max = quantile(candidate_affinity, 0.10)   clamped to [0.05, 0.25]
```

Written to the run log daily. Fewer than 20 candidates, or `depth_min` pinned at the
lower clamp → `weak_supply` recorded. Percentiles keep bands non-degenerate; the
clamp stops a bad day from promoting noise into "depth".

**Classification.**

```
if novel_enabled and aff < novel_max and provenance in {bridge, probe, related} -> novel
elif aff >= depth_min                                                        -> depth
else                                                                         -> adjacent
```

`provenance` is `videos.bucket_kind`. Note the deliberate asymmetry: a low-affinity
item whose provenance is `pinned`, `cache` or `rss` is **adjacent**, not novel — it
has no corpus-derived connection to justify novelty (P3). This is also what makes S1
work: with novel disabled, pinned-bucket search results are admissible as adjacent.

**Allocation — quota follows supply, computed once, no transfers.** Rev 2 moved quota
in the wrong direction; rev 3 fixed the direction but left two arithmetic defects (a
stale surplus that over-donated, and a shortfall with nowhere to go that left the list
at 45 of 50). Both are avoided by computing the quotas once instead of transferring
between bands:

```
ceiling[novel] = ceil(1.5 * configured.novel)          # hard cap on the noise band

# 1. every band starts at min(configured, supply)
for b in (depth, adjacent, novel):
    q[b] = min(configured[b], supply[b])

# 2. fill the deficit in priority order, never exceeding a band's supply
D = T - sum(q)
for b in (depth, adjacent):                 # real topics first
    grow = min(D, supply[b] - q[b]); q[b] += grow; D -= grow
grow = min(D, ceiling[novel] - q[novel], supply[novel] - q[novel])   # novel only after both
q[novel] += grow; D -= grow

# 3. whatever is left cannot be filled
if D > 0: short_day(D)
```

No loop, no mutable `surplus`, and `q[b] ≤ supply[b]` holds by construction. Novel
still cannot dominate: it only grows after depth and adjacent are exhausted, and never
past its ceiling.

**Passes**

```
# pass 0 — global discovery floor, charged to each item's own band
taken = 0
for row in round_robin(discovery_rows):     # source in {discover, related}
    b = row.band
    if taken < F and used[b] < q[b] and admissible(row):
        accept(row); taken += 1

# pass 1 — pool A first, across bands
for b in (depth, adjacent, novel):
    take(band[b], budget=min(q[b]-used[b], P - pool_a), only_pool_a=True)

# pass 2 — fill remaining band quota from any source
for b in (depth, adjacent, novel):
    take(band[b], budget=q[b]-used[b])

# no pass 3. Quotas were already capped at supply in the allocation step, so a short
# day means D > 0 at allocation time; it is recorded there, not discovered late.
```

`take()` iterates **query buckets round-robin** and applies: one item per channel per
day, no video served twice (the same id is never re-offered), no Shorts, no dismissed,
`watched`/`saved` exclusion, and the trailing-7-day per-*query* cap.

**Invariants** (asserted in code and in tests)

1. `Σq[b] = T`, or `Σq[b] = eligible_supply < T` with `short_day` recorded.
2. `q[b] ≤ supply[b]` for every band, by construction; `q[novel] ≤
   min(supply[novel], ceil(1.5·configured.novel))`.
3. Every accepted item is charged to exactly one `q[b]`, and `used[b] ≤ q[b]` always.
4. `accepted = Σq[b]`, so `accepted ≤ T` always and `accepted = min(T, depth_supply +
   adjacent_supply + min(novel_supply, ceiling))`.
5. `pool_a ≥ min(P, pool-A supply)`; a shortfall warns and is visible in V6b.

**Worked examples.** Constants `T=50`, `q=(30,12,8)`, `P=25`, `F=10`.

*(a) Ample supply* — depth 100, adjacent 40, novel 20; pool-A supply 40.
No adjustment. Pass 0 takes 10 discovery rows charged 5/3/2 (pool A 10). Pass 1
spends the remaining pool-A budget 15 in depth → depth 20, pool A 25. Pass 2 fills
depth +10, adjacent +9, novel +6. **Total 50, bands 30/12/8, pool A ≥ 25.**

*(b) Discovery concentrated in one band* — all 10 discovery rows classify novel;
novel armed; RSS supplies the rest.
Reallocation: novel supply 10 ≥ 8, no shortfall. Pass 0 takes 8 into novel (novel
quota reached) then stops, `floor_partial` recorded (8 of 10). Passes 1–2 fill
depth 30, adjacent 12, novel 8. **Total 50.** The floor is a budget, not a promise;
a concentration in one band cannot exceed that band's quota.

*(c) Thin bands* — supply depth 60, adjacent 4, novel 1.
`q = (30,4,1)`, `D = 15`. Depth grows by 15 → `q = (45,4,1)`, `D = 0`.
**Total 50**, and every quota is within its supply.

*(d) Thin pool A* — pool-A supply 12, bands ample.
Quotas unaffected. Pass 0 takes 10 (pool A 10), pass 1 adds 2, pass 2 fills from
pool B. **Total 50, pool A 12** — invariant 5 satisfied via `min(25,12)`, V6b goes
red, which is the correct signal (Phase 1 made the same promise and the same
allowance).

*(e) Trapped surplus* — supply depth 33, adjacent 4, novel 13 (total supply 50).
`q = (30,4,8)`, `D = 8`. Depth grows by its surplus 3 → `q = (33,4,8)`, `D = 5`.
Adjacent has no surplus. Novel grows by `min(5, 12−8) = 4` → `q = (33,4,12)`, `D = 1`.
**Total 49, `short_day(1)` recorded.** One item is deliberately not served: the
alternative is a 13th novel item, and the ceiling exists to stop the noise band from
absorbing a bad day. The shortfall is reported, not hidden. This is the case rev 3 got
wrong by leaving the list at 45 and blaming supply.

**Per-query cap.** Enforced on the **non-NULL** `videos.bucket` value; rows with
`bucket IS NULL` (RSS, cache) are exempt. (Rev 2 said "excluding `unassigned`" — but
`unassigned` exists only in selection-time `COALESCE`; the stored value is NULL.)
Each of the 24 generated queries writes its **own distinct `videos.bucket` string**
(not just `bucket_kind`), otherwise V7 cannot see a single query flooding. Cap =
`≤ 35%` of the trailing 7 days' **actually served** items; the denominator is read
from the database, never assumed to be 350.

**Determinism.** No RNG. Same DB and day → identical list; ordering inside a bucket is
`published_at DESC` (or `first_seen`), and round-robin decides bucket order.

### 5.3 Query generation (`queries.py`)

Three families, generated from the corpus, capped at 24 queries/run. Each query
writes `videos.bucket = "<family>:<slug>"` and `videos.bucket_kind = family`.

**Family 1 — depth (≥6).** Top TF-IDF keyphrases, 1–3 words, ≥2 corpus occurrences,
used verbatim. Filter: last week, videos only, medium or long duration.

**Family 2 — bridge (≥6).** PMI bridge terms (renamed from "adjacent" in rev 1 to
avoid collision with the band). With anchor pairs `(a, c)` from the two most
dissimilar top clusters:

```
PMI(x, y)  = log( P(x,y) / (P(x)·P(y)) )          # co-occurrence over the daily pool
bridge(b)  = argmax_b  min( PMI(b, a), PMI(b, c) )
subject to cos(a, c) < 0.35                       # anchors are themselves unrelated
query      = "a b"  and  "c b"                    # qualified intersections
```

Co-occurrence corpus is the fetched candidate pool (thousands of titles), not the
watch history, which is too sparse for stable PMI. Filter: last month.

**Family 3 — probe (≥4).** Depth phrase perturbed three ways: out-of-region
(`hl`/`gl` rotating over US/DE/JP/BR, measured to change 14–16 of the top 20),
last-hour (`params = EgIIAQ==` **[verified]**), long-form (`EgIYAg==`).

**Pinned queries** remain supported. Their `bucket_kind` is `pinned`, so they are never
novel-admissible, but they are always adjacent-admissible.

**Explainability.** `freshfeed queries --explain` prints family, source terms, corpus
count, filter and resulting query. No query ships that cannot be explained in one line.

### 5.4 Supply expansion (`expand.py`)

**a) Related-video expansion.** Seeds = up to 20 videos from adjacent-band items you
engaged with (`coverage_s ≥ 50%` of duration) once telemetry exists; before that,
adjacent-band served items. One `youtubei/v1/next` call per seed. **[verified]** 21
`lockupViewModel` entries with our pinned client version; `compactVideoRenderer`
absent on WEB. Parser targets lockup `contentId` with nested `contentVideoRenderer`,
captured as a fixture in S0 before code depends on it. Fallback if the shape moves:
`TVHTML5_SIMPLY_EMBEDDED_PLAYER` returns `compactVideoRenderer` (20 items, verified
by the research agent). Keep only candidates whose channel is unknown or inactive —
that is what makes the hop horizontal. Cap 400/day. `videos.source='related'`.

**b) FreeTube subscription cache.** Read `~/.config/FreeTube/subscription-cache.db`
read-only alongside the existing writer: 3,622 videos with publish times and
durations, 2,149 unknown. `source='freetube_cache'`, no network. Deliberately **not**
counted as discovery: it is the same channels.

**c) Region and last-hour probes** (as in §5.3).

**Rejected: channel "related channels"** — tab removed in 2023; legacy param returns
the Home payload.

### 5.5 Telemetry sidecar (`telemetry.py`, `cdp.py`)

**Transport.** `cdp.py` implements RFC 6455 client framing: outbound frames masked
(clients mask, server frames are unmasked), 7/16/64-bit lengths, and **control frames**
(ping/pong/close) handled. ~140 lines, stdlib, localhost only.

**Attachment.** FreeTube launches with `--remote-debugging-port=0` **[verified]**:
Chromium writes `<user-data-dir>/DevToolsActivePort` and the listener binds
`127.0.0.1` only. The sidecar reads the port from that file, so no port is
permanently open. A user-level systemd service polls for the file every 5 s.

**Security, stated plainly.** An attached CDP client can execute arbitrary JavaScript
in the renderer *as this user* — read files the app can read, use the network, read
FreeTube's own NeDB stores. That is inherent to attaching a debugger. Mitigated to
loopback-only, only-while-running, and a file the user can delete; not made safe. The
closeout will say so.

**Sampling.** One `Runtime.evaluate` per second returning `{t, d, p, e, r, id}`.
Polling rather than event subscription: nothing is injected to lose on navigation.

**Element selection.** `querySelector('video')` may return a preview element. Prefer
an element with `!paused && readyState > 0`; else one whose `currentSrc` starts with
`blob:`; else the largest `duration`. The chosen element is logged once per session so
a wrong pick is visible rather than silent.

**Video id.** `location.hash` parsed with `/watch\/([\w-]{11})/`; the raw hash is
logged at every session start. On failure the session is written with `video_id = NULL`
and a counter increments; the raw hash and the title are logged so a broken route is
diagnosable. (Rev 5 removed the claim that `document.title` is used as a fallback:
a title cannot be matched against `videos`, so a NULL id plus the counter is the
honest behaviour and V9 surfaces it.) Route format is verified in
S4 before the stage is declared done.

**State machine.** One session per `video_id`, opened on hash change or when a playing
element appears for a new id.

| Transition | Rule |
|---|---|
| accumulate | `0 < Δt < 3.0` **and** `paused == false` → `played_s += Δt`; append interval `[t, t+Δt]` |
| seek | `|Δt| ≥ 3.0` → `seeks += 1`; **no** interval appended |
| pause | false→true flip → `pauses += 1`; **no flush** |
| complete | `ended`, or `max_pos ≥ 0.95·duration` |
| flush | hash change, disconnect, or (`paused == false` **and** `readyState ≥ 3` **and** no advance for 30 s) |
| buffering | `readyState < 3` → nothing accumulates and no flush: a stall is not an exit |
| discard | on flush, if `played_s < min_session_s` the session is not written |
| reopen | if the same id plays again after a flush, a **new** session row is written |

**`coverage_s` is the length of the union of the playback intervals**, not the sum of
the deltas. Rev 2 summed deltas into both fields, which made `played_s ≡ coverage_s`
and reduced `attention` to `played/duration` (able to exceed 1.0 on a re-watch). With
the union restored:

- re-watch 0→20 s twice: `played_s = 40`, `coverage_s = 20`;
- skip through 5→60 s: neither field grows, `seeks = 1`;
- watch straight through 0→600 s: both 600.

**Attention.** `attention = coverage_s / duration`, capped at 1.0. Completion alone
cannot distinguish "watched the end" from "left it playing", so the report ranks bands
by attention and shows completion as a secondary column.

**Persistence.** `watch_sessions` (§5.6). A session with `coverage_s ≥
count_as_watched_s` **or** `coverage_s ≥ count_as_watched_frac·duration` also inserts
into `watched` with `origin='telemetry'` — today the only true watch evidence is a
Takeout export, so anything seen in FreeTube is re-offered until the next export.

### 5.6 Schema

New columns go through the existing `PRAGMA table_info`-gated `_migrate()`
(`db.py:99`), **not** bare `ALTER`, because `db.init()` re-runs on every command:

```python
# in db._migrate(), following the Phase 1 pattern
for name, decl in (("affinity", "REAL"), ("band", "TEXT"),
                   ("bucket_kind", "TEXT"), ("date_source", "TEXT")):
    if name not in columns("videos"):
        conn.execute(f"ALTER TABLE videos ADD COLUMN {name} {decl}")
```

```sql
CREATE TABLE IF NOT EXISTS watch_sessions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id   TEXT,                      -- NULL if the route could not be parsed
  started_at TEXT NOT NULL,
  ended_at   TEXT,
  duration_s REAL,
  played_s   REAL NOT NULL DEFAULT 0,
  coverage_s REAL NOT NULL DEFAULT 0,
  max_pos_s  REAL NOT NULL DEFAULT 0,
  seeks      INTEGER NOT NULL DEFAULT 0,
  pauses     INTEGER NOT NULL DEFAULT 0,
  completed  INTEGER NOT NULL DEFAULT 0,
  served_on  TEXT,
  band       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_video ON watch_sessions(video_id);
CREATE INDEX IF NOT EXISTS idx_sessions_start ON watch_sessions(started_at);
```

Old rows get `band = NULL` and are excluded from band statistics.

### 5.7 Config

```toml
[bands]
enabled = true
depth = 30
adjacent = 12
novel = 8
novel_enabled = false       # armed in S3, once bridge/probe supply exists
discovery_floor = 10        # S1 runs 6; raised at S2
pool_a_min_pct = 0.5
per_query_week_cap = 0.35   # non-NULL videos.bucket only
depth_clamp = [0.20, 0.60]
novel_clamp = [0.05, 0.25]

[discover]
generated = true
max_queries = 24
min_depth_queries = 6
min_bridge_queries = 6
min_probe_queries = 4
gl_pool = ["US", "DE", "JP", "BR"]
last_hour_slices = 2

[expand]
enabled = true
seeds = 20
max_candidates = 400
require_unseen_channel = true

[telemetry]
enabled = true
sample_ms = 1000
min_session_s = 5           # sessions shorter than this are discarded
count_as_watched_s = 30
count_as_watched_frac = 0.5
```

`max_age_days` is 30 in the live config; the code default is 14 (`config.py:27`).

### 5.8 Commands

| Command | Behaviour | Writes? |
|---|---|---|
| `freshfeed queries [--explain]` | the day's queries, with provenance | no |
| `freshfeed affinity [--rebuild]` | rebuild index, print threshold decision | cache only |
| `freshfeed expand [--dry-run]` | related-video expansion | yes (videos) |
| `freshfeed telemetry [--once]` | sidecar daemon or one sampling pass | yes (sessions) |
| `freshfeed report [--days 7]` | band/query attention table | no |
| `freshfeed run` | unchanged surface: collect → discover → select → render → push | yes |

---

## 6. Measurement and acceptance criteria

`verify` keeps its four Phase 1 checks and adds five. Denominators come from the
database (actually served items in the window), never from `7 × 50`.

| Check | Rule | Failure meaning |
|---|---|---|
| V5 discovery reaches the feed | over the last 7 days: every **served** day ≥ `ceil(floor/2)` items with `source IN ('discover','related')`, **and** the week total ≥ `ceil(5·floor·served_days/7)`; a day with nothing served is not evaluated, and a window with no served days fails explicitly | the floor is not being honoured (tied to the mechanism, not an absolute count) |
| V6a band split | each **armed** band within ±3 of its **effective** (post-allocation) quota as logged that day | selection drift |
| V6b pool A interaction | pool A ≥ 50% of served, and no `pool A short` warning for 7 days | bands starving the Phase 1 guarantee |
| V7 query concentration | no non-NULL `videos.bucket` > 35% of served in the trailing window | one query flooding |
| V8 threshold sanity | `depth_min`/`novel_max` inside clamps and stable within ±0.10 day-to-day; `weak_supply` not set for 3 consecutive days | bands degenerating, or supply collapsing |
| V9 telemetry liveness | sidecar attached in the last 48 h whenever `history.db` mtime moved; and of sessions with a non-NULL `video_id`, ≥ 80% match a served or watched id | sidecar dead, or id parsing broken |

Rev 1's V8 was tautological (a band tested against the thresholds that define it) and
is replaced. V9's "FreeTube ran ≥ 3 h" was unmeasurable and is replaced by
`history.db` mtime, which is direct evidence the app recorded playback.

`freshfeed report` prints, per band: served, sessions, median attention, median
`played_s`, completion. **Success criterion at day 14: adjacent-band median attention
≥ 50% of depth-band median attention, and novel-band attention not collapsing to
zero.** Attention, not completion.

Baselines that must not regress: intra-list similarity ≤ 0.10; pool A ≥ 50%; zero
re-serves; zero failed runs.

---

## 7. Test plan

Unit tests (no network, no app), added to the existing 28:

1. threshold computation: percentiles, clamps, `weak_supply`, synthetic corpus;
2. ledger invariants: `Σq = T` when supply allows; `q[b] ≤ supply[b]` for every band
   and every counterexample below; `q[novel] ≤ ceil(1.5·novel)`; total ≤ 50;
3. allocation: example (c) numerically → `q=(45,4,1)`, total 50; example (e) →
   `q=(33,4,12)`, total 49, `short_day(1)` recorded; a case where depth and adjacent
   are both exhausted and novel absorbs up to its ceiling but not past it;
4. **regression, rev-2 bug:** a novel-heavy discovery floor yields exactly 50 and at
   most `q[novel]` novel items;
5. **regression, rev-1 bug:** discovery rows older than every RSS row still get their
   floor (E1/E3);
6. per-query cap: NULL `bucket` exempt; denominator follows actual served counts on a
   short day; two queries with distinct `bucket` strings are counted separately;
7. pool A interaction, including a day with pool-A supply 12 (expect 12 and a warning);
8. band-disabled mode: `novel_enabled=false` → split is 30/20/0 and low-affinity
   pinned rows are admitted as adjacent;
9. determinism: same DB twice → identical list;
10. query generation: deterministic, family minimums, distinct `bucket` per query,
    every query explainable;
11. PMI bridge: synthetic co-occurrence yields the intended term; no bridge when
    anchors are similar;
12. `lockupViewModel` parsing from a captured fixture, plus the `compactVideoRenderer`
    fallback fixture;
13. subscription-cache ingestion: dedupe, malformed lines, empty file;
14. telemetry state machine from recorded JSON: straight play, long pause (session
    survives), seek-through (coverage ≈ 0), re-watch (played 2× coverage), completion,
    abandon, sub-`min_session_s` discard, reopen after flush;
15. CDP client: masked outbound, unmasked inbound, 7/16/64-bit lengths, ping/pong/close;
16. id extraction: valid hash, invalid hash (NULL id + counter), title fallback;
17. migration idempotency on a Phase 1 database copy, run twice.

Integration (manual, recorded in `verification-phase2-*.md`): one full `run` against a
copied `feed.db`; one FreeTube launch through the new launcher; one recorded session
matching what was watched.

---

## 8. Rollout

Seven stages, each revertible by config flag or by removing a launcher argument.

| Stage | Change | Flags | Acceptance |
|---|---|---|---|
| S0 | instrument only: `affinity`, `band`, `bucket_kind`, `date_source` recorded; behaviour unchanged | `bands.enabled=false` | affinity histogram over the existing pool; thresholds stable across 3 runs; `next` and cache fixtures captured |
| S1 | cache ingestion + band selection, depth/adjacent only | `bands.enabled=true`, `novel_enabled=false`, `discovery_floor=6` | V5 (floor 6), V6a (30/20/0), V6b, V7 green; 50 items |
| S2 | generated queries | `discover.generated=true`, `discovery_floor=10` | family minimums; distinct `bucket` per query; discovery pool share > 15%; V5 green at floor 10 |
| S3 | arm the novel band | `novel_enabled=true` | V6a green with three bands; report shows novel-band attention |
| S4 | telemetry sidecar + port-0 launcher | `telemetry.enabled` | V9 green; one session matches what was watched; id extraction verified |
| S5 | related expansion + region/last-hour probes | `expand.enabled` | ≥ 10/day `source IN ('discover','related')` sustained for 7 days **with `related` contributing ≥ 3/day**, so the floor is not carried by search alone |
| S6 | enforcement: V5–V9 in the timer path, weekly report | — | 7 consecutive green days |

Why S1 works now: with `novel_enabled=false`, low-affinity pinned search results
classify as **adjacent** (not dropped), so the 8 pinned buckets can satisfy a floor of
6. The cache is ingested in S1 for pool and supply, but never counted as discovery —
E4's low-relevance buckets mean search alone cannot carry a floor of 10, which is why
the floor is 6 until S2 generates real queries.

Rollback per stage; no stage needs a database restore. Phase 1 rollback remains the
outer fallback.

---

## 9. Risks

| Risk | Likelihood | Impact | Mitigation | Detection |
|---|---|---|---|---|
| FreeTube DOM/route change breaks telemetry | Medium | telemetry stops | probe a bare `<video>` and the hash, not FreeTube internals; element identity logged | V9 red |
| CDP port abused by local process | Low | app control as this user | port 0 + `DevToolsActivePort`, loopback only, only while running; risk stated in closeout | stated, not hidden |
| `lockupViewModel` shape changes | Medium | related expansion breaks | fixture in S0; `compactVideoRenderer` via TVHTML5 fallback | zero related candidates + warning |
| YouTube blacklists client version | Medium | discovery 400s | pin version, rotate on failure, per-bucket errors (Phase 1) | run log, V5 drop |
| Novel band empty or noisy | Medium | short list or noise | armed only in S3; provenance-gated; deficit goes to depth and adjacent first | V6a |
| Search alone cannot sustain the floor | Medium | V5 red between S2 and S5 | floor tied to measured supply; `floor_partial` recorded; S5 adds `related` | V5, run warning |
| TF-IDF on titles too coarse | Medium | bands mis-sort | descriptions from FreeTube history/related payloads; model2vec (31 MB) fallback | V8, report |
| 90-day history retention truncates the corpus | Certain | slow drift | percentiles recomputed each run; telemetry adds fresh text | report shows corpus size |

**Known unfixable:** YouTube impressions are not exported and cannot be reconstructed.
Bands and telemetry narrow that gap for what this tool serves; they cannot close it.

---

## 10. Effort

| Task | New/changed | LOC (est.) | Stage |
|---|---|---|---|
| `corpus.py` + affinity + thresholds | new | 240 | S0 |
| `bands.py` ledger | new | 210 | S0–S1 |
| FreeTube-cache ingestion | new | 80 | S1 |
| `queries.py` (three families, PMI, explain) | new | 260 | S2 |
| `discover.py` family/param support | modify | 90 | S2 |
| `expand.py` (related) | new | 160 | S5 |
| `cdp.py` + `telemetry.py` + unit | new | 380 | S4 |
| `db.py` migration + sessions | modify | 80 | S0 |
| `verify`/`report` additions | modify | 180 | S6 |
| tests (17 groups) | new | 500 | all |
| docs (README, SPEC, DECISIONS, closeout) | modify | — | all |

~2,200 lines including tests, staged so the E1 fix (S0–S1) lands before telemetry.

---

## 11. Explicitly rejected

| Option | Why rejected |
|---|---|
| **Fork FreeTube** | Unnecessary: CDP gives live playback state (E10). Costs AGPL-3.0, ~44 MB, ~1,700 commits/yr in the files a fork edits, and its importer drops unknown fields. Fallback only if an in-app UI is ever needed. |
| **Bandit allocation** | No statistical power at 50 pulls/day (P1). |
| **MMR / diversity re-ranking** | List similarity already 0.001 (E5). Rewards noise. |
| **Embeddings now** | TF-IDF + nearest neighbour suffices at 5.5k documents, zero dependencies. model2vec blink-8M (31 MB, numpy-only) is the upgrade path. |
| **Channel "related channels" crawl** | Tab removed 2023; payload not isolated. |

---

## 12. Contributing back

1. **`watchlog` — an MIT-licensed sidecar.** ~380 lines: CDP attach, session state
   machine, JSONL out. Works against any Electron/Chromium video app. Published
   standalone so it carries no AGPL and no project baggage.
2. **FreeTube upstream: opt-in local telemetry hook.** A setting that POSTs
   `{videoId, played_s, coverage_s, seeks, completed}` to a user-configured URL on
   pause/end, ~200 lines in the write path already documented in
   `src/renderer/views/Watch/Watch.js`. Removes the debugging port entirely. A small,
   reviewable PR in a project that has declined "algorithmic homepage" and "continue
   watching" but has never been asked for local telemetry.

The band method itself is not novel, so it is a write-up at most; the sidecar is the
contribution worth making.

---

## 13. Open questions for the owner

1. **Band split** — ship staged (30 / 20 / 0 for S1, then 30 / 12 / 8 at S3), or go
   straight to three bands once S2 supply exists?
2. **Dependencies** — keep stdlib-only (current plan), or allow `numpy` + model2vec
   (31 MB) for better topical sorting from the start?
3. **Telemetry exposure** — accept a loopback debugging port while FreeTube runs
   (recommended; it is what makes the loop measurable), or gate it behind a menu entry
   you choose deliberately?
4. **In-app dismissal** — with CDP attached we could inject a "dismiss" control into
   the page without forking. Worth adding, or keep dismissal as CLI?
5. **Contribute back** — publish the sidecar and file the FreeTube PR, or keep local?

---

## 14. The prerequisite this design cannot manufacture

The loop only produces data if FreeTube is how you watch. Today `history.db` holds 25
entries; the Takeout export holds 5,656 events over ~90 days. If most viewing stays on
youtube.com, bands still work (they need no telemetry) but the report and the
exploration learning stay thin.

---

## 15. Reproducing the evidence

Read-only scratch scripts used for §2:

- `/tmp/opencode/ff_phase2_analysis.py` — corpus, query overlap, intra-list similarity, funnel
- `/tmp/opencode/ff_cluster.py` — 12-topic clustering, drift
- `/tmp/opencode/ff_intent.py` — search-history coverage, calibration
- `/tmp/opencode/cdp_probe.py`, `/tmp/opencode/cdp_play2.py` — CDP feasibility proof

Fold the useful parts into `tools/` during S0 and delete the rest; nothing may depend
on `/tmp`.

---

## 16. Review log

Three adversarial design rounds by `deepseek/deepseek-v4-pro#high`, all against the
real source files, plus a fourth sign-off round against the shipped code. Round 1:
"not sound enough to implement as written" (6 HIGH, 11 MED, 5 LOW). Round 2: "not
sound" (3 NEW HIGH from the round-1 rewrite). Round 3: "sound with fixes" (2 NEW
MEDIUM in the round-2 arithmetic, plus one flush ambiguity). Round 4 (sign-off):
"not signed" (1 HIGH, 3 MED, 4 LOW). All accepted; none contested. Total 45 findings,
all closed in rev 5.

### Round 1

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 1 | HIGH | Floor vs band quota undefined; novel-heavy floor yields 52 items | Ledger with invariants; floor charged to band quota |
| 2 | HIGH | Novel band empty in S1, so V6 could not pass | Novel disabled until S3; low-affinity rows reclassify to adjacent |
| 3 | HIGH | 7-day cap on `bucket_kind` throttles RSS to ~17/day | Cap on non-NULL `videos.bucket`; denominator from DB |
| 4 | HIGH | "No advance for 30 s" cannot distinguish pause from abandon | Flush requires `paused == false`; reopen on resume |
| 5 | HIGH | Coverage counted seek intervals as watched | Seeks add nothing to coverage |
| 6 | HIGH | Pool A ≥ 50% asserted, never reconciled with bands | Pool A is a ledger budget; V6b tests it |
| 7 | MED | `published_at IS NULL` discovery rows silently dropped | `first_seen` fallback + `date_source` |
| 8 | MED | "Not the quality of the queries" contradicted by E4 | §2.1 separates binding from aggravating causes |
| 9 | MED | Thresholds taken from a different distribution | Thresholds from candidate affinity, with clamps |
| 10 | MED | One-hop claim over-confident | Marked provisional; not an acceptance criterion |
| 11 | MED | V8 tautological | Replaced with threshold-stability check |
| 12 | MED | V9 uptime unmeasurable | `history.db` mtime + id-match rate |
| 13 | MED | V5 an order of magnitude weaker than the floor | Tied to `floor`: `ceil(floor/2)` per served day, pro-rated week target (§6, rev 5) |
| 14 | MED | Migration snippet not idempotent | `_migrate()` + `PRAGMA table_info` |
| 15 | MED | `related-new-channel` missing from the enum | Single enum; channel rule expressed separately |
| 16 | MED | Ships the weaker fixed-port CDP posture | Port 0 + `DevToolsActivePort` is the only config (verified) |
| 17 | MED | Completion inflated by unattended playback | Attention is the success metric |
| 18 | MED | `lockupViewModel` path under-specified | `contentId` + fixture in S0; `compactVideoRenderer` fallback |
| 19 | MED | Floor depletes before S5 | Cache in S1; S5 acceptance is a served rate |
| 20 | MED | `querySelector('video')` and id extraction unverified | Element-selection rule, id fallback, logged hash, V9 counter |
| 21 | LOW | `cdn.py` name; masking described backwards | Renamed `cdp.py`; client masks, server does not; control frames |
| 22 | LOW | 30-day window vs `max_age_days` default 14 | §5.7 states both |
| 23 | LOW | "adjacent" overloaded | Query family renamed "bridge" |
| 24 | LOW | "350 items" assumes full days | Denominators read from the DB |

### Round 2 (new defects in the round-1 rewrite)

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 25 | HIGH | Reallocation sign-inverted: quota added to the band that could not fill it | Rewritten as a transfer from short to surplus-supply band; example (c) added |
| 26 | HIGH | `played_s ≡ coverage_s` after excluding seeks from both | `coverage_s` restored to an interval union; re-watch example added |
| 27 | HIGH | S1's V5 unachievable: pinned discovery is novel-classified and novel is off | Low-affinity rows reclassify to adjacent when the band is disabled; floor 6 in S1, 10 from S2 |
| 28 | MED | Pass 3 relaxed quotas and broke invariants 1–3 | Pass 3 removed; allocation caps every band at its supply |
| 29 | MED | "Excluding `unassigned`" is wrong — stored value is NULL | Cap applies to non-NULL `videos.bucket`; each query writes a distinct bucket |
| 30 | MED | Three different band splits stated | S1 is 30/20/0 by construction; 30/12/8 from S3; Q1 rewritten |
| 31 | LOW | "Discovery" undefined across checks | Source vocabulary table in §4; `discovery = source IN ('discover','related')` |
| 32 | LOW | V6a referenced an ambiguous quota | Checks the effective post-allocation quota logged that day |
| 33 | LOW | Unused/unexposed config keys | `min_session_s`, `count_as_watched_frac` now specified; floor split removed (global floor) |

### Round 3 (new defects in the round-2 rewrite)

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 34 | MED | Stale `surplus[d]`: never decremented after a transfer, so a surplus band over-donated and `q[d]` could exceed `supply[d]` (worked counterexample: `q=(38,4,8)` against `supply=(33,4,13)`) | Transfer loop removed entirely; quotas computed once by fill-up, so `q[b] ≤ supply[b]` by construction |
| 35 | MED | Trapped surplus: a short band whose only surplus neighbour is exhausted could not pass quota anywhere (novel never received), leaving the list at 45 of 50 with supply available, and `short_day` mis-attributing it to supply | Novel may absorb a deficit **after** depth and adjacent are exhausted, capped at `ceil(1.5·novel)`; example (e) added showing an honest 49 with the shortfall recorded |
| 36 | LOW | Flush rule could not distinguish a buffering stall from an exit, splitting one watch into two sessions with a coverage gap | Flush now requires `readyState ≥ 3`; `readyState < 3` accumulates nothing and never flushes |

### Round 4 (build sign-off, against the shipped code)

Verdict: **NOT SIGNED** — one deploy-blocking defect, three MEDIUM, four LOW.

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 37 | HIGH | `_ingest_freetube_cache` passed `active=0` on update, deactivating every already-subscribed channel (measured: **134 of 469** active channels), and in the same run making `expand` treat them as unseen | Cache ingestion only sets `active=0` on insert; regression test added |
| 38 | MED | The corpus read `videos JOIN watched`, but `seed` stored only video ids, so the Takeout titles the design was measured on were absent | `watched.title` added via `_migrate`, titles parsed and persisted by `seed`, corpus reads them; weight map asserted by test |
| 39 | MED | A valid-JSON but wrong-shape corpus cache raised `KeyError` and crashed every run until deleted by hand | Any load failure rebuilds |
| 40 | MED | V5's week target was pro-rated in code but not in this document | §6 amended |
| 41 | MED | "One served item per channel ever" was never implemented | Spec corrected to per-day; the same video is still never re-served |
| 42 | LOW | `[expand] require_unseen_channel` parsed but unused | Wired, tested in both states |
| 43 | LOW | `document.title` fallback claimed but not implemented | Claim removed; NULL id + miss counter is the behaviour |
| 44 | LOW | `report` attention was all-time while served was windowed | Sessions bounded to the same window |
| 45 | LOW | `min_*_queries` acted as exact caps, so the 24-query budget was never used | Minimums, then fill up to `max_queries` |
