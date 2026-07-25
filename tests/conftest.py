"""Shared fixtures: a sandbox directory and the three servers wired in-process."""

from __future__ import annotations

import pytest

from mcpsuite.client.hub import InProcessServerSpec
from mcpsuite.servers import fs_server, github_server, sqlite_server
from mcpsuite.servers.demo_data import seed_demo_database

from .github_fixtures import mock_transport


@pytest.fixture()
def sandbox_root(tmp_path):
    root = tmp_path / "workspace"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "runbook.md").write_text("# Runbook\nrestart the thing\n")
    return root


@pytest.fixture()
def demo_db(tmp_path):
    return seed_demo_database(tmp_path / "demo.db")


@pytest.fixture()
def specs(demo_db, sandbox_root):
    """The three servers, in-process: real protocol, no subprocess spawn."""
    return [
        InProcessServerSpec("sqlite", sqlite_server.build_server(demo_db)),
        InProcessServerSpec(
            "github", github_server.build_server(transport=mock_transport())
        ),
        InProcessServerSpec("filesystem", fs_server.build_server(sandbox_root)),
    ]
