"""Gateway contracts using local ASGI calls, an isolated SQLite store and fake upstreams."""
import asyncio
import json
import os
import signal
import sqlite3
import threading
import time
from contextlib import asynccontextmanager, closing
from threading import Event
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from anyio.to_thread import current_default_thread_limiter
from fastapi.testclient import TestClient

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway.zy.tests.test_v24_proxy import BODY, _request, headers, upstream  # noqa: F401
from gateway import gateway as gw
from gateway.zy import db, routes

CHAT = "/v1/chat/completions"
ADMIN = "http://127.0.0.1:3001"
EVENT = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


@pytest.fixture
def store(tmp_path, monkeypatch):
    instance = db.ZyStore(tmp_path / "stage2b.db", data_dir=tmp_path)
    instance.set_settings({"mihomo_proxy_enabled": "0"})
    monkeypatch.setattr(db, "_GLOBAL_STORE", instance)
    monkeypatch.setattr(gw.zy_discord_auth, "maybe_schedule_background_reverify", Mock())
    monkeypatch.setattr(gw.quota_store, "consume", Mock())
    monkeypatch.setattr(gw.log_store, "record", Mock())
    monkeypatch.setattr(gw.cache_store, "take", Mock(return_value=None))
    return instance


@pytest.fixture
def ticket(store, monkeypatch):
    store.set_settings({"lottery_mode_enabled": "1"})
    _, key = store.issue_or_get_discord_key(discord_id="123456", username="tester")
    sample_capacity(store)
    grant = store.grant_direct_ticket("123456", "pg-gemini-4-carbon", 10)
    monkeypatch.setattr(gw, "INTERVAL", 0.01)

    def check(expected=0):
        with closing(store._connect()) as conn:
            row = conn.execute("SELECT used_valid FROM quota_grants WHERE id=?", (grant["id"],)).fetchone()
        assert row[0] == expected
        assert not store._inflight_grants
        gw.quota_store.consume.assert_not_called()

    return {"Authorization": "Bearer " + key["key_value"]}, check


def body(stream):
    return {"model": "gemini-4-carbon", "stream": stream,
            "messages": [{"role": "user", "content": "Explain how lunar eclipses occur in detail."}]}


def test_signal_drains_api_before_reservation(store, ticket, monkeypatch):
    headers, _ = ticket
    monkeypatch.setattr(gw, "_shutting_down", False)
    monkeypatch.setattr(store.peer, "reserve_request", AsyncMock())
    server = gw._DrainingServer(gw.uvicorn.Config(gw.app, log_config=None))
    server.handle_exit(signal.SIGTERM, None)
    assert server.should_exit and gw._shutting_down
    client = TestClient(gw.app)
    for method, path in (("POST", CHAT), ("POST", "/v1beta/models/gemini:generateContent"),
                         ("GET", "/v1/models"), ("POST", "/v1/my-quota"), ("GET", "/v1beta/models")):
        result = client.request(method, path, headers=headers, json=body(False))
        assert result.status_code == 503 and result.headers["Retry-After"] == "5"
        assert result.json()["error"]["message"] == "网关正在平滑重启，请数秒后重试"
    store.peer.reserve_request.assert_not_awaited()
    assert not gw._inflight_ops
    assert client.get("/healthz").status_code == 200


