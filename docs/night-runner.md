# Running a night

Use Node 22.18+ (`npm ci` in `crew`), the project Python 3.11+ virtual environment, Docker Desktop with `nightshift-pytest:local`, and an authenticated `tirion` on PATH. Keep source repositories separate from run and job directories. The engineer requires [OS confinement](engineer-sandbox.md). Never run two drivers against one night.

From the checkout root on macOS, `scripts/night.sh night-plan.json` starts the smoke plan under `caffeinate -dimsu` and prints the run ID and resume command. The plan stops 30 minutes after it first started, including downtime. `scripts/night.sh night-plan.example.json` allows 6.1 hours. Check the actual timestamps, heartbeat and trial counts before claiming six hours: a time limit is not evidence of elapsed work. The wrapper captures stdout and stderr in `runs/<id>/stdout.log`.

For direct use, from `crew/`:

```sh
npm run night -- --plan night-plan.json
npm run night -- --resume runs/<id>
npm run night -- --plan night-plan.json --simulate
npm run night -- --resume state/simulated-runs/<id>
```

Replace `<id>` with the printed UTC timestamp. CLI paths and plan repo paths resolve from the checkout root; absolute paths also work. See [schema](../night-plan.schema.json). Use unique case IDs. Real runs discard inherited fake overrides. `--simulate` uses a fixture engineer for the demo hash test and fake trials, never publishes, stores evidence under `state/simulated-runs`, and marks both summary and HTML. Resume keeps the recorded mode and plan.

## REJECTED demo

From the checkout root, with the real Click target at its pinned parent and the image from the plan available, run:

```sh
scripts/night.sh night-plan-rejected.json
```

After the baseline, the runner uses a deliberately bad patch instead of calling Tirion. The validator rejects the skip and rerun marker before any candidate trial. The morning report labels the patch as planted; no Click PR is opened even though the plan enables draft publication.

## Dispatch and recovery

The installed `@future-agi/omega-core` 1.5.0 tarball links to upstream docs but ships neither the docs tree nor cookbook 41. The installed declarations and an offline SQLite dispatch confirmed that the durable API works without a hosted model. `DurableRunController.submitIfAbsent` queues one case/round at a time. `DurableRunWorker.runOnce` claims it; an in-process `OmegaRuntime` text provider routes the queued key to `runOmegaDurableTaskEpoch`. The actual engineer still uses `CommandSubagentRunner` with `LocalSandbox`. `SqliteDurableRunStore` and `SqliteOmegaDurableTaskJournalStore` persist claims and successful activities in `state/night/<id>/`. The exclusive driver lock guards stale takeover. Keep that directory and `state/crew/<job>/` for resume. Do not publish private state.

Python's ledger is authoritative. The same baseline and patch digest, batch and indexed hash seeds are used on every replay. A file lock serializes surviving Python children with resumed stages. Rounds take up to 59 initial trials, then at most 20 additional trials per verified case in rotation, up to each cumulative cap. Each verdict uses the entire batch, not just the latest increment. `upper` is the one-sided 95% zero-failure bound. The driver exits early if nothing remains eligible. The global elapsed time includes downtime. Each dispatch also has a case timeout. Budget is reserved before each Tirion launch including retries; a killed launch still consumes budget.

`events.jsonl` records step boundaries, rounds, heartbeats every 60 seconds, envelope refusals and recovery. `touch runs/<id>/STOP` drains the current step; remove STOP before resuming. SIGINT/SIGTERM save state and request the same drain. Final reporting recomputes the verdict for validated candidates from committed attempts, including interrupted verification rounds. Finalization writes `summary.json` and runs `python -m nightshift.report` even on stop. See [crash drill](../scripts/pull-the-plug.md).

## Judge

After the judge is merged, run these commands from `~/night-shift`, replacing `RUN_ID` with the completed run ID. From another directory, use absolute paths for `PYTHONPATH`, the Python executable, and the run directory. For redacted job IDs, the judge uses the private run checkpoint at `state/night/<id>/checkpoint.json` to match the test ID to its job in `state/crew`; keep both directories with the run's checkout. Optional `--targets` and `--plan` JSON paths must stay inside that same checkout and relative overrides resolve there.

```sh
cd ~/night-shift
PYTHONPATH=src .venv/bin/python -m nightshift.judge runs/RUN_ID --upstream-root ~/ns-work/upstream --n 300 --executor docker
PYTHONPATH=src .venv/bin/python -m nightshift.report runs/RUN_ID
```

Keep the full-history clones and judge output private and separate from engineer checkouts. A rerun replaces each case's judge ledger; regenerating the report only reads `judge.json`. The comparison shows evidence, not a verdict that the fixes address the same root cause.

## Publication

`draft_pr: null` is local only. Otherwise supply `fork_owner: sohamsssssssssssssssss`, `fork_repo` and `base`. Requires authenticated `gh`, a clean repository root and HEAD equal to that fork's base. Only a verified validated replacement patch can reach the fork-only GitHub API path. It checks fork metadata, reuses a deterministic branch and looks up existing drafts on replay. No general push, merge or ready-for-review command is available. Review the final evidence even if a draft exists: later trials can uncover failures. Only Sam may merge.

### Sonar lookups

On macOS, python.org builds of Python need `/Applications/Python 3.x/Install Certificates.command` (use the installed version) to set up the CA bundle. Without it, the gate can show `UNAVAILABLE` with “SonarCloud request failed” because TLS certificate verification fails.
