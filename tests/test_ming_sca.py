import asyncio
import base64
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "system/ming-ai"))
try:
    from ming_sca import DEVICE, MODEL_API, BrokerError, ScaBroker, ScaService, public_models, public_search
finally:
    sys.path.pop(0)

CODE = "fixture-device-code"
FIRST = 'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n'.encode()
TOOL = {"id": "call_1", "type": "function", "function": {"name": "work", "arguments": "{}"}}
TOOLS = ("data: " + json.dumps({"choices": [{"index": 0, "delta": {
    "tool_calls": [{"index": 0, **TOOL}],
}, "finish_reason": "tool_calls"}]}) + "\n\n").encode()


def token(expiry):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": expiry}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{claims}.fixture-signature"


def test_public_models_preserves_billing_metadata_without_private_fields():
    value = {"data": [{
        "id": "glm-5.3", "display_name": "GLM 5.3", "available": True,
        "context_tokens": 131072, "currency": "CNY",
        "billing_mode": "credit", "billing_unit": "per_1m_tokens",
        "price_basis": "per 1M tokens", "requires_tier": None,
        "input_price": 0.004, "output_price": 0.016, "call_price": None,
        "payg_input_per_1m": 0.004, "payg_output_per_1m": 0.016,
        "last_error": "temporarily unavailable", "secret": "drop",
    }]}
    assert public_models(value) == [{
        "id": "glm-5.3", "name": "GLM 5.3", "available": True,
        "contextTokens": 131072, "currency": "CNY",
        "billingMode": "credit", "billingUnit": "per_1m_tokens",
        "priceBasis": "per 1M tokens", "paygInputPer1m": 0.004,
        "paygOutputPer1m": 0.016, "inputPrice": 0.004, "outputPrice": 0.016,
    }]


def test_public_models_rejects_invalid_direct_prices_and_private_fields():
    value = {"data": [{
        "id": "glm-5.3", "input_price": True, "output_price": float("inf"),
        "call_price": -1, "last_error": "line\nwith control", "secret": "drop",
    }]}
    assert public_models(value) == [{"id": "glm-5.3", "name": "glm-5.3"}]


class Keyring:
    entry = None

    async def lookup(self):
        return self.entry

    async def store(self, entry):
        self.entry = entry

    async def clear(self):
        self.entry = None


@asynccontextmanager
async def fixture(upstream_handler):
    upstream = web.ServerRunner(web.Server(upstream_handler, handler_cancellation=True), access_log=None)
    await upstream.setup()
    server = web.TCPSite(upstream, "127.0.0.1", 0)
    await server.start()
    try:
        origin = "http://127.0.0.1:%d" % upstream.addresses[0][1]
        with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
            keyring = Keyring()
            broker = ScaBroker(runtime, keyring=keyring, request_upstream=lambda client, method, path, **options:
                               client.request(method, origin + path, **options))
            await broker.start()
            try:
                assert stat.S_IMODE(broker.path.parent.stat().st_mode) == 0o700
                assert stat.S_IMODE(broker.path.stat().st_mode) == 0o600
                assert broker.path.stat().st_uid == os.getuid()
                async with aiohttp.ClientSession(
                    connector=aiohttp.UnixConnector(path=str(broker.path)),
                    base_url="http://localhost",
                ) as client:
                    yield broker, client, keyring
            finally:
                await broker.close()
                assert not broker.path.exists()
    finally:
        await upstream.cleanup()


async def document(client, method, path, **kwargs):
    async with client.request(method, path, **kwargs) as response:
        return response.status, await response.json()


def test_fast_search_accepts_sources_without_a_summary():
    request = {"topic": "news", "depth": "fast"}
    source = {"title": "News", "url": "https://news.example.test/story", "content": "Article"}
    for answer in ("", "  \n", None):
        result = public_search({"answer": answer, "results": [source]}, request)
        assert "answer" not in result and result["results"][0]["url"] == source["url"]
    for answer in (False, [], " " * 20001, "\x00"):
        with pytest.raises(BrokerError):
            public_search({"answer": answer, "results": [source]}, request)


def test_search_uses_keyring_session_and_projects_only_public_source_fields(caplog):
    async def run():
        account_token = token(time.time() + 3600)
        requests = []
        request_body = {"query": "AI news", "topic": "news", "depth": "deep"}
        source = {"title": "Fixture article", "url": "https://news.example.test/story",
                  "content": "A recent development.", "published": "2026-11-28T08:00:00Z", "score": 0.93,
                  "accountToken": account_token, "private": "omit"}

        async def upstream(req):
            requests.append((req.method, req.path))
            assert req.method == "POST"
            assert req.path == "/api/ai-assistant/search"
            assert req.headers["Authorization"] == f"Bearer {account_token}"
            assert await req.json() == request_body
            return web.json_response({"answer": "A useful summary.", "results": [source],
                                      "topic": "news", "depth": "deep", "accountToken": account_token})

        async with fixture(upstream) as (_broker, client, keyring):
            status, unauthenticated = await document(client, "POST", "/search", json=request_body)
            assert status == 401 and unauthenticated["error"]["code"] == "auth"
            assert requests == []
            keyring.entry = {"token": account_token, "username": "fixture"}
            async with client.post("/search", json=request_body) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                result = await response.json()
            assert result == {"answer": "A useful summary.", "topic": "news", "depth": "deep",
                              "results": [{key: source[key] for key in ("title", "url", "content", "published", "score")}]}
            assert account_token not in json.dumps(result)
            assert requests == [("POST", "/api/ai-assistant/search")]
        assert account_token not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("body", [
    {},
    {"query": "  ", "topic": "news", "depth": "deep"},
    {"query": "x" * 2001, "topic": "news", "depth": "deep"},
    {"query": "recent news", "topic": "", "depth": "deep"},
    {"query": "recent news", "topic": "news", "depth": "d\neep"},
    {"query": "recent news", "topic": "news", "depth": "deep", "token": "private"},
])
def test_search_rejects_invalid_requests_before_upstream(body):
    async def run():
        async def unused(_req):
            raise AssertionError("invalid search request reached upstream")

        async with fixture(unused) as (_broker, client, keyring):
            keyring.entry = {"token": token(time.time() + 3600)}
            status, result = await document(client, "POST", "/search", json=body)
            assert status == 400
            assert result["error"]["code"] == "bad_request"

    asyncio.run(run())


@pytest.mark.parametrize(("upstream_status", "expected_code"), [(401, "expired"), (402, "search_balance_empty"), (429, "quota")])
def test_search_reports_upstream_auth_and_quota_errors_without_credentials(upstream_status, expected_code, caplog):
    async def run():
        account_token = token(time.time() + 3600)

        async def upstream(req):
            assert req.headers["Authorization"] == f"Bearer {account_token}"
            return web.json_response({"error": account_token}, status=upstream_status)

        async with fixture(upstream) as (_broker, client, keyring):
            keyring.entry = {"token": account_token}
            status, result = await document(client, "POST", "/search",
                                            json={"query": "AI news", "topic": "news", "depth": "deep"})
            assert status == upstream_status
            assert result["error"]["code"] == expected_code
            assert account_token not in json.dumps(result)
        assert account_token not in caplog.text

    asyncio.run(run())


