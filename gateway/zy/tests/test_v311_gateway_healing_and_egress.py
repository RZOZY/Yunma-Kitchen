"""Ring 4 gateway notifications and read-only Mihomo status, entirely in process."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway._gw.proxy_keepalive import _Events, _ProxySettlement
from gateway.zy import db, mihomo_mgr as mgr, routes
from gateway.zy._db import capacity
from gateway.zy._mihomo.config_builder import LAN_RULES, _google_rules
from gateway.zy._routes.admin_mihomo import register_routes

HEADER = "X-AiStudio-Pool-State-Version"
STATUS = "/__zy/admin/mihomo/status"


def observe(store, token, *, status=200, stream=False):
    reply = httpx.Response(status, headers={} if token is None else {HEADER.lower(): token})
    settlement = _ProxySettlement(store, None, "test", "", "", 0, b"", "openai", stream)
    settlement.observe_response(reply)
    return settlement


def test_pool_version_watermark_across_streams_and_epochs():
    store = SimpleNamespace(refresh_after_429=Mock())
    for token, calls in [
        ("start:0", 1), ("start:0", 1), ("start:11", 2), ("start:9", 2), ("start:11", 2),
        ("restarted:0", 3), ("restarted:1", 4), ("0", 5), ("2", 6), ("1", 6), ("2", 6),
    ]:
        observe(store, token, stream=bool(calls % 2))
        assert store.refresh_after_429.call_count == calls, token
    assert store._pool_state_version == ("", 2)
    for token in (None, "", "epoch:", ":5", "bad", "1:2:3", "-2", "epoch:-1", "3, 4", "x:1.5"):
        observe(store, token)
    assert store.refresh_after_429.call_count == 6
    assert store._pool_state_version == ("", 2)
    other = SimpleNamespace(refresh_after_429=Mock())
    observe(other, "2")
    other.refresh_after_429.assert_called_once_with()


def test_429_and_version_share_one_notification_per_response():
    store = SimpleNamespace(refresh_after_429=Mock())
    for i, token in enumerate(("a:10", "a:10", "a:5", None), 1):
        settlement = observe(store, token, status=429, stream=True)
        settlement.observe_status(429)
        assert store.refresh_after_429.call_count == i
    observe(store, "a:10")
    assert store.refresh_after_429.call_count == 4


def test_sse_429_after_success_headers_is_a_new_signal():
    store = SimpleNamespace(refresh_after_429=Mock())
    settlement = observe(store, "a:2", stream=True)
    store.refresh_after_429.assert_called_once_with()
    settlement.observe_status(429)
    settlement.observe_status(429)
    assert store.refresh_after_429.call_count == 2


def test_sse_private_pool_version_refreshes_after_success_headers():
    store = SimpleNamespace(refresh_after_429=Mock())
    settlement = observe(store, "a:2", stream=True)
    public = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
    private = b': zy-upstream-meta {"pool_state_version":"a:3"}\n'

    async def scenario():
        events = _Events(settlement)
        await events.feed(public + private[:25])
        assert events.queue.get_nowait()[0] == public
        store.refresh_after_429.assert_called_once_with()
        await events.feed(private[25:] + b"\n")
        assert events.queue.empty()
        assert settlement.upstream.pool_state_version == "a:3"
        assert store._pool_state_version == ("a", 3)
        assert store.refresh_after_429.call_count == 2
        await events.feed(private + public)
        assert events.queue.get_nowait()[0] == public
        await events.feed(b': zy-upstream-meta {"pool_state_version":4}\n\n')
        assert events.queue.empty()
        assert settlement.upstream.pool_state_version == "a:3"
        assert store.refresh_after_429.call_count == 2

    asyncio.run(scenario())


def test_real_passthrough_json_and_sse_share_store(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GATEWAY_PEER_URL", raising=False)
    store = db.ZyStore(tmp_path / "gateway.db", data_dir=tmp_path)
    store.set_settings({"mihomo_proxy_enabled": "0", "admin_discord_id": "454512"})
    _, key = store.issue_or_get_discord_key(discord_id="454512", username="admin")
    monkeypatch.setattr(db, "_GLOBAL_STORE", store)
    monkeypatch.setattr(store, "refresh_after_429", Mock())
    monkeypatch.setattr(gw.zy_discord_auth, "maybe_schedule_background_reverify", Mock())
    monkeypatch.setattr(gw.log_store, "record", Mock())
    monkeypatch.setattr(gw.cache_store, "take", Mock(return_value=None))
    monkeypatch.setattr(gw.cache_store, "save", Mock())
    count = "/v1beta/models/gemini-4-carbon:countTokens"
    replies = iter([
        httpx.Response(200, headers={HEADER: "a:2"}, json={"data": []}),
        httpx.Response(200, headers={HEADER: "a:3"}, json={"choices": [{"message": {"content": "ok"}}]}),
        httpx.Response(200, headers={HEADER: "a:4"}, content=(
            b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
        )),
        httpx.Response(200, headers={HEADER: "a:3"}, json={"data": []}),
        httpx.Response(429, headers={HEADER: "b:0"}, json={"error": "slow down"}),
    ])
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: next(replies)))
    monkeypatch.setattr(gw, "_client", upstream)
    client = TestClient(gw.app, headers={"Authorization": "Bearer " + key["key_value"],
                                         "User-Agent": "SillyTavern/1.12"})
    try:
        assert client.post(count, json={}).status_code == 200
        assert store.refresh_after_429.call_count == 1
        for stream in (False, True):
            result = client.post("/v1/chat/completions", json={
                "messages": [{"role": "user", "content": "hello"}], "model": "external-model", "stream": stream,
            })
            assert result.status_code == 200 and "ok" in result.text
            assert store.refresh_after_429.call_count == 2 + int(stream)
        assert client.post(count, json={}).status_code == 200
        assert store.refresh_after_429.call_count == 3
        assert client.post(count, json={}).status_code == 429
        assert store.refresh_after_429.call_count == 4
        assert store._pool_state_version == ("b", 0)
    finally:
        client.close()
        asyncio.run(upstream.aclose())


@pytest.fixture
def matrix(monkeypatch):
    store = capacity.CapacityMixin()
    store._last_429_refresh = float("-inf")
    store._matrix_task = None
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(capacity, "time", SimpleNamespace(monotonic=lambda: clock.now))

    async def sleep(delay):
        clock.now += delay
        await asyncio.sleep(0)

    sleeper = AsyncMock(side_effect=sleep)
    monkeypatch.setattr(capacity, "asyncio", SimpleNamespace(create_task=asyncio.create_task, sleep=sleeper))
    return store, clock, sleeper


def test_burst_after_completed_refresh_waits_only_remaining_window(matrix):
    store, clock, sleeper = matrix
    samples = []

    async def sample(*, sync_caps):
        samples.append((clock.now, store._pool_state_version, sync_caps))

    store.set_matrix_refresher(sample)

    async def scenario():
        observe(store, "e:1")
        await store._matrix_task
        clock.now += 2
        observe(store, "e:2")
        worker = store._matrix_task
        await asyncio.sleep(0)  # The worker is waiting for its deadline.
        for version in range(3, 21):
            observe(store, f"e:{version}")
            assert store._matrix_task is worker
        await worker

    asyncio.run(scenario())
    sleeper.assert_awaited_once_with(3)
    assert samples == [(100, ("e", 1), True), (105, ("e", 20), True)]


def test_synchronous_429_burst_schedules_only_one_followup(matrix):
    store, clock, sleeper = matrix
    samples = []

    async def sample(*, sync_caps):
        samples.append(clock.now)

    store.set_matrix_refresher(sample)

    async def scenario():
        for _ in range(10):
            store.refresh_after_429()
        await store._matrix_task

    asyncio.run(scenario())
    assert samples == [100, 105]
    sleeper.assert_awaited_once_with(5)


def test_failed_trailing_refresh_retries_then_accepts_same_version(matrix):
    store, clock, sleeper = matrix
    samples = []
    synced = []

    async def sample(*, sync_caps):
        samples.append((clock.now, store._pool_state_version, sync_caps))
        synced.append(store._synced_pool_version)
        if len(samples) == 1:
            observe(store, "a:2")
        elif len(samples) <= 5:
            observe(store, "a:2")  # Duplicates must not add work during retries.
            raise RuntimeError("trailing refresh failed")

    store.set_matrix_refresher(sample)

    async def scenario():
        observe(store, "a:1")
        worker = store._matrix_task
        await worker
        assert samples == [(100, ("a", 1), True)] + [(t, ("a", 2), True) for t in (105, 110, 120, 135)]
        assert synced == [None] + [("a", 1)] * 4
        assert [call.args[0] for call in sleeper.await_args_list] == [5, 5, 10, 15]
        assert store._synced_pool_version == ("a", 1)
        assert store._pool_state_version == ("a", 2)
        assert store._matrix_refresh_pending
        observe(store, "a:1")
        assert store._matrix_task is worker
        observe(store, "a:2")
        retry = store._matrix_task
        assert retry is not worker
        await retry
        assert len(samples) == 6
        assert store._synced_pool_version == ("a", 2)
        assert not store._matrix_refresh_pending
        observe(store, "a:2")
        assert store._matrix_task is retry

    asyncio.run(scenario())


@pytest.mark.parametrize("duration,wait", [(1, 4), (5, 0), (8, 0)])
def test_inflight_burst_is_serialized_and_trailing_refresh_can_latch_again(matrix, duration, wait):
    store, clock, sleeper = matrix
    samples = []

    async def sample(*, sync_caps):
        samples.append((clock.now, store._pool_state_version))
        if len(samples) == 1:
            clock.now += duration
            for i in range(2, 10):
                observe(store, f"a:{i}")
            await asyncio.sleep(0)
            raise RuntimeError("first refresh failed")
        if len(samples) == 2:
            observe(store, "b:0")
            observe(store, "b:1")

    store.set_matrix_refresher(sample)

    async def scenario():
        observe(store, "a:1")
        worker = store._matrix_task
        await worker
        assert store._matrix_task is worker

    asyncio.run(scenario())
    second = 100 + max(5, duration)
    assert samples == [(100, ("a", 1)), (second, ("a", 9)), (second + 5, ("b", 1))]
    assert [call.args[0] for call in sleeper.await_args_list] == ([wait] if wait else []) + [5]


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIHOMO_SECRET", "test")
    monkeypatch.setattr(mgr, "_READER_STARTED_AT", 800.0)
    monkeypatch.setattr(mgr, "time", SimpleNamespace(time=lambda: 1000.0))
    monkeypatch.setattr(mgr, "_LAST_TRAFFIC_SAMPLE", mgr._LAST_TRAFFIC_SAMPLE.copy())
    monkeypatch.setattr(mgr, "_SPEED_HISTORY", mgr._SPEED_HISTORY.copy())
    store = SimpleNamespace(peer=SimpleNamespace(root=tmp_path), get_setting=lambda key, default: default)
    monkeypatch.setattr(routes, "get_store", lambda: store)
    gate = tmp_path / "mihomo" / "egress_gate.json"
    gate.parent.mkdir()
    rules = []
    for rule in [*LAN_RULES, *_google_rules("main")]:
        kind, payload, target = rule.split(",")[:3]
        rules.append({"type": kind, "payload": payload, "proxy": target})
    proxies = {
        "main": {"type": "Selector", "all": ["TW-1", "US"], "now": "TW-1"},
        "Google": {"type": "Selector", "all": ["main"], "now": "main"},
        "Gemini auto": {"type": "URLTest", "all": ["TW-1", "台湾-2"], "now": "台湾-2"},
        "Google mixed": {"type": "Fallback", "all": ["TW-1", "US"], "now": "TW-1"},
        "mixed": {"type": "Selector", "all": ["Google mixed"], "now": "Google mixed"},
        "foreign": {"type": "Selector", "all": ["US"], "now": "US"},
        "invalid": {"type": "Selector", "all": ["US"], "now": "TW-1"},
        "cycle": {"type": "Selector", "all": ["cycle"], "now": "cycle"},
        "TW-1": {"type": "Shadowsocks"}, "台湾-2": {"type": "Shadowsocks"}, "US": {"type": "Shadowsocks"},
    }
    replies = {"/proxies": {"proxies": proxies}, "/configs": {"mode": "rule"},
               "/connections": {}, "/version": {}, "/rules": {"rules": rules}}
    requests = []

    def controller(request):
        requests.append((request.method, request.url.path))
        payload = replies[request.url.path]
        if isinstance(payload, Exception):
            raise payload
        return httpx.Response(200, json=payload)

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(controller))
    deps = SimpleNamespace(require_admin_api=lambda request: None, get_http_client=lambda: upstream)
    app = FastAPI()
    register_routes(app, deps)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, gate=gate, store=store, deps=deps, replies=replies, requests=requests)
    asyncio.run(upstream.aclose())


@pytest.mark.parametrize("updated,started,blocked,config,ok", [
    (1000, 800, False, False, True),
    (880, 800, False, False, True),
    (879.99, 800, False, False, False),
    (950, 950, False, False, True),
    (949.99, 950, False, False, False),
    (1000.01, 800, False, False, False),
    (0, 0, False, False, False),
    (995, 800, True, False, False),
    (995, 800, False, True, False),
])
def test_status_gate_boundaries_are_read_only(dashboard, monkeypatch, updated, started, blocked, config, ok):
    monkeypatch.setattr(mgr, "_READER_STARTED_AT", started)
    reason = "policy blocked" if blocked or config else ""
    original = json.dumps(dict(updated_at=updated, blocked=blocked, config_blocked=config, reason=reason)).encode()
    dashboard.gate.write_bytes(original)
    response = dashboard.client.get(STATUS)
    assert response.status_code == 200
    gate = response.json()["egress_gate"]
    reported_reason = gate.pop("reason")
    assert isinstance(reported_reason, str)
    if reason or ok:
        assert reported_reason == reason
    else:
        assert reported_reason
    assert gate == {
        "blocked": blocked, "effective_ok": ok, "verified_at": float(updated),
        "primary_group": "main", "locked_groups": ["main", "Google", "Gemini auto"], "top_google_rule_ok": True,
    }
    assert type(gate["verified_at"]) is float
    assert dashboard.gate.read_bytes() == original
    assert not hasattr(dashboard.store, "_mihomo_sticky_state")
    assert all(method == "GET" for method, _ in dashboard.requests)


@pytest.mark.parametrize("issue", ["missing", "offline", "malformed", "partial", "reordered", "wrong_target", "direct"])
def test_status_requires_complete_live_rule_prefix(dashboard, issue):
    replies = dashboard.replies
    rules = replies["/rules"]["rules"]
    if issue == "missing":
        del replies["/rules"]
    elif issue == "offline":
        replies["/rules"] = httpx.ConnectError("offline")
    elif issue == "malformed":
        replies["/rules"] = []
    elif issue == "partial":
        rules.pop()
    elif issue == "reordered":
        rules[0], rules[1] = rules[1], rules[0]
    elif issue == "direct":
        replies["/configs"]["mode"] = "direct"
    else:
        rules[-1]["proxy"] = "DIRECT"
    status = dashboard.client.get(STATUS).json()
    assert status["reachable"] and not status["error"]
    gate = status["egress_gate"]
    assert not gate["top_google_rule_ok"]
    assert gate["locked_groups"] == ["main", "Google", "Gemini auto"]
    assert gate["blocked"] and not gate["effective_ok"]
    assert not dashboard.gate.exists()


def test_status_respects_narrower_taiwan_whitelist(dashboard):
    dashboard.store.get_setting = lambda key, default: "台湾" if key == "mihomo_region_allow_keywords" else default
    dashboard.gate.write_text('{"blocked":false,"updated_at":999}', encoding="utf-8")
    gate = dashboard.client.get(STATUS).json()["egress_gate"]
    assert gate["locked_groups"] == []
    assert gate["top_google_rule_ok"] and gate["effective_ok"]


@pytest.mark.parametrize("unavailable", ["unreachable", "no_client", "legacy_status"])
def test_gate_survives_missing_controller_and_legacy_mocks(dashboard, monkeypatch, unavailable):
    dashboard.gate.write_text('{"blocked":false,"updated_at":999}', encoding="utf-8")
    if unavailable == "no_client":
        dashboard.deps.get_http_client = lambda: None
    elif unavailable == "legacy_status":
        monkeypatch.setattr(mgr, "get_mihomo_status", AsyncMock(return_value={"primary_group": "legacy"}))
    else:
        dashboard.replies["/proxies"] = httpx.ConnectError("offline")
    response = dashboard.client.get(STATUS)
    assert response.status_code == (503 if unavailable == "no_client" else 200)
    assert response.json()["egress_gate"] == {
        "blocked": False, "effective_ok": True, "reason": "", "verified_at": 999.0,
        "primary_group": "legacy" if unavailable == "legacy_status" else "",
        "locked_groups": [], "top_google_rule_ok": False,
    }


@pytest.mark.parametrize("raw", ["invalid", "[]", '{"blocked":false,"updated_at":true}',
                                 '{"blocked":false,"updated_at":"999"}', '{"blocked":false,"updated_at":NaN}'])
def test_bad_gate_data_fails_closed(dashboard, raw):
    dashboard.gate.write_text(raw, encoding="utf-8")
    dashboard.deps.get_http_client = lambda: None
    gate = dashboard.client.get(STATUS).json()["egress_gate"]
    assert not gate["effective_ok"] and gate["verified_at"] == 0.0
    assert dashboard.gate.read_text(encoding="utf-8") == raw
