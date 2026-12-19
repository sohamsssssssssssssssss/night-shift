import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { engineer, patchPath, SAFE_PATH, type ExitHandler } from './engineer.ts';
import { inputFor, type NightCase, type Plan } from './night-plan.ts';
import type { Activity } from './night-worker.ts';
import { jobDirectory, root } from './workflow.ts';

export type Progress = {
  job: string; round: number; restart?: number; deadline?: number; decision?: string; reasons?: string[];
  total: number; pr?: string; blocked?: boolean; upper?: number;
};
export type State = { plan: Plan; simulated: boolean; start: string; calls: number; cases: Progress[] };
export type Driver = {
  state: State; save: () => void; stopping: () => boolean;
  emit: (event: string, data?: object) => void; step: string; job: string;
};

const execute = promisify(execFile);
const local = join(root, '.venv/bin/python');
const python = existsSync(local) ? local : 'python3';
const env = () => ({ ...process.env, PATH: `${SAFE_PATH}:/opt/homebrew/bin:/usr/local/bin`,
  PYTHONPATH: join(root, 'src') });

export async function snapshot(job: string) {
  const dir = jobDirectory(job);
  const options = { cwd: root, env: { ...env(), NIGHTSHIFT_LOCK: join(dir, 'stage.lock') } };
  const argv = ['-m', 'nightshift.night_stage', 'snapshot', join(dir, 'ledger.sqlite3'), job];
  return JSON.parse((await execute(python, argv, options)).stdout);
}

export async function report(dir: string) {
  const { stdout } = await execute(python, ['-m', 'nightshift.report', dir], { cwd: root, env: env() });
  console.log(stdout.trim());
}

export function activities(driver: Driver, item: NightCase, row: Progress): Activity[] {
  const { state, emit, save } = driver;
  const { job, round } = row;
  const input = inputFor(item, job);
  const dir = jobDirectory(job);
  const patch = patchPath(dir);
  const deadline = row.deadline!;
  const target = Math.min(item.max_candidate_trials, round ? row.total + 20 : 59);
  const record = join(dir, 'engineer/engineer.json');
  const engineerResult = () => JSON.parse(readFileSync(record, 'utf8'));

  async function guard(action: string) {
    if (driver.stopping()) throw new Error('Stopped');
    const request = { action, job, deadline, calls: state.calls, max_calls: state.plan.limits.max_tirion_calls,
      draft_pr: item.draft_pr };
    const result = execute(python, ['-m', 'nightshift.envelope'], {
      cwd: root, env: { ...env(), NIGHTSHIFT_JOB_DIR: dir },
    });
    result.child.stdin!.end(JSON.stringify(request));
    const response = JSON.parse((await result).stdout);
    if (!response.ok || Date.now() >= deadline) {
      const reason = response.reason ?? 'deadline';
      emit('ENVELOPE_BLOCK', { action, reason });
      throw new Error(reason);
    }
    return response;
  }

  async function stage(name: string, args: string[]) {
    const options = { cwd: root, env: { ...env(), PATH: SAFE_PATH, NIGHTSHIFT_LOCK: join(dir, 'stage.lock'),
      NIGHTSHIFT_DEADLINE_MS: String(deadline) } };
    const argv = ['-m', 'nightshift.night_stage', name, '--db', join(dir, 'ledger.sqlite3'), '--job', job, ...args];
    const { stdout } = await execute(python, argv, options);
    return JSON.parse(stdout);
  }

  function activity(name: string, body: () => Promise<void>, action = 'step'): Activity {
    return { name, async run() {
      driver.step = name;
      await guard(action);
      emit('step.started', { round });
      await body();
      save();
      emit('step.finished', { round, total: row.total });
    } };
  }

  const baseline = () => stage('baseline', ['--include-failure-tail', '--repo', input.repo, '--test', input.test,
    '--image', input.image, '--baseline-n', input['baseline-n'], '--hashseed-random']);
  const onExit: ExitHandler = (exitCode, retry) => emit('tirion.exit', { exitCode, retry });
  onExit.beforeCall = async () => {
    await guard('tirion');
    state.calls++;
    save();
    emit('tirion.started', { calls: state.calls });
    return Math.max(1, deadline - Date.now());
  };
  const steps = round ? [] : [
    activity('baseline', async () => {
      mkdirSync(dir, { recursive: true });
      const result = await baseline();
      emit('baseline.complete', { total: result.total, failed: result.failed });
    }),
    activity('engineer', async () => { await engineer(input, dir, await baseline(), onExit); }),
  ];
  steps.push(activity('candidate', async () => {
    if (engineerResult().status !== 'ready') return;
    await guard('patch');
    const result = await stage('candidate', ['--patch', patch, '--candidate-n', String(target), '--cumulative']);
    emit('candidate.complete', { target, skipped: result.summary.skipped_existing });
  }));
  steps.push(activity('decide', async () => {
    const result = engineerResult();
    const outcome = result.status === 'ready' ? await snapshot(job) :
      await stage('decide', ['--engineer-failed', result.reason]);
    Object.assign(row, outcome);
    emit('verdict', { round, decision: row.decision, total: row.total, upper: row.upper });
  }));
  if (item.draft_pr && !round && !state.simulated) {
    steps.push(activity('draft', async () => {
      if (row.decision === 'verified') row.pr = (await guard('publish')).pr;
    }));
  }
  return steps;
}
