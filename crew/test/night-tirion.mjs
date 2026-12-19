// Offline simulation of the flaky-demo hash fix, not a general patch generator.
import { readFileSync, writeFileSync } from 'node:fs';
const target = 'tests/test_hash.py';
const source = readFileSync(target, 'utf8');
writeFileSync(target, source.replace('list(shifts())', 'sorted(shifts())'));
console.log(JSON.stringify({ status: 'success', exit_code: 0, final_text: 'Simulated sort.' }));
