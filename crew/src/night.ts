import { appendFileSync, existsSync, mkdirSync, readFileSync, renameSync, truncateSync, writeFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { parseArgs } from 'node:util';
import { activities, report, summarizeCase, type Driver, type Progress, type State } from './night-case.ts';
import { checkPlan } from './night-plan.ts';
import { openWorker } from './night-worker.ts';
import { allocate, encode, heartbeatGap } from './run-log.ts';
import { outputRoot, root } from './workflow.ts';

const args = parseArgs({ options: {
  plan: { type: 'string' }, resume: { type: 'string' }, simulate: { type: 'boolean' },
} }).values;
const read = (path: string) => JSON.parse(readFileSync(path, 'utf8'));
const timestamp = () => new Date().toISOString();

function atomic(path: string, value: string) {
  const temp = `${path}.${process.pid}.new`;
  writeFileSync(temp, value, { flush: true });
  renameSync(temp, path);
}

async function location() {
  if (Boolean(args.plan) === Boolean(args.resume)) throw new Error('Specify exactly one of --plan or --resume');
  if (args.resume) {
    const dir = resolve(root, args.resume);
    const id = basename(dir);
    if (!/^\d{8}-\d{6}$/.test(id)) throw new Error('Invalid run id');
    for (const folder of ['runs', 'state/simulated-runs']) {
      const canonical = resolve(outputRoot, folder, id);
      if (dir === canonical) return canonical;
    }
    throw new Error('Invalid resume directory');
  }
  const folder = join(outputRoot, args.simulate ? 'state/simulated-runs' : 'runs');
  const id = process.env.NIGHTSHIFT_RUN_ID ?? await allocate(folder);
  if (!/^\d{8}-\d{6}$/.test(id)) throw new Error('Invalid night id');
  return join(folder, id);
}

function initialize(dir: string, file: string): State {
  if (args.resume) {
    const saved: State = read(file);
    checkPlan(saved.plan);
    const folder = saved.simulated ? 'state/simulated-runs' : 'runs';
    if (dir !== resolve(outputRoot, folder, basename(dir))) throw new Error('Wrong run directory');
    if (args.simulate && !saved.simulated) throw new Error('Cannot change executor on resume');
    return saved;
  }
  const plan = checkPlan(read(resolve(root, args.plan!)));
  const cases = plan.cases.map(item => ({ job: `${item.id}-${basename(dir)}`, round: 0, total: 0 }));
  const state = { plan, simulated: Boolean(args.simulate), start: timestamp(), calls: 0, cases };
  writeFileSync(file, JSON.stringify(state), { flag: 'wx', flush: true });
  return state;
}

function configure(simulated: boolean) {
  delete process.env.NIGHTSHIFT_FAKE_EXECUTOR;
  if (!simulated) {
    delete process.env.NIGHTSHIFT_FAKE_TIRION;
    return;
  }
  process.env.NIGHTSHIFT_FAKE_EXECUTOR = '1';
  process.env.NIGHTSHIFT_FAKE_TIRION ??= join(root, 'crew/test/night-tirion.mjs');
}

async function summary(state: State) {
  const cases = [];
  for (const [i, row] of state.cases.entries()) {
    cases.push(await summarizeCase(row, state.plan.cases[i].test_id));
  }
  return { cases, simulated: state.simulated, start: state.start, end: timestamp(), calls: state.calls };
}

function next(state: State) {
  const active = state.cases.find(row => row.deadline !== undefined);
  if (active) return active;
  const eligible = state.cases.filter((row, i) => !row.blocked && row.sonar?.status !== 'ERROR' && (!row.round ||
    (row.decision === 'verified' && row.total < state.plan.cases[i].max_candidate_trials)));
  return eligible.sort((a, b) => a.round - b.round)[0];
}

async function loop(driver: Driver, dir: string) {
  const { state, stopping, emit, save } = driver;
  const { limits, cases } = state.plan;
  const end = Date.parse(state.start) + Math.floor(limits.max_hours * 3600000);
  const caseDeadline = (now: number) => Math.min(end, now + Math.floor(limits.per_case_timeout_min * 60000));
  if (args.resume) {
    const now = Date.now();
    for (const row of state.cases) {
      if (row.deadline === undefined) continue;
      row.deadline = caseDeadline(now);
      if (row.sonar_until !== undefined) row.sonar_until = Math.min(row.deadline, now + 15 * 60_000);
    }
  }
  let active: Progress;
  const key = () => `${active.job}:${active.round}:${active.restart ?? 0}`;
  const worker = await openWorker(dir, id => {
    if (id !== key()) throw new Error('Queue and checkpoint disagree');
    return activities(driver, cases[state.cases.indexOf(active)], active);
  });
  try {
    while (!stopping() && Date.now() < end) {
      const row = next(state);
      if (!row) return;
      active = row;
      driver.job = row.job;
      driver.step = 'dispatch';
      row.deadline ??= caseDeadline(Date.now());
      save();
      emit(row.round ? 'verification.round' : 'case.started', { round: row.round });
      try {
        await worker.dispatch(key());
        row.round++;
      } catch (error) {
        if (stopping()) {
          // Omega journals a refused step as failed. Resume in a fresh epoch;
          // the ledger, engineer record and draft branch remain idempotent.
          row.restart = (row.restart ?? 0) + 1;
          save();
          break;
        }
        if (Date.now() >= end) break;
        if (Date.now() >= row.deadline) emit('ENVELOPE_BLOCK', { reason: 'per_case_timeout_min' });
        row.blocked = true;
        const reason = error instanceof Error ? error.message : 'dispatch error';
        emit('case.failed', { reason });
        row.decision ??= 'needs_human';
        row.reasons = [reason];
      }
      delete row.deadline;
      save();
    }
    if (Date.now() >= end) emit('ENVELOPE_BLOCK', { reason: 'max_hours reached' });
  } finally {
    worker.close();
  }
}

function interrupted(log: string) {
  if (!existsSync(log)) return false;
  const bytes = readFileSync(log);
  const offset = bytes.lastIndexOf(10) + 1;
  if (offset < bytes.length) {
    try {
      JSON.parse(bytes.toString('utf8', offset));
    } catch {
      // Only the unterminated tail can be torn. Keep the complete prefix byte-for-byte.
      truncateSync(log, offset);
      return true;
    }
    appendFileSync(log, '\n', { flush: true });
  }
  const last = bytes.toString('utf8').trimEnd().split('\n').at(-1);
  return last && !['run.finished', 'run.stopped'].includes(JSON.parse(last)?.event);
}

async function run(dir: string, file: string) {
  const state = initialize(dir, file);
  const store = join(outputRoot, 'state/night', basename(dir));
  configure(state.simulated);
  const log = join(dir, 'events.jsonl');
  let signal = false;
  const driver: Driver = {
    state, step: 'night', job: basename(dir),
    stopping: () => signal || existsSync(join(dir, 'STOP')),
    save: () => atomic(file, JSON.stringify(state)),
    emit(event, data = {}) {
      const { step, job } = driver;
      appendFileSync(log, encode({ ts: timestamp(), event, step, job, data }), { flush: true });
    },
  };
  const { emit, save } = driver;
  const stop = () => { signal = true; save(); emit('stop.requested'); };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
  if (args.resume && interrupted(log)) emit('crash.detected');
  emit(args.resume ? 'run.resumed' : 'run.started', { pid: process.pid, simulated: state.simulated });
  console.log(`Night ${basename(dir)} · node PID ${process.pid} · ${dir}`);
  let previousHeartbeat: number | undefined;
  const heartbeat = () => {
    const now = Date.now();
    const seconds = heartbeatGap(previousHeartbeat, now);
    if (seconds !== undefined) emit('clock.gap', { seconds });
    previousHeartbeat = now;
    emit('heartbeat', { uptime: (now - Date.parse(state.start)) / 1000,
      current_case: driver.job, step: driver.step, calls: state.calls });
  };
  const timer = setInterval(heartbeat, 60000);
  heartbeat();
  try {
    await loop(driver, store);
    emit(driver.stopping() ? 'run.stopped' : 'run.finished');
  } finally {
    clearInterval(timer);
    save();
    atomic(join(dir, 'summary.json'), encode(await summary(state)));
    await report(dir);
  }
}

async function main() {
  const dir = await location();
  const match = /^(\d{8})-(\d{6})$/.exec(basename(dir));
  if (!match || !existsSync(dir)) throw new Error('Invalid run directory');
  const date = Number(match[1]).toString().padStart(8, '0');
  const time = Number(match[2]).toString().padStart(6, '0');
  const privateDir = join(outputRoot, 'state/night', `${date}-${time}`);
  mkdirSync(privateDir, { recursive: true });
  const lock = new DatabaseSync(join(privateDir, 'driver.sqlite3'));
  try {
    lock.exec('BEGIN EXCLUSIVE');
    await run(dir, join(privateDir, 'checkpoint.json'));
  } finally {
    lock.close();
  }
}

main().catch(error => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
