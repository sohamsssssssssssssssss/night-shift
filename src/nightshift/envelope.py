"""Fail-closed night runner checks and fork-only draft publication."""

import hashlib
import json
import math
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

from nightshift.case import StageRecord, _digest, _load_stage, _patch
from nightshift.stats import zero_failure_upper
from nightshift.validator import Verdict, validate

OWNER = "sohamsssssssssssssssss"
_ROOT = ("git", "rev-parse", "--show-toplevel")
_HEAD = ("git", "rev-parse", "HEAD")
_STATUS = ("git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")


def _remaining(deadline: float) -> float:
    seconds = deadline / 1000 - time.time()
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("max_hours reached")
    return seconds


class PatchRejected(ValueError):
    def __init__(self, verdict: Verdict):
        first = verdict.reasons[0]
        super().__init__(f"{first.code}: {first.path}")
        self.validation = asdict(verdict)


def _validated(repo: Path, patch: Path) -> dict[str, str]:
    if patch.is_symlink() or not repo.is_dir():
        raise ValueError("invalid patch or repository")
    after = _patch(patch)
    before = {}
    for name in after:
        target = repo / name
        if target.name.lower() in {"validator.py", "verdict.py"}:
            raise ValueError(f"protected source: {name}")
        if target.resolve() != target or ".git" in name.lower().split("/"):
            raise ValueError(f"unsafe path: {name}")
        if target.is_file():
            before[name] = target.read_text(encoding="utf-8")
    # Check even unchanged replacement paths, which validate normally skips.
    for result in (validate({}, dict.fromkeys(after, "")), validate(before, after)):
        if not result.ok:
            raise PatchRejected(result)
    return after


def _git(command: tuple[str, ...], deadline: float, repo: Path) -> str:
    # Only local, read-only commands. All remote writes go through _Fork.api.
    if command not in (_ROOT, _HEAD, _STATUS):
        raise ValueError("command outside publication envelope")
    return subprocess.run(command, cwd=repo, text=True, capture_output=True, check=True,
                          timeout=min(60, _remaining(deadline))).stdout.strip()


class _Fork:
    def __init__(self, draft: dict, deadline: float):
        if not draft or draft["fork_owner"] != OWNER:
            raise ValueError("draft requires approved fork owner")
        name, base = draft["fork_repo"], draft["base"]
        if not re.fullmatch(r"[\w-][\w.-]*", name, re.ASCII) or not re.fullmatch(
                r"[\w-][\w./-]*", base, re.ASCII) or ".." in base:
            raise ValueError("invalid fork or base")
        self.deadline = deadline
        self.base = base
        self.name = f"{OWNER}/{name}"
        metadata = self.api("")
        if metadata["full_name"] != self.name or metadata["fork"] is not True:
            raise ValueError("not the approved GitHub fork")

    def api(self, route: str, **body):
        command = ("gh", "api", "--hostname", "github.com", f"repos/{self.name}{route}")
        if body:
            if route == "/pulls":
                if body.get("draft") is not True or body.get("base") != self.base:
                    raise ValueError("only draft PRs on the configured base are permitted")
            elif route not in {"/git/trees", "/git/commits", "/git/refs"}:
                raise ValueError("forbidden GitHub write")
            command += ("--method", "POST", "--input", "-")
        result = subprocess.run(command, input=json.dumps(body) if body else None,
                                text=True, capture_output=True, check=True,
                                timeout=min(60, _remaining(self.deadline)))
        return json.loads(result.stdout)

    def check_base(self, repo: Path) -> dict:
        if Path(_git(_ROOT, self.deadline, repo)) != repo or _git(_STATUS, self.deadline, repo):
            raise ValueError("publication requires a clean repository root")
        base = self.api(f"/branches/{quote(self.base, safe='')}")["commit"]
        if base["sha"] != _git(_HEAD, self.deadline, repo):
            raise ValueError("local HEAD differs from fork base")
        return base

    def create_branch(self, branch: str, base: dict, files: dict[str, str]) -> None:
        entries = [{"path": name, "mode": "100644", "type": "blob", "content": text}
                   for name, text in files.items()]
        tree = self.api("/git/trees", base_tree=base["commit"]["tree"]["sha"], tree=entries)
        # A crash after creating the ref must not overwrite someone else's changes.
        refs = self.api(f"/git/matching-refs/heads/{branch}")
        if refs:
            existing = self.api(f"/git/commits/{refs[0]['object']['sha']}")
            parents = [parent["sha"] for parent in existing["parents"]]
            if (refs[0]["ref"] != f"refs/heads/{branch}" or parents != [base["sha"]]
                    or existing["tree"]["sha"] != tree["sha"]):
                raise ValueError("existing publication branch differs")
            return
        commit = self.api("/git/commits", message="Night Shift: stabilize tests",
                          tree=tree["sha"], parents=[base["sha"]])
        self.api("/git/refs", ref=f"refs/heads/{branch}", sha=commit["sha"])

    def publish(self, repo: Path, files: dict[str, str], job: str, title: str, body: str) -> str:
        base = self.check_base(repo)
        key = json.dumps([job, self.base, files], sort_keys=True).encode()
        branch = "nightshift-" + hashlib.sha256(key).hexdigest()[:24]
        pulls = self.api(f"/pulls?state=all&head={OWNER}:{branch}")
        if pulls:
            existing = pulls[0]
            if existing["draft"] is not True or existing["base"]["ref"] != self.base:
                raise ValueError("existing PR is not the expected draft")
            return existing["html_url"]
        self.create_branch(branch, base, files)
        pull = self.api("/pulls", head=branch, base=self.base, draft=True,
                        title=title, body=body)
        return pull["html_url"]