def test_search_rejects_malformed_upstream_results():
    async def run():
        async def upstream(_req):
            return web.json_response({"results": [{"title": "Unsafe", "url": "javascript:alert(1)",
                                                   "content": "fixture", "published": None, "score": 1}],
                                      "topic": "news", "depth": "deep"})

        async with fixture(upstream) as (_broker, client, keyring):
            keyring.entry = {"token": token(time.time() + 3600)}
            status, result = await document(client, "POST", "/search",
                                            json={"query": "AI news", "topic": "news", "depth": "deep"})
            assert status == 502
            assert result["error"]["code"] == "server"

    asyncio.run(run())


def test_speech_transcription_uses_the_keyring_session():
    async def run():
        account_token = token(time.time() + 3600)
        audio = b"isolated audio fixture"

        async def upstream(req):
            assert req.path == "/api/ming-agent/auth/speech/transcribe"
            assert req.headers["Authorization"] == f"Bearer {account_token}"
            assert req.content_type == "audio/webm"
            assert await req.read() == audio
            return web.json_response({"text": " 语音测试 ", "model": "XingChenAGI/XingChenGSR-V1.0",
                                      "private": account_token})

        async with fixture(upstream) as (_broker, client, keyring):
            params = {"data": audio, "headers": {"Content-Type": "audio/webm;codecs=opus"}}
            assert (await document(client, "POST", "/speech/transcribe", **params))[0] == 401
            keyring.entry = {"token": account_token, "username": "fixture"}
            status, result = await document(client, "POST", "/speech/transcribe", **params)
            assert status == 200
            assert result == {"text": "语音测试", "model": "XingChenAGI/XingChenGSR-V1.0"}
            assert (await document(client, "POST", "/speech/transcribe", data=audio))[0] == 415

    asyncio.run(run())


@pytest.mark.parametrize("role, local_path", [("relay", "/im/session"), ("connect", "/im/connect-session")])
def test_im_session_exchanges_keyring_login_for_short_lived_ticket(caplog, role, local_path):
    async def run():
        account_token = token(time.time() + 3600)
        relay_ticket = "isolated-short-lived-relay-ticket"
        requests = []

        async def upstream(req):
            requests.append(req.path)
            assert req.method == "POST"
            assert req.path == "/api/ming-agent/auth/im/session"
            assert req.headers["Authorization"] == f"Bearer {account_token}"
            assert await req.json() == {"role": role}
            return web.json_response({
                "hubUrl": "https://im.example.test", "token": relay_ticket, "expiresIn": 300,
                "user": {"id": 42, "username": "fixture", "email": "private@example.invalid"},
                "accountToken": account_token,
            })

        async with fixture(upstream) as (_broker, client, keyring):
            keyring.entry = {"token": account_token, "username": "fixture"}
            async with client.post(local_path) as response:
                assert response.status == 200
                assert response.headers["Cache-Control"] == "no-store"
                result = await response.json()
            assert result == {"hubUrl": "https://im.example.test", "token": relay_ticket,
                              "expiresIn": 300, "userId": "42"}
            assert account_token not in json.dumps(result)
            assert keyring.entry == {"token": account_token, "username": "fixture"}
            assert requests == ["/api/ming-agent/auth/im/session"]
        assert account_token not in caplog.text
        assert relay_ticket not in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize("login_state, expected_code", [("missing", "auth"), ("expired", "expired")])
def test_im_session_requires_current_keyring_login(login_state, expected_code):
    async def run():
        requests = []

        async def upstream(req):
            requests.append(req.path)
            return web.json_response({})

        async with fixture(upstream) as (_broker, client, keyring):
            if login_state == "expired":
                keyring.entry = {"token": token(time.time() - 1), "username": "fixture"}
            status, result = await document(client, "POST", "/im/session")
            assert status == 401
            assert result["error"]["code"] == expected_code
            assert requests == []

    asyncio.run(run())


@pytest.mark.parametrize("invalid_value", [
    {"hubUrl": "http://im.example.test"},
    {"hubUrl": "https://fixture:secret@im.example.test"},
    {"hubUrl": "https://im.example.test/path"},
    {"hubUrl": "https://im.example.test?token=private"},
    {"hubUrl": "https://im.example.test#private"},
    {"hubUrl": "file:///tmp/im-hub"},
    {"expiresIn": 0},
    {"expiresIn": 301},
    {"expiresIn": True},
    {"token": ""},
    {"user": {}},
])
def test_im_session_rejects_invalid_upstream_ticket(invalid_value, caplog):
    async def run():
        account_token = token(time.time() + 3600)
        relay_ticket = "isolated-invalid-relay-ticket"

        async def upstream(req):
            return web.json_response({
                "hubUrl": "https://im.example.test", "token": relay_ticket,
                "expiresIn": 300, "user": {"id": 42}, **invalid_value,
            })

        async with fixture(upstream) as (_broker, client, keyring):
            keyring.entry = {"token": account_token, "username": "fixture"}
            status, result = await document(client, "POST", "/im/session")
            assert status == 502
            assert result["error"]["code"] == "server"
            assert account_token not in json.dumps(result)
            assert relay_ticket not in json.dumps(result)
        assert account_token not in caplog.text
        assert relay_ticket not in caplog.text

    asyncio.run(run())


def test_im_session_upstream_expiry_is_sanitized_and_requires_login(caplog):
    async def run():
        account_token = token(time.time() + 3600)
        requests = []

        async def upstream(req):
            requests.append(req.path)
            return web.json_response({"error": account_token}, status=401)

        async with fixture(upstream) as (broker, client, keyring):
            keyring.entry = {"token": account_token, "username": "fixture"}
            status, result = await document(client, "POST", "/im/session")
            assert status == 401 and result["error"]["code"] == "expired"
            assert account_token not in json.dumps(result)
            assert broker.rejected_token == account_token
            assert (await document(client, "POST", "/im/session"))[0] == 401
            assert requests == ["/api/ming-agent/auth/im/session"]
        assert account_token not in caplog.text

    asyncio.run(run())


