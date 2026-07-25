"""Offline GitHub API fixtures served through `httpx.MockTransport`.

Payloads are trimmed copies of real GitHub responses — enough fields to exercise the
projection logic, including the quirk that `/issues` also returns pull requests.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

RATE_HEADERS = {
    "x-ratelimit-remaining": "58",
    "x-ratelimit-limit": "60",
    "x-ratelimit-reset": "1750000000",
}

REPO = {
    "full_name": "octocat/hello-world",
    "description": "My first repository on GitHub!",
    "default_branch": "main",
    "open_issues_count": 3,
    "language": "Python",
    "topics": ["demo", "octocat"],
    "archived": False,
    "html_url": "https://github.com/octocat/hello-world",
    "stargazers_count": 1721,
}


def _issue(number: int, title: str, **over: Any) -> dict[str, Any]:
    base = {
        "number": number,
        "title": title,
        "state": "open",
        "user": {"login": "octocat", "id": 1, "type": "User"},
        "labels": [{"id": 1, "name": "bug", "color": "d73a4a"}],
        "assignees": [],
        "comments": 2,
        "created_at": "2025-05-01T10:00:00Z",
        "updated_at": "2025-05-04T09:30:00Z",
        "closed_at": None,
        "html_url": f"https://github.com/octocat/hello-world/issues/{number}",
        "body": f"Body of issue {number}.",
    }
    base.update(over)
    return base


ISSUES_PAGE_1 = [
    _issue(101, "Crash when parsing empty config"),
    # The /issues endpoint returns PRs too — the server must filter these out.
    _issue(
        102,
        "Add retry logic",
        pull_request={"url": "https://api.github.com/repos/octocat/hello-world/pulls/102"},
    ),
]

ISSUES_PAGE_2 = [
    _issue(103, "Docs: clarify sandbox rules", labels=[{"name": "documentation"}]),
    _issue(104, "Flaky test on Windows", state="closed", closed_at="2025-05-06T12:00:00Z"),
]

PULLS = [
    {
        **_issue(102, "Add retry logic"),
        "draft": False,
        "merged_at": None,
        "mergeable": True,
        "base": {"ref": "main"},
        "head": {"ref": "feature/retry"},
        "additions": 84,
        "deletions": 12,
        "changed_files": 3,
    },
    {
        **_issue(99, "Bump httpx to 0.28", state="closed"),
        "draft": False,
        "merged_at": "2025-04-28T08:00:00Z",
        "mergeable": None,
        "base": {"ref": "main"},
        "head": {"ref": "deps/httpx"},
        "additions": 4,
        "deletions": 4,
        "changed_files": 1,
    },
]

PR_FILES = [
    {
        "filename": "src/client.py",
        "status": "modified",
        "additions": 60,
        "deletions": 8,
        "patch": "@@ -1,4 +1,6 @@\n+import time\n" + ("x" * 3000),
    },
    {
        "filename": "tests/test_client.py",
        "status": "added",
        "additions": 24,
        "deletions": 4,
        "patch": "@@ -0,0 +1,24 @@\n+def test_retry():\n+    assert True\n",
    },
]

SEARCH_RESULTS = {
    "total_count": 2,
    "incomplete_results": False,
    "items": [
        {
            **_issue(101, "Crash when parsing empty config"),
            "repository_url": "https://api.github.com/repos/octocat/hello-world",
        },
        {
            **_issue(55, "Crash on startup"),
            "repository_url": "https://api.github.com/repos/octocat/spoon-knife",
        },
    ],
}

RATE_LIMIT = {
    "resources": {
        "core": {"limit": 5000, "remaining": 4998, "reset": 1750000000, "used": 2}
    }
}


class RecordingTransport(httpx.MockTransport):
    """MockTransport that keeps every request so tests can assert on headers/params."""

    def __init__(self, handler) -> None:
        self.requests: list[httpx.Request] = []

        def recording_handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        super().__init__(recording_handler)


def mock_transport(*, mode: str = "ok") -> RecordingTransport:
    """Build a transport serving the fixtures above.

    `mode` selects failure injection: 'ok', 'unauthorized' (401 everywhere),
    or 'rate_limited' (403 with remaining=0).
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = request.url.params

        if mode == "unauthorized":
            return httpx.Response(
                401, json={"message": "Bad credentials"}, headers=RATE_HEADERS
            )
        if mode == "rate_limited":
            return httpx.Response(
                403,
                json={"message": "API rate limit exceeded"},
                headers={**RATE_HEADERS, "x-ratelimit-remaining": "0"},
            )

        if path == "/repos/octocat/hello-world":
            return httpx.Response(200, json=REPO, headers=RATE_HEADERS)

        if path == "/repos/octocat/hello-world/issues":
            if request.method == "POST":
                payload = json.loads(request.content)
                return httpx.Response(
                    201,
                    json=_issue(105, payload["title"], body=payload.get("body")),
                    headers=RATE_HEADERS,
                )
            if params.get("page") == "2":
                return httpx.Response(200, json=ISSUES_PAGE_2, headers=RATE_HEADERS)
            state = params.get("state", "open")
            if state == "closed":
                return httpx.Response(
                    200,
                    json=[i for i in ISSUES_PAGE_2 if i["state"] == "closed"],
                    headers=RATE_HEADERS,
                )
            return httpx.Response(
                200,
                json=ISSUES_PAGE_1,
                headers={
                    **RATE_HEADERS,
                    "link": (
                        "<https://api.github.com/repos/octocat/hello-world/issues"
                        '?page=2>; rel="next", '
                        "<https://api.github.com/repos/octocat/hello-world/issues"
                        '?page=2>; rel="last"'
                    ),
                },
            )

        if path.startswith("/repos/octocat/hello-world/issues/"):
            tail = path.rsplit("/", 1)[-1]
            if tail == "comments":
                return httpx.Response(
                    201,
                    json={
                        "id": 90210,
                        "user": {"login": "octocat"},
                        "created_at": "2025-05-07T09:00:00Z",
                        "html_url": "https://github.com/octocat/hello-world/issues/101#c1",
                    },
                    headers=RATE_HEADERS,
                )
            number = int(tail)
            found = next(
                (i for i in ISSUES_PAGE_1 + ISSUES_PAGE_2 if i["number"] == number),
                None,
            )
            if found is None:
                return httpx.Response(
                    404, json={"message": "Not Found"}, headers=RATE_HEADERS
                )
            return httpx.Response(200, json=found, headers=RATE_HEADERS)

        if path == "/repos/octocat/hello-world/pulls":
            state = params.get("state", "open")
            pulls = PULLS if state == "all" else [
                p for p in PULLS if p["state"] == state
            ]
            base = params.get("base")
            if base:
                pulls = [p for p in pulls if p["base"]["ref"] == base]
            return httpx.Response(200, json=pulls, headers=RATE_HEADERS)

        if path.endswith("/files") and "/pulls/" in path:
            return httpx.Response(200, json=PR_FILES, headers=RATE_HEADERS)

        if "/pulls/" in path:
            number = int(path.rsplit("/", 1)[-1])
            found = next((p for p in PULLS if p["number"] == number), None)
            if found is None:
                return httpx.Response(
                    404, json={"message": "Not Found"}, headers=RATE_HEADERS
                )
            return httpx.Response(200, json=found, headers=RATE_HEADERS)

        if path == "/search/issues":
            return httpx.Response(200, json=SEARCH_RESULTS, headers=RATE_HEADERS)

        if path == "/rate_limit":
            return httpx.Response(200, json=RATE_LIMIT, headers=RATE_HEADERS)

        return httpx.Response(404, json={"message": "Not Found"}, headers=RATE_HEADERS)

    return RecordingTransport(handler)
