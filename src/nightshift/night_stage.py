"""Serialize night stages, including a surviving Python child after Node dies."""

import fcntl
import json
import os
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from nightshift.case import _load_stage, main
from nightshift.ledger import open_ledger, set_status
from nightshift.runner import TrialSummary
from nightshift.stats import zero_failure_upper
from nightshift.validator import Verdict
from nightshift.verdict import decide


def snapshot(path: Path, job: str) -> dict:
    """Include committed trials even if the last verification batch was interrupted."""
    with closing(open_ledger(path)) as db:
        stage = _load_stage(db, job)
        if not stage.candidate:
            return {}
        check = json.loads(stage.candidate)['validation']
        if not check['ok']:
            raise ValueError('Candidate did not pass validation')
        counts = dict(db.execute('''SELECT outcome, count(*) FROM attempts
                                    WHERE job_id = ? AND kind = 'candidate' GROUP BY outcome''',
                                 (stage.job,)))
        total = sum(counts.values())
        candidate = TrialSummary(counts.get('passed', 0), counts.get('failed', 0),
                                 counts.get('errored', 0), 0, total)
        result = decide(Verdict(True, ()), TrialSummary(**json.loads(stage.baseline)), candidate)
        status = result.decision.value
        # Existing jobs are terminal. Only additional evidence on a cumulative
        # night can supersede a verified decision; never reopen a job.
        with db:
            changed = db.execute('''UPDATE jobs SET status = ?, updated_at = CURRENT_TIMESTAMP
                                    WHERE id = ? AND status = 'verified' AND status != ?''',
                                 (status, stage.job, status))
            if changed.rowcount:
                db.execute('''INSERT INTO events(job_id, ts, type, payload_json)
                              VALUES (?, CURRENT_TIMESTAMP, 'verification_revised', ?)''',
                           (stage.job, json.dumps({'status': status, 'total': total})))
        set_status(db, stage.job, status)
        upper = zero_failure_upper(candidate.passed, 0.95) if candidate.passed and not candidate.failed else None
        return {**asdict(result), 'upper': upper, 'total': total, 'candidate': asdict(candidate)}


if __name__ == '__main__':
    with Path(os.environ['NIGHTSHIFT_LOCK']).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if sys.argv[1] == 'snapshot':
            print(json.dumps(snapshot(Path(sys.argv[2]), sys.argv[3])))
        else:
            main()