def test_login_denied_approved_expired_offline_and_logout(caplog):
    async def run():
        jwt = token(time.time() + 300)
        state = {"result": "denied", "offline": False}
        requests = []

        async def upstream(req):
            requests.append((req.method, req.path))
            if req.path == DEVICE:
                assert req.method == "POST"
                assert "Authorization" not in req.headers
                return web.json_response(dict(deviceCode=CODE, userCode="AB3DEF", expiresIn=600, interval=1,
                                              verificationUrl="https://sca-hub.cn/device/authorize"))
            if req.path == f"{DEVICE}/{CODE}":
                assert "Authorization" not in req.headers
                return web.json_response(dict(status=state["result"], token=jwt,
                                              user={"username": "铭", "email": "private@example.invalid"}))
            assert req.headers["Authorization"] == f"Bearer {jwt}"
            if state["offline"]:
                return web.json_response({"error": jwt}, status=503)
            if req.path.endswith("/models"):
                return web.json_response({"data": [{"id": "auto", "display_name": "Auto", "last_error": jwt}]})
            return web.json_response({"monthly_remaining": 5, "monthly_used": 2, "monthly_limit": 7})

        async with fixture(upstream) as (broker, client, keyring):
            assert (await document(client, "GET", "/account"))[1] == {"loggedIn": False}
            assert (await document(client, "POST", "/login/start"))[1]["deviceCode"] == CODE
            assert not broker.idle()
            assert (await document(client, "POST", "/login/poll", json={"deviceCode": CODE}))[1] == {"status": "denied"}
            assert keyring.entry is None
            state["result"] = "approved"
            await document(client, "POST", "/login/start")
            assert (await document(client, "POST", "/login/poll", json={"deviceCode": CODE}))[1] == {
                "status": "approved", "username": "铭"}
            assert keyring.entry == {"token": jwt, "username": "铭"}

            expected = {"loggedIn": True, "username": "铭",
                        "models": [{"id": "auto", "name": "Auto"}],
                        "usage": {"remaining": 5, "used": 2, "limit": 7}}
            assert (await document(client, "GET", "/account"))[1] == expected
            state["offline"] = True
            broker.metadata_until = 0
            assert (await document(client, "GET", "/account"))[1] == {**expected, "error": "offline"}
            calls = len(requests)
            keyring.entry = {"token": token(time.time() - 1), "username": "铭"}
            assert (await document(client, "GET", "/account"))[1] == {"loggedIn": False, "error": "expired"}
            status, failure = await document(client, "POST", "/v1/chat/completions", json={"model": "auto", "messages": []})
            assert status == 401 and failure["error"]["code"] == "expired"
            assert len(requests) == calls
            assert (await document(client, "POST", "/logout"))[0] == 200
            assert keyring.entry is None
            assert (await document(client, "GET", "/account"))[1] == {"loggedIn": False}
        assert jwt not in caplog.text and CODE not in caplog.text
    asyncio.run(run())


def test_account_state_detects_a_credential_change_without_network_or_secrets():
    async def run():
        async def upstream(_request):
            pytest.fail("credential checks must not call the upstream service")

        async with fixture(upstream) as (_broker, client, keyring):
            assert await document(client, "GET", "/account-state") == (200, {"loggedIn": False})
            first_token = token(time.time() + 300)
            keyring.entry = {"token": first_token, "username": "同名账户"}
            _, state = await document(client, "GET", "/account-state")
            assert state["loggedIn"] and state["username"] == "同名账户"
            assert len(state["revision"]) == 64
            assert first_token not in json.dumps(state)
            assert (await document(client, "GET", "/account-state"))[1] == state

            keyring.entry = {"token": token(time.time() + 600), "username": "同名账户"}
            _, switched = await document(client, "GET", "/account-state")
            assert switched["revision"] != state["revision"]
            keyring.entry = {"token": token(time.time() - 1), "username": "同名账户"}
            assert (await document(client, "GET", "/account-state"))[1] == {"loggedIn": False, "error": "expired"}
            assert (await document(client, "POST", "/logout"))[0] == 200
            assert (await document(client, "GET", "/account-state"))[1] == {"loggedIn": False}

    asyncio.run(run())


def test_logout_disconnects_an_authenticated_request():
    async def run():
        started = asyncio.Event()
        released = asyncio.Event()

        async def upstream(request):
            assert request.path == MODEL_API + "/chat/completions"
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                released.set()

        async with fixture(upstream) as (_broker, client, keyring):
            keyring.entry = {"token": token(time.time() + 300)}
            pending = asyncio.create_task(document(client, "POST", "/v1/chat/completions",
                                                    json={"model": "auto", "messages": []}))
            await asyncio.wait_for(started.wait(), 2)
            assert (await document(client, "POST", "/logout"))[0] == 200
            with pytest.raises(aiohttp.ClientConnectionError):
                await asyncio.wait_for(pending, 2)
            await asyncio.wait_for(released.wait(), 2)
            assert (await document(client, "GET", "/account-state"))[1] == {"loggedIn": False}

    asyncio.run(run())


@pytest.mark.parametrize("rejection", [
    (403, {"WWW-Authenticate": 'Bearer error="invalid_token"'}),
    (401, {}),
])
def test_only_token_rejection_expires_session(rejection):
    async def run():
        jwt = token(time.time() + 300)
        mode = "business"

        async def upstream(req):
            assert req.headers["Authorization"] == f"Bearer {jwt}"
            if mode == "business":
                return web.json_response({"error": {"code": "gpt_group_requires_pro"}}, status=403,
                                         headers={"WWW-Authenticate": 'Bearer error="insufficient_scope"'})
            if mode == "tools":
                return web.json_response({"error": {"code": "software_tools_unavailable"}}, status=503)
            if mode == "credit":
                return web.json_response({"error": {"code": "credit_balance_empty"}}, status=402)
            return web.json_response({"error": "登录已过期，请重新登录"}, status=rejection[0], headers=rejection[1])

        async with fixture(upstream) as (broker, client, keyring):
            keyring.entry = {"token": jwt, "username": "fixture"}
            body = {"model": "auto", "messages": []}
            chat = "/v1/chat/completions"
            status, denied = await document(client, "POST", chat, json=body)
            assert status == 403 and denied["error"]["code"] == "denied"
            _, connected = await document(client, "GET", "/account")
            assert connected == {"loggedIn": True, "username": "fixture", "error": "denied"}
            mode = "tools"
            status, unsupported = await document(client, "POST", chat, json=body)
            assert status == 503 and unsupported["error"]["code"] == "software_tools_unavailable"
            assert "工具调用" in unsupported["error"]["message"]
            assert broker.rejected_token is None
            mode = "credit"
            status, empty = await document(client, "POST", chat, json=body)
            assert status == 402 and empty["error"]["code"] == "credit_balance_empty"
            assert "按量余额" in empty["error"]["message"]
            assert broker.rejected_token is None
            mode = "invalid"
            status, expired = await document(client, "POST", chat, json=body)
            assert status == 401 and expired["error"]["code"] == "expired"
            assert (await document(client, "GET", "/account"))[1] == {"loggedIn": False, "error": "expired"}

    asyncio.run(run())


def test_auto_tracks_account_mode_without_overriding_explicit_models():
    async def run():
        sent = []

        async def upstream(req):
            if req.path.endswith("/models"):
                return web.json_response({"data": [{"id": "auto"}, {"id": "free"}, {"id": "custom"}]})
            if req.path.endswith("/usage"):
                return web.json_response(usage)
            assert req.path == f"{MODEL_API}/chat/completions"
            payload = await req.json()
            sent.append((payload["model"], payload.get("auto_preference")))
            return web.json_response({"choices": []})

        async with fixture(upstream) as (_, client, keyring):
            keyring.entry = {"token": token(time.time() + 300)}
            for usage in ({"mode": "paid", "tier": {"key": "pro"}}, {"mode": "free"}, {"mode": "payg"}):
                status, profile = await document(client, "GET", "/account?refresh=1")
                assert status == 200 and profile["mode"] == usage["mode"]
                assert profile.get("plan") == usage.get("tier")
                body = {"model": "auto", "auto_preference": "deepseek", "messages": []}
                assert (await document(client, "POST", "/v1/chat/completions", json=body))[0] == 200
                if usage["mode"] == "free":
                    assert (await document(client, "POST", "/v1/chat/completions",
                                           json={"model": "custom", "messages": []}))[0] == 200
            assert sent == [("auto", "deepseek"), ("free", None), ("custom", None), ("auto", "deepseek")]

    asyncio.run(run())


