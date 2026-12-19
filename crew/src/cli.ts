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
      repo: string, test: string, image: string, patch: string,
      'baseline-n': string, 'candidate-n': string, 'hashseed-random': { type: 'boolean' },
    } : {}),
  } });
  if (!values.job) throw new Error('Missing job');
  const saved = command === 'resume' ? await load(values.job) : undefined;
  const input = saved?.input ?? caseInput(values);
  const crew = runner(input, saver(input));
  const result = saved
    ? await crew.resume(workflow, { input }, { checkpoint: saved.checkpoint })
    : await crew.run(workflow, { input });
  if (result.status !== 'succeeded') {
    throw new Error(result.steps.findLast(step => step.error)?.error ?? result.status);
  }
  const output = result.output as { content?: { outcome?: { decision?: string } } };
  const outcome = output?.content?.outcome;
  if (!outcome?.decision) throw new Error('Missing verdict');
  console.log(JSON.stringify(outcome));
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
