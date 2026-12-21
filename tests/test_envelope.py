import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from nightshift import envelope
from nightshift.case import _digest, _patch
from nightshift.ledger import create_job, open_ledger, record_attempt, set_status


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected command"))


@pytest.fixture
def request_data(tmp_path, monkeypatch):
    directory = tmp_path / 'job-1'
    monkeypatch.setenv('NIGHTSHIFT_JOB_DIR', str(directory))
    repo, patch = tmp_path / 'repo', directory / 'engineer/patch'
    repo.mkdir()
    patch.mkdir(parents=True)
    (repo / "test_x.py").write_text("def test_x(): assert x")
    (patch / "test_x.py").write_text("def test_x(): assert sorted(x)")
    db = open_ledger(directory / 'ledger.sqlite3')
    job = create_job(db, str(repo), 'test_x.py')
    set_status(db, job, 'verified')
    with db:
        db.execute('CREATE TABLE stages(job, name, config, baseline, patch_key, candidate)')
        config = json.dumps([str(repo), 'test_x.py::test_x', 'image', 2, True, 'digest', False])
        baseline = json.dumps(dict(passed=1, failed=1, errored=0, skipped_existing=0, total=2))
        db.execute('INSERT INTO stages VALUES (?, ?, ?, ?, ?, NULL)',
                   (job, 'job-1', config, baseline, _digest([_patch(patch), 'cumulative'])))
    for i in range(59):
        record_attempt(db, job, 'candidate', 1, 0, 'passed', f'candidate:{i}')
    db.close()
    return dict(action="publish", deadline=time.time() * 1000 + 60000, calls=1, max_calls=1,
                job="job-1",
                draft_pr=dict(fork_owner=envelope.OWNER, fork_repo="demo", base="main"))


def blocked(data, reason):
    result = envelope.check(data)
    assert not result["ok"] and reason in result["reason"]


def test_limits(request_data):
    assert envelope.check(dict(request_data, action="step"))["ok"]
    assert envelope.check(dict(request_data, action="tirion", calls=0))["ok"]
    blocked(dict(request_data, action="tirion"), "max_tirion_calls")
    blocked(dict(request_data, action="step", deadline=0), "max_hours")
    blocked(dict(request_data, action="merge"), "unknown")


@pytest.mark.parametrize("name,reason", [
    ("app.py", "NON_TEST_FILE"), ("validator.py", "protected"),
    ("verdict.py", "protected"), ("test_x.py", "TEST_REMOVED"),
])
def test_bad_replacements(request_data, tmp_path, name, reason):
    (tmp_path / 'job-1/engineer/patch' / name).write_text("x = 42")
    blocked(request_data, reason)


def test_symlink(request_data, tmp_path):
    request_data["action"] = "patch"
    assert envelope.check(request_data) == {"ok": True}
    (tmp_path / "repo/test_y.py").symlink_to(tmp_path / "other")
    (tmp_path / 'job-1/engineer/patch/test_y.py').write_text("x = 1")
    blocked(request_data, "unsafe path")


@pytest.mark.parametrize("command", [
    ("git", "merge", "main"), ("gh", "pr", "merge", "1"),
    ("git", "push", "origin", "HEAD"), ("gh", "pr", "create"),
])
def test_no_unrestricted_commands(command, tmp_path):
    with pytest.raises(ValueError, match="command"):
        envelope._git(command, 1, tmp_path)


@pytest.fixture
def github(request_data, monkeypatch, tmp_path):
    name = envelope.OWNER + "/demo"
    base = {"sha": "head", "commit": {"tree": {"sha": "original"}}}
    responses = {"": {"full_name": name, "fork": True}, "/branches/main": {"commit": base},
                 "/pulls?": [], "/git/matching-refs/": [], "/git/trees": {"sha": "tree"},
                 "/git/commits": {"sha": "commit"}, "/git/refs": {}, "/pulls": {"html_url": "url"},
                 "/git/commits/commit": {"tree": {"sha": "tree"}, "parents": [{"sha": "head"}]}}
    writes = []

    def fake(command, **kwargs):
        if command[0] == "git":
            outputs = {envelope._ROOT: str(tmp_path / 'repo'), envelope._HEAD: "head", envelope._STATUS: ""}
            return SimpleNamespace(stdout=outputs[command])
        assert command[:4] == ("gh", "api", "--hostname", "github.com")
        route = command[4].removeprefix("repos/" + name)
        if kwargs["input"]:
            writes.append((route, json.loads(kwargs["input"])))
        prefix = next((p for p in ("/pulls?", "/git/matching-refs/") if route.startswith(p)), route)
        return SimpleNamespace(stdout=json.dumps(responses[prefix]))

    monkeypatch.setattr(subprocess, "run", fake)
    return responses, writes


