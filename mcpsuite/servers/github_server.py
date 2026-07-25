"""GitHub MCP server: issues and pull requests over the REST API.

Two deliberate choices shape this server:

* **Responses are trimmed.** GitHub issue/PR payloads are ~100 fields each; handing
  them to a model raw burns thousands of tokens per call for information it will
  not use. Every response here is projected down to a summary shape.
* **Writes are opt-in.** `create_issue` and `comment_on_issue` are only *registered*
  when the server is started with `--allow-writes`. A tool that is not registered
  cannot be discovered, so a read-only deployment gives the model no write surface
  to talk itself into.

The HTTP transport is injectable so the whole tool surface can be tested offline
against fixtures (`httpx.MockTransport`) with no token and no network.
"""

from __future__ import annotations

import argparse
import os
from typing import Any, Iterable

import httpx
from mcp.server.fastmcp import FastMCP

GITHUB_API = "https://api.github.com"
API_VERSION = "2022-11-28"
MAX_LIMIT = 100
PATCH_CHAR_LIMIT = 2000


class GitHubError(ValueError):
    """A GitHub API call failed in a way the model should see and react to."""


def _parse_repo(repo: str) -> tuple[str, str]:
    parts = [p for p in repo.strip().strip("/").split("/") if p]
    if len(parts) != 2:
        raise GitHubError(f"repo must be in 'owner/name' form, got {repo!r}")
    return parts[0], parts[1]


