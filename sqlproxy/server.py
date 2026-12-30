"""MCP server with one tool, query(sql). Holds the database password so the agent never does."""
import os
from datetime import date, datetime, time
from decimal import Decimal

import psycopg
from mcp.server.fastmcp import FastMCP

MAX_ROWS = 500
OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=30000"


def _plain(value):
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (Decimal, date, datetime, time)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return str(value)


def run_query(url: str, sql: str) -> dict:
    try:
        db = psycopg.connect(url, options=OPTIONS, connect_timeout=10)
    except psycopg.Error as exc:
        # connection errors can quote parts of the URL, password included: never pass them on
        print("connection failed:", type(exc).__name__, flush=True)
        return {"error": "連不上資料庫，請使用者檢查 sqlproxy 的 DATABASE_URL"}
    try:
        with db:
            # server-side cursor: one statement only, and large results stay in the database
            with db.cursor(name="q") as cur:
                cur.execute(sql)
                rows = cur.fetchmany(MAX_ROWS + 1)
                columns = [c.name for c in cur.description]
            db.rollback()
        return {
            "columns": columns,
            "rows": [[_plain(v) for v in row] for row in rows[:MAX_ROWS]],
            "truncated": len(rows) > MAX_ROWS,
        }
    except psycopg.Error as exc:
        return {"error": str(exc).strip()[:500]}


def make_server(url: str, host: str = "127.0.0.1", port: int = 8702) -> FastMCP:
    server = FastMCP("db", host=host, port=port, stateless_http=True)

    @server.tool()
    def query(sql: str) -> dict:
        """Run one read-only SELECT against the database. At most 500 rows.
        Use information_schema to discover tables and columns."""
        return run_query(url, sql)

    return server


if __name__ == "__main__":
    make_server(
        os.environ["DATABASE_URL"],
        host=os.environ.get("BIND", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8702")),
    ).run(transport="streamable-http")
