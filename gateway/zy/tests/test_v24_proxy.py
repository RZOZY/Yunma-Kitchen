"""V2.4 proxy checks using a local SQLite authority and an in-process upstream."""
import asyncio
import hashlib
import hmac
import json
import sqlite3
import threading
from contextlib import closing
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from anyio.to_thread import current_default_thread_limiter
from fastapi.testclient import TestClient
from starlette.requests import Request

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway.zy.tests.test_v21_phase2_backend import ADMIN, HOST, login_admin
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


def test_dynamic_pool_benchmarks_apply_to_writes_lottery_and_requests(store, headers, upstream):
    assert store.pool_min_benchmarks() == {"carbon": 133333, "neon_pro": 150000}
    snap = dict(limit=500, remaining=500, effective_remaining=500, settled_effective_remaining=500)
    store.save_matrix_snapshots({
        BODY["model"]: dict(snap, min_benchmark_tokens=220000),
        "pg-gemini-4-neon": dict(snap, min_benchmark_tokens=200000),
        "pg-gemini-3.1-pro-preview": dict(snap, min_benchmark_tokens=180000),
    })
    assert store.pool_min_benchmarks() == {"carbon": 220000, "neon_pro": 180000}
    settings = dict(carbon_ticket_tokens=200000, carbon_hard_max=300000, neon_pro_ticket_tokens=180000)
    store.set_settings(settings)
    with pytest.raises(ValueError, match="180000"):
        store.set_settings({"neon_pro_ticket_tokens": 180001})
    assert settings.items() <= store.get_lottery_config().items()
    assert TestClient(gw.app).post(CHAT, headers=headers, json=BODY).status_code == 200
    assert store.peer.finish_request.await_args.args[0].unit_tokens == 200000


def test_admin_tier_quota_proxy_and_reference(store, monkeypatch):
    monkeypatch.setenv("GATEWAY_ADMIN_PASSWORD", "fixture-password")
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "test-only-kitchen-admin-secret")
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", HOST)
    monkeypatch.setattr(store, "refresh_upstream_matrix", AsyncMock())
    monkeypatch.setattr(store.peer, "schedule_notify", Mock())
    admin = login_admin("https://" + HOST)
    path = ADMIN + "tier-quotas"
    carbon = dict(daily_limit=200, daily_token_limit=12_000_000)
    regular = dict(daily_limit=100, daily_token_limit=20_000_000)
    editable = {"carbon": {"ultra": carbon}, "neon": {"pro": regular, "ultra": regular},
                "pro": {"pro": regular, "ultra": dict(regular, daily_token_limit=11_000_000)}}
    quotas = {"Ultra": {"carbon_models": carbon}, "Free": {"neon_models": regular}}
    writes = []

    def handle(req):
        if req.url.path == "/rotation/matrix":
            return httpx.Response(200, json={"tier_quotas": quotas})
        if req.url.path == "/v1beta/models":
            return httpx.Response(200, json={"models": []})
        assert req.url.path == "/rotation/tier-quotas"
        if req.method == "PUT":
            writes.append(json.loads(req.content))
        return httpx.Response(200, json=dict(ok=True, tier_quotas=quotas, editable_quotas=editable))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(gw, "_client", client)
    try:
        assert admin.get(path).json()["editable_quotas"] == editable
        assert admin.put(path, json=editable).status_code == 400
        partial = {"neon": {"pro": {"daily_limit": 101}}}
        assert admin.put(path, json={**partial, "pending_ticket_tokens": {
            "neon_pro_ticket_tokens": 110001}}).status_code == 400
        assert not writes
        store.refresh_upstream_matrix.assert_not_awaited()
        pending = dict(carbon_ticket_tokens=60000, neon_pro_ticket_tokens=110000)
        assert admin.put(path, json=dict(editable_quotas=editable, pending_ticket_tokens=pending)).status_code == 200
        assert writes == [editable]
        store.refresh_upstream_matrix.assert_awaited_once_with(sync_caps=True)
        store.peer.schedule_notify.assert_called_once()
        rows = admin.get(ADMIN + "tier-reference?refresh=1").json()["reference_rows"]
        assert rows[0]["editable"] == {"pro": None, "ultra": carbon}
        assert rows[0]["ultra"] == "200 次 / 12M tok"
        assert rows[1]["free"] == "100 次 / 20M tok"
        assert rows[2]["editable"]["pro"] == dict(daily_limit=50, daily_token_limit=13_000_000)
    finally:
        asyncio.run(client.aclose())


def test_cache_replay_releases_without_upstream_attempt(store, headers, upstream):
    gw.cache_store.take.return_value = {"text": "replay"}
    response = TestClient(gw.app).post(CHAT, headers=headers, json=BODY)
    assert response.headers["X-Gateway-Cache"] == "replay"
    upstream.request.assert_not_awaited()
    store.peer.finish_request.assert_awaited_once()
    reservation = store.peer.finish_request.await_args.args[0]
    assert reservation.released and not reservation.forwarded_to_upstream
    assert not gw._inflight_ops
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


