import { execFile } from 'node:child_process';
import { existsSync, realpathSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import {
  AgentWorkflowRunner, OmegaRuntime, ProviderRegistry, ToolRegistry,
  defineWorkflow, inputStep, outputStep, tool, toolStep,
  type AgentWorkflowStreamEventHandler, type JsonObject,
} from '@future-agi/omega-core';

const root = resolve(import.meta.dirname, existsSync(join(import.meta.dirname, '../../pyproject.toml')) ? '../..' : '../../..');
const execute = promisify(execFile);

export function jobDirectory(job: string) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/.test(job)) throw new Error('Invalid job ID');
  return join(root, 'state', 'crew', job);
}

function directory(value: string) {
  if (!value || /[\r\n]/.test(value) || !statSync(value).isDirectory()) throw new Error('Expected directory');
  return realpathSync(value);
}

function count(value: string) {
  if (!/^\d+$/.test(value) || Number(value) > 2 ** 32) throw new Error('Invalid trial count');
  return Number(value);
}

export function caseInput(values: Record<string, unknown>) {
  function field(name: string) {
    const value = values[name];
    if (typeof value !== 'string' || !value) throw new Error(`Missing ${name}`);
    return value;
  }
  const test = field('test');
  const image = field('image');
  if (!/^[\w./][\w./:+,@=\[\]-]*$/.test(test) || !/^[a-z0-9][\w./:@-]*$/.test(image)) {
    throw new Error('Invalid test or image');
  }
  return {
    job: field('job'), repo: directory(field('repo')), patch: directory(field('patch')),
    test, image, 'baseline-n': String(count(field('baseline-n'))),
    'candidate-n': String(count(field('candidate-n'))), 'hashseed-random': values['hashseed-random'] === true,
  };
}

export type CaseInput = ReturnType<typeof caseInput>;

async function python(input: CaseInput, stage: string, args: string[], trials = 0): Promise<JsonObject> {
  const db = join(jobDirectory(input.job), 'ledger.sqlite3');
  const local = join(root, '.venv', 'bin', 'python');
  const argv = ['-m', 'nightshift.case', stage, '--db', db, '--job', input.job, ...args];
  const { stdout } = await execute(existsSync(local) ? local : 'python3', argv, {
    cwd: root, env: { ...process.env, PYTHONPATH: join(root, 'src') },
    timeout: Math.min(2_147_483_647, 60_000 + trials * 135_000),
  });
  const result: unknown = JSON.parse(stdout);
  if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error(`Invalid ${stage} JSON`);
  return result as JsonObject;
}

const hunter = 'hunter_baseline';
const engineer = 'engineer_patch';
const auditor = 'auditor_candidate';
const verdict = 'auditor_decide';
const retry = { maxAttempts: 2, backoffMs: 100 };
export const { workflow } = defineWorkflow({
  id: 'night-shift-case', name: 'Night Shift case', steps: [
    inputStep(),
    toolStep(hunter, hunter, { arguments: {}, retry }),
    toolStep(engineer, engineer, { arguments: { patch: '{{input.patch}}' } }),
    toolStep(auditor, auditor, { arguments: { patch: '{{nodes.engineer_patch.content.patch}}' }, retry }),
    toolStep(verdict, verdict, { arguments: {}, retry }),
    outputStep(),
  ],
});

export function runner(input: CaseInput, onEvent: AgentWorkflowStreamEventHandler) {
  const tools = new ToolRegistry();
  const empty = { type: 'object', properties: {} };
  const patchSchema = { type: 'object', properties: { patch: { type: 'string' } }, required: ['patch'] };
  tools.register(tool({
    name: hunter, description: 'Reproduce baseline failures', inputSchema: empty,
    execute: () => python(input, 'baseline', [
      '--repo', input.repo, '--test', input.test, '--image', input.image,
      '--baseline-n', input['baseline-n'], ...(input['hashseed-random'] ? ['--hashseed-random'] : []),
    ], Number(input['baseline-n'])),
  }));
  tools.register(tool({
    name: engineer, description: 'Select the supplied patch', inputSchema: patchSchema,
    execute: ({ patch }: JsonObject) => ({ patch }),
  }));
  tools.register(tool({
    name: auditor, description: 'Validate and test the patch', inputSchema: patchSchema,
    execute: ({ patch }: JsonObject) => {
      if (patch !== input.patch) throw new Error('Unexpected patch');
      return python(input, 'candidate', ['--patch', patch, '--candidate-n', input['candidate-n']],
        Number(input['candidate-n']));
    },
  }));
  tools.register(tool({
    name: verdict, description: 'Compute the deterministic verdict', inputSchema: empty,
    execute: async () => ({ outcome: await python(input, 'decide', []) }),
  }));
  const runtime = new OmegaRuntime({ tools, providers: new ProviderRegistry() });
  return new AgentWorkflowRunner({ runtime, agents: [], onEvent });
}
