"""Forward model calls to the Anthropic API, adding the real token. Nothing else gets through.

The agent container only ever holds a dummy token. Headers are never logged.
"""
import json
import os
import time
from pathlib import Path

import aiohttp
from aiohttp import web

UPSTREAM = "https://api.anthropic.com"
ALLOWED = ("/v1/messages", "/v1/messages/count_tokens")
HOP_BY_HOP = {"host", "connection", "keep-alive", "transfer-encoding", "content-length", "upgrade"}
LIMITS = "anthropic-ratelimit-unified-"


SESSION = web.AppKey("session", aiohttp.ClientSession)


def make_app(token: str = "", upstream: str = UPSTREAM, state: Path | None = None) -> web.Application:
    """state: where runner/accounts.py says which account is in use, and is told how much of it is left.

    token: used until an account is chosen there."""
    base = upstream.rstrip("/")

    def account() -> tuple[str, str]:
        try:
            now = json.loads((state / "current.json").read_text())
            return now["id"], now["token"]
        except (OSError, TypeError, ValueError, KeyError):
            return "", token

    def keep_limits(id: str, headers) -> None:
        if state and id and (said := {k.lower().removeprefix(LIMITS): v for k, v in headers.items() if k.lower().startswith(LIMITS)}):
            try:
                new = state / f"limits-{id}.new"
                new.write_text(json.dumps(said | {"at": time.time()}))
                new.replace(state / f"limits-{id}.json")
            except OSError:
                pass  # only for show

    async def forward(request: web.Request) -> web.StreamResponse:
        id, real = account()  # each time anew: another one may have been chosen
        if not real:
            return web.json_response({"error": {"type": "authentication_error", "message": "no account chosen"}}, status=401)
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in HOP_BY_HOP | {"authorization", "x-api-key"}
        }
        query = f"?{request.rel_url.raw_query_string}" if request.query_string else ""
        headers["Authorization"] = f"Bearer {real}"
        async with request.app[SESSION].request(
            request.method,
            base + request.match_info.route.resource.canonical + query,
            headers=headers,
            data=await request.read(),
            allow_redirects=False,
        ) as upstream_resp:
            keep_limits(id, upstream_resp.headers)
            resp = web.StreamResponse(status=upstream_resp.status)
            for k, v in upstream_resp.headers.items():
                if k.lower() not in HOP_BY_HOP:
                    resp.headers[k] = v
            await resp.prepare(request)
            async for chunk in upstream_resp.content.iter_any():
                await resp.write(chunk)
            await resp.write_eof()
            return resp

    async def session(app: web.Application):
        # auto_decompress off: the body and its Content-Encoding pass through untouched
        app[SESSION] = aiohttp.ClientSession(
            auto_decompress=False, timeout=aiohttp.ClientTimeout(total=600)
        )
        yield
        await app[SESSION].close()

    app = web.Application(client_max_size=32 * 1024**2)
    app.cleanup_ctx.append(session)
    for path in ALLOWED:
        app.router.add_post(path, forward)
    return app


if __name__ == "__main__":
    web.run_app(
        make_app(os.environ.get("REAL_TOKEN", "").strip(), state=Path(os.environ.get("STATE", "/state"))),
        host=os.environ.get("BIND", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8701")),
        access_log=None,
    )
