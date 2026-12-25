"""V2.4 proxy checks using a local SQLite authority and an in-process upstream."""
import asyncio
import hashlib
import hmac
import json
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import db

CHAT = "/v1/chat/completions"
COUNT = "/v1beta/models/gemini-4-carbon:countTokens"
DID = "454512"
BODY = {"model": "pg-gemini-4-carbon", "messages": [{"role": "user", "content": "Explain solar eclipses."}]}
OUTPUT = {"choices": [{"message": {"content": "A solar eclipse occurs..."}}]}
USAGE = {"prompt_tokens": 6, "completion_tokens": 7, "total_tokens": 13}


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = db.ZyStore(tmp_path / "proxy.db", data_dir=tmp_path)
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    monkeypatch.setattr(gw.zy_discord_auth, "maybe_schedule_background_reverify", Mock())
    monkeypatch.setattr(gw.log_store, "record", Mock())
    monkeypatch.setattr(gw.cache_store, "take", Mock(return_value=None))
    monkeypatch.setattr(store, "refresh_after_429", Mock())
    monkeypatch.setattr(store.peer, "reserve_request", AsyncMock(wraps=store.peer.reserve_request))
    monkeypatch.setattr(store.peer, "finish_request", AsyncMock(wraps=store.peer.finish_request))
    return store


@pytest.fixture
def headers(store):
    _, key = store.issue_or_get_discord_key(discord_id=DID, username="member")
    sample_capacity(store)
    store.grant_direct_ticket(DID, "pg-gemini-4-carbon", 10)
    store.update_key(key["id"], {"rpm_override": 1})
    return {"Authorization": "Bearer " + key["key_value"], "User-Agent": "SillyTavern/1.12"}


@pytest.fixture
def upstream(monkeypatch):
    client = Mock()
    client.request = AsyncMock(return_value=httpx.Response(200, json={**OUTPUT, "usage": USAGE}))
    monkeypatch.setattr(gw, "_client", client)
    return client


@pytest.mark.parametrize(("admin", "model"), [
    (False, "流式扛截断-pg-gemini-4-carbon-xhigh"),
    (True, "external-model"),
])
def test_signed_identity_and_thinking(store, headers, upstream, monkeypatch, admin, model):
    if admin:
        store.set_settings({"admin_discord_id": DID})
    monkeypatch.setenv("EGG_INTERNAL_RELAY_SECRET", "test-signing-key")
    monkeypatch.setattr(gw, "UPSTREAM", "http://local.test/prefix")
    monkeypatch.setattr(gw, "FORCE_THINKING", "low")
    headers.update({"X-Egg-Is-Admin": str(int(not admin)), "X-Egg-Discord-Id": "fake",
                    "X-Egg-Relay-Sig": "bad", "X-Relay-Source": "fake"})
    result = TestClient(gw.app).post(CHAT + "?alt=json", headers=headers,
                                     json={**BODY, "model": model, "reasoning_effort": "high"})
    assert result.status_code == 200
    args = upstream.request.await_args
    sent = httpx.Headers(args.kwargs["headers"])
    assert sent["X-Relay-Source"] == "sumo-gateway"
    assert sent["X-Egg-Discord-Id"] == DID and sent["X-Egg-Is-Admin"] == str(int(admin))
    signed = f"{sent['X-Egg-Relay-Ts']}\n{int(admin)}\n{DID}\nPOST\n/prefix{CHAT}"
    assert hmac.compare_digest(sent["X-Egg-Relay-Sig"],
                               hmac.new(b"test-signing-key", signed.encode(), hashlib.sha256).hexdigest())
    assert json.loads(args.kwargs["content"])["reasoning_effort"] == "high"
    assert store.query_logs()[0]["ticket_cost"] == (0 if admin else 1)


def test_count_tokens_has_separate_rpm_and_no_lease(store, headers, upstream):
    client = TestClient(gw.app)
    assert client.post(COUNT, headers=headers, json={}).status_code == 200
    throttled = client.post("/v1" + COUNT, headers=headers, json={})
    assert throttled.status_code == 429 and int(throttled.headers["Retry-After"]) > 0
    assert throttled.json()["error"]["type"] == "rpm_limit_exceeded"
    assert client.get("/v1beta/models", headers=headers).status_code == 200
    assert client.head("/v1/models/gemini-4-carbon", headers=headers).status_code == 200
    assert client.options(CHAT).status_code == 200
    store.peer.reserve_request.assert_not_awaited()
    store.refresh_after_429.assert_not_called()
    assert upstream.request.await_count == 4
    assert client.post(CHAT, headers=headers, json=BODY).status_code == 200
    store.peer.reserve_request.assert_awaited_once()
    assert store.query_logs()[0]["ticket_cost"] == 1