@pytest.fixture
def repeat_headers(store, headers):
    key = store.get_key_by_value(headers["Authorization"].removeprefix("Bearer "))
    store.update_key(key["id"], {"rpm_override": 10})
    return headers


@pytest.mark.parametrize("tail", ["single", "multi", "done", "eof", "gemini", "openai", "error"])
def test_carbon_retry_at_response_tail(store, repeat_headers, monkeypatch, tail):
    stream = tail not in ("single", "multi")
    data = (_sse(OUTPUT, {"usage": USAGE}) if stream else json.dumps({**OUTPUT, "usage": USAGE}).encode())
    if tail == "multi":
        data += b" " * 65536
    if tail == "done":
        data += b"data: [DONE]\n\n"
    if tail == "gemini":
        data = _sse({"candidates": [{"content": {"parts": [{"text": "eclipse"}]}}]},
                    {"candidates": [{"finishReason": "STOP"}]})
    if tail == "openai":
        data += _sse({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    if tail == "error":
        data += _sse({"error": {"code": 502, "message": "interrupted"}})
    monkeypatch.setattr(gw.cache_store, "save", Mock())

    async def scenario():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            first = _request(repeat_headers, stream, asyncio.Event())
            second = _request(repeat_headers, stream, asyncio.Event())
            response = await gw.proxy(first, CHAT[1:])
            assert response.status_code == 200
            if not stream:
                assert int(response.headers["content-length"]) == len(data)

            reserving = asyncio.Event()
            reserve = store.peer.reserve_request

            async def retry_reserve(*args, **kwargs):
                reserving.set()
                return await reserve(*args, **kwargs)

            monkeypatch.setattr(store.peer, "reserve_request", retry_reserve)
            frames = []
            retry = None

            async def send(message):
                nonlocal retry
                if message["type"] != "http.response.body":
                    return
                frames.append((message["body"], message["more_body"]))
                if tail == "eof":
                    complete = not message["more_body"]
                else:
                    complete = b"".join(body for body, _ in frames) == data
                if complete and retry is None:
                    # Enter reservation before the first send returns or settlement can run.
                    retry = asyncio.create_task(gw.proxy(second, CHAT[1:]))
                    await reserving.wait()
                elif retry is None:
                    assert not store.peer._settling

            await response(first.scope, first.receive, send)
            assert retry is not None
            following = await retry
            assert following.status_code == 200
            await following(second.scope, second.receive, AsyncMock())
            if not stream:
                assert frames == [(data[i:i + 65536], i + 65536 < len(data)) for i in range(0, len(data), 65536)]

    asyncio.run(asyncio.wait_for(scenario(), 3))
    assert [log["ticket_cost"] for log in store.query_logs()] == [1, 1]


def test_carbon_retry_during_generation_fails_immediately(store, repeat_headers, monkeypatch):
    async def scenario():
        generating, release = asyncio.Event(), asyncio.Event()

        async def slow_upstream(request):
            generating.set()
            await release.wait()
            return httpx.Response(200, json={**OUTPUT, "usage": USAGE})

        async with httpx.AsyncClient(transport=httpx.MockTransport(slow_upstream)) as client:
            monkeypatch.setattr(gw, "_client", client)
            first = _request(repeat_headers, False, asyncio.Event())
            pending = asyncio.create_task(gw.proxy(first, CHAT[1:]))
            await generating.wait()
            try:
                assert not store.peer._settling
                second = _request(repeat_headers, False, asyncio.Event())
                denied = await asyncio.wait_for(gw.proxy(second, CHAT[1:]), 1)
                assert denied.status_code == 429
                error = json.loads(denied.body)["error"]
                assert error["type"] == "user_carbon_inflight"
                assert error["message"] == "您上一条 4C (pg-gemini-4-carbon) 请求仍在深思生成中，请等待完成或停止后再发（本次不扣饭票）。"
            finally:
                release.set()
                response = await pending
                await response(first.scope, first.receive, AsyncMock())

    asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()


def test_peer_reservation_rechecks_role_after_settlement(store, headers, monkeypatch):
    peer = store.peer
    api_key = headers["Authorization"].removeprefix("Bearer ")
    acquire = Mock()
    monkeypatch.setattr(store, "acquire_quota_slot", acquire)

    async def scenario():
        complete = peer.begin_settlement(api_key)
        pending = asyncio.create_task(peer._reserve_primary(api_key, BODY["model"]))
        await asyncio.sleep(0)
        assert not pending.done()
        monkeypatch.setattr(peer, "is_draw_primary", lambda: False)
        complete()
        with pytest.raises(PermissionError, match="not_primary"):
            await pending
        acquire.assert_not_called()

    asyncio.run(asyncio.wait_for(scenario(), 1))


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("offline", [False, True])
def test_inflight_until_delivery_or_enqueue(store, headers, monkeypatch, stream, offline):
    reserve = store.peer.reserve_request
    deliver = store.peer._deliver
    persist = Mock(wraps=store.peer._persist_intent)
    acknowledge = Mock(wraps=store.peer._acknowledge)
    monkeypatch.setattr(store.peer, "_persist_intent", persist)
    monkeypatch.setattr(store.peer, "_acknowledge", acknowledge)
    monkeypatch.setattr(gw.cache_store, "save", Mock())

    async def tracked_reserve(*args, **kwargs):
        assert list(gw._inflight_ops.values()) == [kwargs["lease_id"]]
        return await reserve(*args, **kwargs)

    async def tracked_delivery(payload):
        assert list(gw._inflight_ops.values()) == [payload["lease_id"]]
        if offline:
            raise httpx.ConnectError("offline")
        return await deliver(payload)

    monkeypatch.setattr(store.peer, "reserve_request", tracked_reserve)
    monkeypatch.setattr(store.peer, "_deliver", tracked_delivery)

    async def scenario():
        reply = (httpx.Response(200, content=_sse(OUTPUT, {"usage": USAGE}) + b"data: [DONE]\n\n")
                 if stream else httpx.Response(200, json={**OUTPUT, "usage": USAGE}))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: reply)) as client:
            monkeypatch.setattr(gw, "_client", client)
            request = _request(headers, stream, asyncio.Event())
            response = await gw.proxy(request, CHAT[1:])
            lease_id = response.settlement.zy_res.lease_id
            assert list(gw._inflight_ops.values()) == [lease_id]
            await response(request.scope, request.receive, AsyncMock())
            assert not gw._inflight_ops
            assert not store.peer._settling
            assert persist.call_count == int(offline)
            acknowledge.assert_not_called()
            assert store.peer.pending_lease_ids() == ({lease_id} if offline else set())
            assert response.settlement.zy_res.committed == (not offline)

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("fault", ["sqlite", "sidecar", "demoted", "standby", "sqlite_link", "sidecar_link"])
def test_deferred_settlement_repairs_log(store, headers, upstream, monkeypatch, fault):
    peer = store.peer
    monkeypatch.setattr(gw.cache_store, "save", Mock())
    sidecar = fault.startswith("sidecar")
    if fault.endswith("_link"):
        link = peer.link_pending_log

        def fail_link_write(lease_id, log_id):
            with monkeypatch.context() as disk:
                if sidecar:
                    disk.setattr(peer, "_save_sidecar", Mock(side_effect=OSError("disk full")))
                else:
                    disk.setattr(store, "_connect", Mock(side_effect=sqlite3.OperationalError("busy")))
                link(lease_id, log_id)
            assert peer._pending_log_links[lease_id] == log_id

        monkeypatch.setattr(peer, "link_pending_log", fail_link_write)

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        res = response.settlement.zy_res

        async def offline(endpoint, payload):
            assert endpoint == "settle-lease"
            assert payload["lease_id"] == res.lease_id
            assert peer.pending_lease_ids() == {res.lease_id}
            raise httpx.ConnectError("offline")

        with monkeypatch.context() as patch:
            post = AsyncMock(side_effect=offline)
            patch.setattr(peer, "_post_peer", post)
            if fault == "standby":
                patch.setattr(peer, "is_draw_primary", lambda: False)
            elif fault == "demoted":
                patch.setattr(peer, "_settle_local", Mock(return_value=None))
            else:
                patch.setattr(store, "settle_lease", Mock(side_effect=sqlite3.OperationalError("busy")))
                if sidecar:
                    patch.setattr(peer, "_enqueue", Mock(side_effect=sqlite3.OperationalError("busy")))
            await response(request.scope, request.receive, AsyncMock())
            assert post.await_count == int(fault in ("demoted", "standby"))

        assert not peer._settling
        assert peer.pending_lease_ids() == {res.lease_id}
        assert peer._sidecar_path(res.lease_id).exists() == sidecar
        assert not res.committed and store.query_logs()[0]["ticket_cost"] == 0
        await peer.retry_settlements()
        assert not peer.pending_lease_ids()
        assert not peer._pending_log_links
        assert res.committed and store.query_logs()[0]["ticket_cost"] == 1

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("still_full", [False, True])
def test_memory_settlement_survives_boot_release_and_repairs_log(store, headers, upstream, monkeypatch, still_full):
    peer = store.peer
    monkeypatch.setattr(peer, "node_boot_seq", 1)
    monkeypatch.setattr(gw.cache_store, "save", Mock())

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        res = response.settlement.zy_res
        with monkeypatch.context() as disk:
            disk.setattr(peer, "_enqueue", Mock(side_effect=sqlite3.OperationalError("database or disk is full")))
            disk.setattr(peer, "_save_sidecar", Mock(side_effect=OSError("disk full")))
            with monkeypatch.context() as writer:
                writer.setattr(store, "settle_lease", Mock(side_effect=sqlite3.OperationalError("busy")))
                await response(request.scope, request.receive, AsyncMock())
            assert peer.pending_lease_ids() == {res.lease_id}
            assert res.lease_id in peer.snapshot()["pending_lease_ids"]
            assert peer._memory_pending[res.lease_id]["local_log_id"]
            store.release_current_boot()
            assert not res.released and not res.committed
            if still_full:
                await peer.retry_settlements(limit=1)
        if not still_full:
            await peer.retry_settlements()
        assert res.committed and store.query_logs()[0]["ticket_cost"] == 1
        assert not peer._memory_pending and not peer.pending_lease_ids()

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("log_first", [True, False])
def test_replay_during_request_logging_preserves_cost(store, headers, upstream, monkeypatch, log_first):
    peer = store.peer

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        res = response.settlement.zy_res
        loop = asyncio.get_running_loop()
        paused, resume = asyncio.Event(), threading.Event()
        target = store if log_first else response.settlement
        method = "record_log" if log_first else "_record_log"
        original = getattr(target, method)
        acknowledge = peer._acknowledge
        observed = []

        def pause_log(**fields):
            loop.call_soon_threadsafe(paused.set)
            assert resume.wait(2)
            return original(**fields)

        def ack(payload, result):
            if log_first:
                # Replay has reached acknowledgement while record_log is paused.
                acquired = store._lock.acquire(blocking=False)
                if acquired:
                    store._lock.release()
                observed.append(not acquired)
                resume.set()
            acknowledge(payload, result)
            observed.append(res.committed)

        monkeypatch.setattr(target, method, pause_log)
        monkeypatch.setattr(peer, "_acknowledge", ack)
        monkeypatch.setattr(peer, "_settle_local", Mock(return_value=None))
        monkeypatch.setattr(peer, "_post_peer", AsyncMock(side_effect=httpx.ConnectError("offline")))
        sender = asyncio.create_task(response(request.scope, request.receive, AsyncMock()))
        try:
            await paused.wait()
            peer._post_peer.side_effect = None
            peer._post_peer.return_value = {"state": "committed", "actual_cost": 1}
            await peer.retry_settlements()
        finally:
            resume.set()
            await sender
        assert observed == ([True, True] if log_first else [True])
        assert not peer.pending_lease_ids()
        assert store.query_logs()[0]["ticket_cost"] == 1

    asyncio.run(asyncio.wait_for(scenario(), 4))


