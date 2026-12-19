# Pull the plug (macOS, checkout root)

1. Start `scripts/night.sh night-plan.json` in terminal A. Keep its printed ID. In terminal B substitute that ID below. Wait for `step.started` on `candidate` so the baseline is durable and some candidate trials can already be running.

```sh
id=YYYYMMDD-HHMMSS
run="runs/$id"
tail -f "$run/events.jsonl"
```

2. Ctrl-C **tail**, not the worker. Confirm that the recorded PID belongs to `node src/night.ts`, not npm, caffeinate, Tirion or Docker. Kill only that Node process.

```sh
pid=$(awk '/node PID/ {print $6; exit}' "$run/stdout.log")
ps -p "$pid" -o pid,command
kill -9 "$pid"
db="state/crew/hash-$id/ledger.sqlite3"
sqlite3 "$db" 'select id,idempotency_key,finished_at from attempts order by id limit 12;'
```

3. Before the time budget expires, resume the same ID. A surviving Python stage may finish first. Do not delete state or start a new plan.

```sh
npm --prefix crew run night -- --resume "$run"
grep -E 'crash.detected|run.resumed|candidate.complete|verification.round|run.finished' "$run/events.jsonl"
sqlite3 "$db" 'select id,idempotency_key,finished_at from attempts order by id limit 12;'
sqlite3 "$db" 'select kind,count(*),count(distinct idempotency_key) from attempts group by kind;'
```

The new driver records `crash.detected` then `run.resumed` (SIGKILL itself cannot log). The original 12 baseline IDs, keys and timestamps must match. Counts must equal distinct counts for both kinds. `candidate.complete` logs the cumulative target and number skipped on replay; if the child finished before resume the cached summary may show zero skipped. Compare `summary.json` and `morning-report.html` against the last complete round. The automated offline variant is in `crew/test/night.test.ts`.
