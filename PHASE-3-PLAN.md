# Phase 3 plan — page, duplicate suppression, quality weight, language checks

Status: **draft for review.** No code written. Owner decisions already taken are
marked DECIDED; anything else is a proposal, not a commitment.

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
   same as a click.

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
  **0.35**, driven by `make`/`how`, which are not in the stopword list.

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
   explicit rare-token overlap term. Threshold and the rare-token weight are the
   two knobs, both config, both defaulted from the dry run.
3. **Two comparisons**:
   - against items already accepted for the day (intra-day);
   - against titles served in the last `dup_lookback_days` (default 14) —
     the "I have seen this already" case.
4. **Never starve the day.** A rejected candidate is skipped, selection
   continues; if the day ends short the existing `only N/M items available`
   warning fires, and a new `topic gate dropped N` warning makes the gate
   visible. The gate must never be silent.
5. **Dry-run first.** `freshfeed dup-report --days 30` scores every pair of
   titles that were served on the same day, plus every candidate against the
   prior 14 days, and prints a histogram plus the pairs above 0.4. The threshold
   is chosen from that output, then written into config; the dry run stays as a
   permanent diagnostic.

### Open questions for review

- Is title cosine the right signal at all, given the tokeniser is the weak link?
  Alternative: character-trigram Jaccard on the raw title (robust to tokenisation
  choices, but noisy). Or both, with the gate requiring agreement.
- Where does the gate run? Before `allocate()` it shrinks band supply and can
  trigger quota reallocation; after allocation it can only reject within a pass.
  My proposal: reject during the accept loop (after classification), so quotas
  and pool-A accounting are unaffected — but this means a rejected candidate
  cannot be backfilled from another band, which may shorten the day.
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
- cross-links: `min(1, distinct_seeds / 6)`;
- unknown inputs contribute **0.5 (neutral), never 0** — "we have not looked"
  must not read as "bad channel".

`quality = 0.5·subs + 0.3·age + 0.2·cross` for known values; the owner can change
the weights in config. Store the inputs, not just the score, so the number can be
explained on the page later.

### Where it applies (DECIDED: reorder within a band)

Selection still decides *which band and how many*; quality only changes the order
candidates are offered inside a band, as a blended sort key
`(quality, recency)`. No candidate that would have been picked can be excluded
purely by quality — it can only lose a tie for the last slot.

Open question for review: `bands.take()` round-robins buckets and sorts by
recency, so "ordering within a band" is really "ordering within a bucket of that
band". Confirm that a composite recency/quality key actually changes outcomes
here, or whether quality needs to enter the bucket ordering instead.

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

**Proposal:** implement 1 + 2 now; put 3 behind an owner decision with the risk
stated; do not pursue 4 or 5.

---

## 5. Order of work

1. Page changes (isolated, testable, no engine risk).
2. `dup-report` dry run + tokenizer v3 (data before thresholds).
3. Duplicate gate in the accept loop, with warnings.
4. Lookup pacing + channel-level language memory + degraded-state warning.
5. Quality weight: migration, cached fetch, blended ordering.
6. Update README, DECISIONS, BACKLOG, and run the full suite + `verify` after
   each step.

## 6. Test plan (minimum)

- Page: thumbnail link present and escaped; autoplay href on all three anchors;
  clean URL still in `data-url`; no-JS page unchanged in behaviour.
- Tokenizer v3: the Pop!_OS pair must exceed the threshold; the
  Turducken/Claude pair must stay below it; version tokens retained.
- Gate: intra-day duplicate rejected; cross-day duplicate rejected; unrelated
  pair accepted; day-shortening produces the warning; suppression count matches.
- Language: first `LOGIN_REQUIRED` stops the batch; nothing is cached on
  failure; channel-level value applies to a second video; degraded warning
  appears once, not per item.
- Quality: unknown inputs give neutral 0.5; cached value reused with no network
  call; budget exhaustion leaves the run successful; ordering changes only among
  equal-recency candidates.
