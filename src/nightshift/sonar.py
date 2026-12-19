"""Anonymous, read-only SonarCloud lookups for the morning report."""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit


_API = "https://sonarcloud.io/api"
_PR = re.compile(r"https://github\.com/([\w-]+)/([\w.-]+)/pull/([1-9][0-9]*)", re.ASCII)


def pr_coordinates(url: str) -> tuple[str, str] | None:
    match = _PR.fullmatch(url)
    if match:
        owner, repo, number = match.groups()
        return f"{owner}_{repo}", number
    return None


def key_for_pr_url(url: str) -> str | None:
    coordinates = pr_coordinates(url)
    return coordinates[0] if coordinates else None


def project_key() -> str | None:
    """Resolve the current checkout's project, preferring explicit settings."""
    try:
        properties = Path(".sonarcloud.properties").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        properties = ""
    for line in properties.splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "sonar.projectKey" and value.strip():
            return value.strip()

    configured = os.environ.get("NIGHTSHIFT_SONAR_PROJECT", "").strip()
    if configured:
        return configured

    try:
        remote = subprocess.check_output(
            ["git", "remote", "get-url", "origin"], text=True, stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
        # Normalize scp-style git@host:owner/repo before extracting just the path.
        if "://" not in remote:
            remote = re.sub(r"^[^/:]+:", "ssh://host/", remote)
        parsed = urlsplit(remote)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    parts = parsed.path.strip("/").removesuffix(".git").split("/")
    if parsed.hostname and len(parts) >= 2 and all(parts[-2:]):
        return "_".join(parts[-2:])
    return None


def _unavailable(reason: str) -> dict:
    return {"status": "unavailable", "reason": reason}


def _get(endpoint: str, **params: str | int | None) -> dict:
    try:
        query = urlencode({k: v for k, v in params.items() if v is not None})
        with urllib.request.urlopen(f"{_API}/{endpoint}?{query}", timeout=10) as response:
            data = json.load(response)
    except HTTPError as exc:
        return _unavailable(f"HTTP {exc.code}")
    except (OSError, HTTPException):
        return _unavailable("SonarCloud request failed")
    except (ValueError, RecursionError):
        return _unavailable("Invalid SonarCloud response")
    return data if isinstance(data, dict) else _unavailable("Invalid SonarCloud response")


def quality_gate(
    project_key: str, branch: str | None = None, pull_request: str | int | None = None,
) -> dict:
    """Return projectStatus for the default branch, a branch, or a PR."""
    if branch is not None and pull_request is not None:
        return _unavailable("Specify either branch or pull_request, not both")
    data = _get(
        "qualitygates/project_status", projectKey=project_key, branch=branch,
        pullRequest=pull_request,
    )
    if data.get("status") == "unavailable":
        return data
    gate = data.get("projectStatus")
    if isinstance(gate, dict) and isinstance(gate.get("status"), str) and gate["status"]:
        return gate
    return _unavailable("Invalid SonarCloud quality gate")


def open_issues(project_key: str, pull_request: str | int | None = None) -> dict:
    """Return one page of unresolved issues, including Sonar's paging metadata."""
    data = _get(
        "issues/search", componentKeys=project_key, pullRequest=pull_request,
        resolved="false", ps=100,
    )
    if data.get("status") == "unavailable":
        return data
    issues = data.get("issues")
    if isinstance(issues, list) and all(isinstance(issue, dict) for issue in issues):
        return data
    return _unavailable("Invalid SonarCloud issues")


def inspect_pr(url: str, files: list[str] | None = None) -> dict:
    coordinates = pr_coordinates(url)
    if not coordinates:
        return {'pr': url, 'status': 'UNAVAILABLE', 'issues': []}
    key, number = coordinates
    status = quality_gate(key, pull_request=number)['status'].upper()
    issues = []
    if status in {'OK', 'ERROR'}:
        for issue in open_issues(key, pull_request=number).get('issues', []):
            component = issue.get('component')
            file = component.removeprefix(f'{key}:') if isinstance(component, str) else ''
            if files is not None and file not in files:
                continue
            line = issue.get('line')
            issues.append({'rule': str(issue.get('rule', '')), 'file': file,
                           'line': line if isinstance(line, int) else None,
                           'message': str(issue.get('message', ''))})
    return {'pr': url, 'status': status, 'issues': issues}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pr')
    args = parser.parse_args()
    files = json.load(sys.stdin)
    print(json.dumps(inspect_pr(args.pr, files)))


if __name__ == '__main__':
    main()
