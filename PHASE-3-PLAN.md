# Phase 3 plan — page, duplicate suppression, quality weight, language checks

Status: **draft for review.** No code written. Owner decisions already taken are
marked DECIDED; anything else is a proposal, not a commitment.

Reviewed 2026-11-30 by `opencode-go/hungerg-free`. Its corrections are folded in
below and marked "after review". The three that changed the plan:

- quality-primary bucket sorting **is not** "reorder only" — it changes which
  candidates fill slots, so the earlier description was wrong and §3 now offers
  two honest designs and asks the owner to choose;
- the duplicate gate must prefilter cross-day rows **before** `allocate()` and
  report its own shortage, because `short` is computed before the gate runs;
- channel language must be a **prior**, never authority, and stopping a batch
  needs a typed result from `lang.detect_meta`, which does not exist yet.

Owner decisions (2026-11-30):

- **Group-by-channel view: CANCELLED.** The selector enforces one video per
  channel per day, so the view would render 50 headings with one item each.
- **Autoplay scope: all three link types** (thumbnail, title, "watch").
- **Similarity gate: dry-run first**, threshold chosen from measured numbers.
- **Quality weight: reorder within a band only**, not the allocation ledger.

---

## 1. Page changes (smallest, no engine risk)

Scope: `freshfeed/render.py` only. No database reads or writes change.

1. Thumbnail becomes a link. `.thumb` is a bare `div` today; wrap it in the same
   `<a href>` as the title, keeping `rel="noopener noreferrer"` and `target`.
2. All three anchors (thumbnail, title, "watch") point at
   `https://www.youtube.com/watch?v=<id>&autoplay=1`.
   The clean `https://youtu.be/<id>` stays in `data-url` and in `latest.json`, so
   copy-link, the `.m3u` and the Haruna path are unchanged.
3. The anchor is identical in href for all three, so keyboard Enter behaves the
   same as a click. The custom `Enter` handler currently calls
   `window.open(items[active].dataset.url)` (`render.py:310-312`), which bypasses
   the anchor entirely and loses autoplay; it must open the selected item's
   anchor `href` instead.

Known limit, to be stated on the page if it bites: a click is user activation, so
the browser should allow playback, but YouTube can still ignore `autoplay=1`
(account setting, or a stalled handoff). The page must remain correct when it
does not autoplay — it is an enhancement, not a guarantee.

Verification: real click in the in-app browser, on a served video, confirming the
player starts without a second click; plus the no-JS test that the page is still
a list of working links.

---

## 2. Duplicate / same-subject suppression

### What is actually going wrong

2026-11-30 shipped 50 items from 50 **distinct channels**, so this is not a
channel problem. The overlaps were:

- two channels covering the same Pop!_OS 26.04 release;
- six Linux-desktop items (Ubuntu setup, VMware vs Parallels, Pop!_OS ×2,
  Mint vs CachyOS, KDE) — each in a different bucket, so `max_per_bucket` never
  sees them together;
- four "from scratch" cooking items;
- three car-restoration items.

Existing guards cannot catch these: `max_per_bucket` counts the *query* that
produced an item, `per_query_week_cap` only binds above ~350 items/week, and
`bands.select` never compares two candidates with each other.

### Measured baseline (this is why the gate needs work before it ships)

I ran the current tokeniser (`corpus.tokenize`, unigrams + bigrams, corpus IDF,
cosine) over all 1,225 pairs in today's 50:

- only 10 pairs reached ≥ 0.20;
- the **Pop!_OS pair scored below 0.20** — `tokenize` drops every digit and every
  token shorter than 3 characters, so "Pop!_OS 26.04" reduces to `{pop}` and the
  version — the one thing that identifies the subject — is discarded;
- the highest scoring pair below the real duplicates was
  *"How To Make Turducken"* vs *"How to Connect Claude AI to Roblox Studio"* at
  **0.35**. The only shared token is `make` (`how` is already a stopword; an
  earlier draft of this note wrongly blamed it). That single common verb is
  enough to out-score the genuine same-release pair.

So a straight cosine gate would both **miss the owner's exact complaint** and
**merge unrelated how-tos**. Threshold tuning alone cannot fix a bad feature.

### Proposed design

