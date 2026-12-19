import { join } from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import {
  DurableRunController, DurableRunWorker, OmegaRuntime, ProviderRegistry,
  SqliteDurableRunStore, SqliteOmegaDurableTaskJournalStore, runOmegaDurableTaskEpoch,
} from '@future-agi/omega-core';

export type Activity = { name: string; run: () => Promise<void> };

// One queued dispatch at a time. The exclusive driver lock fences stale-claim takeover.
export async function openWorker(dir: string, execute: (key: string) => Activity[]) {
  const store = await SqliteDurableRunStore.open(join(dir, 'queue.sqlite3'));
  const journal = await SqliteOmegaDurableTaskJournalStore.open(join(dir, 'journal.sqlite3'));
  const model = 'night-dispatch';
  const providers = new ProviderRegistry().register({
    id: model, supports: ['text'],
    async generate(request) {
      const key = request.messages.find(message => message.role === 'user')?.content;
      if (typeof key !== 'string') throw new Error('Missing case key');
      const activities = execute(key);
      const receipt = await runOmegaDurableTaskEpoch({
        taskId: 'night', epochId: key, journal, takeOverStepIds: activities.map(a => a.name),
        steps: activities.map(({ name, run }) => ({
          stepId: name, stepKind: 'activity', handler: async () => {
            await run();
            return { result: true };
          },
        })),
      });
      if (receipt.status !== 'succeeded') throw new Error(receipt.steps.at(-1)?.error ?? receipt.summary);
      return { content: receipt.fingerprint, finishReason: 'stop' };
    },
  });
  const runtime = new OmegaRuntime({ providers });
  const controller = new DurableRunController({ runtime, store });
  const worker = new DurableRunWorker({ controller, recoverStaleAfterMs: 1000 });
  const agent = { id: model, name: model, model, instructions: 'Dispatch this night case epoch.' };
  async function dispatch(key: string) {
    const submitted = await controller.submitIfAbsent(agent, { input: key }, records =>
      records.some(record => ['queued', 'running'].includes(record.status)));
    if (!submitted) await sleep(1050);
    const result = await worker.runOnce();
    if (result?.status !== 'succeeded') throw new Error(result?.error || 'No durable dispatch');
  }
  return { dispatch, close() { journal.close(); store.close(); } };
}