def test_unsigned_relay_never_forwards_privileges(store, headers, upstream, monkeypatch):
    monkeypatch.delenv("EGG_INTERNAL_RELAY_SECRET", raising=False)
    monkeypatch.delenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("AISTUDIO_WEB_PASSWORD", raising=False)
    monkeypatch.setattr(gw, "UPSTREAM_ADMIN_PASSWORD", "")
    store.set_settings({"admin_discord_id": DID})
    headers.update({"X-Egg-Is-Admin": "1", "X-Egg-Relay-Sig": "forged"})
    assert TestClient(gw.app).post(CHAT, headers=headers, json=BODY).status_code == 200
    sent = httpx.Headers(upstream.request.await_args.kwargs["headers"])
    assert sent["X-Relay-Source"] == "sumo-gateway"
    assert not any(name.startswith("x-egg-") for name in sent)


def test_count_tokens_checks_access_but_skips_admin_rpm(store, headers, upstream, monkeypatch):
    check = Mock(wraps=store.check_non_gen_rpm)
    monkeypatch.setattr(store, "check_non_gen_rpm", check)
    client = TestClient(gw.app)
    _, unclaimed = store.issue_or_get_discord_key(discord_id="454513", username="unclaimed")
    denied = client.post(COUNT, headers={"x-api-key": unclaimed["key_value"]})
    assert denied.status_code == 403 and denied.json()["error"]["type"] == "no_active_claim"
    store.set_settings({"admin_discord_id": DID})
    assert client.post("/v1" + COUNT, headers=headers).status_code == 200
    check.assert_not_called()
    upstream.request.assert_awaited_once()


@pytest.mark.parametrize(("method", "path", "kind"), [
    ("POST", "/v1beta/models/gemini-helium:countTokens", "model_retired"),
    ("POST", "/v1/v1beta/models/gemini-unknown:countTokens", "model_retired"),
    ("POST", "/v1beta/models/unknown:countTokens", "model_retired"),
    ("POST", "/v1beta/tunedModels/foo:generateContent", "invalid_request_error"),
    ("POST", "/v1/v1beta/models/foo/bar:streamGenerateContent", "invalid_request_error"),
    ("POST", "/v1/not/v1/chat/completions", "unsupported_endpoint"),
    ("POST", "/v1/responses", "unsupported_endpoint"),
    ("POST", "/v1beta/models/foo:embedContent", "unsupported_endpoint"),
    ("POST", "/v1beta/models/foo/bar:countTokens", "unsupported_endpoint"),
    ("DELETE", "/v1/models/foo", "unsupported_endpoint"),
    ("GET", CHAT, "unsupported_endpoint"),
])
def test_reject_other_routes_before_upstream(store, headers, upstream, method, path, kind):
    result = TestClient(gw.app).request(method, path, headers=headers, json=BODY)
    assert result.status_code == 400 and result.json()["error"]["type"] == kind
    upstream.request.assert_not_awaited()
    store.peer.reserve_request.assert_not_awaited()


def test_thresholds_and_denied_input_log(store, headers, upstream):
    assert db.THRESHOLDS.items() <= store.get_lottery_config().items()
    limits = {"carbon_tier1_max": 2, "carbon_hard_max": 5, "neon_pro_tier1_max": 7, "neon_pro_hard_max": 12}
    store.set_settings(limits)
    assert limits.items() <= store.get_lottery_config().items()
    response = TestClient(gw.app).post(CHAT, headers=headers, json=BODY)
    assert response.status_code == 400 and response.json()["error"]["type"] == "context_too_large"
    log, = store.query_logs()
    assert log["est_input_tokens"] == 6 and log["ticket_cost"] == 0
    upstream.request.assert_not_awaited()


