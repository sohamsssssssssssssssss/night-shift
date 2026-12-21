import { appendFileSync, mkdirSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { setTimeout as sleep } from 'node:timers/promises';
import type { AgentWorkflowStreamEventHandler } from '@future-agi/omega-core';
import { jobDirectory, outputRoot, type CaseInput } from './workflow.ts';

// Only selected fields reach this second line of defense. Never serialize Omega payloads.
export function scrub(text: string) {
  return text.split('\n').map(line => {
    const sensitive = /bearer|authorization|password|secret|token|api[_-]?key|private key|process\.env|os\.environ/i;
    if (sensitive.test(line) || /\b[A-Z_]+=[^=]/.test(line)) {
      return '[redacted]';
    }
    return line.replace(/(?<![A-Za-z0-9_-])(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-|AKIA|eyJ|sq[pau]_|glpat-|AIza|hf_|ya29\.|xapp-|npm_|pypi-)[\w.+/=-]+|[\w+-]{32,}/g, '[redacted]');
  }).join('\n');
}

export function encode(value: unknown) {
  return JSON.stringify(value, (_, item) => typeof item === 'string' ? scrub(item) : item) + '\n';
}

export function heartbeatGap(previous: number | undefined, now: number): number | undefined {
  const seconds = previous === undefined ? 0 : (now - previous) / 1000;
  return seconds > 120 ? seconds : undefined;
}

export async function allocate(root: string) {
  mkdirSync(root, { recursive: true });
  for (;;) {
    const id = new Date().toISOString().slice(0, 19).replaceAll(/[-:]/g, '').replace('T', '-');
    try {
      mkdirSync(join(root, id));
      return id;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'EEXIST') throw error;
      await sleep(1000 - Date.now() % 1000);
    }
  }
}

export function evidence(job: string) {
  const db = new DatabaseSync(join(jobDirectory(job), 'ledger.sqlite3'), { readOnly: true });
  try {
    const row = db.prepare('SELECT baseline, candidate FROM stages WHERE name = ?').get(job);
    if (!row) throw new Error('Missing case evidence');
    const candidate = JSON.parse(String(row.candidate));
    return { baseline: JSON.parse(String(row.baseline)), candidate: candidate?.summary,
      validation: candidate?.validation, diff: candidate?.diff, upper: candidate?.upper };
  } finally {
    db.close();
  }
}

export async function runLog(input: CaseInput, previous?: string) {
  const simulated = process.env.NIGHTSHIFT_FAKE_EXECUTOR === '1';
  const root = join(outputRoot, simulated ? 'state/simulated-runs' : 'runs');
  const id = previous ?? await allocate(root);
  if (!/^\d{8}-\d{6}$/.test(id)) throw new Error('Invalid run ID');
  const dir = join(root, id);
  const file = join(dir, 'events.jsonl');
  const job = input.job;
  function emit(event: string, step = 'workflow', data = {}) {
    const ts = new Date().toISOString();
    appendFileSync(file, encode({ ts, job, step, event, data }), { flush: true });
    return ts;
  }
  let start: string;
  if (previous) {
    const lines = readFileSync(file, 'utf8').trimEnd().split('\n');
    start = JSON.parse(lines[0]).ts;
    const last = JSON.parse(lines.at(-1)!);
    if (!['run.finished', 'run.failed'].includes(last.event)) emit('crash.detected', last.step);
    emit('run.resumed');
  } else {
    start = emit('run.started');
  }
  const onEvent: AgentWorkflowStreamEventHandler = ({ kind, nodeId, checkpoint, attempt, superstep }) => {
    emit(kind, nodeId ?? checkpoint?.completedNodeIds.at(-1), { attempt, superstep });
  };
  function finish(outcome?: object) {
    const item = { job, test: input.test, pr: input.pr, ...outcome, ...(outcome && evidence(job)) };
    const end = new Date().toISOString();
    const summary = { start, end, simulated, cases: [item] };
    const target = join(dir, 'summary.json');
    const temp = `${target}.${process.pid}.new`;
    writeFileSync(temp, encode(summary), { flush: true });
    renameSync(temp, target);
    emit(outcome ? 'run.finished' : 'run.failed');
  }
  return { id, onEvent, emit, finish };
}
