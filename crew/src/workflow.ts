import { type ExitHandler, engineerTool, patchPath, SAFE_PATH } from './engineer.ts';
import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, realpathSync, statSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import {
  AgentWorkflowRunner, OmegaRuntime, ProviderRegistry, ToolRegistry,
  defineWorkflow, inputStep, outputStep, tool, toolStep, workflowEdge,
  type AgentWorkflowStreamEventHandler, type JsonObject,
} from '@future-agi/omega-core';

export const root = resolve(import.meta.dirname, existsSync(join(import.meta.dirname, '../../pyproject.toml')) ? '../..' : '../../..');
export const outputRoot = process.env.NIGHTSHIFT_OUTPUT_ROOT || root;
const execute = promisify(execFile);

export function jobDirectory(job: string) {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/.test(job)) throw new Error('Invalid job ID');
  return join(outputRoot, 'state', 'crew', job);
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
  const pr = values.pr == null ? null : field('pr');
  if (pr && !/^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+$/.test(pr)) throw new Error('Invalid PR');
  const test = field('test');
  const image = field('image');
  if (!/^[\w./][\w./:+,@=\[\]-]*$/.test(test) || !/^[a-z0-9][\w./:@-]*$/.test(image)) {
    throw new Error('Invalid test or image');
  }
  return {
    job: field('job'), repo: directory(field('repo')), patch: values.patch == null ? null : directory(field('patch')),
    test, image, pr, 'baseline-n': String(count(field('baseline-n'))),
    'candidate-n': String(count(field('candidate-n'))), 'hashseed-random': values['hashseed-random'] === true,
  };
}

export type CaseInput = ReturnType<typeof caseInput>;

async function python(input: CaseInput, stage: string, args: string[], trials = 0): Promise<JsonObject> {
  const dir = jobDirectory(input.job);
  if (stage === 'baseline') mkdirSync(dir, { recursive: true });
  const db = join(dir, 'ledger.sqlite3');
  const local = join(root, '.venv', 'bin', 'python');
  const argv = ['-m', 'nightshift.case', stage, '--db', db, '--job', input.job, ...args];
  const { stdout } = await execute(existsSync(local) ? local : 'python3', argv, {
    cwd: root, env: { ...process.env, PATH: SAFE_PATH, PYTHONPATH: join(root, 'src') },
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
    toolStep(engineer, engineer, { arguments: { baseline: '{{nodes.hunter_baseline.content}}' } }),
    toolStep(auditor, auditor, { arguments: { patch: '{{nodes.engineer_patch.content.patch}}' }, retry }),
    toolStep(verdict, verdict, { arguments: {
      status: '{{nodes.engineer_patch.content.status}}', reason: '{{nodes.engineer_patch.content.reason}}',
    }, retry }),
    outputStep(),
  ],
  edges: [
    workflowEdge('input', hunter), workflowEdge(hunter, engineer),
    workflowEdge(engineer, auditor, { condition: { path: 'output.content.status', equals: 'ready' } }),
    workflowEdge(engineer, verdict, { condition: { path: 'output.content.status', equals: 'engineer_failed' } }),
    workflowEdge(auditor, verdict), workflowEdge(verdict, 'final'),
  ],
});

export function runner(input: CaseInput, onEvent: AgentWorkflowStreamEventHandler, onExit: ExitHandler) {
  const tools = new ToolRegistry();
  const empty = { type: 'object', properties: {} };
  const patchSchema = { type: 'object', properties: { patch: { type: 'string' } }, required: ['patch'] };
  tools.register(tool({
    name: hunter, description: 'Reproduce baseline failures', inputSchema: empty,
    execute: () => python(input, 'baseline', [
      '--include-failure-tail', '--repo', input.repo, '--test', input.test, '--image', input.image,
      '--baseline-n', input['baseline-n'], ...(input['hashseed-random'] ? ['--hashseed-random'] : []),
    ], Number(input['baseline-n'])),
  }));
  const dir = jobDirectory(input.job);
  tools.register(engineerTool(input, dir, onExit));
  tools.register(tool({
    name: auditor, description: 'Validate and test the patch', inputSchema: patchSchema,
    execute: ({ patch }: JsonObject) => {
      if (patch !== (input.patch ?? patchPath(dir))) throw new Error('Unexpected patch');
      return python(input, 'candidate', ['--patch', patch, '--candidate-n', input['candidate-n']],
        Number(input['candidate-n']));
    },
  }));
  tools.register(tool({
    name: verdict, description: 'Compute the deterministic verdict',
    inputSchema: { type: 'object', properties: { status: { type: 'string' }, reason: { type: 'string' } } },
    execute: async ({ status, reason }: JsonObject) => {
      const args = status === 'engineer_failed' ? ['--engineer-failed', String(reason)] : [];
      return { outcome: await python(input, 'decide', args) };
    },
  }));
  const runtime = new OmegaRuntime({ tools, providers: new ProviderRegistry() });
  return new AgentWorkflowRunner({ runtime, agents: [], onEvent });
}
