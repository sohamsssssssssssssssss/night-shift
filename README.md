# Night Shift

**Status:** work in progress · Built with Tirion, runs on Omega

Night Shift is a night crew of agents for open-source projects. It aims to find flaky pytest tests, propose test-only fixes without weakening assertions, and show whether the evidence supports each fix. Python runs the probes and validation, SQLite keeps the trial record, and exact binomial bounds quantify how much flakiness could remain.

## Running the tests

With Python 3.11+ and pytest 7+ available, run `python3 -m pytest` from the repository root. Night Shift itself uses only the standard library.

## Crew (Omega)

Use Node.js 22.18+ and Python 3.11+. From the repository root, run `cd crew` and `npm ci`. The CLI uses the repository’s `.venv/bin/python` if present, otherwise `python3`. For real trials, start Docker and supply a local image with Python and pytest installed.

```sh
npm run crew -- run --job hash-demo --repo ../samples/flaky-demo \
  --test tests/test_hash.py::test_shift_order --image nightshift-pytest:latest \
  --patch ../samples/flaky-demo/patches/sort --baseline-n 10 --candidate-n 59 --hashseed-random

# After an interruption, from crew/:
npm run crew -- resume --job hash-demo
```

Omega saves the latest checkpoint, checkpoint history and SQLite trial ledger in `state/crew/<job>/` at the repository root. Keep the repo and patch unchanged for resume; use a new job ID for different inputs. With `--patch`, the engineer passes through the supplied directory. Omit `--patch` to have Omega run signed-in Tirion from `PATH` in a fresh `engineer/work` copy. It saves replacement files in `engineer/patch` and reuses `engineer/engineer.json` on resume. A timeout or approval failure goes directly to `needs_human`. For a proposed patch, Python validates it and prints a deterministic verdict through the CLI. All decisions exit zero; infrastructure failures exit nonzero.

Run `npm run build` and `npm test` in `crew/` to type-check and test recovery. The crash test sets `NIGHTSHIFT_FAKE_EXECUTOR=1` for its child processes only; simulated results are not evidence of a fix.

## Morning report

Each real crew run writes a UTC `runs/YYYYMMDD-HHMMSS/` directory. Simulated runs go to `state/simulated-runs/` instead. Resume appends to the same `events.jsonl` and replaces `summary.json` with the latest ledger evidence. Pass `--pr` with an existing GitHub draft PR URL on `run` to include its anonymous SonarCloud gate and open issues when generating the report. The project key comes from `sonar.projectKey` in `.sonarcloud.properties`, `NIGHTSHIFT_SONAR_PROJECT`, or the origin remote, in that order.

From the repository root, render the [simulated demo](docs/sample-report/morning-report.html) or substitute your own run directory:

```sh
PYTHONPATH=src .venv/bin/python -m nightshift.report docs/sample-report
```

Open `morning-report.html` locally. The report window and clock-out time default to Asia/Kolkata (IST). Set `NIGHTSHIFT_REPORT_TZ` to another IANA zone to override this; JSON timestamps remain UTC. Review redacted diffs before publishing run artifacts. Reports never merge a change; only Sam can do that.

## Reading the bounds

`cp_interval` returns two one-sided Clopper–Pearson bounds, each at the requested confidence. For example, zero failures in 100 trials gives a 95% upper bound of about 2.95%. For a central 95% interval, request 97.5% confidence per bound. A fix meets the statistical threshold only when the upper bound is strictly below the maximum failure rate.

## Other AI tools used

- Claude for planning
- GPT-6.3 Astra for planning review

## Licence

[MIT](LICENSE)