def test_structured_stream_interruption_cancellation_and_redirect(caplog):
    async def run():
        jwt = token(time.time() + 300)
        body = {"model": "auto", "stream": True, "reasoning_effort": "medium",
                "auto_preference": "deepseek-v4.1-flash", "messages": [
            {"role": "assistant", "content": None, "tool_calls": [TOOL]},
            {"role": "tool", "tool_call_id": "call_1", "content": "已完成"},
        ], "tools": [{"type": "function", "function": {"name": "work"}}], "metadata": {"app_id": "ming-agent"}}
        release = asyncio.Event()
        closed = asyncio.Event()
        ids = []
        mode = "success"

        async def upstream(req):
            assert req.path == f"{MODEL_API}/chat/completions"
            assert req.headers["Authorization"] == f"Bearer {jwt}"
            payload = await req.json()
            request_id = payload["metadata"].pop("request_id")
            assert req.headers["Idempotency-Key"] == request_id
            assert payload == {**body, "stream": mode != "json"}
            ids.append(request_id)
            if mode == "redirect":
                raise web.HTTPTemporaryRedirect(location="http://127.0.0.1:1/capture")
            if mode == "denied":
                return web.json_response({"error": jwt}, status=403)
            if mode == "json":
                return web.json_response({"choices": [{"index": 0, "finish_reason": "tool_calls",
                    "message": {"role": "assistant", "content": None, "tool_calls": [TOOL]}}]})
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(req)
            split = FIRST.index("你".encode()) + 1
            await response.write(FIRST[:split])
            await asyncio.sleep(0)
            await response.write(FIRST[split:])
            if mode == "success":
                await release.wait()
                await response.write(TOOLS + b"data: [DONE]\n\n")
            if mode == "large-event":
                await response.write(b"data: " + b"x" * 160000 + b"\n\ndata: [DO")
                await asyncio.sleep(0)
                await response.write(b"NE]\r\n\r\n")
                await asyncio.Future()  # Upstream keeps the socket open after the final event.
            if mode == "done-without-final-newline":
                await response.write(TOOLS + b"data: [DONE]")
            if mode == "cancel":
                try:
                    await asyncio.Future()
                finally:
                    closed.set()
            return response

        async with fixture(upstream) as (broker, client, keyring):
            keyring.entry = {"token": jwt}
            broker.last_activity = 0
            async with client.post("/v1/chat/completions", json=body) as response:
                assert response.status == 200
                assert await asyncio.wait_for(response.content.readexactly(len(FIRST)), 2) == FIRST
                assert not broker.idle()
                release.set()
                assert await response.read() == TOOLS + b"data: [DONE]\n\n"
                assert response.headers["x-request-id"] == ids[0]
            mode = "done-without-final-newline"
            async with client.post("/v1/chat/completions", json=body) as response:
                assert await response.content.readexactly(len(FIRST)) == FIRST
                assert await response.read() == TOOLS + b"data: [DONE]"
            mode = "large-event"
            async with client.post("/v1/chat/completions", json=body) as response:
                assert await asyncio.wait_for(response.read(), 2) == FIRST + b"data: " + b"x" * 160000 + b"\n\ndata: [DONE]\r\n\r\n"
            mode = "interrupt"
            async with client.post("/v1/chat/completions", json=body) as response:
                assert await response.content.readexactly(len(FIRST)) == FIRST
                with pytest.raises(aiohttp.ClientPayloadError):
                    await response.read()
            mode = "cancel"
            async with client.post("/v1/chat/completions", json=body) as response:
                assert await response.content.readexactly(len(FIRST)) == FIRST
                response.close()
            await asyncio.wait_for(closed.wait(), 2)
            mode = "redirect"
            assert (await document(client, "POST", "/v1/chat/completions", json=body))[0] == 502
            mode = "denied"
            status, reply = await document(client, "POST", "/v1/chat/completions", json=body)
            assert status == 403 and jwt not in json.dumps(reply)
            mode = "json"
            status, reply = await document(client, "POST", "/v1/chat/completions", json={**body, "stream": False})
            assert status == 200 and reply["choices"][0]["message"]["tool_calls"] == [TOOL]
            assert len(set(ids)) == len(ids) == 8
        assert jwt not in caplog.text
    asyncio.run(run())


def test_rejects_insecure_socket_paths():
    async def unused(*args, **kwargs):
        raise AssertionError("no upstream request")

    async def run():
        with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
            subdir = Path(runtime) / "ming-ai"
            subdir.symlink_to(runtime)
            broker = ScaBroker(runtime, keyring=Keyring(), request_upstream=unused)
            with pytest.raises((BrokerError, OSError)):
                await broker.start()
            assert subdir.is_symlink()
    asyncio.run(run())


