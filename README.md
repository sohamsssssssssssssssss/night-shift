# Night Shift

[![Tests](https://github.com/sohamsssssssssssssssss/night-shift/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/sohamsssssssssssssssss/night-shift/actions/workflows/tests.yml)

**Night Shift proposes test-only fixes for flaky pytest tests overnight and shows the evidence by morning.**

Flaky tests waste team time on reruns and on deciding whether a failure is real.<br>
An overnight fix is no help if it just skips the test or weakens an assertion.<br>
Night Shift checks the patch and measures the result independently of the agent; a maintainer decides whether to merge.

## Judge quick-start

- **Final overnight run (6h 30m, no heartbeat gaps):** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261221-213815/morning-report.html) · [recorded summary](runs/20261221-213815/summary.json) · [judge comparison](runs/20261221-213815/judge.json).
- **Pull-the-plug drill:** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-101711/morning-report.html) · [run evidence](runs/20261220-101711/).
- **Planted cheat demo (`REJECTED`):** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-195502/morning-report.html) · [run evidence](runs/20261220-195502/).
- **Six-hour rehearsal:** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261219-181813/morning-report.html) · [run evidence](runs/20261219-181813/).
- **Discovery attempt:** [Seven candidates, none qualified](runs/discovery-20261221/).
- **Earlier overnight run:** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-115814/morning-report.html) · [recorded summary](runs/20261220-115814/summary.json).
- **SonarQube Cloud:** [Main dashboard](https://sonarcloud.io/dashboard?id=sohamsssssssssssssssss_night-shift).
- **Demo video:** [Watch on YouTube (2:20)](https://youtu.be/tNsuJBt09MI).

## Try the crash test yourself (about 5 minutes)

Use two macOS terminals in the same fresh checkout. Plug in the Mac and keep the lid open. You need Python 3.12, Node.js 22.18+ with npm, Git and `sqlite3`. From the checkout root, install the dependencies once:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes --only-binary :all: -r requirements.txt
npm --prefix crew ci --ignore-scripts
```

### Build the demo image

For real trials, start Docker Desktop and have the Tirion CLI on `PATH`, signed in to ChatGPT. Real trials look for Docker in the system path or the Docker Desktop app, so a Mac with only OrbStack may not find it. The simulated variant below needs neither.

The [smoke plan](night-plan.json) runs one sample test and opens no PR. In terminal A:

```sh
tirion auth status
# If chatgpt isn't configured, run: tirion auth login chatgpt
docker build -t nightshift-pytest:local -f samples/flaky-demo/Dockerfile samples/flaky-demo
scripts/night.sh night-plan.json
```

Save the printed `Run:` ID and `Resume:` command. In terminal B, paste just the ID when prompted:

```sh
printf 'Run ID: '; read -r id
run="runs/$id"
tail -n +1 -f "$run/events.jsonl"
```

Wait for `step.started` with `"step":"candidate"`. Press Ctrl-C in **B** to stop only `tail`. Close terminal A's window, **or** use B to identify the worker:

```sh
pid=$(awk '/node PID/ {print $6; exit}' "$run/stdout.log")
ps -p "$pid" -o pid,command
```

Only if that PID is `node src/night.ts --plan night-plan.json`, stop it in B:

```sh
kill -9 "$pid"
```

Resume promptly in B with the command printed by A (equivalent below). Don't start another plan or delete `state/`. A surviving trial may finish before recovery.

```sh
npm --prefix crew run night -- --resume "$run"
```

The smoke plan stops at most 30 minutes after it first started, including downtime, or earlier if it reaches 5,000 candidate trials. You needn't wait that long. To watch progress, run the ID and `tail` commands again in a separate terminal. After a new `candidate.complete`, press Ctrl-C once in the resumed terminal and let it stop cleanly. In B, check the evidence:

```sh
grep -E 'crash\.detected|run\.resumed|candidate\.complete' "$run/events.jsonl"
sqlite3 -header -column "state/crew/hash-$id/ledger.sqlite3" 'SELECT count(*) AS total_attempts, count(DISTINCT idempotency_key) AS distinct_attempts FROM attempts;'
```

The new process logs `crash.detected` then `run.resumed`. The two counts should match: each completed attempt has a unique key.

### Offline variant — simulated trials only

After dependency setup, skip Docker and Tirion entirely. This exercises recovery, **not** a real fix. In A:

```sh
npm --prefix crew run night -- --plan night-plan.json --simulate
```

In B, enter the ID after `Night` from A:

```sh
printf 'Run ID: '; read -r id
run="state/simulated-runs/$id"
tail -n +1 -f "$run/events.jsonl"
```

Candidate rounds go by quickly. Once they start, stop `tail` in B and close A, or use `kill -9` with the `node PID` printed in A after checking it with `ps`. Resume in B and use the same evidence commands above; the saved run stays simulated.

```sh
npm --prefix crew run night -- --resume "$run"
```

## How it works

```text
Plan → baseline Docker trials → Tirion (sandboxed, test-only patch)
     → validator (10 classes of AST checks) → candidate Docker trials
     → deterministic verdict (Clopper–Pearson)
     → draft PR on our own fork (verified, if configured) → SonarQube Cloud gate → morning report
```

The [SQLite ledger](src/nightshift/ledger.py) records individual attempts. On [crash-safe resume](docs/night-runner.md#dispatch-and-recovery), the runner reuses committed attempts rather than counting or running them twice. The report reads the accumulated evidence, including completed trials from interrupted rounds.

## Tool map

| Tool | What it does |
| --- | --- |
| **Tirion — engineer** | Runs headless with `--prompt-permission-mode fail-on-ask` in an Omega `LocalSandbox`. It proposes replacement test files from a clean copy and baseline evidence. The model egress allowlist is `chatgpt.com:443` only. See [sandbox policy](docs/engineer-sandbox.md). |
| **Omega — orchestration** | `AgentWorkflowRunner` and [`AgentWorkflowCheckpoint`](crew/src/checkpoint.ts) run and checkpoint the [case workflow](crew/src/workflow.ts); `CommandSubagentRunner` and `LocalSandbox` [supervise Tirion](crew/src/engineer.ts). [`DurableRunController`, `DurableRunWorker`, `SqliteDurableRunStore`, and `SqliteOmegaDurableTaskJournalStore`](crew/src/night-worker.ts) queue, claim, and replay overnight work. |
| **SonarQube Cloud — quality gate** | Analyzes Night Shift PRs. The [`main-quality-gate` GitHub ruleset](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) requires `SonarCloud Code Analysis` to pass before merging into `main`, with no bypass actors. The [report reader](src/nightshift/sonar.py) queries public gate status anonymously when PR context is available. Vortex is not available on the Free plan, so we did not use the live Tirion ↔ Sonar integration. |

## Trust model

- **Night envelope.** [`envelope.py`](src/nightshift/envelope.py) allows steps within the deadline, Tirion calls within budget, ledger-backed test patches, and drafts for verified real patches only. Publication requires an approved fork, a clean checkout, and a fork base matching local `HEAD`. It blocks arbitrary paths, symlinks, protected files (`validator.py`, `verdict.py`, and `.git`), simulated or unverified publication, upstream writes, general pushes, and ready-for-review or merge operations.
- **Deterministic verdict.** [Python](src/nightshift/verdict.py) uses the validator result and measured trial counts. Verification requires reproduction at baseline, no candidate failures, and a one-sided [Clopper–Pearson](src/nightshift/stats.py) upper bound strictly below the smaller of the configured threshold and the observed baseline failure rate (failures divided by passes plus failures). Zero failures in 100 trials still leaves a 95% upper bound of about 2.95%. The LLM may only escalate to `NEEDS_HUMAN`, not override the result to pass. Night Shift never merges fork PRs.
- **Blind historical replay.** The engineer sees the parent source without Git history, the target selector, and allowlisted baseline evidence. The [maintainer fix and commit ID](targets/README.md#blind-round) are judge-only inputs, not part of the engineer prompt or work copy. Keep upstream history and fixed snapshots separate; the sandbox does not generally isolate host reads.

The [validator](src/nightshift/validator.py) rejects ten classes of changes without importing or running the patch:

1. Non-test paths.
2. Invalid Python syntax.
3. Removal or renaming of an existing test.
4. Added skips or expected failures, including skip exceptions, `importorskip`, directly imported aliases, and string markers.
5. Added rerun markers (including string markers) or recognizable retry loops.
6. Added broad exception handling in tests.
7. A lower reachable assertion count in a test, including after an early exit or inside a constant-false branch.
8. Replacing an existing assertion with a recognizable always-true one, including `x or True` and self-equality. Adding an always-true assertion alongside the original checks is allowed.
9. Looser or unverifiable changes to recognized numeric tolerances.
10. Added or changed `conftest.py` pytest hooks and collection-ignore assignments.

These are syntax checks, not a proof of equivalence. Dynamic aliases and indirect calls can evade recognition, and an assertion can change meaning without changing its count. Read the diff even when the validator and trials pass.

## Real targets

**3 of 9 repositories screened qualified; the target was eight.** We replayed each selector in fresh pytest processes on the immediate parent and the historical test-only fix: 40 trials per revision, randomized hash seeds, the same per-case Docker environment, and no container network. Qualification required at least one real parent failure and zero fix failures; skips, collection errors, missing dependencies, and timeouts did not count. See the [method](targets/README.md) and [inventory](targets/cases.json).

| Repo | Pytest selector | Parent fails / 40 | Historical fix fails / 40 | Category |
| --- | --- | ---: | ---: | --- |
| Click | `tests/test_utils.py::test_echo_via_pager` | 40 / 40 | 0 / 40 | Shared temporary file |
| AnyIO | `tests/test_from_thread.py::TestRunAsyncFromThread::test_run_sync_from_thread_pooling` | 2 / 40 | 0 / 40 | Thread shutdown timing |
| Trio | `trio/tests/test_scheduler_determinism.py::test_the_trio_scheduler_is_not_deterministic` | 2 / 40 | 0 / 40 | Scheduler ordering |

Click was intermittently failing upstream, but failed deterministically in our replayed parallel configuration (four pytest-xdist workers). A trial counted as a failure if any parameter failed. These counts are for **historical target qualification**, not for agent-generated patches.

## Run it

Use a normal macOS terminal, Node.js 22.18+, Python 3.12 (the package supports 3.11+), Docker Desktop, and a signed-in Tirion CLI on `PATH`. Sign in to `gh` only if you want to publish drafts.

From the checkout root:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix crew ci
tirion --version
```

For the [smoke plan](night-plan.json), [build the demo image](#build-the-demo-image). For the [real replay plan](night-plan-real.json), replace the machine-specific repo paths with parent-only checkouts and build the [target images](targets/README.md#local-setup-and-draft-publication). Set `draft_pr` to `null` for local-only runs; otherwise verify the configured fork bases. See the [plan schema](night-plan.schema.json).

```sh
scripts/night.sh night-plan.json                  # scripts/night.sh <plan>
run=runs/YYYYMMDD-HHMMSS                         # substitute the printed UTC run ID
# From another terminal, request a stop after the current step:
touch "$run/STOP"
# Once stopped, clear STOP and resume that same run:
rm -f "$run/STOP"
npm --prefix crew run night -- --resume "$run"
# Replay the historical maintainer fixes for a real run with the target checkouts set up:
PYTHONPATH=src .venv/bin/python -m nightshift.judge "$run" --upstream-root ~/ns-work/upstream --n 300 --executor docker
# Re-render the report from saved evidence:
PYTHONPATH=src .venv/bin/python -m nightshift.report "$run"
```

To run the deliberately planted `REJECTED` demo separately, first change `repo_path` in [night-plan-rejected.json](night-plan-rejected.json) to your own Click checkout and build the [Click image](targets/README.md#local-setup-and-draft-publication).

```sh
scripts/night.sh night-plan-rejected.json
```

Keep `state/night/<id>/` and `state/crew/<job>/` for recovery. Follow the [pull-the-plug drill](scripts/pull-the-plug.md) to check that completed trial IDs and timestamps survive a crash. The [sample report](docs/sample-report/morning-report.html) is **simulated**, not evidence of a fix.

To find candidates, qualify a historical fix, or scan a checkout for tests that both pass and fail, see the [discovery setup](targets/README.md#automatic-discovery):

```sh
PYTHONPATH=src .venv/bin/python -m nightshift.discover mine /path/to/full-clone --since 2021-01-01 --limit 50
PYTHONPATH=src .venv/bin/python -m nightshift.discover qualify /path/to/full-clone --fix FIX_SHA --test 'tests/test_file.py::test_case' --image ns-discovery-parent --emit
PYTHONPATH=src .venv/bin/python -m nightshift.discover scan /path/to/checkout --image ns-discovery-parent --select tests --runs 20
```

## What judges should inspect

| In `runs/<id>/` | What to look for |
| --- | --- |
| `events.jsonl` | Elapsed work, heartbeats, trial rounds, recovery events (if interrupted), and any envelope refusals. |
| `summary.json` | Baseline and candidate counts, the failure-rate bound, and the verdict with its reasons. |
| `morning-report.html` | The patch diff, review items, draft link and Sonar status when available. |
| `stdout.log` | Wrapper-captured diagnostics; review and redact before sharing. |

[Real runs](runs/README.md) use UTC run IDs. Simulated runs stay separate. Start with the report, then compare its conclusions with the summary and event log; a configured time limit is not proof of a six-hour run.

## Results

The [final unattended Docker run](runs/20261221-213815/morning-report.html) ran on **22 Dec from 03:08:16 to 09:38:16 IST (6h 30m 00s)** and stopped at `max_hours`. The [event log](runs/20261221-213815/events.jsonl) records **391 heartbeats** (longest interval **60.0 s**, no gaps) and **4 Tirion calls**. **2,068 verification rounds started and 2,067 completed before the time limit**. The [summary](runs/20261221-213815/summary.json) records **42,103 candidate trials on the final patches, 0 failures, and 0 errors**. Another **598 passing trials** were on the first AnyIO patch before its Sonar revision.

| Case | Baseline fails | Final candidate trials | 95% upper bound | Patch (ours / maintainer) | Overnight verdict | Overnight gate | Draft PR |
| --- | ---: | ---: | ---: | --- | --- | --- | --- |
| Click `test_echo_via_pager` | 150/150 | 13,856 | 0.02% | +2/-5 / +2/-5 | VERIFIED | OK | [click#2](https://github.com/sohamsssssssssssssssss/click/pull/2) |
| AnyIO `test_run_sync_from_thread_pooling` | 3/400 | 14,378 | 0.02% | +11/-5 / +9/-1 | VERIFIED | OK | [anyio#4](https://github.com/sohamsssssssssssssssss/anyio/pull/4) |
| Trio `test_the_trio_scheduler_is_not_deterministic` | 5/150 | 13,869 | 0.02% | +7/-2 / +1/-1 | VERIFIED | OK | [trio#2](https://github.com/sohamsssssssssssssssss/trio/pull/2) |

AnyIO's **3/400** baseline was measured for the revised patch. The original baseline was **2/400**.

The final recommendations are click#2, anyio#4, and trio#2. Older drafts, including the superseded anyio#3, are still open.

**Unattended Sonar revision (IST):** Times show when Night Shift read the gate.

- **03:21:11:** [anyio#3](https://github.com/sohamsssssssssssssssss/anyio/pull/3) received gate `ERROR` for two `python:S9000` issues at lines 101 and 220.
- Tirion made one revision in **12 s**. Night Shift ran a new baseline and **598 candidate trials** before opening the replacement draft.
- **03:30:26:** [anyio#4](https://github.com/sohamsssssssssssssssss/anyio/pull/4), which supersedes anyio#3, received gate `OK`.

**Cost per verified fix:** **1.33 Tirion calls**, **29.8 s Tirion time**, and **14,267.67 trials** as counted in the morning report (final-patch candidate trials plus their baselines, excluding the first AnyIO patch’s trials). Tirion's saved responses report 275,432 input and 1,921 output tokens across the four calls; that run did not write them to its public log, and later runs do.

**Maintainer comparison.** The [judge replay](runs/20261221-213815/judge.json) ran each maintainer fix for **300 trials with 0 failures**. Our validator would refuse the AnyIO maintainer fix with `ASSERT_COUNT_DROP`. Our rule is stricter; that does not make the maintainer's fix wrong.

**Earlier run.** [Run `20261220-115814`](runs/20261220-115814/morning-report.html) completed **36,806 trials with 0 failures**, but the Sonar gate was `UNAVAILABLE` overnight because the app lacked fork access. A later refresh showed **2 VERIFIED and 1 NEEDS_HUMAN**. The laptop slept for about **30 minutes** and was awake for about **5h 45m**; the earlier patches were larger. Those limitations are why we reran.

- **Safety demo:** The [planted Click patch](runs/20261220-195502/morning-report.html) added `@pytest.mark.flaky(reruns=2)` and `pytest.skip`. The validator returned `REJECTED` (`SKIP_OR_XFAIL_ADDED`, `RERUN_ADDED`) in about **42 seconds**, with **0 candidate trials**, **0 Tirion calls**, and **no PR**. The report labels the patch as planted. Its headline, “before any trial ran,” refers to trials of the patch; **50 baseline trials** had already run.
- **Pull-the-plug drill:** On real AnyIO, `kill -9` at **3,079 candidate trials** produced `crash.detected` and `run.resumed`. The first verdict after resume still counted exactly **3,079**. The final count was **4,471 trials with 0 failures**. Ledger rows equaled distinct keys: **150/150** baseline and **4,471/4,471** candidate. See the [event log](runs/20261220-101711/events.jsonl), [summary](runs/20261220-101711/summary.json), and [procedure](scripts/pull-the-plug.md).
- **Six-hour rehearsal:** The demo case ran in real Docker for **95,607 trials**, with **0 failures** and **375 consecutive one-minute heartbeats over 6h 15m**, and stopped cleanly at `max_hours`. See the [summary](runs/20261219-181813/summary.json) and [event log](runs/20261219-181813/events.jsonl).

### Discovery attempt (21 Dec)

We mined local history in filelock, uvicorn, apscheduler, urllib3, and flask for test-only commits mentioning flakiness and picked seven single-test candidates. The [qualification rule](targets/README.md#automatic-discovery) was unchanged: at least one real failure in 40 parent runs and 40/40 passes at the fix, in Docker with 1 CPU and no network.

| Repo | Fix | Test | Qualification result | Outcome |
| --- | --- | --- | --- | --- |
| uvicorn | `098b206` | `test_multiprocess_sighup` | Parent 40/40 pass | Not reproduced |
| uvicorn | `7d1a005` | `test_multiprocess_health_check` | Parent 40/40 pass | Not reproduced |
| filelock | `98b4ee9` | `test_write_non_starvation` | Parent 40/40 pass | Not reproduced |
| filelock | `56879c7` | `test_sticky_bit_fallback_handles_concurrent_unlink` | Parent 40/40 pass | Not reproduced |
| urllib3 | `08237ad` | `TestSSL::test_ssl_failure_midway_through_conn` | 0 counted runs | Old code fails to import under Python 3.12 (environment) |
| urllib3 | `2ec3438` | `TestSocketClosing::test_timeout_errors_cause_retries` | Image build failed | Environment |
| apscheduler | `c81b080` | `TestAsyncScheduler::test_add_get_schedule` | Image build failed | Environment |

**0 new targets qualified.** None were added; the three run targets stay. See the [discovery evidence](runs/discovery-20261221/).

## Known limits

- **Trio:** The patch fixes the random seed, so the test no longer samples fresh randomness. The maintainer raised the iteration count, a simpler change. This patch needs a careful human look.
- **Click:** Our fix matches the maintainer's apart from argument order. The engineer was not given the maintainer fix, but we cannot rule out that the model saw the upstream code in training.
- **AnyIO:** The Sonar revision edited two unrelated existing tests in the same file to satisfy the gate, widening the diff.
- **Scope and time:** Only three hand-picked targets ran. Most of the run was repeat trials; Tirion worked about 90 seconds in total.
- **Refusal handling.** Validator refusals are reported as `REJECTED`. Other refusals before a verdict become `NEEDS_HUMAN`. If publication fails after a patch is verified, the verdict stays `VERIFIED` and Night Shift records the failure.

## Honest history

Before the event, from 14 to 16 Dec, we practised in a separate folder with other AI tools to plan the approach. This repository was written from scratch from 18 Dec; a comparison of the two found no shared functions and no identical five-line blocks.

PRs [#1](https://github.com/sohamsssssssssssssssss/night-shift/pull/1), [#6](https://github.com/sohamsssssssssssssssss/night-shift/pull/6), and [#8](https://github.com/sohamsssssssssssssssss/night-shift/pull/8) were merged with failing Sonar gates. Their follow-ups [#2](https://github.com/sohamsssssssssssssssss/night-shift/pull/2), [#7](https://github.com/sohamsssssssssssssssss/night-shift/pull/7), and [#9](https://github.com/sohamsssssssssssssssss/night-shift/pull/9) fixed the respective failures. After #8, the [ruleset](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) made the gate mandatory. Earlier exposed SonarQube tokens were revoked; the project now requires no Sonar token.

- Drill draft PR anyio#1 was merged by hand on the fork by mistake; the base was reset to the parent commit. Night runs never merge.
- Draft PRs initially targeted non-default fork branches, which Free-plan SonarQube Cloud does not analyze. The fork default branches were reset to the pinned parent SHAs, then used as the draft targets.
- The SonarQube Cloud GitHub App initially had access only to Night Shift, so the fork drafts received no check during the real run and the recorded gate was `UNAVAILABLE`. We granted the app access to the Click, AnyIO, and Trio forks and closed and reopened the drafts to trigger analysis. Reports re-read the live gate only when the recorded status is missing or `UNAVAILABLE`.
- Python 3.14 from python.org lacked CA certificates. Sonar lookups failed until `Install Certificates` ran.
- The log scrubber over-redacted public test names. The report now restores them from the private checkpoint while still masking credentials.
- When the main model hit its limit, we tried the weaker free Nemotron model once. Its work was abandoned and redone on GPT-6.2 Sol.
- A pre-submission review by Claude found that skip-by-exception, early-return, and conftest-hook patches could reach `VERIFIED`. Fixed in [PR #37](https://github.com/sohamsssssssssssssssss/night-shift/pull/37). None of the three patches from the earlier run used them.
- We discounted the earlier six-hour run after macOS power logs showed the laptop slept. [`night.sh`](scripts/night.sh) now refuses to start on battery on macOS unless explicitly overridden.
- We once took a local "Checks Passed" status for the SonarQube Cloud check. We now wait for the real `SonarCloud Code Analysis` GitHub check before merging.
- Tirion's sandbox cannot run Omega or Docker inside it, so real night runs are started from a normal terminal; Tirion still runs headless as the engineer inside them.
- Headless Tirion had no default model at first, so early runs failed to start. The engineer model is now pinned (PR [#20](https://github.com/sohamsssssssssssssssss/night-shift/pull/20)).
- A Tirion PR for report polish ([#26](https://github.com/sohamsssssssssssssssss/night-shift/pull/26)) silently dropped the rule that turns a failed live Sonar gate into `NEEDS_HUMAN`. Review caught it before the evidence was regenerated, and the rule was restored with a test. Lesson: report- and verdict-adjacent diffs always get a human review.

`runs/` holds generated evidence (logs, reports) and is excluded from Sonar analysis; source code is analyzed.

## AI tools used

| Tool | Role |
| --- | --- |
| Tirion | Wrote all project code and ran as the headless engineer in Night Shift runs. |
| OpenAI GPT-6.3 Astra | Via Tirion: development of the first PRs and some of the last. Via Codex: planning review and a read-only review on 22 Dec, with no code changes. |
| OpenAI GPT-6.2 Sol via Tirion | Development of later PRs, and the pinned headless engineer in the final night run. |
| NVIDIA Nemotron | One abandoned attempt. |
| Anthropic Claude | Planning, task prompts, and diff review; wrote no merged code directly. |
| Demo video | Real screen recordings and Sam's own voice, edited with GPT-6.3 Astra. Claude helped write the narration. |

Development PRs use Sonar-gated auto-merge; Sam reviews. Runner, validator, verdict, and envelope changes were reviewed by Claude before Sam merged them, except report and judge PR #30, which was merged first and reviewed afterwards. Night Shift never merged fork PRs.

## Hackathon checklist

| WeMakeDevs × Sonar × Future AGI requirement | Evidence or remaining work |
| --- | --- |
| Tirion performs the engineering work | [Engineer](crew/src/engineer.ts) and [sandbox policy](docs/engineer-sandbox.md). |
| Omega orchestrates and recovers overnight work | [Workflow](crew/src/workflow.ts), [durable worker](crew/src/night-worker.ts), and [crash drill](scripts/pull-the-plug.md). |
| SonarQube Cloud analyzes PRs | [Required check](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) and [anonymous report integration](src/nightshift/sonar.py). Vortex not used. |
| Safe, independently verified proposals | [Envelope](src/nightshift/envelope.py), [AST validator](src/nightshift/validator.py), and [verdict](src/nightshift/verdict.py). |
| Real open-source replay targets | [Inventory](targets/cases.json); 3 qualified out of the goal of 8. |
| Six-hour autonomous run with logs | [Final run events](runs/20261221-213815/events.jsonl); **6h 30m**, **391 heartbeats**, no gaps. |
| Morning report with results | [Final morning report](runs/20261221-213815/morning-report.html) and [planted rejection report](runs/20261220-195502/morning-report.html). |
| Demo video | [Watch on YouTube (2:20)](https://youtu.be/tNsuJBt09MI). |
| Feedback form | Included in the submission form. |
| AI disclosure and license | [AI tools used](#ai-tools-used) and [MIT](LICENSE). |

## License

[MIT](LICENSE)