1. **Tokenizer v3** (bump `TOKENIZER_VERSION`, rebuild the cached corpus):
   - keep version-like tokens: `26.04`, `6`, `98`, `build 42` become their own
     tokens when attached to a product context — concretely, stop dropping
     digit-only tokens that follow or precede a non-stopword alphanumeric token,
     and normalise `pop!_os` → `pop os` (two tokens) rather than `pop`;
   - extend `STOPWORDS` with the verbs/fillers that produced the false positive
     (`make`, `made`, `how`, `new`, `best`, `vs`, `top`, `part`, `full`,
     `official`, `update`, `video`, `tutorial`);
   - keep bigrams, but weight a rare-token match (product/version) above a
     common-bigram match.
2. **Similarity score** = IDF-weighted cosine over the v3 tokens, plus an
   explicit rare-token overlap term. The IDF table must be fitted over the
   **candidates plus the served titles being compared**, not only the history
   corpus: a rare product term that appears nowhere in the watch history has no
   vocabulary entry today and is therefore invisible to the score
   (`corpus.py:159-163,188-205`). Threshold and the rare-token weight are the
   two knobs, both config, both defaulted from the dry run.
   Character-trigram Jaccard on the raw title is kept as **corroboration**, not
   the primary: the pair has to be near on both, which is what stops a single
   common verb from carrying a false merge.
3. **Canonicalise entities** before scoring: `26.04`, `build 42`, `gta 6`,
   `pop_os` become stable tokens, so a version is compared as a version rather
   than as digits that were thrown away.
4. **Two comparisons**:
   - against items already accepted for the day (intra-day);
   - against titles served in the last `dup_lookback_days` (default 14) —
     the "I have seen this already" case.
5. **Placement, corrected after review.** Cross-day duplicates are filtered
   **before `allocate()`**, where they are honestly just unavailable supply.
   Intra-day duplicates are rejected greedily inside `take()`, because only
   there is the accepted set known. Quota, pool-A and the discovery floor are
   otherwise untouched.
   Rejection alone cannot backfill across bands, and `short` is computed before
   the gate runs (`bands.py:241-247,355-359`), so a day that was full and then
   shortened by the gate would emit **no short-day warning**. The gate therefore
   has to report its own suppressions and the shortage it caused.
6. **Never starve the day.** A rejected candidate is skipped, selection
   continues; the existing `only N/M items available` warning fires as it does
   now, and a `topic gate dropped N` warning makes the gate visible. It must
   never be silent, and it must never be the only explanation for a short day.
7. **Dry-run first, and shadow-compare.** `freshfeed dup-report --days 30`
   scores every same-day pair served in that window plus every candidate against
   the prior 14 days, and prints a histogram and the pairs above 0.4. Because
   tokenizer v3 also changes affinity scores, band thresholds and generated
   queries, the gate is shipped dark first: it logs what it *would* have
   rejected for a few days and the complete selection is compared against the
   current one. Only then is the threshold written into config and the gate
   enabled.

### Resolved after review

- **Placement** is settled as in 3/5 above: cross-day before `allocate()`,
  intra-day inside `take()`, with the gate reporting its own shortage.
- **Signal**: cosine stays primary, character-trigram Jaccard corroborates, and
  IDF is fitted over the compared set so rare product terms are not invisible.

Still open:

- Should the cross-day window be days-served or items-watched? Days is simpler
  and matches what the page shows.

---

## 3. Channel quality weight

### Data sources, with what is actually available (checked 2026-11-30)

| input | source | status |
|---|---|---|
| subscriber count | innertube `browse` (same client/key as `discover.py`) | **works** — returns `"6.97 million subscribers"` |
| channel age | About tab `joinedDateText` | **absent** from the WEB browse response; not found in either params variant. UNVERIFIED that any client returns it |
| cross-links | `videos.bucket = 'related:<seed>'` → `COUNT(DISTINCT seed)` | local SQL, no network |
| age fallback | oldest stored upload date for the channel | local SQL; a lower bound, must be labelled as such |

### Shape

`channels` gains (via the existing `_migrate`):
`subscribers INTEGER`, `quality REAL`, `quality_at TEXT`, `age_source TEXT`
(`joined` | `approx_oldest_upload` | `unknown`).