@pytest.mark.parametrize("cancel_worker", [False, True])
def test_repeated_cancellation_waits_for_durable_fallback(store, headers, upstream, monkeypatch, cancel_worker):
    peer = store.peer
    monkeypatch.setattr(peer, "_deliver", AsyncMock(side_effect=sqlite3.OperationalError("busy")))

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        settlement = response.settlement
        lease_id = settlement.zy_res.lease_id
        limiter = current_default_thread_limiter()
        monkeypatch.setattr(limiter, "total_tokens", 1)
        async with limiter:
            sender = asyncio.create_task(response(request.scope, request.receive, AsyncMock()))
            while not limiter.statistics().tasks_waiting:
                await asyncio.sleep(0)
            for _ in range(3):
                sender.cancel()
                if cancel_worker:
                    settlement._task.cancel()
                await asyncio.sleep(0)
                assert not settlement._task.done()
                assert peer._settling and lease_id in gw._inflight_ops.values()
                assert not peer.pending_lease_ids()
        with pytest.raises(asyncio.CancelledError):
            await sender
        assert peer.pending_lease_ids() == {lease_id}
        assert not peer._settling and not gw._inflight_ops

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_standby_reserve_cancellation_persists_release_intent(store, headers, monkeypatch):
    peer = store.peer
    key = headers["Authorization"].removeprefix("Bearer ")
    lease_id = "standby-cancel-lease-1"
    monkeypatch.setattr(peer, "is_draw_primary", lambda: False)
    monkeypatch.setattr(peer, "_post_peer", AsyncMock(side_effect=httpx.ReadTimeout("lost reply")))

    async def scenario():
        limiter = current_default_thread_limiter()
        monkeypatch.setattr(limiter, "total_tokens", 1)
        async with limiter:
            reserve = asyncio.create_task(
                peer.reserve_request(key, BODY["model"], request_body=json.dumps(BODY).encode(), lease_id=lease_id)
            )
            while not limiter.statistics().tasks_waiting:
                await asyncio.sleep(0)
            for _ in range(3):
                reserve.cancel()
                await asyncio.sleep(0)
                assert not reserve.done()
                assert not peer.pending_lease_ids()
        with pytest.raises(asyncio.CancelledError):
            await reserve
        assert peer.pending_lease_ids() == {lease_id}

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("failure", ["cancel_before_output", "cancel_after_output", "finish_error"])
def test_failed_settlement_retains_delivered_output_before_release(store, headers, upstream, monkeypatch, failure):
    peer = store.peer
    retain = peer.retain_unsettled
    delivered = failure != "cancel_before_output"

    def retain_while_owned(payload):
        assert peer._settling and payload["lease_id"] in gw._inflight_ops.values()
        retain(payload)

    monkeypatch.setattr(peer, "retain_unsettled", retain_while_owned)

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        response.spool.close()
        settlement = response.settlement
        settlement.begin_tail(response.api_key)
        if delivered:
            settlement.delivered()
        if failure == "finish_error":
            peer.finish_request.side_effect = RuntimeError("settlement failed")
            with pytest.raises(RuntimeError, match="settlement failed"):
                await settlement.settle_once()
        else:
            caller = asyncio.create_task(settlement.settle_once())
            await asyncio.sleep(0)  # Task published, but _finish has not run yet.
            settlement._task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await caller
            peer.finish_request.assert_not_awaited()
        assert not peer._settling and not gw._inflight_ops
        res = settlement.zy_res
        assert peer._memory_pending[res.lease_id] == {
            "lease_id": res.lease_id, "state": "committed" if delivered else "released", "forwarded": True,
            "record_error": False, "total_tokens": USAGE["total_tokens"],
        }
        await peer.retry_settlements()
        assert (res.committed if delivered else res.released) and not peer.pending_lease_ids()

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_finish_request_writer_contention_keeps_loop_running(store, headers, monkeypatch):
    peer = store.peer

    async def scenario():
        key = headers["Authorization"].removeprefix("Bearer ")
        res = (await peer.reserve_request(key, BODY["model"], request_body=json.dumps(BODY).encode())).reservation
        loop = asyncio.get_running_loop()
        held, release = asyncio.Event(), threading.Event()

        def hold_writer():
            with store._lock:
                loop.call_soon_threadsafe(held.set)
                return release.wait(2)

        def check_role():
            with store._lock:
                return True

        monkeypatch.setattr(peer, "is_draw_primary", check_role)
        writer = asyncio.create_task(asyncio.to_thread(hold_writer))
        await held.wait()
        try:
            finish = asyncio.create_task(peer.finish_request(res, False))
            await asyncio.sleep(0)
            assert not writer.done()
            await asyncio.wait_for(finish, 1)
            assert peer._sidecar_path(res.lease_id).exists()
        finally:
            release.set()
            assert await writer

    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_inflight_removed_on_reservation_error_and_denial(store, headers, upstream):
    def fail(*args, **kwargs):
        assert len(gw._inflight_ops) == 1
        raise RuntimeError("reserve failed")

    store.peer.reserve_request.side_effect = fail
    client = TestClient(gw.app)
    with pytest.raises(RuntimeError, match="reserve failed"):
        client.post(CHAT, headers=headers, json=BODY)
    assert not gw._inflight_ops
    store.peer.reserve_request.side_effect = None
    store.peer.reserve_request.return_value = db.AccessDecision(False, 429, "rpm_limit_exceeded", "busy")
    assert client.post(CHAT, headers=headers, json=BODY).status_code == 429
    assert not gw._inflight_ops
    upstream.request.assert_not_awaited()


