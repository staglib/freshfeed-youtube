# Audit of the Phase 3 work — 2026-12-01

Independent review of the claims made while closing Phase 3, the defects it
found, and what was changed in response. Requested after an unrelated claim was
falsified by the same method.

The Phase 3 closeout ([CLOSEOUT-PHASE-3.md](CLOSEOUT-PHASE-3.md)) keeps its
original wording. This note supersedes its *status claims*, not its content.

## Method

Two reviewers worked read-only on the same repository.

| Reviewer | Access | Brief |
|---|---|---|
| DeepSeek V4 Pro | shell, sqlite, test suite | 10 numbered claims taken from what had been reported; each to be returned VERIFIED / FALSE / UNSUPPORTED with the command and output that decided it |
| Second reviewer | source only, no shell | the same changes from source, weighted to the weakest point: two health checks had been relaxed |

Both were told to be adversarial and to run the reproduction rather than accept
that code "looks right".

## Result

**6 of the 10 claims held.** The failures were not in the code so much as in the
summaries wrapped around it.

| Claim | Outcome |
|---|---|
| `max_per_channel` was ignored, now honoured | held |
| Rarity counted over the feed, "5% / 30%" | **false** — percentages were dead code |
| Guard seeded with the day's served titles | held |
| Deterministic tie-break | held |
| verify tolerances for budget stops and topped-up days | code held, **"10/10" false** |
| 265 tests green, pushed head | tests and push held, **"10/10" false** |
| Today's page numbers (43, 24/19, 41, 25/1/218) | held exactly |
| 7-slot gap was the aborted top-up loop | **unsupported** — 3 drops explain 47, not 43 |
| Kingdom Rush pair not duplicates | outcome held, **reason wrong** (cosine/trigram, not "different games") |
| `novel` folds into `adjacent` | held |

### The three that mattered

- **Dead calibration.** `Rules.scaled()` rebuilt the rules from the pool size,
  discarding the feed-calibrated `dup_df_max` / `theme_df_max` that
  `bands.select` had just computed. The cut-offs were fixed at 8 and 50, not the
  5% / 30% reported. The improvement that *was* real came from counting df over
  the feed, not from the calibration.
- **A check that excused too much.** `verify` excluded any run whose error text
  contained "budget". discover and expand join several causes into one string,
  so a real failure logged beside a deliberate stop disappeared with it.
- **A test that could not fail.** The budget test pasted `verify`'s SQL into its
  own body instead of calling it, so it passed for any change to `verify`.

### The four unaccounted slots

2026-12-01 served 43 of 50. The drop path clears `served_on`, sets
`dismissed = 1` and deletes the `watched` row; only 3 such rows exist, so
`50 - 3 = 47`, not 43. Neither reviewer nor the author could account for the
remaining four. The per-round trail below exists so that a recurrence is visible
rather than inferred.

## Fixes

Committed one per defect, each tested against the tree that the commit produces.

| Commit | Fix |
|---|---|
| `359a4d9` | `Rules.scaled()` keeps caller-supplied cut-offs; `bands.select` passes the feed values |
| `58808a1` | `runs.error_kind`; causes split while still a list, at every writer; `verify` filters on the kind |
| `57071bd` | tests drive `cli.verify()`; the masking case is one joined row |
| `cb89dc6` | per-channel cap honoured across top-up rounds; in-round counter seeded from the day |
| `b7a6761` | every round recorded in `rounds:<day>` and committed |
| `628bcc7` | `dup-report` uses the same `feed_cutoffs()` as the selector |

The pre-commit review found three blockers in the first draft, all fixed before
anything was committed:

1. the rss daily-cut branch still wrote a budget stop with no kind — the false
   positive it was meant to remove would have returned;
2. `_record_round` wrote the trail but never committed, so it was rolled back on
   close and did not exist;
3. the standalone `expand` command logged its errors without the split.

Two further defects were found while testing: the in-round counter started empty,
so a cap of 2 let a top-up round give a channel a third video; and `dup-report`
still scaled from the pool, printing a theme cut-off of 50 while the engine
applied 46.

## Evidence

```
python3 -m unittest discover -s tests     274 tests, OK
python3 -m freshfeed verify                9 PASS, 1 FAIL
```

The failure is real: `V6a band split 2026-12-01: depth 24/28`. The day is short
(43 of 50), so it did not meet its allocation. V6a does not yet distinguish a
short day from a misallocated one — see [BACKLOG.md](BACKLOG.md).

Measured after the fixes, on the live 153-title window:

```
dup-report   153 titles · cut-offs duplicate<=8 theme<=46 · 28 duplicate pairs
fresh day    50/50 items, quota 28/22, short 0
             topic gate dropped 18 duplicate(s), 0 over the theme cap, 256 repeat(s)
```

The cut-off change is near-zero at this window: the name cut-off was already 8,
and the theme cut-off moves 50 → 46.

## Residual risk

- **The four slots are still unexplained.** The trail records them next time; it
  does not explain this day.
- **The run loop's source-error paths are not covered by tests.** A deliberately
  incomplete index still passed 267 tests, because nothing exercises discover,
  expand or rss error logging end to end.
- **`max_per_channel` and `videos` rows cleared by language verification** interact
  across rounds; the new test covers the cap, not the combination.
- **Cut-off calibration is only as good as the window.** With fewer than 10 served
  titles the pool is used, which is the original (blind) behaviour.

## Rollback

The six commits are additive and revert cleanly in reverse order. `error_kind` is
an added column; leaving it in place after a code revert is harmless, and the
migration is idempotent.
