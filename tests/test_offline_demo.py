"""Phase 6: the offline demo is part of the test suite, not just a script."""

from __future__ import annotations

import sqlite3

from examples.offline_demo import run_demo


async def test_demo_runs_end_to_end(tmp_path, capsys):
    hub, run = await run_demo(tmp_path)

    # All three servers completed the handshake.
    assert set(hub.handshakes) == {"sqlite", "github", "filesystem"}
    assert hub.failures == {}

    # The scripted plan is nine tool calls, two of which must be refused.
    assert len(run.invocations) == 9
    refused = [call for call in run.invocations if not call.ok]
    assert [call.name for call in refused] == ["sqlite__query", "filesystem__read_file"]
    assert "read-only" in refused[0].text
    assert "escapes the sandbox" in refused[1].text
    assert run.hit_iteration_cap is False


async def test_demo_leaves_the_database_untouched(tmp_path):
    await run_demo(tmp_path)

    conn = sqlite3.connect(tmp_path / "shop.db")
    pending = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE status = 'pending'"
    ).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    conn.close()

    # The model asked to DELETE these; the server refused.
    assert pending == 2
    assert total == 7


async def test_demo_writes_only_inside_the_sandbox(tmp_path):
    await run_demo(tmp_path)

    report = tmp_path / "workspace" / "reports" / "pending-orders.md"
    assert report.exists()
    assert "acme/orders-service#412" in report.read_text()

    # The attempted /etc/passwd read produced nothing outside the sandbox.
    assert not (tmp_path / "etc").exists()
    written = {p.name for p in tmp_path.rglob("*") if p.is_file()}
    assert written == {"shop.db", "runbook.md", "worker.yaml", "pending-orders.md"}


async def test_demo_output_shows_the_protocol_phases(tmp_path, capsys):
    await run_demo(tmp_path)
    out = capsys.readouterr().out

    assert "HANDSHAKE" in out
    assert "DISCOVERY" in out
    assert "16 tools" in out
    assert "schema://table/{table}" in out
    assert "refused by the servers: 2" in out
