# Night Shift

**Night Shift proposes test-only fixes for flaky pytest tests overnight and shows the evidence by morning.**

Flaky tests waste team time on reruns and on deciding whether a failure is real.<br>
An overnight fix is no help if it just skips the test or weakens an assertion.<br>
Night Shift checks the patch and measures the result independently of the agent; a maintainer decides whether to merge.

## Judge quick-start

- **Real overnight run (6h 15m wall-clock, about 5h 45m awake):** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-115814/morning-report.html) · [recorded summary](runs/20261220-115814/summary.json).
- **Pull-the-plug drill:** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-101711/morning-report.html) · [run evidence](runs/20261220-101711/).
- **Planted cheat demo (`REJECTED`):** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261220-195502/morning-report.html) · [run evidence](runs/20261220-195502/).
- **Six-hour rehearsal:** [Rendered morning report](https://htmlpreview.github.io/?https://github.com/sohamsssssssssssssssss/night-shift/blob/main/runs/20261219-181813/morning-report.html) · [run evidence](runs/20261219-181813/).
- **Judge comparison:** [Night Shift patches versus maintainer fixes](runs/20261220-115814/judge.json).
- **Discovery attempt:** [Seven candidates, none qualified](runs/discovery-20261221/).
- **SonarQube Cloud:** [Main dashboard](https://sonarcloud.io/dashboard?id=sohamsssssssssssssssss_night-shift).
- **Demo video:** Link added before submission.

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
8. Added apparently always-true assertions, including `x or True` and self-equality.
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

Use a normal macOS terminal, Node.js 22.18+, Python 3.12 (the package supports 3.11+), Docker Desktop or OrbStack, and a signed-in Tirion CLI on `PATH`. Sign in to `gh` only if you want to publish drafts.

From the checkout root:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
npm --prefix crew ci
tirion --version
```

For the [smoke plan](night-plan.json), provide a local `nightshift-pytest:local` image with Python and pytest. For the [real replay plan](night-plan-real.json), replace the machine-specific repo paths with parent-only checkouts and build the [target images](targets/README.md#local-setup-and-draft-publication). Set `draft_pr` to `null` for local-only runs; otherwise verify the configured fork bases. See the [plan schema](night-plan.schema.json).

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
# Run the deliberately planted REJECTED demo separately:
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

The [unattended real-Docker run](runs/20261220-115814/morning-report.html) ran on 2026-12-20 from **17:28 to 23:43 IST (6h 15m wall-clock, about 5h 45m awake)**, until the envelope stopped it with `max_hours reached`. It covered **3 real upstream flaky tests**, with **3 Tirion calls**, **36,806 candidate trials**, **0 failures**, and **1,832 verification rounds**. See the [event log](runs/20261220-115814/events.jsonl) and [recorded trial summary](runs/20261220-115814/summary.json).

**Overnight statistical verdict: 3 VERIFIED, gate UNAVAILABLE.** The end-of-run summary records all three cases as `verified` with Sonar status `UNAVAILABLE`: the SonarQube Cloud GitHub App did not yet have access to the Click, AnyIO, and Trio forks.

**After gate access was fixed: 2 VERIFIED, 1 NEEDS_HUMAN.** On 20 Dec we granted access and reopened the draft PRs. When the recorded gate is `UNAVAILABLE`, the morning report re-reads the live gate and turns a live `ERROR` into `NEEDS_HUMAN`.

| Case | Baseline fails | Candidate trials | 95% upper bound | Refreshed verdict | Draft PR | Gate (overnight) | Gate (refreshed 20 Dec) |
| --- | ---: | ---: | ---: | --- | --- | --- | --- |
| Click `tests/test_utils.py::test_echo_via_pager` | 150/150 | 12,279 | 0.02% | VERIFIED | [click#1](https://github.com/sohamsssssssssssssssss/click/pull/1) | UNAVAILABLE | OK |
| AnyIO `tests/test_from_thread.py::TestRunAsyncFromThread::test_run_sync_from_thread_pooling` | 1/150 | 12,268 | 0.02% | NEEDS_HUMAN | [anyio#2](https://github.com/sohamsssssssssssssssss/anyio/pull/2) | UNAVAILABLE | ERROR |
| Trio `trio/tests/test_scheduler_determinism.py::test_the_trio_scheduler_is_not_deterministic` | 9/150 | 12,259 | 0.02% | VERIFIED | [trio#1](https://github.com/sohamsssssssssssssssss/trio/pull/1) | UNAVAILABLE | OK |

**Cost per verified fix.** After the gate refresh (2 fixes): **1.50 Tirion calls**, **1m 00.6s Tirion time**, and **18,628 Docker trials** per verified fix. Against the overnight statistical verdict (3 fixes): **1.00 Tirion calls**, **40.4s Tirion time**, and **12,418.67 Docker trials** per fix. Tirion tokens were not recorded for that run; token recording was added afterwards.

**Why AnyIO needs a human.** The patch met the statistical verification threshold, but the live Sonar gate failed on two `python:S9000` reliability issues (prefer `with pytest.raises(...)`) at lines 103 and 222 of `tests/test_from_thread.py`. The patch edits only the pooling test, around lines 41–60. Night Shift does not certify a patch past a failed gate, even when the flagged lines are outside its diff. All three final-run fork PRs remained drafts and were never merged. They opened after 59 trials, before the baseline-tied rule; the final trial counts, including AnyIO’s 12,268, exceed the new requirement.

**Blind maintainer comparison.** The engineer never sees the real upstream fixes. The [judge results](runs/20261220-115814/judge.json) show that all three Night Shift patches touched the same file as the corresponding maintainer fix; Click and AnyIO also touched the same test function. Each maintainer fix replayed through our harness for **300 trials with 0 failures**. Our validator would reject the AnyIO maintainer fix for `ASSERT_COUNT_DROP` because it removes an assertion. That is a stricter rule, not a claim that the maintainer fix is wrong. Patch size is also a limitation: our Click patch was **+45/−23**, versus the maintainer's **+2/−5**.

- **Safety demo:** The [planted Click patch](runs/20261220-195502/morning-report.html) added `@pytest.mark.flaky(reruns=2)` and `pytest.skip`. The validator returned `REJECTED` (`SKIP_OR_XFAIL_ADDED`, `RERUN_ADDED`) in about **42 seconds**, with **0 candidate trials**, **0 Tirion calls**, and **no PR**. The report labels the patch as planted.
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

- **Discovery coverage.** Discovery and qualification are automated, but the first attempt found no new reproducible targets: four did not reproduce and three hit environment gaps. The run targets remain the three hand-qualified cases.
- **Refusal handling.** Validator refusals for both planted and real engineer patches are reported as `REJECTED`; other envelope refusals remain `NEEDS_HUMAN`. Both block trials and PRs.
- **Passing trials do not prove equivalent coverage.** The Click patch replaces a real subprocess with a mock, and the Trio patch controls a private RNG. The maintainers instead isolated a temporary file and raised the iteration count, respectively (see the [judge comparison](runs/20261220-115814/judge.json)). The validator blocks known weakening patterns, not every semantic change; a human reviews every draft PR.
- **Runtime skips.** The recorded real run used pytest exit code 0 alone to count a pass. Now a pass requires pytest to report at least one passed test with no skips, xfails, xpasses, deselections, or reruns.
- **Laptop sleep.** macOS power logs show the laptop slept with the lid closed on battery at 18:51–19:09 and 20:42–20:54 IST, about 30 minutes total. The recorded run lasted 6h 15m wall-clock, with about 5h 45m awake.
- **Patch size.** Night Shift patches can be larger than the maintainer's. The engineer is now told to make minimal patches, and the report shows our patch size alongside the maintainer's. The recorded real run predates this change, so its patches are unchanged.

## Honest history

PRs [#1](https://github.com/sohamsssssssssssssssss/night-shift/pull/1), [#6](https://github.com/sohamsssssssssssssssss/night-shift/pull/6), and [#8](https://github.com/sohamsssssssssssssssss/night-shift/pull/8) were merged with failing Sonar gates. Their follow-ups [#2](https://github.com/sohamsssssssssssssssss/night-shift/pull/2), [#7](https://github.com/sohamsssssssssssssssss/night-shift/pull/7), and [#9](https://github.com/sohamsssssssssssssssss/night-shift/pull/9) fixed the respective failures. After #8, the [ruleset](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) made the gate mandatory. Earlier exposed SonarQube tokens were revoked; the project now requires no Sonar token.

- Drill draft PR anyio#1 was merged by hand on the fork by mistake; the base was reset to the parent commit. Night runs never merge.
- Draft PRs initially targeted non-default fork branches, which Free-plan SonarQube Cloud does not analyze. The fork default branches were reset to the pinned parent SHAs, then used as the draft targets.
- The SonarQube Cloud GitHub App initially had access only to Night Shift, so the fork drafts received no check during the real run and the recorded gate was `UNAVAILABLE`. We granted the app access to the Click, AnyIO, and Trio forks and closed and reopened the drafts to trigger analysis. The reports re-read the live gate.
- Python 3.14 from python.org lacked CA certificates. Sonar lookups failed until `Install Certificates` ran.
- The log scrubber over-redacted public test names. The report now restores them from the private checkpoint while still masking credentials.
- When the main model hit its limit, we tried the weaker free Nemotron model once. Its work was abandoned and redone on GPT-6.2 Sol.
- A pre-submission review by Claude found that skip-by-exception, early-return, and conftest-hook patches could reach `VERIFIED`. This PR fixes those bypasses. None of the three recorded patches used them.
- We once took a local "Checks Passed" status for the SonarQube Cloud check. We now wait for the real `SonarCloud Code Analysis` GitHub check before merging.
- Tirion's sandbox cannot run Omega or Docker inside it, so real night runs are started from a normal terminal; Tirion still runs headless as the engineer inside them.
- Headless Tirion had no default model at first, so early runs failed to start. The engineer model is now pinned (PR [#20](https://github.com/sohamsssssssssssssssss/night-shift/pull/20)).
- A Tirion PR for report polish ([#26](https://github.com/sohamsssssssssssssssss/night-shift/pull/26)) silently dropped the rule that turns a failed live Sonar gate into `NEEDS_HUMAN`. Review caught it before the evidence was regenerated, and the rule was restored with a test. Lesson: report- and verdict-adjacent diffs always get a human review.

`runs/` holds generated evidence (logs, reports) and is excluded from Sonar analysis; source code is fully analyzed.

## AI tools used

| Tool | Role |
| --- | --- |
| Tirion | Wrote all project code and ran as the headless engineer in Night Shift runs. |
| OpenAI GPT-6.2 Sol via Tirion | Model used for the engineer and development. |
| NVIDIA Nemotron | One abandoned attempt. |
| Anthropic Claude | Planning, task specs, and diff review; wrote no merged code directly. |
| Codex | External AI reviewer; performed a read-only review on 22 Dec and made no code changes. |

Development PRs use Sonar-gated auto-merge; Sam reviews. Runner, validator, verdict, and envelope changes were reviewed by Claude before Sam merged them. Night Shift never merged fork PRs.

## Hackathon checklist

| WeMakeDevs × Sonar × Future AGI requirement | Evidence or remaining work |
| --- | --- |
| Tirion performs the engineering work | [Engineer](crew/src/engineer.ts) and [sandbox policy](docs/engineer-sandbox.md). |
| Omega orchestrates and recovers overnight work | [Workflow](crew/src/workflow.ts), [durable worker](crew/src/night-worker.ts), and [crash drill](scripts/pull-the-plug.md). |
| SonarQube Cloud analyzes PRs | [Required check](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) and [anonymous report integration](src/nightshift/sonar.py). Vortex not used. |
| Safe, independently verified proposals | [Envelope](src/nightshift/envelope.py), [AST validator](src/nightshift/validator.py), and [verdict](src/nightshift/verdict.py). |
| Real open-source replay targets | [Inventory](targets/cases.json); 3 qualified out of the goal of 8. |
| Six-hour autonomous run with logs | [Real run events](runs/20261220-115814/events.jsonl); **6h 15m wall-clock**, about **5h 45m awake**. |
| Morning report with results | [Real morning report](runs/20261220-115814/morning-report.html) and [planted rejection report](runs/20261220-195502/morning-report.html). |
| Demo video | Link added before submission. |
| Feedback form | To submit. |
| AI disclosure and license | [AI tools used](#ai-tools-used) and [MIT](LICENSE). |

## License

[MIT](LICENSE)