def _publication_text(db: sqlite3.Connection, stage: StageRecord) -> tuple[str, str]:
    test = stage.config.test
    function = test.split('[', 1)[0].rsplit('::', 1)[-1]
    baseline = json.loads(stage.baseline)
    counts = dict(db.execute('''SELECT outcome, count(*) FROM attempts
                               WHERE job_id = ? AND kind = 'candidate' GROUP BY outcome''', (stage.job,)))
    passed, failed = counts.get('passed', 0), counts.get('failed', 0)
    upper = f'{zero_failure_upper(passed, 0.95):.4%}' if passed and not failed else 'unavailable'
    body = '\n'.join((
        f'Test: `{test}`',
        f'Baseline failures: {baseline["failed"]}/{baseline["total"]}',
        f'Candidate trials at publication: {sum(counts.values())}; failures: {failed}',
        f'95% upper bound: {upper}',
        'Validator passed.',
        '',
        'Draft for human review. Trials continue after this PR opens; see the morning report.',
    ))
    return f'Night Shift: stabilize {function}', body


def _evidence(job: str, publishing: bool) -> tuple[Path, dict[str, str], tuple[str, str]]:
    # No caller-selected repository or patch paths on the JSON channel. Use
    # the directory provisioned by crew and the baseline pinned in the ledger.
    directory = Path(os.environ['NIGHTSHIFT_JOB_DIR']).resolve(strict=True)
    if directory.name != job:
        raise ValueError('job mismatch')
    with closing(sqlite3.connect((directory / 'ledger.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        stage = _load_stage(db, job)
        repo = Path(stage.config.repo)
        files = _validated(repo, directory / 'engineer/patch')
        if publishing:
            status = db.execute('SELECT status FROM jobs WHERE id = ?', (stage.job,)).fetchone()[0]
            if stage.config.fake or status != 'verified' or stage.patch_key != _digest([files, 'cumulative']):
                raise ValueError('publication requires the verified real patch')
        return repo, files, _publication_text(db, stage) if publishing else ('', '')


def check(request: dict) -> dict:
    try:
        action, deadline = request["action"], request["deadline"]
        _remaining(deadline)
        if action == "tirion" and not 0 <= request["calls"] < request["max_calls"]:
            raise ValueError("max_tirion_calls reached")
        if action in ("step", "tirion"):
            return {"ok": True}
        if action not in ("patch", "publish"):
            raise ValueError("unknown envelope action")
        repo, files, text = _evidence(request['job'], action == 'publish')
        if action == "publish":
            fork = _Fork(request["draft_pr"], deadline)
            return {"ok": True, "pr": fork.publish(repo, files, request["job"], *text)}
        _remaining(deadline)
        return {"ok": True}
    except PatchRejected as error:
        return {'ok': False, 'reason': str(error), 'validation': error.validation}
    except (UnicodeError, OSError, sqlite3.Error, subprocess.SubprocessError):
        return {'ok': False, 'reason': 'envelope evidence or publication unavailable'}
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        return {'ok': False, 'reason': str(error)}


if __name__ == "__main__":
    try:
        print(json.dumps(check(json.load(sys.stdin))))
    except json.JSONDecodeError:
        print(json.dumps({"ok": False, "reason": "invalid envelope JSON"}))
