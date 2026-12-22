import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { engineer, patchPath, SAFE_PATH, type ExitHandler } from './engineer.ts';
import { inputFor, plantedPatchPath, type NightCase, type Plan } from './night-plan.ts';
import type { Activity } from './night-worker.ts';
import { jobDirectory, root } from './workflow.ts';
import { pollGate, shouldRevise, sonarOverride, type SonarFetcher, type SonarGate } from './sonar-loop.ts';
import { evidence } from './run-log.ts';

type RejectedValidation = { ok: false; reasons: { code: string; path: string; detail: string }[] };

export type Progress = {
  validation?: RejectedValidation;
  baseline_trials_needed?: number | null;
  job: string; round: number; restart?: number; deadline?: number; decision?: string; reasons?: string[];
  total: number; pr?: string; blocked?: boolean; upper?: number;
  sonar?: SonarGate; sonar_history?: SonarGate[]; sonar_revisions?: number; sonar_until?: number;
  revision_job?: string;
  revision_outcome?: { decision: string; reasons: string[]; total: number; upper: number | null };
};
export type State = { plan: Plan; simulated: boolean; start: string; calls: number; cases: Progress[] };
export type Driver = {
  state: State; save: () => void; stopping: () => boolean;
  emit: (event: string, data?: object) => void; step: string; job: string;
};

class EnvelopeRefusal extends Error {
  validation?: RejectedValidation;

  constructor(reason: string, validation?: RejectedValidation) {
    super(reason);
    this.validation = validation;
  }
}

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

export async function summarizeCase(row: Progress, test: string) {
  const gate = row.sonar ?? (row.pr ? { pr: row.pr, status: 'UNAVAILABLE' as const, issues: [] } : undefined);
  const job = row.sonar_history?.length && row.revision_job ? row.revision_job : row.job;
  const record = join(jobDirectory(job), 'engineer/engineer.json');
  const { engineer_model, source } = existsSync(record) ? JSON.parse(readFileSync(record, 'utf8')) : {};
  const item = { ...row, sonar: gate, test, engineer_model, source };
  if (!existsSync(join(jobDirectory(job), 'ledger.sqlite3'))) return { ...item, ...sonarOverride(gate) };
  const data = evidence(job);
  const final = data.candidate ? await snapshot(job) : {};
  return { ...item, ...(data.baseline ? data : {}), ...final, ...sonarOverride(gate) };
}

export async function report(dir: string) {
  const { stdout } = await execute(python, ['-m', 'nightshift.report', dir], { cwd: root, env: env() });
  console.log(stdout.trim());
}

const fetchSonar: SonarFetcher = async (pr, files, timeout) => {
  const result = execute(python, ['-m', 'nightshift.sonar', pr], { cwd: root, env: env(), timeout });
  result.child.stdin!.end(JSON.stringify(files));
  return JSON.parse((await result).stdout);
};

const tokenFields = new Set(['input_tokens', 'output_tokens', 'total_tokens', 'reasoning_output_tokens',
  'cached_input_tokens', 'cache_write_input_tokens']);

export function emitEngineerUsage(emit: Driver['emit'], usage: unknown) {
  if (!usage || typeof usage !== 'object') return;
  // result-json includes overlapping session totals and pricing; count only this turn.
  const turn = 'turn' in usage ? usage.turn : usage;
  if (!turn || typeof turn !== 'object') return;
  if ('provider_requests' in turn && Array.isArray(turn.provider_requests) && turn.provider_requests.some(
    request => request?.usage_authority && request.usage_authority !== 'provider_reported')) return;
  const tokens = Object.fromEntries(Object.entries(turn).filter(([key, value]) =>
    tokenFields.has(key) && Number.isSafeInteger(value) && value >= 0));
  if (Object.keys(tokens).length) emit('engineer.usage', { tokens });
}