def test_generator_exit_without_asgi_send_keeps_usage_but_releases(store, headers, monkeypatch):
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
    assert (log["status_code"], log["total_tokens"], log["ticket_cost"]) == (499, 13, 0)


TWO_TICKET_USAGE = {"prompt_tokens": 6, "completion_tokens": 39995, "total_tokens": 40001}


@pytest.mark.parametrize(("reply", "total"), [
    (httpx.Response(200, json={**OUTPUT, "usage": TWO_TICKET_USAGE}), 40001),
    (httpx.Response(200, content=_sse({"choices": [{"delta": {"reasoning_content": "thought"}}]},
                                     {"usage": {"total_tokens": 8}}, {"usage": TWO_TICKET_USAGE})),
     40001),
    (httpx.Response(200, content=_sse({"candidates": [{"content": {"parts": [{"thoughtSignature": "x"}]}}]},
                                     {"usageMetadata": {"totalTokenCount": 9}})), 9),
    (httpx.Response(200, content=_sse(OUTPUT, {"usage": USAGE}, {"error": {"code": 429}})), 13),
])
def test_stop_at_headers_never_charges(store, headers, monkeypatch, reply, total):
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
    assert call.kwargs["commit"] is False
    assert store.refresh_after_429.call_count == int(b"429" in reply.content)
    log, = store.query_logs()
    assert (log["status_code"], log["error_type"], log["total_tokens"]) == (499, "client_closed", total)
    assert (log["ticket_cost"], log["est_input_tokens"]) == (0, 6)
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (0, 0)
        assert conn.execute("SELECT COUNT(*) FROM upstream_attempt_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM quota_grant_leases WHERE state='reserved'").fetchone()[0] == 0


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("failure", [OSError, asyncio.CancelledError])
def test_failed_first_content_send_is_free(store, headers, monkeypatch, stream, failure):
    data = (_sse({"choices": [{"delta": {"role": "assistant"}}]}, OUTPUT)
            if stream else json.dumps(OUTPUT).encode())

    async def scenario():
        request = _request(headers, stream, asyncio.Event())

        async def send(message):
            if b"solar eclipse" in message.get("body", b""):
                raise failure("client closed")

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            with pytest.raises(failure):
                await response(request.scope, request.receive, send)

    asyncio.run(scenario())
    assert not store.peer._settling
    assert not store.peer.finish_request.await_args.kwargs["commit"]
    assert store.query_logs()[0]["ticket_cost"] == 0