Score, all terms normalised to 0..1 and combined with fixed weights:

- subscribers: `min(1, log10(max(subs, 100)) / 7)` — 10M saturates; the curve
  deliberately compresses the top so a 20M channel is not 20× a 1M one;
- age: `min(1, age_days / 1825)` (five years saturates);
- cross-links: `min(1, distinct_seeds / 6)`.

**Unknown is not 0.5.** A known-zero channel scores 0, so a flat 0.5 for unknown
channels would systematically out-rank known weak ones — the opposite of
neutral. Two acceptable treatments, both to be recorded: renormalise over the
terms that are known and store a `coverage` value, or shrink toward the band's
cohort mean with the amount of shrinkage driven by coverage. Coverage must be
visible, so a channel whose score rests on one guessed input is not presented as
if it were measured.

**What these signals actually are.** Subscribers measure reach, age measures
tenure, cross-links measure how often the discovery graph points at a channel.
None of them measure quality, and all three favour the established. This is a
popularity prior wearing a quality label, and the plan says so wherever the
number is shown.

### Where it applies (needs an owner re-decision)

Review found that my earlier claim was wrong: sorting a bucket by
`(quality, recency)` **changes which candidates fill the slots** whenever supply
exceeds the budget — it is not a tie-break. A `bands.take()` bucket is consumed
in recency order, so reordering it chooses a different set.

There are two honest designs, and the owner's earlier "reorder only" decision was
made against an incorrect description of the first:

- **A. True reorder (membership unchanged).** Select exactly as today, then
  stable-sort the chosen list by quality for display and for the page. Quality
  never changes what is served; it only changes reading order. Cheap, provably
  safe, and almost no effect on the feed.
- **B. Soft prioritisation (membership changes).** Quality participates in which
  candidates fill the last slots. This is what most people mean by "weigh the
  selection", it cannot exclude a channel outright, but it does displace items —
  and, per the note above, it would push the feed toward large, old, popular
  channels, which is the *same direction* the owner is complaining about.

**Recommendation:** implement A now, plus a narrow quality guard rather than a
ranking driver — a channel with a measured, poor score and no cross-links loses
a slot to any other candidate, and nothing is ever up-ranked for being big. That
delivers the owner's ask (quality affects the feed) without turning novelty into
a popularity contest. B stays available behind a config weight that defaults to 0.

### Cost and safety

- one browse request per **new** channel, cached permanently, refreshed after 90
  days; skipped entirely when the shared limiter is blocked or the daily budget
  is exhausted (unknown = neutral, never a failed run);
- deterministic: values are cached, no randomness, no per-run drift;
- must not change any `verify` assertion; the page gains the number only after
  the engine is trusted.

---

## 4. Language verification under the IP block

### What is proven today

- Every yt-dlp player client returns `LOGIN_REQUIRED` / "Sign in to confirm
  you're not a bot": `default`, `tv_simply`, `tv`, `ios`, `mweb`,
  `web_embedded`, `android_vr`.
- The watch page HTML itself returns `LOGIN_REQUIRED`, so this is not a
  yt-dlp-version problem — a browser on this IP is challenged too.
- Direct innertube `player` calls: `WEB`, `IOS`, `MWEB` → `LOGIN_REQUIRED`;
  `TVHTML5_SIMPLY_EMBEDDED_PLAYER`, `WEB_EMBEDDED_PLAYER` → `ERROR`.
- `search` and `browse` still return 200 — discovery and the subscriber lookup
  are unaffected.