export function activities(driver: Driver, item: NightCase, row: Progress, services: {
  fetchSonar?: SonarFetcher; publish?: (job: string) => Promise<{ pr: string }>;
} = {}): Activity[] {
  const { state, emit, save } = driver;
  const { round } = row;
  const job = round ? row.revision_job ?? row.job : row.job;
  const input = { ...inputFor(item, job),
    engineer_model: state.plan.limits.engineer_model ?? state.plan.engineer_model };
  const dir = jobDirectory(job);
  const patch = patchPath(dir);
  const deadline = row.deadline!;
  const trialTarget = (required?: number | null) =>
    Math.min(item.max_candidate_trials, Math.max(59, required ?? 0, round ? row.total + 20 : 0));
  const record = join(dir, 'engineer/engineer.json');
  const engineerResult = () => JSON.parse(readFileSync(record, 'utf8'));

  async function guard(action: string, activeJob = job) {
    if (driver.stopping()) throw new Error('Stopped');
    const request = { action, job: activeJob, deadline, calls: state.calls, max_calls: state.plan.limits.max_tirion_calls,
      draft_pr: item.draft_pr };
    const result = execute(python, ['-m', 'nightshift.envelope'], {
      cwd: root, env: { ...env(), NIGHTSHIFT_JOB_DIR: jobDirectory(activeJob) },
    });
    result.child.stdin!.end(JSON.stringify(request));
    const response = JSON.parse((await result).stdout);
    if (!response.ok || Date.now() >= deadline) {
      const end = Date.parse(state.start) + Math.floor(state.plan.limits.max_hours * 3600000);
      const timeout = deadline < end ? 'per_case_timeout_min' : 'max_hours reached';
      const reason = response.reason === 'max_hours reached' ? timeout : response.reason ?? timeout;
      emit('ENVELOPE_BLOCK', { action, reason });
      throw new EnvelopeRefusal(reason, response.validation);
    }
    return response;
  }

  async function stage(name: string, args: string[], activeJob = job) {
    const dir = jobDirectory(activeJob);
    const options = { cwd: root, env: { ...env(), PATH: SAFE_PATH, NIGHTSHIFT_LOCK: join(dir, 'stage.lock'),
      NIGHTSHIFT_DEADLINE_MS: String(deadline) } };
    const argv = ['-m', 'nightshift.night_stage', name, '--db', join(dir, 'ledger.sqlite3'), '--job', activeJob, ...args];
    const { stdout } = await execute(python, argv, options);
    return JSON.parse(stdout);
  }

  function activity(name: string, body: () => Promise<void>, action = 'step'): Activity {
    return { name, async run() {
      driver.step = name;
      if (action) await guard(action);
      emit('step.started', { round });
      await body();
      save();
      emit('step.finished', { round, total: row.total });
    } };
  }

  const baseline = (activeJob = job) => stage('baseline', ['--include-failure-tail', '--repo', input.repo,
    '--test', input.test, '--image', input.image, '--baseline-n', input['baseline-n'], '--hashseed-random'], activeJob);

  const publish = (activeJob: string) => services.publish?.(activeJob) ?? guard('publish', activeJob);

  async function sonar() {
    if (!row.pr || row.sonar?.pr === row.pr) return;
    row.sonar_until ??= Math.min(deadline, Date.now() + 15 * 60_000);
    save();
    const active = jobDirectory(row.revision_job ?? job);
    const { changedFiles } = JSON.parse(readFileSync(join(active, 'engineer/engineer.json'), 'utf8'));
    row.sonar = await pollGate(row.pr, changedFiles, row.sonar_until, () => guard('step'),
      services.fetchSonar ?? fetchSonar);
    delete row.sonar_until;
    emit('sonar.gate', { pr: row.pr, status: row.sonar.status, issues_count: row.sonar.issues.length });
  }

  async function revise() {
    if (row.sonar_history?.length || Date.now() >= deadline) return;
    const gate = row.sonar;
    const revisionJob = row.revision_job ?? `${job}-sonar`;
    const revisionDir = jobDirectory(revisionJob);
    const savedPatch = existsSync(join(revisionDir, 'engineer/engineer.json'));
    if (!gate || !savedPatch && !shouldRevise(gate, row.sonar_revisions ?? 0,
      state.calls, state.plan.limits.max_tirion_calls)) return;
    await guard('step');
    row.revision_job = revisionJob;
    save();
    mkdirSync(revisionDir, { recursive: true });
    const original = await baseline();
    const callsBefore = state.calls;
    const result = await engineer(input, revisionDir, original, Object.assign(
      (code: number, retry: boolean) => onExit(code, retry), {
        singleCall: true,
        beforeCall: async () => {
          await guard('tirion', revisionJob);
          row.sonar_revisions = 1;
          state.calls++;
          save();
          emit('tirion.started', { calls: state.calls, revision: true });
          return Math.max(1, deadline - Date.now());
        },
      }), { patch, issues: gate.issues });
    if (state.calls > callsBefore) {
      const { tokens } = JSON.parse(readFileSync(join(revisionDir, 'engineer/engineer.json'), 'utf8'));
      emitEngineerUsage(emit, tokens);
    }
    if (result.status !== 'ready') return;
    await guard('step');
    const revisedBaseline = await baseline(revisionJob);
    const target = trialTarget(Math.max(original.trials_needed ?? 0, revisedBaseline.trials_needed ?? 0, row.total));
    try {
      await guard('patch', revisionJob);
    } catch (error) {
      if (!(error instanceof EnvelopeRefusal) || Date.now() >= deadline || driver.stopping()) throw error;
      row.revision_outcome = { decision: 'rejected', reasons: [error.message], total: 0, upper: null };
      return;
    }
    await stage('candidate', ['--patch', patchPath(revisionDir), '--candidate-n', String(target),
      '--cumulative'], revisionJob);
    const outcome = await snapshot(revisionJob);
    row.revision_outcome = outcome;
    if (outcome.decision !== 'verified') return;
    save();
    const draft = await publish(revisionJob);
    Object.assign(row, outcome);
    row.sonar_history = [gate];
    row.pr = draft.pr;
    delete row.sonar;
  }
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
      row.baseline_trials_needed = result.trials_needed ?? null;
      emit('baseline.complete', { total: result.total, failed: result.failed });
    }),
    activity('engineer', async () => {
      const callsBefore = state.calls;
      if (item.planted_patch) {
        await engineer({ ...input, planted_patch: plantedPatchPath(item.planted_patch) }, dir, {}, onExit);
      } else {
        await engineer(input, dir, await baseline(), onExit);
      }
      if (state.calls > callsBefore) emitEngineerUsage(emit, engineerResult().tokens);
    }),
  ];
  steps.push(activity('candidate', async () => {
    const resultRecord = engineerResult();
    if (resultRecord.status !== 'ready') return;
    try {
      await guard('patch');
    } catch (error) {
      if (!(error instanceof EnvelopeRefusal) || !error.validation) throw error;
      row.validation = error.validation;
      return;
    }
    if (row.baseline_trials_needed === undefined) {
      row.baseline_trials_needed = (await baseline()).trials_needed ?? null;
    }
    const target = trialTarget(row.baseline_trials_needed);
    const result = await stage('candidate', ['--patch', patch, '--candidate-n', String(target), '--cumulative']);
    emit('candidate.complete', { target, skipped: result.summary.skipped_existing });
  }));
  steps.push(activity('decide', async () => {
    const result = engineerResult();
    const outcome = row.validation ? {
      decision: 'rejected', reasons: row.validation.reasons.map(reason => reason.code), total: 0,
    } : result.status === 'ready' ? await snapshot(job) :
      await stage('decide', ['--engineer-failed', result.reason]);
    Object.assign(row, outcome);
    emit('verdict', { round, decision: row.decision, total: row.total, upper: row.upper });
  }));
  if (item.draft_pr && !round && !state.simulated) {
    steps.push(activity('draft', async () => {
      if (!row.pr && row.decision === 'verified') row.pr = (await publish(job)).pr;
    }));
    steps.push(activity('sonar', sonar, ''), activity('sonar-revision', revise, ''),
      activity('sonar-final', sonar, ''));
  }
  return steps;
}