def _clamp(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _user(node: dict[str, Any] | None) -> str | None:
    return (node or {}).get("login")


def _issue_summary(issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "number": issue.get("number"),
        "title": issue.get("title"),
        "state": issue.get("state"),
        "author": _user(issue.get("user")),
        "labels": [lbl.get("name") for lbl in issue.get("labels") or []],
        "assignees": [_user(a) for a in issue.get("assignees") or []],
        "comments": issue.get("comments"),
        "created_at": issue.get("created_at"),
        "updated_at": issue.get("updated_at"),
        "closed_at": issue.get("closed_at"),
        "url": issue.get("html_url"),
    }


def _pr_summary(pr: dict[str, Any]) -> dict[str, Any]:
    summary = _issue_summary(pr)
    summary.update(
        {
            "draft": pr.get("draft"),
            "merged": pr.get("merged", pr.get("merged_at") is not None),
            "mergeable": pr.get("mergeable"),
            "base": (pr.get("base") or {}).get("ref"),
            "head": (pr.get("head") or {}).get("ref"),
            "additions": pr.get("additions"),
            "deletions": pr.get("deletions"),
            "changed_files": pr.get("changed_files"),
        }
    )
    return summary


def _truncate_patch(patch: str | None) -> tuple[str | None, bool]:
    if patch is None:
        return None, False
    if len(patch) <= PATCH_CHAR_LIMIT:
        return patch, False
    return patch[:PATCH_CHAR_LIMIT], True


def _is_pull_request(issue: dict[str, Any]) -> bool:
    # The /issues endpoint returns PRs too; only PRs carry this key.
    return "pull_request" in issue


class GitHubClient:
    """Thin async wrapper over the GitHub REST API with pagination and error mapping."""

    def __init__(
        self,
        *,
        token: str | None = None,
        base_url: str = GITHUB_API,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "mcpsuite-github-server",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.authenticated = bool(token)
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
        )
        self.last_rate_limit: dict[str, Any] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    def _record_rate_limit(self, response: httpx.Response) -> None:
        remaining = response.headers.get("x-ratelimit-remaining")
        if remaining is None:
            return
        self.last_rate_limit = {
            "remaining": int(remaining),
            "limit": int(response.headers.get("x-ratelimit-limit", 0)),
            "resets_at": response.headers.get("x-ratelimit-reset"),
        }

    def _raise_for_status(self, response: httpx.Response, what: str) -> None:
        if response.status_code < 400:
            return
        try:
            detail = response.json().get("message", response.text)
        except Exception:  # noqa: BLE001 - body may not be JSON
            detail = response.text
        code = response.status_code
        if code == 401:
            raise GitHubError(
                f"GitHub rejected the credentials (401) fetching {what}. "
                "Set GITHUB_TOKEN to a valid token."
            )
        if code == 403 and self.last_rate_limit.get("remaining") == 0:
            raise GitHubError(
                f"GitHub rate limit exhausted fetching {what}; resets at "
                f"{self.last_rate_limit.get('resets_at')} (epoch seconds)."
                + ("" if self.authenticated else " Unauthenticated limit is 60/hour.")
            )
        if code == 404:
            raise GitHubError(
                f"not found: {what}. Check the repo name, the number, and whether "
                "the token can see private repositories."
            )
        raise GitHubError(f"GitHub API error {code} fetching {what}: {detail}")

    async def get(self, path: str, what: str, **params: Any) -> Any:
        response = await self._http.get(path, params=_drop_none(params))
        self._record_rate_limit(response)
        self._raise_for_status(response, what)
        return response.json()

    async def post(self, path: str, what: str, payload: dict[str, Any]) -> Any:
        response = await self._http.post(path, json=_drop_none(payload))
        self._record_rate_limit(response)
        self._raise_for_status(response, what)
        return response.json()

    async def paginate(
        self, path: str, what: str, *, limit: int, **params: Any
    ) -> list[dict[str, Any]]:
        """Collect up to `limit` items, following `Link: rel="next"` headers."""
        collected: list[dict[str, Any]] = []
        query = _drop_none({**params, "per_page": min(limit, MAX_LIMIT)})
        url: str | None = path

        while url and len(collected) < limit:
            response = await self._http.get(url, params=query if url == path else None)
            self._record_rate_limit(response)
            self._raise_for_status(response, what)
            page = response.json()
            if isinstance(page, dict):  # search endpoints wrap items
                page = page.get("items", [])
            if not page:
                break
            collected.extend(page)
            url = _next_link(response.headers.get("link"))

        return collected[:limit]


def _drop_none(mapping: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in mapping.items() if v is not None}


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        section = part.split(";")
        if len(section) < 2:
            continue
        if 'rel="next"' in section[1].replace(" ", "").replace("'", '"'):
            return section[0].strip().strip("<>")
    return None


def build_server(
    *,
    token: str | None = None,
    base_url: str = GITHUB_API,
    transport: httpx.AsyncBaseTransport | None = None,
    allow_writes: bool = False,
    name: str = "github",
) -> FastMCP:
    """Build the GitHub MCP server.

    Args:
        token: GitHub token; without one the server works but is limited to public
            data and 60 requests/hour.
        base_url: API root (override for GitHub Enterprise).
        transport: httpx transport override — used by tests to serve fixtures.
        allow_writes: register `create_issue` / `comment_on_issue`.
    """
    gh = GitHubClient(token=token, base_url=base_url, transport=transport)

    server = FastMCP(
        name,
        instructions=(
            "GitHub issues and pull requests. Every tool takes `repo` as "
            "'owner/name'. Responses are trimmed summaries; call get_issue or "
            "get_pull_request for the full body of one item."
            + ("" if allow_writes else " This server is read-only.")
        ),
    )

    # ------------------------------------------------------------- resources

    @server.resource(
        "github://{owner}/{repo}",
        name="repository overview",
        description="Description, default branch, open issue count and topics.",
        mime_type="application/json",
    )
    async def repository_overview(owner: str, repo: str) -> dict[str, Any]:
        data = await gh.get(f"/repos/{owner}/{repo}", f"repo {owner}/{repo}")
        return {
            "full_name": data.get("full_name"),
            "description": data.get("description"),
            "default_branch": data.get("default_branch"),
            "open_issues_count": data.get("open_issues_count"),
            "language": data.get("language"),
            "topics": data.get("topics") or [],
            "archived": data.get("archived"),
            "url": data.get("html_url"),
        }

    # ----------------------------------------------------------- read tools

    @server.tool()
    async def list_issues(
        repo: str,
        state: str = "open",
        labels: list[str] | None = None,
        assignee: str | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """List issues in a repository (pull requests are filtered out).

        Args:
            repo: Repository as 'owner/name'.
            state: 'open', 'closed' or 'all'.
            labels: Only issues carrying all of these labels.
            assignee: Filter to one assignee's login ('none' for unassigned).
            limit: Maximum issues to return (1-100).
        """
        owner, repo_name = _parse_repo(repo)
        items = await gh.paginate(
            f"/repos/{owner}/{repo_name}/issues",
            f"issues for {repo}",
            limit=_clamp(limit),
            state=state,
            labels=",".join(labels) if labels else None,
            assignee=assignee,
        )
        issues = [_issue_summary(i) for i in items if not _is_pull_request(i)]
        return {
            "repo": f"{owner}/{repo_name}",
            "state": state,
            "count": len(issues),
            "issues": issues,
            "rate_limit": gh.last_rate_limit,
        }

    @server.tool()
    async def get_issue(repo: str, number: int) -> dict[str, Any]:
        """Fetch one issue including its body text.

        Args:
            repo: Repository as 'owner/name'.
            number: Issue number.
        """
        owner, repo_name = _parse_repo(repo)
        data = await gh.get(
            f"/repos/{owner}/{repo_name}/issues/{number}",
            f"issue {repo}#{number}",
        )
        summary = _issue_summary(data)
        summary["body"] = data.get("body")
        summary["is_pull_request"] = _is_pull_request(data)
        return summary

    @server.tool()
    async def list_pull_requests(
        repo: str,
        state: str = "open",
        base: str | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        """List pull requests in a repository.

        Args:
            repo: Repository as 'owner/name'.
            state: 'open', 'closed' or 'all'.
            base: Only PRs targeting this base branch.
            limit: Maximum PRs to return (1-100).
        """
        owner, repo_name = _parse_repo(repo)
        items = await gh.paginate(
            f"/repos/{owner}/{repo_name}/pulls",
            f"pull requests for {repo}",
            limit=_clamp(limit),
            state=state,
            base=base,
        )
        return {
            "repo": f"{owner}/{repo_name}",
            "state": state,
            "count": len(items),
            "pull_requests": [_pr_summary(pr) for pr in items],
            "rate_limit": gh.last_rate_limit,
        }

    @server.tool()
    async def get_pull_request(repo: str, number: int) -> dict[str, Any]:
        """Fetch one pull request including body, merge state and diff size.

        Args:
            repo: Repository as 'owner/name'.
            number: Pull request number.
        """
        owner, repo_name = _parse_repo(repo)
        data = await gh.get(
            f"/repos/{owner}/{repo_name}/pulls/{number}",
            f"pull request {repo}#{number}",
        )
        summary = _pr_summary(data)
        summary["body"] = data.get("body")
        return summary

    @server.tool()
    async def get_pull_request_files(
        repo: str, number: int, limit: int = 50, include_patch: bool = True
    ) -> dict[str, Any]:
        """List the files a pull request touches, optionally with their diffs.

        Args:
            repo: Repository as 'owner/name'.
            number: Pull request number.
            limit: Maximum files to return (1-100).
            include_patch: Include the unified diff per file (truncated at 2000 chars).
        """
        owner, repo_name = _parse_repo(repo)
        items = await gh.paginate(
            f"/repos/{owner}/{repo_name}/pulls/{number}/files",
            f"files for {repo}#{number}",
            limit=_clamp(limit),
        )
        files = []
        for item in items:
            entry = {
                "filename": item.get("filename"),
                "status": item.get("status"),
                "additions": item.get("additions"),
                "deletions": item.get("deletions"),
            }
            if include_patch:
                patch, truncated = _truncate_patch(item.get("patch"))
                entry["patch"] = patch
                entry["patch_truncated"] = truncated
            files.append(entry)
        return {"repo": f"{owner}/{repo_name}", "number": number, "files": files}

    @server.tool()
    async def search_issues(query: str, limit: int = 20) -> dict[str, Any]:
        """Search issues and PRs with GitHub's search syntax.

        Example query: 'repo:owner/name is:issue is:open label:bug sort:updated'.

        Args:
            query: A GitHub issue-search query string.
            limit: Maximum results (1-100).
        """
        items = await gh.paginate(
            "/search/issues",
            f"search {query!r}",
            limit=_clamp(limit),
            q=query,
        )
        return {
            "query": query,
            "count": len(items),
            "results": [
                {
                    **_issue_summary(item),
                    "repository": (item.get("repository_url") or "").split("/repos/")[
                        -1
                    ],
                    "is_pull_request": _is_pull_request(item),
                }
                for item in items
            ],
        }

    @server.tool()
    async def rate_limit() -> dict[str, Any]:
        """Report the remaining GitHub API quota for the current credentials."""
        data = await gh.get("/rate_limit", "rate limit")
        core = (data.get("resources") or {}).get("core", data.get("rate", {}))
        return {"authenticated": gh.authenticated, "core": core}

    # ---------------------------------------------------------- write tools

    if allow_writes:

        @server.tool()
        async def create_issue(
            repo: str,
            title: str,
            body: str | None = None,
            labels: list[str] | None = None,
        ) -> dict[str, Any]:
            """Open a new issue.

            Args:
                repo: Repository as 'owner/name'.
                title: Issue title.
                body: Markdown body.
                labels: Labels to apply.
            """
            owner, repo_name = _parse_repo(repo)
            data = await gh.post(
                f"/repos/{owner}/{repo_name}/issues",
                f"new issue in {repo}",
                {"title": title, "body": body, "labels": labels},
            )
            return _issue_summary(data)

        @server.tool()
        async def comment_on_issue(repo: str, number: int, body: str) -> dict[str, Any]:
            """Add a comment to an issue or pull request.

            Args:
                repo: Repository as 'owner/name'.
                number: Issue or PR number.
                body: Markdown comment body.
            """
            owner, repo_name = _parse_repo(repo)
            data = await gh.post(
                f"/repos/{owner}/{repo_name}/issues/{number}/comments",
                f"comment on {repo}#{number}",
                {"body": body},
            )
            return {
                "id": data.get("id"),
                "author": _user(data.get("user")),
                "created_at": data.get("created_at"),
                "url": data.get("html_url"),
            }

    server.github_client = gh  # type: ignore[attr-defined]
    return server


def tool_names(server: FastMCP) -> Iterable[str]:  # pragma: no cover - debug helper
    return (tool.name for tool in server._tool_manager.list_tools())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="GitHub issues/PRs MCP server")
    parser.add_argument(
        "--token",
        default=os.environ.get("GITHUB_TOKEN"),
        help="GitHub token (defaults to $GITHUB_TOKEN)",
    )
    parser.add_argument("--base-url", default=GITHUB_API)
    parser.add_argument(
        "--allow-writes",
        action="store_true",
        help="register create_issue and comment_on_issue",
    )
    parser.add_argument("--name", default="github")
    args = parser.parse_args(argv)

    server = build_server(
        token=args.token,
        base_url=args.base_url,
        allow_writes=args.allow_writes,
        name=args.name,
    )
    server.run("stdio")


if __name__ == "__main__":
    main()
