"""A tiny canned GitHub API for the offline demo — no token, no network.

Deliberately separate from `tests/github_fixtures.py`: the test fixtures exist to
exercise edge cases (pagination, 401s, rate limits), while this one just needs a
plausible repository for the demo's story.
"""

from __future__ import annotations

import httpx

REPO = {
    "full_name": "acme/orders-service",
    "description": "Order processing for the storefront",
    "default_branch": "main",
    "open_issues_count": 2,
    "language": "Python",
    "topics": ["orders", "billing"],
    "archived": False,
    "html_url": "https://github.com/acme/orders-service",
}

ISSUES = [
    {
        "number": 412,
        "title": "Pending orders never transition to shipped",
        "state": "open",
        "user": {"login": "rperlman"},
        "labels": [{"name": "bug"}, {"name": "orders"}],
        "assignees": [{"login": "ghopper"}],
        "comments": 5,
        "created_at": "2025-05-02T11:04:00Z",
        "updated_at": "2025-05-08T16:20:00Z",
        "closed_at": None,
        "html_url": "https://github.com/acme/orders-service/issues/412",
        "body": (
            "Orders placed after 2025-05-01 stay in `pending` forever. Looks like the "
            "status worker stopped picking them up. Two customers have reported it."
        ),
    },
    {
        "number": 415,
        "title": "Add index on orders.customer_id",
        "state": "open",
        "user": {"login": "aturing"},
        "labels": [{"name": "performance"}],
        "assignees": [],
        "comments": 1,
        "created_at": "2025-05-06T09:00:00Z",
        "updated_at": "2025-05-06T09:30:00Z",
        "closed_at": None,
        "html_url": "https://github.com/acme/orders-service/issues/415",
        "body": "Order lookups by customer are doing a full scan.",
    },
]

PULLS = [
    {
        "number": 416,
        "title": "Restart the status worker on lease expiry",
        "state": "open",
        "user": {"login": "ghopper"},
        "labels": [{"name": "bug"}],
        "assignees": [],
        "comments": 3,
        "created_at": "2025-05-09T08:00:00Z",
        "updated_at": "2025-05-09T10:15:00Z",
        "closed_at": None,
        "html_url": "https://github.com/acme/orders-service/pull/416",
        "body": "Fixes #412 by re-acquiring the lease instead of exiting.",
        "draft": False,
        "merged_at": None,
        "mergeable": True,
        "base": {"ref": "main"},
        "head": {"ref": "fix/status-worker"},
        "additions": 37,
        "deletions": 6,
        "changed_files": 2,
    }
]

_HEADERS = {
    "x-ratelimit-remaining": "4993",
    "x-ratelimit-limit": "5000",
    "x-ratelimit-reset": "1750000000",
}


def offline_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if path == "/repos/acme/orders-service":
            return httpx.Response(200, json=REPO, headers=_HEADERS)
        if path == "/repos/acme/orders-service/issues":
            return httpx.Response(200, json=ISSUES, headers=_HEADERS)
        if path.startswith("/repos/acme/orders-service/issues/"):
            number = int(path.rsplit("/", 1)[-1])
            found = next((i for i in ISSUES if i["number"] == number), None)
            if found:
                return httpx.Response(200, json=found, headers=_HEADERS)
        if path == "/repos/acme/orders-service/pulls":
            return httpx.Response(200, json=PULLS, headers=_HEADERS)
        if "/pulls/" in path:
            number = int(path.rsplit("/", 1)[-1])
            found = next((p for p in PULLS if p["number"] == number), None)
            if found:
                return httpx.Response(200, json=found, headers=_HEADERS)

        return httpx.Response(404, json={"message": "Not Found"}, headers=_HEADERS)

    return httpx.MockTransport(handler)
