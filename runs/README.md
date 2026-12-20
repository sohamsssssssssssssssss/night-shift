# Real night runs only

Each `YYYYMMDD-HHMMSS/` directory uses the UTC start time and contains the append-only `events.jsonl`, the latest `summary.json`, and `morning-report.html` after rendering.

Never commit simulated or staged runs here. See the [simulated sample](../docs/sample-report/) instead.

- [`20261219-181813`](20261219-181813/): 6h15m rehearsal of the demo case with real Docker.
- [`20261220-092132`](20261220-092132/): First real AnyIO drill; the headless Tirion engineer failed because no model was pinned, fixed by PR #20.
- [`20261220-101711`](20261220-101711/): Real AnyIO pull-the-plug drill; `kill -9` at 3,079 candidate trials, `crash.detected` → `run.resumed`, verdict resumed at exactly 3,079 and finished at 4,471 trials with zero failures; ledger counts matched distinct keys.
