import { subscribe } from 'node:diagnostics_channel';
import type { AgentWorkflowCheckpoint } from '@future-agi/omega-core';

// Stop at the durable boundary, before the next superstep can race the test.
subscribe('nightshift.checkpoint', message => {
  const checkpoint = message as AgentWorkflowCheckpoint;
  if (checkpoint.nextNodeIds.includes('engineer_patch')) process.kill(process.pid, 'SIGKILL');
});
