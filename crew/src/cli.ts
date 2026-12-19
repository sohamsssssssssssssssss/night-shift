import { runLog } from './run-log.ts';
import { parseArgs } from 'node:util';
import { load, saver } from './checkpoint.ts';
import { caseInput, runner, workflow } from './workflow.ts';

async function main() {
  const [command, ...args] = process.argv.slice(2);
  if (command !== 'run' && command !== 'resume') throw new Error('Expected run or resume');
  const string = { type: 'string' } as const;
  const { values } = parseArgs({ args, options: {
    job: string,
    ...(command === 'run' ? {
      repo: string, test: string, image: string, patch: string, pr: string,
      'baseline-n': string, 'candidate-n': string, 'hashseed-random': { type: 'boolean' },
    } : {}),
  } });
  if (!values.job) throw new Error('Missing job');
  const saved = command === 'resume' ? await load(values.job) : undefined;
  const input = saved?.input ?? caseInput(values);
  const log = await runLog(input, saved?.runId);
  const save = saver(input, log.id);
  const crew = runner(input, async event => {
    await log.onEvent(event);
    await save(event);
  }, (exitCode, retry) => {
    log.emit('tirion.exit', 'engineer_patch', { exitCode });
    if (retry) log.emit('tirion.retry', 'engineer_patch');
  });
  const outcome = await execute(crew, input, saved).catch(error => {
    log.finish();
    throw error;
  });
  log.finish(outcome);
  console.log(JSON.stringify(outcome));
}

async function execute(crew: ReturnType<typeof runner>, input: ReturnType<typeof caseInput>,
                       saved?: Awaited<ReturnType<typeof load>>) {
  const result = saved
    ? await crew.resume(workflow, { input }, { checkpoint: saved.checkpoint })
    : await crew.run(workflow, { input });
  if (result.status !== 'succeeded') {
    throw new Error(result.steps.findLast(step => step.error)?.error ?? result.status);
  }
  const output = result.output as { content?: { outcome?: { decision?: string } } };
  const outcome = output?.content?.outcome;
  if (!outcome?.decision) throw new Error('Missing verdict');
  return outcome;
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
