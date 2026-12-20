# Night Shift

**Night Shift proposes test-only fixes for flaky pytest tests overnight and shows the evidence by morning.**

Flaky tests waste team time on reruns and on deciding whether a failure is real.<br>
An overnight fix is no help if it just skips the test or weakens an assertion.<br>
Night Shift checks the patch and measures the result independently of the agent; a maintainer decides whether to merge.

## How it works

```text
Plan → baseline Docker trials → Tirion (sandboxed, test-only patch)
     → validator (9 AST checks) → candidate Docker trials
     → deterministic verdict (Clopper–Pearson)
     → draft PR on our own fork (verified, if configured) → morning report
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
- **Deterministic verdict.** [Python](src/nightshift/verdict.py) uses the validator result and measured trial counts. Verification requires reproduction at baseline, no candidate failures, and a one-sided [Clopper–Pearson](src/nightshift/stats.py) upper bound strictly below the configured threshold. Zero failures in 100 trials still leaves a 95% upper bound of about 2.95%. The LLM may only escalate to `NEEDS_HUMAN`, not override the result to pass. Nothing auto-merges.
- **Blind historical replay.** The engineer sees the parent source without Git history, the target selector, and allowlisted baseline evidence. The [maintainer fix and commit ID](targets/README.md#blind-round) are judge-only inputs, not part of the engineer prompt or work copy. Keep upstream history and fixed snapshots separate; the sandbox does not generally isolate host reads.

The [validator](src/nightshift/validator.py) rejects nine classes of changes without importing or running the patch:

1. Non-test paths.
2. Invalid Python syntax.
3. Removal or renaming of an existing test.
4. Added skips or expected failures.
5. Added rerun markers or recognizable retry loops.
6. Added broad exception handling in tests.
7. A lower recognized assertion count in a test.
8. Replacement of an assertion with a truthy constant.
9. Looser or unverifiable changes to recognized numeric tolerances.

These are syntax checks, not a proof of equivalence. Aliases and indirect calls can evade recognition, and an assertion can change meaning without changing its count. Read the diff even when the validator and trials pass.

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
# Re-render the report from saved evidence:
PYTHONPATH=src .venv/bin/python -m nightshift.report "$run"
```

Keep `state/night/<id>/` and `state/crew/<job>/` for recovery. Follow the [pull-the-plug drill](scripts/pull-the-plug.md) to check that completed trial IDs and timestamps survive a crash. The [sample report](docs/sample-report/morning-report.html) is **simulated**, not evidence of a fix.

## What judges should inspect

| In `runs/<id>/` | What to look for |
| --- | --- |
| `events.jsonl` | Elapsed work, heartbeats, trial rounds, recovery events (if interrupted), and any envelope refusals. |
| `summary.json` | Baseline and candidate counts, the failure-rate bound, and the verdict with its reasons. |
| `morning-report.html` | The patch diff, review items, draft link and Sonar status when available. |
| `stdout.log` | Wrapper-captured diagnostics; review and redact before sharing. |

[Real runs](runs/README.md) use UTC run IDs. Simulated runs stay separate. Start with the report, then compare its conclusions with the summary and event log; a configured time limit is not proof of a six-hour run.

## Results (filled after the final run)

- **TODO:** Final run ID, observed start/end times and elapsed duration, with a link to the redacted 6-hour run log.
- **TODO:** Per-case baseline/candidate counts, exact bounds, verdicts, and draft PR links if any.
- **TODO:** Final morning report and demo video.

## Honest history

PRs [#1](https://github.com/sohamsssssssssssssssss/night-shift/pull/1), [#6](https://github.com/sohamsssssssssssssssss/night-shift/pull/6), and [#8](https://github.com/sohamsssssssssssssssss/night-shift/pull/8) were merged with failing Sonar gates. Their follow-ups [#2](https://github.com/sohamsssssssssssssssss/night-shift/pull/2), [#7](https://github.com/sohamsssssssssssssssss/night-shift/pull/7), and [#9](https://github.com/sohamsssssssssssssssss/night-shift/pull/9) fixed the respective failures. After #8, the [ruleset](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) made the gate mandatory. Earlier exposed SonarQube tokens were revoked; the project now requires no Sonar token.

- Drill draft PR anyio#1 was merged by hand on the fork by mistake; the base was reset to the parent commit. Night runs never merge.
- Draft PRs initially targeted non-default fork branches, which Free-plan SonarQube Cloud does not analyze; fixed by targeting the fork default branch.

`runs/` holds generated evidence (logs, reports) and is excluded from Sonar analysis; source code is fully analyzed.

## AI tools used

| Tool | Role |
| --- | --- |
| Tirion (Sonar) with GPT-6.3 Astra | Primary builder of all project code. |
| Claude (Anthropic) | Planning, task specs, and review. |
| GPT-6.3 Astra via Codex | Early idea rounds. |
| Ollama `qwen3.5:9b` | Local Omega setup check only. |

Sam (Soham Shinde) reviewed and merged every PR.

## Hackathon checklist

| WeMakeDevs × Sonar × Future AGI requirement | Evidence or remaining work |
| --- | --- |
| Tirion performs the engineering work | [Engineer](crew/src/engineer.ts) and [sandbox policy](docs/engineer-sandbox.md). |
| Omega orchestrates and recovers overnight work | [Workflow](crew/src/workflow.ts), [durable worker](crew/src/night-worker.ts), and [crash drill](scripts/pull-the-plug.md). |
| SonarQube Cloud analyzes PRs | [Required check](https://github.com/sohamsssssssssssssssss/night-shift/rules/29987772) and [anonymous report integration](src/nightshift/sonar.py). Vortex not used. |
| Safe, independently verified proposals | [Envelope](src/nightshift/envelope.py), [AST validator](src/nightshift/validator.py), and [verdict](src/nightshift/verdict.py). |
| Real open-source replay targets | [Inventory](targets/cases.json); 3 qualified. **TODO:** Gap to the eight-target goal. |
| Six-hour autonomous run with logs | [Real plan](night-plan-real.json). **TODO:** Final run log and observed duration. |
| Morning report with results | [Simulated sample](docs/sample-report/). **TODO:** Final real report. |
| Demo video | **TODO:** Link after recording. |
| AI disclosure and license | [AI tools used](#ai-tools-used) and [MIT](LICENSE). |

## License

[MIT](LICENSE)
