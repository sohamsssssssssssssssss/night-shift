import { setTimeout as sleep } from 'node:timers/promises';

export type SonarIssue = { rule: string; file: string; line: number | null; message: string };
export type SonarGate = { pr: string; status: 'OK' | 'ERROR' | 'UNAVAILABLE'; issues: SonarIssue[] };
export type SonarFetcher = (pr: string, files: string[], timeout: number) => Promise<SonarGate>;

export async function pollGate(pr: string, files: string[], until: number,
  guard: () => Promise<unknown>, fetcher: SonarFetcher, pause = sleep): Promise<SonarGate> {
  const unavailable: SonarGate = { pr, status: 'UNAVAILABLE', issues: [] };
  while (Date.now() < until) {
    try {
      await guard();
    } catch (error) {
      if (Date.now() >= until) break;
      throw error;
    }
    const timeLeft = until - Date.now();
    if (timeLeft <= 0) break;
    const result = await fetcher(pr, files, timeLeft).catch(() => unavailable);
    if (Date.now() < until && (result.status === 'OK' || result.status === 'ERROR')) return result;
    const delay = Math.min(30_000, until - Date.now());
    if (delay > 0) await pause(delay);
  }
  return unavailable;
}

export function sonarOverride(gate?: SonarGate) {
  if (gate?.status !== 'ERROR') return {};
  return { decision: 'needs_human', reasons: [`Sonar gate failed on draft PR #${gate.pr.split('/').at(-1)}`] };
}

export function shouldRevise(gate: SonarGate | undefined, revisions: number, calls: number, maxCalls: number) {
  return gate?.status === 'ERROR' && revisions === 0 && calls < maxCalls;
}