def test_startup_resets_drain_and_idle_shutdown_skips_wait(store, monkeypatch):
    monkeypatch.setattr(gw, "_shutting_down", True)
    monkeypatch.setattr(gw, "_inflight_ops", {object(): "previous-boot"})
    monkeypatch.setattr(gw, "_client", None)
    monkeypatch.setattr(gw.httpx, "AsyncClient", Mock(return_value=AsyncMock()))
    for module in (gw.cache_store, gw.log_store, gw.quota_store, gw.token_store):
        monkeypatch.setattr(module, "load", Mock(return_value=0))
    monkeypatch.setattr(gw.log_store, "save", Mock())
    monkeypatch.setattr(gw.vps_monitor, "local_telemetry", Mock())
    for name in ("_admin_password", "_admin_portal_token", "_ensure_admin_unlimited_quota", "_stop_quick_tunnels"):
        monkeypatch.setattr(gw, name, Mock(return_value=None))
    monkeypatch.setattr(gw, "_lottery_background_loop", AsyncMock())
    retry_drain_states = []

    async def record_retry():
        retry_drain_states.append(gw._shutting_down)

    monkeypatch.setattr(store.peer, "retry_settlements", AsyncMock(side_effect=record_retry))
    monkeypatch.setattr(gw.asyncio, "sleep", AsyncMock())

    async def scenario():
        cutoff = None
        for idx in range(2):
            await gw._startup()
            try:
                assert not gw._shutting_down and not gw._inflight_ops
                saved = float(store.get_setting("v302_orphan_refund_cutoff_ts"))
                assert saved > 0 and (cutoff is None or cutoff == saved)
                cutoff = saved
                await gw.app.state.settlement_retry
            finally:
                if idx == 1:
                    gw.begin_drain()
                await gw._shutdown()
            assert gw._shutting_down == (idx == 1) and store.peer._boot_lock is None

    asyncio.run(scenario())
    gw.asyncio.sleep.assert_not_awaited()
    assert store.peer.retry_settlements.await_count == 4
    assert retry_drain_states == [False, True, False, True]


def test_shutdown_retries_before_releasing_only_idle_local_leases(store, monkeypatch):
    peer = store.peer
    sample_capacity(store)
    monkeypatch.setenv("GATEWAY_SHUTDOWN_SETTLE_SEC", "0.5")
    monkeypatch.setattr(gw, "_shutting_down", False)
    monkeypatch.setattr(gw, "_inflight_ops", {})
    monkeypatch.setattr(gw, "_client", AsyncMock())
    monkeypatch.setattr(gw, "_stop_quick_tunnels", Mock())
    monkeypatch.setattr(gw.log_store, "save", Mock())
    monkeypatch.setattr(gw.app.state, "peer", peer, raising=False)
    peer.start_boot()
    try:
        ids = []
        for i in range(5):
            user = str(123450 + i)
            _, key = store.issue_or_get_discord_key(discord_id=user, username=user)
            store.grant_direct_ticket(user, "pg-gemini-4-carbon", 1)
            origin = ("other-node", peer.node_boot_seq) if i == 4 else None
            dec = store.acquire_quota_slot(key["key_value"], "pg-gemini-4-carbon", check_rpm=False, _origin=origin)
            assert dec.allowed, dec.message
            ids.append(dec.reservation.lease_id)
        active, pending, ready, idle, remote = ids
        gw._inflight_ops[object()] = active
        peer._enqueue(dict(lease_id=pending, state="committed"))
        peer._enqueue(dict(lease_id=ready, state="committed"))
        deliver = peer._deliver

        async def retry(payload):
            assert gw._shutting_down
            if payload["lease_id"] == pending:
                raise httpx.ConnectError("offline")
            return await deliver(payload)

        monkeypatch.setattr(peer, "_deliver", retry)
        asyncio.run(gw._shutdown())
        assert not gw._shutting_down and peer._boot_lock is None
        gw._client.aclose.assert_awaited_once()
        assert peer.pending_lease_ids() == {pending}
        with closing(store._connect()) as conn:
            rows = {r["lease_id"]: r for r in conn.execute("SELECT * FROM quota_grant_leases")}
        assert {lid for lid, r in rows.items() if r["state"] == "reserved"} == {active, pending, remote}
        assert rows[ready]["state"] == "committed"
        assert (rows[idle]["state"], rows[idle]["actual_cost"], rows[idle]["cost"]) == ("released", 0, 0)
    finally:
        peer.close_boot()


