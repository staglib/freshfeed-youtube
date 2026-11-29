# Verification — Phase 1

Date: 2026-11-29 · Machine: CachyOS / KDE / Python 3.14 · FreeTube 0.26.0

Evidence was produced on the live installation, not in a scratch copy, because the
live database is the only place the real history exists. The disposable test
database under `/tmp` was used during development only and is not required.

## Test suite

```
$ python3 -m unittest discover -s tests
Ran 28 tests in 0.018s
OK
```

Covers: Takeout HTML/JSON parsing (BOM, nested divs, timezones), RSS parsing and the
UC-prefix recovery, Shorts detection, selection quotas, per-channel/per-day limits,
re-served suppression, dismissal, NeDB duplicate-id collapse, schema migration,
FreeTube push refusal while running.

## Hard guarantees

```
$ python3 -m freshfeed verify
PASS  served video was watched first   0 violations
PASS  per-channel per-day cap          0 violations
PASS  pool A share, last 1d            worst 52% of 50 on 2026-11-29
PASS  source errors in last 24h        0 failed runs
exit=0
```

## Live state at closeout

```
$ python3 -m freshfeed stats
channels        2,956
  active        469
videos stored   6,983
  served        50
  watched ids   5,381
repeats served  0
runs discover   ok 2  failed 0
runs rss        ok 2  failed 0
```

## Scheduling

```
$ systemctl --user list-timers freshfeed.timer
NEXT: Mon 2026-11-30 06:30:20 AST
```

The unit was started manually once (`systemctl --user start freshfeed.service`) and
exited 0 in 5 s, so the timer is not the first test of its own unit file.

## FreeTube integration

- `FreshFeed 2026-11-29` playlist written with **50 videos**, read back and verified,
  visible in the running app (screenshot checked via KWin).
- **133** never-watched channels written to both profiles; the subscriptions feed
  renders them.
- A forced write while the app was running was observed to be overwritten by the app
  on restart — the reason the guard exists and the reason the launcher writes first.

## Discovery

```
$ python3 -m freshfeed discover
buckets    8
found      109
new videos 100
channels   1 discovery channels active
```

Buckets by yield: history 20, craft 18, longform 17, linux 15, technical 13, music 9,
cooking 7, science 1. `science` is weak and should be re-queried.

## What was not verified

- YouTube impressions (what was shown and ignored) — not exported, unknowable.
- FreeTube behaviour on a future schema change — by construction untestable.
- Long-run behaviour beyond two days of real data.
