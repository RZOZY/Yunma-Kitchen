"""Gateway contracts using local ASGI calls, an isolated SQLite store and fake upstreams."""
import asyncio
import json
import os
from contextlib import asynccontextmanager, closing
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.zy.tests.matrix_samples import sample_capacity
from gateway import gateway as gw
from gateway.zy import db, routes

CHAT = "/v1/chat/completions"
ADMIN = "https://admin.yunmaomao.org"
EVENT = b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
DONE = b"data: [DONE]\n\n"


@pytest.fixture
def store(tmp_path, monkeypatch):
    instance = db.ZyStore(tmp_path / "stage2b.db", data_dir=tmp_path)
    monkeypatch.setattr(db, "_GLOBAL_STORE", instance)
    monkeypatch.setattr(gw.zy_discord_auth, "maybe_schedule_background_reverify", Mock())
    monkeypatch.setattr(gw.quota_store, "consume", Mock())
    monkeypatch.setattr(gw.log_store, "record", Mock())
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


def test_heartbeats_preserve_split_json_and_crlf(ticket, monkeypatch):
    headers, check = ticket

    async def frames():
        yield EVENT
        await asyncio.sleep(0.05)
        yield EVENT[:22]
        await asyncio.sleep(0.05)
        yield EVENT[22:-2] + b"\r\n\r"
        yield b"\n" + DONE

    monkeypatch.setattr(gw, "_client", Upstream(frames=frames))
    response = TestClient(gw.app).post(CHAT, headers=headers, json=body(True))
    ping = b": ping\n\n"
    assert response.content.startswith(EVENT + ping)
    assert response.content.replace(ping, b"").replace(b"\r\n", b"\n") == EVENT * 2 + DONE
    assert EVENT[:-2] + b"\r\n\r\n" in response.content
    check(1)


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
    for host in ("admin.yunmaomao.org", "127.0.0.1", "admin.unrelated.test"):
        client = TestClient(gw.app, base_url="https://" + host)
        assert client.get("/__zy/admin/overview").status_code == 401
        assert client.get("/__zy/admin/edge-check").status_code == 401
    report = asyncio.run(gw.run_edge_check())
    assert report["ok"] and report["checks"], report