def test_shutdown_bounds_blocking_and_async_teardown_together(store, monkeypatch):
    peer = store.peer
    unblock = Event()
    started = set()

    def block(name):
        def worker(**kwargs):
            started.add(name)
            unblock.wait(2)
        return worker

    async def stall(name):
        started.add(name)
        await asyncio.Event().wait()

    monkeypatch.setenv("GATEWAY_SHUTDOWN_SETTLE_SEC", "0.3")
    monkeypatch.setattr(gw, "_shutting_down", False)
    monkeypatch.setattr(gw, "_inflight_ops", {object(): "still-active"})
    monkeypatch.setattr(gw.app.state, "peer", peer, raising=False)
    monkeypatch.setattr(peer, "retry_settlements", lambda: stall("retry"))
    monkeypatch.setattr(store, "release_current_boot", block("release"))
    monkeypatch.setattr(peer, "stop", lambda: stall("stop"))
    monkeypatch.setattr(peer, "close_boot", block("close"))
    monkeypatch.setattr(gw.log_store, "save", block("logs"))
    monkeypatch.setattr(gw, "_stop_quick_tunnels", block("tunnel"))
    monkeypatch.setattr(gw, "_client", Mock(aclose=lambda: stall("client")))
    start = time.monotonic()
    try:
        asyncio.run(gw._shutdown())
        assert time.monotonic() - start < 0.45
        assert started == {"retry", "release", "stop", "logs", "tunnel", "client", "close"}
        assert not gw._shutting_down and gw.app.state.peer is None
    finally:
        unblock.set()


def test_zero_shutdown_budget_leaves_pending_for_next_boot(store, monkeypatch):
    peer = store.peer
    peer.start_boot()
    peer._enqueue(dict(lease_id="queued", state="committed"))
    monkeypatch.setenv("GATEWAY_SHUTDOWN_SETTLE_SEC", "0")
    monkeypatch.setattr(gw.app.state, "peer", peer, raising=False)
    monkeypatch.setattr(gw, "_client", None)
    monkeypatch.setattr(gw, "_inflight_ops", {object(): "active"})
    monkeypatch.setattr(store, "release_current_boot", Mock())
    monkeypatch.setattr(gw, "_stop_quick_tunnels", Mock())
    monkeypatch.setattr(gw.log_store, "save", Mock())
    try:
        asyncio.run(gw._shutdown())
        assert peer.pending_lease_ids() == {"queued"}
        store.release_current_boot.assert_not_called()
        gw._stop_quick_tunnels.assert_not_called()
        gw.log_store.save.assert_not_called()
    finally:
        peer.close_boot()


