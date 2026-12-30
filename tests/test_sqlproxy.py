"""Needs a throwaway postgres: TEST_DATABASE_URL=postgresql://postgres:...@127.0.0.1:55432/postgres"""
import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest

from sqlproxy.server import run_query

ADMIN = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.skipif(not ADMIN, reason="TEST_DATABASE_URL not set")]
PASSWORD = "ro-secret-pw"


@pytest.fixture(scope="module")
def url():
    info = psycopg.conninfo.conninfo_to_dict(ADMIN)
    sql = (Path(__file__).parent.parent / "deploy" / "readonly_role.sql").read_text()
    sql = sql.replace(":'password'", f"'{PASSWORD}'").replace(':"dbname"', f'"{info["dbname"]}"')
    with psycopg.connect(ADMIN, autocommit=True) as db:
        db.execute("DROP TABLE IF EXISTS fills")
        if db.execute("SELECT 1 FROM pg_roles WHERE rolname='workbench_ro'").fetchone():
            db.execute("DROP OWNED BY workbench_ro; DROP ROLE workbench_ro")
        db.execute("CREATE TABLE fills (id int, traded date, px numeric)")
        db.execute("INSERT INTO fills VALUES (1, '2026-12-25', 10.5)")
        lines = [l for l in sql.splitlines() if not l.startswith("--")]
        db.execute("\n".join(lines))
        db.execute("DROP SCHEMA IF EXISTS mine CASCADE; DROP SCHEMA IF EXISTS theirs CASCADE;"
                   "CREATE SCHEMA mine; CREATE SCHEMA theirs;"
                   "CREATE TABLE mine.old (id int); CREATE TABLE theirs.old (id int)")
        more = (Path(__file__).parent.parent / "deploy" / "readonly_schema.sql").read_text()
        db.execute(more.replace(':"schema"', "mine").replace(':"owner"', "CURRENT_USER"))
        db.execute("CREATE TABLE mine.new (id int)")
    return f"postgresql://workbench_ro:{PASSWORD}@{info['host']}:{info['port']}/{info['dbname']}"


def rows():
    with psycopg.connect(ADMIN) as db:
        return db.execute("SELECT count(*) FROM fills").fetchone()[0]


def test_select_serializes_values(url):
    out = run_query(url, "SELECT id, traded, px FROM fills")
    assert out == {"columns": ["id", "traded", "px"], "rows": [[1, "2026-12-25", "10.5"]], "truncated": False}


@pytest.mark.parametrize("sql", [
    "INSERT INTO fills VALUES (2, now(), 1)",
    "UPDATE fills SET px = 0",
    "DROP TABLE fills",
    "WITH d AS (DELETE FROM fills RETURNING *) SELECT * FROM d",
])
def test_write_refused(url, sql):
    assert "error" in run_query(url, sql)
    assert rows() == 1


def test_cannot_unset_readonly(url):
    out = run_query(url, "SET default_transaction_read_only=off; INSERT INTO fills VALUES (2, now(), 1)")
    assert "error" in out and rows() == 1


def test_role_alone_refuses_writes(url):
    # even a client that turns read-only off has no write grant
    with psycopg.connect(url, autocommit=True) as db:
        db.execute("SET default_transaction_read_only=off")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("INSERT INTO fills VALUES (2, now(), 1)")


def test_only_the_listed_schemas_can_be_read(url):
    assert run_query(url, "SELECT * FROM mine.old")["rows"] == []
    assert run_query(url, "SELECT * FROM mine.new")["rows"] == []  # added after the grant
    assert "error" in run_query(url, "SELECT * FROM theirs.old")
    assert "error" in run_query(url, "INSERT INTO mine.old VALUES (1)")


def test_truncate(url):
    out = run_query(url, "SELECT generate_series(1, 600)")
    assert len(out["rows"]) == 500 and out["truncated"]


def test_error_hides_password(url):
    out = run_query(url.replace("/postgres", f"/no_such_{PASSWORD}"), "SELECT 1")
    assert "error" in out and PASSWORD not in out["error"]


def test_mcp_endpoint(url):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "DATABASE_URL": url, "PORT": str(port), "BIND": "127.0.0.1"}
    proc = subprocess.Popen([sys.executable, "-m", "sqlproxy.server"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def call():
        async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = [t.name for t in (await session.list_tools()).tools]
                result = await session.call_tool("query", {"sql": "SELECT 7 AS n"})
                return tools, result.content[0].text

    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.1).close()
                break
            except OSError:
                time.sleep(0.1)
        tools, text = asyncio.run(call())
    finally:
        proc.terminate()
        proc.wait()
    assert tools == ["query"] and '"n"' in text and "7" in text
