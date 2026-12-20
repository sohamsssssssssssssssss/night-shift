import { realpathSync, statSync } from 'node:fs';
import { isAbsolute, relative, resolve, sep } from 'node:path';
import { caseInput, root } from './workflow.ts';
import type { EngineerModel } from './engineer.ts';

export type NightCase = {
  id: string; repo_path: string; test_id: string; image: string;
  baseline_trials: number; max_candidate_trials: number;
  planted_patch?: string;
  draft_pr: null | { fork_owner: string; fork_repo: string; base: string };
};
export type Plan = {
  cases: NightCase[];
  engineer_model?: EngineerModel;
  limits: { max_hours: number; max_tirion_calls: number; per_case_timeout_min: number;
    engineer_model?: EngineerModel };
};

function keys(value: object, expected: string) {
  const names = expected.split(' ');
  if (!value || Object.keys(value).length !== names.length || !names.every(name => Object.hasOwn(value, name))) {
    throw new Error(`Expected ${expected}`);
  }
}

function positive(n: number) {
  if (!Number.isFinite(n) || n <= 0) throw new Error('Expected a positive number');
}

export function inputFor(item: NightCase, job: string) {
  return caseInput({ job, repo: resolve(root, item.repo_path), test: item.test_id, image: item.image,
    'baseline-n': String(item.baseline_trials), 'candidate-n': String(item.max_candidate_trials),
    'hashseed-random': true });
}

export function plantedPatchPath(value: string) {
  const invalid = () => new Error('Invalid planted_patch: expected a repo-relative file inside the checkout');
  if (typeof value !== 'string' || !value || isAbsolute(value) || /[\r\n\0]/.test(value)) throw invalid();
  const checkout = realpathSync(root);
  const inside = (path: string) => {
    const rel = relative(checkout, path);
    return rel && rel !== '..' && !rel.startsWith(`..${sep}`) && !isAbsolute(rel);
  };
  const path = resolve(checkout, value);
  if (!inside(path)) throw invalid();
  try {
    const file = realpathSync(path);
    if (inside(file) && statSync(file).isFile()) return file;
  } catch {
    // Missing or inaccessible files are invalid plan inputs.
  }
  throw invalid();
}

function checkCase(item: NightCase) {
  const hasPatch = item != null && Object.hasOwn(item, 'planted_patch');
  const required = 'baseline_trials draft_pr id image max_candidate_trials repo_path test_id';
  keys(item, hasPatch ? `${required} planted_patch` : required);
  if (hasPatch) plantedPatchPath(item.planted_patch!);
  if (typeof item.id !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/.test(item.id)) {
    throw new Error('Invalid case id');
  }
  for (const n of [item.baseline_trials, item.max_candidate_trials]) positive(n);
  if (!item.repo_path) throw new Error('Missing repo_path');
  if (item.draft_pr !== null) {
    keys(item.draft_pr, 'base fork_owner fork_repo');
    if (!Object.values(item.draft_pr).every(value => typeof value === 'string' && value.length)) {
      throw new Error('Invalid draft_pr');
    }
  }
  inputFor(item, item.id);
}

function checkModelOption(container: { engineer_model?: EngineerModel }, required: string) {
  const hasModel = container != null && Object.hasOwn(container, 'engineer_model');
  keys(container, hasModel ? `${required} engineer_model` : required);
  if (!hasModel) return;
  const model = container.engineer_model!;
  keys(model, 'provider_profile base_model');
  for (const value of [model.provider_profile, model.base_model]) {
    if (typeof value !== 'string' || !/^[A-Za-z0-9._/:-]{1,128}$/.test(value)) {
      throw new Error('Invalid engineer_model value');
    }
  }
}

export function checkPlan(plan: Plan) {
  checkModelOption(plan, 'cases limits');
  checkModelOption(plan.limits, 'max_hours max_tirion_calls per_case_timeout_min');
  positive(plan.limits.max_hours);
  positive(plan.limits.per_case_timeout_min);
  const calls = plan.limits.max_tirion_calls;
  if (!Number.isSafeInteger(calls) || calls < 0) throw new Error('Invalid max_tirion_calls');
  if (!Array.isArray(plan.cases) || !plan.cases.length) throw new Error('Missing cases');
  plan.cases.forEach(checkCase);
  const ids = new Set(plan.cases.map(item => item.id.toLowerCase()));
  if (ids.size !== plan.cases.length) throw new Error('Duplicate case id');
  return plan;
}