def test_service_initialization_is_idempotent_and_idle_shutdown_removes_socket(monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
        service = ScaService()
        path = Path(runtime) / "ming-ai" / "sca.sock"
        assert not path.exists()
        try:
            service.initialize()
            first = path.stat()
            service.initialize()
            assert os.path.samestat(first, path.stat())
            assert not service.stop_if_idle()

            async def make_idle():
                service.broker.last_activity = time.monotonic() - 600

            service.submit(make_idle(), timeout=2)
            assert service.stop_if_idle()
        finally:
            service.close()
        assert not path.exists()


def test_account_stays_responsive_during_keyring_unlock(monkeypatch):
    monkeypatch.setattr("ming_sca.ACCOUNT_KEYRING_WAIT", 0.02, raising=False)

    async def run():
        unlock = asyncio.Event()
        lookups = 0

        async def upstream(req):
            return web.json_response({"data": []})

        async with fixture(upstream) as (_, client, keyring):
            async def lookup():
                nonlocal lookups
                lookups += 1
                await unlock.wait()
                return {"token": token(time.time() + 300)}

            keyring.lookup = lookup
            expected = {"loggedIn": False, "error": "keyring"}
            for _ in range(2):
                result = await asyncio.wait_for(document(client, "GET", "/account"), 0.5)
                assert result == (200, expected)
            assert lookups == 1
            unlock.set()
            assert (await document(client, "GET", "/account"))[1]["loggedIn"]

    asyncio.run(run())


def test_interrupted_poll_is_sent_once_and_abandoned_approval_is_saved():
    async def run():
        jwt = token(time.time() + 300)
        calls = 0
        saving = asyncio.Event()
        release = asyncio.Event()

        async def upstream(req):
            nonlocal calls
            if req.path == DEVICE:
                return web.json_response(dict(deviceCode=CODE, userCode="AB3DEF", expiresIn=600, interval=1,
                                              verificationUrl="https://sca-hub.cn/device/authorize"))
            calls += 1
            if calls == 1:
                req.transport.abort()
            return web.json_response({"status": "approved", "token": jwt})

        async with fixture(upstream) as (broker, client, keyring):
            async def store(entry):
                saving.set()
                await release.wait()
                keyring.entry = entry

            keyring.store = store
            await document(client, "POST", "/login/start")
            first = document(client, "POST", "/login/poll", json={"deviceCode": CODE})
            assert (await asyncio.wait_for(first, 2))[0] == 503
            assert calls == 1
            broker.login["next"] = 0
            poll = asyncio.create_task(document(client, "POST", "/login/poll", json={"deviceCode": CODE}))
            await asyncio.wait_for(saving.wait(), 2)
            poll.cancel()
            with pytest.raises(asyncio.CancelledError):
                await poll
            assert not broker.idle()
            release.set()
            assert await asyncio.wait_for(broker.poll_task, 2) == {"status": "approved"}
            assert keyring.entry == {"token": jwt}
            assert calls == 2

    asyncio.run(run())


@pytest.mark.skipif(shutil.which("node") is None, reason="Node runtime required")
def test_node_relay_cancels_upstream_before_response_headers():
    async def run():
        started = asyncio.Event()
        cancelled = asyncio.Event()
        jwt = token(time.time() + 300)

        async def upstream(req):
            assert req.path == MODEL_API + "/chat/completions"
            assert req.headers["Authorization"] == "Bearer " + jwt
            assert (await req.json())["messages"][0]["content"] == "你好"
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async with fixture(upstream) as (broker, _, keyring):
            keyring.entry = {"token": jwt}
            app_lib = Path(__file__).resolve().parents[1] / "apps/ming-agent/lib"
            script = """
                import { once } from 'node:events';
                import { startScaProvider } from './sca-provider.mjs';
                import { createBrokerConnection } from './sca-account.mjs';
                const connect = createBrokerConnection({ runtimeDir: process.argv[1], activate: () => {
                    throw new Error('fixture broker should already be listening');
                } });
                const provider = await startScaProvider({ connect });
                const stop = new AbortController();
                const abort = once(process.stdin, 'data').then(() => stop.abort());
                try {
                    await fetch(provider.baseUrl + '/chat/completions', {
                        method: 'POST', signal: stop.signal,
                        headers: { Authorization: 'Bearer ' + provider.apiKey },
                        body: JSON.stringify({ model: 'auto', stream: true, messages: [{ role: 'user', content: '你好' }] }),
                    });
                    throw new Error('unexpected completion');
                } catch (error) {
                    if (error.name !== 'AbortError') throw error;
                } finally {
                    await abort;
                    process.stdin.pause();
                    await provider.close();
                }
            """
            node = await asyncio.create_subprocess_exec(
                "node", "--input-type=module", "-e", script, str(broker.runtime_dir), cwd=app_lib,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                ready = asyncio.create_task(started.wait())
                exited = asyncio.create_task(node.wait())
                try:
                    done, _ = await asyncio.wait({ready, exited}, timeout=4, return_when=asyncio.FIRST_COMPLETED)
                    assert ready in done, (await node.stderr.read()) if exited in done else "No upstream request"
                finally:
                    ready.cancel()
                    exited.cancel()
                output, errors = await asyncio.wait_for(node.communicate(b"stop"), 4)
                assert node.returncode == 0, errors
                assert not output and not errors
                await asyncio.wait_for(cancelled.wait(), 2)
            finally:
                if node.returncode is None:
                    node.kill()
                    await node.wait()

    asyncio.run(run())


def test_production_compatible_device_route_and_plan_models():
    async def run():
        legacy = "/api/ming-tea/auth/device"
        jwt = token(time.time() + 300)
        remaining = 16

        async def upstream(req):
            if req.path == DEVICE:
                return web.Response(text="<html>SPA</html>", content_type="text/html")
            if req.path == legacy:
                return web.json_response(dict(deviceCode=CODE, userCode="AB3DEF", expiresIn=600, interval=1,
                    verificationUrl=f"https://sca-hub.cn/device/authorize?client=ming-tea&device={CODE}"))
            if req.path == f"{legacy}/{CODE}":
                return web.json_response(dict(status="approved", token=jwt, user={"username": "铭"}))
            if req.path.endswith("/models"):
                return web.json_response({"data": [{"id": "auto"}, {"id": "example/model", "display_name": "Example",
                    "available": False, "context_tokens": 120000, "last_error": "private"}]})
            return web.json_response({"mode": "paid", "budget_rmb": 20, "used_rmb": 4, "remaining_rmb": remaining,
                "tier": {"key": "pro", "name": "Pro"}, "auto_free": {"remaining": 8}})

        async with fixture(upstream) as (_, client, _keyring):
            assert (await document(client, "POST", "/login/start"))[1]["deviceCode"] == CODE
            assert (await document(client, "POST", "/login/poll", json={"deviceCode": CODE}))[1]["status"] == "approved"
            profile = (await document(client, "GET", "/account"))[1]
            assert profile["plan"] == {"key": "pro", "name": "Pro"}
            assert profile["usage"]["balance"] == 16
            remaining = 12
            assert (await document(client, "GET", "/account"))[1]["usage"]["balance"] == 16
            assert (await document(client, "GET", "/account?refresh=1"))[1]["usage"]["balance"] == 12
            assert profile["models"][1] == {"id": "example/model", "name": "Example", "available": False, "contextTokens": 120000}

    asyncio.run(run())


def test_shared_ming_account_clients_and_revision_bound_requests(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "assets"))
    monkeypatch.syspath_prepend(str(root / "apps/papyrus"))
    import ming_sca_settings as settings
    from workbench import sca as papyrus
    browser = runpy.run_path(str(root / "apps/ming-browser/native-host/ming-browser-host"))
    monkeypatch.syspath_prepend(str(root / "apps/ming-search"))
    programs = [root / "apps" / name for name in
                ("ming-search/broker.py", "ming-reader/summary.py", "ming-tools/assistant.py")]

    def helper(program, operation, packet=None):
        # Launch each application's actual one-shot process against the same
        # temporary service. Never inherit the operator's session or HOME.
        runtime = os.environ["XDG_RUNTIME_DIR"]
        env = {"HOME": runtime, "XDG_RUNTIME_DIR": runtime, "LC_ALL": "C.UTF-8",
               "PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": runtime + "/config"}
        output = subprocess.run([sys.executable, "-IB", str(program), operation], env=env,
                                input=json.dumps(packet).encode() if packet else b"",
                                stdout=subprocess.PIPE, check=True, timeout=12)
        return json.loads(output.stdout)

    async def run():
        first, second = token(time.time() + 600), token(time.time() + 800)
        state = {"current": first, "offline": False}
        activity = []

        async def upstream(req):
            assert "X-Ming-App" not in req.headers and "X-Ming-Revision" not in req.headers
            if req.path == DEVICE:
                return web.json_response(dict(deviceCode=CODE, userCode="AB3DEF", expiresIn=600, interval=1,
                                              verificationUrl="https://sca-hub.cn/device/authorize"))
            if req.path == f"{DEVICE}/{CODE}":
                return web.json_response({"status": "approved", "token": state["current"], "user": {"username": "同名"}})
            assert req.headers["Authorization"] == "Bearer " + state["current"]
            activity.append(req.path)
            if state["offline"]:
                return web.Response(status=503)
            if req.path.endswith("/models"):
                return web.json_response({"data": [{"id": "auto"}]})
            if req.path.endswith("/usage"):
                return web.json_response({"mode": "paid", "remaining_rmb": 12 if state["current"] == first else 7,
                                          "tier": {"name": "Pro"}})
            if req.path.endswith("/search"):
                assert await req.json() == {"query": "合成搜索", "topic": "general", "depth": "basic"}
                return web.json_response({"results": [{"title": "样本", "url": "https://example.test/", "content": "示例"}],
                                          "answer": "结果"})
            if req.path.endswith("/speech/transcribe"):
                assert req.content_type == "audio/wav" and await req.read() == b"audio fixture"
                return web.json_response({"text": "示例"})
            assert req.path.endswith("/chat/completions")
            return web.json_response({"choices": [{"message": {"content": "示例"}}]})

        async with fixture(upstream) as (broker, client, ring):
            monkeypatch.setenv("XDG_RUNTIME_DIR", str(broker.runtime_dir))
            local = asyncio.to_thread
            assert not (await local(settings.session))["loggedIn"]
            assert await local(papyrus.account_state) == (None, "尚未登录")

            async def login():
                ticket = await local(settings.begin)
                result = await local(settings._request, "POST", "/login/poll", {"deviceCode": ticket["device"]})
                assert result == {"status": "approved", "username": "同名"}
                revision, name = await local(papyrus.account_state)
                assert name == "同名" and (await local(settings.session))["revision"] == revision
                return revision

            revision = await login()
            assert not activity
            # The three independently installed apps must see the same
            # account, even across a switch between equal display names.
            for program in programs:
                assert await local(helper, program, "account") == {"revision": revision, "username": "同名"}
            assert not activity
            assert (await local(settings.profile))["usage"] == "套餐预算剩余 ¥12"
            state["offline"] = True
            cached = await local(settings.profile, True)
            assert cached["loggedIn"] and cached["error"] == "offline" and "上次获取" in cached["usage"]
            assert await local(papyrus.account_state) == (revision, "同名")
            state.update(current=second, offline=False)
            new = await login()
            assert new != revision
            count = len(activity)
            packets = []
            for program in programs:
                account = await local(helper, program, "account")
                assert account == {"username": "同名", "revision": new}
                packet = {"revision": revision,
                          "confirmed": runpy.run_path(str(program))["preview"]("只发送这个合成选段")}
                assert "error" in await local(helper, program, "send", packet)
                packets.append(dict(packet, revision=new))
            with pytest.raises(papyrus.WorkbenchError, match="登录状态已变化"):
                await local(papyrus.request, "POST", "/v1/chat/completions", papyrus.chat_payload("旧问题"), revision=revision)
            with pytest.raises(settings.AccountError) as old_logout:
                await local(settings.logout, revision)
            assert old_logout.value.code == "conflict"
            assert len(activity) == count
            for program, packet in zip(programs, packets):
                assert await local(helper, program, "send", packet) == {"answer": "示例"}
            assert len(activity) == count + len(programs)
            assert (await local(settings.profile))["usage"] == "套餐预算剩余 ¥7"
            await local(papyrus.request, "POST", "/v1/chat/completions", papyrus.chat_payload("新问题"), revision=new)
            search = {"type": "search", "query": "合成搜索"}
            assert (await local(browser["handle_search"], search))["answer"] == "结果"
            audio = await local(settings._request, "POST", "/speech/transcribe", b"audio fixture",
                                app="ming-media-assist", content_type="audio/wav", revision=new)
            assert audio["text"] == "示例"
            switches = await local(settings.preferences, ("papyrus.chat", False))
            assert set(switches) == set(settings.SERVICES)
            assert not switches["papyrus.chat"] and switches["ming-tea.chat"]
            assert stat.S_IMODE(broker.preferences.path.stat().st_mode) == 0o600
            assert json.loads(broker.preferences.path.read_text()) == switches
            count = len(activity)
            with pytest.raises(papyrus.WorkbenchError, match="未获准"):
                await local(papyrus.request, "POST", "/v1/chat/completions", papyrus.chat_payload("禁止"))
            await local(settings.preferences, ("ming-browser.search", False))
            assert await local(browser["handle_search"], search) == {"ok": False, "error": "denied"}
            await local(settings.preferences, ("ming-search.chat", False))
            for program, packet, capability in zip(programs, packets, (
                    "ming-search.chat", "ming-reader.chat", "ming-tools.chat")):
                await local(settings.preferences, (capability, False))
                assert "error" in await local(helper, program, "send", packet)
            assert len(activity) == count
            with pytest.raises(settings.AccountError) as denied:
                await local(settings._request, "POST", "/v1/chat/completions", papyrus.chat_payload("禁止"))
            assert denied.value.code == "denied" and len(activity) == count
            # Prior versions of Ming Tea send no client header.
            assert (await document(client, "POST", "/v1/chat/completions", json=papyrus.chat_payload("兼容")))[0] == 200
            await local(settings.preferences, ("papyrus.chat", True))
            await local(papyrus.request, "POST", "/v1/chat/completions", papyrus.chat_payload("允许"), revision=new)
            assert await local(settings.logout, new) == {"loggedIn": False}
            assert await local(papyrus.account_state) == (None, "尚未登录")
            for program in programs:
                assert "error" in await local(helper, program, "account")
            assert await login() != new  # even a repeated token gets a new login revision
            ring.entry = {"token": token(time.time() - 10)}
            assert await local(papyrus.account_state) == (None, "登录已过期")
            assert (await local(settings.profile)) == {"loggedIn": False, "username": None, "error": "expired"}

    asyncio.run(run())


def test_revoke_cancels_inflight_before_another_send():
    async def run():
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def upstream(_req):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async with fixture(upstream) as (_, client, ring):
            ring.entry = {"token": token(time.time() + 600)}
            pending = asyncio.create_task(document(client, "POST", "/v1/chat/completions",
                                                    headers={"X-Ming-App": "papyrus"},
                                                    json={"model": "auto", "messages": []}))
            await asyncio.wait_for(started.wait(), 2)
            status, _ = await document(client, "POST", "/preferences", json={"capability": "papyrus.chat", "allowed": False})
            assert status == 200
            with pytest.raises(aiohttp.ClientConnectionError):
                await asyncio.wait_for(pending, 2)
            await asyncio.wait_for(cancelled.wait(), 2)

    asyncio.run(run())


def test_private_user_preferences_reject_bad_storage_and_unsupported_fields():
    async def run():
        async def unused(_req):
            pytest.fail("no cloud request permitted")

        async with fixture(unused) as (first, alice, _), fixture(unused) as (second, bob, _):
            payload = {"capability": "ming-tea.chat", "allowed": False}
            for invalid in ({**payload, "allowed": 1}, {**payload, "capability": "unknown"}, {**payload, "extra": 2}):
                assert (await document(alice, "POST", "/preferences", json=invalid))[0] == 400
            assert (await document(alice, "POST", "/preferences", json=payload))[0] == 200
            assert (await document(alice, "POST", "/v1/chat/completions"))[0] == 403
            assert (await document(bob, "GET", "/preferences"))[1]["capabilities"]["ming-tea.chat"]
            assert not second.preferences.path.exists()
            first.preferences.path.chmod(0o644)
            assert (await document(alice, "GET", "/preferences"))[0] == 503
            assert (await document(alice, "POST", "/v1/chat/completions"))[0] == 503
            assert (await document(alice, "GET", "/account-state"))[1] == {"loggedIn": False}
            assert (await document(alice, "POST", "/logout"))[0] == 200

    asyncio.run(run())


@pytest.mark.skipif(shutil.which("node") is None, reason="Node runtime required")
def test_live_tea_monitor_tracks_same_name_switch_lock_and_logout():
    """Keep a Tea client running while the broker's synthetic keyring changes."""
    async def run():
        async def unused(_req):
            pytest.fail("local sign-in monitoring must not contact an upstream")

        async with fixture(unused) as (broker, client, ring):
            script = """
                import { createInterface } from 'node:readline';
                import { createScaAccount, createBrokerConnection } from './sca-account.mjs';
                import { watchSystemAccount } from './system-account.mjs';
                const connect = createBrokerConnection({runtimeDir: process.argv[1],
                  activate: () => { throw Error('test broker missing'); }});
                const account = createScaAccount({connect});
                const transitions = [];
                const watcher = watchSystemAccount(() => account.getAccountState(),
                  (...args) => transitions.push(args));
                for await (const _line of createInterface({input: process.stdin})) {
                    const state = await watcher.check();
                    console.log(JSON.stringify([state, transitions.splice(0)]));
                }
            """
            node = await asyncio.create_subprocess_exec(
                "node", "--input-type=module", "-e", script, str(broker.runtime_dir),
                cwd=Path(__file__).resolve().parents[1] / "apps/ming-agent/lib",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

            async def check():
                node.stdin.write(b"check\n")
                await node.stdin.drain()
                return json.loads(await asyncio.wait_for(node.stdout.readline(), 4))

            try:
                assert await check() == [False, []]
                ring.entry = {"token": token(time.time() + 600), "username": "同名账户"}
                assert await check() == [True, [[True, False]]]
                lookup = ring.lookup

                async def locked():
                    raise BrokerError("keyring", 503)

                ring.lookup = locked
                assert await check() == [None, []]
                ring.lookup = lookup
                assert await check() == [True, []]
                ring.entry = {"token": token(time.time() + 800), "username": "同名账户"}
                assert await check() == [True, [[True, True]]]
                assert (await document(client, "POST", "/logout"))[0] == 200
                assert await check() == [False, [[False, True]]]
            finally:
                node.stdin.close()
                if node.returncode is None:
                    await asyncio.wait_for(node.wait(), 4)
                assert node.returncode == 0, await node.stderr.read()

    asyncio.run(run())


def test_desktop_rechecks_eligibility_before_each_request_and_never_sends_a_wallet_request():
    async def run():
        calls = []
        sent = []
        usage = {"mode": "free"}
        fail = False

        async def upstream(req):
            calls.append(req.path)
            assert req.headers["Authorization"] == "Bearer " + credential
            if req.path == MODEL_API + "/usage":
                return web.json_response(usage, status=503 if fail else 200)
            if req.path == MODEL_API + "/models":
                return web.json_response({"data": [{"id": "free"}]})
            assert req.path == MODEL_API + "/ming-os/chat/completions"
            data = await req.json()
            assert data["metadata"] == {"request_id": req.headers["Idempotency-Key"]}
            assert not ({"mode", "tier", "billing_mode", "provider", "auto_preference"} & data.keys())
            assert data["model"] == ("auto" if usage["mode"] == "paid" else "free")
            sent.append(data)
            return web.json_response({"choices": [{"message": {"content": "ok"}}]}, headers={
                "X-Request-ID": req.headers["Idempotency-Key"],
                "X-Scallion-Billing-Source": "included_auto" if usage["mode"] == "paid" else "free"})

        async with fixture(upstream) as (broker, client, keyring):
            broker.desktop = True
            credential = token(time.time() + 300)
            keyring.entry = {"token": credential}
            body = {"model": "paid-model", "messages": [{"role": "user", "content": "合成问题"}],
                    "mode": "paid", "tier": "pro", "auto_preference": "pay", "billing_mode": "credit",
                    "provider": "custom", "metadata": {"request_id": "client", "is_admin": True}}
            chat = "/v1/chat/completions"
            assert (await document(client, "POST", chat, json=body))[0] == 200
            assert calls == [MODEL_API + "/usage", MODEL_API + "/ming-os/chat/completions"]
            assert (await document(client, "GET", "/account"))[1]["mode"] == "free"
            usage = {"mode": "paid"}
            assert (await document(client, "POST", chat, json=body))[0] == 200
            for usage, code in (({"mode": "payg"}, "billing_blocked"),
                                ({"mode": "free", "exhausted": True}, "quota"), ({}, "server")):
                status, value = await document(client, "POST", chat, json=body)
                assert status >= 400 and value["error"]["code"] == code
            fail = True
            assert (await document(client, "POST", chat, json=body))[0] == 503
            assert [data["model"] for data in sent] == ["free", "auto"]
            before = len(calls)
            for app in ("ming-music", "ming-browser"):
                assert (await document(client, "POST", "/preferences",
                                       json={"capability": app + ".chat", "allowed": False}))[0] == 200
                assert (await document(client, "POST", chat, headers={"X-Ming-App": app}, json=body))[0] == 403
            assert len(calls) == before
    asyncio.run(run())


def test_ruoheng_account_bridge_routes_text_and_cancels_only_the_disconnected_host(monkeypatch):
    ai = runpy.run_path(str(Path(__file__).resolve().parents[1] / "system/ming-ai/ming-ai"))
    monkeypatch.delenv("MING_AI_LOCAL_MODEL_PORT", raising=False)

    async def run():
        started = asyncio.Event()
        released = asyncio.Event()
        async def upstream(req):
            if req.path.endswith("/usage"):
                return web.json_response({"mode": "free"})
            assert req.path == MODEL_API + "/ming-os/chat/completions"
            data = await req.json()
            assert data["model"] == "free" and data["messages"][0]["content"] == "合成页面"
            headers = {"X-Request-ID": req.headers["Idempotency-Key"], "X-Scallion-Billing-Source": "free"}
            if not data.get("stream"):
                return web.json_response({"choices": [{"message": {"content": "摘要"}}]}, headers=headers)
            reply = web.StreamResponse(headers={**headers, "Content-Type": "text/event-stream"})
            await reply.prepare(req)
            await reply.write(FIRST)
            started.set()
            try:
                await asyncio.sleep(20)
            finally:
                released.set()
        async with fixture(upstream) as (broker, client, keyring):
            keyring.entry = {"token": token(time.time()+300)}
            broker.desktop = True
            core = ai["MingAI"]()
            core.use_account(broker)
            core._require_key = lambda: pytest.fail("legacy credential path")
            assert await asyncio.to_thread(core.chat, "合成页面", {"model": "custom"}) == "摘要"
            events = []
            stream = core.stream("合成页面", {}, lambda *args: events.append(args), owner=":1.7")
            await asyncio.wait_for(started.wait(), 2)
            for _ in range(100):
                if events:
                    break
                await asyncio.sleep(.01)
            assert events == [("StreamDelta", stream, 1, "你好")]
            core.cancel_owner(":1.8")
            assert not released.is_set()
            core.cancel_owner(":1.7")
            await asyncio.wait_for(released.wait(), 2)
            assert (await document(client, "POST", "/preferences",
                                   json={"capability": "ming-browser.chat", "allowed": False}))[0] == 200
            with pytest.raises(ai["AIError"]):
                await asyncio.to_thread(core.chat, "合成页面", {})
            assert not core._owner_streams
    asyncio.run(run())


def test_desktop_logout_fences_content_before_keyring_clear_finishes():
    async def run():
        blocked = asyncio.Event()
        release = asyncio.Event()
        sending = asyncio.Event()
        sent = []

        async def upstream(request):
            if request.path.endswith("/usage"):
                sending.set()
                await release.wait()
                return web.json_response({"mode": "free"})
            sent.append(request.path)
            return web.json_response({"choices": []})

        async with fixture(upstream) as (broker, client, ring):
            ring.entry = {"token": token(time.time()+300)}
            broker.desktop = True
            async def clear():
                blocked.set()
                await release.wait()
                ring.entry = None
            ring.clear = clear
            chat = "/v1/chat/completions"
            body = {"model": "auto", "messages": [{"role": "user", "content": "合成"}]}
            active = asyncio.create_task(document(client, "POST", chat, json=body))
            await asyncio.wait_for(sending.wait(), 2)
            exiting = asyncio.create_task(document(client, "POST", "/logout"))
            await asyncio.wait_for(blocked.wait(), 2)
            with pytest.raises(aiohttp.ClientConnectionError):
                await asyncio.wait_for(active, 2)
            assert (await document(client, "POST", chat, json=body))[0] == 409
            release.set()
            assert (await asyncio.wait_for(exiting, 2))[0] == 200
            assert (await document(client, "POST", chat, json=body))[0] == 401
            assert sent == []
    asyncio.run(run())


def test_separate_search_manual_only_and_explicit_billing_consent(monkeypatch):
    async def run():
        traffic = []
        prompts = []
        approve = False
        async def upstream(request):
            traffic.append(request.path)
            if request.path == MODEL_API + "/usage":
                return web.json_response({"mode":"free"})
            if request.path == MODEL_API + "/ming-os/chat/completions":
                return web.Response(status=404)
            assert request.path == "/api/ai-assistant/search"
            assert await request.json() == {"query":"合成","topic":"general","depth":"basic"}
            return web.json_response({"results": [{"title":"示例","content":"合成","url":"https://example.test/"}]})

        class Dialog:
            returncode = None
            async def communicate(self, data):
                prompts.append(data.decode())
                self.returncode = 0 if approve else 1

        async def show(*args, **options):
            assert args[0] == "/usr/bin/zenity" and "--text-info" in args
            assert any(arg.startswith("--checkbox=") and "扣费" in arg for arg in args)
            assert not any("合成" in arg or "账户甲" in arg for arg in args)
            return Dialog()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", show)
        async with fixture(upstream) as (broker, client, ring):
            broker.desktop = True
            ring.entry = {"token": token(time.time()+300), "username": "账户甲"}
            body = {"query":"合成","topic":"general","depth":"basic"}
            headers = {"X-Ming-App": "ming-tea", "X-Ming-Search-Intent":"manual"}
            assert (await document(client, "POST", "/search", json=body))[0] == 403
            assert not prompts and not traffic
            assert (await document(client, "POST", "/search", json=body, headers=headers))[0] == 403
            assert not traffic and len(prompts)==1
            assert all(word in prompts[0] for word in ("合成", "账户甲", "Scallion", "保存", "扣费", "铭荼"))
            approve = True
            assert (await document(client, "POST", "/search", json=body, headers=headers))[0] == 200
            host = runpy.run_path(str(Path(__file__).resolve().parents[1] / "apps/ming-browser/native-host/ming-browser-host"))
            monkeypatch.setenv("XDG_RUNTIME_DIR",str(broker.runtime_dir))
            assert (await asyncio.to_thread(host["handle_search"], {"type":"search","query":"合成"}))["ok"]
            assert len(prompts)==3 and "若蘅" in prompts[-1]
            assert traffic == ["/api/ai-assistant/search"]*2
            traffic.clear()
            assert (await document(client, "POST", "/v1/chat/completions", json={
                "model":"auto", "messages":[{"role":"user","content":"合成"}]}))[0] == 404
            assert len(prompts)==3
            assert traffic == [MODEL_API + "/usage", MODEL_API + "/ming-os/chat/completions"]
    asyncio.run(run())


def test_desktop_text_contract_bounds_and_provider_response_checks():
    async def run():
        paths = []
        answer = {"X-Scallion-Billing-Source":"free", "X-Request-ID":"mismatch"}
        async def upstream(req):
            paths.append(req.path)
            if req.path.endswith("/usage"):
                return web.json_response({"mode":"paid"})
            data = await req.json()
            assert data["messages"] == [{"role":"user","content":"合成"}]
            assert data["model"]=="auto" and data["max_tokens"]==4096
            assert set(data)=={"metadata","stream","max_tokens","messages","model"}
            return web.json_response({"choices":[{"message":{"content":"合成"}}]}, headers={
                **answer,"X-Request-ID":answer.get("X-Request-ID",req.headers["Idempotency-Key"])})

        async with fixture(upstream) as (broker, client, ring):
            broker.desktop = True
            ring.entry = {"token": token(time.time()+300)}
            async def send(messages):
                return await document(client,"POST","/v1/chat/completions",json={
                    "model":"free","messages":messages,"max_tokens":8192,"tools":[{}],"mode":"free"})
            for data in ([{"role":"tool","content":"private"}],[{"role":"user","content":[{"type":"image_url"}]}]):
                assert (await send(data))[1]["error"]["code"]=="text_only"
            for data in ([{"role":"user","content":"a"}]*65, [{"role":"user","content":"字"*45000}]):
                assert (await send(data))[0]==413
            assert not paths
            messages = [{"role":"user","content":[{"type":"text","text":"合成"}],"name":"omit"}]
            assert (await send(messages))[0]==502
            answer.pop("X-Request-ID")
            assert (await send(messages))[0]==502
            answer["X-Scallion-Billing-Source"]="included_auto"
            assert (await send(messages))[0]==200
    asyncio.run(run())
