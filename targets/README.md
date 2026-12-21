# Historical replay targets

**Selection.** We screened 9 repositories for upstream test-only fixes involving flakiness, intermittent failures, ordering or races. Three cases qualified against a target of eight; we did not fill the gap with unverified targets.

These cases come from upstream test-only fixes, not from Night Shift's demo. We replayed the affected pytest selectors at the fix's immediate parent and at the fixing commit. The parent image supplied the same Python environment and dependencies for both revisions; the runner mounted only the revision being tested at `/work`.

For each retained case, we started pytest in a fresh process 40 times per revision with independently randomized `PYTHONHASHSEED` values. The replay containers had no network, a read-only filesystem and checkout, writable scratch space, and limits of 1 CPU and 2 GiB. We retained a case only when the target genuinely failed at least once at the parent and passed all 40 trials at the fix. Missing dependencies, collection errors, skips and timeouts don't count as reproduced failures. The rates in `cases.json` are observed fractions, not estimates that the tests will always fail or that the fixes eliminate every flake. For Click, one trial is one run of the parametrized selector. Its Dockerfile uses four pytest-xdist workers and pytest-randomly to exercise the upstream parallel-execution case; a trial fails if any parameter fails. Click was a deterministic failure under the replayed parallel configuration (40/40), intermittent upstream.

## Automatic discovery

From the Night Shift root, use a local full-history clone to mine and a terminal with Docker to qualify or scan:

```sh
PYTHONPATH=src .venv/bin/python -m nightshift.discover mine /path/to/full-clone --since 2021-01-01 --limit 50
PYTHONPATH=src .venv/bin/python -m nightshift.discover qualify /path/to/full-clone --fix FIX_SHA --test 'tests/test_file.py::test_case' --image ns-discovery-parent --emit
PYTHONPATH=src .venv/bin/python -m nightshift.discover scan /path/to/checkout --image ns-discovery-parent --select tests --runs 20
```

Qualification requires at least one real parent failure and 40/40 fix passes. Other trial counts are diagnostic only; skips, timeouts and errors are reported separately and excluded from qualification failure-rate denominators. Scan reports tests with both a pass and a failure, with scan rates per requested run.

Qualification exports Git-free snapshots and `qualify.json` under `~/ns-work/discover/<id>/` (use a fresh output directory to rerun). `--out` and `--out-dir` must resolve within `~/ns-work` or the system temp directory. The report includes the first excluded trial's exit status, timeout flag and stderr tail per revision. A missing image is built from the parent with Python 3.12, declared test extras and dependency groups, requirements files, and pytest with xdist and timeout support; build-time dependency installation uses the network, so build only trusted projects. For projects needing other Python versions, system packages, or unusual requirements, build a suitable image first and reuse its tag for both revisions. Trials are offline.

Discovery finds candidates; a human still picks which qualified targets go into a run plan and creates the fork. The emitted plan points to the parent archive; before a live draft run or judge replay, replace that path with a clean Git checkout at `parent_sha` (the archive has no Git metadata).

## Blind round

`targets/cases.json` is judge-only. The judge uses `fix_sha` as ground truth; the engineer receives neither that SHA nor the upstream diff. Keep the full-history clones, fixed snapshots and this inventory outside the engineer's work copy. The plan contains only the parent checkout path, pytest selector, image, run limits and draft destination. Crew copies the parent source without `.git` and builds the engineer prompt from the test selector and allowlisted baseline evidence. The inventory is in this PR for review, so a blind round depends on not giving the engineer the PR or an upstream history lookup.

## Local setup and draft publication

Each `targets/build/<id>.Dockerfile` takes the **parent** source snapshot, without Git metadata, as its build context. Build it with the `image` tag in the inventory. The build copies only the upstream package tree and packaging files. It installs version-pinned binary wheels for build and test dependencies, then builds the local upstream package offline. Trials run as a non-root user. For a replay, use the same image for each revision and mount the corresponding snapshot at `/work`, read-only. Use `python -m pytest -q -p no:cacheprovider -- <test_id>` with the runner's `/scratch` tmpfs, a fresh hash seed, `--network none`, `--read-only`, `--cpus 1` and `--memory 2g`.

`night-plan-real.json` points at local shallow checkouts containing only the parent commits. Draft PRs target the default branch on Sam's fork, never upstream: `main` for Click, `master` for AnyIO, and `main` for Trio. Each fork default branch was reset to the exact parent SHA because Free-plan SonarQube Cloud automatic analysis only analyzes PRs targeting the default branch. The `nightshift-base-*` branches remain but are no longer used. The draft envelope rejects a missing base or one whose SHA differs from local HEAD.
