import json
import os
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from nightshift.ledger import open_ledger, record_attempt
from nightshift.night_stage import snapshot
from nightshift.runner import _docker_binary, docker_available


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / 'samples/flaky-demo'
IMAGE = os.environ.get('NIGHTSHIFT_TEST_IMAGE', 'nightshift-pytest:local')


def test_real_plan_allows_time_for_sonar_revision():
    plan = json.loads((ROOT / 'night-plan-real.json').read_text())
    assert plan['limits']['per_case_timeout_min'] >= 45


def stage(path, name, *args, simulated=True, deadline=None):
    env = dict(os.environ, NIGHTSHIFT_LOCK=str(path / 'night.lock'), PYTHONPATH=str(ROOT / 'src'),
               NIGHTSHIFT_DEADLINE_MS=str(int(time.time() * 1000 + 120000) if deadline is None else deadline))
    env.pop('NIGHTSHIFT_FAKE_EXECUTOR', None)
    if simulated:
        env['NIGHTSHIFT_FAKE_EXECUTOR'] = '1'
    command = [sys.executable, '-m', 'nightshift.night_stage', name, '--job', 'hash',
               '--db', str(path / 'ledger.sqlite3'), *args]
    return json.loads(subprocess.check_output(command, env=env, timeout=150))


def baseline(path, **options):
    return stage(path, 'baseline', '--repo', str(DEMO), '--test', 'tests/test_hash.py',
                 '--image', IMAGE, '--baseline-n', '2', '--hashseed-random', **options)


def cumulative(path, target, **options):
    return stage(path, 'candidate', '--patch', str(DEMO / 'patches/sort'),
                 '--candidate-n', str(target), '--cumulative', **options)


def test_expired_deadline_never_starts_trial(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        baseline(tmp_path, deadline=0)
    with closing(open_ledger(tmp_path / 'ledger.sqlite3')) as db:
        assert db.execute('SELECT count(*) FROM attempts').fetchone()[0] == 0


def test_cumulative_replay(tmp_path):
    baseline(tmp_path)
    first = cumulative(tmp_path, 59)
    second = cumulative(tmp_path, 61)
    assert second['upper'] < first['upper']
    assert second['summary']['skipped_existing'] == 59
    assert cumulative(tmp_path, 61) == second
    assert stage(tmp_path, 'decide')['decision'] == 'verified'


def test_partial_round_can_overturn_verification(tmp_path):
    baseline(tmp_path)
    cumulative(tmp_path, 59)
    path = tmp_path / 'ledger.sqlite3'
    first = snapshot(path, 'hash')
    assert first['decision'] == 'verified'
    with closing(open_ledger(path)) as db:
        record_attempt(db, 1, 'candidate', 1, 0, 'passed', '1:candidate:case:59')
        partial = snapshot(path, 'hash')
        assert partial['upper'] < first['upper']
        assert partial['candidate']['total'] == 60
        record_attempt(db, 1, 'candidate', 0, 1, 'failed', '1:candidate:case:60')
        final = snapshot(path, 'hash')
        assert final['decision'] == 'rejected' and final['upper'] is None
        assert db.execute('SELECT status FROM jobs').fetchone()[0] == 'rejected'
        assert snapshot(path, 'hash') == final


@pytest.mark.docker
@pytest.mark.skipif(not docker_available(), reason='Docker unavailable')
def test_night_docker(tmp_path):
    inspect = subprocess.run([_docker_binary(), 'image', 'inspect', '--', IMAGE], capture_output=True, timeout=10)
    if inspect.returncode:
        pytest.skip('Set NIGHTSHIFT_TEST_IMAGE to a local pytest image')
    assert baseline(tmp_path, simulated=False)['errored'] == 0
    assert cumulative(tmp_path, 1, simulated=False)['summary']['passed'] == 1
    summary = cumulative(tmp_path, 2, simulated=False)['summary']
    assert summary['passed'] == 2 and summary['skipped_existing'] == 1