- Upstream reports the same symptom as an **IP-level block** that clears after the
  IP changes (yt-dlp issue #15796, same `LOGIN_REQUIRED` for every client).
- Trigger here: a 50-video backfill loop with no delay between calls. The
  scheduled RSS/discover side already has `request_delay` and `daily_budget`;
  the yt-dlp lookups had neither.

### Options, ranked

| # | Option | Works? | Cost / risk |
|---|---|---|---|
| 1 | Pace lookups (sleep 1.5–3 s), cap per day, stop the whole batch on the first `LOGIN_REQUIRED`, surface "language verification degraded" | Probably, with time — it is an IP block, not a permanent ban | Free. Recurs under bursts |
| 2 | Cache language per **channel** once any of its videos is verified | Yes | Free; cuts lookups ~10×. Weak for bilingual channels — must fall back when a video disagrees |
| 3 | Cookies from a **dedicated throwaway Google account** (`--cookies-from-browser`, exported to a 0600 file) | Yes — this is the upstream recommendation | Ties automated traffic to an account; Google's terms prohibit automated access, so the account can be limited or banned. Credentials at rest. Cookies expire and need re-export |
| 4 | PO-token provider (bgutil plugin + local service) | Unlikely to clear `LOGIN_REQUIRED`; the upstream report had a PO provider and still got the IP challenge | Plugin + a background service to maintain |
| 5 | Residential proxy / different egress | Yes, by changing the IP | Paid, or Proton VPN (datacenter IPs are usually *worse*). Starlink CGNAT is not controllable |
| 6 | Improve the title heuristic and accept degraded mode | Yes, by definition | Weaker by nature; already the fallback |

**Answer to "why not sign in":** signing in is exactly the option that works, and
it is what upstream recommends — but it is not free. It attributes automated
traffic to a Google account, it puts a credential on disk, and it expires. It
should be a **separate account that exists only for this**, never the owner's
personal one, and only with explicit approval. Options 1 and 2 cost nothing, fix
the cause we actually created (an unpaced burst), and keep the feed working with
a visible warning instead of a silent quality drop.

### Design, corrected after review

- **Channel language is a prior, never authority.** A verified video answer always
  wins for that video. A channel prior only fills in when the video has no own
  answer. If a later verified video contradicts the prior, the prior is
  invalidated and the channel is marked `mixed` — a video is never rejected
  because its channel was inferred bilingual.
- **Only an explicit challenge stops a batch.** `LOGIN_REQUIRED` (or its raw
  message) — not a timeout, not an empty answer — because treating a transient
  network blip as a block would throw away the day's verification.
- **Persist a cooldown.** The block is per-IP and time-based; storing
  `lang_blocked_until` (rules table) means the next run waits instead of
  re-triggering, and the page can say why.
- **This needs an API change, not just a guard.** `lang.detect_meta` collapses
  every failure to `None` (`lang.py:227-240`) and `_verify_served` returns only a
  dropped count (`cli.py:343-388`), so neither can distinguish "blocked" from
  "no answer". Both need a typed result before the rest of this is possible.
- **Degraded state is visible once.** A single page warning, not one per item.

**Proposal:** implement 1 + 2 now; put 3 behind an owner decision with the risk
stated; do not pursue 4 or 5.

---

## 5. Order of work

1. Page changes (isolated, testable, no engine risk).
2. Typed `detect_meta` result + degraded signalling (small, and everything in §4
   depends on it).
3. `dup-report` dry run, tokenizer v3, shadow comparison of complete selections.
4. Duplicate gate: cross-day filter before `allocate()`, intra-day inside
   `take()`, with suppression and shortage warnings.
5. Lookup pacing, per-day cap, per-channel prior, persisted cooldown.
6. Quality weight: migration, cached fetch, display reorder (design A) and the
   narrow guard; `w = 0` default for design B.
7. Update README, DECISIONS, BACKLOG, and run the full suite + `verify` after
   each step.

## 6. Test plan (minimum)

Tests that would catch a real regression, not a string check:

- Page: `Enter` opens the same autoplay href as the mouse; all three anchors
  carry it; `data-url` stays clean; the no-JS page is still a list of links.
- Tokenizer v3: the Pop!_OS same-release pair must score above the unrelated
  Turducken/Claude pair — the *ordering* of the two pairs is the assertion, not
  a magic number.
- Gate: a day that had full supply and is shortened by the gate still reports
  short; the discovery floor and pool-A backfill still fill; running the same
  day twice (top-up) does not re-admit a rejected duplicate; cross-day
  suppression does not consume a slot silently.
- Language: `LOGIN_REQUIRED` stops the batch and sets a cooldown; a timeout does
  not; nothing is cached on failure; a contradicting video invalidates the
  channel prior and marks it mixed; the degraded warning appears once.
- Quality: a channel with no data is not treated as better or worse than a
  measured channel (`coverage` recorded); a cached value makes no network call;
  budget exhaustion leaves the run successful; design A never changes the chosen
  set.