@pytest.mark.parametrize("mode", ["fixed", "stream", "watcher", "watcher_fixed", "completed"])
def test_disconnect_during_send_drain(store, headers, monkeypatch, mode):
    stream = mode in ("stream", "watcher")
    data = _sse(OUTPUT) if stream else json.dumps(OUTPUT).encode()

    async def scenario():
        closed = asyncio.Event()
        request = _request(headers, stream, closed)

        class Cycle:
            disconnected = response_complete = False

            async def send(self, message):
                if message.get("body"):
                    await asyncio.sleep(0)  # flow.drain()
                    self.disconnected = True
                    if mode == "completed":
                        self.response_complete = True
                        closed.set()
                        await asyncio.sleep(0)

        cycle = Cycle()

        async def wrapped(message):
            await wrapped.__wrapped__(message)

        wrapped.__wrapped__ = cycle.send

        async def middleware(message):
            await wrapped(message)

        async def watcher_only(message):
            if message.get("body"):
                closed.set()
                await asyncio.sleep(0)

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            await response(request.scope, request.receive, watcher_only if mode.startswith("watcher") else middleware)
            assert response.settlement.client_received_meaningful_output == (mode == "completed")

    asyncio.run(asyncio.wait_for(scenario(), 3))
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == ((200, 1) if mode == "completed" else (499, 0))
    assert not store.peer._settling and not gw._inflight_ops


