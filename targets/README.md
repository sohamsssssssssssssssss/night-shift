# Historical replay targets

**Selection.** We screened 9 repositories for upstream test-only fixes involving flakiness, intermittent failures, ordering or races. Three cases qualified against a target of eight; we did not fill the gap with unverified targets.

These cases come from upstream test-only fixes, not from Night Shift's demo. We replayed the affected pytest selectors at the fix's immediate parent and at the fixing commit. The parent image supplied the same Python environment and dependencies for both revisions; the runner mounted only the revision being tested at `/work`.

For each retained case, we started pytest in a fresh process 40 times per revision with independently randomized `PYTHONHASHSEED` values. The replay containers had no network, a read-only filesystem and checkout, writable scratch space, and limits of 1 CPU and 2 GiB. We retained a case only when the target genuinely failed at least once at the parent and passed all 40 trials at the fix. Missing dependencies, collection errors, skips and timeouts don't count as reproduced failures. The rates in `cases.json` are observed fractions, not estimates that the tests will always fail or that the fixes eliminate every flake. For Click, one trial is one run of the parametrized selector. Its Dockerfile uses four pytest-xdist workers and pytest-randomly to exercise the upstream parallel-execution case; a trial fails if any parameter fails. Click was a deterministic failure under the replayed parallel configuration (40/40), intermittent upstream.

## Blind round

`targets/cases.json` is judge-only. The judge uses `fix_sha` as ground truth; the engineer receives neither that SHA nor the upstream diff. Keep the full-history clones, fixed snapshots and this inventory outside the engineer's work copy. The plan contains only the parent checkout path, pytest selector, image, run limits and draft destination. Crew copies the parent source without `.git` and builds the engineer prompt from the test selector and allowlisted baseline evidence. The inventory is in this PR for review, so a blind round depends on not giving the engineer the PR or an upstream history lookup.

## Local setup and draft publication

Each `targets/build/<id>.Dockerfile` takes the **parent** source snapshot, without Git metadata, as its build context. Build it with the `image` tag in the inventory. The build copies only the upstream package tree and packaging files. It installs version-pinned binary wheels for build and test dependencies, then builds the local upstream package offline. Trials run as a non-root user. For a replay, use the same image for each revision and mount the corresponding snapshot at `/work`, read-only. Use `python -m pytest -q -p no:cacheprovider -- <test_id>` with the runner's `/scratch` tmpfs, a fresh hash seed, `--network none`, `--read-only`, `--cpus 1` and `--memory 2g`.

`night-plan-real.json` points at local shallow checkouts containing only the parent commits. Each configured draft base must point to the exact parent SHA on Sam's fork, never on upstream. The draft envelope rejects a missing base or one whose SHA differs from local HEAD.
