"""Run a trial batch for an existing Night Shift job."""

import argparse
import json
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from nightshift.ledger import open_ledger, resolve_ledger_path
from nightshift.runner import TrialSpec, run_trials


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--job", type=int, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("-n", type=int, required=True)
    parser.add_argument("--kind", choices=("baseline", "candidate"), required=True)
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    try:
        args.db = resolve_ledger_path(args.db)
    except ValueError as exc:
        parser.error(f"--db: {exc}")
    spec = TrialSpec(args.repo, args.test, args.image, args.n, args.kind, args.batch)
    with closing(open_ledger(args.db)) as db:
        summary = run_trials(db, args.job, spec)
    print(json.dumps(asdict(summary)))


if __name__ == "__main__":
    main()
