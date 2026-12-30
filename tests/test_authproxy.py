import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from authproxy.server import make_app


def exercise(path, method="POST", upstream_status=200):
    """Run one request through the proxy against a fake upstream."""
    seen = []

    async def upstream(request):
        seen.append(dict(request.headers))
        return web.Response(status=upstream_status, text="upstream body")

    async def run():
        fake = web.Application()
        fake.router.add_route("*", "/{tail:.*}", upstream)
        async with TestServer(fake) as server:
            app = make_app(token="real", upstream=str(server.make_url("")))
            async with TestClient(TestServer(app)) as client:
                resp = await client.request(
                    method, path, headers={"Authorization": "Bearer dummy"}, data=b"{}"
                )
                return resp.status, dict(resp.headers), await resp.text()

    return asyncio.run(run()), seen


def test_replaces_authorization():
    (status, _, body), seen = exercise("/v1/messages")
    assert status == 200 and body == "upstream body"
    assert seen[0]["Authorization"] == "Bearer real"


def test_the_account_chosen_last_is_used_and_what_is_left_of_it_is_kept(tmp_path):
    seen = []

    async def upstream(request):
        seen.append(request.headers["Authorization"])
        return web.Response(headers={"anthropic-ratelimit-unified-7d-utilization": "0.5", "x-other": "1"})

    async def run():
        fake = web.Application()
        fake.router.add_route("*", "/{tail:.*}", upstream)
        async with TestServer(fake) as server:
            async with TestClient(TestServer(make_app("", str(server.make_url("")), tmp_path))) as client:
                assert (await client.post("/v1/messages")).status == 401  # nothing chosen, nothing sent
                for id in ("a", "b"):
                    (tmp_path / "current.json").write_text(json.dumps({"id": id, "token": f"token-{id}"}))
                    assert (await client.post("/v1/messages")).status == 200

    asyncio.run(run())
    assert seen == ["Bearer token-a", "Bearer token-b"]
    kept = json.loads((tmp_path / "limits-b.json").read_text())
    assert kept.pop("at") and kept == {"7d-utilization": "0.5"}


def test_rejects_other_paths():
    (status, _, _), seen = exercise("/admin", method="GET")
    assert status == 404
    assert seen == []


def test_token_never_in_response():
    (status, headers, body), _ = exercise("/v1/messages", upstream_status=500)
    assert status == 500
    assert "real" not in body
    assert "real" not in str(headers)
