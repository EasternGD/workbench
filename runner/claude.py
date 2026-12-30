"""The agent's command line and what it prints. Read-only tools: no Bash, no editing."""
import json
import re

READ_TOOLS = "Read,Grep,Glob,WebSearch,WebFetch"
RATE_LIMIT = re.compile(r"rate.?limit|\b429\b|usage limit|hit your .{0,20}limit", re.I)


NO_TOOLS = {"mcpServers": {}}
DATABASE = {"mcpServers": {"db": {"type": "http", "url": "http://sqlproxy:8702/mcp"}}}


def build_argv(session_id: str | None = None, model: str | None = None, database: bool = False,
               images: bool = False) -> list[str]:
    argv = [
        "claude", "-p",
        "--output-format", "json",
        "--tools", READ_TOOLS,
        "--allowedTools", READ_TOOLS + (",mcp__db__query" if database else ""),
        "--mcp-config", json.dumps(DATABASE if database else NO_TOOLS),
        "--strict-mcp-config",
        "--permission-mode", "dontAsk",
        "--add-dir", "/repos",
    ]
    if images:
        argv += ["--add-dir", "/images"]
    if session_id:
        argv += ["--resume", session_id]
    if model:
        argv += ["--model", model]
    return argv


def parse_output(stdout: str, stderr: str, code: int) -> dict:
    try:
        data = json.loads(stdout)
        text, is_error = data.get("result") or "", bool(data.get("is_error"))
    except (ValueError, AttributeError):
        data, text, is_error = {}, "", True
    result = {"ok": True, "text": text, "session_id": data.get("session_id"),
              "rate_limited": False, "error": ""}
    if is_error or code != 0:
        error = (text or stderr or stdout or f"exit {code}")[-500:]
        result.update(ok=False, text="", session_id=None, error=error,
                      rate_limited=bool(RATE_LIMIT.search(error)))
    return result