def test_cache_replay_releases_without_upstream_attempt(store, headers, upstream):
    gw.cache_store.take.return_value = {"text": "replay"}
    response = TestClient(gw.app).post(CHAT, headers=headers, json=BODY)
    assert response.headers["X-Gateway-Cache"] == "replay"
    upstream.request.assert_not_awaited()
    store.peer.finish_request.assert_awaited_once()
    reservation = store.peer.finish_request.await_args.args[0]
    assert reservation.released and not reservation.forwarded_to_upstream
    with closing(store._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM upstream_attempt_events").fetchone()[0] == 0


def _request(headers, stream, disconnected):
    body = json.dumps({**BODY, "stream": stream}).encode()
    scope = {"type": "http", "method": "POST", "path": CHAT, "scheme": "http", "query_string": b"",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}

    async def receive():
        nonlocal body
        if body:
            data, body = body, None
            return {"type": "http.request", "body": data}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    return Request(scope, receive)


def _sse(*frames):
    return b"".join(b"data: " + json.dumps(frame).encode() + b"\n\n" for frame in frames)


def test_generator_exit_after_output_keeps_latest_usage(store, headers, monkeypatch):
    data = _sse(OUTPUT, {"usage": USAGE})

    async def scenario():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(_request(headers, True, asyncio.Event()), CHAT[1:])
            assert await anext(response.body_iterator) == _sse(OUTPUT)
            await response.body_iterator.aclose()

    asyncio.run(scenario())
    store.peer.finish_request.assert_awaited_once()
    log, = store.query_logs()
    assert (log["status_code"], log["total_tokens"], log["ticket_cost"]) == (499, 13, 1)


TWO_TICKET_USAGE = {"prompt_tokens": 6, "completion_tokens": 39995, "total_tokens": 40001}


@pytest.mark.parametrize(("reply", "cost", "kind", "total"), [
    (httpx.Response(200, json={**OUTPUT, "usage": TWO_TICKET_USAGE}), 2, "client_closed_after_output", 40001),
    (httpx.Response(200, content=_sse({"choices": [{"delta": {"reasoning_content": "thought"}}]},
                                     {"usage": {"total_tokens": 8}}, {"usage": TWO_TICKET_USAGE})),
     2, "client_closed_after_output", 40001),
    (httpx.Response(200, content=_sse({"candidates": [{"content": {"parts": [{"thoughtSignature": "x"}]}}]},
                                     {"usageMetadata": {"totalTokenCount": 9}})), 0, "client_closed", 9),
    (httpx.Response(200, content=_sse(OUTPUT, {"usage": USAGE}, {"error": {"code": 429}})),
     0, "client_closed_after_output", 13),
])
def test_stop_at_headers_uses_producer_state(store, headers, monkeypatch, reply, cost, kind, total):
    store.set_settings({"carbon_ticket_tokens": 40000})
    stream = "application/json" not in reply.headers.get("content-type", "")

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: reply)) as client:
            monkeypatch.setattr(gw, "_client", client)
            request = _request(headers, stream, asyncio.Event())
            response = await gw.proxy(request, CHAT[1:])

            async def stop(message):
                assert message["type"] == "http.response.start"
                raise asyncio.CancelledError

            with pytest.raises(asyncio.CancelledError):
                await response(request.scope, request.receive, stop)

    asyncio.run(scenario())
    store.peer.finish_request.assert_awaited_once()
    call = store.peer.finish_request.await_args
    assert call.args[0].forwarded_to_upstream and call.kwargs["total_tokens"] == total
    assert call.kwargs["commit"] == bool(cost)
    assert store.refresh_after_429.call_count == int(b"429" in reply.content)
    log, = store.query_logs()
    assert (log["status_code"], log["error_type"], log["total_tokens"]) == (499, kind, total)
    assert (log["ticket_cost"], log["est_input_tokens"]) == (cost, 6)
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (cost, int(bool(cost)))
        assert conn.execute("SELECT COUNT(*) FROM upstream_attempt_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM quota_grant_leases WHERE state='reserved'").fetchone()[0] == 0


@pytest.mark.parametrize("stream", [True, False])
def test_disconnect_while_waiting_releases_once(store, headers, monkeypatch, stream):
    async def scenario():
        disconnected = asyncio.Event()

        async def blocked(request):
            disconnected.set()
            await asyncio.Event().wait()

        async with httpx.AsyncClient(transport=httpx.MockTransport(blocked)) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(_request(headers, stream, disconnected), CHAT[1:])
            assert response.status_code == 499

    asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.kwargs == {"commit": False, "record_error": False, "total_tokens": 0}
    log, = store.query_logs()
    assert (log["status_code"], log["error_type"], log["ticket_cost"]) == (499, "client_closed", 0)


@pytest.mark.parametrize("stop", [False, True])
def test_tool_only_response_settles_once_even_if_final_send_blocks(store, headers, monkeypatch, stop):
    data = _sse({"choices": [{"delta": {"tool_calls": [{"id": "call_1"}]}}]}, {"usage": USAGE})

    async def scenario():
        disconnected = asyncio.Event()
        request = _request(headers, True, disconnected)

        async def send(message):
            if stop and message.get("more_body") is False:
                disconnected.set()
                await asyncio.Event().wait()

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            await response(request.scope, request.receive, send)

    asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.kwargs == {"commit": True, "record_error": False, "total_tokens": 13}
    log, = store.query_logs()
    assert (log["ticket_cost"], log["status_code"]) == (1, 499 if stop else 200)
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (1, 1)
