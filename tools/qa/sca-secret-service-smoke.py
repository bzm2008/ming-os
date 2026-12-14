"""Debian QA: real Secret Service and Unix socket, synthetic device approval."""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import stat
import time

import aiohttp
from aiohttp import web

from ming_sca import DEVICE, MODEL_API, ScaBroker, SecretTool

RUNTIME = Path(os.environ["XDG_RUNTIME_DIR"])
CODE = "fixture-device-only"
USER = "隔离账户"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "测试"}]}
SEARCH = {"query": "离线测试", "topic": "general", "depth": "quick"}


def token(exp):
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"fixture.{payload}.unsigned"


def require(condition, label):
    # Do not include credential bodies in CI errors.
    if not condition:
        raise AssertionError(label)


async def main():
    require(os.getuid() != 0 and RUNTIME == Path("/home/sca-keyring-qa/run"), "not the disposable CI user")
    ring = SecretTool()
    require(await ring.lookup() is None, "the disposable keyring must start empty")
    valid = token(int(time.time()) + 600)
    expired = token(int(time.time()) - 20)
    calls = []

    async def fake(req):
        calls.append((req.method, req.path))
        if req.path == DEVICE and req.method == "POST":
            require(not req.headers.get("Authorization"), "unexpected bearer on device creation")
            return web.json_response(dict(deviceCode=CODE, userCode="QA1234", expiresIn=300,
                                          interval=1, verificationUrl="https://sca-hub.cn/device/authorize"))
        if req.path == f"{DEVICE}/{CODE}" and req.method == "GET":
            require(not req.headers.get("Authorization"), "unexpected bearer on device polling")
            return web.json_response(dict(status="approved", token=valid, user={"username": USER}))
        require(req.headers.get("Authorization") == "Bearer " + valid, "mock upstream received wrong bearer")
        if req.path == MODEL_API + "/chat/completions" and req.method == "POST":
            return web.json_response({"choices": [{"message": {"content": "离线答复"}}]})
        if req.path == "/api/ai-assistant/search" and req.method == "POST":
            return web.json_response({"answer": "离线结果", "results": []})
        raise AssertionError("unexpected mock upstream endpoint")

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fake)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        mock_socket = RUNTIME / "fake-upstream.sock"
        await web.UnixSite(runner, str(mock_socket)).start()
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(mock_socket)),
                                         trust_env=False) as mock_client:
            def upstream(_broker_client, method, path, **kwargs):
                return mock_client.request(method, "http://fixture.invalid" + path, **kwargs)

            @asynccontextmanager
            async def service():
                broker = ScaBroker(RUNTIME, request_upstream=upstream)
                require(isinstance(broker.keyring, SecretTool), "a fake keyring was supplied")
                await broker.start()
                try:
                    require(stat.S_IMODE(broker.path.stat().st_mode) == 0o600, "socket is not private")
                    yield broker.path
                finally:
                    await broker.close()
                    require(not broker.path.exists(), "socket not cleared by shutdown")

            async def local(path, route, *, method="GET", payload=None):
                # Independent connections, as separate local clients would use.
                async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path)),
                                                 trust_env=False) as client:
                    async with client.request(method, "http://local.invalid" + route, json=payload) as res:
                        raw = await res.text()
                        require(valid not in raw and expired not in raw, "credential leaked to a local client")
                        require(res.headers.get("Cache-Control") == "no-store", "response cache policy")
                        return res.status, json.loads(raw)

            async with service() as path:
                require(await local(path, "/account?status=1") == (200, {"loggedIn": False}), "initial status")
                require(not calls, "status unexpectedly contacted the mock upstream")
                code = await local(path, "/login/start", method="POST")
                require(code[0] == 200 and code[1].get("deviceCode") == CODE, "device initiation")
                approved = await local(path, "/login/poll", method="POST", payload={"deviceCode": CODE})
                require(approved == (200, {"status": "approved", "username": USER}), "device approval")
                require(await ring.lookup() == {"token": valid, "username": USER}, "real keyring did not persist login")
                print("SCA_SECRET_SERVICE_LOGIN_OK", flush=True)

            async with service() as path:
                before = len(calls)
                states = [await local(path, "/account?status=1") for _ in range(3)]
                status, value = states[0]
                require(states.count(states[0]) == 3 and status == 200 and value.get("loggedIn")
                        and value.get("username") == USER and set(value) ==
                        {"loggedIn", "username", "sessionRevision"}, "shared read-only status after restart")
                require(len(calls) == before, "status caused an upstream request")
                for route, body, key in (("/search", SEARCH, "answer"), ("/v1/chat/completions", CHAT, "choices"),
                                         ("/v1/chat/completions", CHAT, "choices")):
                    status, result = await local(path, route, method="POST", payload=body)
                    require(status == 200 and bool(result.get(key)), "shared local route "
                            + route + " HTTP " + str(status) + " " + result.get("error", {}).get("code", ""))
                require(len(calls) == before + 3, "the three sample requests did not use the shared broker")
                print("SCA_SECRET_SERVICE_RESTART_AND_SHARED_ROUTES_OK", flush=True)
                await ring.store({"token": expired, "username": USER})
                before = len(calls)
                for route, body in (("/search", SEARCH), ("/v1/chat/completions", CHAT)):
                    status, result = await local(path, route, method="POST", payload=body)
                    require(status == 401 and result.get("error", {}).get("code") == "expired", "expired token not rejected")
                require(len(calls) == before, "expired calls reached upstream")
                require(await local(path, "/logout", method="POST") == (200, {"loggedIn": False}), "logout response")
                require(await ring.lookup() is None, "keyring still has the credential after logout")
                print("SCA_SECRET_SERVICE_EXPIRED_AND_PURGED_OK", flush=True)

            async with service() as path:
                require(await local(path, "/account?status=1") == (200, {"loggedIn": False}), "logout did not survive restart")
                status, result = await local(path, "/v1/chat/completions", method="POST", payload=CHAT)
                require(status == 401 and result.get("error", {}).get("code") == "auth", "logged-out chat was not rejected")
                require(len(calls) == before, "logged-out calls reached upstream")
                print("SCA_SECRET_SERVICE_LOGOUT_RESTART_OK", flush=True)
    finally:
        try:
            if await ring.lookup() is not None:
                await ring.clear()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