@pytest.mark.parametrize(("body_obj", "expected_commit"), [
    ({"choices": [{"message": {"content": "A" * 65540}}], "usage": USAGE}, True),
    ({"choices": [{"message": {"content": "\f" + " " * 65536 + "OK"}, "meta": {"text": "ignored"}}], "usage": USAGE}, False),
    ({"choices": [{"message": {"tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "a", "arguments": "{}"}},
        {"id": "call_2", "type": "function", "function": {"name": "b", "arguments": "x" * 66000}},
    ]}}], "usage": USAGE}, True),
])
def test_non_stream_multi_chunk_charges_after_first_chunk_delivered(
    store, headers, monkeypatch, body_obj, expected_commit,
):
    large = json.dumps(body_obj).encode()

    async def scenario():
        request = _request(headers, False, asyncio.Event())
        sent_chunks = 0

        async def send(message):
            nonlocal sent_chunks
            if message["type"] == "http.response.body":
                sent_chunks += 1
                if sent_chunks == 2:
                    raise OSError("client closed on tail")

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=large))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            with pytest.raises(OSError):
                await response(request.scope, request.receive, send)
            assert response.settlement.client_received_meaningful_output is expected_commit

    asyncio.run(asyncio.wait_for(scenario(), 3))
    assert store.peer.finish_request.await_args.kwargs["commit"] is expected_commit
    assert store.query_logs()[0]["ticket_cost"] == int(expected_commit)


COMBINED_DONE = b'data: {"choices":[{"delta":{"content":"hi"}}]}\ndata: [DONE]\n\n'


def test_combined_sse_done_is_forwarded_unbilled_on_completion(store, headers, monkeypatch):
    async def scenario():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=COMBINED_DONE))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            request = _request(headers, True, asyncio.Event())
            response = await gw.proxy(request, CHAT[1:])
            send = AsyncMock()
            await response(request.scope, request.receive, send)
            bodies = [call.args[0]["body"] for call in send.await_args_list if call.args[0].get("body")]
            assert bodies[0] == COMBINED_DONE
            assert b'"error"' in bodies[1]
            assert bodies[2:] == [b"data: [DONE]\n\n"]
            assert not response.settlement.client_received_meaningful_output
            assert response.settlement.meaningful_output_bytes == 0

    asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.kwargs["commit"] is False
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == (502, 0)