def test_ticker_continues_after_independent_failures(store, monkeypatch):
    from gateway.zy import mihomo_mgr

    monkeypatch.setattr(gw, "_client", Mock())
    monkeypatch.setattr(gw, "time", Mock(time=Mock(side_effect=range(0, 1000, 60))))
    monkeypatch.setattr(gw.vps_monitor, "local_telemetry", Mock(side_effect=RuntimeError))
    monkeypatch.setattr(gw.vps_monitor, "check_services_health", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(store, "refresh_upstream_matrix", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(store.peer, "tick", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(mihomo_mgr, "maybe_run_sticky_failover", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(mihomo_mgr, "maybe_auto_refresh_due_profiles", AsyncMock(side_effect=RuntimeError))
    monkeypatch.setattr(gw.asyncio, "sleep", AsyncMock(side_effect=[None] * 12 + [asyncio.CancelledError()]))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(gw._lottery_background_loop())
    assert gw.vps_monitor.local_telemetry.call_count == 12
    assert gw.vps_monitor.check_services_health.await_count == 13
    assert store.refresh_upstream_matrix.await_count == 3
    assert store.peer.tick.await_count == 13
    assert mihomo_mgr.maybe_run_sticky_failover.await_count == 3
    mihomo_mgr.maybe_auto_refresh_due_profiles.assert_awaited_once()


class Upstream:
    def __init__(self, status=200, delay=0, frames=None):
        self.status, self.delay, self.frames = status, delay, frames
        self.calls = 0

    async def request(self, *args, **kwargs):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return httpx.Response(self.status, json={"error": {"message": "upstream failure", "code": 502}})

    @asynccontextmanager
    async def stream(self, *args, **kwargs):
        if self.frames is None:
            yield await self.request()
        else:
            self.status_code = self.status
            yield self

    def aiter_bytes(self):
        return self.frames()


def test_facade_overrides(store, monkeypatch):
    assert not hasattr(gw, "_MODEL_CIRCUIT")
    assert gw.GRACE == float(os.getenv("GATEWAY_GRACE", "60"))
    assert gw.zy_db is db and routes.get_store() is store
    assert routes.UNLIMITED == db.UNLIMITED == -1
    assert callable(routes.build_zy_router) and callable(gw.proxy)
    monkeypatch.setattr(db, "quota_clock", lambda ts: {"clock_marker": ts})
    assert store.get_dashboard_summary(now=12345)["clock_marker"] == 12345
    monkeypatch.setattr(routes, "quota_clock", lambda: {"portal_marker": True})
    get_store = Mock(return_value=store)
    monkeypatch.setattr(routes, "get_store", get_store)
    assert TestClient(gw.app).get("/api/portal/gate").json()["portal_marker"]
    get_store.assert_called()
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".unit.test")
    assert gw._slug_of("friend.unit.test") == "friend"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("status", [429, 500, 503])
def test_fast_errors_keep_http_status(store, ticket, monkeypatch, stream, status):
    headers, check = ticket
    upstream = Upstream(status)
    refresh = Mock()
    monkeypatch.setattr(store, "refresh_after_429", refresh)
    monkeypatch.setattr(gw, "_client", upstream)
    response = TestClient(gw.app).post(CHAT, headers=headers, json=body(stream))
    assert upstream.calls == 1
    assert response.status_code == status == response.json()["error"]["code"]
    assert refresh.call_count == int(status == 429)
    assert store.query_logs()[0]["ticket_cost"] == 0
    check()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("status", [200, 500, 502])
def test_late_errors_never_charge(ticket, monkeypatch, stream, status):
    headers, check = ticket
    monkeypatch.setattr(gw, "GRACE", 0.01)
    monkeypatch.setattr(gw, "_client", Upstream(status, delay=0.07))
    response = TestClient(gw.app).post(CHAT, headers=headers, json=body(stream))
    assert response.status_code == (200 if stream else (502 if status == 200 else status))
    assert response.content.startswith(b": ping\n\n") == stream
    assert b'"error"' in response.content
    check()


@pytest.mark.parametrize("null_headers", [False, True])
def test_heartbeats_preserve_split_json_and_crlf(ticket, monkeypatch, null_headers):
    headers, check = ticket

    async def frames():
        yield EVENT
        await asyncio.sleep(0.05)
        yield EVENT[:22]
        await asyncio.sleep(0.05)
        yield EVENT[22:-2] + b"\r\n\r"
        yield b"\n" + DONE

    upstream = Upstream(frames=frames)
    if null_headers:
        upstream.headers = None
    monkeypatch.setattr(gw, "_client", upstream)
    response = TestClient(gw.app).post(CHAT, headers=headers, json=body(True))
    assert response.status_code == 200
    ping = b": ping\n\n"
    assert response.content.startswith(EVENT + ping)
    assert response.content.replace(ping, b"").replace(b"\r\n", b"\n") == EVENT * 2 + DONE
    assert EVENT[:-2] + b"\r\n\r\n" in response.content
    check(1)


@pytest.mark.parametrize("fail_queue", [False, True])
def test_delivered_primary_sqlite_failure_survives_restart(store, ticket, monkeypatch, fail_queue):
    headers, _ = ticket

    async def frames():
        yield EVENT
        yield DONE

    monkeypatch.setattr(gw, "_client", Upstream(frames=frames))
    peer = store.peer
    peer.start_boot()
    try:
        with closing(store._connect()) as conn, conn:
            if fail_queue:
                conn.execute("""CREATE TRIGGER fail_queue BEFORE INSERT ON pending_settlements
                    BEGIN SELECT RAISE(FAIL, 'queue unavailable'); END""")
        fault = Mock(side_effect=sqlite3.OperationalError("writer unavailable"))
        monkeypatch.setattr(store, "settle_lease", fault)
        response = TestClient(gw.app).post(CHAT, headers=headers, json=body(True))
        assert response.status_code == 200 and EVENT in response.content
        assert not gw._inflight_ops
        lease_id, = peer.pending_lease_ids()
        assert peer.snapshot()["pending_lease_ids"] == [lease_id]
        if not fail_queue:
            fault.assert_called_once()
            assert fault.call_args.kwargs["state"] == "committed"
        asyncio.run(peer.retry_settlements())
        store.release_current_boot()
        with closing(store._connect()) as conn, conn:
            assert conn.execute("SELECT state FROM quota_grant_leases").fetchone()[0] == "reserved"
            conn.execute("DROP TRIGGER IF EXISTS fail_queue")
    finally:
        peer.close_boot()

    restarted = db.ZyStore(store.db_path, peer_config=peer.config, data_dir=peer.root)
    restarted.peer.start_boot()
    try:
        assert restarted.peer.pending_lease_ids() == {lease_id}
        with closing(restarted._connect()) as conn:
            assert conn.execute("SELECT state FROM quota_grant_leases").fetchone()[0] == "reserved"
        asyncio.run(restarted.peer.retry_settlements())
        asyncio.run(restarted.peer.retry_settlements())
        assert not restarted.peer.pending_lease_ids()
        with closing(restarted._connect()) as conn:
            assert tuple(conn.execute("SELECT state,actual_cost FROM quota_grant_leases").fetchone()) == ("committed", 1)
            assert tuple(conn.execute("SELECT used_valid,calls_valid FROM quota_grants").fetchone()) == (1, 1)
        assert restarted.query_logs()[0]["ticket_cost"] == 1
    finally:
        restarted.peer.close_boot()


def test_truncated_tail_after_valid_output(ticket, monkeypatch):
    headers, check = ticket

    async def frames():
        yield EVENT + b'data: {"choices":['

    monkeypatch.setattr(gw, "_client", Upstream(frames=frames))
    result = TestClient(gw.app).post(CHAT, headers=headers, json=body(True))
    assert result.content.startswith(EVENT) and result.content.endswith(DONE)
    error = json.loads(result.content[len(EVENT):-len(DONE)].removeprefix(b"data: "))["error"]
    assert error["type"] == "api_error" and error["code"] == 502
    check(1)


@pytest.mark.parametrize(("event", "cost", "reason"), [
    (b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n', 0, "client_closed"),
    (EVENT, 1, "client_closed_after_output"),
])
def test_disconnect_cancels_reader_before_next_ping(store, ticket, monkeypatch, event, cost, reason):
    headers, check = ticket
    monkeypatch.setattr(gw, "INTERVAL", 30)

    async def scenario():
        closed = asyncio.Event()
        disconnect = asyncio.Event()

        async def frames():
            try:
                yield event
                await asyncio.Event().wait()
            finally:
                closed.set()

        monkeypatch.setattr(gw, "_client", Upstream(frames=frames))
        request_body = json.dumps(body(True)).encode()
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                 "http_version": "1.1", "method": "POST", "path": CHAT, "scheme": "http",
                 "query_string": b"", "headers": [(b"host", b"localhost"),
                 (b"user-agent", b"SillyTavern/1.12"),
                 (b"authorization", headers["Authorization"].encode()), (b"content-type", b"application/json")]}

        async def receive():
            nonlocal request_body
            if request_body:
                data, request_body = request_body, None
                return {"type": "http.request", "body": data}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message.get("body") == event:
                disconnect.set()

        await asyncio.wait_for(gw.app(scope, receive, send), timeout=2)
        assert disconnect.is_set() and closed.is_set()

    asyncio.run(scenario())
    check(cost)
    log, = store.query_logs()
    assert (log["status_code"], log["error_type"], log["ticket_cost"]) == (499, reason, cost)
    assert log["est_input_tokens"] > 0


def test_pool_health_and_actions(store, monkeypatch):
    states = ["healthy", "disabled", "region_blocked", "verification_required",
              "session_expired", "restricted", "cooldown"]
    rows = {str(i): {"health_state": state, "verification_required": i == 3,
                     "verification_reason": "verify" if i == 3 else "", "session_expired": i == 4,
                     "model_cooldowns": {"m": 20} if i == 6 else {}}
            for i, state in enumerate(states)}
    rows["0"].update(last_auth_verified_at=123.75, last_success_ts=100.5)
    rows["4"]["session_expired_reason"] = "登录态已失效"
    sent = []

    class Pool:
        async def get(self, url, **kwargs):
            if url.endswith("/api/accounts"):
                return httpx.Response(200, json=[{"id": key} for key in rows])
            if url.endswith("/rotation"):
                return httpx.Response(200, json=dict(accounts=rows, region_emergency_stop=True,
                                                     region_emergency_reason="region", region_emergency_at=42))
            return httpx.Response(200, json={})

        async def post(self, url, json, **kwargs):
            assert url.endswith("/api/rotation/clear-cooldown")
            sent.append(json)
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    monkeypatch.setattr(gw, "_client", Pool())
    client = TestClient(gw.app, base_url=ADMIN)
    path = "/__zy/admin/accounts"
    result = client.get(path).json()
    assert result["region_emergency_stop"] and result["region_emergency_reason"] == "region"
    assert result["region_emergency_at"] == 42
    assert [a["health_state"] for a in result["accounts"]] == states
    assert result["accounts"][1]["last_auth_verified_at"] == 0.0
    for account in result["accounts"]:
        assert rows[account["id"]].items() <= account.items()
    for action in ("clear_cooldown", "unlock_verification", "clear_emergency_stop"):
        assert client.post(path + "/3/action", json={"action": action}).status_code == 200
    assert sent[0] == {"account_id": "3"}
    assert sent[1]["clear_auth_flags"] and sent[1]["unlock_verification"]
    assert sent[2]["clear_emergency_stop"]


@pytest.mark.parametrize("require_portal", [True, False])
def test_public_boundary_and_edge_report(store, monkeypatch, require_portal):
    monkeypatch.setattr(gw, "PUBLIC_REQUIRE_PORTAL", require_portal)
    monkeypatch.setattr(gw, "DOMAIN_SUFFIX", ".unrelated.test")
    monkeypatch.setattr(gw, "GATEWAY_ADMIN_HOST", "admin.unrelated.test")
    for host in ("yunmaomao.org", "www.yunmaomao.org"):
        client = TestClient(gw.app, base_url="https://" + host, follow_redirects=False)
        for path in ("overview", "auth/status", "ssh-sso", "accounts", "edge-check"):
            assert client.get("/__zy/admin/" + path).status_code == 404
        assert client.post("/__zy/admin/accounts/sync-by-token", json={}).status_code == 404
        assert client.get("/admin/zy").status_code == client.get("/upstream/").status_code == 404
    for host in ("127.0.0.1", "admin.unrelated.test"):
        client = TestClient(gw.app, base_url="https://" + host)
        assert client.get("/__zy/admin/overview").status_code == 401
        assert client.get("/__zy/admin/edge-check").status_code == 401
    unlisted = TestClient(gw.app, base_url="https://admin.yunmaomao.org")
    assert unlisted.get("/__zy/admin/overview").status_code == 404
    assert unlisted.get("/__zy/admin/edge-check").status_code == 404
    report = asyncio.run(gw.run_edge_check())
    assert report["ok"] and report["checks"], report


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
        log, = store.query_logs()
        assert res.committed and log["ticket_cost"] == log["billed_tickets"] == 1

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
        log, = store.query_logs()
        assert res.committed and log["ticket_cost"] == log["billed_tickets"] == 1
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
