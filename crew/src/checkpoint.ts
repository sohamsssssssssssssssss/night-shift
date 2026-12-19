import { channel } from 'node:diagnostics_channel';
import { appendFile, mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { AgentWorkflowCheckpoint, AgentWorkflowStreamEventHandler } from '@future-agi/omega-core';
import { caseInput, jobDirectory, type CaseInput } from './workflow.ts';

const persisted = channel('nightshift.checkpoint');
const simulated = process.env.NIGHTSHIFT_FAKE_EXECUTOR === '1';
type Snapshot = {
  input: CaseInput;
  checkpoint: AgentWorkflowCheckpoint;
  workflowRunId: string;
  runId: string;
  simulated: boolean;
};

export function saver(input: CaseInput, runId: string): AgentWorkflowStreamEventHandler {
  const dir = jobDirectory(input.job);
  return async ({ kind, checkpoint, workflowRunId }) => {
    if (kind !== 'workflow.checkpointed' || !checkpoint) return;
    const data = JSON.stringify({ input, checkpoint, workflowRunId, simulated, runId } satisfies Snapshot) + '\n';
    await mkdir(dir, { recursive: true });
    const target = join(dir, 'checkpoint.json');
    const temp = `${target}.${process.pid}.new`;
    await writeFile(temp, data, { flush: true });
    await rename(temp, target);
    await appendFile(join(dir, 'checkpoints.jsonl'), data);
    persisted.publish(checkpoint);
  };
}

export async function load(job: string) {
  const file = join(jobDirectory(job), 'checkpoint.json');
  const saved: Snapshot = JSON.parse(await readFile(file, 'utf8'));
  if (saved.input.job !== job || !saved.checkpoint?.state) throw new Error('Invalid checkpoint');
  if (saved.simulated !== simulated) throw new Error('Executor changed since checkpoint');
  return { runId: saved.runId, input: caseInput(saved.input), checkpoint: saved.checkpoint };
}
