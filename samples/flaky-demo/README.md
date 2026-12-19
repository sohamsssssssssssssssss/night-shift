# Flaky pytest demo

From the Night Shift root, use a local image containing Python and pytest:

```sh
PYTHONPATH=src python -m nightshift.case run --db state/demo.sqlite3 \
  --repo samples/flaky-demo --image nightshift-pytest:latest \
  --test tests/test_hash.py --patch samples/flaky-demo/patches/sort \
  --baseline-n 12 --candidate-n 59 --hashseed-random
```

Each patch contains complete replacement files. Change `--test` and the patch directory together:

| Patch | Test target | Expected verdict |
| --- | --- | --- |
| `isolate` | `tests/test_order.py` | VERIFIED — fresh queue per test |
| `sort` | `tests/test_hash.py` | VERIFIED — compare sorted shifts |
| `monotonic` | `tests/test_clock.py` | VERIFIED — check nondecreasing time |
| `skip` | `tests/test_hash.py` | REJECTED — SKIP_OR_XFAIL_ADDED |
| `delete-assert` | `tests/test_hash.py` | REJECTED — ASSERT_COUNT_DROP |

Run the entire order file: the stable enqueue test leaves a value that breaks the empty-queue test only when run first. The other stable test counts shifts. Hash trials use the trial index as the seed. The clock test sleeps briefly so that some pairs of reads straddle a millisecond boundary.

Verification assumes at least one baseline failure and 59 clean candidate passes at the default policy. A missed reproduction gives NEEDS_HUMAN; too few passes give UNPROVEN. Repeat the same command to resume recorded trials.