def test_publication_binds_verified_patch(request_data, tmp_path):
    request_data.update(repo='/', patch='/')
    assert envelope.check(dict(request_data, action='patch'))['ok']
    (tmp_path / 'job-1/engineer/patch/test_x.py').write_text('def test_x(): assert sorted(x) == [1]')
    blocked(request_data, 'verified real patch')
    blocked(dict(request_data, job='another'), 'job mismatch')


def test_wrong_fork(request_data, github):
    responses, writes = github
    responses[""]["fork"] = False
    blocked(request_data, "approved GitHub fork")
    responses[""] = {"full_name": "elsewhere/demo", "fork": True}
    blocked(request_data, "approved GitHub fork")
    request_data["draft_pr"]["fork_owner"] = "elsewhere"
    blocked(request_data, "owner")
    assert not writes


def test_no_non_draft_or_merge(request_data, github):
    fork = envelope._Fork(request_data["draft_pr"], request_data["deadline"])
    with pytest.raises(ValueError, match="draft"):
        fork.api("/pulls", base="main", draft=False)
    with pytest.raises(ValueError, match="forbidden"):
        fork.api("/pulls/1/merge", merge_method="squash")
    assert not github[1]


def test_real_plan_fork_bases(request_data, monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    plan = json.loads((root / "night-plan-real.json").read_text())
    inventory = {case["id"]: case for case in json.loads((root / "targets/cases.json").read_text())}
    assert {case["id"] for case in plan["cases"]} == inventory.keys()
    assert len(plan["cases"]) == len(inventory)

    for case in plan["cases"]:
        target = inventory[case["id"]]
        upstream, repo = urlsplit(target["upstream_url"]).path.strip("/").split("/")
        base = {"click": "main", "anyio": "master", "trio": "main"}[repo]
        draft = case["draft_pr"]
        assert draft == dict(fork_owner=envelope.OWNER, fork_repo=repo, base=base)
        name = f"{envelope.OWNER}/{repo}"
        parent = target["parent_sha"]
        prefix = ("gh", "api", "--hostname", "github.com")
        responses = {
            prefix + (f"repos/{name}",): json.dumps({"full_name": name, "fork": True}),
            prefix + (f"repos/{name}/branches/{base}",): json.dumps({"commit": {"sha": parent}}),
            envelope._ROOT: str(tmp_path / "repo"), envelope._STATUS: "", envelope._HEAD: parent,
        }
        monkeypatch.setattr(subprocess, "run", lambda command, **_: SimpleNamespace(stdout=responses[command]))
        fork = envelope._Fork(draft, request_data["deadline"])
        assert fork.check_base(tmp_path / "repo")["sha"] == parent
        with pytest.raises(ValueError, match="configured base"):
            fork.api("/pulls", base="master" if base == "main" else "main", draft=True)
        with pytest.raises(ValueError, match="approved fork owner"):
            envelope._Fork(dict(draft, fork_owner=upstream), request_data["deadline"])


def test_wrong_base(request_data, github):
    responses, writes = github
    responses["/branches/main"]["commit"]["sha"] = "different"
    blocked(request_data, "local HEAD")
    assert not writes


def test_rechecks_deadline_before_writes(request_data, github, monkeypatch):
    clock = iter([0] * 7 + [request_data["deadline"] / 1000])
    monkeypatch.setattr(time, "time", lambda: next(clock))
    blocked(request_data, "max_hours")
    assert not github[1]


def test_resume_branch_and_draft(request_data, github):
    responses, writes = github
    expected = {"ok": True, "pr": "url"}
    assert envelope.check(request_data) == expected
    assert [route for route, _ in writes] == ["/git/trees", "/git/commits", "/git/refs", "/pulls"]
    pr = writes[-1][1]
    assert pr["draft"] is True and pr["base"] == "main"
    assert pr['title'] == 'Night Shift: stabilize test_x'
    assert pr['body'].splitlines() == [
        'Test: `test_x.py::test_x`', 'Baseline failures: 1/2',
        'Candidate trials at publication: 59; failures: 0', '95% upper bound: 4.9508%',
        'Validator passed.', '',
        'Draft for human review. Trials continue after this PR opens; see the morning report.',
    ]
    responses["/git/matching-refs/"] = [{"ref": "refs/heads/" + pr["head"], "object": {"sha": "commit"}}]
    writes.clear()
    assert envelope.check(request_data) == expected
    assert [route for route, _ in writes] == ["/git/trees", "/pulls"]
    responses["/pulls?"] = [dict(responses["/pulls"], draft=True, base={"ref": "main"})]
    writes.clear()
    assert envelope.check(request_data) == expected
    assert not writes
