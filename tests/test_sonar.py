import io
import json
import subprocess
from http.client import IncompleteRead
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from nightshift import sonar


@pytest.mark.parametrize(('url', 'key'), [
    ('https://github.com/sam/click/pull/12', 'sam_click'),
    ('https://github.com.evil/sam/click/pull/12', None),
    ('https://github.com/sam/click/pull/12?x=1', None),
    ('https://github.com/sam/click/issues/12', None),
])
def test_key_for_pr_url(url, key):
    assert sonar.key_for_pr_url(url) == key


def test_inspect_pr_filters_to_patch_files():
    with (patch.object(sonar, 'quality_gate', return_value={'status': 'ERROR'}),
          patch.object(sonar, 'open_issues', return_value={'issues': [
              {'component': 'sam_click:tests/test_a.py', 'rule': 'python:S1', 'line': 3, 'message': 'a'},
              {'component': 'sam_click:src/main.py', 'message': 'unrelated'},
          ]})):
        result = sonar.inspect_pr('https://github.com/sam/click/pull/12', ['tests/test_a.py'])
    assert result['issues'] == [{'file': 'tests/test_a.py', 'rule': 'python:S1', 'line': 3, 'message': 'a'}]


@pytest.fixture
def urlopen():
    with patch("urllib.request.urlopen") as mock:
        yield mock


@pytest.mark.parametrize(("selector", "query"), [
    ({}, {}),
    ({"branch": "fix/a & b"}, {"branch": ["fix/a & b"]}),
    ({"pull_request": 42}, {"pullRequest": ["42"]}),
])
def test_quality_gate_anonymous(urlopen, monkeypatch, selector, query):
    monkeypatch.setenv("SONAR_TOKEN", "ignored")
    gate = {"status": "ERROR", "conditions": [{"status": "ERROR"}]}
    urlopen.return_value = io.BytesIO(json.dumps({"projectStatus": gate}).encode())
    assert sonar.quality_gate("my_project", **selector) == gate
    url, = urlopen.call_args.args
    urlopen.assert_called_once_with(url, timeout=10)
    parsed = urlsplit(url)
    assert parsed._replace(query="").geturl() == (
        "https://sonarcloud.io/api/qualitygates/project_status"
    )
    assert parse_qs(parsed.query) == {"projectKey": ["my_project"], **query}


def test_mixed_selectors_do_not_fetch(urlopen):
    assert sonar.quality_gate("key", branch="main", pull_request=1)["status"] == "unavailable"
    urlopen.assert_not_called()


@pytest.mark.parametrize("pr", [None, "123"])
def test_open_issues(urlopen, pr):
    data = {"issues": [{"message": "problem"}], "paging": {"total": 1}}
    urlopen.return_value = io.BytesIO(json.dumps(data).encode())
    assert sonar.open_issues("my_project", pr) == data
    url, = urlopen.call_args.args
    urlopen.assert_called_once_with(url, timeout=10)
    parsed = urlsplit(url)
    assert parsed._replace(query="").geturl() == "https://sonarcloud.io/api/issues/search"
    query = {"componentKeys": ["my_project"], "resolved": ["false"], "ps": ["100"]}
    if pr:
        query["pullRequest"] = [pr]
    assert parse_qs(parsed.query) == query


@pytest.mark.parametrize("lookup", [sonar.quality_gate, sonar.open_issues])
@pytest.mark.parametrize("failure", [
    TimeoutError(), URLError("offline"), HTTPError("url", 503, "down", {}, None),
    IncompleteRead(b""), b"invalid", b"\xff", b"null", b"{}",
    b'{"projectStatus":{"status":5},"issues":[null]}',
])
def test_unavailable(urlopen, lookup, failure):
    if isinstance(failure, bytes):
        urlopen.return_value = io.BytesIO(failure)
    else:
        urlopen.side_effect = failure
    result = lookup("key")
    assert result["status"] == "unavailable"
    assert result["reason"]


def test_project_key_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NIGHTSHIFT_SONAR_PROJECT", " env_key ")
    config = tmp_path / ".sonarcloud.properties"
    config.write_text("# sonar.projectKey=comment\nsonar.projectKey = file_key\n")
    assert sonar.project_key() == "file_key"
    config.write_text("sonar.organization=team\n")
    assert sonar.project_key() == "env_key"


@pytest.mark.parametrize(("remote", "expected"), [
    ("git@github.com:team/repo.git\n", "team_repo"),
    ("https://github.com/team/repo/", "team_repo"),
    ("ssh://git@github.com:2222/team/repo.git", "team_repo"),
    ("invalid", None),
    (subprocess.CalledProcessError(2, "git"), None),
])
def test_project_key_from_origin(tmp_path, monkeypatch, remote, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NIGHTSHIFT_SONAR_PROJECT", raising=False)
    with patch("subprocess.check_output", side_effect=[remote]):
        assert sonar.project_key() == expected