async def _deliver_sse(headers, monkeypatch, upstream_body):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=upstream_body))
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(gw, "_client", client)
        request = _request(headers, True, asyncio.Event())
        response = await gw.proxy(request, CHAT[1:])
        send = AsyncMock()
        await response(request.scope, request.receive, send)
        assert response.settlement.client_received_meaningful_output
        return [call.args[0]["body"] for call in send.await_args_list if call.args[0].get("body")]


def test_cr_only_event_delivered_before_upstream_error(store, headers, monkeypatch):
    event = _sse(OUTPUT).replace(b"\n", b"\r")

    async def upstream_body():
        yield event
        raise httpx.ReadError("interrupted")

    bodies = asyncio.run(_deliver_sse(headers, monkeypatch, upstream_body()))
    assert bodies[0] == event
    assert b"Upstream stream interrupted" in bodies[1]
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == (502, 1)


def test_split_crlf_consumes_only_the_final_lf(store, headers, monkeypatch):
    first = b'data: {"choices":\r'
    second = b'\ndata: [{"delta":{"content":"hi"}}]}\r\n\r'
    done = b"data: [DONE]\n\n"

    async def upstream_body():
        yield first
        yield second
        yield b"\n"
        yield done

    assert asyncio.run(_deliver_sse(headers, monkeypatch, upstream_body())) == [first + second + b"\n", done]
    assert store.query_logs()[0]["ticket_cost"] == 1


@pytest.mark.parametrize("chunks", [
    pytest.param((_sse(OUTPUT), b"data: [DONE]\n\n"), id="done"),
    pytest.param((_sse(OUTPUT), b"id: 1\ndata: [DONE]\n\n"), id="id-done"),
    pytest.param((b'data: {"choices":\ndata: [{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n',),
                 id="multiline-json"),
    pytest.param((b'id: 1\ndata: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n',),
                 id="id-json"),
    pytest.param(('data: {"choices":[{"delta":{"content":"a\u2028b"}}]}\n\ndata: [DONE]\n\n'.encode(),),
                 id="unicode-separator"),
    pytest.param((_sse(OUTPUT).replace(b"\n", b"\r") + b"data: [DONE]\r\r",), id="cr-only"),
    pytest.param((b"x-custom: 1\n" + _sse(OUTPUT),), id="extension-field"),
    pytest.param((b" data: [DONE]\n\n", _sse(OUTPUT)), id="indented-done"),
    pytest.param((b"\xef\xbb\xbf" + _sse(OUTPUT),), id="stream-start-bom"),
])
def test_sse_delivers_and_charges_one_ticket(store, headers, monkeypatch, chunks):
    async def upstream_body():
        for chunk in chunks:
            yield chunk

    bodies = asyncio.run(_deliver_sse(headers, monkeypatch, upstream_body()))
    assert b"".join(bodies) == b"".join(chunks).removeprefix(b"\xef\xbb\xbf")
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.kwargs["commit"] is True
    assert store.query_logs()[0]["ticket_cost"] == 1


def test_delayed_sse_strips_upstream_bom_after_gateway_ping(store, headers, monkeypatch):
    monkeypatch.setattr(gw, "GRACE", 0.01)

    async def scenario():
        ping_received = asyncio.Event()
        bodies = []

        async def upstream_body():
            await ping_received.wait()
            yield b"\xef\xbb\xbf" + _sse(OUTPUT) + b"data: [DONE]\n\n"

        async def send(message):
            if body := message.get("body"):
                bodies.append(body)
                if body == b": ping\n\n":
                    ping_received.set()

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=upstream_body()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            request = _request(headers, True, asyncio.Event())
            response = await gw.proxy(request, CHAT[1:])
            await response(request.scope, request.receive, send)
            assert bodies == [b": ping\n\n", _sse(OUTPUT), b"data: [DONE]\n\n"]
            assert response.settlement.client_received_meaningful_output

    asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == (200, 1)


