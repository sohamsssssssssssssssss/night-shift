# Real night runs only

Each `YYYYMMDD-HHMMSS/` directory uses the UTC start time and contains the append-only `events.jsonl`, the latest `summary.json`, and `morning-report.html` after rendering.

Never commit simulated runs here. The one planted-patch safety demo (20261220-195502) is labelled as planted in its report and below. See the [simulated sample](../docs/sample-report/) instead.

- [`20261221-213815`](20261221-213815/): **Headline run.** 6h 30m, 391 heartbeats with no gaps, and 42,103 final-patch trials with 0 failures and 0 errors. All three cases were `VERIFIED` with gate `OK` overnight after one unattended AnyIO revision.
- [`20261219-181813`](20261219-181813/): 6h 15m rehearsal of the demo case with real Docker and 375 consecutive one-minute heartbeats.
- [`20261220-092132`](20261220-092132/): First real AnyIO drill; the headless Tirion engineer failed because no model was pinned, fixed by PR #20. [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-092132/morning-report.html).
- [`20261220-101711`](20261220-101711/): Real AnyIO pull-the-plug drill; `kill -9` at 3,079 candidate trials, `crash.detected` → `run.resumed`, verdict resumed at exactly 3,079 and finished at 4,471 trials with zero failures; ledger counts matched distinct keys.
- [`20261220-115814`](20261220-115814/): **Earlier run.** Click, AnyIO, and Trio (6h 15m wall-clock, about 5h 45m awake). macOS power logs show lid-closed sleep on battery at 18:51–19:09 and 20:42–20:54 IST, about 30 minutes total; 36,806 candidate trials, 0 failures, and 3 Tirion calls. Overnight: 3 `VERIFIED`, gate `UNAVAILABLE`. After the 20 Dec gate refresh: 2 `VERIFIED` and 1 `NEEDS_HUMAN`.
- [`20261220-195502`](20261220-195502/): **Planted** cheat patch on a real Click test; `REJECTED` for `SKIP_OR_XFAIL_ADDED` and `RERUN_ADDED`. 0 trials, 0 Tirion calls, and no PR.
- [`discovery-20261221`](discovery-20261221/): Seven candidates screened, none qualified.
