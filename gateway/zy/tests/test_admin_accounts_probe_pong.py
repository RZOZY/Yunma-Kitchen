"""Gateway account health and probe forwarding with an offline upstream."""

import asyncio
import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway import gateway as gw
from gateway.zy import db, local_login_script


ROOT = "/__zy/admin/accounts"
UPSTREAM = "https://pool.test"
PONG = {"ok": True, "account_id": "alpha.json", "reply": "PONG", "health_state": "healthy"}


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("EGG_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("GATEWAY_PEER_URL", raising=False)
    monkeypatch.setattr(db, "_GLOBAL_STORE", db.ZyStore(tmp_path / "accounts.db", data_dir=tmp_path))
    monkeypatch.setattr(gw, "UPSTREAM", UPSTREAM + "/")
    monkeypatch.setenv("GATEWAY_UPSTREAM_ADMIN_PASSWORD", "test-upstream-token")
    responses = {}
    requests = []

    def upstream(request):
        requests.append(request)
        status, body = responses[request.method, request.url.path]
        return httpx.Response(status, json=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    monkeypatch.setattr(gw, "_client", client)
    # Avoid the gateway lifespan, which starts background workers and replaces the client.
    with closing(TestClient(gw.app, base_url="http://127.0.0.1:3001", follow_redirects=False)) as api:
        yield api, responses, requests
    asyncio.run(client.aclose())


@pytest.fixture
def admin(gateway, monkeypatch):
    monkeypatch.setattr(gw, "_admin_cookie_ok", lambda request: True)
    return gateway


def test_account_list_merges_rotation_auth_fields_and_keeps_account_fallback(admin):
    api, responses, _ = admin
    responses["GET", "/api/accounts"] = (200, [
        {"id": "alpha.json", "last_auth_verified_at": 1, "last_success_ts": 2},
        {"id": "beta", "last_auth_verified_at": 123.25, "last_success_ts": 110.5},
    ])
    responses["GET", "/rotation"] = (200, {"accounts": {"alpha": {
        "last_auth_verified_at": 1700000000.25, "last_success_ts": 1699999999.5,
        "session_expired": True, "session_expired_reason": "登录已失效",
    }}})
    responses["GET", "/rotation/matrix"] = (200, {})
    result = api.get(ROOT)
    assert result.status_code == 200 and result.json()["ok"]
    accounts = {item["id"]: item for item in result.json()["accounts"]}
    alpha = accounts["alpha.json"]
    assert alpha["last_auth_verified_at"] == 1700000000.25
    assert alpha["last_success_ts"] == 1699999999.5
    assert alpha["session_expired_reason"] == "登录已失效"
    assert accounts["beta"]["last_auth_verified_at"] == 123.25
    assert accounts["beta"]["last_success_ts"] == 110.5
    assert accounts["beta"]["session_expired_reason"] == ""


def test_single_probe_pong_action_forwards_to_selected_account(admin):
    api, responses, requests = admin
    path = "/api/accounts/alpha.json/probe-pong"
    responses["POST", path] = (200, PONG)
    result = api.post(ROOT + "/alpha.json/action", json={"action": "probe_pong"})
    assert result.status_code == 200 and result.json() == PONG
    request, = requests
    assert request.method == "POST" and str(request.url) == UPSTREAM + path
    assert request.headers["Authorization"] == "Bearer test-upstream-token"
    assert request.headers["X-Relay-Source"] == "yunma-kitchen"


@pytest.mark.parametrize(("status", "payload"), [
    (200, {"ok": False, "results": [PONG, {"ok": False, "account_id": "beta", "status_code": 409}]}),
    (503, {"detail": "服务未就绪"}),
])
def test_batch_probe_forwards_account_ids_and_preserves_upstream_response(admin, status, payload):
    api, responses, requests = admin
    path = "/api/accounts/probe-pong"
    responses["POST", path] = (status, payload)
    body = {"account_ids": ["alpha.json", "beta"]}
    result = api.post(ROOT + "/probe-pong", json=body)
    assert result.status_code == status and result.json() == payload
    request, = requests
    assert request.method == "POST" and str(request.url) == UPSTREAM + path
    assert json.loads(request.content) == body
    assert request.headers["Authorization"] == "Bearer test-upstream-token"
    assert request.headers["X-Relay-Source"] == "yunma-kitchen"


@pytest.mark.parametrize(("path", "body"), [
    ("/probe-pong", {"account_ids": ["alpha.json"]}),
    ("/alpha.json/action", {"action": "probe_pong"}),
])
def test_unauthenticated_probes_never_reach_upstream(gateway, path, body):
    api, _, requests = gateway
    assert api.post(ROOT + path, json=body).status_code == 401
    assert not requests


def test_account_sync_accepts_sync_token_header_and_rotates_token(admin):
    api, responses, requests = admin
    token = local_login_script.issue_sync_token(store=db._GLOBAL_STORE)["token"]
    responses["POST", "/api/accounts/probe-import"] = (200, {"ok": True, "imported_count": 1})
    result = api.post(
        "/api/portal/account-sync",
        headers={"X-Zy-Sync-Token": token},
        json={"cookies": "[{\"name\":\"SID\",\"value\":\"x\"}]"},
    )
    assert result.status_code == 200
    assert result.json()["ok"] and result.json()["next_sync_token"].startswith("zysync_")
    request, = requests
    assert request.method == "POST" and request.url.path == "/api/accounts/probe-import"
