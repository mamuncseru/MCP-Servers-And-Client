"""Phase 2: GitHub server — issues/PRs, offline against fixtures."""

from __future__ import annotations

import json

import pytest
from pydantic import AnyUrl

from mcpsuite.servers.github_server import GitHubError, _parse_repo, build_server

from .github_fixtures import mock_transport
from .harness import connect, text_of


@pytest.fixture()
def transport():
    return mock_transport()


@pytest.fixture()
def server(transport):
    return build_server(token="ghp_fake", transport=transport)


# ------------------------------------------------------------------ plumbing


@pytest.mark.parametrize("value", ["octocat/hello-world", "/octocat/hello-world/"])
def test_parse_repo_accepts_owner_name(value):
    assert _parse_repo(value) == ("octocat", "hello-world")


@pytest.mark.parametrize("value", ["hello-world", "a/b/c", "", "   "])
def test_parse_repo_rejects_anything_else(value):
    with pytest.raises(GitHubError):
        _parse_repo(value)


async def test_token_is_sent_as_a_bearer_header(server, transport):
    async with connect(server) as session:
        await session.call_tool("rate_limit", {})
    auth = transport.requests[-1].headers["authorization"]
    assert auth == "Bearer ghp_fake"
    assert transport.requests[-1].headers["x-github-api-version"] == "2022-11-28"


async def test_tool_surface_is_read_only_by_default(server):
    async with connect(server) as session:
        names = {t.name for t in (await session.list_tools()).tools}
    assert names == {
        "list_issues",
        "get_issue",
        "list_pull_requests",
        "get_pull_request",
        "get_pull_request_files",
        "search_issues",
        "rate_limit",
    }
    assert "create_issue" not in names


async def test_write_tools_appear_only_with_allow_writes(transport):
    server = build_server(token="ghp_fake", transport=transport, allow_writes=True)
    async with connect(server) as session:
        names = {t.name for t in (await session.list_tools()).tools}
    assert {"create_issue", "comment_on_issue"} <= names


# ------------------------------------------------------------------ issues


async def test_list_issues_filters_out_pull_requests_and_paginates(server):
    async with connect(server) as session:
        result = await session.call_tool("list_issues", {"repo": "octocat/hello-world"})
    payload = result.structuredContent
    numbers = [i["number"] for i in payload["issues"]]
    assert 102 not in numbers  # 102 is a PR masquerading as an issue
    assert numbers == [101, 103, 104]  # page 2 was followed via the Link header
    assert payload["rate_limit"]["remaining"] == 58


async def test_list_issues_projects_to_a_summary(server):
    async with connect(server) as session:
        result = await session.call_tool("list_issues", {"repo": "octocat/hello-world"})
    first = result.structuredContent["issues"][0]
    assert first["title"] == "Crash when parsing empty config"
    assert first["labels"] == ["bug"]
    assert first["author"] == "octocat"
    assert "body" not in first  # bodies only on get_issue


async def test_limit_is_clamped_and_passed_as_per_page(server, transport):
    async with connect(server) as session:
        await session.call_tool(
            "list_issues", {"repo": "octocat/hello-world", "limit": 5000}
        )
    assert transport.requests[0].url.params["per_page"] == "100"


async def test_get_issue_includes_body(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "get_issue", {"repo": "octocat/hello-world", "number": 101}
        )
    assert result.structuredContent["body"] == "Body of issue 101."
    assert result.structuredContent["is_pull_request"] is False


async def test_get_issue_404_is_a_readable_tool_error(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "get_issue", {"repo": "octocat/hello-world", "number": 9999}
        )
    assert result.isError is True
    message = text_of(result).lower()
    assert "not found" in message and "issue octocat/hello-world#9999" in message


# ------------------------------------------------------------- pull requests


async def test_list_pull_requests(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "list_pull_requests", {"repo": "octocat/hello-world", "state": "all"}
        )
    prs = result.structuredContent["pull_requests"]
    assert [p["number"] for p in prs] == [102, 99]
    merged = next(p for p in prs if p["number"] == 99)
    assert merged["merged"] is True
    assert merged["base"] == "main"