@pytest.mark.parametrize(("preamble", "frame"), [
    pytest.param(b"", COMBINED_DONE, id="combined-done"),
    pytest.param(b": ping\n\n", b"\xef\xbb\xbfdata: [DONE]\n\n", id="mid-stream-bom-done"),
    pytest.param(b"", b" " + _sse(OUTPUT), id="indented"),
    pytest.param(b"", b"event: metadata\n " + _sse(OUTPUT), id="indented-after-metadata"),
    pytest.param(b"", b'data: {"choices":[{"delta":{"content":"hello"}}]}\ndata: invalid\n\n',
                 id="invalid-combined-event"),
    pytest.param(b": ping\n\n", b"\xef\xbb\xbf" + _sse(OUTPUT), id="mid-stream-bom"),
    pytest.param(b"", b"\xef\xbb\xbf" * 2 + _sse(OUTPUT), id="double-bom"),
])
def test_disconnect_after_ignored_sse_data_is_free(store, headers, monkeypatch, preamble, frame):
    expected_frame = frame if preamble else frame.removeprefix(b"\xef\xbb\xbf")

    async def upstream_body():
        yield preamble + frame
        await asyncio.Event().wait()  # Keep the stream open until the client disconnects.

    async def scenario():
        disconnected = asyncio.Event()
        request = _request(headers, True, disconnected)

        async def send(message):
            if message.get("body") == expected_frame:
                disconnected.set()

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=upstream_body()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            await response(request.scope, request.receive, send)
            assert not response.settlement.client_received_meaningful_output

    asyncio.run(asyncio.wait_for(scenario(), 3))
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == (499, 0)


def test_disconnect_after_thought_excludes_unsent_bytes(store, headers, monkeypatch):
    data = _sse({"candidates": [{"content": {"parts": [{"thought": True, "text": "思考"}]}}]}, OUTPUT)

    async def scenario():
        request = _request(headers, True, asyncio.Event())

        async def send(message):
            if b"solar eclipse" in message.get("body", b""):
                raise OSError("client closed")

        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            response = await gw.proxy(request, CHAT[1:])
            with pytest.raises(OSError):
                await response(request.scope, request.receive, send)
            assert response.settlement.meaningful_output_bytes == 6

    asyncio.run(scenario())
    assert store.peer.finish_request.await_args.kwargs == {"commit": True, "record_error": False, "total_tokens": 10}


@pytest.mark.parametrize(("output", "usage", "status", "completion"), [
    ({"choices": [{"delta": {"reasoning_content": "思" * 40000, "content": "abc"}}]},
     {"usage": USAGE}, 504, 40001),
    ({"candidates": [{"content": {"parts": [{"thought": True, "text": "思考"}, {"text": "abc"}]}}]},
     {"usageMetadata": {"promptTokenCount": 6, "candidatesTokenCount": 3, "thoughtsTokenCount": 8}}, 502, 11),
    (OUTPUT, {"usage": {"completion_tokens": 11, "reasoning_tokens": 8}}, 502, 19),
    (OUTPUT, {"usage": {"prompt_tokens": 6, "completion_tokens": 11, "reasoning_tokens": 8,
                        "total_tokens": 17}}, 502, 11),
    (OUTPUT, {"usage": {"completion_tokens": 11, "completion_tokens_details": {"reasoning_tokens": 8}}},
     504, 11),
])
def test_partial_delivery_charges_and_records_error(store, headers, monkeypatch, output, usage, status, completion):
    store.set_settings({"carbon_ticket_tokens": 40000})
    data = _sse(output, usage, {"error": {"code": status, "message": "interrupted"}})

    async def scenario():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(gw, "_client", client)
            request = _request(headers, True, asyncio.Event())
            response = await gw.proxy(request, CHAT[1:])
            await response(request.scope, request.receive, AsyncMock())

    asyncio.run(scenario())
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.kwargs == {
        "commit": True, "record_error": True, "total_tokens": 8 + completion}
    log, = store.query_logs()
    assert (log["status_code"], log["ticket_cost"]) == (status, 2 if completion > 40000 else 1)
    with closing(store._connect()) as conn:
        assert tuple(conn.execute("SELECT success_count,error_count FROM daily_usage").fetchone()) == (0, 1)
        assert conn.execute("SELECT total_used FROM api_keys").fetchone()[0] == 1
        assert conn.execute("SELECT used_valid FROM quota_grants").fetchone()[0] == log["ticket_cost"]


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


def test_pre_handoff_disconnect_releases_lease_when_spool_close_fails(store, headers, upstream, monkeypatch):
    tempfiles = Mock()
    tempfiles.SpooledTemporaryFile.return_value.close.side_effect = OSError("spool close failed")
    monkeypatch.setattr("gateway._gw.proxy_keepalive.tempfile", tempfiles)

    async def scenario():
        disconnected = asyncio.Event()

        async def blocked(*args, **kwargs):
            disconnected.set()
            await asyncio.Event().wait()

        upstream.request.side_effect = blocked
        await gw.proxy(_request(headers, False, disconnected), CHAT[1:])

    with pytest.raises(OSError, match="spool close failed"):
        asyncio.run(asyncio.wait_for(scenario(), 3))
    store.peer.finish_request.assert_awaited_once()
    assert store.peer.finish_request.await_args.args[0].released
    assert not gw._inflight_ops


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