async def test_list_pull_requests_filters_by_base_branch(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "list_pull_requests",
            {"repo": "octocat/hello-world", "state": "all", "base": "develop"},
        )
    assert result.structuredContent["count"] == 0


async def test_get_pull_request_reports_diff_size(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "get_pull_request", {"repo": "octocat/hello-world", "number": 102}
        )
    payload = result.structuredContent
    assert payload["additions"] == 84
    assert payload["changed_files"] == 3
    assert payload["head"] == "feature/retry"


async def test_pull_request_files_truncate_long_patches(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "get_pull_request_files", {"repo": "octocat/hello-world", "number": 102}
        )
    files = result.structuredContent["files"]
    assert files[0]["filename"] == "src/client.py"
    assert files[0]["patch_truncated"] is True
    assert len(files[0]["patch"]) == 2000
    assert files[1]["patch_truncated"] is False


async def test_pull_request_files_can_omit_patches(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "get_pull_request_files",
            {"repo": "octocat/hello-world", "number": 102, "include_patch": False},
        )
    assert "patch" not in result.structuredContent["files"][0]


# ------------------------------------------------------------------- search


async def test_search_unwraps_the_items_envelope(server):
    async with connect(server) as session:
        result = await session.call_tool(
            "search_issues", {"query": "repo:octocat/hello-world crash"}
        )
    payload = result.structuredContent
    assert payload["count"] == 2
    assert payload["results"][1]["repository"] == "octocat/spoon-knife"


# ---------------------------------------------------------------- resources


async def test_repository_overview_resource(server):
    async with connect(server) as session:
        templates = await session.list_resource_templates()
        assert any("github://" in t.uriTemplate for t in templates.resourceTemplates)

        result = await session.read_resource(AnyUrl("github://octocat/hello-world"))
    payload = json.loads(text_of(result))
    assert payload["default_branch"] == "main"
    assert payload["topics"] == ["demo", "octocat"]
    assert "stargazers_count" not in payload  # trimmed


# ------------------------------------------------------------------- errors


async def test_bad_credentials_message_points_at_the_token():
    server = build_server(transport=mock_transport(mode="unauthorized"))
    async with connect(server) as session:
        result = await session.call_tool("list_issues", {"repo": "octocat/hello-world"})
    assert result.isError is True
    assert "GITHUB_TOKEN" in text_of(result)


async def test_rate_limit_exhaustion_is_explained():
    server = build_server(transport=mock_transport(mode="rate_limited"))
    async with connect(server) as session:
        result = await session.call_tool("list_issues", {"repo": "octocat/hello-world"})
    message = text_of(result).lower()
    assert result.isError is True
    assert "rate limit" in message
    assert "unauthenticated limit is 60/hour" in message


async def test_malformed_repo_argument_is_a_tool_error(server):
    async with connect(server) as session:
        result = await session.call_tool("list_issues", {"repo": "hello-world"})
    assert result.isError is True
    assert "owner/name" in text_of(result)


# -------------------------------------------------------------- write tools


async def test_create_issue_posts_and_summarizes(transport):
    server = build_server(token="ghp_fake", transport=transport, allow_writes=True)
    async with connect(server) as session:
        result = await session.call_tool(
            "create_issue",
            {
                "repo": "octocat/hello-world",
                "title": "Sandbox escape in fs server",
                "body": "Steps to reproduce...",
            },
        )
    assert result.structuredContent["number"] == 105
    posted = transport.requests[-1]
    assert posted.method == "POST"
    assert json.loads(posted.content)["title"] == "Sandbox escape in fs server"


async def test_comment_on_issue(transport):
    server = build_server(token="ghp_fake", transport=transport, allow_writes=True)
    async with connect(server) as session:
        result = await session.call_tool(
            "comment_on_issue",
            {"repo": "octocat/hello-world", "number": 101, "body": "Confirmed."},
        )
    assert result.structuredContent["id"] == 90210
    assert transport.requests[-1].url.path.endswith("/issues/101/comments")
